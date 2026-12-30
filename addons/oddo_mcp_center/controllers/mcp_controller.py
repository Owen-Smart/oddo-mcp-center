# -*- coding: utf-8 -*-
import datetime
import json
import logging
import time

from odoo import SUPERUSER_ID, fields, http
from odoo.http import Response, request

from . import mcp_protocol

_logger = logging.getLogger(__name__)

SERVER_VERSION = '18.0.1.1.0'
MAX_BODY_BYTES = 1024 * 1024
MAX_BATCH_MESSAGES = 20
MAX_DENIED_LOGS_PER_MINUTE = 30


class OddoMcpController(http.Controller):
    """Streamable HTTP MCP Server embedded directly in Odoo 18 Community.

    Exposes dedicated per-agent endpoints:
      - POST /mcp/v1/gemini
      - POST /mcp/v1/claude
      - POST /mcp/v1/gpt
      (or any custom slug configured in oddo.mcp.agent)
    """

    # ------------------------------------------------------------------
    # HTTP Helpers
    # ------------------------------------------------------------------

    def _cors_headers(self, origin=None, protocol_version=None):
        headers = {
            'Access-Control-Allow-Methods': 'POST, GET, OPTIONS, DELETE',
            'Access-Control-Allow-Headers': (
                'Content-Type, Authorization, X-API-Key, Accept, '
                'Mcp-Session-Id, MCP-Protocol-Version'
            ),
            'Access-Control-Expose-Headers': 'MCP-Protocol-Version, Mcp-Session-Id',
            'Vary': 'Origin',
        }
        if origin:
            headers['Access-Control-Allow-Origin'] = origin
        if protocol_version:
            headers['MCP-Protocol-Version'] = protocol_version
        return headers

    def _json_response(self, payload, status=200, origin=None, protocol_version=None):
        body = '' if payload is None else mcp_protocol.dumps_json(payload)
        return Response(
            body,
            status=status,
            headers=self._cors_headers(origin=origin, protocol_version=protocol_version),
            content_type='application/json; charset=utf-8',
        )

    def _extract_token(self):
        auth_header = request.httprequest.headers.get('Authorization', '').strip()
        if auth_header.lower().startswith('bearer '):
            return auth_header[7:].strip()
        api_key = request.httprequest.headers.get('X-API-Key', '').strip()
        return api_key

    def _get_remote_ip(self):
        forwarded = request.httprequest.headers.get('X-Forwarded-For', '')
        if forwarded:
            return forwarded.split(',')[0].strip()
        return request.httprequest.remote_addr or ''

    def _write_audit(
        self,
        agent=None,
        slug='',
        method='',
        tool_name='',
        status='ok',
        protocol_version='',
        client_name='',
        duration_ms=0,
        request_params='',
        response_summary='',
        error_message='',
    ):
        try:
            AuditLog = request.env['oddo.mcp.audit.log'].sudo()
            if status == 'denied' and agent:
                # Anonymous callers must not be able to fill the database.
                recent = AuditLog.search_count([
                    ('agent_id', '=', agent.id),
                    ('status', '=', 'denied'),
                    ('create_date', '>=', fields.Datetime.now() - datetime.timedelta(minutes=1)),
                ], limit=MAX_DENIED_LOGS_PER_MINUTE)
                if recent >= MAX_DENIED_LOGS_PER_MINUTE:
                    return
            with request.env.cr.savepoint():
                AuditLog.create({
                    'agent_id': agent.id if agent else False,
                    'agent_slug': slug or (agent.slug if agent else ''),
                    'company_id': agent.company_id.id if agent else request.env.company.id,
                    'method': str(method or '')[:200],
                    'tool_name': str(tool_name or '')[:200],
                    'status': status,
                    'protocol_version': protocol_version,
                    'client_name': client_name[:200],
                    'remote_ip': self._get_remote_ip()[:64],
                    'duration_ms': duration_ms,
                    'request_params': (request_params or '')[:4000],
                    'response_summary': (response_summary or '')[:4000],
                    'error_message': (error_message or '')[:2000],
                })
        except Exception:
            _logger.exception('Failed to write oddo.mcp.audit.log record')

    def _find_and_authenticate_agent(self, agent_slug, origin):
        # Run bookkeeping as OdooBot; ERP access switches to the execution user in _get_erp_env.
        Agent = request.env(user=SUPERUSER_ID, su=True)['oddo.mcp.agent']
        agent = Agent.search([('slug', '=', agent_slug), ('active', '=', True)], limit=1)
        if not agent:
            return None, (404, mcp_protocol.jsonrpc_error(None, -32004, f'MCP connection "{agent_slug}" not found or inactive.'))

        if origin and not agent.is_origin_allowed(origin):
            self._write_audit(
                agent=agent,
                slug=agent_slug,
                method='HTTP',
                status='denied',
                error_message=f'Origin not allowed: {origin}',
            )
            return None, (403, mcp_protocol.jsonrpc_error(None, -32003, 'Origin not allowed.'))

        token = self._extract_token()
        if not agent.verify_bearer_token(token):
            self._write_audit(
                agent=agent,
                slug=agent_slug,
                method='AUTH',
                status='denied',
                error_message='Invalid or missing Bearer token / X-API-Key.',
            )
            return None, (401, mcp_protocol.jsonrpc_error(None, -32001, 'Unauthorized: invalid or missing Bearer token.'))

        # Per-minute rate limit check
        one_min_ago = fields.Datetime.now() - datetime.timedelta(minutes=1)
        recent_calls = request.env['oddo.mcp.audit.log'].sudo().search_count([
            ('agent_id', '=', agent.id),
            ('create_date', '>=', one_min_ago),
            ('status', '!=', 'denied'),
        ])
        if recent_calls >= agent.rate_limit_per_minute:
            self._write_audit(
                agent=agent,
                slug=agent_slug,
                method='RATE_LIMIT',
                status='denied',
                error_message=f'Exceeded {agent.rate_limit_per_minute} calls/min.',
            )
            return None, (429, mcp_protocol.jsonrpc_error(None, -32029, 'Rate limit exceeded. Retry shortly.'))

        return agent, None

    # ------------------------------------------------------------------
    # Routes
    # ------------------------------------------------------------------

    @http.route(
        '/mcp/v1/<string:agent_slug>/health',
        type='http',
        auth='public',
        methods=['GET'],
        csrf=False,
        save_session=False,
    )
    def mcp_health(self, agent_slug, **kw):
        agent = request.env['oddo.mcp.agent'].sudo().search(
            [('slug', '=', agent_slug), ('active', '=', True)],
            limit=1,
        )
        if not agent:
            return self._json_response({'status': 'not_found', 'slug': agent_slug}, status=404)
        return self._json_response({
            'status': 'ok',
            'server': f'oddo-mcp-center-{agent.slug}',
            'version': SERVER_VERSION,
            'transport': 'streamable-http',
            'protocol_versions': list(mcp_protocol.SUPPORTED_PROTOCOL_VERSIONS),
        })

    @http.route(
        '/mcp/v1/<string:agent_slug>',
        type='http',
        auth='public',
        methods=['POST', 'GET', 'OPTIONS', 'DELETE'],
        csrf=False,
        save_session=False,
    )
    def mcp_endpoint(self, agent_slug, **kw):
        origin = request.httprequest.headers.get('Origin')
        http_method = request.httprequest.method.upper()

        if http_method == 'OPTIONS':
            return Response('', status=204, headers=self._cors_headers(origin=origin))

        if http_method == 'GET':
            # Stateless Streamable HTTP server: advertise POST-only cleanly per MCP spec
            headers = self._cors_headers(origin=origin)
            headers['Allow'] = 'POST, OPTIONS, DELETE'
            return Response(
                mcp_protocol.dumps_json({
                    'error': 'This MCP endpoint uses stateless Streamable HTTP over POST.'
                }),
                status=405,
                headers=headers,
                content_type='application/json; charset=utf-8',
            )

        agent, err = self._find_and_authenticate_agent(agent_slug, origin)
        if err:
            status_code, err_payload = err
            return self._json_response(err_payload, status=status_code, origin=origin)

        if http_method == 'DELETE':
            return self._json_response({'status': 'closed'}, status=200, origin=origin)

        # Only advertise CORS access to origins a manager configured explicitly.
        origin = origin if agent.allowed_origins else None

        started = time.monotonic()
        if (request.httprequest.content_length or 0) > MAX_BODY_BYTES:
            return self._json_response(
                mcp_protocol.jsonrpc_error(None, -32600, 'Request body too large.'), status=413, origin=origin)
        raw_body = request.httprequest.get_data(as_text=True) or ''
        try:
            payload = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            return self._json_response(
                mcp_protocol.jsonrpc_error(None, -32700, f'Parse error: {exc}'),
                status=400,
                origin=origin,
            )

        # Support both single JSON-RPC object and JSON-RPC batch arrays
        is_batch = isinstance(payload, list)
        messages = payload if is_batch else [payload]
        if is_batch and not messages:
            return self._json_response(
                mcp_protocol.jsonrpc_error(None, -32600, 'Invalid Request: empty batch.'),
                status=400,
                origin=origin,
            )

        if len(messages) > MAX_BATCH_MESSAGES:
            return self._json_response(
                mcp_protocol.jsonrpc_error(None, -32600, f'Batch too large (max {MAX_BATCH_MESSAGES}).'),
                status=400,
                origin=origin,
            )

        responses = []
        final_status = 200
        negotiated_version = request.httprequest.headers.get(
            'MCP-Protocol-Version',
            mcp_protocol.DEFAULT_PROTOCOL_VERSION,
        )

        # At most one write per minute, so parallel calls do not fight over this row.
        now = fields.Datetime.now()
        if not agent.last_connected_at or now - agent.last_connected_at > datetime.timedelta(minutes=1):
            agent.write({'last_connected_at': now})

        for msg in messages:
            msg_method = msg.get('method', '') if isinstance(msg, dict) else ''
            msg_params = msg.get('params') if isinstance(msg, dict) else {}
            tool_name = msg_params.get('name', '') if (msg_method == 'tools/call' and isinstance(msg_params, dict)) else ''
            client_info = ''
            if msg_method == 'initialize' and isinstance(msg_params, dict):
                ci = msg_params.get('clientInfo') or {}
                if isinstance(ci, dict):
                    client_info = f"{ci.get('name', '')} {ci.get('version', '')}".strip()

            status_code, resp_obj, proto_ver = mcp_protocol.dispatch_jsonrpc_message(
                message=msg,
                server_name=f'oddo-mcp-center-{agent.slug}',
                server_version=SERVER_VERSION,
                tools_provider=lambda a=agent: mcp_protocol.build_tool_definitions(
                    allow_erp_read=a.allow_erp_read,
                    allow_collaboration=a.allow_collaboration,
                    allow_write_proposals=a.allow_write_proposals,
                ),
                tool_executor=lambda name, args, a=agent: self._execute_tool_safely(a, name, args),
            )
            negotiated_version = proto_ver
            duration_ms = int((time.monotonic() - started) * 1000)

            has_error = bool(
                resp_obj and (
                    'error' in resp_obj
                    or (isinstance(resp_obj.get('result'), dict) and resp_obj['result'].get('isError'))
                )
            )
            err_msg = ''
            if resp_obj and 'error' in resp_obj:
                err_msg = resp_obj['error'].get('message', '')
            elif has_error:
                content = resp_obj['result'].get('content') or []
                err_msg = content[0].get('text', '') if content else 'Tool returned error'

            self._write_audit(
                agent=agent,
                slug=agent.slug,
                method=msg_method,
                tool_name=tool_name,
                status='error' if has_error else 'ok',
                protocol_version=proto_ver,
                client_name=client_info,
                duration_ms=duration_ms,
                request_params=mcp_protocol.dumps_json(msg_params) if msg_params else '',
                response_summary=(mcp_protocol.dumps_json(resp_obj.get('result'))[:1000] if (resp_obj and 'result' in resp_obj) else ''),
                error_message=err_msg,
            )

            if resp_obj is not None:
                responses.append(resp_obj)
            elif not is_batch:
                final_status = status_code

        if not responses:
            return Response(
                '',
                status=202 if final_status == 202 else 204,
                headers=self._cors_headers(origin=origin, protocol_version=negotiated_version),
            )

        body_obj = responses if is_batch else responses[0]
        return self._json_response(
            body_obj,
            status=200,
            origin=origin,
            protocol_version=negotiated_version,
        )

    # ------------------------------------------------------------------
    # Tool Dispatcher
    # ------------------------------------------------------------------

    def _get_erp_env(self, agent):
        if not agent.execution_user_id:
            raise PermissionError(
                f'Agent "{agent.name}" has no Execution Odoo User assigned. '
                'Ask an Odoo Manager to configure a dedicated technical user on the MCP connection.'
            )
        user = agent.execution_user_id
        if not user.active:
            raise PermissionError(f'The Execution Odoo User of "{agent.name}" is archived.')
        return request.env(user=user.id, su=False, context={
            'lang': user.lang,
            'tz': user.tz,
            'allowed_company_ids': [agent.company_id.id],
        })

    def _execute_tool_safely(self, agent, tool_name, args):
        # A failing tool must not leave partial writes or a broken transaction behind.
        with request.env.cr.savepoint():
            return self._execute_tool(agent, tool_name, args)

    def _assert_paths_allowed(self, agent, Model, paths):
        allowed = agent.get_allowed_model_names()

        def lookup(model_name):
            return {
                name: getattr(field, 'comodel_name', None)
                for name, field in Model.env[model_name]._fields.items()
            }

        for path in paths:
            mcp_protocol.validate_field_path(path, Model._name, lookup, allowed)

    def _assert_model_allowed(self, agent, model_name):
        allowed = agent.get_allowed_model_names()
        if model_name not in allowed:
            raise PermissionError(
                f'Model "{model_name}" is not in the allowed whitelist for "{agent.slug}". '
                f'Allowed models: {sorted(allowed)}'
            )
        if model_name not in request.env:
            raise ValueError(f'Odoo model "{model_name}" does not exist.')

    def _resolve_task(self, agent, args):
        Task = agent.env['oddo.mcp.task']
        task = Task.browse()
        if args.get('task_id'):
            task = Task.search([
                ('id', '=', int(args['task_id'])),
                ('company_id', '=', agent.company_id.id),
            ], limit=1)
        elif args.get('task_code'):
            task = Task.search([
                ('code', '=', str(args['task_code']).strip()),
                ('company_id', '=', agent.company_id.id),
            ], limit=1)
        if not task:
            raise ValueError('Collaboration task not found (provide a valid task_code or task_id).')
        return task

    def _execute_tool(self, agent, tool_name, args):
        # 1. ERP Read Tools
        if tool_name in ('odoo_list_models', 'odoo_get_fields', 'odoo_search_read', 'odoo_read_group'):
            if not agent.allow_erp_read:
                raise PermissionError(f'ERP read tools are disabled for "{agent.slug}".')
            if tool_name == 'odoo_list_models':
                models_data = [
                    {'model': m.model, 'name': m.name}
                    for m in agent.allowed_model_ids.sorted('model')
                ]
                return mcp_protocol.tool_text_result({
                    'agent': agent.slug,
                    'execution_user': agent.execution_user_id.login if agent.execution_user_id else None,
                    'allowed_models': models_data,
                })

            model_name = str(args.get('model') or '').strip()
            self._assert_model_allowed(agent, model_name)
            erp_env = self._get_erp_env(agent)
            Model = erp_env[model_name]

            if tool_name == 'odoo_get_fields':
                search_term = str(args.get('search') or '').strip().lower()
                raw_fields = Model.fields_get(attributes=['string', 'type', 'required', 'readonly', 'relation', 'selection'])
                filtered = {}
                for fname, meta in sorted(raw_fields.items()):
                    if search_term and (
                        search_term not in fname.lower()
                        and search_term not in str(meta.get('string', '')).lower()
                    ):
                        continue
                    filtered[fname] = meta
                return mcp_protocol.tool_text_result({
                    'model': model_name,
                    'field_count': len(filtered),
                    'fields': filtered,
                })

            if tool_name == 'odoo_search_read':
                domain = mcp_protocol.validate_odoo_domain(args.get('domain'))
                self._assert_paths_allowed(agent, Model, [leaf[0] for leaf in domain if not isinstance(leaf, str)])
                limit = min(max(int(args.get('limit') or 20), 1), agent.max_records_per_query)
                offset = max(int(args.get('offset') or 0), 0)
                order = str(args.get('order') or '').strip() or None
                req_fields = args.get('fields')
                if req_fields:
                    req_fields = [str(f) for f in req_fields]
                else:
                    # Exclude heavy binary fields when fields are not explicitly specified
                    meta = Model.fields_get(attributes=['type'])
                    req_fields = [
                        fname for fname, info in meta.items()
                        if info.get('type') != 'binary' and not fname.startswith('__')
                    ][:25]
                records = Model.search_read(
                    domain=domain,
                    fields=req_fields,
                    limit=limit,
                    offset=offset,
                    order=order,
                )
                return mcp_protocol.tool_text_result({
                    'model': model_name,
                    'count': len(records),
                    'limit': limit,
                    'offset': offset,
                    'records': records,
                })

            if tool_name == 'odoo_read_group':
                domain = mcp_protocol.validate_odoo_domain(args.get('domain'))
                agg_fields = [str(f) for f in (args.get('fields') or [])]
                groupby = [str(g) for g in (args.get('groupby') or [])]
                if any('(' in f for f in agg_fields):
                    raise ValueError('Use the "field:aggregate" syntax for fields.')
                self._assert_paths_allowed(agent, Model, (
                    [leaf[0] for leaf in domain if not isinstance(leaf, str)]
                    + [f.split(':')[0] for f in agg_fields if f != '__count']
                    + [g.split(':')[0] for g in groupby]
                ))
                limit = min(max(int(args.get('limit') or 50), 1), agent.max_records_per_query)
                groups = Model.read_group(
                    domain=domain,
                    fields=agg_fields,
                    groupby=groupby,
                    limit=limit,
                )
                return mcp_protocol.tool_text_result({
                    'model': model_name,
                    'group_count': len(groups),
                    'groups': groups,
                })

        # 2. Multi-AI Collaboration Tools
        if tool_name in (
            'mcp_list_agents',
            'mcp_list_tasks',
            'mcp_get_task_context',
            'mcp_create_task',
            'mcp_submit_step',
            'mcp_request_approval',
        ):
            if not agent.allow_collaboration:
                raise PermissionError(f'Collaboration tools are disabled for "{agent.slug}".')

            if tool_name == 'mcp_list_agents':
                agents = agent.env['oddo.mcp.agent'].search([
                    ('active', '=', True),
                    ('company_id', '=', agent.company_id.id),
                ])
                return mcp_protocol.tool_text_result({
                    'current_agent': agent.slug,
                    'agents': [
                        {
                            'slug': a.slug,
                            'name': a.name,
                            'provider': a.provider,
                            'model_hint': a.model_hint or '',
                            'role_description': a.role_description or '',
                            'last_connected_at': a.last_connected_at,
                        }
                        for a in agents
                    ],
                })

            if tool_name == 'mcp_list_tasks':
                domain = [('company_id', '=', agent.company_id.id)]
                if args.get('state'):
                    domain.append(('state', '=', str(args['state']).strip()))
                if args.get('assigned_to_me'):
                    domain.extend(['|', ('current_agent_id', '=', agent.id), ('assigned_agent_ids', 'in', [agent.id])])
                limit = min(max(int(args.get('limit') or 20), 1), 100)
                tasks = agent.env['oddo.mcp.task'].search(domain, limit=limit)
                return mcp_protocol.tool_text_result({
                    'count': len(tasks),
                    'tasks': [
                        {
                            'id': t.id,
                            'code': t.code,
                            'name': t.name,
                            'state': t.state,
                            'current_agent': t.current_agent_id.slug if t.current_agent_id else None,
                            'assigned_agents': t.assigned_agent_ids.mapped('slug'),
                            'current_round': t.current_round,
                            'max_rounds': t.max_rounds,
                            'create_date': t.create_date,
                        }
                        for t in tasks
                    ],
                })

            if tool_name == 'mcp_get_task_context':
                task = self._resolve_task(agent, args)
                return mcp_protocol.tool_text_result(task.to_shared_context_dict())

            if tool_name == 'mcp_create_task':
                slugs = args.get('assigned_agents') or [agent.slug]
                assigned = agent.env['oddo.mcp.agent'].search([
                    ('slug', 'in', [str(s).strip().lower() for s in slugs]),
                    ('company_id', '=', agent.company_id.id),
                ])
                if agent not in assigned:
                    assigned |= agent
                ctx_obj = args.get('shared_context') or {}
                if not isinstance(ctx_obj, dict):
                    raise ValueError('shared_context must be a JSON object.')
                task = agent.env['oddo.mcp.task'].create({
                    'name': str(args['name']).strip(),
                    'brief': str(args['brief']).strip(),
                    'shared_context_json': mcp_protocol.dumps_json(ctx_obj),
                    'trigger_type': 'manual',
                    'source_model': args.get('source_model') or False,
                    'source_res_id': int(args.get('source_res_id') or 0),
                    'company_id': agent.company_id.id,
                    'owner_id': agent._get_approver().id,
                    'assigned_agent_ids': [(6, 0, assigned.ids)],
                    'current_agent_id': agent.id,
                    'state': 'in_progress',
                })
                return mcp_protocol.tool_text_result({
                    'created': True,
                    'id': task.id,
                    'code': task.code,
                    'state': task.state,
                    'assigned_agents': task.assigned_agent_ids.mapped('slug'),
                })

            if tool_name == 'mcp_submit_step':
                task = self._resolve_task(agent, args)
                if task.state in ('pending_approval', 'approved', 'rejected', 'done', 'cancelled'):
                    raise ValueError(f'Task {task.code} is already {task.state}.')
                if task.current_round >= task.max_rounds:
                    raise ValueError(
                        f'Loop protection triggered: task {task.code} reached max_rounds ({task.max_rounds}). '
                        'Request human approval or ask a manager to raise max_rounds.'
                    )

                handoff_agent = agent.env['oddo.mcp.agent'].browse()
                if args.get('handoff_to'):
                    handoff_slug = str(args['handoff_to']).strip().lower()
                    handoff_agent = agent.env['oddo.mcp.agent'].search([
                        ('slug', '=', handoff_slug),
                        ('active', '=', True),
                        ('company_id', '=', agent.company_id.id),
                    ], limit=1)
                    if not handoff_agent:
                        raise ValueError(f'Handoff target agent "{handoff_slug}" not found.')

                step_type = str(args.get('step_type') or 'analysis')
                structured = args.get('structured_output') or {}
                step = agent.env['oddo.mcp.step'].create({
                    'task_id': task.id,
                    'round_number': task.current_round + 1,
                    'agent_id': agent.id,
                    'step_type': step_type,
                    'summary': str(args['summary']).strip(),
                    'content': str(args['content']),
                    'structured_output_json': mcp_protocol.dumps_json(structured),
                    'handoff_to_agent_id': handoff_agent.id if handoff_agent else False,
                    'input_tokens': int(args.get('input_tokens') or 0),
                    'output_tokens': int(args.get('output_tokens') or 0),
                    'estimated_cost_usd': float(args.get('estimated_cost_usd') or 0.0),
                })

                # Merge context_patch into shared_context_json if provided
                updates = {}
                if isinstance(args.get('context_patch'), dict) and args['context_patch']:
                    try:
                        current_ctx = json.loads(task.shared_context_json or '{}')
                    except Exception:
                        current_ctx = {}
                    current_ctx.update(args['context_patch'])
                    updates['shared_context_json'] = mcp_protocol.dumps_json(current_ctx)

                if step_type == 'dispute':
                    updates['state'] = 'disputed'
                    if handoff_agent:
                        updates['current_agent_id'] = handoff_agent.id
                        updates['reviewer_agent_id'] = handoff_agent.id
                elif handoff_agent:
                    updates['current_agent_id'] = handoff_agent.id
                    updates['state'] = 'waiting_review' if step_type == 'deliverable' else 'in_progress'
                elif task.state == 'draft':
                    updates['state'] = 'in_progress'

                if updates:
                    task.write(updates)

                task.message_post(
                    body=(
                        f"[{agent.name}] Round {step.round_number} ({step_type}): {step.summary}"
                        + (f" -> Handed off to {handoff_agent.name}" if handoff_agent else '')
                    )
                )

                return mcp_protocol.tool_text_result({
                    'recorded': True,
                    'task_code': task.code,
                    'round': step.round_number,
                    'state': task.state,
                    'current_agent': task.current_agent_id.slug if task.current_agent_id else None,
                })

            if tool_name == 'mcp_request_approval':
                task = self._resolve_task(agent, args)
                if task.state in ('pending_approval', 'approved', 'rejected', 'done', 'cancelled'):
                    raise ValueError(f'Task {task.code} is already {task.state}.')
                final_summary = str(args['final_summary']).strip()
                note = str(args.get('note') or '').strip()
                task.write({'final_summary': final_summary})
                task.action_request_human_approval(note=f"Requested by {agent.name}.\n{note}".strip())
                return mcp_protocol.tool_text_result({
                    'task_code': task.code,
                    'state': task.state,
                    'message': 'Task submitted for Human Approval in Odoo.',
                })

        # 3. Human-in-the-Loop ERP Write Proposal Tool
        if tool_name == 'mcp_propose_record_write':
            if not agent.allow_write_proposals:
                raise PermissionError(f'Write proposals are disabled for "{agent.slug}".')
            target_model = str(args.get('target_model') or '').strip()
            self._assert_model_allowed(agent, target_model)
            operation = str(args.get('operation') or '').strip()
            if operation not in ('create', 'write'):
                raise ValueError('operation must be "create" or "write".')
            target_res_id = int(args.get('target_res_id') or 0)
            if operation == 'write' and not target_res_id:
                raise ValueError('target_res_id is required when operation is "write".')
            values = args.get('values')
            if not isinstance(values, dict) or not values:
                raise ValueError('values must be a non-empty JSON object.')

            task_id = False
            if args.get('task_code'):
                task = agent.env['oddo.mcp.task'].search([
                    ('code', '=', str(args['task_code']).strip()),
                    ('company_id', '=', agent.company_id.id),
                ], limit=1)
                task_id = task.id if task else False

            proposal = agent.env['oddo.mcp.proposal'].create({
                'name': str(args['name']).strip(),
                'task_id': task_id,
                'agent_id': agent.id,
                'company_id': agent.company_id.id,
                'target_model': target_model,
                'operation': operation,
                'target_res_id': target_res_id,
                'values_json': mcp_protocol.dumps_json(values),
                'reason': str(args.get('reason') or '').strip(),
                'state': 'pending',
            })
            approver = agent._get_approver()
            if approver:
                proposal.activity_schedule(
                    'mail.mail_activity_data_todo',
                    user_id=approver.id,
                    summary=f'Approve AI ERP Write: {proposal.name}',
                    note=f'Agent: {agent.name}\nModel: {target_model} ({operation})\nReason: {proposal.reason}',
                )
            return mcp_protocol.tool_text_result({
                'proposal_id': proposal.id,
                'state': 'pending',
                'message': (
                    'Write proposal recorded in Odoo Human Approval queue. '
                    'No ERP records were modified yet; wait for a human manager to approve and execute it.'
                ),
            })

        raise KeyError(tool_name)

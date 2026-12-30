# -*- coding: utf-8 -*-
"""Pure-Python MCP Streamable HTTP (JSON-RPC 2.0) protocol helpers & schemas.

This module has zero Odoo runtime imports so it can be unit-tested standalone
as well as imported by the Odoo 18 HTTP controller.
"""
import datetime
import json

SUPPORTED_PROTOCOL_VERSIONS = (
    '2025-06-18',
    '2025-03-26',
    '2024-11-05',
)
DEFAULT_PROTOCOL_VERSION = '2025-06-18'

SAFE_DOMAIN_LOGICAL_OPS = {'&', '|', '!'}
SAFE_DOMAIN_OPERATORS = {
    '=', '!=', '>', '>=', '<', '<=',
    'like', 'ilike', 'not like', 'not ilike', '=like', '=ilike',
    'in', 'not in', 'child_of', 'parent_of',
}


def negotiate_protocol_version(requested_version):
    if requested_version in SUPPORTED_PROTOCOL_VERSIONS:
        return requested_version
    return DEFAULT_PROTOCOL_VERSION


def json_default_serializer(obj):
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return f"<bytes len={len(obj)}>"
    return str(obj)


def dumps_json(payload):
    return json.dumps(payload, default=json_default_serializer, ensure_ascii=False)


def jsonrpc_result(req_id, result):
    return {
        'jsonrpc': '2.0',
        'id': req_id,
        'result': result,
    }


def jsonrpc_error(req_id, code, message, data=None):
    err = {
        'code': code,
        'message': message,
    }
    if data is not None:
        err['data'] = data
    return {
        'jsonrpc': '2.0',
        'id': req_id,
        'error': err,
    }


def tool_text_result(payload, is_error=False):
    text = payload if isinstance(payload, str) else dumps_json(payload)
    res = {
        'content': [
            {
                'type': 'text',
                'text': text,
            }
        ]
    }
    if is_error:
        res['isError'] = True
    return res


def validate_odoo_domain(domain):
    """Validate and normalize an Odoo search domain from untrusted JSON."""
    if domain is None:
        return []
    if not isinstance(domain, list):
        raise ValueError('domain must be a JSON array.')
    normalized = []
    for item in domain:
        if isinstance(item, str):
            if item not in SAFE_DOMAIN_LOGICAL_OPS:
                raise ValueError(f'Unsupported logical operator in domain: {item!r}')
            normalized.append(item)
        elif isinstance(item, (list, tuple)) and len(item) == 3:
            field_name, operator, value = item
            if not isinstance(field_name, str) or not field_name.strip():
                raise ValueError('Domain field name must be a non-empty string.')
            if operator not in SAFE_DOMAIN_OPERATORS:
                raise ValueError(f'Unsupported domain operator: {operator!r}')
            normalized.append((field_name, operator, value))
        else:
            raise ValueError(f'Invalid domain leaf: {item!r}')
    return normalized


def validate_field_path(path, model_name, fields_lookup, allowed_models):
    """Reject dotted paths that reach into models outside the whitelist.

    fields_lookup(model) returns {field_name: comodel_name_or_None}.
    """
    parts = str(path).split('.')
    current = model_name
    for index, name in enumerate(parts):
        model_fields = fields_lookup(current)
        if name not in model_fields:
            raise ValueError(f'Unknown field "{name}" on model "{current}".')
        if index == len(parts) - 1:
            return
        comodel = model_fields[name]
        if not comodel or comodel not in allowed_models:
            raise PermissionError(f'Field path "{path}" reaches a model that is not whitelisted.')
        current = comodel


def build_tool_definitions(allow_erp_read=True, allow_collaboration=True, allow_write_proposals=True):
    """Return MCP tool definitions enabled for a given agent profile."""
    tools = []

    if allow_erp_read:
        tools.extend([
            {
                'name': 'odoo_list_models',
                'description': 'List all Odoo ERP models that this MCP connection is whitelisted to inspect or query.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {},
                    'additionalProperties': False,
                },
            },
            {
                'name': 'odoo_get_fields',
                'description': 'Inspect field names, types, labels, and relations of a whitelisted Odoo model.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'model': {
                            'type': 'string',
                            'description': 'Technical Odoo model name (e.g. res.partner, sale.order, project.project).',
                        },
                        'search': {
                            'type': 'string',
                            'description': 'Optional substring filter on field name or label.',
                        },
                    },
                    'required': ['model'],
                    'additionalProperties': False,
                },
            },
            {
                'name': 'odoo_search_read',
                'description': 'Safely search and read records from a whitelisted Odoo model respecting Odoo ACLs and record limits.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'model': {
                            'type': 'string',
                            'description': 'Technical Odoo model name.',
                        },
                        'domain': {
                            'type': 'array',
                            'description': 'Odoo search domain as JSON array, e.g. [["active", "=", true]].',
                            'default': [],
                        },
                        'fields': {
                            'type': 'array',
                            'items': {'type': 'string'},
                            'description': 'List of field names to fetch. Keep concise to save tokens.',
                        },
                        'limit': {
                            'type': 'integer',
                            'description': 'Maximum records to return (capped by agent max_records_per_query).',
                            'default': 20,
                        },
                        'offset': {
                            'type': 'integer',
                            'description': 'Record offset for pagination.',
                            'default': 0,
                        },
                        'order': {
                            'type': 'string',
                            'description': 'Optional sort order, e.g. "create_date desc".',
                        },
                    },
                    'required': ['model'],
                    'additionalProperties': False,
                },
            },
            {
                'name': 'odoo_read_group',
                'description': 'Aggregate and group records on a whitelisted Odoo model (sums, counts, averages).',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'model': {'type': 'string'},
                        'domain': {'type': 'array', 'default': []},
                        'fields': {
                            'type': 'array',
                            'items': {'type': 'string'},
                            'description': 'Fields to aggregate, e.g. ["amount_total:sum"].',
                        },
                        'groupby': {
                            'type': 'array',
                            'items': {'type': 'string'},
                            'description': 'Fields to group by, e.g. ["state"].',
                        },
                        'limit': {'type': 'integer', 'default': 50},
                    },
                    'required': ['model', 'fields', 'groupby'],
                    'additionalProperties': False,
                },
            },
        ])

    if allow_collaboration:
        tools.extend([
            {
                'name': 'mcp_list_agents',
                'description': 'List active AI agents registered in ODDO MCP Center (e.g. gemini, claude, gpt) and their collaboration roles.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {},
                    'additionalProperties': False,
                },
            },
            {
                'name': 'mcp_list_tasks',
                'description': 'List multi-AI collaboration tasks in ODDO MCP Center.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'state': {
                            'type': 'string',
                            'description': 'Optional status filter: draft, in_progress, waiting_review, disputed, pending_approval, approved, done.',
                        },
                        'assigned_to_me': {
                            'type': 'boolean',
                            'description': 'If true, only return tasks where this agent is current_agent or in assigned_agents.',
                            'default': False,
                        },
                        'limit': {'type': 'integer', 'default': 20},
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'mcp_get_task_context',
                'description': 'Fetch the full Shared Context, objective brief, previous AI steps (Gemini/Claude/GPT), and pending proposals for a collaboration task.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'task_code': {
                            'type': 'string',
                            'description': 'Task code such as MCP-2026-0001.',
                        },
                        'task_id': {
                            'type': 'integer',
                            'description': 'Numeric task ID (alternative to task_code).',
                        },
                    },
                    'additionalProperties': False,
                },
            },
            {
                'name': 'mcp_create_task',
                'description': 'Create a new multi-AI collaboration task in ODDO MCP Center so Gemini, Claude, and GPT can work together.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'name': {'type': 'string', 'description': 'Task title.'},
                        'brief': {'type': 'string', 'description': 'Detailed goal, scope, and expected deliverables.'},
                        'assigned_agents': {
                            'type': 'array',
                            'items': {'type': 'string'},
                            'description': 'List of agent slugs to participate, e.g. ["gpt", "claude", "gemini"].',
                        },
                        'shared_context': {
                            'type': 'object',
                            'description': 'Initial structured JSON context shared across agents.',
                        },
                        'source_model': {'type': 'string', 'description': 'Optional related Odoo model.'},
                        'source_res_id': {'type': 'integer', 'description': 'Optional related Odoo record ID.'},
                    },
                    'required': ['name', 'brief'],
                    'additionalProperties': False,
                },
            },
            {
                'name': 'mcp_submit_step',
                'description': 'Submit your analysis, review, or deliverable to a shared task, optionally handing off to another AI agent or flagging a disagreement for 3rd-party AI review.',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'task_code': {'type': 'string'},
                        'task_id': {'type': 'integer'},
                        'step_type': {
                            'type': 'string',
                            'enum': ['analysis', 'review', 'deliverable', 'handoff', 'dispute'],
                            'default': 'analysis',
                        },
                        'summary': {'type': 'string', 'description': 'Short 1-line summary of this step.'},
                        'content': {'type': 'string', 'description': 'Detailed markdown/text analysis or deliverable.'},
                        'structured_output': {
                            'type': 'object',
                            'description': 'Optional structured JSON data to merge or record.',
                        },
                        'context_patch': {
                            'type': 'object',
                            'description': 'Optional key-value updates merged into the task shared_context.',
                        },
                        'handoff_to': {
                            'type': 'string',
                            'description': 'Optional agent slug to hand off the next step to (e.g. "claude", "gemini", "gpt").',
                        },
                        'input_tokens': {'type': 'integer', 'default': 0},
                        'output_tokens': {'type': 'integer', 'default': 0},
                        'estimated_cost_usd': {'type': 'number', 'default': 0.0},
                    },
                    'required': ['summary', 'content'],
                    'additionalProperties': False,
                },
            },
            {
                'name': 'mcp_request_approval',
                'description': 'Submit a collaboration task and its final deliverable for Human Approval inside Odoo (creates a To-Do activity for the human owner).',
                'inputSchema': {
                    'type': 'object',
                    'properties': {
                        'task_code': {'type': 'string'},
                        'task_id': {'type': 'integer'},
                        'final_summary': {'type': 'string', 'description': 'Consolidated final deliverable or decision summary for human review.'},
                        'note': {'type': 'string', 'description': 'Optional note highlighting risks or decisions needed.'},
                    },
                    'required': ['final_summary'],
                    'additionalProperties': False,
                },
            },
        ])

    if allow_write_proposals:
        tools.append({
            'name': 'mcp_propose_record_write',
            'description': 'Propose creating or updating an Odoo ERP record on a whitelisted model. Changes are NEVER applied directly; they enter a Human Approval queue in Odoo.',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'name': {'type': 'string', 'description': 'Short description of the proposed change.'},
                    'target_model': {'type': 'string', 'description': 'Whitelisted Odoo model name.'},
                    'operation': {
                        'type': 'string',
                        'enum': ['create', 'write'],
                        'description': 'Whether to create a new record or update an existing one.',
                    },
                    'target_res_id': {
                        'type': 'integer',
                        'description': 'Record ID to update (required when operation is "write").',
                    },
                    'values': {
                        'type': 'object',
                        'description': 'Field dictionary to create/write.',
                    },
                    'reason': {'type': 'string', 'description': 'Business justification for the human approver.'},
                    'task_code': {'type': 'string', 'description': 'Optional related MCP task code.'},
                },
                'required': ['name', 'target_model', 'operation', 'values', 'reason'],
                'additionalProperties': False,
            },
        })

    return tools


def dispatch_jsonrpc_message(
    message,
    server_name,
    server_version,
    tools_provider,
    tool_executor,
):
    """Dispatch a single JSON-RPC 2.0 MCP message.

    Returns a tuple: (http_status, response_dict_or_None, protocol_version_str)
    """
    if not isinstance(message, dict) or message.get('jsonrpc') != '2.0':
        return (
            400,
            jsonrpc_error(None, -32600, 'Invalid Request: expected JSON-RPC 2.0 object.'),
            DEFAULT_PROTOCOL_VERSION,
        )

    method = message.get('method')
    req_id = message.get('id')
    params = message.get('params') or {}

    if not isinstance(method, str) or not method:
        return (
            400,
            jsonrpc_error(req_id, -32600, 'Invalid Request: missing method.'),
            DEFAULT_PROTOCOL_VERSION,
        )

    # JSON-RPC Notifications (no "id") return 202 Accepted with empty body per Streamable HTTP spec
    if 'id' not in message or (method.startswith('notifications/') and req_id is None):
        return (202, None, DEFAULT_PROTOCOL_VERSION)

    if method == 'initialize':
        requested_ver = params.get('protocolVersion') if isinstance(params, dict) else None
        negotiated = negotiate_protocol_version(requested_ver)
        result = {
            'protocolVersion': negotiated,
            'capabilities': {
                'tools': {
                    'listChanged': False,
                },
            },
            'serverInfo': {
                'name': server_name,
                'version': server_version,
            },
            'instructions': (
                'Connected to ODDO MCP Center inside Odoo 18 Community. '
                'Use odoo_* tools for whitelisted read-only ERP queries, mcp_* tools to share context '
                'and hand off work with other AIs (Gemini/Claude/GPT), and mcp_propose_record_write '
                'to submit human-approved ERP changes.'
            ),
        }
        return (200, jsonrpc_result(req_id, result), negotiated)

    if method == 'ping':
        return (200, jsonrpc_result(req_id, {}), DEFAULT_PROTOCOL_VERSION)

    if method == 'tools/list':
        tools = tools_provider()
        return (200, jsonrpc_result(req_id, {'tools': tools}), DEFAULT_PROTOCOL_VERSION)

    if method == 'tools/call':
        if not isinstance(params, dict):
            return (
                200,
                jsonrpc_error(req_id, -32602, 'Invalid params: expected object.'),
                DEFAULT_PROTOCOL_VERSION,
            )
        tool_name = params.get('name')
        arguments = params.get('arguments') or {}
        if not tool_name or not isinstance(tool_name, str):
            return (
                200,
                jsonrpc_error(req_id, -32602, 'Invalid params: missing tool name.'),
                DEFAULT_PROTOCOL_VERSION,
            )
        if not isinstance(arguments, dict):
            return (
                200,
                jsonrpc_error(req_id, -32602, 'Invalid params: arguments must be a JSON object.'),
                DEFAULT_PROTOCOL_VERSION,
            )
        try:
            tool_result = tool_executor(tool_name, arguments)
            return (200, jsonrpc_result(req_id, tool_result), DEFAULT_PROTOCOL_VERSION)
        except KeyError as exc:
            return (
                200,
                jsonrpc_error(req_id, -32601, f'Unknown or disabled tool: {exc}'),
                DEFAULT_PROTOCOL_VERSION,
            )
        except Exception as exc:
            return (
                200,
                jsonrpc_result(req_id, tool_text_result(f'Tool execution error: {exc}', is_error=True)),
                DEFAULT_PROTOCOL_VERSION,
            )

    return (
        200,
        jsonrpc_error(req_id, -32601, f'Method not found: {method}'),
        DEFAULT_PROTOCOL_VERSION,
    )

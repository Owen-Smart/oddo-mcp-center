# -*- coding: utf-8 -*-
import hashlib
import hmac
import json
import re
import secrets

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{1,31}$')

# Technical / credential-bearing models that must never be exposed to an AI.
BLOCKED_MODEL_PREFIXES = ('ir.', 'base.', 'bus.', 'oddo.mcp.', 'res.users', 'res.groups', 'payment.provider', 'payment.token')


def is_blocked_model(model_name):
    return (model_name or '').startswith(BLOCKED_MODEL_PREFIXES)


def hash_mcp_token(token):
    """Return SHA-256 hex digest for an MCP API token."""
    return hashlib.sha256((token or '').encode('utf-8')).hexdigest()


def generate_mcp_token(slug='agent'):
    """Generate a high-entropy bearer token prefixed with omcp_<slug>_."""
    safe_slug = re.sub(r'[^a-z0-9]', '', (slug or 'agent').lower())[:12] or 'agent'
    return f"omcp_{safe_slug}_{secrets.token_urlsafe(32)}"


class OddoMcpAgent(models.Model):
    _name = 'oddo.mcp.agent'
    _description = 'ODDO MCP Agent Connection'
    _inherit = ['mail.thread']
    _order = 'sequence, id'

    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True, tracking=True)
    name = fields.Char(string='Connection Name', required=True, tracking=True)
    slug = fields.Char(
        string='Endpoint Slug',
        required=True,
        tracking=True,
        help='URL identifier used in /mcp/v1/<slug> (e.g. gemini, claude, gpt).',
    )
    provider = fields.Selection(
        [
            ('gemini', 'Google Gemini'),
            ('claude', 'Anthropic Claude'),
            ('gpt', 'OpenAI GPT / ChatGPT'),
            ('grok', 'xAI Grok'),
            ('local', 'Local AI / Ollama'),
            ('other', 'Other MCP Client'),
        ],
        string='AI Provider',
        required=True,
        default='other',
        tracking=True,
    )
    model_hint = fields.Char(
        string='Recommended Model',
        help='Informational label for the model expected on this connection (e.g. gemini-2.5-pro, claude-sonnet-4, gpt-5).',
    )
    role_description = fields.Text(
        string='Collaboration Role & Capabilities',
        help='Describe what this AI specializes in when collaborating on shared tasks.',
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        required=True,
    )

    # Authentication & Endpoint
    api_token = fields.Char(
        string='Bearer API Token',
        groups='oddo_mcp_center.group_oddo_mcp_manager',
        copy=False,
        help='Bearer token required in Authorization header (or X-API-Key). Rotate anytime.',
    )
    api_token_hash = fields.Char(
        string='API Token Hash',
        groups='oddo_mcp_center.group_oddo_mcp_manager',
        copy=False,
        index=True,
    )
    token_prefix = fields.Char(
        string='Token Prefix',
        compute='_compute_token_prefix',
        store=True,
    )
    endpoint_url = fields.Char(
        string='MCP Endpoint URL',
        compute='_compute_endpoint_and_config',
    )
    client_config_json = fields.Text(
        string='Client MCP Config (JSON)',
        groups='oddo_mcp_center.group_oddo_mcp_manager',
        compute='_compute_endpoint_and_config',
    )

    # Access Control & Governance
    execution_user_id = fields.Many2one(
        'res.users',
        string='Execution Odoo User',
        tracking=True,
        help='Dedicated Odoo user whose ACLs and Record Rules govern all ERP reads and approved writes. Avoid using Administrator in production.',
    )
    approver_id = fields.Many2one(
        'res.users',
        string='Human Approver',
        tracking=True,
        default=lambda self: self.env.ref('base.user_admin', raise_if_not_found=False),
        help='Person who receives approval to-dos from this AI. Must be an MCP Center Manager.',
    )
    allow_erp_read = fields.Boolean(
        string='Allow ERP Read Tools',
        default=True,
        tracking=True,
        help='Allow odoo_list_models, odoo_get_fields, odoo_search_read, and odoo_read_group on whitelisted models.',
    )
    allow_write_proposals = fields.Boolean(
        string='Allow Write Proposals (HITL)',
        default=True,
        tracking=True,
        help='Allow this AI to submit ERP write proposals that require explicit human approval in Odoo.',
    )
    allow_collaboration = fields.Boolean(
        string='Allow Multi-AI Collaboration Tools',
        default=True,
        tracking=True,
        help='Allow this AI to read shared tasks, submit steps, hand off to other AIs, and request approvals.',
    )
    allowed_model_ids = fields.Many2many(
        'ir.model',
        'oddo_mcp_agent_ir_model_rel',
        'agent_id',
        'model_id',
        string='Allowed ERP Models (Whitelist)',
        groups='oddo_mcp_center.group_oddo_mcp_manager',
        help='Only models listed here can be queried or proposed for writes by this MCP connection.',
    )
    max_records_per_query = fields.Integer(
        string='Max Records / Query',
        default=50,
        help='Upper bound on records returned per search_read call (max 200).',
    )
    rate_limit_per_minute = fields.Integer(
        string='Rate Limit (Calls / Min)',
        default=60,
        tracking=True,
    )
    monthly_budget_usd = fields.Float(
        string='Monthly Budget (USD)',
        default=50.0,
        tracking=True,
        help='Informational only: spend is self-reported by the AI clients and is not enforced.',
    )
    allowed_origins = fields.Char(
        string='Allowed CORS Origins',
        help='Optional comma-separated list of allowed Origin headers for browser-based MCP clients (leave empty for server/CLI clients).',
    )

    # Telemetry
    last_connected_at = fields.Datetime(string='Last Connected', readonly=True)
    audit_log_ids = fields.One2many('oddo.mcp.audit.log', 'agent_id', string='Audit Logs')
    step_ids = fields.One2many('oddo.mcp.step', 'agent_id', string='Collaboration Steps')
    total_calls = fields.Integer(string='Total Calls', compute='_compute_stats')
    total_spend_usd = fields.Float(string='Recorded Spend (USD)', compute='_compute_stats')
    is_admin_user_warning = fields.Boolean(
        string='Admin Execution User Warning',
        compute='_compute_admin_warning',
    )

    _sql_constraints = [
        ('slug_unique', 'unique(slug)', 'The MCP Endpoint Slug must be unique!'),
    ]

    @api.constrains('slug')
    def _check_slug(self):
        for rec in self:
            if not rec.slug or not SLUG_RE.match(rec.slug):
                raise ValidationError(
                    _('Endpoint Slug must be 2–32 lowercase characters matching [a-z0-9_-] and start with a letter or digit.')
                )

    @api.constrains('allowed_model_ids')
    def _check_allowed_models(self):
        for rec in self.sudo():
            blocked = [m for m in rec.allowed_model_ids.mapped('model') if is_blocked_model(m)]
            if blocked:
                raise ValidationError(_('These technical models cannot be exposed to an AI: %s') % ', '.join(blocked))

    @api.constrains('execution_user_id', 'company_id')
    def _check_execution_user(self):
        for rec in self.sudo():
            user = rec.execution_user_id
            if not user:
                continue
            if user._is_superuser() or user.has_group('base.group_system') or user.has_group('base.group_erp_manager'):
                raise ValidationError(_('The Execution Odoo User must not be an administrator. Use a dedicated least-privilege user.'))
            if rec.company_id not in user.company_ids:
                raise ValidationError(_('The Execution Odoo User must have access to the company of the MCP connection.'))

    @api.constrains('approver_id')
    def _check_approver(self):
        for rec in self.sudo():
            if rec.approver_id and not rec.approver_id.has_group('oddo_mcp_center.group_oddo_mcp_manager'):
                raise ValidationError(_('The Human Approver must be an MCP Center Manager.'))

    @api.constrains('max_records_per_query', 'rate_limit_per_minute')
    def _check_limits(self):
        for rec in self:
            if rec.max_records_per_query < 1 or rec.max_records_per_query > 200:
                raise ValidationError(_('Max Records / Query must be between 1 and 200.'))
            if rec.rate_limit_per_minute < 1 or rec.rate_limit_per_minute > 600:
                raise ValidationError(_('Rate Limit (Calls / Min) must be between 1 and 600.'))

    @api.depends('api_token')
    def _compute_token_prefix(self):
        for rec in self:
            token = rec.api_token or ''
            rec.token_prefix = (token[:16] + '...') if len(token) > 16 else (token or '')

    @api.depends('execution_user_id')
    def _compute_admin_warning(self):
        for rec in self:
            user = rec.execution_user_id
            rec.is_admin_user_warning = bool(
                user and (user._is_superuser() or user.has_group('base.group_system'))
            )

    @api.depends('slug', 'provider', 'api_token')
    def _compute_endpoint_and_config(self):
        base_url = (
            self.env['ir.config_parameter'].sudo().get_param('web.base.url', 'https://www.wasaverse.zone')
            or 'https://www.wasaverse.zone'
        ).rstrip('/')
        is_manager = self.env.user.has_group('oddo_mcp_center.group_oddo_mcp_manager')
        for rec in self:
            slug = rec.slug or 'agent'
            url = f"{base_url}/mcp/v1/{slug}"
            rec.endpoint_url = url
            if not is_manager:
                rec.client_config_json = ''
                continue
            token_display = rec.api_token or '<CLICK_ROTATE_TOKEN_TO_GENERATE>'
            server_key = f"oddo-mcp-{slug}"
            config = {
                'mcpServers': {
                    server_key: {
                        'type': 'http',
                        'url': url,
                        'headers': {
                            'Authorization': f'Bearer {token_display}',
                        },
                    }
                }
            }
            rec.client_config_json = json.dumps(config, indent=2, ensure_ascii=False)

    def _compute_stats(self):
        AuditLog = self.env['oddo.mcp.audit.log'].sudo()
        Step = self.env['oddo.mcp.step'].sudo()
        for rec in self:
            rec.total_calls = AuditLog.search_count([('agent_id', '=', rec.id)])
            steps = Step.search([('agent_id', '=', rec.id)])
            rec.total_spend_usd = sum(steps.mapped('estimated_cost_usd'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            slug = (vals.get('slug') or 'agent').strip().lower()
            vals['slug'] = slug
            if not vals.get('api_token'):
                token = generate_mcp_token(slug)
                vals['api_token'] = token
                vals['api_token_hash'] = hash_mcp_token(token)
            elif not vals.get('api_token_hash'):
                vals['api_token_hash'] = hash_mcp_token(vals['api_token'])
        return super().create(vals_list)

    def write(self, vals):
        if 'slug' in vals and vals['slug']:
            vals['slug'] = vals['slug'].strip().lower()
        if 'api_token' in vals and vals['api_token']:
            vals['api_token_hash'] = hash_mcp_token(vals['api_token'])
        return super().write(vals)

    def action_rotate_token(self):
        self.ensure_one()
        new_token = generate_mcp_token(self.slug)
        self.write({
            'api_token': new_token,
            'api_token_hash': hash_mcp_token(new_token),
        })
        self.message_post(body=_('MCP Bearer API Token was rotated by %s.') % self.env.user.name)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('API Token Rotated'),
                'message': _('A new Bearer token has been generated. Update your %s MCP client configuration.') % self.name,
                'type': 'success',
                'sticky': False,
            },
        }

    def verify_bearer_token(self, provided_token):
        """Constant-time verification of an incoming Bearer token."""
        self.ensure_one()
        if not provided_token or not self.api_token_hash:
            return False
        candidate_hash = hash_mcp_token(provided_token)
        return hmac.compare_digest(candidate_hash, self.api_token_hash)

    def get_allowed_model_names(self):
        self.ensure_one()
        return {m for m in self.sudo().allowed_model_ids.mapped('model') if not is_blocked_model(m)}

    def _get_approver(self):
        """Human who reviews this AI's requests; falls back to the main administrator."""
        self.ensure_one()
        user = self.sudo().approver_id
        if user and user.active and user.has_group('oddo_mcp_center.group_oddo_mcp_manager'):
            return user
        return self.env.ref('base.user_admin').sudo()

    def is_origin_allowed(self, origin):
        self.ensure_one()
        if not origin:
            return True
        if not self.allowed_origins:
            return True
        allowed = [o.strip().rstrip('/') for o in self.allowed_origins.split(',') if o.strip()]
        if '*' in allowed:
            return True
        return origin.strip().rstrip('/') in allowed

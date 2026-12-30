# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models


class OddoMcpAuditLog(models.Model):
    _name = 'oddo.mcp.audit.log'
    _description = 'ODDO MCP Audit Log'
    _order = 'create_date desc, id desc'

    agent_id = fields.Many2one(
        'oddo.mcp.agent',
        string='AI Agent',
        ondelete='set null',
        index=True,
    )
    agent_slug = fields.Char(string='Requested Slug', index=True)
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
    )
    method = fields.Char(string='JSON-RPC Method', index=True)
    tool_name = fields.Char(string='Tool Name', index=True)
    status = fields.Selection(
        [
            ('ok', 'Success'),
            ('error', 'Error'),
            ('denied', 'Denied / Rate Limited'),
        ],
        string='Status',
        default='ok',
        required=True,
        index=True,
    )
    protocol_version = fields.Char(string='MCP Protocol Version')
    client_name = fields.Char(string='Client Info')
    remote_ip = fields.Char(string='Remote IP')
    duration_ms = fields.Integer(string='Duration (ms)', default=0)
    request_params = fields.Text(string='Request Params')
    response_summary = fields.Text(string='Response Summary')
    error_message = fields.Text(string='Error Message')

    @api.autovacuum
    def _gc_audit_logs(self):
        """Drop entries older than oddo_mcp_center.audit_retention_days (default 180)."""
        param = self.env['ir.config_parameter'].sudo().get_param('oddo_mcp_center.audit_retention_days', '180')
        try:
            days = max(int(param), 1)
        except (TypeError, ValueError):
            days = 180
        limit_date = fields.Datetime.now() - timedelta(days=days)
        self.sudo().search([('create_date', '<', limit_date)], limit=10000).unlink()

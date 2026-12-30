# -*- coding: utf-8 -*-
import json

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class OddoMcpStep(models.Model):
    _name = 'oddo.mcp.step'
    _description = 'ODDO MCP Collaboration Step'
    _order = 'round_number asc, id asc'

    task_id = fields.Many2one(
        'oddo.mcp.task',
        string='Task',
        required=True,
        ondelete='cascade',
        index=True,
    )
    round_number = fields.Integer(string='Round', required=True, default=1)
    agent_id = fields.Many2one(
        'oddo.mcp.agent',
        string='AI Agent',
        ondelete='set null',
    )
    step_type = fields.Selection(
        [
            ('analysis', 'Analysis / Draft'),
            ('review', 'Cross-Review'),
            ('deliverable', 'Deliverable'),
            ('handoff', 'Handoff'),
            ('dispute', 'Disagreement / Escalation'),
            ('human_feedback', 'Human Feedback'),
        ],
        string='Step Type',
        default='analysis',
        required=True,
    )
    summary = fields.Char(string='Summary', required=True)
    content = fields.Text(string='Detailed Output')
    structured_output_json = fields.Text(
        string='Structured Output (JSON)',
        default='{}',
    )
    handoff_to_agent_id = fields.Many2one(
        'oddo.mcp.agent',
        string='Handoff To Agent',
        ondelete='set null',
    )
    input_tokens = fields.Integer(string='Input Tokens', default=0)
    output_tokens = fields.Integer(string='Output Tokens', default=0)
    estimated_cost_usd = fields.Float(string='Estimated Cost (USD)', default=0.0, digits=(12, 6))

    @api.constrains('structured_output_json')
    def _check_structured_output_json(self):
        for rec in self:
            if rec.structured_output_json:
                try:
                    json.loads(rec.structured_output_json)
                except json.JSONDecodeError as exc:
                    raise ValidationError(_('Invalid JSON in Structured Output: %s') % exc)

    def get_structured_output(self):
        self.ensure_one()
        try:
            return json.loads(self.structured_output_json or '{}')
        except Exception:
            return {}

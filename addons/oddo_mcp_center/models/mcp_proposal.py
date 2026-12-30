# -*- coding: utf-8 -*-
import json

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class OddoMcpProposal(models.Model):
    _name = 'oddo.mcp.proposal'
    _description = 'ODDO MCP Human-Approved ERP Write Proposal'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'create_date desc, id desc'

    name = fields.Char(string='Proposal Summary', required=True, tracking=True)
    task_id = fields.Many2one(
        'oddo.mcp.task',
        string='Related Task',
        ondelete='set null',
        tracking=True,
    )
    agent_id = fields.Many2one(
        'oddo.mcp.agent',
        string='Proposing AI Agent',
        required=True,
        ondelete='restrict',
        tracking=True,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        required=True,
    )
    target_model = fields.Char(string='Target Odoo Model', required=True, tracking=True)
    operation = fields.Selection(
        [
            ('create', 'Create Record'),
            ('write', 'Update Existing Record'),
        ],
        string='Operation',
        required=True,
        default='write',
        tracking=True,
    )
    target_res_id = fields.Integer(
        string='Target Record ID',
        help='Required when operation is Update Existing Record.',
    )
    values_json = fields.Text(
        string='Proposed Field Values (JSON)',
        required=True,
        default='{}',
    )
    reason = fields.Text(string='AI Justification / Reason', tracking=True)
    state = fields.Selection(
        [
            ('pending', 'Pending Approval'),
            ('executed', 'Approved & Executed'),
            ('rejected', 'Rejected'),
            ('failed', 'Execution Failed'),
        ],
        string='Status',
        default='pending',
        required=True,
        tracking=True,
    )
    approver_id = fields.Many2one('res.users', string='Reviewed By', readonly=True)
    approved_at = fields.Datetime(string='Reviewed At', readonly=True)
    execution_result = fields.Text(string='Execution Result', readonly=True)

    @api.constrains('values_json')
    def _check_values_json(self):
        for rec in self:
            try:
                parsed = json.loads(rec.values_json or '{}')
                if not isinstance(parsed, dict):
                    raise ValidationError(_('Proposed Field Values must be a JSON object ({}).'))
            except json.JSONDecodeError as exc:
                raise ValidationError(_('Invalid JSON in Proposed Field Values: %s') % exc)

    def action_approve_and_execute(self):
        """Approve and execute the proposed ERP write strictly under the agent's execution_user_id."""
        for rec in self:
            if rec.state != 'pending':
                raise UserError(_('Only pending proposals can be approved and executed.'))
            agent = rec.agent_id
            if not agent.execution_user_id:
                raise UserError(
                    _('Agent "%s" does not have an Execution Odoo User configured. Assign one before executing writes.')
                    % agent.name
                )
            allowed_models = agent.get_allowed_model_names()
            if rec.target_model not in allowed_models:
                raise UserError(
                    _('Model "%s" is not in the Allowed ERP Models whitelist for agent "%s".')
                    % (rec.target_model, agent.name)
                )
            if rec.target_model not in self.env:
                raise UserError(_('Model "%s" does not exist in this Odoo database.') % rec.target_model)

            vals = json.loads(rec.values_json or '{}')
            exec_env = self.env(user=agent.execution_user_id.id)
            target_model = exec_env[rec.target_model]

            try:
                if rec.operation == 'create':
                    created = target_model.create(vals)
                    result_text = json.dumps({'created_id': created.id, 'display_name': created.display_name}, ensure_ascii=False)
                elif rec.operation == 'write':
                    if not rec.target_res_id:
                        raise UserError(_('Target Record ID is required for write operations.'))
                    target_record = target_model.browse(rec.target_res_id)
                    if not target_record.exists():
                        raise UserError(_('Record %s(%s) does not exist.') % (rec.target_model, rec.target_res_id))
                    target_record.write(vals)
                    result_text = json.dumps({'updated_id': target_record.id, 'display_name': target_record.display_name}, ensure_ascii=False)
                else:
                    raise UserError(_('Unsupported operation: %s') % rec.operation)

                rec.write({
                    'state': 'executed',
                    'approver_id': self.env.user.id,
                    'approved_at': fields.Datetime.now(),
                    'execution_result': result_text,
                })
                rec.message_post(
                    body=_('Proposal approved by %s and executed as user %s. Result: %s')
                    % (self.env.user.name, agent.execution_user_id.name, result_text)
                )
                rec.activity_feedback(['mail.mail_activity_data_todo'])
            except Exception as exc:
                rec.write({
                    'state': 'failed',
                    'approver_id': self.env.user.id,
                    'approved_at': fields.Datetime.now(),
                    'execution_result': str(exc),
                })
                rec.message_post(body=_('Execution failed after approval: %s') % exc)
                raise

    def action_reject(self):
        for rec in self:
            if rec.state != 'pending':
                raise UserError(_('Only pending proposals can be rejected.'))
            rec.write({
                'state': 'rejected',
                'approver_id': self.env.user.id,
                'approved_at': fields.Datetime.now(),
            })
            rec.message_post(body=_('Proposal rejected by %s.') % self.env.user.name)
            rec.activity_feedback(['mail.mail_activity_data_todo'])

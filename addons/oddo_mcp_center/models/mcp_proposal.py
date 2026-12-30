# -*- coding: utf-8 -*-
import json

import psycopg2

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


# What the human reviews must be exactly what gets executed.
PROTECTED_FIELDS = {
    'agent_id', 'company_id', 'target_model', 'operation', 'target_res_id', 'values_json',
    'state', 'approver_id', 'approved_at', 'execution_result',
}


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

    def write(self, vals):
        if not self.env.su and PROTECTED_FIELDS.intersection(vals):
            raise UserError(_('Proposal content and status can only change through Approve or Reject.'))
        return super().write(vals)

    def _check_reviewer(self):
        # Buttons are hidden in the view, but methods stay callable over RPC.
        if not self.env.user.has_group('oddo_mcp_center.group_oddo_mcp_manager'):
            raise AccessError(_('Only MCP Center Managers can review AI write proposals.'))
        self.check_access('write')

    def _execute_values(self):
        """Apply the proposal with the rights of the agent's execution user (never sudo)."""
        self.ensure_one()
        agent = self.sudo().agent_id
        if not agent.active or not agent.allow_write_proposals:
            raise UserError(_('Write proposals are disabled for agent "%s".') % agent.name)
        user = agent.execution_user_id
        if not user or not user.active:
            raise UserError(_('Agent "%s" does not have an active Execution Odoo User.') % agent.name)
        if self.target_model not in agent.get_allowed_model_names() or self.target_model not in self.env:
            raise UserError(
                _('Model "%s" is not in the Allowed ERP Models whitelist for agent "%s".')
                % (self.target_model, agent.name)
            )
        exec_env = self.env(user=user.id, su=False, context={
            'lang': user.lang,
            'tz': user.tz,
            'allowed_company_ids': [agent.company_id.id],
        })
        target = exec_env[self.target_model]
        vals = json.loads(self.values_json or '{}')
        if self.operation == 'create':
            record = target.create(vals)
            return json.dumps({'created_id': record.id, 'display_name': record.display_name}, ensure_ascii=False)
        record = target.browse(self.target_res_id).exists() if self.target_res_id else target
        if not record:
            raise UserError(_('Record %s(%s) does not exist.') % (self.target_model, self.target_res_id))
        record.write(vals)
        return json.dumps({'updated_id': record.id, 'display_name': record.display_name}, ensure_ascii=False)

    def action_approve_and_execute(self):
        self._check_reviewer()
        for rec in self:
            if rec.state != 'pending':
                raise UserError(_('Only pending proposals can be approved and executed.'))
            try:
                # The savepoint undoes a half-applied write while keeping the "failed" status.
                with self.env.cr.savepoint():
                    result_text = rec._execute_values()
                state = 'executed'
            except psycopg2.OperationalError:
                raise  # concurrency error: let Odoo retry the whole request
            except Exception as exc:
                result_text = str(exc)
                state = 'failed'
            rec._close_review(state, result_text)

    def action_reject(self):
        self._check_reviewer()
        for rec in self:
            if rec.state != 'pending':
                raise UserError(_('Only pending proposals can be rejected.'))
            rec._close_review('rejected', '')

    def _close_review(self, state, result_text):
        self.ensure_one()
        rec = self.sudo()
        rec.write({
            'state': state,
            'approver_id': self.env.user.id,
            'approved_at': fields.Datetime.now(),
            'execution_result': result_text,
        })
        rec.message_post(body=_('Reviewed by %s. Status: %s. %s') % (self.env.user.name, state, result_text))
        rec.activity_feedback(['mail.mail_activity_data_todo'])

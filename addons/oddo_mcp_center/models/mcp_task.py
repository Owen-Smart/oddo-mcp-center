# -*- coding: utf-8 -*-
import json

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class OddoMcpTask(models.Model):
    _name = 'oddo.mcp.task'
    _description = 'ODDO MCP Collaboration Task (Shared Context)'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'create_date desc, id desc'

    code = fields.Char(
        string='Task Code',
        readonly=True,
        copy=False,
        default=lambda self: _('New'),
    )
    name = fields.Char(string='Task Title', required=True, tracking=True)
    brief = fields.Text(
        string='Objective & Prompt Brief',
        required=True,
        tracking=True,
        help='Clear goal, deliverables, and constraints shared with Gemini, Claude, and GPT.',
    )
    shared_context_json = fields.Text(
        string='Shared Context (JSON)',
        default='{}',
        help='Structured key-value context shared across all participating AI agents.',
    )
    trigger_type = fields.Selection(
        [
            ('manual', 'Manual Request'),
            ('event', 'Odoo Event Trigger'),
            ('threshold', 'Metric Threshold Trigger'),
            ('schedule', 'Scheduled Analysis'),
            ('handoff', 'Upstream Task Handoff'),
            ('disagreement', 'Cross-Review / Disagreement'),
        ],
        string='Trigger Type',
        default='manual',
        required=True,
        tracking=True,
    )
    source_model = fields.Char(
        string='Source Odoo Model',
        help='Optional Odoo model linked to this task (e.g. project.project, crm.lead, sale.order).',
    )
    source_res_id = fields.Integer(string='Source Record ID')
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        default=lambda self: self.env.company,
        required=True,
    )
    owner_id = fields.Many2one(
        'res.users',
        string='Human Owner / Approver',
        default=lambda self: self.env.user,
        tracking=True,
    )

    assigned_agent_ids = fields.Many2many(
        'oddo.mcp.agent',
        'oddo_mcp_task_agent_rel',
        'task_id',
        'agent_id',
        string='Participating AI Agents',
    )
    current_agent_id = fields.Many2one(
        'oddo.mcp.agent',
        string='Current Active Agent',
        tracking=True,
        help='The AI agent currently expected to work on the next step.',
    )
    reviewer_agent_id = fields.Many2one(
        'oddo.mcp.agent',
        string='3rd-Party Reviewer Agent',
        tracking=True,
        help='Optional third AI assigned to arbitrate disagreements or perform final review.',
    )

    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('in_progress', 'In Progress'),
            ('waiting_review', 'Waiting AI Cross-Review'),
            ('disputed', 'Disputed (Needs 3rd AI)'),
            ('pending_approval', 'Pending Human Approval'),
            ('approved', 'Approved'),
            ('rejected', 'Rejected'),
            ('done', 'Done'),
            ('cancelled', 'Cancelled'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
    )
    max_rounds = fields.Integer(
        string='Max Collaboration Rounds',
        default=6,
        help='Loop protection: maximum number of AI steps allowed on this task.',
    )
    current_round = fields.Integer(
        string='Completed Rounds',
        compute='_compute_metrics',
        store=True,
    )
    step_ids = fields.One2many('oddo.mcp.step', 'task_id', string='Collaboration Steps')
    proposal_ids = fields.One2many('oddo.mcp.proposal', 'task_id', string='ERP Write Proposals')
    final_summary = fields.Text(string='Final Deliverable / Summary', tracking=True)
    approval_note = fields.Text(string='Human Approval Note', tracking=True)

    total_tokens = fields.Integer(string='Total Tokens', compute='_compute_metrics', store=True)
    total_cost_usd = fields.Float(string='Estimated Cost (USD)', compute='_compute_metrics', store=True)

    @api.constrains('shared_context_json')
    def _check_shared_context_json(self):
        for rec in self:
            if rec.shared_context_json:
                try:
                    parsed = json.loads(rec.shared_context_json)
                    if not isinstance(parsed, dict):
                        raise ValidationError(_('Shared Context (JSON) must be a JSON object ({}).'))
                except json.JSONDecodeError as exc:
                    raise ValidationError(_('Invalid JSON in Shared Context: %s') % exc)

    @api.constrains('max_rounds')
    def _check_max_rounds(self):
        for rec in self:
            if rec.max_rounds < 1 or rec.max_rounds > 50:
                raise ValidationError(_('Max Collaboration Rounds must be between 1 and 50.'))

    @api.depends('step_ids', 'step_ids.input_tokens', 'step_ids.output_tokens', 'step_ids.estimated_cost_usd')
    def _compute_metrics(self):
        for rec in self:
            rec.current_round = len(rec.step_ids)
            rec.total_tokens = sum(s.input_tokens + s.output_tokens for s in rec.step_ids)
            rec.total_cost_usd = sum(s.estimated_cost_usd for s in rec.step_ids)

    @api.model_create_multi
    def create(self, vals_list):
        seq = self.env['ir.sequence']
        for vals in vals_list:
            if vals.get('code', _('New')) == _('New'):
                vals['code'] = seq.next_by_code('oddo.mcp.task') or _('New')
        return super().create(vals_list)

    def action_start(self):
        for rec in self:
            if not rec.current_agent_id and rec.assigned_agent_ids:
                rec.current_agent_id = rec.assigned_agent_ids[0]
            rec.state = 'in_progress'
            rec.message_post(body=_('Collaboration task started. Current agent: %s') % (rec.current_agent_id.name or _('Unassigned')))

    def action_request_human_approval(self, note=''):
        for rec in self:
            rec.state = 'pending_approval'
            msg = _('Task submitted for Human Approval.')
            if note:
                msg += f"\n\n{note}"
            rec.message_post(body=msg)
            if rec.owner_id:
                rec.activity_schedule(
                    'mail.mail_activity_data_todo',
                    user_id=rec.owner_id.id,
                    summary=_('MCP Task Approval Needed: %s') % rec.code,
                    note=note or rec.final_summary or rec.brief,
                )

    def action_approve(self):
        for rec in self:
            if rec.state not in ('pending_approval', 'waiting_review', 'disputed', 'in_progress'):
                raise UserError(_('Only active or pending tasks can be approved.'))
            rec.state = 'approved'
            rec.message_post(body=_('Task approved by %s.') % self.env.user.name)
            rec.activity_feedback(['mail.mail_activity_data_todo'])

    def action_reject(self):
        for rec in self:
            rec.state = 'rejected'
            rec.message_post(body=_('Task rejected by %s.') % self.env.user.name)
            rec.activity_feedback(['mail.mail_activity_data_todo'])

    def action_mark_done(self):
        for rec in self:
            rec.state = 'done'
            rec.message_post(body=_('Task marked as Done by %s.') % self.env.user.name)

    def action_cancel(self):
        for rec in self:
            rec.state = 'cancelled'

    def action_reset_draft(self):
        for rec in self:
            rec.state = 'draft'

    def to_shared_context_dict(self):
        """Serialize full shared context + step history for MCP tools."""
        self.ensure_one()
        try:
            shared_ctx = json.loads(self.shared_context_json or '{}')
        except Exception:
            shared_ctx = {}
        return {
            'id': self.id,
            'code': self.code,
            'name': self.name,
            'state': self.state,
            'trigger_type': self.trigger_type,
            'brief': self.brief,
            'shared_context': shared_ctx,
            'source_model': self.source_model or None,
            'source_res_id': self.source_res_id or None,
            'current_agent': self.current_agent_id.slug if self.current_agent_id else None,
            'reviewer_agent': self.reviewer_agent_id.slug if self.reviewer_agent_id else None,
            'assigned_agents': self.assigned_agent_ids.mapped('slug'),
            'current_round': self.current_round,
            'max_rounds': self.max_rounds,
            'final_summary': self.final_summary or '',
            'steps': [
                {
                    'round': step.round_number,
                    'agent': step.agent_id.slug if step.agent_id else 'human',
                    'agent_name': step.agent_id.name if step.agent_id else 'Human',
                    'step_type': step.step_type,
                    'summary': step.summary,
                    'content': step.content,
                    'structured_output': step.get_structured_output(),
                    'handoff_to': step.handoff_to_agent_id.slug if step.handoff_to_agent_id else None,
                    'created_at': step.create_date.isoformat() if step.create_date else None,
                }
                for step in self.step_ids.sorted('round_number')
            ],
            'proposals': [
                {
                    'id': prop.id,
                    'name': prop.name,
                    'target_model': prop.target_model,
                    'operation': prop.operation,
                    'target_res_id': prop.target_res_id or None,
                    'state': prop.state,
                }
                for prop in self.proposal_ids
            ],
        }

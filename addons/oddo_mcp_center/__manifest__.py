# -*- coding: utf-8 -*-
{
    'name': 'ODDO MCP Center',
    'version': '18.0.1.1.0',
    'category': 'Productivity/AI',
    'summary': 'Multi-AI MCP Orchestration Center inside Odoo 18 Community (Gemini, Claude, GPT)',
    'description': """
ODDO MCP Center
===============
Build a native Model Context Protocol (MCP) Center directly inside Odoo 18.0 Community:

* **3 Pre-Configured MCP Connections**: Dedicated Streamable HTTP endpoints for Gemini, Claude, and GPT.
* **Agent Registry & Least-Privilege Access**: Per-agent API keys, model whitelists, dedicated Odoo technical user ACLs, and per-minute rate limits.
* **Shared Context & Multi-AI Collaboration**: Central task hub where Gemini, Claude, and GPT share context, hand off steps, cross-review deliverables, and flag disagreements.
* **Human-in-the-Loop (HITL) Write Gate**: AI agents propose ERP record changes that require explicit manager approval in Odoo before execution.
* **Full Audit Log & Cost Tracking**: Every MCP call, token count, estimated cost, and approval decision is recorded in Odoo.
    """,
    'author': 'ODDO Project',
    'website': 'https://www.wasaverse.zone',
    'license': 'LGPL-3',
    'depends': [
        'base',
        'mail',
    ],
    'data': [
        'security/oddo_mcp_security.xml',
        'security/ir.model.access.csv',
        'data/ir_sequence_data.xml',
        'data/mcp_agent_data.xml',
        'views/mcp_agent_views.xml',
        'views/mcp_task_views.xml',
        'views/mcp_proposal_views.xml',
        'views/mcp_audit_log_views.xml',
        'views/mcp_menus.xml',
    ],
    'installable': True,
    'application': True,
    'auto_install': False,
}

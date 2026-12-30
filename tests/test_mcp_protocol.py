# -*- coding: utf-8 -*-
"""Standalone unit tests for ODDO MCP Center protocol logic and addon integrity."""
import ast
import csv
import datetime
import importlib.util
import os
import unittest
import xml.etree.ElementTree as ET

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
ADDON_DIR = os.path.join(ROOT_DIR, 'addons', 'oddo_mcp_center')
PROTOCOL_PATH = os.path.join(ADDON_DIR, 'controllers', 'mcp_protocol.py')

spec = importlib.util.spec_from_file_location('mcp_protocol', PROTOCOL_PATH)
mcp_protocol = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp_protocol)


class TestMcpProtocol(unittest.TestCase):
    def test_initialize_handshake(self):
        status, resp, ver = mcp_protocol.dispatch_jsonrpc_message(
            message={
                'jsonrpc': '2.0',
                'id': 1,
                'method': 'initialize',
                'params': {
                    'protocolVersion': '2025-06-18',
                    'capabilities': {},
                    'clientInfo': {'name': 'claude-desktop', 'version': '1.0'},
                },
            },
            server_name='oddo-mcp-center-claude',
            server_version='18.0.1.0.0',
            tools_provider=lambda: [],
            tool_executor=lambda n, a: {},
        )
        self.assertEqual(status, 200)
        self.assertEqual(ver, '2025-06-18')
        self.assertEqual(resp['id'], 1)
        self.assertEqual(resp['result']['protocolVersion'], '2025-06-18')
        self.assertEqual(resp['result']['serverInfo']['name'], 'oddo-mcp-center-claude')

    def test_notification_returns_202_empty(self):
        status, resp, _ = mcp_protocol.dispatch_jsonrpc_message(
            message={
                'jsonrpc': '2.0',
                'method': 'notifications/initialized',
            },
            server_name='oddo-mcp-center-gemini',
            server_version='18.0.1.0.0',
            tools_provider=lambda: [],
            tool_executor=lambda n, a: {},
        )
        self.assertEqual(status, 202)
        self.assertIsNone(resp)

    def test_ping(self):
        status, resp, _ = mcp_protocol.dispatch_jsonrpc_message(
            message={'jsonrpc': '2.0', 'id': 'p1', 'method': 'ping'},
            server_name='oddo-mcp-center-gpt',
            server_version='18.0.1.0.0',
            tools_provider=lambda: [],
            tool_executor=lambda n, a: {},
        )
        self.assertEqual(status, 200)
        self.assertEqual(resp, {'jsonrpc': '2.0', 'id': 'p1', 'result': {}})

    def test_tools_list_respects_capability_flags(self):
        all_tools = mcp_protocol.build_tool_definitions(True, True, True)
        all_names = {t['name'] for t in all_tools}
        self.assertIn('odoo_search_read', all_names)
        self.assertIn('mcp_submit_step', all_names)
        self.assertIn('mcp_propose_record_write', all_names)

        collab_only = mcp_protocol.build_tool_definitions(False, True, False)
        collab_names = {t['name'] for t in collab_only}
        self.assertNotIn('odoo_search_read', collab_names)
        self.assertNotIn('mcp_propose_record_write', collab_names)
        self.assertIn('mcp_get_task_context', collab_names)

    def test_tools_call_success_and_error(self):
        def fake_exec(name, args):
            if name == 'odoo_list_models':
                return mcp_protocol.tool_text_result({'models': ['res.partner']})
            if name == 'boom':
                raise PermissionError('Access denied')
            raise KeyError(name)

        status, resp, _ = mcp_protocol.dispatch_jsonrpc_message(
            message={
                'jsonrpc': '2.0',
                'id': 2,
                'method': 'tools/call',
                'params': {'name': 'odoo_list_models', 'arguments': {}},
            },
            server_name='oddo-mcp-center-gemini',
            server_version='18.0.1.0.0',
            tools_provider=lambda: [],
            tool_executor=fake_exec,
        )
        self.assertEqual(status, 200)
        self.assertIn('res.partner', resp['result']['content'][0]['text'])
        self.assertNotIn('isError', resp['result'])

        _, err_resp, _ = mcp_protocol.dispatch_jsonrpc_message(
            message={
                'jsonrpc': '2.0',
                'id': 3,
                'method': 'tools/call',
                'params': {'name': 'boom', 'arguments': {}},
            },
            server_name='oddo-mcp-center-gemini',
            server_version='18.0.1.0.0',
            tools_provider=lambda: [],
            tool_executor=fake_exec,
        )
        self.assertTrue(err_resp['result']['isError'])
        self.assertIn('Access denied', err_resp['result']['content'][0]['text'])

        _, unknown_resp, _ = mcp_protocol.dispatch_jsonrpc_message(
            message={
                'jsonrpc': '2.0',
                'id': 4,
                'method': 'tools/call',
                'params': {'name': 'missing_tool', 'arguments': {}},
            },
            server_name='oddo-mcp-center-gemini',
            server_version='18.0.1.0.0',
            tools_provider=lambda: [],
            tool_executor=fake_exec,
        )
        self.assertEqual(unknown_resp['error']['code'], -32601)

    def test_domain_validation(self):
        valid = mcp_protocol.validate_odoo_domain(['|', ['name', 'ilike', 'APC'], ['active', '=', True]])
        self.assertEqual(valid, ['|', ('name', 'ilike', 'APC'), ('active', '=', True)])

        with self.assertRaises(ValueError):
            mcp_protocol.validate_odoo_domain([['name', 'DROP TABLE', 'x']])

        with self.assertRaises(ValueError):
            mcp_protocol.validate_odoo_domain('not a list')

    def test_json_serialization(self):
        raw = mcp_protocol.dumps_json({
            'dt': datetime.datetime(2026, 12, 30, 12, 0, 0),
            'blob': b'abc',
        })
        self.assertIn('2026-12-30T12:00:00', raw)
        self.assertIn('<bytes len=3>', raw)


class TestFieldPathWhitelist(unittest.TestCase):
    SCHEMA = {
        'sale.order': {'name': None, 'partner_id': 'res.partner', 'user_id': 'res.users'},
        'res.partner': {'name': None, 'user_ids': 'res.users'},
        'res.users': {'login': None},
    }

    def check(self, path, allowed=('sale.order', 'res.partner')):
        mcp_protocol.validate_field_path(path, 'sale.order', self.SCHEMA.__getitem__, set(allowed))

    def test_allowed_paths(self):
        self.check('name')
        self.check('user_id')
        self.check('partner_id.name')

    def test_paths_leaving_whitelist_are_rejected(self):
        for path in ('user_id.login', 'partner_id.user_ids.login', 'name.x'):
            with self.assertRaises(PermissionError):
                self.check(path)
        with self.assertRaises(PermissionError):
            self.check('partner_id.name', allowed=('sale.order',))

    def test_unknown_field_is_rejected(self):
        with self.assertRaises(ValueError):
            self.check('nope')


class TestOdoo18AddonIntegrity(unittest.TestCase):
    def test_acl_keeps_approval_and_logs_manager_only(self):
        with open(os.path.join(ADDON_DIR, 'security', 'ir.model.access.csv'), encoding='utf-8') as f:
            rows = {r['id']: r for r in csv.DictReader(f)}
        perms = lambda key: [rows[key][p] for p in ('perm_read', 'perm_write', 'perm_create', 'perm_unlink')]
        self.assertEqual(perms('access_oddo_mcp_proposal_user'), ['1', '0', '0', '0'])
        self.assertEqual(perms('access_oddo_mcp_proposal_manager'), ['1', '1', '0', '0'])
        self.assertEqual(perms('access_oddo_mcp_audit_log_manager'), ['1', '0', '0', '0'])
        self.assertNotIn('access_oddo_mcp_audit_log_user', rows)

    def test_all_python_files_parse_cleanly(self):
        for root, _, files in os.walk(ADDON_DIR):
            for fname in files:
                if fname.endswith('.py'):
                    fpath = os.path.join(root, fname)
                    with open(fpath, 'r', encoding='utf-8') as f:
                        ast.parse(f.read(), filename=fpath)

    def test_all_xml_files_well_formed_and_odoo18_compliant(self):
        for root, _, files in os.walk(ADDON_DIR):
            for fname in files:
                if fname.endswith('.xml'):
                    fpath = os.path.join(root, fname)
                    tree = ET.parse(fpath)
                    xml_root = tree.getroot()
                    self.assertEqual(xml_root.tag, 'odoo', f'Root tag must be <odoo> in {fpath}')
                    # Odoo 18 Community forbids <tree> views (must use <list>) and attrs=
                    for elem in xml_root.iter():
                        self.assertNotEqual(elem.tag, 'tree', f'Found deprecated <tree> tag in {fpath}')
                        self.assertNotIn('attrs', elem.attrib, f'Found deprecated attrs= in {fpath}')
                        self.assertNotIn('states', elem.attrib, f'Found deprecated states= in {fpath}')

    def test_manifest_data_files_exist(self):
        manifest_path = os.path.join(ADDON_DIR, '__manifest__.py')
        with open(manifest_path, 'r', encoding='utf-8') as f:
            manifest = ast.literal_eval(f.read())
        self.assertEqual(manifest['depends'], ['base', 'mail'])
        for rel_path in manifest['data']:
            full_path = os.path.join(ADDON_DIR, *rel_path.split('/'))
            self.assertTrue(os.path.isfile(full_path), f'Missing manifest data file: {rel_path}')

    def test_three_seed_connections_exist(self):
        seed_path = os.path.join(ADDON_DIR, 'data', 'mcp_agent_data.xml')
        tree = ET.parse(seed_path)
        slugs = {
            field.text.strip()
            for field in tree.findall(".//record[@model='oddo.mcp.agent']/field[@name='slug']")
        }
        self.assertEqual(slugs, {'gemini', 'claude', 'gpt'})


if __name__ == '__main__':
    unittest.main()

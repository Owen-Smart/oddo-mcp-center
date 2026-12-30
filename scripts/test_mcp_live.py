#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live smoke-test CLI for ODDO MCP Center endpoints on https://www.wasaverse.zone.

Usage examples:
  python scripts/test_mcp_live.py --base-url https://www.wasaverse.zone --slug gemini --token omcp_gemini_xxx
  python scripts/test_mcp_live.py --base-url https://www.wasaverse.zone --slug claude --token omcp_claude_xxx --create-demo-task
"""
import argparse
import json
import sys
import urllib.error
import urllib.request


def http_json(url, method='GET', payload=None, token=None):
    headers = {
        'Accept': 'application/json, text/event-stream',
    }
    data = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(payload).encode('utf-8')
    if token:
        headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode('utf-8')
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode('utf-8', errors='replace')
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            body = raw
        return exc.code, body


def main():
    parser = argparse.ArgumentParser(description='Smoke-test an ODDO MCP Center Streamable HTTP endpoint.')
    parser.add_argument('--base-url', default='https://www.wasaverse.zone', help='Odoo base URL')
    parser.add_argument('--slug', required=True, choices=['gemini', 'claude', 'gpt'], help='Agent slug')
    parser.add_argument('--token', required=True, help='Bearer API token from Odoo MCP Connections')
    parser.add_argument('--create-demo-task', action='store_true', help='Also create a demo collaboration task')
    args = parser.parse_args()

    base = args.base_url.rstrip('/')
    endpoint = f'{base}/mcp/v1/{args.slug}'

    print(f'[1/4] Checking health: {endpoint}/health')
    code, body = http_json(f'{endpoint}/health')
    print(f'  HTTP {code}: {body}')
    if code != 200:
        sys.exit(1)

    print(f'[2/4] Sending MCP initialize to {endpoint}')
    code, body = http_json(
        endpoint,
        method='POST',
        token=args.token,
        payload={
            'jsonrpc': '2.0',
            'id': 1,
            'method': 'initialize',
            'params': {
                'protocolVersion': '2025-06-18',
                'capabilities': {},
                'clientInfo': {'name': 'oddo-mcp-smoke-test', 'version': '1.0'},
            },
        },
    )
    print(f'  HTTP {code}: {json.dumps(body, ensure_ascii=False)}')
    if code != 200 or not body or 'result' not in body:
        sys.exit(1)

    print('[3/4] Sending notifications/initialized')
    code, _ = http_json(
        endpoint,
        method='POST',
        token=args.token,
        payload={'jsonrpc': '2.0', 'method': 'notifications/initialized'},
    )
    print(f'  HTTP {code}')

    print('[4/4] Listing tools (tools/list)')
    code, body = http_json(
        endpoint,
        method='POST',
        token=args.token,
        payload={'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
    )
    tools = [t['name'] for t in (body or {}).get('result', {}).get('tools', [])]
    print(f'  HTTP {code}: {len(tools)} tools available -> {tools}')

    if args.create_demo_task:
        print('[Bonus] Creating a multi-AI demo task (mcp_create_task)')
        code, body = http_json(
            endpoint,
            method='POST',
            token=args.token,
            payload={
                'jsonrpc': '2.0',
                'id': 3,
                'method': 'tools/call',
                'params': {
                    'name': 'mcp_create_task',
                    'arguments': {
                        'name': '大洋塑膠 APC 專案 - MCP 協作連線測試',
                        'brief': '驗證 Gemini、Claude、GPT 透過 Odoo 18 MCP Center 共享脈絡與交接。',
                        'assigned_agents': ['gpt', 'claude', 'gemini'],
                        'shared_context': {'project': 'APC', 'stage': 'mvp_smoke_test'},
                    },
                },
            },
        )
        print(f'  HTTP {code}: {json.dumps(body, ensure_ascii=False)}')

    print('All smoke checks completed!')


if __name__ == '__main__':
    main()

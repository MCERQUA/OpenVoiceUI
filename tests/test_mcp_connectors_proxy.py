"""Tests for zero-trust per-tenant loopback MCP connector proxy (Connectors PR 2).

Covers:
  - Positive: initialize, ping, tools/list (read-only default), tools/call with
    dynamic Bearer injection via vault.get_fresh_oauth_token(), scope toggle +
    file-backed multi-worker notifications/tools/list_changed without restart,
    disconnect -> immediate removal from tools/list, and real `_default_ssrf_safe_http`
    execution for a public-resolving hostname with vetted-IP pinning & TLS SNI.
  - Negative:
    - Real `_default_ssrf_safe_http` refuses private-resolving, mixed public+private,
      unresolvable, and off-allowlist hostnames (PermissionError, 0 HTTP calls).
    - Strict JSON boolean validation on PUT /api/vault/connectors/<id>/policy
      (`allow_write: "false"` or `1` -> HTTP 400 and does NOT enable writes).
    - Recursive tenant override refusal (query, headers incl. `Tenant`/`X-Tenant-Id`,
      top-level JSON, `params`, `params.arguments.*`, `_meta`, nested lists) ->
      403 `tenant_param_refused` (0 upstream calls).
    - Internal-network-only enforcement: public REMOTE_ADDR or X-Forwarded-For /
      X-Real-IP -> 403 `internal_network_only` (0 upstream calls).
    - Wrong/missing/unset AGENT_API_KEY -> 403/401/503.
    - Untoggled write tool -> 403 `scope_disabled` (0 upstream calls).
    - Cross-tenant isolation (tenant-alpha cannot invoke tenant-beta's connector).
    - Upstream secret echo (access_token + refresh_token + Bearer header) scrubbed
      to 0 occurrences in response + logs with file-backed scrubber_trips incremented.
    - OAuth2 creds NEVER sync to .openclaw.env (API-key sync preserved).
    - MCP_CONNECTORS_PROXY_OFF=1 kill switch -> 503 `proxy_disabled`.
    - Shared tenant resolution works consistently for both JAMBOT_TENANT and DOMAIN.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from flask import Flask

from routes.mcp_connectors import mcp_connectors_bp
from routes.vault import vault_bp
from services import connectors as connectors_svc
from services import mcp_connectors_proxy as proxy
from services import vault


def _build_secret(tag: str) -> str:
    """Build synthetic runtime-only test tokens (Rule 10: no literal secret formats)."""
    return 'tok' + '-test-' + tag + '-9f8e7d6c5b4a'


def _seed_oauth_token(clients_dir: Path, tenant: str, cred_id: str,
                      access_token: str, refresh_token: str = '') -> None:
    oauth_dir = clients_dir / tenant / 'vault' / 'oauth'
    oauth_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        'access_token': access_token,
        'refresh_token': refresh_token,
        'token_type': 'Bearer',
        'expires_at': '',
        'connected_account': f'{tenant}@example.test',
        'connected_at': '2026-12-21T00:00:00+00:00',
        'scopes': ['read:user', 'repo'],
    }
    (oauth_dir / f'{cred_id}.json').write_text(json.dumps(payload), encoding='utf-8')


@pytest.fixture()
def mcp_env(tmp_path, monkeypatch):
    clients_dir = tmp_path / 'clients'
    clients_dir.mkdir()
    monkeypatch.setattr(vault, '_CLIENTS_DIR', clients_dir)
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-alpha')
    monkeypatch.setenv('DOMAIN', 'tenant-alpha.jam-bot.com')
    monkeypatch.setenv('AGENT_API_KEY', _build_secret('agent-alpha'))
    monkeypatch.delenv('MCP_CONNECTORS_PROXY_OFF', raising=False)

    app = Flask(__name__)
    app.config['TESTING'] = True
    app.register_blueprint(mcp_connectors_bp)
    app.register_blueprint(vault_bp)

    yield {
        'app': app,
        'client': app.test_client(),
        'clients_dir': clients_dir,
        'alpha_key': _build_secret('agent-alpha'),
        'beta_key': _build_secret('agent-beta'),
    }


class TestMcpConnectorsPositive:
    def test_initialize_ping_list_call_toggle_and_disconnect(self, mcp_env):
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        gh_access = _build_secret('gh-access-alpha')
        gh_refresh = _build_secret('gh-refresh-alpha')
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', gh_access, gh_refresh)

        captured_calls = []

        def fake_http(method, url, *, headers, params=None, json_body=None, timeout=15.0):
            captured_calls.append({'method': method, 'url': url, 'headers': dict(headers), 'json': json_body})
            if url.endswith('/user/repos'):
                return 200, [{'full_name': 'tenant-alpha/site', 'private': True}]
            if url.endswith('/issues'):
                return 201, {'id': 42, 'title': json_body['title']}
            return 200, {'login': 'tenant-alpha'}

        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = fake_http

        # 1. initialize + ping
        r_init = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {},
        })
        assert r_init.status_code == 200
        assert r_init.get_json()['result']['capabilities']['tools']['listChanged'] is True
        assert r_init.headers.get('Cache-Control') == 'no-cache, no-store, must-revalidate'

        r_ping = client.post('/mcp/connectors', headers={'Authorization': f"Bearer {mcp_env['alpha_key']}"}, json={
            'jsonrpc': '2.0', 'id': 2, 'method': 'ping',
        })
        assert r_ping.status_code == 200

        # 2. tools/list shows read tools ONLY by default (write tool hidden)
        r_list = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list',
        })
        assert r_list.status_code == 200
        names = [t['name'] for t in r_list.get_json()['result']['tools']]
        assert 'github.list_repos' in names and 'github.get_user' in names
        assert 'github.create_issue' not in names
        ver_before = r_list.get_json()['result']['_meta']['tools_list_version']

        # 3. tools/call executes read tool with dynamic Bearer injection
        r_call = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
            'params': {'name': 'github.list_repos', 'arguments': {'per_page': 5}},
        })
        assert r_call.status_code == 200
        body = r_call.get_json()
        assert body['result']['isError'] is False
        assert body['result']['structuredContent']['data'][0]['full_name'] == 'tenant-alpha/site'
        assert len(captured_calls) == 1
        assert captured_calls[0]['headers']['Authorization'] == f'Bearer {gh_access}'
        assert gh_access not in r_call.get_data(as_text=True)

        # 4. Toggle allow_write=True via vault policy route -> persisted to shared state file
        r_pol = client.put('/api/vault/connectors/github/policy', json={'allow_write': True})
        assert r_pol.status_code == 200
        pol = r_pol.get_json()['policy']
        assert pol['allow_write'] is True
        assert pol['tools_list_version'] > ver_before

        # Verify file-backed state is visible across workers without shared memory
        state_file = mcp_env['clients_dir'] / 'tenant-alpha' / 'vault' / 'mcp-connector-state.json'
        assert state_file.is_file()
        assert (state_file.stat().st_mode & 0o777) == 0o600

        r_notifs = client.get(f'/mcp/connectors/notifications?since_version={ver_before}', headers=hdrs)
        assert r_notifs.status_code == 200
        assert r_notifs.get_json()['count'] == 1
        assert r_notifs.get_json()['notifications'][0]['method'] == 'notifications/tools/list_changed'

        r_list2 = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 5, 'method': 'tools/list',
        })
        assert 'github.create_issue' in [t['name'] for t in r_list2.get_json()['result']['tools']]

        r_write = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 6, 'method': 'tools/call',
            'params': {
                'name': 'github.create_issue',
                'arguments': {'owner': 'tenant-alpha', 'repo': 'site', 'title': 'Smoke'},
            },
        })
        assert r_write.status_code == 200
        assert r_write.get_json()['result']['structuredContent']['status'] == 201

        # 5. Disconnect immediately removes tools + emits notification + refuses further calls
        ver_mid = pol['tools_list_version']
        vault.disconnect_oauth('tenant-alpha', 'github')
        r_list3 = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 7, 'method': 'tools/list',
        })
        assert r_list3.get_json()['result']['tools'] == []
        r_notifs2 = client.get(f'/mcp/connectors/notifications?since_version={ver_mid}', headers=hdrs)
        assert r_notifs2.get_json()['count'] >= 1
        assert r_notifs2.get_json()['notifications'][-1]['params']['reason'] == 'oauth_disconnected'

        calls_before = len(captured_calls)
        r_after = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 8, 'method': 'tools/call',
            'params': {'name': 'github.list_repos', 'arguments': {}},
        })
        assert r_after.status_code == 403
        assert r_after.get_json()['code'] == 'connector_not_connected'
        assert len(captured_calls) == calls_before

    def test_domain_only_container_resolves_same_tenant_across_vault_and_proxy(self, mcp_env, monkeypatch):
        monkeypatch.delenv('JAMBOT_TENANT', raising=False)
        monkeypatch.setenv('DOMAIN', 'tenant-alpha.jam-bot.com')
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('dom-tok'))

        r_pol = mcp_env['client'].put('/api/vault/connectors/github/policy', json={'allow_write': True})
        assert r_pol.status_code == 200
        r_list = mcp_env['client'].post(
            '/mcp/connectors',
            headers={'X-Agent-Key': mcp_env['alpha_key']},
            json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
        )
        assert r_list.status_code == 200
        assert 'github.create_issue' in [t['name'] for t in r_list.get_json()['result']['tools']]

    def test_domain_and_jambot_tenant_mismatch_uses_single_domain_first_resolver(self, mcp_env, monkeypatch):
        """BLOCKER (host 639): when DOMAIN != JAMBOT_TENANT, vault encrypt/store AND proxy MUST agree
        and resolve DOMAIN first so existing DOMAIN-stored keys stay 100% readable."""
        from routes import vault as vault_routes
        monkeypatch.setenv('DOMAIN', 'tenant-a.jam-bot.com')
        monkeypatch.setenv('JAMBOT_TENANT', 'tenant-b')

        assert vault_routes._get_username() == 'tenant-a'
        assert vault.resolve_vault_tenant(allow_default=False) == 'tenant-a'
        assert proxy.resolve_vault_tenant(allow_default=False) == 'tenant-a'

        # Store token encrypted under the vault's resolved tenant (tenant-a)
        kek_file = mcp_env['clients_dir'].parent / 'host-kek.key'
        kek_file.write_text('a' * 64 + '\n', encoding='utf-8')
        monkeypatch.setenv('VAULT_ENCRYPTION_KEY_FILE', str(kek_file))
        tok_val = _build_secret('mismatch-domain-first')
        vault.ensure_vault('tenant-a')
        vault._write_oauth_token('tenant-a', 'github', {
            'access_token': tok_val,
            'refresh_token': '',
            'token_type': 'Bearer',
            'expires_at': '',
            'connected_account': 'owner@tenant-a.test',
            'connected_at': '2026-12-21T00:00:00+00:00',
        })

        # Proxy reads via SAME DOMAIN-first resolver -> sees connected & invokes tool cleanly
        seen_auth = []
        mcp_env['app'].config['MCP_CONNECTORS_HTTP_CLIENT'] = (
            lambda method, url, *, headers, **kw: (seen_auth.append(headers['Authorization']) or (200, {'login': 'tenant-a'}))
        )
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        r_list = mcp_env['client'].post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list',
        })
        assert r_list.status_code == 200
        assert 'github.get_user' in [t['name'] for t in r_list.get_json()['result']['tools']]

        r_call = mcp_env['client'].post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {'name': 'github.get_user', 'arguments': {}},
        })
        assert r_call.status_code == 200
        assert seen_auth == [f'Bearer {tok_val}']

    def test_post_upstream_state_write_failure_returns_success_never_500(self, mcp_env, monkeypatch, caplog):
        """Item #3 (host 639): state/metric write failure AFTER upstream write succeeds must return 200 + log error."""
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('state-fail-tok'))
        proxy.set_connector_policy('tenant-alpha', 'github', allow_write=True)

        upstream_calls = []

        def ok_upstream(method, url, *, headers, params=None, json_body=None, timeout=15.0):
            upstream_calls.append(url)
            return 201, {'id': 777, 'title': json_body['title']}

        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = ok_upstream
        monkeypatch.setattr(proxy, '_inc_metric', lambda *a, **kw: (_ for _ in ()).throw(OSError('disk full')))

        with caplog.at_level(logging.ERROR):
            r = client.post('/mcp/connectors', headers=hdrs, json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                'params': {
                    'name': 'github.create_issue',
                    'arguments': {'owner': 'tenant-alpha', 'repo': 'site', 'title': 'Created once'},
                },
            })
        assert r.status_code == 200
        assert r.get_json()['result']['structuredContent']['data']['id'] == 777
        assert len(upstream_calls) == 1
        assert any('failed to persist metric' in rec.getMessage() for rec in caplog.records)


class TestDefaultSsrfSafeHttpRealPath:
    """Tests exercising _default_ssrf_safe_http directly (NO MCP_CONNECTORS_HTTP_CLIENT bypass!)."""

    def test_positive_public_hostname_resolves_and_pins_vetted_ip(self, monkeypatch):
        monkeypatch.setattr(connectors_svc, '_resolve_addresses', lambda host, port: ['140.82.114.6'])
        sent = {}
        mounted_adapters = []

        orig_mount = requests.Session.mount

        def spy_mount(self, prefix, adapter):
            mounted_adapters.append((prefix, adapter))
            return orig_mount(self, prefix, adapter)

        def fake_session_request(self, method, url, **kwargs):
            sent['method'] = method
            sent['url'] = url
            sent['kwargs'] = kwargs
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {'login': 'tenant-alpha'}
            return resp

        monkeypatch.setattr(requests.Session, 'mount', spy_mount)
        monkeypatch.setattr(requests.Session, 'request', fake_session_request)

        status, data = proxy._default_ssrf_safe_http(
            'GET',
            'https://api.github.com/user',
            headers={'Authorization': 'Bearer ' + _build_secret('ssrf-pub')},
            allowed_hosts=('api.github.com',),
        )
        assert status == 200 and data == {'login': 'tenant-alpha'}
        assert sent['url'] == 'https://140.82.114.6/user'
        assert sent['kwargs']['headers']['Host'] == 'api.github.com'
        assert sent['kwargs']['allow_redirects'] is False
        assert sent['kwargs']['verify'] is True
        assert any(
            isinstance(a, proxy._PinnedIPHTTPSAdapter)
            and a.target_host == 'api.github.com'
            and a.pinned_ip == '140.82.114.6'
            for _p, a in mounted_adapters
        )

    @pytest.mark.parametrize('resolved_ips', [
        ['127.0.0.1'],
        ['169.254.169.254'],
        ['10.0.0.5'],
        ['100.' + '64.0.1'],  # CGNAT range (runtime-built for public-hygiene)
        ['140.82.114.6', '10.0.0.5'],  # mixed public + private MUST fail closed!
        [],  # unresolvable MUST fail closed!
    ])
    def test_negative_private_mixed_or_empty_dns_refused_zero_requests(self, monkeypatch, resolved_ips):
        monkeypatch.setattr(connectors_svc, '_resolve_addresses', lambda host, port: resolved_ips)
        net_calls = []
        monkeypatch.setattr(requests.Session, 'request', lambda *a, **kw: net_calls.append(1))

        with pytest.raises(PermissionError):
            proxy._default_ssrf_safe_http(
                'GET',
                'https://api.github.com/user',
                headers={'Authorization': 'Bearer ' + _build_secret('ssrf-priv')},
                allowed_hosts=('api.github.com',),
            )
        assert net_calls == []

    def test_negative_off_allowlist_host_refused_before_dns(self, monkeypatch):
        dns_calls = []
        monkeypatch.setattr(connectors_svc, '_resolve_addresses', lambda host, port: dns_calls.append(host) or ['140.82.114.6'])
        with pytest.raises(PermissionError):
            proxy._default_ssrf_safe_http(
                'GET',
                'https://evil.example.com/steal',
                headers={},
                allowed_hosts=('api.github.com',),
            )
        assert dns_calls == []


class TestMcpConnectorsNegativeSecurity:
    @pytest.mark.parametrize('bad_payload', [
        {'allow_write': 'false'},
        {'allow_write': 'true'},
        {'allow_write': 1},
        {'allow_write': 0},
        {'enabled': 'false'},
        {'allow_destructive': 'no'},
        {'allowed_tools': 'github.create_issue'},
    ])
    def test_negative_policy_bool_coercion_rejected_400_and_writes_stay_disabled(self, mcp_env, bad_payload):
        client = mcp_env['client']
        r = client.put('/api/vault/connectors/github/policy', json=bad_payload)
        assert r.status_code == 400
        assert r.get_json()['code'] == 'invalid_policy_value'
        # Verify policy stayed strictly read-only!
        pol = proxy.get_connector_policy('tenant-alpha', 'github')
        assert pol['allow_write'] is False
        assert pol['allow_destructive'] is False
        assert pol['enabled'] is True

    @pytest.mark.parametrize('req_kwargs', [
        {'query_string': {'tenant': 'tenant-beta'}},
        {'query_string': {'tenant_id': 'tenant-beta'}},
        {'query_string': {'tenant': 'tenant-alpha'}},
        {'headers': {'X-Tenant': 'tenant-beta'}},
        {'headers': {'Tenant': 'tenant-beta'}},
        {'headers': {'X-Tenant-Id': 'tenant-beta'}},
        {'headers': {'X-Jambot-Tenant': 'tenant-alpha'}},
        {'json': {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'tenant': 'tenant-beta'}},
        {'json': {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                  'params': {'name': 'github.list_repos', 'tenant': 'tenant-beta'}}},
        {'json': {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                  'params': {'name': 'github.list_repos', 'arguments': {'tenant': 'tenant-beta'}}}},
        {'json': {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                  'params': {'name': 'github.list_repos', 'arguments': {'nested': [{'tenant_id': 'tenant-beta'}]}}}},
        {'json': {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list',
                  'params': {'_meta': {'tenant': 'tenant-beta'}}}},
    ])
    def test_negative_recursive_tenant_param_refused_403_zero_upstream_calls(self, mcp_env, req_kwargs):
        app = mcp_env['app']
        client = mcp_env['client']
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('gh-a'))
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (200, {})

        headers = {'X-Agent-Key': mcp_env['alpha_key']}
        headers.update(req_kwargs.get('headers', {}))
        payload = req_kwargs.get('json', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        r = client.post(
            '/mcp/connectors',
            headers=headers,
            query_string=req_kwargs.get('query_string'),
            json=payload,
        )
        assert r.status_code == 403
        assert r.get_json()['code'] == 'tenant_param_refused'
        assert upstream_hits == []

    @pytest.mark.parametrize('origin_kwargs', [
        {'environ_base': {'REMOTE_ADDR': '203.0.113.10'}},
        {'environ_base': {'REMOTE_ADDR': '1.1.1.1'}},
        {'headers': {'X-Forwarded-For': '203.0.113.10'}},
        {'headers': {'X-Real-IP': '198.51.100.7'}},
        {'headers': {'Forwarded': 'for=203.0.113.10'}},
    ])
    def test_negative_public_origin_or_forwarded_header_refused_403(self, mcp_env, origin_kwargs):
        client = mcp_env['client']
        headers = {'X-Agent-Key': mcp_env['alpha_key']}
        headers.update(origin_kwargs.get('headers', {}))
        r = client.post(
            '/mcp/connectors',
            headers=headers,
            environ_base=origin_kwargs.get('environ_base') or {},
            json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
        )
        assert r.status_code == 403
        assert r.get_json()['code'] == 'internal_network_only'

    def test_positive_private_docker_bridge_origin_allowed(self, mcp_env):
        client = mcp_env['client']
        r = client.post(
            '/mcp/connectors',
            headers={'X-Agent-Key': mcp_env['alpha_key']},
            environ_base={'REMOTE_ADDR': '172.18.0.5'},
            json={'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
        )
        assert r.status_code == 200

    def test_negative_wrong_missing_or_unset_agent_key(self, mcp_env, monkeypatch):
        client = mcp_env['client']
        r_bad = client.post('/mcp/connectors', headers={'X-Agent-Key': mcp_env['beta_key']},
                            json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        assert r_bad.status_code == 403 and r_bad.get_json()['code'] == 'agent_key_invalid'

        r_none = client.post('/mcp/connectors', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        assert r_none.status_code == 401 and r_none.get_json()['code'] == 'auth_required'

        monkeypatch.delenv('AGENT_API_KEY', raising=False)
        r_unconf = client.post('/mcp/connectors', headers={'X-Agent-Key': mcp_env['alpha_key']},
                               json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        assert r_unconf.status_code == 503 and r_unconf.get_json()['code'] == 'agent_key_unconfigured'

    def test_negative_untoggled_write_tool_returns_403_scope_disabled_zero_upstream(self, mcp_env):
        app = mcp_env['app']
        client = mcp_env['client']
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('gh-write-test'))
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (201, {})

        r = client.post('/mcp/connectors', headers={'X-Agent-Key': mcp_env['alpha_key']}, json={
            'jsonrpc': '2.0', 'id': 10, 'method': 'tools/call',
            'params': {
                'name': 'github.create_issue',
                'arguments': {'owner': 'tenant-alpha', 'repo': 'site', 'title': 'Blocked'},
            },
        })
        assert r.status_code == 403
        assert r.get_json()['code'] == 'scope_disabled'
        assert upstream_hits == []

    def test_negative_cross_tenant_vault_isolation(self, mcp_env):
        app = mcp_env['app']
        client = mcp_env['client']
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-beta', 'netlify_connect', _build_secret('nf-beta'))
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (200, [])

        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        r_list = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list',
        })
        assert r_list.get_json()['result']['tools'] == []

        r_call = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {'name': 'netlify.list_sites', 'arguments': {}},
        })
        assert r_call.status_code == 403
        assert r_call.get_json()['code'] == 'connector_not_connected'
        assert upstream_hits == []

    def test_negative_upstream_secret_echo_scrubbed_from_response_and_logs(self, mcp_env, caplog):
        app = mcp_env['app']
        client = mcp_env['client']
        access_tok = _build_secret('echo-access-secret')
        refresh_tok = _build_secret('echo-refresh-secret')
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', access_tok, refresh_tok)

        def leaky_upstream(method, url, *, headers, params=None, json_body=None, timeout=15.0):
            raise RuntimeError(
                f'Upstream 502 debug echo: auth={headers["Authorization"]} raw={access_tok} rt={refresh_tok}'
            )

        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = leaky_upstream
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        with caplog.at_level(logging.DEBUG):
            r = client.post('/mcp/connectors', headers=hdrs, json={
                'jsonrpc': '2.0', 'id': 99, 'method': 'tools/call',
                'params': {'name': 'github.get_user', 'arguments': {}},
            })
        assert r.status_code == 200
        raw_resp = r.get_data(as_text=True)
        assert access_tok not in raw_resp
        assert refresh_tok not in raw_resp
        assert '[REDACTED_SECRET]' in raw_resp

        log_blob = '\n'.join(rec.getMessage() for rec in caplog.records)
        assert access_tok not in log_blob
        assert refresh_tok not in log_blob

        r_h = client.get('/mcp/connectors/health', headers=hdrs)
        assert r_h.status_code == 200
        health = r_h.get_json()
        assert health['scope'] == 'tenant_shared_file'
        assert health['scrubber_trips'] >= 2
        assert access_tok not in r_h.get_data(as_text=True)
        assert refresh_tok not in r_h.get_data(as_text=True)

    def test_negative_oauth2_never_syncs_to_openclaw_env_while_apikey_still_syncs(self, mcp_env):
        clients_dir = mcp_env['clients_dir']
        compose_dir = clients_dir / 'tenant-alpha' / 'compose'
        compose_dir.mkdir(parents=True, exist_ok=True)
        oc_env = compose_dir / '.openclaw.env'
        oc_env.write_text('# existing\n', encoding='utf-8')

        gh_access = _build_secret('no-env-sync-oauth')
        _seed_oauth_token(clients_dir, 'tenant-alpha', 'github', gh_access, _build_secret('no-env-sync-rt'))
        restarts = vault.sync_credential('tenant-alpha', 'github')
        assert restarts == set()
        assert gh_access not in oc_env.read_text(encoding='utf-8')
        assert vault._env_vars_for_credential(
            {'id': 'github', 'type': 'oauth2', 'env_var': 'GITHUB_TOKEN'},
            gh_access,
            {},
        ) == {}

        api_val = _build_secret('apikey-still-works')
        assert vault._env_vars_for_credential(
            {'id': 'custom_api', 'type': 'api_key', 'env_var': 'CUSTOM_API_KEY'},
            api_val,
            {},
        ) == {'CUSTOM_API_KEY': api_val}

    def test_negative_kill_switch_returns_503_proxy_disabled(self, mcp_env, monkeypatch):
        monkeypatch.setenv('MCP_CONNECTORS_PROXY_OFF', '1')
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        r1 = client.post('/mcp/connectors', headers=hdrs, json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        assert r1.status_code == 503 and r1.get_json()['code'] == 'proxy_disabled'
        r2 = client.get('/mcp/connectors/health', headers=hdrs)
        assert r2.status_code == 503 and r2.get_json()['code'] == 'proxy_disabled'

    @pytest.mark.parametrize('corrupt_content', [
        '{broken json',
        '["list-not-object"]',
        '{"version": 1, "connectors": "not-a-dict"}',
    ])
    def test_negative_corrupt_policy_file_fails_closed_refuses_all_tools(self, mcp_env, corrupt_content):
        """Item #1 (host 639): corrupt policy file must NEVER re-enable read tools or drop denied_tools."""
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('corrupt-pol'))
        pol_path = mcp_env['clients_dir'] / 'tenant-alpha' / 'vault' / 'mcp-connector-policy.json'
        pol_path.write_text(corrupt_content, encoding='utf-8')
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (200, {})

        r_list = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list',
        })
        assert r_list.status_code == 200
        assert r_list.get_json()['result']['tools'] == []

        r_call = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {'name': 'github.get_user', 'arguments': {}},
        })
        assert r_call.status_code == 403
        assert r_call.get_json()['code'] == 'policy_corrupt'
        assert upstream_hits == []

    def test_negative_corrupt_policy_never_overwritten_by_delete_disconnect_or_policy_put(self, mcp_env):
        """BLOCKER (host 648): exact 3-trigger repro — NO code path may overwrite a corrupt policy file.
        1. Disable GitHub -> write '{truncated' to policy file
        2. Trigger (a) delete_credential(t, 'custom_x') — credential IS deleted, policy bytes untouched, GitHub STILL blocked
        3. Trigger (b) disconnect_oauth(t, 'netlify_connect') — Netlify removed, policy bytes untouched, GitHub STILL blocked
        4. Trigger (c) PUT /api/vault/connectors/netlify_connect/policy — refused 503 policy_corrupt, policy bytes untouched, GitHub STILL blocked
        """
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('gh-corrupt-repro'))
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'netlify_connect', _build_secret('nf-corrupt-repro'))
        vault.ensure_vault('tenant-alpha')
        vdata = vault.read_vault('tenant-alpha')
        vdata.setdefault('credentials', {})['custom_x'] = {'value': 'v', 'custom': True}
        vault._write_vault('tenant-alpha', vdata)

        # Step 1: disable GitHub, then corrupt the policy file
        proxy.set_connector_policy('tenant-alpha', 'github', enabled=False)
        pol_path = mcp_env['clients_dir'] / 'tenant-alpha' / 'vault' / 'mcp-connector-policy.json'
        corrupt_raw = b'{truncated'
        pol_path.write_bytes(corrupt_raw)

        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (200, {})

        def _assert_github_still_blocked():
            assert pol_path.read_bytes() == corrupt_raw
            r_l = client.post('/mcp/connectors', headers=hdrs, json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
            assert r_l.get_json()['result']['tools'] == []
            r_c = client.post('/mcp/connectors', headers=hdrs, json={
                'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                'params': {'name': 'github.get_user', 'arguments': {}},
            })
            assert r_c.status_code == 403 and r_c.get_json()['code'] == 'policy_corrupt'
            assert upstream_hits == []

        _assert_github_still_blocked()

        # Trigger (a): delete_credential MUST still delete custom_x AND preserve corrupt bytes
        vault.delete_credential('tenant-alpha', 'custom_x')
        assert 'custom_x' not in vault.read_vault('tenant-alpha').get('credentials', {})
        _assert_github_still_blocked()

        # Trigger (b): disconnect Netlify MUST still disconnect Netlify AND preserve corrupt bytes
        vault.disconnect_oauth('tenant-alpha', 'netlify_connect')
        assert vault.get_oauth_status('tenant-alpha', 'netlify_connect')['connected'] is False
        _assert_github_still_blocked()

        # Trigger (c): PUT Netlify policy MUST be refused (503 policy_corrupt) AND preserve corrupt bytes
        r_put = client.put('/api/vault/connectors/netlify_connect/policy', json={'allow_write': True})
        assert r_put.status_code == 503
        assert r_put.get_json()['code'] == 'policy_corrupt'
        _assert_github_still_blocked()

    @pytest.mark.parametrize('malformed_entry', [
        None,  # `"github": null` on disk MUST fail closed!
        'disabled',
        123,
        [],
        {'enabled': True, 'denied_tools': 'github.get_user'},  # non-list denied_tools MUST fail closed!
        {'enabled': True, 'denied_tools': 123},
        {'enabled': True, 'denied_tools': {'github.get_user': True}},
        {'enabled': True, 'denied_tools': [123]},
        {'enabled': True, 'allowed_tools': 'github.get_user'},
    ])
    def test_negative_null_or_non_list_denied_tools_on_disk_fails_closed(self, mcp_env, malformed_entry):
        """Same-class schema bugs (host 648): `"github": null` and non-list `denied_tools` MUST fail closed."""
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('schema-failclosed'))
        pol_path = mcp_env['clients_dir'] / 'tenant-alpha' / 'vault' / 'mcp-connector-policy.json'
        pol_path.write_text(json.dumps({
            'version': 1,
            'tools_list_version': 2,
            'connectors': {'github': malformed_entry},
        }), encoding='utf-8')
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (200, {})

        pol = proxy.get_connector_policy('tenant-alpha', 'github')
        assert pol['enabled'] is False and pol.get('corrupt_policy') is True

        r_list = client.post('/mcp/connectors', headers=hdrs, json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        assert r_list.get_json()['result']['tools'] == []

        r_call = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {'name': 'github.get_user', 'arguments': {}},
        })
        assert r_call.status_code == 403 and r_call.get_json()['code'] == 'policy_corrupt'
        assert upstream_hits == []

        # Also verify PUT refuses to silently overwrite malformed entry
        r_put = client.put('/api/vault/connectors/github/policy', json={'enabled': True})
        assert r_put.status_code == 503 and r_put.get_json()['code'] == 'policy_corrupt'

    def test_pause_resume_and_corrupt_credentials_json_fail_closed(self, mcp_env):
        """BLOCKER (host 695): owner Pause (PUT .../enabled {'enabled': false}) MUST omit tools
        from tools/list and refuse tools/call with 403 connector_paused (0 upstream calls);
        Resume restores access; corrupt credentials.json fails closed (0 upstream calls)."""
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        gh_tok = _build_secret('pause-resume-gh')
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', gh_tok)
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = (
            lambda method, url, *, headers, **kw: (upstream_hits.append(url) or (200, {'login': 'tenant-alpha'}))
        )

        # 1. Pause GitHub via the real #820 route PUT /api/vault/connectors/github/enabled
        r_pause = client.put('/api/vault/connectors/github/enabled', json={'enabled': False})
        assert r_pause.status_code == 200 and r_pause.get_json()['enabled'] is False

        # tools/list omits GitHub completely
        r_list_paused = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list',
        })
        assert r_list_paused.status_code == 200
        assert r_list_paused.get_json()['result']['tools'] == []

        # tools/call refuses with 403 connector_paused and 0 upstream calls
        r_call_paused = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {'name': 'github.get_user', 'arguments': {}},
        })
        assert r_call_paused.status_code == 403
        assert r_call_paused.get_json()['code'] == 'connector_paused'
        assert upstream_hits == []

        # 2. Resume GitHub -> tools/list and tools/call succeed again
        r_resume = client.put('/api/vault/connectors/github/enabled', json={'enabled': True})
        assert r_resume.status_code == 200 and r_resume.get_json()['enabled'] is True

        r_list_resumed = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list',
        })
        assert 'github.get_user' in [t['name'] for t in r_list_resumed.get_json()['result']['tools']]

        r_call_resumed = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
            'params': {'name': 'github.get_user', 'arguments': {}},
        })
        assert r_call_resumed.status_code == 200
        assert len(upstream_hits) == 1

        # 3. Corrupt credentials.json MUST fail closed (0 additional upstream calls)
        creds_path = mcp_env['clients_dir'] / 'tenant-alpha' / 'vault' / 'credentials.json'
        creds_path.write_text('{corrupt vault json', encoding='utf-8')
        assert vault.get_oauth_status('tenant-alpha', 'github')['enabled'] is False
        assert vault.is_connector_enabled('tenant-alpha', 'github') is False

        r_list_corrupt = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 5, 'method': 'tools/list',
        })
        assert r_list_corrupt.get_json()['result']['tools'] == []

        r_call_corrupt = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 6, 'method': 'tools/call',
            'params': {'name': 'github.get_user', 'arguments': {}},
        })
        assert r_call_corrupt.status_code == 403
        assert r_call_corrupt.get_json()['code'] == 'vault_corrupt'
        assert len(upstream_hits) == 1

    def test_negative_policy_path_dir_or_dangling_symlink_fails_closed(self, mcp_env):
        """Non-blocking cleanup (host 695): directory or dangling symlink at policy path fails closed."""
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('dir-sym-pol'))
        pol_path = mcp_env['clients_dir'] / 'tenant-alpha' / 'vault' / 'mcp-connector-policy.json'
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (200, {})

        # Case A: directory at policy path
        pol_path.mkdir(parents=True)
        r_dir = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': 'github.get_user', 'arguments': {}},
        })
        assert r_dir.status_code == 403 and r_dir.get_json()['code'] == 'policy_corrupt'
        assert upstream_hits == []

        # Case B: dangling symlink at policy path (use separate tenant-beta subdir inside tmp_path)
        beta_pol = mcp_env['clients_dir'] / 'tenant-beta' / 'vault' / 'mcp-connector-policy.json'
        beta_pol.parent.mkdir(parents=True, exist_ok=True)
        beta_pol.symlink_to(mcp_env['clients_dir'] / 'nonexistent-target.json')
        pol_beta = proxy.get_connector_policy('tenant-beta', 'github')
        assert pol_beta['enabled'] is False and pol_beta.get('corrupt_policy') is True

    def test_state_write_failure_after_policy_save_returns_200_not_500(self, mcp_env, monkeypatch, caplog):
        """Non-blocking cleanup (host 695): state-file failure after policy save logs error & returns 200."""
        client = mcp_env['client']
        monkeypatch.setattr(proxy, '_record_notification', lambda *a, **kw: (_ for _ in ()).throw(OSError('disk full')))
        with caplog.at_level(logging.ERROR):
            r = client.put('/api/vault/connectors/github/policy', json={'allow_write': True})
        assert r.status_code == 200
        assert r.get_json()['policy']['allow_write'] is True
        assert proxy.get_connector_policy('tenant-alpha', 'github')['allow_write'] is True
        assert any('failed to persist notification' in rec.getMessage() for rec in caplog.records)

    @pytest.mark.parametrize('bad_enabled', ['false', 'true', 1, 0, None, {}])
    def test_negative_non_bool_enabled_on_disk_reads_as_disabled(self, mcp_env, bad_enabled):
        """Item #2 (host 639): stored non-boolean `enabled` (e.g. 'false' or 1) MUST read as disabled."""
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('disk-nonbool'))
        pol_path = mcp_env['clients_dir'] / 'tenant-alpha' / 'vault' / 'mcp-connector-policy.json'
        pol_path.write_text(json.dumps({
            'version': 1,
            'tools_list_version': 2,
            'connectors': {'github': {'enabled': bad_enabled, 'allow_write': 'true'}},
        }), encoding='utf-8')
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (200, {})

        pol = proxy.get_connector_policy('tenant-alpha', 'github')
        assert pol['enabled'] is False
        assert pol['allow_write'] is False

        r_list = client.post('/mcp/connectors', headers=hdrs, json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        assert r_list.get_json()['result']['tools'] == []

        r_call = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {'name': 'github.get_user', 'arguments': {}},
        })
        assert r_call.status_code == 403
        assert r_call.get_json()['code'] == 'connector_disabled'
        assert upstream_hits == []

    def test_negative_allow_write_false_wins_over_allowed_tools(self, mcp_env):
        """Item #4 (host 639): allow_write: false MUST win even if write tool is in allowed_tools."""
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('write-wins'))
        proxy.set_connector_policy(
            'tenant-alpha', 'github',
            allow_write=False,
            allowed_tools=['github.create_issue'],
        )
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (201, {})

        r_list = client.post('/mcp/connectors', headers=hdrs, json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        assert 'github.create_issue' not in [t['name'] for t in r_list.get_json()['result']['tools']]

        r_call = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {
                'name': 'github.create_issue',
                'arguments': {'owner': 'tenant-alpha', 'repo': 'site', 'title': 'Must refuse'},
            },
        })
        assert r_call.status_code == 403
        assert r_call.get_json()['code'] == 'scope_disabled'
        assert upstream_hits == []

    @pytest.mark.parametrize('tool_name,bad_args', [
        ('github.create_issue', {'owner': '..', 'repo': 'site', 'title': 'Traversal'}),
        ('github.create_issue', {'owner': 'tenant-alpha', 'repo': '..', 'title': 'Traversal'}),
        ('github.create_issue', {'owner': 'a..b', 'repo': 'site', 'title': 'Dotdot'}),
        ('github.create_issue', {'owner': '.', 'repo': 'site', 'title': 'Dot'}),
        ('netlify.trigger_build', {'site_id': '..'}),
        ('netlify.trigger_build', {'site_id': 'site..123'}),
    ])
    def test_negative_dotdot_slug_refused_zero_upstream_calls(self, mcp_env, tool_name, bad_args):
        """Item #5 (host 639): slug validator must refuse '..' / '.' path traversal with 0 upstream calls."""
        app = mcp_env['app']
        client = mcp_env['client']
        hdrs = {'X-Agent-Key': mcp_env['alpha_key']}
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'github', _build_secret('slug-gh'))
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', 'netlify_connect', _build_secret('slug-nf'))
        proxy.set_connector_policy('tenant-alpha', 'github', allow_write=True)
        proxy.set_connector_policy('tenant-alpha', 'netlify_connect', allow_write=True)
        upstream_hits = []
        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = lambda *a, **kw: upstream_hits.append(1) or (201, {})

        r = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': tool_name, 'arguments': bad_args},
        })
        assert r.status_code == 200
        res = r.get_json()['result']
        assert res['isError'] is True
        assert res['structuredContent']['code'] == 'invalid_arguments'
        assert upstream_hits == []


@pytest.mark.parametrize('name,args,changes', [
    ('github.create_issue', {'owner': 'tenant-alpha', 'repo': 'site', 'title': 'T'}, True),
    ('netlify.trigger_build', {'site_id': 'site-1'}, True),
    ('github.get_user', {}, False)])
def test_a_built_in_change_that_was_cut_off_is_not_simply_called_failed(mcp_env, name, args, changes):
    for cid in ('github', 'netlify_connect'):
        _seed_oauth_token(mcp_env['clients_dir'], 'tenant-alpha', cid, _build_secret('slug-' + cid))
        proxy.set_connector_policy('tenant-alpha', cid, allow_write=True)

    def cut_off(*a, **kw):
        raise TimeoutError('read timed out')
    mcp_env['app'].config['MCP_CONNECTORS_HTTP_CLIENT'] = cut_off
    r = mcp_env['client'].post('/mcp/connectors', headers={'X-Agent-Key': mcp_env['alpha_key']}, json={
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}})
    said = r.get_json()['result']
    assert said['isError'] is True and said['structuredContent']['code'] == 'upstream_error'
    assert ('may or may not have happened' in said['structuredContent']['error']) is changes

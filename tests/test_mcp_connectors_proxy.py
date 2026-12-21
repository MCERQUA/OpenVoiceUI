"""Tests for zero-trust per-tenant loopback MCP connector proxy (Connectors PR 2).

Covers:
  - Positive: initialize, ping, tools/list (read-only default), tools/call with
    dynamic Bearer injection via vault.get_fresh_oauth_token(), scope toggle +
    notifications/tools/list_changed without container restart, disconnect ->
    immediate removal from tools/list.
  - Negative: tenant param in query/header/body/params -> 403 tenant_param_refused
    (0 upstream calls); wrong agent key -> 403; missing key -> 401; unset
    AGENT_API_KEY -> 503; untoggled write tool -> 403 scope_disabled (0 upstream
    calls); cross-tenant isolation (tenant-alpha cannot invoke tenant-beta's
    connected connector); upstream secret echo (access_token + refresh_token +
    Bearer header) scrubbed to 0 occurrences in response + logs with scrubber_trips
    incremented; OAuth2 creds NEVER sync to .openclaw.env (API-key sync preserved);
    MCP_CONNECTORS_PROXY_OFF=1 kill switch -> 503 proxy_disabled.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from flask import Flask

from routes.mcp_connectors import mcp_connectors_bp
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
    monkeypatch.setenv('AGENT_API_KEY', _build_secret('agent-alpha'))
    monkeypatch.delenv('MCP_CONNECTORS_PROXY_OFF', raising=False)
    proxy.reset_runtime_state_for_tests()

    app = Flask(__name__)
    app.config['TESTING'] = True
    app.register_blueprint(mcp_connectors_bp)

    yield {
        'app': app,
        'client': app.test_client(),
        'clients_dir': clients_dir,
        'alpha_key': _build_secret('agent-alpha'),
        'beta_key': _build_secret('agent-beta'),
    }
    proxy.reset_runtime_state_for_tests()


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

        # 4. Toggle allow_write=True -> immediately visible in tools/list + notification emitted
        pol = proxy.set_connector_policy('tenant-alpha', 'github', allow_write=True)
        assert pol['tools_list_version'] > ver_before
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


class TestMcpConnectorsNegativeSecurity:
    @pytest.mark.parametrize('req_kwargs', [
        {'query_string': {'tenant': 'tenant-beta'}},
        {'query_string': {'tenant': 'tenant-alpha'}},
        {'headers': {'X-Tenant': 'tenant-beta'}},
        {'headers': {'X-Jambot-Tenant': 'tenant-alpha'}},
        {'json': {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'tenant': 'tenant-beta'}},
        {'json': {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                  'params': {'name': 'github.list_repos', 'tenant': 'tenant-beta'}}},
    ])
    def test_negative_tenant_param_refused_403_zero_upstream_calls(self, mcp_env, req_kwargs):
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

    def test_negative_wrong_missing_or_unset_agent_key(self, mcp_env, monkeypatch):
        client = mcp_env['client']
        # Wrong key (tenant-beta's key) -> 403
        r_bad = client.post('/mcp/connectors', headers={'X-Agent-Key': mcp_env['beta_key']},
                            json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        assert r_bad.status_code == 403 and r_bad.get_json()['code'] == 'agent_key_invalid'

        # Missing key -> 401
        r_none = client.post('/mcp/connectors', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        assert r_none.status_code == 401 and r_none.get_json()['code'] == 'auth_required'

        # Unset AGENT_API_KEY -> fail closed 503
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
        # Only tenant-beta has Netlify connected; tenant-alpha does NOT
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
            # Simulate a misbehaving upstream echoing BOTH the Bearer header and refresh token in an error!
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

        # Verify logs also contain ZERO raw access/refresh token bytes
        log_blob = '\n'.join(rec.getMessage() for rec in caplog.records)
        assert access_tok not in log_blob
        assert refresh_tok not in log_blob

        # Verify health endpoint reports scrubber trip count honestly
        r_h = client.get('/mcp/connectors/health', headers=hdrs)
        assert r_h.status_code == 200
        health = r_h.get_json()
        assert health['scrubber_trips'] >= 2
        assert access_tok not in r_h.get_data(as_text=True)
        assert refresh_tok not in r_h.get_data(as_text=True)

    def test_negative_oauth2_never_syncs_to_openclaw_env_while_apikey_still_syncs(self, mcp_env):
        clients_dir = mcp_env['clients_dir']
        compose_dir = clients_dir / 'tenant-alpha' / 'compose'
        compose_dir.mkdir(parents=True, exist_ok=True)
        oc_env = compose_dir / '.openclaw.env'
        oc_env.write_text('# existing\n', encoding='utf-8')

        # Seed OAuth2 credential AND attempt sync_credential -> MUST NOT write to .openclaw.env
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

        # Non-OAuth api_key still extracts env vars cleanly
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

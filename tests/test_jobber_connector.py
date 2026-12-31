"""Tests for built-in Jobber OAuth2 connector & one-way MCP tools (host 080 Part B - OVU half).

Covers:
  - Catalog & OAuth2 flow:
    - `jobber` is registered in `config/connectors-catalog.json` with relay redirect,
      form-body client auth, `app_scopes` = clients:read/write + requests:read/write,
      and stays honestly unconfigured until JOBBER_OAUTH_CLIENT_ID/_SECRET are set.
    - Authorize URL uses `https://connect.jam-bot.com/api/vault/oauth/relay/jobber` +
      signed relay state; token exchange records Jobber `{ account { id name } }` detail;
      refresh rotation atomically persists new single-use `refresh_token`.
  - One-way MCP proxy tools (`jobber.find_clients`, `jobber.create_client`,
    `jobber.find_requests`, `jobber.create_request`):
    - Strictly ONE-WAY: zero update/edit or delete tools exist for `jobber`.
    - Default read-only policy allows `find_clients` & `find_requests` while refusing
      `create_client` & `create_request` (`403 scope_disabled`, 0 upstream calls).
    - Enabling `allow_write: True` allows `create_client` & `create_request`, sends
      `X-JOBBER-GRAPHQL-VERSION: 2025-04-16` and `Authorization: Bearer <token>` only
      to `api.getjobber.com`.
    - Non-empty Jobber `userErrors` or top-level GraphQL `errors` sets `isError=True`
      (`code='error_in_answer'`), never silent success.
    - Any echoed `access_token` or `refresh_token` is scrubbed (`scrubber_trips` > 0).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from flask import Flask

from routes.mcp_connectors import mcp_connectors_bp
from routes.vault import vault_bp
from services import connectors as connectors_svc
from services import mcp_connectors_proxy as proxy
from services import vault


def _tok(label: str) -> str:
    """Runtime-built synthetic token (Rule 10: zero literal secret-format strings)."""
    return 'jb' + '-tok-' + label + '-a1b2c3d4e5'


def _seed_jobber_token(
    clients_dir: Path,
    tenant: str,
    access_token: str,
    refresh_token: str,
    *,
    expires_at: str = '',
) -> Path:
    oauth_dir = clients_dir / tenant / 'vault' / 'oauth'
    oauth_dir.mkdir(parents=True, exist_ok=True)
    path = oauth_dir / 'jobber.json'
    path.write_text(
        json.dumps({
            'access_token': access_token,
            'refresh_token': refresh_token,
            'token_type': 'Bearer',
            'expires_at': expires_at,
            'connected_account': 'Northstar Field Services',
            'connected_at': '2026-12-31T16:00:00+00:00',
            'scopes': ['clients:read', 'clients:write', 'requests:read', 'requests:write'],
        }),
        encoding='utf-8',
    )
    return path


@pytest.fixture()
def jobber_env(tmp_path, monkeypatch):
    clients_dir = tmp_path / 'clients'
    clients_dir.mkdir()
    monkeypatch.setattr(vault, '_CLIENTS_DIR', clients_dir)
    monkeypatch.setattr(vault, '_RUNTIME_VAULT_DIR', tmp_path / 'no-runtime-vault')
    monkeypatch.setattr(vault, '_PLATFORM_CATALOG_PATH', tmp_path / 'no-platform-catalog.json')
    monkeypatch.setattr(vault, '_PLATFORM_OAUTH_ENV', tmp_path / 'platform-oauth.env')
    monkeypatch.setattr(vault, '_PLATFORM_OAUTH_PATH', tmp_path / 'no-legacy-oauth.json')
    monkeypatch.setattr(vault, '_catalog_cache', None)

    agent_key = _tok('agent-test-dev')
    monkeypatch.setenv('JAMBOT_TENANT', 'test-dev')
    monkeypatch.setenv('DOMAIN', 'test-dev.jam-bot.com')
    monkeypatch.setenv('AGENT_API_KEY', agent_key)
    monkeypatch.delenv('MCP_CONNECTORS_PROXY_OFF', raising=False)
    monkeypatch.delenv('JOBBER_OAUTH_CLIENT_ID', raising=False)
    monkeypatch.delenv('JOBBER_OAUTH_CLIENT_SECRET', raising=False)

    app = Flask(__name__)
    app.config['TESTING'] = True
    app.register_blueprint(mcp_connectors_bp)
    app.register_blueprint(vault_bp)

    yield {
        'app': app,
        'client': app.test_client(),
        'clients_dir': clients_dir,
        'agent_key': agent_key,
        'tmp_path': tmp_path,
        'monkeypatch': monkeypatch,
    }


class TestJobberCatalogAndOAuth:
    def test_jobber_catalog_entry_and_relay_authorize_exchange_and_rotating_refresh(self, jobber_env):
        mp = jobber_env['monkeypatch']
        entry = vault.get_catalog_credential('jobber')
        assert entry is not None, 'jobber missing from connectors-catalog.json'
        assert entry['type'] == 'oauth2'
        assert 'five paying Jobber accounts' in entry.get('_note', '')
        oauth = entry['oauth']
        assert oauth['provider'] == 'jobber'
        assert oauth['auth_url'] == 'https://api.getjobber.com/api/oauth/authorize'
        assert oauth['token_url'] == 'https://api.getjobber.com/api/oauth/token'
        assert oauth['token_auth'] == 'body'
        assert oauth['redirect'] == 'relay'
        assert set(oauth['app_scopes']) == {
            'clients:read',
            'clients:write',
            'requests:read',
            'requests:write',
        }

        # Negative control: without BOTH JOBBER_OAUTH_CLIENT_ID and JOBBER_OAUTH_CLIENT_SECRET, authorize URL is None
        assert vault.build_oauth_url('jobber', 'test-dev', 'test-dev.jam-bot.com') is None
        mp.setenv('JOBBER_OAUTH_CLIENT_ID', 'jb-client-id-synthetic')
        assert vault.build_oauth_url('jobber', 'test-dev', 'test-dev.jam-bot.com') is None
        mp.delenv('JOBBER_OAUTH_CLIENT_ID', raising=False)
        client_secret = _tok('client-secret')
        mp.setenv('JOBBER_OAUTH_CLIENT_SECRET', client_secret)
        assert vault.build_oauth_url('jobber', 'test-dev', 'test-dev.jam-bot.com') is None

        # Configure relay + Jobber platform OAuth credentials
        signing_key = b'r' * 32
        mp.setenv('OAUTH_RELAY_BASE_URL', 'https://connect.jam-bot.com')
        mp.setattr(connectors_svc, 'load_relay_signing_key', lambda: signing_key)
        mp.setenv('JOBBER_OAUTH_CLIENT_ID', 'jb-client-id-synthetic')
        mp.setenv('JOBBER_OAUTH_CLIENT_SECRET', client_secret)

        auth_url = vault.build_oauth_url('jobber', 'test-dev', 'test-dev.jam-bot.com')
        assert auth_url is not None
        parsed = urlparse(auth_url)
        assert f'{parsed.scheme}://{parsed.netloc}{parsed.path}' == 'https://api.getjobber.com/api/oauth/authorize'
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        assert qs['client_id'] == 'jb-client-id-synthetic'
        assert qs['redirect_uri'] == 'https://connect.jam-bot.com/api/vault/oauth/relay/jobber'
        assert qs['response_type'] == 'code'
        assert qs['state'].startswith('v1.')
        assert 'scope' not in qs  # Jobber scopes are fixed at app creation

        # Mock token exchange + GraphQL account detail + subsequent rotating refresh
        access_1 = _tok('access-1')
        refresh_1 = _tok('refresh-1')
        access_2 = _tok('access-2')
        refresh_2 = _tok('refresh-2')
        post_calls = []

        class _Resp:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self.ok = 200 <= status_code < 300
                self._payload = payload
                self.text = json.dumps(payload)

            def json(self):
                return self._payload

        def fake_post(url, data=None, json=None, headers=None, timeout=15, **kwargs):
            post_calls.append({'url': url, 'data': data, 'json': json, 'headers': headers})
            if url == 'https://api.getjobber.com/api/oauth/token':
                assert json is None
                assert not (headers or {}).get('Authorization')
                assert data['client_secret'] == client_secret
                if data.get('grant_type') == 'authorization_code':
                    assert data['redirect_uri'] == 'https://connect.jam-bot.com/api/vault/oauth/relay/jobber'
                    assert data['client_id'] == 'jb-client-id-synthetic'
                    return _Resp(200, {
                        'access_token': access_1,
                        'refresh_token': refresh_1,
                        'expires_in': 3600,
                        'token_type': 'Bearer',
                    })
                if data.get('grant_type') == 'refresh_token':
                    assert data['refresh_token'] == refresh_1
                    return _Resp(200, {
                        'access_token': access_2,
                        'refresh_token': refresh_2,
                        'expires_in': 3600,
                        'token_type': 'Bearer',
                    })
            if url == 'https://api.getjobber.com/api/graphql':
                assert headers.get('X-JOBBER-GRAPHQL-VERSION') == '2025-04-16'
                assert headers.get('Authorization') == f'Bearer {access_1}'
                return _Resp(200, {'data': {'account': {'id': 'gid://jobber/Account/99', 'name': 'Northstar Field Services'}}})
            raise AssertionError(f'Unexpected URL: {url}')

        mp.setattr(vault.requests, 'post', fake_post)
        exch = vault.exchange_oauth_code('jobber', 'code-abc', 'test-dev')
        assert exch == {'ok': True, 'account': 'Northstar Field Services'}

        st = vault.get_oauth_status('test-dev', 'jobber')
        assert st['connected'] is True
        assert st['account'] == 'Northstar Field Services'

        # Force expiry to verify single-use rotating refresh_token persistence
        raw = vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False)
        raw['expires_at'] = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        vault._write_oauth_token('test-dev', 'jobber', raw)

        refreshed_tok = vault.get_fresh_oauth_token('test-dev', 'jobber')
        assert refreshed_tok == access_2
        stored = vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False)
        assert stored['refresh_token'] == refresh_2

        # Negative control: GraphQL top-level errors in AccountInfo must not mask as valid account
        mp.setattr(
            vault.requests,
            'post',
            lambda url, **kw: _Resp(200, {'errors': [{'message': 'Invalid token'}], 'data': {'account': {'name': 'Wrong'}}}),
        )
        assert vault._get_oauth_account_detail('jobber', access_2) == {'account': ''}

    def test_a1_rejected_refresh_sets_needs_reconnect_transient_does_not_and_new_signin_clears(self, jobber_env):
        mp = jobber_env['monkeypatch']
        signing_key = b'r' * 32
        client_secret = _tok('a1-secret')
        mp.setenv('OAUTH_RELAY_BASE_URL', 'https://connect.jam-bot.com')
        mp.setattr(connectors_svc, 'load_relay_signing_key', lambda: signing_key)
        mp.setenv('JOBBER_OAUTH_CLIENT_ID', 'jb-client-id-a1')
        mp.setenv('JOBBER_OAUTH_CLIENT_SECRET', client_secret)

        class _Resp:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self.ok = 200 <= status_code < 300
                self._payload = payload
                self.text = json.dumps(payload)

            def json(self):
                return self._payload

        access_init = _tok('a1-access-1')
        refresh_init = _tok('a1-refresh-1')
        access_reauth = _tok('a1-access-2')
        refresh_reauth = _tok('a1-refresh-2')

        def post_signin_1(url, data=None, json=None, headers=None, timeout=15, **kw):
            if url == 'https://api.getjobber.com/api/oauth/token':
                return _Resp(200, {'access_token': access_init, 'refresh_token': refresh_init, 'expires_in': 3600})
            return _Resp(200, {'data': {'account': {'id': 'gid://jobber/Account/1', 'name': 'A1 Field Co'}}})

        mp.setattr(vault.requests, 'post', post_signin_1)
        assert vault.exchange_oauth_code('jobber', 'code-init', 'test-dev')['ok'] is True
        assert vault.get_oauth_status('test-dev', 'jobber')['connected'] is True

        # Expire access token so get_fresh_oauth_token must refresh
        raw = vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False)
        raw['expires_at'] = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        vault._write_oauth_token('test-dev', 'jobber', raw)

        # 1. Transient network timeout & 503 outage MUST NOT set needs_reconnect or disconnect
        def post_timeout(url, **kw):
            raise vault.requests.exceptions.Timeout('read timed out')

        mp.setattr(vault.requests, 'post', post_timeout)
        assert vault.get_fresh_oauth_token('test-dev', 'jobber') is None
        assert not vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False).get('needs_reconnect')
        assert vault.get_oauth_status('test-dev', 'jobber')['connected'] is True

        mp.setattr(vault.requests, 'post', lambda url, **kw: _Resp(503, {'error': 'temporarily_unavailable'}))
        assert vault.get_fresh_oauth_token('test-dev', 'jobber') is None
        assert not vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False).get('needs_reconnect')
        assert vault.get_oauth_status('test-dev', 'jobber')['connected'] is True

        mp.setattr(vault.requests, 'post', lambda url, **kw: _Resp(429, {'error': 'rate_limit_exceeded'}))
        assert vault.get_fresh_oauth_token('test-dev', 'jobber') is None
        assert not vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False).get('needs_reconnect')
        assert vault.get_oauth_status('test-dev', 'jobber')['connected'] is True

        mp.setattr(vault.requests, 'post', lambda url, **kw: _Resp(502, {'error': 'bad_gateway'}))
        assert vault.get_fresh_oauth_token('test-dev', 'jobber') is None
        assert not vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False).get('needs_reconnect')
        assert vault.get_oauth_status('test-dev', 'jobber')['connected'] is True

        # Empty-body proxy 400 without an OAuth error payload must not mark needs_reconnect
        mp.setattr(vault.requests, 'post', lambda url, **kw: _Resp(400, {}))
        assert vault.get_fresh_oauth_token('test-dev', 'jobber') is None
        assert not vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False).get('needs_reconnect')
        assert vault.get_oauth_status('test-dev', 'jobber')['connected'] is True

        # 2. Provider REJECTS rotated/spent refresh token (HTTP 400 invalid_grant) -> save needs_reconnect & report not connected
        reject_calls = []

        def post_rejected(url, **kw):
            reject_calls.append(url)
            return _Resp(400, {'error': 'invalid_grant', 'error_description': 'Refresh token invalid or already rotated'})

        mp.setattr(vault.requests, 'post', post_rejected)
        assert vault.get_fresh_oauth_token('test-dev', 'jobber') is None
        assert len(reject_calls) == 1
        saved_after_reject = vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False)
        assert saved_after_reject.get('needs_reconnect') is True
        assert saved_after_reject.get('needs_reconnect_reason') == 'invalid_grant'
        st_rejected = vault.get_oauth_status('test-dev', 'jobber')
        assert st_rejected['connected'] is False
        assert st_rejected.get('needs_reconnect') is True
        cred_items = {c['id']: c for c in vault.get_credentials_status('test-dev')}
        assert cred_items['jobber']['has_value'] is False
        assert cred_items['jobber'].get('needs_reconnect') is True
        # Subsequent get_fresh_oauth_token calls short-circuit without hammering provider again
        assert vault.get_fresh_oauth_token('test-dev', 'jobber') is None
        assert len(reject_calls) == 1

        # 3. A new sign-in clears needs_reconnect and reports connected=True again
        def post_signin_2(url, data=None, json=None, headers=None, timeout=15, **kw):
            if url == 'https://api.getjobber.com/api/oauth/token':
                return _Resp(200, {'access_token': access_reauth, 'refresh_token': refresh_reauth, 'expires_in': 3600})
            return _Resp(200, {'data': {'account': {'id': 'gid://jobber/Account/1', 'name': 'A1 Field Co'}}})

        mp.setattr(vault.requests, 'post', post_signin_2)
        assert vault.exchange_oauth_code('jobber', 'code-reauth', 'test-dev')['ok'] is True
        reauthed = vault._read_oauth_token('test-dev', 'jobber', auto_migrate=False)
        assert not reauthed.get('needs_reconnect')
        assert vault.get_oauth_status('test-dev', 'jobber')['connected'] is True

        # 4. Also cover HTTP 200 OAuth error payload (GitHub style) and HTTP 401 token rejection
        cat = vault.get_catalog_credential('jobber')
        app_creds = {'client_id': 'jb-client-id-a1', 'client_secret': client_secret}
        mp.setattr(vault.requests, 'post', lambda url, **kw: _Resp(200, {'error': 'bad_refresh_token'}))
        assert vault._token_request(cat['oauth'], app_creds, {'grant_type': 'refresh_token'})['_provider_rejected'] is True
        for status, body, gone in [
            (401, {'error': 'invalid_grant'}, True),
            (401, {'message': 'The refresh token is not valid'}, True),
            (400, {'error': 'x', 'error_description': 'Refresh token has been revoked'}, True),
            # OUR app details or the request are wrong: every client would be cut off at once
            (401, {'error': 'invalid_client'}, False),
            (400, {'error': 'invalid_client', 'error_description': 'refresh token client expired'}, False),
            (400, {'error': 'unauthorized_client'}, False),
            (400, {'error': 'invalid_request', 'error_description': 'refresh_token is missing'}, False),
            (403, {'error': 'access_denied'}, False),
            (401, {}, False),
            (429, {'error': 'invalid_grant'}, False),
        ]:
            mp.setattr(vault.requests, 'post', lambda url, _r=_Resp(status, body), **kw: _r)
            got = vault._token_request(cat['oauth'], app_creds, {'grant_type': 'refresh_token'})
            assert got['_provider_rejected'] is gone, (status, body)

        # Jobber answers in plain text, not JSON (measured 2026-12-31 with a made-up app)
        class _Plain:
            status_code, ok = 401, False

            def __init__(self, text):
                self.text = text

            def json(self):
                raise ValueError('not json')

        for text, gone in [
            ('The provided client id and secret do not match an existing application', False),
            ('The refresh token is not valid', True),
        ]:
            mp.setattr(vault.requests, 'post', lambda url, _r=_Plain(text), **kw: _r)
            got = vault._token_request(cat['oauth'], app_creds, {'grant_type': 'refresh_token'})
            assert got['_provider_rejected'] is gone, text


class TestJobberOneWayMcpTools:
    def test_strictly_one_way_toolset_has_no_update_or_delete_tools(self):
        all_tools = proxy.all_registered_tools()
        jobber_tools = {name: t for name, t in all_tools.items() if t.connector_id == 'jobber'}
        assert set(jobber_tools.keys()) == {
            'jobber.find_clients',
            'jobber.create_client',
            'jobber.find_requests',
            'jobber.create_request',
        }
        for name, tool in jobber_tools.items():
            assert tool.allowed_hosts == ('api.getjobber.com',)
            assert tool.access_level in ('read', 'write')
            assert 'delete' not in name and 'update' not in name and 'edit' not in name

    def test_policy_gate_graphql_execution_user_errors_and_secret_scrubbing(self, jobber_env):
        app = jobber_env['app']
        client = jobber_env['client']
        hdrs = {'X-Agent-Key': jobber_env['agent_key']}
        jb_access = _tok('jb-access')
        jb_refresh = _tok('jb-refresh')
        _seed_jobber_token(jobber_env['clients_dir'], 'test-dev', jb_access, jb_refresh)

        graphql_calls = []

        def fake_http(method, url, *, headers, params=None, json_body=None, timeout=15.0):
            graphql_calls.append({
                'method': method,
                'url': url,
                'headers': dict(headers),
                'json': json_body,
            })
            assert method == 'POST'
            assert url == 'https://api.getjobber.com/api/graphql'
            assert headers.get('Authorization') == f'Bearer {jb_access}'
            assert headers.get('X-JOBBER-GRAPHQL-VERSION') == '2025-04-16'
            q = (json_body or {}).get('query', '')
            variables = (json_body or {}).get('variables') or {}
            if 'clients(' in q:
                return 200, {
                    'data': {
                        'clients': {
                            'nodes': [{
                                'id': 'gid://jobber/Client/101',
                                'firstName': 'Ann',
                                'lastName': 'Lee',
                                'companyName': '',
                                'isCompany': False,
                                'emails': [{'address': 'ann@home.example', 'primary': True}],
                                'phones': [{'number': '(480) 444-0100', 'primary': True}],
                                'defaultProperty': {'id': 'gid://jobber/Property/201'},
                            }],
                            'pageInfo': {'endCursor': None, 'hasNextPage': False},
                        },
                    },
                }
            if 'clientCreate(' in q:
                inp = variables['input']
                if inp.get('firstName') == 'TRIGGER_USER_ERROR':
                    return 200, {
                        'data': {
                            'clientCreate': {
                                'client': None,
                                'userErrors': [{'message': f'Email invalid (echo {jb_access})', 'path': ['emails']}],
                            },
                        },
                    }
                return 200, {
                    'data': {
                        'clientCreate': {
                            'client': {
                                'id': 'gid://jobber/Client/102',
                                'firstName': inp.get('firstName', ''),
                                'lastName': inp.get('lastName', ''),
                                'companyName': inp.get('companyName', ''),
                                'isCompany': bool(inp.get('isCompany', False)),
                                'emails': inp.get('emails', []),
                                'phones': inp.get('phones', []),
                                'defaultProperty': {'id': 'gid://jobber/Property/202'},
                            },
                            'userErrors': [],
                        },
                    },
                }
            if 'requests(' in q:
                if variables.get('clientId') == 'TRIGGER_TOP_LEVEL_GQL_ERROR':
                    return 200, {
                        'errors': [{'message': 'Throttled'}],
                        'data': None,
                    }
                return 200, {
                    'data': {
                        'requests': {
                            'nodes': [],
                            'pageInfo': {'endCursor': None, 'hasNextPage': False},
                        },
                    },
                }
            if 'requestCreate(' in q:
                inp = variables['input']
                if inp['title'] == 'TRIGGER_REQ_USER_ERROR':
                    return 200, {
                        'data': {
                            'requestCreate': {
                                'request': None,
                                'userErrors': [{'message': 'Client does not exist', 'path': ['input', 'clientId']}],
                            },
                        },
                    }
                return 200, {
                    'data': {
                        'requestCreate': {
                            'request': {
                                'id': 'gid://jobber/Request/301',
                                'title': inp['title'],
                                'requestStatus': 'new',
                                'createdAt': '2026-12-31T16:40:00Z',
                            },
                            'userErrors': [],
                        },
                    },
                }
            raise AssertionError(f'Unhandled query: {q}')

        app.config['MCP_CONNECTORS_HTTP_CLIENT'] = fake_http

        # 1. Default read-only policy: tools/list shows ONLY read tools; create_client refused 403
        r_list = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {},
        })
        assert r_list.status_code == 200
        names = [t['name'] for t in r_list.get_json()['result']['tools']]
        assert names == ['jobber.find_clients', 'jobber.find_requests']

        r_blocked = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0',
            'id': 2,
            'method': 'tools/call',
            'params': {
                'name': 'jobber.create_client',
                'arguments': {'first_name': 'Ben', 'last_name': 'Cole', 'phone': '480-444-0101'},
            },
        })
        assert r_blocked.status_code == 403
        assert r_blocked.get_json()['code'] == 'scope_disabled'
        r_blocked_req = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0',
            'id': 20,
            'method': 'tools/call',
            'params': {
                'name': 'jobber.create_request',
                'arguments': {'client_id': 'gid://jobber/Client/101', 'title': 'Blocked write'},
            },
        })
        assert r_blocked_req.status_code == 403
        assert r_blocked_req.get_json()['code'] == 'scope_disabled'
        assert len(graphql_calls) == 0

        # 2. Read tool succeeds under default policy
        r_find = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0',
            'id': 3,
            'method': 'tools/call',
            'params': {'name': 'jobber.find_clients', 'arguments': {'first': 25, 'search_term': '444-0100'}},
        })
        assert r_find.status_code == 200
        res_find = r_find.get_json()['result']
        assert res_find['isError'] is False
        nodes = res_find['structuredContent']['data']['data']['clients']['nodes']
        assert len(nodes) == 1
        assert nodes[0]['id'] == 'gid://jobber/Client/101'

        # 3. Enable allow_write via policy -> create_client + create_request succeed
        proxy.set_connector_policy('test-dev', 'jobber', enabled=True, allow_write=True, allow_destructive=False)

        r_create_c = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0',
            'id': 4,
            'method': 'tools/call',
            'params': {
                'name': 'jobber.create_client',
                'arguments': {
                    'first_name': 'Ben',
                    'last_name': 'Cole',
                    'email': 'ben@home.example',
                    'phone': '480-444-0101',
                },
            },
        })
        assert r_create_c.status_code == 200
        res_cc = r_create_c.get_json()['result']
        assert res_cc['isError'] is False
        created_client = res_cc['structuredContent']['data']['data']['clientCreate']['client']
        assert created_client['id'] == 'gid://jobber/Client/102'

        r_create_r = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0',
            'id': 5,
            'method': 'tools/call',
            'params': {
                'name': 'jobber.create_request',
                'arguments': {
                    'client_id': created_client['id'],
                    'title': '[jb:lead:501] Service Quote — Ben Cole',
                    'assessment_instructions': 'Standard exterior inspection; phone 480-444-0101',
                },
            },
        })
        assert r_create_r.status_code == 200
        res_cr = r_create_r.get_json()['result']
        assert res_cr['isError'] is False
        created_req = res_cr['structuredContent']['data']['data']['requestCreate']['request']
        assert created_req['id'] == 'gid://jobber/Request/301'

        # 4. Negative control: Jobber 200 with non-empty userErrors marks isError=True AND scrubs echoed token
        r_uerr = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0',
            'id': 6,
            'method': 'tools/call',
            'params': {
                'name': 'jobber.create_client',
                'arguments': {'first_name': 'TRIGGER_USER_ERROR', 'last_name': 'Fail'},
            },
        })
        assert r_uerr.status_code == 200
        raw_text = r_uerr.get_data(as_text=True)
        assert jb_access not in raw_text
        assert jb_refresh not in raw_text
        res_uerr = r_uerr.get_json()['result']
        assert res_uerr['isError'] is True
        assert res_uerr['structuredContent']['code'] == 'error_in_answer'
        health = client.get('/mcp/connectors/health', headers=hdrs).get_json()
        assert health['scrubber_trips'] >= 1

        # 5. Negative control: 200 response with top-level GraphQL `errors` on a read tool marks isError=True
        r_gql_err = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0',
            'id': 7,
            'method': 'tools/call',
            'params': {
                'name': 'jobber.find_requests',
                'arguments': {'client_id': 'TRIGGER_TOP_LEVEL_GQL_ERROR'},
            },
        })
        assert r_gql_err.status_code == 200
        res_gql_err = r_gql_err.get_json()['result']
        assert res_gql_err['isError'] is True
        assert res_gql_err['structuredContent']['code'] == 'error_in_answer'

        # 6. Negative control: requestCreate userErrors marks isError=True; invalid `first` type is rejected cleanly
        r_req_uerr = client.post('/mcp/connectors', headers=hdrs, json={
            'jsonrpc': '2.0',
            'id': 8,
            'method': 'tools/call',
            'params': {
                'name': 'jobber.create_request',
                'arguments': {'client_id': created_client['id'], 'title': 'TRIGGER_REQ_USER_ERROR'},
            },
        })
        assert r_req_uerr.status_code == 200
        assert r_req_uerr.get_json()['result']['isError'] is True
        assert proxy._jobber_bounded_first(50, 25) == 50
        with pytest.raises(ValueError):
            proxy._jobber_bounded_first(True, 25)
        with pytest.raises(ValueError):
            proxy._jobber_bounded_first('not-an-int', 25)

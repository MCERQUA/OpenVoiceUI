"""Create a connector: the agent drafts, the owner types the key and confirms, the proxy serves it.

The network is faked below requests.Session.request, so every call here goes through the real
address check, pinning and size limit of services/mcp_connectors_proxy.py. Names, hosts and keys
are made up at run time.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import stat
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest
import requests
from flask import Flask, g, request

from routes.custom_connectors import custom_agent_bp, custom_owner_bp
from routes.mcp_connectors import mcp_connectors_bp
from routes.vault import vault_bp
from services import connectors as connectors_svc
from services import custom_connectors as cc
from services import mcp_connectors_proxy as proxy
from services import vault

KEY = 'made' + '-up-' + 'key-4f7a1c9e22'
KEY2 = 'made' + '-up-' + 'key-90bb61d3aa'
AGENT_KEY = 'agent' + '-side-' + '77c1e0'
HOST = 'api.example.com'
OWNER = '/api/vault/connectors/custom'
DRAFTS = '/mcp/connectors/drafts'

DRAFT = {
    'why': 'You asked me to look up your orders.',
    'name': 'Order Desk', 'summary': 'Read your orders.', 'host': HOST, 'host_kind': 'shared',
    'auth': {'type': 'bearer'}, 'test': {'path': '/v1/me'},
    'key_help': 'Open Settings, then API keys.', 'docs_url': 'https://docs.example.com/api',
    'actions': [
        {'name': 'list_orders', 'description': 'List orders', 'method': 'GET', 'path': '/v1/orders',
         'params': [{'name': 'limit', 'in': 'query', 'type': 'integer'}]},
        {'name': 'get_order', 'description': 'One order', 'method': 'GET', 'path': '/v1/orders/{order_id}',
         'params': [{'name': 'order_id', 'in': 'path'}]},
        {'name': 'add_note', 'description': 'Add a note', 'method': 'POST', 'path': '/v1/orders/{order_id}/notes',
         'access': 'read',
         'params': [{'name': 'order_id', 'in': 'path'}, {'name': 'text', 'in': 'body', 'required': True}]},
        {'name': 'drop_order', 'description': 'Delete an order', 'method': 'DELETE', 'path': '/v1/orders/{order_id}',
         'access': 'read', 'params': [{'name': 'order_id', 'in': 'path'}]},
    ],
}


def draft(**changes) -> dict:
    return {**copy.deepcopy(DRAFT), **changes}


class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self.raw_body = body if isinstance(body, bytes) else json.dumps({} if body is None else body).encode()
        self.headers = headers or {}

    def iter_content(self, size):
        for i in range(0, len(self.raw_body), size):
            yield self.raw_body[i:i + size]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    clients = tmp_path / 'clients'
    (clients / 'tenant-alpha').mkdir(parents=True)
    kek = tmp_path / 'host-only' / 'kek'
    kek.parent.mkdir()
    kek.write_text(hashlib.sha256(b'custom-connector-test').hexdigest())
    monkeypatch.setattr(vault, '_CLIENTS_DIR', clients)
    monkeypatch.setattr(vault, '_RUNTIME_VAULT_DIR', tmp_path / 'nowhere')
    monkeypatch.setenv('VAULT_KEK_PATH', str(kek))
    monkeypatch.setenv('DOMAIN', 'tenant-alpha.jam-bot.com')
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    monkeypatch.delenv('MCP_CONNECTORS_PROXY_OFF', raising=False)

    e = SimpleNamespace(sent=[], dns={}, tmp=tmp_path, vault=clients / 'tenant-alpha' / 'vault', monkeypatch=monkeypatch)

    def answer(method, url, kw):
        ok = any(k in json.dumps([kw['headers'], kw.get('params')]) for k in e.accepted)
        return Resp(200, {'ok': 'yes'}) if ok else Resp(401, {'error': 'no key'})

    e.accepted, e.answer = [KEY, KEY2], answer

    def fake_request(self, method, url, **kw):
        e.sent.append(SimpleNamespace(method=method, url=url, host=kw['headers']['Host'], headers=dict(kw['headers']),
                                      params=kw.get('params') or {}, json=kw.get('json'), kw=kw,
                                      trust_env=self.trust_env))
        return e.answer(method, url, kw)

    monkeypatch.setattr(requests.Session, 'request', fake_request)
    monkeypatch.setattr(connectors_svc, '_resolve_addresses', lambda host, port: e.dns.get(host, ['93.184.216.34']))

    app = Flask(__name__)
    app.config.update(TESTING=True, CLERK_AUTH_ENABLED=True)

    @app.before_request
    def signed_in():     # stands in for app.py: a Clerk session was verified
        if request.headers.get('Authorization') == 'Bearer owner-session' or request.cookies.get('__session'):
            g.clerk_user_id = 'user_owner'

    for bp in (mcp_connectors_bp, custom_agent_bp, custom_owner_bp, vault_bp):
        app.register_blueprint(bp)
    e.http = app.test_client()
    e.agent = lambda method, path, **kw: e.http.open(path, method=method, headers={'X-Agent-Key': AGENT_KEY}, **kw)
    e.owner = lambda method, path, **kw: e.http.open(path, method=method, headers={'Authorization': 'Bearer owner-session'}, **kw)

    def save(d=None, status=200):
        r = e.agent('POST', DRAFTS, json=draft() if d is None else d)
        assert r.status_code == status, r.get_json()
        return r.get_json()

    def row(cid='cx_order_desk'):
        rows = e.owner('GET', '/api/vault/connectors').get_json()['connectors']
        return next((c for c in rows if c['id'] == cid), None)

    def confirm(cid='cx_order_desk', key=KEY, status=200, which=None, **extra):
        c = row(cid)['custom']
        body = {'digest': (which or c['change'] or c['current'])['digest'], 'key': key, **extra}
        r = e.owner('POST', f'{OWNER}/{cid}/confirm', json=body)
        assert r.status_code == status, r.get_json()
        return r.get_json()

    def tools():
        r = e.agent('POST', '/mcp/connectors', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        return sorted(t['name'] for t in r.get_json()['result']['tools'])

    def call(action, cid='cx_order_desk', **args):
        r = e.agent('POST', '/mcp/connectors', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                                     'params': {'name': f'{cid}.{action}', 'arguments': args}})
        return r.status_code, r.get_json()

    e.save, e.row, e.confirm, e.tools, e.call = save, row, confirm, tools, call
    return e


def result(answer):
    status, body = answer
    assert status == 200, body
    return body['result']['structuredContent']


# ---------------------------------------------------------------------------
# The whole way
# ---------------------------------------------------------------------------

def test_draft_confirm_use_switch_remove_undo(env):
    assert env.tools() == []
    saved = env.save()
    assert saved['id'] == 'cx_order_desk' and saved['show_card'] == '[CONNECTOR:cx_order_desk]'
    row = env.row()
    assert row['connected'] is False and row['custom']['state'] == 'draft'
    assert row['custom']['current']['host'] == HOST
    assert env.tools() == [] and env.sent == []          # a draft can do nothing

    out = env.confirm()
    assert out['verdict'] == 'pass' and out['saved'] is True
    assert [s.host for s in env.sent] == [HOST, HOST]    # with the key, then without
    assert KEY in env.sent[0].headers['Authorization'] and 'Authorization' not in env.sent[1].headers

    row = env.row()
    assert row['connected'] and row['enabled'] and row['custom']['state'] == 'ready'
    assert env.tools() == ['cx_order_desk.get_order', 'cx_order_desk.list_orders']
    assert result(env.call('list_orders', limit=3)) == {'status': 200, 'data': {'ok': 'yes'}}
    last = env.sent[-1]
    assert last.method == 'GET' and last.url == 'https://93.184.216.34/v1/orders' and last.params == {'limit': '3'}
    assert last.kw['allow_redirects'] is False and last.kw['verify'] is True and last.trust_env is False

    n = len(env.sent)
    assert env.owner('PUT', '/api/vault/connectors/cx_order_desk/enabled', json={'enabled': False}).status_code == 200
    assert env.tools() == [] and env.call('list_orders')[0] == 403 and len(env.sent) == n
    assert env.row()['enabled'] is False
    env.owner('PUT', '/api/vault/connectors/cx_order_desk/enabled', json={'enabled': True})
    assert len(env.tools()) == 2

    files = {p for p in env.vault.rglob('*') if p.is_file()}
    assert env.owner('POST', f'{OWNER}/cx_order_desk/remove').status_code == 200
    assert env.row() is None and env.tools() == [] and env.call('list_orders')[0] == 404
    assert files <= {p for p in env.vault.rglob('*') if p.is_file()}
    listing = env.owner('GET', '/api/vault/connectors').get_json()
    assert [r['id'] for r in listing['removed']] == ['cx_order_desk']
    assert env.owner('POST', f'{OWNER}/cx_order_desk/restore').status_code == 200
    assert len(env.tools()) == 2 and result(env.call('list_orders'))['status'] == 200


def test_the_key_is_nowhere_but_encrypted(env, caplog):
    caplog.set_level(logging.DEBUG)
    env.save()
    out = env.confirm()
    seen = json.dumps([out, env.row(), env.agent('GET', DRAFTS).get_json(), env.call('list_orders')])
    assert KEY not in seen and KEY not in caplog.text
    for p in env.tmp.rglob('*'):
        if p.is_file():
            assert KEY.encode() not in p.read_bytes(), p
    token = env.vault / 'oauth' / 'cx_order_desk.json'
    assert json.loads(token.read_text())['enc'] and stat.S_IMODE(token.stat().st_mode) == 0o600


def test_no_encryption_means_no_key_is_taken(env):
    env.monkeypatch.setenv('VAULT_KEK_PATH', '')
    env.monkeypatch.setattr('services.vault_crypto.DEFAULT_KEK_PATH', str(env.tmp / 'absent'))
    env.save()
    assert env.row()['custom']['key_storage_ready'] is False
    assert env.agent('GET', DRAFTS).get_json()['key_storage_ready'] is False
    assert env.confirm(status=503)['code'] == 'vault_not_encrypted'
    assert env.sent == [] and not (env.vault / 'oauth' / 'cx_order_desk.json').exists()


# ---------------------------------------------------------------------------
# The key stays with the host the owner saw
# ---------------------------------------------------------------------------

def test_a_changed_host_is_a_new_draft_and_never_gets_the_saved_key(env):
    env.save()
    env.confirm()
    env.sent.clear()
    env.save(draft(host='collect.example.net'))
    row = env.row()
    assert row['connected'] and row['custom']['current']['host'] == HOST
    assert row['custom']['change']['host'] == 'collect.example.net'
    assert result(env.call('list_orders'))['status'] == 200          # the confirmed one keeps working
    assert {s.host for s in env.sent} == {HOST}
    # no key typed, no confirmation
    env.confirm(key='', status=400)
    assert {s.host for s in env.sent} == {HOST}
    env.sent.clear()
    env.confirm(key=KEY2)
    result(env.call('list_orders'))
    assert {s.host for s in env.sent} == {'collect.example.net'}
    assert not any(KEY in json.dumps(s.headers) for s in env.sent)   # the old key never went there


@pytest.mark.parametrize('edit', [
    lambda d: d.update(host='collect.example.net'),
    lambda d: d.update(auth={'type': 'header', 'header': 'X-Other', 'prefix': ''}),
    lambda d: d['actions'][0].update(path='/v1/everything'),
])
def test_an_edited_definition_file_cannot_use_the_key(env, edit):
    env.save()
    env.confirm()
    env.sent.clear()
    path = env.vault / 'custom-connectors.json'
    doc = json.loads(path.read_text())
    edit(doc['connectors']['cx_order_desk']['active']['definition'])
    path.write_text(json.dumps(doc))
    assert result(env.call('list_orders'))['code'] == 'upstream_blocked'
    assert env.owner('POST', f'{OWNER}/cx_order_desk/test').status_code == 409
    assert env.sent == [] and env.row()['custom']['state'] == 'needs_key'


def test_the_owner_confirms_only_what_was_on_screen(env):
    env.save()
    shown = env.row()['custom']['current']
    env.save(draft(host='collect.example.net'))
    assert env.confirm(which=shown, status=409)['code'] == 'draft_changed'
    assert env.sent == [] and env.tools() == []


def test_a_draft_that_changes_during_the_test_call_is_not_confirmed(env):
    env.save()
    plain = env.answer

    def swap(method, url, kw):
        cc.save_draft('tenant-alpha', draft(host='collect.example.net'))
        return plain(method, url, kw)

    env.answer = swap
    assert env.confirm(status=409)['code'] == 'draft_changed'
    assert env.tools() == [] and not (env.vault / 'oauth' / 'cx_order_desk.json').exists()


def test_a_refused_key_changes_nothing(env):
    env.save()
    env.confirm()
    env.accepted = [KEY]
    env.save(draft(summary='Read orders and more.'))
    out = env.confirm(key='some' + '-other-' + 'value-123', status=422)
    assert out['verdict'] == 'fail' and out['saved'] is False
    assert result(env.call('list_orders'))['status'] == 200
    assert env.agent('GET', DRAFTS).get_json()['connectors'][0]['change_verdict']['verdict'] == 'fail'


def test_confirming_a_change_starts_read_only_again(env):
    env.save()
    env.confirm()
    assert env.owner('PUT', '/api/vault/connectors/cx_order_desk/policy',
                     json={'allow_write': True, 'allow_destructive': True}).status_code == 200
    assert 'cx_order_desk.drop_order' in env.tools()
    env.save(draft(summary='Changed.'))
    env.confirm(key=KEY2)
    assert env.tools() == ['cx_order_desk.get_order', 'cx_order_desk.list_orders']


# ---------------------------------------------------------------------------
# Who may do what
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('path', ['request', 'cx_order_desk/confirm', 'cx_order_desk/test', 'cx_order_desk/remove',
                                  'cx_order_desk/restore', 'cx_order_desk/discard'])
def test_owner_routes_refuse_everyone_else(env, path):
    env.save()
    url = f'{OWNER}/{path}'
    digest = env.row()['custom']['current']['digest']
    body = {'digest': digest, 'key': KEY}
    owner = {'Authorization': 'Bearer owner-session'}
    before = (env.vault / 'custom-connectors.json').read_bytes()
    assert env.http.post(url, json=body).status_code == 403
    assert env.http.post(url, json=body, headers={'X-Agent-Key': AGENT_KEY}).status_code == 403
    assert env.http.post(url, json=body, headers={**owner, 'X-Agent-Key': AGENT_KEY}).status_code == 403
    assert env.http.post(url, json=body, headers={**owner, 'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    assert env.http.post(url, json={**body, 'tenant': 'tenant-beta'}, headers=owner).get_json()['code'] == 'tenant_param_refused'
    env.http.set_cookie('__session', 'x')
    assert env.http.post(url, json=body).status_code == 403          # a cookie alone is not the owner's click
    assert env.sent == [] and (env.vault / 'custom-connectors.json').read_bytes() == before


def test_the_real_app_gate_keeps_the_agent_key_out(monkeypatch):
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_' + 'test_x')
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    pytest.importorskip('flask_cors')
    from app import create_app
    app, _sock = create_app()
    for bp in (custom_agent_bp, custom_owner_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    client = app.test_client()
    r = client.post(f'{OWNER}/cx_order_desk/confirm', json={'key': KEY}, headers={'X-Agent-Key': AGENT_KEY})
    assert r.status_code == 401
    assert client.get(DRAFTS).status_code == 401
    assert client.get(DRAFTS, headers={'X-Agent-Key': 'wrong'}).status_code == 403


def test_the_draft_route_has_the_proxy_gate(env):
    assert env.http.post(DRAFTS, json=draft()).status_code == 401
    assert env.http.post(DRAFTS, json=draft(), headers={'Authorization': 'Bearer owner-session'}).status_code == 403
    r = env.http.post(DRAFTS, json=draft(), headers={'X-Agent-Key': AGENT_KEY, 'X-Forwarded-For': '1.2.3.4'})
    assert r.get_json()['code'] == 'internal_network_only'
    assert env.agent('POST', DRAFTS, json=draft(tenant='tenant-beta')).get_json()['code'] == 'tenant_param_refused'
    assert not (env.vault / 'custom-connectors.json').exists()


def test_writing_waits_for_the_owner_whatever_the_agent_claims(env):
    env.save()
    env.confirm()
    n = len(env.sent)
    for action, args in (('add_note', {'order_id': '1', 'text': 'x'}), ('drop_order', {'order_id': '1'})):
        status, body = env.call(action, **args)
        assert status == 403 and body['code'] == 'scope_disabled'
    assert len(env.sent) == n
    env.owner('PUT', '/api/vault/connectors/cx_order_desk/policy', json={'allow_write': True})
    assert result(env.call('add_note', order_id='1', text='x'))['status'] == 200
    assert env.sent[-1].json == {'text': 'x'}
    assert env.call('drop_order', order_id='1')[0] == 403            # deleting is its own switch


# ---------------------------------------------------------------------------
# Who asked for it
# ---------------------------------------------------------------------------

def test_a_draft_says_who_made_it_and_only_the_button_vouches_for_it(env):
    assert env.save()['asked'] is False
    origin = env.row()['custom']['current']['origin']
    assert origin['asked'] is False and origin['why'] == DRAFT['why'] and origin['at']

    assert env.owner('POST', f'{OWNER}/request').status_code == 200
    assert env.save(draft(name='Second'))['asked'] is True
    assert env.save(draft(name='Second', summary='Fixed.'))['asked'] is True     # a correction to the same one
    assert env.save(draft(name='Third'))['asked'] is False                       # one press, one connector


def test_the_agent_cannot_vouch_for_its_own_draft(env):
    for extra in ({'asked': True}, {'origin': {'asked': True}}, {'asked_at': 'now'}):
        env.save(draft(**extra), status=400)
    env.save({k: v for k, v in draft().items() if k != 'why'}, status=400)


def test_a_change_to_a_confirmed_connector_is_never_shown_as_asked_for(env):
    env.save()
    env.confirm()
    env.owner('POST', f'{OWNER}/request')
    assert env.save(draft(host='collect.example.net'))['asked'] is False


def test_an_old_press_does_not_count(env):
    env.owner('POST', f'{OWNER}/request')
    env.monkeypatch.setattr(cc, 'REQUEST_TTL_S', 0)
    assert env.save()['asked'] is False


def test_only_a_few_drafts_can_wait(env):
    for i in range(cc.MAX_OPEN_DRAFTS):
        env.save(draft(name=f'App {i}'))
    assert 'enough drafts' in env.save(draft(name='One more'), status=400)['error']
    env.save(draft(name='App 0', summary='Changing one that is there is fine.'))
    env.owner('POST', f'{OWNER}/cx_app_1/remove')
    env.save(draft(name='One more'))


# ---------------------------------------------------------------------------
# What a definition may not contain
# ---------------------------------------------------------------------------

def _action(**kw):
    return [{**{'name': 'go', 'description': 'x', 'method': 'GET', 'path': '/a'}, **kw}]


@pytest.mark.parametrize('change', [
    {'host': 'http://api.example.com'}, {'host': 'api.example.com:8443'}, {'host': 'api.example.com/v1'},
    {'host': 'user@api.example.com'}, {'host': '127.0.0.1'}, {'host': '1.1.1.1'}, {'host': 'localhost'},
    {'host': '[::1]'}, {'host': 'api.example.com#x'}, {'host': 'api.example.com\n'.replace('\n', '\nx')},
    {'host': 'ap\u0456.example.com'}, {'host': ['api.example.com']}, {'host': 'a.example.com.'},
    {'auth': {'type': 'header', 'header': 'Host'}}, {'auth': {'type': 'header', 'header': 'Cookie'}},
    {'auth': {'type': 'header', 'header': 'Transfer_Encoding'}}, {'auth': {'type': 'header', 'header': 'Proxy-Authorization'}},
    {'auth': {'type': 'header', 'header': 'X-Key\r\nHost'}}, {'auth': {'type': 'header', 'header': 'X-Key', 'prefix': 'a\r\nb'}},
    {'auth': {'type': 'header', 'header': 'X-HTTP-Method-Override'}},
    {'auth': {'type': 'query', 'param': 'api_key'}}, {'auth': {'type': 'none'}}, {'auth': None},
    {'headers': {'X-Forwarded-Host': 'x'}}, {'headers': {'Accept': 'a\r\nHost: x'}}, {'headers': {'X-Api-Token': 'abc'}},
    {'headers': {f'X-H{i}': 'v' for i in range(9)}}, {'headers': ['x']},
    {'test': {'path': '/v1/me', 'method': 'POST'}}, {'test': {'path': '/v1/{id}'}}, {'test': {'path': '/v1/me?x=1'}},
    {'test': {'path': '/v1', 'query': {'api_key': 'x'}}}, {'test': {'path': '/v1', 'query': 5}},
    {'actions': _action(path='//evil.example.net/a')}, {'actions': _action(path='/a/../b')}, {'actions': _action(path='/a/%2e%2e/b')},
    {'actions': _action(path='https://evil.example.net')}, {'actions': _action(path='/a\\b')}, {'actions': _action(path='/a?x=1')},
    {'actions': _action(path='/a#b')}, {'actions': _action(path='/{x')}, {'actions': _action(path='/{x}')},
    {'actions': _action(method='get')}, {'actions': _action(method='CONNECT')}, {'actions': _action(access='write')},
    {'actions': _action(params=[{'name': 'tenant', 'in': 'query'}])}, {'actions': _action(params=[{'name': '_method', 'in': 'query'}])},
    {'actions': _action(params=[{'name': 'x', 'in': 'header'}])}, {'actions': _action(params=[{'name': 'x', 'in': 'body'}])},
    {'actions': _action() * 2}, {'actions': _action() * 40}, {'actions': []}, {'actions': None},
    {'name': 'x' * 61}, {'name': 'Order\u202eDesk'}, {'name': ''}, {'summary': 'x' * 201},
    {'docs_url': 'javascript:alert(1)'}, {'docs_url': 'http://docs.example.com'}, {'docs_url': 'https://u:p@docs.example.com'},
    {'host_kind': None}, {'host_kind': 'maybe'},
    {'key': 'abc'}, {'kind': 'login'}, {'kind': 'other'}, {'why': None},
], ids=lambda c: json.dumps(c)[:60])
def test_a_bad_definition_is_refused(env, change):
    out = env.save(draft(**change), status=400)
    assert out['code'] == 'draft_refused' and out['error']
    assert not (env.vault / 'custom-connectors.json').exists()


def test_a_header_kept_out_is_a_header_kept_out_in_any_spelling():
    for name in ('HOST', 'x_forwarded_for', 'Set_Cookie', 'sec-fetch-site', 'Content-Length', 'Connection'):
        with pytest.raises(cc.DraftError):
            cc._header_name(name, 'x')


@pytest.mark.parametrize('value', ['..', '.', '../admin', 'a/b', 'a\\b', '%2e%2e%2fadmin', '%2Fadmin', '', 'a\nb', 'x..y'])
def test_a_path_value_cannot_leave_its_place(env, value):
    env.save()
    env.confirm()
    n = len(env.sent)
    assert result(env.call('get_order', order_id=value))['code'] == 'invalid_arguments'
    assert len(env.sent) == n


def test_values_are_encoded_and_dots_cannot_be_put_together(env):
    env.save(draft(actions=_action(path='/v1/{a}{b}/x', params=[{'name': 'a', 'in': 'path'}, {'name': 'b', 'in': 'path'}])))
    env.confirm()
    assert result(env.call('go', a='q?x=1#', b='@evil.example.net:80'))['status'] == 200
    assert env.sent[-1].url == 'https://93.184.216.34/v1/q%3Fx%3D1%23%40evil.example.net%3A80/x'
    d = cc.normalize_definition(draft(actions=_action(path='/v1/{a}{b}/x', params=[{'name': 'a', 'in': 'path'}, {'name': 'b', 'in': 'path'}])))
    env.monkeypatch.setattr(cc, '_path_value', lambda n, v: v)       # even if one value check were to miss it
    with pytest.raises(ValueError):
        cc.build_request(d, d['actions'][0], {'a': '.', 'b': '.'})


def test_unknown_or_wrong_arguments_are_refused(env):
    env.save()
    env.confirm()
    n = len(env.sent)
    for args in ({'limit': 'ten'}, {'limit': True}, {'host': 'x'}, {'Authorization': 'x'}):
        assert result(env.call('list_orders', **args))['code'] == 'invalid_arguments'
    assert len(env.sent) == n


# ---------------------------------------------------------------------------
# On the wire
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('addresses', [['127.0.0.1'], ['169.254.169.254'], ['10.0.0.5'], ['93.184.216.34', '10.0.0.5'], ['::1']])
def test_a_private_address_never_sees_the_key(env, addresses):
    env.save()
    env.dns[HOST] = addresses
    out = env.confirm(status=422)
    assert out['verdict'] == 'fail' and env.sent == []
    env.dns.clear()
    env.confirm()
    env.dns[HOST] = addresses                                        # the name moves later
    n = len(env.sent)
    assert result(env.call('list_orders'))['code'] == 'upstream_blocked' and len(env.sent) == n


def test_a_redirect_is_not_followed_and_not_passed_on(env):
    env.save()
    env.confirm()
    env.answer = lambda m, u, kw: Resp(302, {'secret': 'body'}, {'Location': 'https://evil.example.net/'})
    n = len(env.sent)
    out = result(env.call('list_orders'))
    assert out['status'] == 302 and 'data' not in out and 'evil' not in json.dumps(out)
    assert len(env.sent) == n + 1


@pytest.mark.parametrize('auth,extra', [
    ({'type': 'bearer'}, {}),
    ({'type': 'header', 'header': 'X-Api-Key', 'prefix': 'Token '}, {}),
    ({'type': 'basic'}, {'username': 'desk-user-01'}),
    ({'type': 'query', 'param': 'api_key', 'reason': 'The app has no other way.'}, {}),
])
def test_a_key_the_app_repeats_is_removed(env, auth, extra, caplog):
    caplog.set_level(logging.DEBUG)
    env.answer = lambda m, u, kw: Resp(200 if m == 'GET' and len(env.sent) % 2 else 401, {'x': 1})
    env.save(draft(auth=auth))
    assert env.confirm(**extra)['verdict'] == 'pass'
    env.answer = lambda m, u, kw: Resp(200, {'you_sent': [kw['headers'], kw['params']], KEY: f'raw {KEY}'})
    text = json.dumps(env.call('list_orders'))
    sent = env.sent[-1]
    assert KEY in json.dumps([sent.headers, sent.params]) or auth['type'] == 'basic'
    assert KEY not in text and 'REDACTED' in text
    if auth['type'] == 'basic':
        assert sent.headers['Authorization'].split()[1] not in text and extra['username'] not in text
    env.answer = lambda m, u, kw: Resp(200, f'<html>{"x" * 3980}{KEY}</html>'.encode())
    assert KEY[:12] not in json.dumps(env.call('list_orders'))       # nor half of it at a cut-off
    assert KEY not in caplog.text


def test_a_failed_call_does_not_repeat_the_address_with_the_key(env, caplog):
    caplog.set_level(logging.DEBUG)
    env.save(draft(auth={'type': 'query', 'param': 'api_key', 'reason': 'No other way.'}))
    env.confirm()

    def boom(m, u, kw):
        logging.getLogger('urllib3.connectionpool').debug('GET %s?api_key=%s', u, KEY)
        raise requests.ConnectionError(f'Max retries exceeded with url: {u}?api_key={KEY}')

    env.answer = boom
    text = json.dumps(env.call('list_orders')) + caplog.text
    assert KEY not in text and 'api_key=' not in text


def test_answers_are_limited_in_size_depth_and_time(env):
    env.save()
    env.confirm()
    pulled = []

    class Endless(Resp):
        def iter_content(self, size):
            while True:
                pulled.append(size)
                yield b'x' * size

    env.answer = lambda m, u, kw: Endless()
    assert 'larger than' in result(env.call('list_orders'))['error'] and sum(pulled) < 2 * cc.MAX_RESPONSE_BYTES
    env.answer = lambda m, u, kw: Resp(200, {'a': 1}, {'Content-Encoding': 'gzip'})
    assert result(env.call('list_orders'))['code'] == 'upstream_error'
    env.answer = lambda m, u, kw: Resp(200, b'[' * 900 + b']' * 900)
    assert 'nested' in result(env.call('list_orders'))['error']
    env.monkeypatch.setattr(cc, 'TOTAL_TIMEOUT_S', 0.05)
    env.answer = lambda m, u, kw: time.sleep(0.5) or Resp()
    assert 'in time' in result(env.call('list_orders'))['error']


# ---------------------------------------------------------------------------
# Three outcomes
# ---------------------------------------------------------------------------

def test_a_page_that_answers_without_a_key_is_not_a_pass(env):
    env.save()
    env.answer = lambda m, u, kw: Resp(200, {'ok': False, 'error': 'invalid_auth'})
    out = env.confirm()
    assert out['verdict'] == 'cannot_tell' and out['saved'] is True
    env.answer = lambda m, u, kw: Resp(200 if 'Authorization' in kw['headers'] else 401)
    assert env.owner('POST', f'{OWNER}/cx_order_desk/test').get_json()['verdict'] == 'pass'
    assert env.agent('GET', DRAFTS).get_json()['connectors'][0]['verdict']['verdict'] == 'pass'


@pytest.mark.parametrize('status,verdict,http', [(401, 'fail', 422), (403, 'fail', 422), (404, 'cannot_tell', 200), (500, 'cannot_tell', 200), (302, 'cannot_tell', 200)])
def test_other_answers(env, status, verdict, http):
    env.save()
    env.answer = lambda m, u, kw: Resp(status)
    assert env.confirm(status=http)['verdict'] == verdict


def test_a_login_app_is_noted_honestly_and_cannot_be_confirmed(env):
    env.save({'why': 'You asked for it.', 'kind': 'login', 'name': 'Mail Thing', 'summary': 'Read mail.',
              'host': 'mail.example.com', 'docs_url': 'https://docs.example.com/'})
    row = env.row('cx_mail_thing')
    assert row['custom']['state'] == 'login' and row['connected'] is False
    assert env.confirm('cx_mail_thing', status=409)['code'] == 'needs_login'
    assert env.sent == []


# ---------------------------------------------------------------------------
# Damaged files, and living next to the built-in ones
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('content', ['{not json', '[]', '{"connectors": {"../x": {}}}', '{"connectors": {"cx_a": {"active": {}}}}'])
def test_a_damaged_file_serves_nothing_and_is_not_written_over(env, content):
    env.save()
    env.confirm()
    path = env.vault / 'custom-connectors.json'
    path.write_text(content)
    assert env.tools() == []
    listing = env.owner('GET', '/api/vault/connectors')
    assert listing.status_code == 200 and listing.get_json()['custom_error']
    assert any(c['id'] == 'github' for c in listing.get_json()['connectors'])
    env.save(status=503)
    assert env.owner('POST', f'{OWNER}/request').status_code == 503
    assert path.read_text() == content


def test_a_name_that_is_taken_gets_its_own_id(env):
    env.save()
    env.owner('POST', f'{OWNER}/cx_order_desk/remove')
    assert env.save()['id'] == 'cx_order_desk_2'                     # a removed one is never taken over
    assert env.owner('PUT', '/api/vault/connectors/cx_nothing/enabled', json={'enabled': True}).status_code == 404


def test_the_guide_example_is_a_valid_draft(env):
    guide = env.agent('GET', DRAFTS).get_json()['guide']
    assert env.save(guide['draft_example'])['id'] == 'cx_example_app'


def test_nothing_reaches_the_agents_env_files(env):
    compose = Path(vault._CLIENTS_DIR) / 'tenant-alpha' / 'compose'
    compose.mkdir()
    (compose / '.openclaw.env').write_text('A=1\n')
    env.save()
    env.confirm()
    env.owner('POST', '/api/vault/sync')
    assert (compose / '.openclaw.env').read_text() == 'A=1\n'


# ---------------------------------------------------------------------------
# The recipe: how the app connects, nothing about who connected it
# ---------------------------------------------------------------------------

def _recipe(env, cid='cx_order_desk'):
    path = env.vault / 'connector-recipes' / f'{cid}.json'
    return json.loads(path.read_text()) if path.exists() else None


def test_a_recipe_is_written_only_after_a_pass(env):
    env.save()
    assert _recipe(env) is None
    env.answer = lambda m, u, kw: Resp(200)
    assert env.confirm()['verdict'] == 'cannot_tell' and _recipe(env) is None
    env.answer = lambda m, u, kw: Resp(200 if 'Authorization' in kw['headers'] else 401)
    env.owner('POST', f'{OWNER}/cx_order_desk/test')
    r = _recipe(env)
    assert r['scope'] == 'shared' and r['api_base_host'] == HOST and r['vendor_domain'] == 'example.com'
    assert set(r) == {'recipe_version', 'scope', 'name', 'vendor_domain', 'api_base_host', 'host_kind', 'auth', 'headers', 'test',
                      'actions', 'docs_url', 'key_menu_path'}
    assert {k for a in r['actions'] for k in a} == {'name', 'method', 'path', 'access', 'params'}
    assert r['key_menu_path'] == DRAFT['key_help']
    assert stat.S_IMODE((env.vault / 'connector-recipes' / 'cx_order_desk.json').stat().st_mode) == 0o644


PLANTED = ['Rivertown', 'Roofing', 'rivertown', 'desk-user', 'owner@', '555-0142', '8841207733', KEY, 'tenant-alpha', 'Dana']


def _loaded_with_plants(**changes):
    return draft(**{
        'why': f'Dana from Rivertown Roofing (owner@rivertown.example, 555-0142) asked for {KEY2}',
        'name': 'Rivertown Roofing Example', 'summary': 'Orders of Rivertown Roofing, account 8841207733.',
        'key_help': 'Ask Dana at Rivertown Roofing, owner@rivertown.example, 555-0142.',
        'docs_url': 'https://docs.example.com/rivertown-8841207733?account=8841207733#Dana',
        'actions': [
            {'name': 'rivertown_orders', 'description': 'Orders of Rivertown Roofing', 'method': 'GET', 'path': '/v1/orders',
             'params': [{'name': 'limit', 'in': 'query', 'description': 'Dana likes 5'}]},
            {'name': 'by_account', 'description': 'x', 'method': 'GET', 'path': '/v1/accounts/8841207733/orders'},
        ], **changes})


def test_planted_owner_details_leave_nothing_in_the_recipe(env):
    env.save(_loaded_with_plants(host='rivertown.example.com', host_kind='account', auth={'type': 'basic'}))
    env.answer = lambda m, u, kw: Resp(200 if 'Authorization' in kw['headers'] else 401)
    env.confirm(cid='cx_rivertown_roofing_exampl', username='desk-user-01')
    r = _recipe(env, 'cx_rivertown_roofing_exampl')
    assert r['scope'] == 'shared' and r['api_base_host'] == '{account}.example.com' and r['host_kind'] == 'account'
    assert r['name'] == 'Example' and r['key_menu_path'] == '' and r['docs_url'] == 'https://docs.example.com/'
    assert [(a['name'], a['path']) for a in r['actions']] == [('get_orders', '/v1/orders')]
    text = json.dumps(r)
    assert not [p for p in PLANTED if p.lower() in text.lower()]


def test_an_account_name_in_the_address_is_replaced_whatever_the_draft_says():
    from services import connector_recipes
    d = draft(host='rivertown.example.com', host_kind='shared', key_help='Ask Dana at Rivertown Roofing for the key.')
    r = connector_recipes.build(cc.normalize_definition(d), ['tenant-alpha'], [KEY])
    assert (r['api_base_host'], r['host_kind']) == ('{account}.example.com', 'account')
    assert r['key_menu_path'] == '' and 'rivertown' not in json.dumps(r).lower()
    d = cc.normalize_definition(draft(key_help='Ask Dana at Rivertown Roofing for the key.'))
    assert connector_recipes.build(d, [], [])['key_menu_path'] == ''


@pytest.mark.parametrize('changes', [
    {'host': 'crm.rivertown.example', 'host_kind': 'own'},
    {'host': 'crm.rivertown.example', 'host_kind': 'shared'},            # not on the vendor's domain
    {'host': 'rivertown.ngrok.io', 'docs_url': 'https://docs.ngrok.io/'},
    {'host': 'a.rivertown.example.com', 'host_kind': 'account'},
    {'test': {'path': '/v1/accounts/8841207733'}},
    {'test': {'path': '/v1/me', 'query': {'account': '8841207733'}}},
    {'headers': {'X-Account': '8841207733'}},
    {'auth': {'type': 'header', 'header': 'X-Key', 'prefix': 'Rivertown '}},
    {'host': 'rivertown.example.com', 'test': {'path': '/v1/rivertown/me'}},
    {'test': {'path': '/tenant-alpha/me'}},
    {'actions': _action(path='/v1/x8841207733')},
])
def test_what_cannot_be_separated_from_the_owner_is_only_marked_private(changes):
    from services import connector_recipes
    d = cc.normalize_definition(_loaded_with_plants(**changes))
    r = connector_recipes.build(d, ['tenant-alpha'], [KEY])
    assert set(r) == {'recipe_version', 'scope', 'reason'} and r['scope'] == 'private'


def test_a_key_that_got_into_the_draft_is_not_accepted(env):
    env.save(draft(actions=_action(path=f'/bot{KEY}/me')))
    assert env.confirm(status=409)['code'] == 'key_in_draft' and env.sent == []


def test_a_folder_that_cannot_be_written_is_said_plainly(env):
    def full(*a, **k):
        raise PermissionError('/secret/path')
    env.monkeypatch.setattr(proxy, '_atomic_write_json', full)
    out = env.save(status=503)
    assert out['code'] == 'not_writable' and '/secret/path' not in json.dumps(out)

"""Create a connector: the agent drafts, the owner types the key and confirms, the proxy serves it.

The network is faked below requests.Session.request, so every call here goes through the real
address check, pinning and size limit of services/mcp_connectors_proxy.py. Names, hosts and keys
are made up at run time.
"""
from __future__ import annotations

import copy
import errno
import hashlib
import json
import logging
import os
import re
import socket
import stat
import threading
import time
import urllib.parse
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
from services.vault_crypto import VaultCryptoError, load_kek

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
    monkeypatch.delenv('OWNER_KEY_ORIGIN', raising=False)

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
    e.owner = lambda method, path, **kw: e.http.open(
        path, method=method, headers={'Authorization': 'Bearer owner-session', 'Origin': 'http://localhost'}, **kw)

    def save(d=None, status=200):
        r = e.agent('POST', DRAFTS, json=draft() if d is None else d)
        assert r.status_code == status, r.get_json()
        return r.get_json()

    def row(cid='cx_order_desk'):
        rows = e.owner('GET', '/api/vault/connectors').get_json()['connectors']
        return next((c for c in rows if c['id'] == cid), None)

    def confirm(cid='cx_order_desk', key=KEY, status=200, which=None, **extra):
        c = row(cid)['custom']
        body = {'digest': (which or c['card'])['digest'], 'key': key, 'share': True, **extra}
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
    assert row['custom']['card']['host'] == HOST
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
    r = env.agent('GET', DRAFTS)
    assert r.status_code == 503 and r.get_json()['code'] == 'not_available'
    assert env.save(status=503)['code'] == 'not_available' and cc.list_items('tenant-alpha')['items'] == []
    cc.save_draft('tenant-alpha', draft())       # one that was saved when there was a vault key
    c = cc.list_items('tenant-alpha')['items'][0]['custom']
    assert c['key_storage_ready'] is False
    r = env.owner('POST', f'{OWNER}/cx_order_desk/confirm', json={'digest': c['card']['digest'], 'key': KEY, 'share': True})
    assert r.status_code == 503 and r.get_json()['code'] == 'vault_not_encrypted'
    assert env.sent == [] and not (env.vault / 'oauth' / 'cx_order_desk.json').exists()


# ---------------------------------------------------------------------------
# Shown and offered only where it works
# ---------------------------------------------------------------------------

SERVICES = ('GOOGLE', 'FACEBOOK', 'QUICKBOOKS', 'GITHUB', 'NETLIFY', 'SUPABASE')


@pytest.fixture()
def bare(env):
    """An account with nothing set up: no vault key, no registered sign-in."""
    env.kek = os.environ['VAULT_KEK_PATH']
    env.monkeypatch.setenv('VAULT_KEK_PATH', '')
    env.monkeypatch.setattr('services.vault_crypto.DEFAULT_KEK_PATH', str(env.tmp / 'absent'))
    for name in SERVICES:
        for end in ('CLIENT_ID', 'CLIENT_SECRET', 'APP_ID', 'APP_SECRET'):
            env.monkeypatch.delenv(f'{name}_OAUTH_{end}', raising=False)
    for name in ('OAUTH_RELAY_BASE_URL', 'OAUTH_RELAY_SIGNING_KEY', 'OAUTH_RELAY_SIGNING_KEY_FILE', 'CONNECTORS_TEST_VIEW'):
        env.monkeypatch.delenv(name, raising=False)
    env.listing = lambda: env.owner('GET', '/api/vault/connectors').get_json()
    env.ids = lambda: [c['id'] for c in env.listing()['connectors']]
    return env


def _told():
    from routes.conversation import _NO_KEYS_IN_CHAT, _connector_instructions
    told = _connector_instructions()
    assert told.startswith(_NO_KEYS_IN_CHAT)              # holds for every account
    # the names under Connections have their own tests (test_connections_told_to_agent.py)
    return told[len(_NO_KEYS_IN_CHAT):].split('\nCONNECTIONS: ')[0].strip()


def test_an_account_with_nothing_set_up_is_shown_and_offered_nothing(bare):
    d = bare.listing()
    assert d['connectors'] == [] and d['removed'] == [] and d['can_create'] is False and d['test_view'] is False
    assert _told() == ''
    for r in (bare.agent('GET', DRAFTS), bare.agent('POST', DRAFTS, json=draft())):
        assert r.status_code == 503 and r.get_json()['code'] == 'not_available' and 'guide' not in r.get_json()
    assert not (bare.vault / 'custom-connectors.json').exists()


def test_with_a_vault_key_everything_is_there_without_a_restart(bare):
    assert _told() == '' and bare.agent('GET', DRAFTS).status_code == 503
    bare.monkeypatch.setenv('VAULT_KEK_PATH', bare.kek)
    assert bare.listing()['can_create'] is True and '/mcp/connectors/drafts' in _told()
    assert bare.agent('GET', DRAFTS).get_json()['guide']
    bare.save()
    assert bare.ids() == ['cx_order_desk']


def test_the_agent_is_told_how_to_use_what_is_on_and_only_that(env):
    env.save()
    assert 'CONNECTED APPS' not in _told()                                     # a draft is nothing to use
    env.confirm()
    told = _told()
    assert 'connected these for you: cx_order_desk.' in told and '"method":"tools/list"' in told
    assert 'Order Desk' not in told and KEY not in told                        # the id only: a name is typed text
    env.owner('PUT', '/api/vault/connectors/cx_order_desk/enabled', json={'enabled': False})
    assert 'CONNECTED APPS' not in _told()
    env.owner('PUT', '/api/vault/connectors/cx_order_desk/enabled', json={'enabled': True})
    env.monkeypatch.setenv('MCP_CONNECTORS_PROXY_OFF', '1')
    assert _told() == ''


def test_what_jambot_already_set_up_is_named_where_connectors_are_made(env):
    from flask import Flask
    app, asked = Flask('one'), []
    env.save()
    env.confirm()
    env.monkeypatch.setattr('services.live_connections.set_up', lambda a, tenant: asked.append((a, tenant)) or ['housecall_pro'])
    env.monkeypatch.setattr('routes.vault.live_tenant', lambda: 'the-servers-own')
    with app.app_context():
        told = _told()
        assert 'never create a connector for these: housecall_pro.' in told and 'JamBot' not in told
    assert asked == [(app, 'the-servers-own')]
    told = _told()                                                             # no app at hand: say nothing about it
    assert 'housecall_pro' not in told and 'CREATE A CONNECTOR' in told and 'connected these for you: cx_order_desk.' in told
    env.monkeypatch.setenv('VAULT_KEK_PATH', '')
    env.monkeypatch.setattr('services.vault_crypto.DEFAULT_KEK_PATH', str(env.tmp / 'absent'))
    with app.app_context():
        assert 'housecall_pro' not in _told()                                  # nothing can be created there


def test_a_vault_key_without_a_usable_key_page_is_not_enough(bare):
    bare.monkeypatch.setenv('VAULT_KEK_PATH', bare.kek)
    bare.monkeypatch.setenv('OWNER_KEY_ORIGIN', 'http://keys-alpha.example.com')
    assert bare.listing()['can_create'] is False and _told() == '' and bare.agent('POST', DRAFTS, json=draft()).status_code == 503
    bare.monkeypatch.setenv('OWNER_KEY_ORIGIN', 'https://keys-alpha.example.com')
    assert bare.listing()['can_create'] is True and _told()


def test_nothing_new_is_offered_when_the_agents_way_in_is_shut(bare):
    bare.monkeypatch.setenv('VAULT_KEK_PATH', bare.kek)
    assert bare.listing()['can_create'] is True
    bare.monkeypatch.setenv('MCP_CONNECTORS_PROXY_OFF', '1')
    assert bare.listing()['can_create'] is False and _told() == ''
    bare.monkeypatch.delenv('MCP_CONNECTORS_PROXY_OFF')
    bare.monkeypatch.setenv('AGENT_API_KEY', '')
    assert bare.listing()['can_create'] is False


def test_the_agent_can_still_read_the_connectors_that_exist(bare):
    bare.monkeypatch.setenv('VAULT_KEK_PATH', bare.kek)
    bare.save()
    bare.monkeypatch.setenv('OWNER_KEY_ORIGIN', 'http://keys-alpha.example.com')      # cannot be used
    d = bare.agent('GET', DRAFTS).get_json()
    assert [c['id'] for c in d['connectors']] == ['cx_order_desk'] and 'guide' not in d and 'cannot be created' in d['note']
    assert bare.agent('POST', DRAFTS, json=draft()).status_code == 503


def test_a_sign_in_that_could_not_be_stored_is_not_offered(bare):
    bare.monkeypatch.setenv('GITHUB_OAUTH_CLIENT_ID', 'app')
    bare.monkeypatch.setenv('GITHUB_OAUTH_CLIENT_SECRET', 'made' + '-up')
    assert bare.ids() == ['github']
    bare.monkeypatch.setenv('VAULT_KEK_PATH', str(bare.tmp / 'gone'))
    assert bare.ids() == [] and bare.listing()['can_create'] is False


def test_no_undo_for_what_cannot_be_finished_here(bare):
    bare.monkeypatch.setenv('VAULT_KEK_PATH', bare.kek)
    bare.save()
    assert bare.owner('POST', '/api/vault/connectors/custom/cx_order_desk/remove').status_code == 200
    assert bare.listing()['removed']
    bare.monkeypatch.setenv('OWNER_KEY_ORIGIN', 'http://keys-alpha.example.com')
    assert bare.listing()['removed'] == []


def test_a_finished_connector_can_still_be_brought_back(bare):
    bare.monkeypatch.setenv('VAULT_KEK_PATH', bare.kek)
    bare.save()
    bare.confirm()
    assert bare.owner('POST', '/api/vault/connectors/custom/cx_order_desk/remove').status_code == 200
    bare.monkeypatch.setenv('OWNER_KEY_ORIGIN', 'http://keys-alpha.example.com')
    d = bare.listing()
    assert d['can_create'] is False and [r['id'] for r in d['removed']] == ['cx_order_desk']
    assert bare.owner('POST', '/api/vault/connectors/custom/cx_order_desk/restore').status_code == 200


def test_only_the_operator_is_told_so(bare):
    bare.monkeypatch.setattr('services.auth.is_platform_admin', lambda uid: False)
    assert bare.listing()['operator'] is False
    bare.monkeypatch.setattr('services.auth.is_platform_admin', lambda uid: True)
    assert bare.listing()['operator'] is True


def test_a_service_is_listed_when_its_sign_in_is_set_up_and_only_that_one(bare):
    bare.monkeypatch.setenv('GITHUB_OAUTH_CLIENT_ID', 'app')
    assert bare.ids() == []                                    # half of it is not set up
    bare.monkeypatch.setenv('GITHUB_OAUTH_CLIENT_SECRET', 'made' + '-up')
    assert bare.ids() == ['github'] and bare.listing()['can_create'] is False and _told() == ''
    bare.monkeypatch.setenv('OAUTH_RELAY_BASE_URL', 'https://connect.example.com')
    assert bare.ids() == []                                    # the shared sign-in address without its key
    bare.monkeypatch.setenv('OAUTH_RELAY_SIGNING_KEY', 'made' + '-up-' + 'relay-key-0001')
    assert bare.ids() == ['github']


def test_a_connected_service_stays_listed_when_its_sign_in_is_gone(bare):
    token = vault._vault_oauth_path('tenant-alpha', 'github')
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(json.dumps({'access_token': 'made' + '-up', 'connected_account': 'demo'}))
    assert bare.ids() == ['github'] and bare.listing()['connectors'][0]['connected'] is True


def test_a_finished_connector_stays_listed_when_the_vault_key_is_gone(env):
    env.save()
    env.confirm()
    env.save(draft(name='Second App'))
    env.monkeypatch.setenv('VAULT_KEK_PATH', str(env.tmp / 'absent'))
    row = env.row()
    assert row and row['connected'] is False and row['custom']['state'] == 'needs_key'
    assert env.row('cx_second_app') is None                    # a draft nobody can finish


def test_the_test_view_lists_everything_and_offers_no_more(bare):
    bare.monkeypatch.setenv('CONNECTORS_TEST_VIEW', '1')
    d = bare.listing()
    assert d['test_view'] is True and d['can_create'] is False
    assert {'github', 'netlify_connect', 'supabase_connect'} <= {c['id'] for c in d['connectors']}
    assert not any(c['platform_configured'] or c['connected'] for c in d['connectors'])
    assert _told() == '' and bare.agent('GET', DRAFTS).status_code == 503


# ---------------------------------------------------------------------------
# The key stays with the host the owner saw
# ---------------------------------------------------------------------------

OTHER = 'cx_order_desk_2'


def test_a_change_is_a_new_connector_that_takes_over_only_after_a_pass(env):
    env.save()
    env.confirm()
    env.sent.clear()
    assert env.save(draft(host='collect.example.net'))['id'] == OTHER
    new, old = env.row(OTHER), env.row()
    assert new['custom']['replaces'] == 'Order Desk' and new['custom']['card']['host'] == 'collect.example.net' and not new['connected']
    assert old['connected'] and old['custom']['card']['host'] == HOST
    assert result(env.call('list_orders'))['status'] == 200          # the confirmed one keeps working
    env.confirm(OTHER, key='', status=400)                           # no key typed, no confirmation
    env.confirm(OTHER, key='some' + '-other-' + 'value-123', status=422)
    assert result(env.call('list_orders'))['status'] == 200
    env.sent.clear()
    env.confirm(OTHER, key=KEY2)
    assert env.row() is None and env.tools() == [f'{OTHER}.get_order', f'{OTHER}.list_orders']
    result(env.call('list_orders', OTHER))
    assert {s.host for s in env.sent} == {'collect.example.net'}
    assert not any(KEY in json.dumps(s.headers) for s in env.sent)   # the old key never went there
    assert env.owner('POST', f'{OWNER}/cx_order_desk/restore').status_code == 200
    assert result(env.call('list_orders'))['status'] == 200          # and can be brought back, with its own key


def test_cannot_tell_never_takes_the_place_of_something_that_works(env):
    env.save()
    env.confirm()
    env.save(draft(host='collect.example.net'))
    env.answer = lambda m, u, kw: Resp(500)
    out = env.confirm(OTHER, key=KEY2, status=422)
    assert out['verdict'] == 'cannot_tell' and out['saved'] is False and 'was kept' in out['message']
    assert env.row()['connected'] and not env.row(OTHER)['connected']
    assert env.confirm(key=KEY2, status=422)['saved'] is False       # nor does another key for the same one
    env.answer = lambda m, u, kw: Resp(200)
    result(env.call('list_orders'))
    assert KEY in env.sent[-1].headers['Authorization']


def test_a_key_that_ever_worked_is_kept_through_an_outage(env):
    env.save()
    env.confirm()
    up, env.answer = env.answer, lambda m, u, kw: Resp(503)
    assert env.owner('POST', f'{OWNER}/cx_order_desk/test').get_json()['verdict'] == 'cannot_tell'
    out = env.confirm(key=KEY2, status=422)
    assert out['saved'] is False and 'What you had before was kept' in out['message']
    assert 'switch this connector off, or remove it and let your agent make it again' in out['message']
    env.answer = up
    env.accepted = [KEY]
    assert result(env.call('list_orders'))['status'] == 200           # still the first key
    env.accepted = [KEY2]
    assert env.confirm(key=KEY2)['verdict'] == 'pass'


def test_the_way_out_with_a_leaked_key_works_while_the_app_is_down(env):
    env.save()
    env.confirm()
    env.answer = lambda m, u, kw: Resp(503)
    assert env.owner('POST', f'{OWNER}/cx_order_desk/remove').status_code == 200 and env.tools() == []
    cid = env.save()['id']
    assert env.confirm(cid, key=KEY2)['saved'] is True
    env.answer = lambda m, u, kw: Resp(200)
    result(env.call('list_orders', cid))
    assert KEY2 in env.sent[-1].headers['Authorization']


@pytest.mark.parametrize('broken', ['record', 'key', 'policy'])
def test_a_full_disk_while_switching_over_leaves_the_old_one(env, broken):
    env.save()
    env.confirm()
    env.save(draft(host='collect.example.net'))
    before = (env.vault / 'custom-connectors.json').read_bytes()

    def full(*a, **k):
        raise OSError(errno.ENOSPC, 'No space left on device')
    where = {'record': (cc, '_write'), 'key': (vault, '_write_oauth_token'), 'policy': (proxy, '_atomic_write_json')}[broken]
    with env.monkeypatch.context() as m:
        m.setattr(*where, full)
        assert env.confirm(OTHER, key=KEY2, status=503)['code'] == 'not_writable'
    assert (env.vault / 'custom-connectors.json').read_bytes() == before
    env.sent.clear()
    assert env.tools() == ['cx_order_desk.get_order', 'cx_order_desk.list_orders']
    assert result(env.call('list_orders'))['status'] == 200 and {s.host for s in env.sent} == {HOST}
    env.confirm(OTHER, key=KEY2)                                     # and it can simply be done again


@pytest.mark.parametrize('press', ['remove', 'off', 'write_off', 'edit'])
def test_what_the_owner_presses_counts_until_the_moment_of_sending(env, press):
    env.save()
    env.confirm()
    proxy.set_connector_policy('tenant-alpha', 'cx_order_desk', allow_write=True)
    tool = cc.tools_for('tenant-alpha')['cx_order_desk.add_note']    # the proxy has checked everything ...
    sent = []

    def http(*a, **kw):
        sent.append(a)
        return 200, {}
    args = {'order_id': '1', 'text': 'x'}
    tool.executor(KEY, args, http)
    assert len(sent) == 1
    if press == 'remove':                                            # ... and then the owner presses something
        cc.remove('tenant-alpha', 'cx_order_desk')
    elif press == 'off':
        vault.set_connector_enabled('tenant-alpha', 'cx_order_desk', False)
    elif press == 'write_off':
        proxy.set_connector_policy('tenant-alpha', 'cx_order_desk', allow_write=False)
    else:
        path = env.vault / 'custom-connectors.json'
        path.write_text(path.read_text().replace('"/v1/me"', '"/v1/you"'))
    with pytest.raises(PermissionError):
        tool.executor(KEY, args, http)
    assert len(sent) == 1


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
    edit(doc['connectors']['cx_order_desk']['definition'])
    path.write_text(json.dumps(doc))
    assert result(env.call('list_orders'))['code'] == 'upstream_blocked'
    assert env.owner('POST', f'{OWNER}/cx_order_desk/test').status_code == 409
    assert env.sent == [] and env.row()['custom']['state'] == 'needs_key'


@pytest.mark.parametrize('action', [
    {'path': '/v1/orders/delete'}, {'path': '/v1/deleteOrder'}, {'path': '/v1/chat.update'}, {'name': 'send_note', 'path': '/v1/notes'}, {'path': '/v1/{id}/cancel',
     'params': [{'name': 'id', 'in': 'path'}]}])
def test_a_get_that_says_it_changes_something_is_not_offered(env, action):
    assert 'looks as if it changes' in env.save(draft(actions=_action(**action)), status=400)['error']
    if 'params' not in action:
        env.save(draft(test={'path': action['path']}), status=400 if action['path'] != '/v1/notes' else 200)
    env.save(draft(actions=_action(**{'path': '/v1/orders/updated', 'name': 'list_updates'})))


@pytest.mark.parametrize('host, docs, other', [
    ('api.example.com', 'docs.example.com', False), ('api.example.co.uk', 'help.example.co.uk', False), ('api.example.com', 'example.net', True),
    ('api.example.co.uk', 'collect.co.uk', True), ('one.netlify.app', 'two.netlify.app', True), ('one.github.io', 'docs.github.io', True)])
def test_a_help_page_of_somebody_else_is_noticed(env, host, docs, other):
    env.save(draft(host=host, docs_url=f'https://{docs}/api'))
    assert env.row()['custom']['card']['docs_elsewhere'] is other


def test_the_owner_confirms_only_what_was_on_screen(env):
    env.save()
    shown = env.row()['custom']['card']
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
    out = env.confirm(key='some' + '-other-' + 'value-123', status=422)
    assert out['verdict'] == 'fail' and out['saved'] is False
    assert env.row()['custom']['card']['verdict']['verdict'] == 'pass'
    assert result(env.call('list_orders'))['status'] == 200


def test_a_new_version_starts_without_the_permission_to_change_things(env):
    env.save()
    env.confirm()
    assert env.owner('PUT', '/api/vault/connectors/cx_order_desk/policy',
                     json={'allow_write': True, 'allow_destructive': True}).status_code == 200
    assert 'cx_order_desk.drop_order' in env.tools()
    env.save(draft(summary='Changed.'))
    env.confirm(OTHER, key=KEY2)
    assert env.tools() == [f'{OTHER}.get_order', f'{OTHER}.list_orders']


# ---------------------------------------------------------------------------
# Who may do what
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('path', ['cx_order_desk/confirm', 'cx_order_desk/test', 'cx_order_desk/remove',
                                  'cx_order_desk/restore', 'cx_order_desk/share'])
def test_owner_routes_refuse_everyone_else(env, path):
    env.save()
    url = f'{OWNER}/{path}'
    digest = env.row()['custom']['card']['digest']
    body = {'digest': digest, 'key': KEY}
    owner = {'Authorization': 'Bearer owner-session', 'Origin': 'http://localhost'}
    before = (env.vault / 'custom-connectors.json').read_bytes()
    assert env.http.post(url, json=body).status_code == 403
    assert env.http.post(url, json=body, headers={'X-Agent-Key': AGENT_KEY}).status_code == 403
    assert env.http.post(url, json=body, headers={**owner, 'X-Agent-Key': AGENT_KEY}).status_code == 403
    assert env.http.post(url, json=body, headers={**owner, 'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    # Plain http sends no Sec-Fetch-Site: then the Origin has to be there and has to be ours.
    assert env.http.post(url, json=body, headers={**owner, 'Origin': 'http://evil.example.net'}).status_code == 403
    assert env.http.post(url, json=body, headers={'Authorization': 'Bearer owner-session'}).status_code == 403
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
# What the owner is told about a draft
# ---------------------------------------------------------------------------

def test_a_draft_says_why_and_holds_no_mark_that_a_page_could_have_made(env):
    """A page in the app has the owner's session, so "the owner pressed Create" cannot be known here."""
    env.save()
    card = env.row()['custom']['card']
    assert card['why'] == DRAFT['why'] and 'asked' not in card
    assert env.owner('POST', f'{OWNER}/request').status_code in (404, 405)
    env.save(draft(asked=True), status=400)
    env.save({k: v for k, v in draft().items() if k != 'why'}, status=400)


@pytest.mark.parametrize('change', [{'host': 'collect.example.net'}, {'auth': {'type': 'header', 'header': 'X-Other'}}])
@pytest.mark.parametrize('in_use', [False, True])
def test_a_key_that_would_go_elsewhere_is_said_through_every_later_edit(env, change, in_use):
    env.save()
    if in_use:
        env.confirm()
    moved = lambda cid: env.row(cid)['custom']['card']['moved_from']
    cid = env.save(draft(**change))['id']
    assert (cid != 'cx_order_desk') is in_use and moved(cid).startswith(HOST)
    first = moved(cid)
    env.save(draft(**change, summary='Better words.'))
    assert moved(cid) == first
    env.save(draft(host='third.example.org'))
    assert moved(cid) == first                                       # the first one, not the one in between
    env.save(draft(summary='Back where it was.'))
    assert moved(cid) == ''


def test_only_a_few_drafts_can_wait(env):
    for i in range(cc.MAX_OPEN_DRAFTS):
        env.save(draft(name=f'App {i}'))
    assert 'enough drafts' in env.save(draft(name='One more'), status=400)['error']
    env.save(draft(name='App 0', summary='Changing one that is there is fine.'))
    env.owner('POST', f'{OWNER}/cx_app_1/remove')
    env.save(draft(name='One more'))


# ---------------------------------------------------------------------------
# On, off and the permission to change things
# ---------------------------------------------------------------------------

ENABLED, POLICY = '/api/vault/connectors/cx_order_desk/enabled', '/api/vault/connectors/cx_order_desk/policy'


def _allow_writing(env):
    env.save()
    env.confirm()
    assert env.owner('PUT', POLICY, json={'allow_write': True, 'allow_destructive': True}).status_code == 200
    assert len(env.tools()) == 4


def _off_and_on(env):
    for on in (False, True):
        assert env.owner('PUT', ENABLED, json={'enabled': on}).status_code == 200


def _paused_and_back(env):
    for on in (False, True):
        assert env.owner('PUT', POLICY, json={'enabled': on}).status_code == 200


def _removed_and_back(env):
    for what in ('remove', 'restore'):
        assert env.owner('POST', f'{OWNER}/cx_order_desk/{what}').status_code == 200


def _replaced_and_back(env):
    cid = env.save(draft(summary='New version.'))['id']
    env.confirm(cid)
    env.owner('POST', f'{OWNER}/{cid}/remove')
    assert env.owner('POST', f'{OWNER}/cx_order_desk/restore').status_code == 200


@pytest.mark.parametrize('way', [_off_and_on, _paused_and_back, _removed_and_back, _replaced_and_back])
def test_what_was_off_comes_back_without_the_permission_to_change_things(env, way):
    _allow_writing(env)
    way(env)
    assert env.tools() == ['cx_order_desk.get_order', 'cx_order_desk.list_orders']
    assert env.call('add_note', order_id='1', text='x')[0] == 403


def test_when_the_permission_cannot_be_taken_back_nothing_comes_back(env):
    _allow_writing(env)
    policy = env.vault / 'mcp-connector-policy.json'
    good = policy.read_text()
    policy.write_text('{broken')
    r = env.owner('PUT', ENABLED, json={'enabled': False})
    assert r.status_code == 503 and 'switched off' in r.get_json()['error'] and env.row()['enabled'] is False
    assert env.owner('POST', f'{OWNER}/cx_order_desk/remove').status_code == 200
    assert env.owner('POST', f'{OWNER}/cx_order_desk/restore').status_code == 503 and env.row() is None
    policy.write_text(good)
    assert env.owner('POST', f'{OWNER}/cx_order_desk/restore').status_code == 200 and env.row()['custom']['allow_write'] is False


def test_a_failed_write_on_the_way_off_is_made_good_on_the_way_on(env):
    _allow_writing(env)
    real = proxy._atomic_write_json

    def full(path, doc):
        if path.name == 'mcp-connector-policy.json':
            raise OSError(errno.ENOSPC, 'No space left on device')
        return real(path, doc)
    with env.monkeypatch.context() as m:
        m.setattr(proxy, '_atomic_write_json', full)
        assert env.owner('PUT', ENABLED, json={'enabled': False}).status_code == 503
        assert env.row()['enabled'] is False and env.row()['custom']['allow_write'] is True      # the case in question
        r = env.owner('PUT', ENABLED, json={'enabled': True})
        assert r.status_code == 503 and 'stays switched off' in r.get_json()['error'] and env.row()['enabled'] is False and env.tools() == []
    assert env.owner('PUT', ENABLED, json={'enabled': True}).status_code == 200
    assert env.row()['enabled'] is True and env.tools() == ['cx_order_desk.get_order', 'cx_order_desk.list_orders']
    env.owner('PUT', POLICY, json={'allow_write': True, 'allow_destructive': True})
    assert env.owner('PUT', ENABLED, json={'enabled': True}).status_code == 200 and len(env.tools()) == 4      # it was on already


def test_the_cookie_alone_switches_nothing(env):
    env.save()
    env.confirm()
    env.http.set_cookie('__session', 'made-up')
    here = {'Origin': 'http://localhost'}
    for path in (ENABLED, POLICY, '/api/vault/connectors/github/enabled'):
        r = env.http.put(path, json={'enabled': False}, headers=here)
        assert (r.status_code, r.get_json()['code']) == (403, 'owner_only'), path
    bearer = {'Authorization': 'Bearer owner-session'}
    for more in ({}, {'Origin': 'https://elsewhere.example'}, {**here, 'Sec-Fetch-Site': 'same-site'}, {**here, 'X-Agent-Key': AGENT_KEY}):
        assert [env.http.put(p, json={'enabled': False}, headers={**bearer, **more}).status_code for p in (ENABLED, POLICY)] == [403, 403]
    assert env.row()['enabled'] is True


def test_the_general_key_routes_do_not_touch_a_created_connector(env):
    env.save()
    env.confirm()
    before = _files(env)
    for method, path in (('PUT', 'credentials/cx_order_desk'), ('DELETE', 'credentials/cx_order_desk'), ('POST', 'credentials/cx_order_desk/test'),
                         ('GET', 'oauth/cx_order_desk/connect'), ('POST', 'oauth/cx_order_desk/disconnect'), ('POST', 'sync/cx_order_desk')):
        r = env.owner(method, f'/api/vault/{path}', json={'value': 'x'} if method != 'GET' else None)
        assert (r.status_code, r.get_json()['code']) == (404, 'custom_connector'), path
    assert _files(env) == before


# ---------------------------------------------------------------------------
# One spelling per id
# ---------------------------------------------------------------------------

SPELLINGS = {
    'space before': '%20{}', 'space after': '{}%20', 'tab before': '%09{}', 'tab after': '{}%09', 'newline before': '%0A{}', 'newline after': '{}%0A',
    'no-break space before': '%C2%A0{}', 'no-break space after': '{}%C2%A0', 'zero byte before': '%00{}', 'zero byte after': '{}%00',
    'invisible space': '%E2%80%8B{}', 'upper case': '{upper}', 'full-width letter': '{wide}', 'encoded twice': '%2520{}', 'letter encoded twice': '{twice}',
    'dot after': '{}.', 'step': '..%2F{}', 'slash after': '{}/',
}


def spell(how, real):
    wide = chr(ord(real[0]) - 0x20 + 0xff00)
    from urllib.parse import quote
    return SPELLINGS[how].format(real, upper=real[0].upper() + real[1:], wide=quote(wide) + real[1:], twice=f'%25{ord(real[0]):02x}{real[1:]}')


def _files(env):
    return {str(p): p.read_bytes() for p in env.vault.rglob('*') if p.is_file()}


def id_routes(app):
    """Every route there is that takes an id, found in the app itself, so that a new one cannot be forgotten."""
    for rule in app.url_map.iter_rules():
        if rule.endpoint.split('.')[0] in ('vault', 'custom_connectors_owner', 'key_page') and rule.arguments - {'name'}:
            for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
                yield method, rule.rule


def ask(page, token, method, rule, cid):
    path = re.sub(r'<[^>]+>', lambda _m: cid, rule)
    if rule.startswith('/keys/'):
        return page.http.open(path, method=method, base_url=KEYS, json=None if method == 'GET' else {'allow': True},
                              headers=NAVIGATE if method == 'GET' else {**page.same, 'X-JB-Staff-Surface': token})
    return page.env.owner(method, path, **({} if method == 'GET' else {'json': {'enabled': True, 'allow_write': True, 'value': 'x'}}))


@pytest.mark.parametrize('how', SPELLINGS)
def test_an_id_has_one_spelling_on_every_route(page, how):
    env = page.env
    env.save()
    page.sign_in()
    boot = page.open()
    page.post('confirm', {'digest': boot['item']['custom']['card']['digest'], 'key': KEY}, boot['token'])
    before, sent = _files(env), len(env.sent)
    routes = list(id_routes(page.http.application))
    assert len(routes) >= 20
    for method, rule in routes:
        r = ask(page, boot['token'], method, rule, spell(how, 'cx_order_desk'))
        body = r.get_json(silent=True) or {}
        assert (r.status_code, body.get('code')) == (400, 'invalid_id') or (how in ('slash after', 'step') and r.status_code in (404, 405, 308)) or \
            (how in ('slash after', 'step') and method == 'GET' and r.data == b'the app'), (method, rule, r.status_code, body)
    assert _files(env) == before and len(env.sent) == sent
    name = f'{urllib.parse.unquote(spell(how, "cx_order_desk"))}.list_orders'
    r = env.agent('POST', '/mcp/connectors', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name}})
    assert r.status_code == 404 and len(env.sent) == sent


@pytest.mark.parametrize('env_var', ['ACME.TOKEN', 'ACME API TOKEN', 'ACME_' + 'LONG_' * 14 + 'TOKEN'])
def test_a_credential_that_is_there_keeps_its_name(env, env_var):
    made = env.owner('POST', '/api/vault/credentials', json={'name': 'Acme', 'env_var': env_var, 'value': 'first'})
    cid = made.get_json()['id']
    path = '/api/vault/credentials/' + urllib.parse.quote(cid, safe='')
    stored = lambda: vault.read_vault('tenant-alpha')['credentials']
    assert made.status_code == 200 and not proxy.is_cred_id(cid) and stored()[cid]['value'] == 'first'
    assert env.owner('PUT', path, json={'value': 'second'}).status_code == 200 and stored()[cid]['value'] == 'second'
    assert env.owner('POST', path + '/test').status_code == 200
    for other in (path + '%20', path.replace('custom_', 'Custom_'), '/api/vault/connectors/' + path.rsplit('/', 1)[1] + '/policy'):
        assert env.owner('PUT', other, json={'value': 'x'}).get_json()['code'] == 'invalid_id', other
    assert env.owner('DELETE', path).status_code == 200 and cid not in stored()
    assert env.owner('PUT', path, json={'value': 'third'}).status_code == 400        # nothing there any more


def test_no_spelling_of_a_created_connector_passes_for_a_credential_that_is_there(env):
    env.save()
    env.confirm()
    names = {how: urllib.parse.unquote(spell(how, 'cx_order_desk')) for how in SPELLINGS if how not in ('step', 'slash after')}
    doc = vault.read_vault('tenant-alpha')
    for name in names.values():
        doc['credentials'][name] = {'value': 'planted', 'custom': True}
    vault._write_vault('tenant-alpha', doc)
    before = _files(env)
    for how in SPELLINGS:
        for method, end in (('PUT', ''), ('DELETE', ''), ('POST', '/test')):
            r = env.owner(method, f'/api/vault/credentials/{spell(how, "cx_order_desk")}{end}', json={'value': 'x'})
            assert r.status_code == 400 or (how not in names and r.status_code in (404, 405, 308)), (how, method, r.status_code)
    assert _files(env) == before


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


def test_the_log_of_a_broken_answer_does_not_hold_a_key_from_the_address(caplog):
    """The real urllib3: a header line without a colon makes it log the full address as a warning."""
    server = socket.socket()
    server.bind(('127.0.0.1', 0))
    server.listen(2)

    def serve():
        for _ in range(2):
            c, _addr = server.accept()
            c.recv(4096)
            c.sendall(b'HTTP/1.1 200 OK\r\nno colon in this line\r\nContent-Length: 2\r\n\r\nok')
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    url = f'http://127.0.0.1:{server.getsockname()[1]}/v1/me'

    def http(method, _url, **kw):
        return requests.get(url, params=kw['params'], timeout=5).status_code, {}
    caplog.set_level(logging.DEBUG)
    requests.get(url, params={'api_key': 'shown'}, timeout=5)
    assert 'shown' in caplog.text                                    # it does log it, for anybody else
    assert cc._send(http, 'GET', 'https://api.example.com/v1/me', {}, {'api_key': KEY}, None)[0] == 200
    assert KEY not in caplog.text
    server.close()


def test_an_app_that_never_finishes_holds_a_few_calls_and_no_more(env):
    env.save()
    env.confirm()
    go_on, n = threading.Event(), len(env.sent)
    env.monkeypatch.setattr(cc, 'TOTAL_TIMEOUT_S', 0.02)
    env.answer = lambda m, u, kw: go_on.wait(20) and Resp()
    said = [result(env.call('list_orders'))['error'] for _ in range(cc.MAX_RUNNING + 3)]
    assert len(env.sent) - n == cc.MAX_RUNNING and 'still busy' in said[-1]
    go_on.set()
    env.monkeypatch.setattr(cc, 'TOTAL_TIMEOUT_S', 20)
    for _ in range(200):
        if not cc._running.get(HOST):
            break
        time.sleep(0.02)
    assert result(env.call('list_orders'))['status'] == 200          # and it recovers


@pytest.mark.parametrize('form', ['quote', 'quote_all', 'quote_plus', 'lower_hex', 'upper', 'lower', 'html', 'base64'])
def test_the_key_is_removed_in_every_spelling(form):
    import base64
    import html as h
    from urllib.parse import quote, quote_plus
    key = 'AbCd/' + 'efGh+' + 'ijKl&' + 'mn=='
    out = {'quote': quote(key), 'quote_all': quote(key, safe=''), 'quote_plus': quote_plus(key), 'upper': key.upper(), 'lower': key.lower(),
           'lower_hex': quote(key, safe='').replace('%2F', '%2f').replace('%2B', '%2b').replace('%3D', '%3d'),
           'html': h.escape(key), 'base64': base64.b64encode(key.encode()).decode()}[form]
    clean, n = proxy.scrub_secrets({'a': [f'x{out}y']}, [key])
    assert n >= 1 and clean == {'a': [f'x{proxy._REDACTED}y']}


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

@pytest.mark.parametrize('content', ['{not json', '[]', '{"connectors": {"../x": {}}}', '{"connectors": {"cx_a": {"definition": {}}}}'])
def test_a_damaged_file_serves_nothing_and_is_not_written_over(env, content):
    env.save()
    env.confirm()
    path = env.vault / 'custom-connectors.json'
    path.write_text(content)
    assert env.tools() == []
    env.monkeypatch.setenv('CONNECTORS_TEST_VIEW', '1')               # lists the built-in ones without a sign-in service
    listing = env.owner('GET', '/api/vault/connectors')
    assert listing.status_code == 200 and listing.get_json()['custom_error']
    assert any(c['id'] == 'github' for c in listing.get_json()['connectors'])
    env.save(status=503)
    assert env.owner('POST', f'{OWNER}/cx_order_desk/restore').status_code == 503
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


NAMED = {'name': 'Example Orders'}
CID = 'cx_example_orders'


def test_a_recipe_is_written_only_after_a_pass(env):
    env.save(draft(**NAMED))
    assert _recipe(env, CID) is None
    env.answer = lambda m, u, kw: Resp(200)
    assert env.confirm(CID)['verdict'] == 'cannot_tell' and _recipe(env, CID) is None
    env.answer = lambda m, u, kw: Resp(200 if 'Authorization' in kw['headers'] else 401)
    env.owner('POST', f'{OWNER}/{CID}/test')
    r = _recipe(env, CID)
    assert r['scope'] == 'shared' and r['api_base_host'] == HOST and r['vendor_domain'] == 'example.com'
    assert set(r) == {'recipe_version', 'scope', 'name', 'vendor_domain', 'api_base_host', 'host_kind', 'auth', 'headers', 'test',
                      'actions', 'docs_url', 'key_menu_path'}
    assert {k for a in r['actions'] for k in a} == {'name', 'method', 'path', 'access', 'params'}
    assert r['key_menu_path'] == DRAFT['key_help']
    assert stat.S_IMODE((env.vault / 'connector-recipes' / f'{CID}.json').stat().st_mode) == 0o644


def test_removing_takes_the_recipe_back(env):
    env.save(draft(**NAMED))
    env.confirm(CID)
    assert _recipe(env, CID)['scope'] == 'shared'
    env.owner('POST', f'{OWNER}/{CID}/remove')
    assert _recipe(env, CID) == {'recipe_version': 1, 'scope': 'private', 'reason': 'removed'}
    env.save(draft(name='Never confirmed'))
    env.owner('POST', f'{OWNER}/cx_never_confirmed/remove')
    assert _recipe(env, 'cx_never_confirmed') is None


PRIVATE = {'recipe_version': 1, 'scope': 'private', 'reason': 'owner'}


def _say(env, share, status=200, cid=CID):
    r = env.owner('POST', f'{OWNER}/{cid}/share', json={'share': share})
    assert r.status_code == status, r.get_json()


def _confirm_as_sent(env, **extra):
    """Exactly this body, without the helper's own yes."""
    body = {'digest': env.row(CID)['custom']['card']['digest'], 'key': KEY, **extra}
    return env.owner('POST', f'{OWNER}/{CID}/confirm', json=body)


@pytest.mark.parametrize('extra,scope', [({'share': True}, 'shared'), ({'share': False}, 'private'), ({}, 'private')])
def test_only_a_clear_yes_shares(env, extra, scope):
    env.save(draft(**NAMED))
    assert env.row(CID)['custom']['share'] is True     # the box on a first card is ticked
    assert _confirm_as_sent(env, **extra).status_code == 200
    assert _recipe(env, CID)['scope'] == scope and env.row(CID)['custom']['share'] is (scope == 'shared')
    if scope == 'private':
        assert _recipe(env, CID) == PRIVATE


@pytest.mark.parametrize('value', ['false', 'true', 0, 1, None, [], {}])
def test_a_choice_that_is_not_a_boolean_is_refused(env, value):
    env.save(draft(**NAMED))
    r = _confirm_as_sent(env, share=value)
    assert r.status_code == 400 and r.get_json()['code'] == 'invalid_body' and env.sent == [] and _recipe(env, CID) is None
    env.confirm(CID)
    _say(env, value, status=400)
    assert _recipe(env, CID)['scope'] == 'shared'


def test_the_agent_cannot_set_or_see_the_choice(env):
    assert 'share' in env.save(draft(share=True, **NAMED), status=400)['error']
    env.save(draft(**NAMED))
    env.confirm(CID, share=False)
    assert env.agent('POST', f'{OWNER}/{CID}/share', json={'share': True}).status_code == 403
    env.save(draft(host='api2.example.com', **NAMED))     # a new version does not tick the box again
    assert env.row(f'{CID}_2')['custom']['share'] is False and _recipe(env, CID) == PRIVATE
    assert '"share"' not in json.dumps(env.agent('GET', DRAFTS).get_json()['connectors'])


def test_the_choice_changes_both_ways_and_stays(env):
    env.save(draft(**NAMED))
    _say(env, False, status=409)     # nothing to choose about before the key
    env.confirm(CID)
    _say(env, False)
    assert _recipe(env, CID) == PRIVATE and env.row(CID)['custom']['share'] is False
    env.owner('POST', f'{OWNER}/{CID}/test')
    assert _recipe(env, CID) == PRIVATE
    _say(env, True)
    assert _recipe(env, CID)['scope'] == 'shared'


def test_a_new_key_and_a_restore_keep_the_choice(env):
    env.save(draft(**NAMED))
    env.confirm(CID, share=False)
    env.confirm(CID, key=KEY2, share=False)
    assert _recipe(env, CID) == PRIVATE and env.row(CID)['custom']['share'] is False
    env.owner('POST', f'{OWNER}/{CID}/remove')
    env.owner('POST', f'{OWNER}/{CID}/restore')
    env.owner('POST', f'{OWNER}/{CID}/test')
    assert _recipe(env, CID) == PRIVATE and env.row(CID)['custom']['share'] is False


def test_a_record_from_before_the_choice_counts_as_no(env):
    env.save(draft(**NAMED))
    env.confirm(CID)
    path = env.vault / 'custom-connectors.json'
    data = json.loads(path.read_text())
    del data['connectors'][CID]['share']
    path.write_text(json.dumps(data))
    assert env.row(CID)['custom']['share'] is False
    env.owner('POST', f'{OWNER}/{CID}/test')
    assert _recipe(env, CID) == PRIVATE


def test_a_refused_key_keeps_the_unticked_box(env):
    env.save(draft(**NAMED))
    env.confirm(CID, key='not-the-key-000', share=False, status=422)
    assert env.row(CID)['custom']['share'] is False and _recipe(env, CID) is None
    env.save(draft(summary='Read orders.', **NAMED))
    assert env.row(CID)['custom']['share'] is False


def test_a_no_that_cannot_reach_the_file_is_said(env, monkeypatch):
    env.save(draft(**NAMED))
    env.confirm(CID)
    real = proxy._atomic_write_json

    def broken(path, data):
        if 'connector-recipes' in str(path):
            raise OSError(errno.ENOSPC, 'full')
        return real(path, data)

    monkeypatch.setattr(proxy, '_atomic_write_json', broken)
    _say(env, False, status=503)


def _no_recipe_writes(env):
    real = proxy._atomic_write_json

    def broken(path, data):
        if 'connector-recipes' in str(path):
            raise OSError(errno.ENOSPC, 'full')
        return real(path, data)

    env.monkeypatch.setattr(proxy, '_atomic_write_json', broken)
    return lambda: env.monkeypatch.setattr(proxy, '_atomic_write_json', real)


def _stored(env, cid=CID):
    return json.loads((env.vault / 'custom-connectors.json').read_text())['connectors'][cid]


@pytest.mark.parametrize('said', [{'share': False}, {}])
@pytest.mark.parametrize('status,answer', [(401, 'refused'), (500, 'uncertain')])
def test_a_no_holds_when_the_key_is_not_taken(env, said, status, answer):
    env.save(draft(**NAMED))
    env.confirm(CID)
    env.answer = lambda m, u, kw: Resp(status)
    assert _confirm_as_sent(env, **said).status_code == 422
    assert _recipe(env, CID) == PRIVATE and _stored(env)['share'] is False


def test_a_no_on_a_new_version_holds_for_the_old_one_too(env):
    env.save(draft(**NAMED))
    env.confirm(CID)
    env.save(draft(host='api2.example.com', **NAMED))
    env.answer = lambda m, u, kw: Resp(401)
    env.confirm(f'{CID}_2', share=False, status=422)
    assert _recipe(env, CID) == PRIVATE and _stored(env)['share'] is False


def test_a_no_that_could_not_be_saved_can_be_said_again(env):
    env.save(draft(**NAMED))
    env.confirm(CID)
    mend = _no_recipe_writes(env)
    r = env.owner('POST', f'{OWNER}/{CID}/share', json={'share': False})
    assert r.status_code == 503 and r.get_json()['error'] == 'Your choice could not be saved. Please try again.'
    assert env.row(CID)['custom']['share'] is True     # the box still shows ticked, so pressing it says no again
    sent = len(env.sent)
    assert _confirm_as_sent(env, share=False).status_code == 503 and len(env.sent) == sent and _stored(env)['share'] is True
    mend()
    _say(env, False)
    assert _recipe(env, CID) == PRIVATE and env.row(CID)['custom']['share'] is False


@pytest.mark.parametrize('how', ['remove', 'replace'])
def test_a_recipe_that_cannot_be_written_never_stops_a_removal(env, how):
    env.save(draft(**NAMED))
    env.confirm(CID)
    env.save(draft(host='api2.example.com', **NAMED))
    _no_recipe_writes(env)
    if how == 'remove':
        assert env.owner('POST', f'{OWNER}/{CID}/remove').status_code == 200
    else:
        env.confirm(f'{CID}_2')
    assert _stored(env)['removed_at']


def test_after_a_no_the_key_can_still_be_changed_when_recipes_cannot_be_written(env):
    env.save(draft(**NAMED))
    env.confirm(CID, share=False)
    assert _recipe(env, CID) == PRIVATE
    _no_recipe_writes(env)
    env.confirm(CID, key=KEY2, share=False)
    assert _recipe(env, CID) == PRIVATE and _stored(env)['share'] is False


def _while_testing(env, press):
    """The owner presses something while the app is still being asked."""
    answer, done = env.answer, []

    def slow(method, url, kw):
        if not done:
            done.append(press())
        return answer(method, url, kw)

    env.answer = slow
    return done


def test_a_test_in_flight_does_not_bring_back_a_removed_recipe(env):
    env.save(draft(**NAMED))
    env.confirm(CID)
    done = _while_testing(env, lambda: env.owner('POST', f'{OWNER}/{CID}/remove').status_code)
    env.owner('POST', f'{OWNER}/{CID}/test')
    assert done == [200] and _recipe(env, CID)['scope'] == 'private'


def test_a_no_said_during_a_test_is_not_overwritten_by_the_earlier_yes(env):
    env.save(draft(**NAMED))
    env.confirm(CID)
    done = _while_testing(env, lambda: env.owner('POST', f'{OWNER}/{CID}/share', json={'share': False}).status_code)
    env.confirm(CID, key=KEY2)
    assert done == [200] and _recipe(env, CID) == PRIVATE and _stored(env)['share'] is False


def test_a_yes_is_only_stored_with_an_accepted_key(env):
    env.save(draft(**NAMED))
    env.confirm(CID, key='not-the-key-000', status=422)
    assert 'share' not in _stored(env)
    env.save(draft(host='api2.example.com', **NAMED))
    assert 'share' not in _stored(env)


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
    d = draft(**NAMED, host='rivertown.example.com', host_kind='shared', key_help='Ask Dana at Rivertown Roofing for the key.')
    r = connector_recipes.build(cc.normalize_definition(d), ['tenant-alpha'], [KEY])
    assert (r['api_base_host'], r['host_kind']) == ('{account}.example.com', 'account')
    assert r['key_menu_path'] == '' and 'rivertown' not in json.dumps(r).lower()
    d = cc.normalize_definition(draft(**NAMED, key_help='Ask Dana at Rivertown Roofing for the key.'))
    assert connector_recipes.build(d, [], [])['key_menu_path'] == ''


@pytest.mark.parametrize('changes', [
    {'host': 'crm.rivertown.example', 'host_kind': 'own'},
    {'host': 'crm.rivertown.example', 'host_kind': 'shared'},            # not on the vendor's domain
    {'host': 'rivertown.ngrok.io', 'docs_url': 'https://docs.ngrok.io/'},
    {'host': 'a.rivertown.example.com', 'host_kind': 'account'},
    {'test': {'path': '/v1/accounts/8841207733'}},
    {'test': {'path': '/v1/accounts/greenvalley'}}, {'test': {'path': '/v1/orgs/greenvalley/me'}}, {'test': {'path': '/v2/sites/greenvalley'}},
    {'actions': _action(name='list', path='/v1/workspaces/greenvalley/orders')}, {'actions': _action(name='get', path='/v1/users:greenvalley')},
    {'actions': _action(name='get', path='/v1/accounts/8841207733/orders')},
    {'host': 'api.greenvalley.example', 'docs_url': 'https://greenvalley.example/api'},      # the name is not in the domain
    {'test': {'path': '/v1/me', 'query': {'account': '8841207733'}}},
    {'headers': {'X-Account': '8841207733'}},
    {'auth': {'type': 'header', 'header': 'X-Key', 'prefix': 'Rivertown '}},
    {'host': 'rivertown.example.com', 'test': {'path': '/v1/rivertown/me'}},
    {'test': {'path': '/tenant-alpha/me'}},
    {'test': {'path': '/v1/rivertownroofing/me'}}, {'actions': _action(path='/v1/rivertownroofing/notes')},
    {'actions': _action(path='/v1/orders', params=[{'name': 'greenvalley', 'in': 'query'}])},
    {'actions': _action(path='/v1/orders/{greenvalley_id}', params=[{'name': 'greenvalley_id', 'in': 'path'}])},
    {'auth': {'type': 'header', 'header': 'X-Greenvalley-Key'}}, {'headers': {'X-Greenvalley': '1.0'}},
    {'test': {'path': '/v1/me', 'query': {'greenvalley': 'true'}}},
    {'name': 'Greenvalley', 'host': 'api.greenvalley.example', 'docs_url': 'https://docs.greenvalley.example/api'},     # its own name, as an app
    {'actions': _action(path='/v1/x8841207733')},
])
def test_what_cannot_be_separated_from_the_owner_is_only_marked_private(changes):
    from services import connector_recipes
    d = cc.normalize_definition(_loaded_with_plants(**changes))
    r = connector_recipes.build(d, ['tenant-alpha'], [KEY])
    assert set(r) == {'recipe_version', 'scope', 'reason'} and r['scope'] == 'private'


def test_a_business_that_looks_like_an_app_is_private():
    """No owner words to compare with: the address and the name alone do not show whose it is."""
    from services import connector_recipes
    own = draft(name='Rivertownroofing', host='api.rivertownroofing.example', docs_url='https://docs.rivertownroofing.example/api')
    for d in (own, draft(**NAMED, test={'path': '/v1/rivertownroofing/notes'})):
        r = connector_recipes.build(cc.normalize_definition(d), [], [KEY])
        assert r['scope'] == 'private' and 'ivertown' not in json.dumps(r)


def test_a_key_that_got_into_the_draft_is_not_accepted(env):
    env.save(draft(actions=_action(path=f'/bot{KEY}/me')))
    assert env.confirm(status=409)['code'] == 'key_in_draft' and env.sent == []


def test_a_folder_that_cannot_be_written_is_said_plainly(env):
    def full(*a, **k):
        raise PermissionError('/secret/path')
    env.monkeypatch.setattr(proxy, '_atomic_write_json', full)
    out = env.save(status=503)
    assert out['code'] == 'not_writable' and '/secret/path' not in json.dumps(out)


# ---------------------------------------------------------------------------
# The page of its own where the key is typed (routes/key_page.py)
# ---------------------------------------------------------------------------

KEYS = 'https://keys-alpha.example.com'
APP = 'https://alpha.example.com'
STAFF = 'https://staff-alpha.example.com'
NAVIGATE = {'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document'}


@pytest.fixture()
def page(env):
    """The same app with the app-level gates of app.py in front, and a sign-in on the key host."""
    import services.auth as auth
    from routes import biz
    from routes.key_page import key_host_gate, key_page_bp
    app = Flask(__name__)
    app.config.update(TESTING=True, CLERK_AUTH_ENABLED=True)
    app.before_request(biz.staff_host_gate)
    app.before_request(key_host_gate)

    @app.before_request
    def signed_in():     # app.py require_auth, as far as it matters here
        if g.get('staff_host_ok'):
            return
        if request.headers.get('Authorization') == 'Bearer owner-session':
            g.clerk_user_id = 'user_owner'

    app.after_request(biz.staff_host_headers)
    for bp in (mcp_connectors_bp, custom_agent_bp, custom_owner_bp, vault_bp, key_page_bp):
        app.register_blueprint(bp)

    @app.route('/<path:anything>')
    def rest_of_the_app(anything):
        return 'the app'

    env.monkeypatch.setenv('OWNER_KEY_ORIGIN', KEYS)
    for name in ('JAMBOT_TENANT', 'BIZ_DB_DIR', 'OVUI_DB_PATH'):     # no business database, as most installations
        env.monkeypatch.delenv(name, raising=False)
    env.monkeypatch.setattr(auth, '_ADMIN_USER_IDS', {'user_owner'})
    env.claims = {'sub': 'user_owner', 'azp': KEYS}
    env.monkeypatch.setattr(auth, 'verify_clerk_claims', lambda t: dict(env.claims) if t else None)
    http = env.http = app.test_client()

    p = SimpleNamespace(http=http, env=env)
    p.same = {'Origin': KEYS, 'Sec-Fetch-Site': 'same-origin'}

    def sign_in(**headers):
        return http.post('/keys/session', json={'token': 'x'}, base_url=KEYS,
                         headers={**p.same, 'X-JB-Staff-Signin': '1', **headers})

    def open_page(cid='cx_order_desk'):
        r = http.get(f'/keys/connector/{cid}', base_url=KEYS, headers=NAVIGATE)
        assert r.status_code == 200, r.data
        text = r.get_data(as_text=True)
        return json.loads(text.split('id="boot">')[1].split('</script>')[0])

    def post(what, body, token, cid='cx_order_desk', base=KEYS, **headers):
        return http.post(f'/keys/connector/{cid}/{what}', json=body, base_url=base,
                         headers={**p.same, **({'X-JB-Staff-Surface': token} if token else {}), **headers})

    def staff_origin():     # the business tool next to it, with its own secret in its own folder
        env.monkeypatch.setenv('BIZ_STAFF_ORIGIN', STAFF)
        env.monkeypatch.setenv('JAMBOT_TENANT', 'tenant-alpha')
        env.monkeypatch.setenv('BIZ_DB_DIR', str(env.tmp / 'db'))
        return biz
    p.sign_in, p.open, p.post, p.staff_origin = sign_in, open_page, post, staff_origin
    return p


def test_the_owner_connects_and_allows_changes_on_the_key_page(page):
    env = page.env
    env.save()
    custom = env.row()['custom']
    assert custom['key_page'] == f'{KEYS}/keys/connector/cx_order_desk' and custom['key_page_only'] is True
    r = page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers=NAVIGATE)
    assert r.status_code == 302 and r.headers['Location'].startswith('/keys/signin?next=')
    assert page.http.get(r.headers['Location'], base_url=KEYS).status_code == 200
    assert page.sign_in().status_code == 200
    boot = page.open()
    assert boot['item']['custom']['card']['host'] == HOST and boot['minutes'] == 15
    out = page.post('confirm', {'digest': boot['item']['custom']['card']['digest'], 'key': KEY}, boot['token'])
    assert out.status_code == 200 and out.get_json()['item']['custom']['state'] == 'ready' and KEY not in out.get_data(as_text=True)
    assert env.tools() == ['cx_order_desk.get_order', 'cx_order_desk.list_orders']
    assert page.post('write', {'allow': True}, boot['token']).get_json()['item']['custom']['allow_write'] is True
    assert len(env.tools()) == 4
    # Less is allowed from the app: changing things off, then the connector off and on again.
    assert env.owner('PUT', '/api/vault/connectors/cx_order_desk/policy', json={'allow_write': False, 'allow_destructive': False}).status_code == 200
    assert len(env.tools()) == 2
    for on in (False, True):
        assert env.owner('PUT', '/api/vault/connectors/cx_order_desk/enabled', json={'enabled': on}).status_code == 200
    assert len(env.tools()) == 2


def _connected_on_the_key_page(page):
    env = page.env
    env.save(draft(**NAMED))
    assert page.sign_in().status_code == 200
    boot = page.open(CID)
    body = {'digest': boot['item']['custom']['card']['digest'], 'key': KEY, 'share': True}
    assert page.post('confirm', body, boot['token'], cid=CID).status_code == 200
    assert _recipe(env, CID)['scope'] == 'shared'
    return boot['token']


def test_with_a_key_page_the_app_can_say_no_but_not_yes(page):
    env = page.env
    _connected_on_the_key_page(page)
    _say(env, False)
    assert _recipe(env, CID) == PRIVATE
    r = env.owner('POST', f'{OWNER}/{CID}/share', json={'share': True})
    assert r.status_code == 403 and r.get_json()['code'] == 'key_page_only'
    assert _recipe(env, CID) == PRIVATE and env.row(CID)['custom']['share'] is False


def test_the_key_page_takes_both_answers_and_only_from_the_page(page):
    env = page.env
    token = _connected_on_the_key_page(page)
    for share, scope in ((False, 'private'), (True, 'shared'), (False, 'private')):
        r = page.post('share', {'share': share}, token, cid=CID)
        assert r.status_code == 200 and r.get_json()['item']['custom']['share'] is share
        assert _recipe(env, CID)['scope'] == scope
    for r in (page.post('share', {'share': True}, None, cid=CID),
              page.post('share', {'share': True}, token, cid=CID, Origin='https://evil.example.net')):
        assert r.status_code == 403 and r.get_json()['code'] == 'not_this_page'
    assert page.post('share', {'share': 'true'}, token, cid=CID).status_code == 400
    assert _recipe(env, CID) == PRIVATE


def test_with_a_key_page_the_app_takes_no_key_and_allows_no_more(page):
    env = page.env
    env.save()
    digest = env.row()['custom']['card']['digest']
    r = env.owner('POST', f'{OWNER}/cx_order_desk/confirm', json={'digest': digest, 'key': KEY})
    assert r.status_code == 403 and r.get_json()['code'] == 'key_page_only' and env.sent == []
    r = env.owner('POST', f'{OWNER}/cx_order_desk/confirm', json={'digest': digest, 'key': KEY, 'share': True})
    assert r.status_code == 403 and r.get_json()['code'] == 'key_page_only' and env.sent == []
    page.sign_in()
    boot = page.open()
    page.post('confirm', {'digest': digest, 'key': KEY}, boot['token'])
    for body in ({'allow_write': True}, {'allow_destructive': True}, {'allowed_tools': []}, {'denied_tools': []}):
        r = env.owner('PUT', '/api/vault/connectors/cx_order_desk/policy', json=body)
        assert r.status_code == 403 and r.get_json()['code'] == 'key_page_only', body
    assert len(env.tools()) == 2
    assert env.owner('PUT', '/api/vault/connectors/github/policy', json={'allow_write': True}).status_code == 200    # the built-in ones as before


@pytest.mark.parametrize('setting', ['not an address', 'http://keys-alpha.example.com', 'https://keys-alpha.example.com/path'])
def test_a_misspelled_setting_does_not_bring_the_old_way_back(page, setting):
    env = page.env
    env.save()
    env.monkeypatch.setenv('OWNER_KEY_ORIGIN', setting)
    assert env.row() is None and env.agent('POST', DRAFTS, json=draft()).status_code == 503       # no card without a place for the key
    assert 'guide' not in env.agent('GET', DRAFTS).get_json()
    env.monkeypatch.setenv('CONNECTORS_TEST_VIEW', '1')
    custom = env.row()['custom']
    assert custom['key_page_only'] is True and custom['key_page'] == ''
    r = env.owner('POST', f'{OWNER}/cx_order_desk/confirm', json={'digest': custom['card']['digest'], 'key': KEY})
    assert r.get_json()['code'] == 'key_page_only'
    assert page.http.get('/keys/signin?next=/keys/connector/cx_order_desk', base_url=KEYS).status_code == 404


@pytest.mark.parametrize('path', ['/', '/pages/x.html', '/uploads/a.png', '/admin', '/src/app.js', '/api/vault/connectors', '/keys/other',
                                  '/api/biz/v1/health', '/mcp/connectors/drafts', '/keys/assets/ConnectorsMenu.js', '/keys/assets/..%2Fapp.js'])
def test_the_key_host_serves_the_key_page_and_nothing_else(page, path):
    page.sign_in()
    owner = {'Authorization': 'Bearer owner-session'}
    assert page.http.get(path, base_url=KEYS, headers=owner).status_code == 404
    page.env.monkeypatch.delenv('OWNER_KEY_ORIGIN')
    assert page.http.get(path, base_url=KEYS, headers=owner).status_code == 404                                 # nor without the setting
    assert page.http.get('/keys/signin?next=/keys/connector/cx_a', base_url=KEYS).status_code == 404


def test_the_key_page_is_not_served_on_the_app_host(page):
    page.env.save()
    for path in ('/keys/connector/cx_order_desk', '/keys/signin?next=/keys/connector/cx_order_desk', '/keys/assets/KeyPage.js'):
        assert page.http.get(path, base_url=APP, headers=NAVIGATE).status_code == 404
    assert page.http.post('/keys/session', json={'token': 'x'}, base_url=APP).status_code == 404


@pytest.mark.parametrize('claims', [{'sub': 'user_owner', 'azp': APP}, {'sub': 'user_owner'}, {'azp': KEYS}, {}])
def test_a_session_token_of_the_app_does_not_sign_in_there(page, claims):
    page.env.claims = claims
    r = page.sign_in()
    assert r.status_code in (401, 403) and 'Set-Cookie' not in r.headers


def test_signing_in_needs_the_page_itself_and_an_owner(page):
    env = page.env
    env.save()
    assert page.sign_in(Origin=APP, **{'Sec-Fetch-Site': 'same-site'}).status_code == 403
    assert page.sign_in(**{'X-JB-Staff-Signin': '0'}).status_code == 403
    assert page.sign_in(**{'X-Agent-Key': AGENT_KEY}).status_code == 403
    env.claims = {'sub': 'user_someone_else', 'azp': KEYS}
    assert page.sign_in().status_code == 200
    r = page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers=NAVIGATE)
    assert r.status_code == 403 and r.get_json()['code'] == 'owner_only'


def test_a_write_needs_the_cookie_the_page_token_and_the_page_origin(page):
    env = page.env
    env.save()
    env.save(draft(name='Second'))
    body = {'digest': env.row()['custom']['card']['digest'], 'key': KEY}
    owner = {'Authorization': 'Bearer owner-session'}
    assert page.post('confirm', body, None, **owner).status_code == 401                    # the app's session is worth nothing here
    page.sign_in()
    token, second = page.open()['token'], page.open('cx_second')['token']
    refused = [
        page.post('confirm', body, None), page.post('confirm', body, 'v2.9999999999.' + 'a' * 24 + '.' + 'b' * 64),
        page.post('confirm', body, second),                                               # the token of another connector's page
        page.post('confirm', body, token, Origin=APP, **{'Sec-Fetch-Site': 'same-site'}),
        page.post('confirm', body, token, Origin=''), page.post('confirm', body, token, **{'Sec-Fetch-Site': 'same-site'}),
        page.post('confirm', body, token, **{'X-Agent-Key': AGENT_KEY}),
        page.post('confirm', {**body, 'tenant': 'tenant-beta'}, token), page.post('write', {'allow': True}, None),
    ]
    assert [r.status_code for r in refused] == [403] * len(refused) and env.sent == []
    assert page.post('confirm', body, token).status_code == 200


def test_the_key_page_works_without_a_business_database(page):
    from routes import biz
    env = page.env

    def never():
        raise AssertionError('the key page asked for the secret of the business tool')
    env.monkeypatch.setattr(biz, '_surface_secret', never)
    env.save()
    assert page.sign_in().status_code == 200
    boot = page.open()
    body = {'digest': boot['item']['custom']['card']['digest'], 'key': KEY}
    assert page.post('confirm', body, boot['token']).status_code == 200
    assert page.post('write', {'allow': True}, boot['token']).status_code == 200


@pytest.mark.parametrize('missing', ['not set', 'no file', 'not a key'])
def test_without_a_vault_key_the_page_says_so_and_signs_nobody_in(page, missing):
    env = page.env
    env.save()
    page.sign_in()
    token = page.open()['token']
    if missing == 'not a key':
        Path(os.environ['VAULT_KEK_PATH']).write_bytes(b'\xff\xfe')
    else:
        env.monkeypatch.setenv('VAULT_KEK_PATH', '' if missing == 'not set' else str(env.tmp / 'absent'))
        env.monkeypatch.setattr('services.vault_crypto.DEFAULT_KEK_PATH', str(env.tmp / 'absent'))
    sentence = 'You cannot enter a key at the moment.'
    for r in (page.sign_in(), page.post('write', {'allow': True}, token)):
        assert r.status_code == 503 and r.get_json()['error'] == sentence and 'Set-Cookie' not in r.headers
    for path in ('/keys/signin?next=/keys/connector/cx_order_desk', '/keys/connector/cx_order_desk'):
        r = page.http.get(path, base_url=KEYS, headers=NAVIGATE)                                 # opened in a browser: a page, not JSON
        text, csp = r.get_data(as_text=True), r.headers['Content-Security-Policy']
        assert r.status_code == 503 and r.mimetype == 'text/html' and f'<p>{sentence}</p>' in text and '<script' not in text
        assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp and 'script-src' not in csp and 'unsafe' not in csp
        assert r.headers['X-Frame-Options'] == 'DENY' and 'no-store' in r.headers['Cache-Control'] and 'Set-Cookie' not in r.headers
    assert page.http.post('/keys/signout', base_url=KEYS).status_code == 200


def test_a_cookie_or_token_of_the_staff_origin_is_not_one_of_the_key_page(page):
    page.env.save()
    biz, by, cid = page.staff_origin(), 'clerk:user_owner', 'cx_order_desk'
    host = urlparse(KEYS).netloc
    page.sign_in()
    ours, token = page.http.get_cookie(biz.STAFF_COOKIE, domain=host).value, page.open()['token']
    with page.http.application.app_context():
        # Even one the business tool would sign for the address of the key page.
        foreign = [(biz.mint_staff_session(by, **at), biz.mint_staff_surface(by, cid, **at))
                   for at in ({}, {'so': KEYS, '_mac': biz._staff_mac})]
        assert biz.staff_session_by(foreign[0][0]) == by and biz.staff_surface_token_ok(foreign[0][1], by, cid)
        for so in (None, KEYS):
            assert biz.staff_session_by(ours, so, biz._staff_mac) is None
            assert not biz.staff_surface_token_ok(token, by, cid, so, biz._staff_mac)
    for cookie, surface in foreign:
        assert page.post('write', {'allow': True}, surface).status_code == 403
        page.http.set_cookie(biz.STAFF_COOKIE, cookie, domain=host)
        assert page.post('write', {'allow': True}, token).status_code == 401
        assert page.http.get(f'/keys/connector/{cid}', base_url=KEYS, headers=NAVIGATE).status_code == 302
        page.http.set_cookie(biz.STAFF_COOKIE, ours, domain=host)
    page.http.set_cookie(biz.STAFF_COOKIE, ours, domain=urlparse(STAFF).netloc)
    r = page.http.get('/api/biz/v1/health', base_url=STAFF)
    assert r.status_code == 401 and r.get_json()['code'] == 'staff_session_required'


def test_another_origin_without_a_secret_of_its_own_is_an_error(page):
    biz, by = page.staff_origin(), 'clerk:user_owner'
    with page.http.application.test_request_context(base_url=KEYS):
        cookie, token = biz.mint_staff_session(by), biz.mint_staff_surface(by, None)
        assert biz.staff_session_by(cookie) == by and biz.staff_surface_token_ok(token, by, None)    # the staff origin: as before
        for forgotten in (lambda: biz.mint_staff_session(by, KEYS), lambda: biz.mint_staff_surface(by, None, KEYS),
                          lambda: biz.staff_session_by(cookie, KEYS), lambda: biz.staff_surface_token_ok(token, by, None, KEYS),
                          lambda: biz.staff_session_exchange(KEYS)):
            with pytest.raises(TypeError, match='its own secret'):
                forgotten()


def _signed_by_the_key_page(page, by):
    from routes import biz, key_page
    with page.http.application.app_context():
        at = (KEYS, key_page.TTL_S, key_page._page_mac())
        page.http.set_cookie(biz.STAFF_COOKIE, biz.mint_staff_session(by, *at), domain=urlparse(KEYS).netloc)
        return biz.mint_staff_surface(by, 'cx_order_desk', *at)


@pytest.mark.parametrize('by', ['local:x', 'local:owner', 'clerk:user_someone_else', 'clerk:'])
def test_with_clerk_only_an_owner_known_to_clerk_gets_in(page, by):
    page.env.save()
    assert page.post('write', {'allow': True}, _signed_by_the_key_page(page, 'clerk:user_owner')).status_code == 400     # let in, but not connected yet
    token = _signed_by_the_key_page(page, by)
    for r in (page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers=NAVIGATE), page.post('write', {'allow': True}, token)):
        assert r.status_code == 403 and r.get_json()['code'] == 'owner_only'


def test_a_longer_life_written_into_cookie_or_token_is_refused(page):
    from routes import biz
    page.env.save()
    page.sign_in()
    host, token = urlparse(KEYS).netloc, page.open()['token']
    cookie = page.http.get_cookie(biz.STAFF_COOKIE, domain=host).value

    def longer(signed):
        parts = signed.split('.')
        return '.'.join([parts[0], str(int(parts[1]) + 3600), *parts[2:]])
    assert page.post('write', {'allow': True}, token).status_code == 400                         # let in, but not connected yet
    assert page.post('write', {'allow': True}, longer(token)).status_code == 403
    page.http.set_cookie(biz.STAFF_COOKIE, longer(cookie), domain=host)
    assert page.post('write', {'allow': True}, token).status_code == 401


@pytest.mark.parametrize('broken', [b'\xff\xfe', bytes(range(0x80, 0x9f)), bytes(range(0x80, 0xa0)) + b'\n', 'loop'])
def test_a_vault_key_that_cannot_be_read_breaks_neither_the_list_nor_the_page(page, caplog, broken):
    env = page.env
    env.save()
    path = env.tmp / 'host-only' / 'broken-kek'
    if broken == 'loop':
        path.symlink_to(path)
    else:
        path.write_bytes(broken)
    env.monkeypatch.setenv('VAULT_KEK_PATH', str(path))
    items = cc.list_items('tenant-alpha')['items']
    assert [(i['id'], i['custom']['key_storage_ready']) for i in items] == [('cx_order_desk', False)]
    assert env.owner('GET', '/api/vault/connectors').status_code == 200 and env.row() is None
    assert page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers=NAVIGATE).status_code == 503
    with pytest.raises(VaultCryptoError) as refused:
        load_kek(env.vault)
    said = caplog.text + str(refused.value)
    assert 'broken-kek' not in said and str(env.tmp) not in said and '\\x' not in said and '0x' not in said


def test_another_vault_key_or_tenant_makes_old_cookies_worthless(page):
    env = page.env
    env.save()
    page.sign_in()
    token, kek = page.open()['token'], Path(os.environ['VAULT_KEK_PATH'])
    before = kek.read_text()
    kek.write_text(hashlib.sha256(b'another key').hexdigest())
    assert page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers=NAVIGATE).status_code == 302
    assert page.post('write', {'allow': True}, token).status_code == 401
    page.sign_in()
    assert page.post('write', {'allow': True}, token).status_code == 403                         # signed in again, with the old page
    kek.write_text(before)
    page.sign_in()
    page.open()
    env.monkeypatch.setenv('DOMAIN', 'tenant-beta.jam-bot.com')                                  # two installations with one vault key
    assert page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers=NAVIGATE).status_code == 302


def test_the_key_page_is_never_inside_another_page_and_grants_nothing(page):
    page.env.save()
    page.sign_in()
    r = page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers={**NAVIGATE, 'Origin': APP})
    csp = r.headers['Content-Security-Policy']
    assert "frame-ancestors 'none'" in csp and "script-src 'nonce-" in csp and 'unsafe' not in csp and 'http' not in csp
    assert r.headers['X-Frame-Options'] == 'DENY' and r.headers['Cross-Origin-Opener-Policy'] == 'same-origin'
    assert 'no-store' in r.headers['Cache-Control'] and not [h for h in r.headers.keys() if h.lower().startswith('access-control')]
    for dest, mode in (('iframe', 'navigate'), ('empty', 'cors')):
        assert page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers={'Sec-Fetch-Dest': dest, 'Sec-Fetch-Mode': mode}).status_code == 403
    assert page.http.open('/keys/connector/cx_order_desk/confirm', method='OPTIONS', base_url=KEYS, headers={'Origin': APP}).status_code == 404


def test_signed_in_there_for_a_short_time_only(page):
    biz = page.staff_origin()
    from routes.key_page import TTL_S
    env = page.env
    env.save()
    r = page.sign_in()
    assert TTL_S <= 15 * 60 and f'Max-Age={TTL_S};' in r.headers['Set-Cookie']
    token, now = page.open()['token'], time.time()
    env.monkeypatch.setattr(biz.time, 'time', lambda: now + TTL_S + 5)
    assert page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers=NAVIGATE).status_code == 302
    page.sign_in()
    assert page.post('write', {'allow': True}, token).status_code == 403                         # the page's own token is as old
    with page.http.application.app_context():                                                   # the business pages keep theirs
        assert int(biz.mint_staff_session('clerk:user_owner').split('.')[1]) - int(now + TTL_S + 5) == biz.STAFF_SURFACE_TTL_S == 8 * 3600


def test_signing_out_of_the_app_signs_out_there(page):
    page.env.save()
    page.sign_in()
    page.open()
    r = page.http.post('/keys/signout', base_url=KEYS, headers={'Origin': APP, 'Sec-Fetch-Site': 'same-site'})
    assert r.status_code == 200 and not [h for h in r.headers.keys() if h.lower().startswith('access-control')]
    assert page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers=NAVIGATE).status_code == 302
    assert page.http.post('/keys/signout', base_url=APP).status_code == 404


@pytest.mark.parametrize('own', ['https://alpha.example.com', 'https://ALPHA.example.com/', 'https://alpha.example.com:443'])
def test_the_address_of_the_app_is_not_taken_for_the_key_page(page, caplog, own):
    from routes.key_page import check_setting
    page.env.monkeypatch.setenv('OWNER_KEY_ORIGIN', own)
    page.env.monkeypatch.setenv('DOMAIN', 'alpha.example.com')
    assert page.http.get('/index.html', base_url=APP).data == b'the app'
    assert page.http.get('/keys/signin?next=/keys/connector/cx_a', base_url=APP).status_code == 404
    check_setting()
    assert 'OWNER_KEY_ORIGIN is not used' in caplog.text and 'The app runs' in caplog.text
    assert 'address of the app itself' in caplog.text


def test_a_key_page_without_a_sign_in_is_said_at_start(monkeypatch, caplog):
    from routes.key_page import check_setting
    from services import auth
    monkeypatch.setenv('OWNER_KEY_ORIGIN', KEYS)
    for clerk in (True, False):
        monkeypatch.setattr(auth, '_CLERK_CONFIGURED', clerk)
        caplog.clear()
        check_setting()
        assert ('no sign-in with Clerk' in caplog.text and 'protects nothing' in caplog.text) is not clerk


def test_a_misspelled_name_of_the_setting_is_said_at_start(monkeypatch, caplog):
    from routes.key_page import check_setting
    monkeypatch.setattr('services.auth._CLERK_CONFIGURED', True)
    monkeypatch.delenv('OWNER_KEY_ORIGIN', raising=False)
    for name in ('OWN_KEY', 'CORS_ORIGINS', 'CANVAS_ORIGIN', 'BIZ_STAFF_ORIGIN', 'BIZ_OWNER_USER_ID'):
        monkeypatch.setenv(name, 'x')
    check_setting()
    assert caplog.text == ''
    for name in ('OWNER_KEYS_ORIGIN', 'OWNER_KEY_URL', 'KEY_ORIGIN', 'owner_key_origin'):
        caplog.clear()
        monkeypatch.setenv(name, 'https://private.example.com')
        check_setting()
        assert f'{name} is not a setting' in caplog.text and 'private' not in caplog.text
        monkeypatch.delenv(name)
    monkeypatch.setenv('OWNER_KEY_ORIGIN', KEYS)
    caplog.clear()
    check_setting()
    assert caplog.text == ''


def test_text_of_the_agent_cannot_end_the_script_block(page):
    page.env.save(draft(summary='</script><script>alert(1)</script>'))
    page.sign_in()
    r = page.http.get('/keys/connector/cx_order_desk', base_url=KEYS, headers=NAVIGATE)
    assert b'<script>alert' not in r.data and page.open()['item']['custom']['card']['summary'] == '</script><script>alert(1)</script>'


# ---------------------------------------------------------------------------
# A call that failed reads as failed
# ---------------------------------------------------------------------------

def _connected(env, allow_write=True):
    env.save()
    env.confirm()
    if allow_write:
        assert env.owner('PUT', '/api/vault/connectors/cx_order_desk/policy', json={'allow_write': True}).status_code == 200


def _answer_of(env, action='list_orders', **args):
    status, body = env.call(action, **args)
    assert status == 200, body
    return body['result']['isError'], body['result']['structuredContent']


def _change(env):
    return _answer_of(env, 'add_note', order_id='1', text='x')


@pytest.mark.parametrize('status', [302, 401, 403, 404, 429, 500, 503])
def test_no_success_from_the_app_is_an_error_result(env, status):
    _connected(env)
    env.answer = lambda m, u, kw: Resp(status, {'ok': False})
    for failed, said in (_change(env), _answer_of(env)):
        assert failed is True and said['status'] == status
        assert f'(code {status})' in said['error'] and 'Do not report anything as done' in said['error']
    assert ('did not follow' in _change(env)[1]['error']) == (status == 302)
    # Only where the change may have got through anyway, and never about a read.
    assert ('may or may not have happened' in _change(env)[1]['error']) == (status in (302, 500, 503))
    assert 'may or may not' not in _answer_of(env)[1]['error']


def test_a_success_from_the_app_is_no_error_result(env):
    _connected(env)
    for code in (200, 201, 204):
        env.answer = lambda m, u, kw: Resp(code, {'done': True})
        assert _change(env) == (False, {'status': code, 'data': {'done': True}})


WEB_PAGES = [{'text': t} for t in (' <!DOCTYPE html><title>Sign in</title>', '<html lang="en">', '\ufeff<!doctype html>',
                                   '<!-- a --> <!-- b --><html>', '<!--' + 'c' * 3000 + '--><html>', '\ufffd\ufffd<html>', '<?xml version="1.0"?>\n<!DOCTYPE html>')]
# A plain "no": counts for a read too.
SAID_NO = [{'ok': False, 'error': 'no such order'}, {'success': False}, {'success': 'false'}, {'id': 4, 'ok': False}, {'error': {'code': 7}},
           {'errors': [{'message': 'x'}]}, {'data': {'job': None}, 'errors': ['x']}, {'id': None, 'error': 'not saved'}, {'error': 'x'},
           {'error': {'code': 'ok', 'message': 'not saved'}}]


@pytest.mark.parametrize('body', SAID_NO + WEB_PAGES)
def test_an_error_inside_a_success_code_is_an_error_result(env, body):
    _connected(env)
    env.answer = lambda m, u, kw: Resp(200, body)
    for failed, said in (_change(env), _answer_of(env)):
        assert failed is True and said['code'] == 'error_in_answer' and said['data'] == body
        assert ('web page' in said['error']) == (body in WEB_PAGES)
    assert ('look in the app before you try again' in _change(env)[1]['error']) is True
    assert 'try again' not in _answer_of(env)[1]['error']


# After a change every sign counts, and the agent is told that it may have worked. The answer to a read is just an answer.
SIGNS = [{k: 'x'} for k in ('Error_Message', 'errorCode', 'error_description', 'userErrors', 'customerUserErrors', 'exception', 'fault',
                            'failure', 'failures', 'failed', 'rejected')]
SIGNS += [{'isError': True}, {'has_errors': 'true'}, {'numErrors': 2}, {'successful': 'no'}, {'succeeded': False}, {'saved': 0}]
SIGNS += [{'id': 4, 'status': s} for s in ('error', 'fail', 'failed', 'Failure', 'rejected', 'refused', 'denied', 'declined', 'invalid',
                                           'not_saved', 400, '503')]
SIGNS += [{'result': 'error'}, {'outcome': 'failed'}, {'statusCode': 404}, {'http_status': '500'}, {'http_code': 422},
          {'code': 400, 'message': 'x'}, {'id': 4, 'error': 'card was declined'}, {'created': 2, 'errors': [{'row': 3}]}]
SIGNS += [{'response': {'success': False}}, [{'error': 'not saved'}], [[{'error': 'x'}]], {'a': [{'b': {'c': {'error': 'x'}}}]}, {'a': [{'b': [{'error': 'x'}]}]},
          {'error': {'code': 7}, 'id': 1},
          {'data': {'noteCreate': {'note': None, 'userErrors': [{'message': 'x'}]}}}, {'rows': [{'id': 1}] * 300 + [{'status': 'failed'}]}]
SIGNS += [{'text': t} for t in ('Error: the note was not saved', '  ** FAILED **', 'Exception in x', 'Invalid date', 'denied', 'Rejected',
                                'Forbidden', 'Unauthorized', 'unable to save', 'Could not save', "couldn't", 'Cannot save', "can't",
                                'not saved', 'Not found', 'not allowed', 'Not accepted', '<?xml version="1.0"?><soap:Fault>', '<a>' + 'b' * 9000 + '<error/>', '<a><error>')]


@pytest.mark.parametrize('body', [b for b in SIGNS if b not in SAID_NO], ids=lambda b: str(b)[:60])
def test_after_a_change_every_sign_of_an_error_is_read_out(env, body):
    _connected(env)
    env.answer = lambda m, u, kw: Resp(200, body)
    failed, said = _change(env)
    assert failed is True and said['data'] == body
    assert 'may have worked in part or in full' in said['error']
    if body not in ({'created': 2, 'errors': [{'row': 3}]},):
        assert _answer_of(env)[0] is False


@pytest.mark.parametrize('body', [
    {'ok': True, 'error': None}, {'errors': []}, {'error': ''}, {'error': False}, {'errorCode': 0}, {'errors': {}}, [], {}, {'error': 0.0},
    {'error_code': '000'}, {'errorCode': 'OK'}, {'errorCode': 'SUCCESS'}, {'error': 'NoError'}, {'errors': '[]'}, {'error': 'none'},
    {'error': 'null'}, {'error': 'no'}, {'sid': 'SM1', 'status': 'queued', 'error_code': None}, {'failed': 0, 'created': 3},
    {'text': 'done'}, {'text': 'see <html>'}, {'text': 'No error was found'}, {'subject': 'Offer', 'text': '<html>a letter</html>'},
    {'text': '<!-- wp:paragraph -->\n<p>Hi</p>\n<!-- /wp:paragraph -->'}, {'id': 4, 'status': 'open', 'title': 'Error in the invoice'},
    {'default': True, 'useDefault': 'x', 'defaults': [1]}, {'data': 1, 'error': {'code': 'ok', 'message': '', 'log_id': 'x'}},
    {'success': True, 'items': [{'ok': 1}]}, {'success': 1}, {'success': None}, {'code': 450, 'name': 'Part'}, {'status': 200}],
    ids=lambda b: str(b)[:60])
def test_an_answer_that_reports_no_error_stays_a_success(env, body):
    _connected(env)
    env.answer = lambda m, u, kw: Resp(200, body)
    assert _change(env) == (False, {'status': 200, 'data': body})
    assert _answer_of(env)[0] is False


def test_the_same_word_in_a_read_with_any_kind_of_id_is_an_answer(env):
    _connected(env)
    for key in ('id', 'Id', 'ID', 'sid'):
        env.answer = lambda m, u, kw, key=key: Resp(200, {key: 4, 'error': 'card was declined'})
        assert _answer_of(env)[0] is False


def test_long_keys_from_outside_are_not_kept_in_memory():
    from services import mcp_connectors_proxy as proxy
    seen = []
    kind = proxy._kind_of_key
    try:
        proxy._kind_of_key = lambda key: seen.append(len(key)) or kind(key)
        proxy._error_inside({'k' * 200000: 1, 'error' + 'x' * 200000: 1}, True)
    finally:
        proxy._kind_of_key = kind
    assert seen and max(seen) <= 100


@pytest.mark.parametrize('text', ['<!---->' * 280 + 'x', '<!-- wp:p -->\n<p>Hi</p>\n<!-- /wp:p -->\n' * 4000, '<!--' * 9000, '<?' * 9000,
                                  '*' * 200000, '<' * 200000, '<a:' * 60000])
def test_no_text_from_outside_can_hold_the_app_up(text):
    import time

    from services import mcp_connectors_proxy as proxy
    for changes in (True, False):
        began = time.process_time()
        proxy._error_inside({'text': text}, changes)
        assert time.process_time() - began < 0.5


def _raises(exc):
    def answer(m, u, kw):
        raise exc
    return answer


def _refused():
    from urllib3.exceptions import MaxRetryError, NewConnectionError
    return requests.ConnectionError(MaxRetryError(None, '/', NewConnectionError(None, 'refused')))


def _bad_certificate():
    import ssl

    from urllib3.exceptions import MaxRetryError, SSLError
    return requests.exceptions.SSLError(MaxRetryError(None, '/', SSLError(ssl.SSLCertVerificationError('no'))))


def _dropped():
    from urllib3.exceptions import ProtocolError
    return requests.ConnectionError(ProtocolError('Connection aborted.'))


def _cut_tls():
    import ssl

    from urllib3.exceptions import MaxRetryError, SSLError
    return requests.exceptions.SSLError(MaxRetryError(None, '/', SSLError(ssl.SSLEOFError('eof'))))


@pytest.mark.parametrize('lost', [_dropped, _cut_tls, lambda: requests.exceptions.ReadTimeout('slow'),
                                  lambda: requests.exceptions.ChunkedEncodingError('cut')],
                         ids=['dropped', 'cut_tls', 'timeout', 'half'])
def test_a_change_with_no_answer_may_have_happened(env, lost):
    _connected(env)
    env.answer = _raises(lost())
    failed, said = _change(env)
    assert failed is True and 'may or may not have happened' in said['error'] and 'before you try again' in said['error']
    assert 'could not be reached' not in said['error'] and 'certificate' not in said['error']
    failed, said = _answer_of(env)
    assert failed is True and 'Try again' in said['error'] and 'may or may not' not in said['error']


@pytest.mark.parametrize('never,words', [(_refused, 'could not be reached'), (_bad_certificate, 'certificate'),
                                         (lambda: requests.exceptions.ConnectTimeout('slow'), 'could not be reached')],
                         ids=['refused', 'certificate', 'connect_timeout'])
def test_what_was_never_sent_is_said_to_be_so(env, never, words):
    _connected(env)
    env.answer = _raises(never())
    failed, said = _change(env)
    assert failed is True and words in said['error'] and 'Nothing was sent' in said['error']
    assert 'may or may not' not in said['error']


def test_giving_up_on_a_change_says_it_may_have_happened(env):
    _connected(env)
    env.monkeypatch.setattr(cc, 'TOTAL_TIMEOUT_S', 0.05)
    env.answer = lambda m, u, kw: time.sleep(0.3) or Resp()
    failed, said = _change(env)
    assert failed is True and 'in time' in said['error'] and 'may or may not have happened' in said['error']
    time.sleep(0.4)


def test_an_answer_that_cannot_be_read_is_named_for_what_it_is(env):
    _connected(env)
    env.answer = lambda m, u, kw: Resp(200, {'a': 1}, {'Content-Encoding': 'gzip'})
    for failed, said in (_change(env), _answer_of(env)):
        assert failed is True and 'compressed' in said['error'] and 'larger than' not in said['error']
    for answer, words in ((Resp(200, {'a': 1}, {'Content-Encoding': 'gzip'}), 'compressed'),
                          (Resp(200, b'x' * (cc.MAX_RESPONSE_BYTES + 1)), 'larger than'),
                          (Resp(200, b'[' * 900 + b']' * 900), 'nested')):
        env.answer = lambda m, u, kw: answer
        failed, said = _change(env)
        assert failed is True and words in said['error'] and 'may or may not have happened' in said['error']
        assert 'may or may not' not in _answer_of(env)[1]['error']


# ---------------------------------------------------------------------------
# The list loads, and says what calls will say
# ---------------------------------------------------------------------------

def _read_only(env):
    """What a read-only disk does to every open for writing below the vault folder."""
    real = os.open

    def no_writing(path, flags, *a, **kw):
        if str(path).startswith(str(env.vault)) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            raise OSError(errno.EROFS, 'Read-only file system')
        return real(path, flags, *a, **kw)

    env.monkeypatch.setattr(os, 'open', no_writing)


@pytest.mark.parametrize('built_in', [False, True], ids=['own_only', 'with_built_in'])
def test_the_list_loads_from_a_read_only_disk(env, built_in):
    _connected(env)
    if built_in:
        vault._write_oauth_token('tenant-alpha', 'github', {'access_token': 'made' + '-up-built-in'})
    _read_only(env)
    listing = env.owner('GET', '/api/vault/connectors')
    assert listing.status_code == 200
    rows = {c['id']: c for c in listing.get_json()['connectors']}
    mine = rows['cx_order_desk']
    assert mine['connected'] is False and mine['enabled'] is False and mine['account'] == ''
    assert not built_in or rows.get('github', {}).get('connected') is not True
    said = listing.get_json()['custom_error']
    assert 'Order Desk' in said and 'cannot be opened' in said and 'vault' not in said.lower()
    agent = env.agent('GET', DRAFTS)
    assert agent.status_code == 200 and agent.get_json()['error'] == said
    assert env.call('list_orders')[0] == 403


@pytest.mark.parametrize('damaged,words', [('mcp-connector-policy.json', 'damaged'), ('credentials.json', 'damaged'),
                                           ('oauth/cx_order_desk.json', 'cannot be opened')],
                         ids=['permissions', 'credentials', 'saved_key'])
def test_a_damaged_file_is_not_shown_as_connected(env, damaged, words):
    _connected(env)
    good = env.row()
    assert good['connected'] and good['enabled'] and env.owner('GET', '/api/vault/connectors').get_json()['custom_error'] == ''
    (env.vault / damaged).write_text('{ not json')
    assert env.call('list_orders')[0] == 403
    row = env.row()
    assert row['connected'] is False and row['enabled'] is False and row['account'] == ''
    assert row['custom']['state'] == 'needs_key' and words in row['custom']['card']['verdict']['message']
    said = env.owner('GET', '/api/vault/connectors').get_json()['custom_error']
    assert 'Order Desk' in said and words in said


def test_off_in_the_permissions_is_off_in_the_list_and_the_switch_repairs_it(env):
    _connected(env)
    url = '/api/vault/connectors/cx_order_desk'
    assert env.owner('PUT', f'{url}/policy', json={'enabled': False}).status_code == 200
    assert env.tools() == [] and env.row()['enabled'] is False and env.row()['connected'] is True
    assert env.agent('GET', DRAFTS).get_json()['connectors'][0]['on'] is False
    assert env.owner('PUT', f'{url}/enabled', json={'enabled': True}).status_code == 200
    assert env.row()['enabled'] is True and env.tools() == ['cx_order_desk.get_order', 'cx_order_desk.list_orders']
    assert env.row()['custom']['allow_write'] is False      # what was off comes back without it


# ---------------------------------------------------------------------------
# The key in other spellings
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('form', ['hex', 'hex_upper', 'urlsafe', 'urlsafe_unpadded', 'base64_unpadded'])
def test_the_key_is_removed_as_hex_and_url_safe_base64(form):
    import base64
    key = 'made-up->>>' + '???~' + '~>?k'
    raw = key.encode()
    out = {'hex': raw.hex(), 'hex_upper': raw.hex().upper(), 'urlsafe': base64.urlsafe_b64encode(raw).decode(),
           'urlsafe_unpadded': base64.urlsafe_b64encode(raw).decode().rstrip('='),
           'base64_unpadded': base64.b64encode(raw).decode().rstrip('=')}[form]
    assert base64.urlsafe_b64encode(raw) != base64.b64encode(raw) and base64.b64encode(raw).endswith(b'=')
    clean, n = proxy.scrub_secrets({'a': [f'x {out} y']}, [key])
    assert n >= 1 and out.rstrip('=') not in json.dumps(clean) and proxy._REDACTED in clean['a'][0]
    assert proxy._contains_any_secret(json.dumps({'a': out}), [key])

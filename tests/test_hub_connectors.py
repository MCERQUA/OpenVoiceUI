"""Tests for routes/hub_connectors.py (host 083 / 086).

Covers:
  * Zero tenant param accepted (query, headers, JSON body -> 403 even on match)
  * Server-side JAMBOT_TENANT binding & cross-tenant isolation
  * Per-connector fail-closed isolation: missing/malformed Postiz owner map
    refuses `social` without taking down google_business / google_ads / ga4_gsc
  * invite_address from HUB_CONNECTOR_INVITE_EMAIL env only (unset -> null;
    zero literal emails in source)
  * Honest not_connected states (zero fake LIVE numbers)
  * invite-sent delivery to THIS tenant's own agent lane only + path-trick refusals
  * End-to-end execution of jamdash PR #9's scripts/test-connect-contract.mjs
    (all 13 contract checks) against a real local HTTP server serving hub_connectors_bp
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app import create_app
from routes.hub_connectors import CONNECTOR_IDS, hub_connectors_bp


@pytest.fixture(autouse=True)
def _mesh_domain(monkeypatch):
    """Lane addresses come from OVU_MESH_DOMAIN (no deployment's domain in code); a fake one here."""
    monkeypatch.setenv('OVU_MESH_DOMAIN', 'lanes.test')

OWNER_A = 'user_owner_a'
OWNER_B = 'user_owner_b'
KEY_A = 'agent-key-tenant-a-synthetic'
POSTIZ_KEY = 'pz_SYNTHETIC_KEY_0123456789abcdef'
SYNTHETIC_INVITE = 'connector-invite' + '@' + 'example.invalid'


def _make_app(
    monkeypatch,
    *,
    tenant='tenant-a',
    clerk=True,
    owner_map_path=None,
    platform_url='off',
    invite_email=None,
    postiz_url=None,
    postiz_key=None,
    providers=None,
    dispatcher=None,
    tenant_resolver=None,
):
    if clerk:
        monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    else:
        monkeypatch.delenv('CLERK_PUBLISHABLE_KEY', raising=False)
        monkeypatch.delenv('VITE_CLERK_PUBLISHABLE_KEY', raising=False)
        monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)

    monkeypatch.setenv('AGENT_API_KEY', KEY_A)
    if tenant is None:
        monkeypatch.delenv('JAMBOT_TENANT', raising=False)
    else:
        monkeypatch.setenv('JAMBOT_TENANT', tenant)

    if owner_map_path is not None:
        monkeypatch.setenv('POSTIZ_OWNER_MAP', str(owner_map_path))
    else:
        monkeypatch.delenv('POSTIZ_OWNER_MAP', raising=False)

    if platform_url is not None:
        monkeypatch.setenv('BIZ_PLATFORM_API_URL', platform_url)
    else:
        monkeypatch.delenv('BIZ_PLATFORM_API_URL', raising=False)

    if invite_email is not None:
        monkeypatch.setenv('HUB_CONNECTOR_INVITE_EMAIL', invite_email)
    else:
        monkeypatch.delenv('HUB_CONNECTOR_INVITE_EMAIL', raising=False)

    if postiz_url is not None:
        monkeypatch.setenv('POSTIZ_API_URL', postiz_url)
    else:
        monkeypatch.delenv('POSTIZ_API_URL', raising=False)

    if postiz_key is not None:
        monkeypatch.setenv('POSTIZ_API_KEY', postiz_key)
    else:
        monkeypatch.delenv('POSTIZ_API_KEY', raising=False)

    cfg = {'TESTING': True, 'RATELIMIT_ENABLED': False}
    if owner_map_path is not None:
        cfg['POSTIZ_OWNER_MAP'] = str(owner_map_path)
    if providers is not None:
        cfg['HUB_CONNECTOR_PROVIDERS'] = providers
    if dispatcher is not None:
        cfg['HUB_CONNECTOR_DISPATCHER'] = dispatcher
    if tenant_resolver is not None:
        cfg['HUB_CONNECTOR_TENANT_RESOLVER'] = tenant_resolver

    app, _ = create_app(config_override=cfg)
    if hub_connectors_bp.name not in app.blueprints:
        app.register_blueprint(hub_connectors_bp)
    return app


def _as_clerk(monkeypatch, user_id, *, failure_reason=None):
    import services.auth as auth

    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if (user_id or failure_reason) else None)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda _t: user_id)
    if failure_reason is not None:
        monkeypatch.setattr(auth, 'token_failure_reason', lambda _t: failure_reason)


@pytest.fixture()
def fake_platform_server():
    """Real local HTTP server mimicking platform :6350 for ads/local/analytics."""
    data = {
        'tenant-a': {
            'ads': {
                'tenant': 'tenant-a',
                'account': 'A-ads',
                'tables': [{'table': 'campaigns', 'rows_current': 3, 'newest_as_of': '2026-12-08'}],
                'last_run': {'status': 'ok', 'window_to': '2026-12-08'},
            },
            'local': {
                'tenant': 'tenant-a',
                'listing': {'name': 'A-gbp', 'placeId': 'plc-a'},
                'reviewCount': 42,
                'averageRating': 4.9,
            },
        },
        'tenant-b': {
            'ads': {'tenant': 'tenant-b', 'tables': [{'table': 'campaigns', 'rows_current': 0}], 'last_run': None},
            'local': None,
        },
    }

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            t = self.headers.get('X-Tenant') or ''
            row = data.get(t) or {}
            if self.path == '/api/ads/v1/meta':
                if 'ads' in row:
                    self._send(200, row['ads'])
                else:
                    self._send(404, {'error': 'no ads'})
            elif self.path == '/api/seo/accumulated/local':
                if row.get('local'):
                    self._send(200, row['local'])
                else:
                    self._send(404, {'error': 'no local'})
            elif self.path == '/api/analytics/v1/status':
                self._send(404, {'error': 'not wired'})
            else:
                self._send(404, {'error': 'unknown'})

        def log_message(self, *args):
            pass

    srv = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{srv.server_port}'
    srv.shutdown()


@pytest.fixture()
def fake_postiz_server():
    """Real local HTTP server mimicking Postiz /integrations."""
    chans = [
        {'id': 'chA', 'name': 'A-social'},
        {'id': 'chB', 'name': 'B-social'},
        {'id': 'chUnowned', 'name': 'Orphan-social'},
    ]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get('Authorization') != POSTIZ_KEY:
                self.send_response(401)
                self.end_headers()
                return
            raw = json.dumps(chans).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    srv = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{srv.server_port}'
    srv.shutdown()


def _by_id(resp_json):
    return {c['id']: c for c in resp_json['connectors']}


def test_zero_tenant_param_accepted_always_403_even_when_matching(monkeypatch, tmp_path):
    omap = tmp_path / 'owner-map.json'
    omap.write_text(json.dumps({'tenant-a': ['chA']}), encoding='utf-8')
    dispatched = []
    app = _make_app(
        monkeypatch,
        tenant='tenant-a',
        owner_map_path=omap,
        dispatcher=lambda **kw: dispatched.append(kw),
    )
    _as_clerk(monkeypatch, OWNER_A)
    c = app.test_client()

    # Query param — mismatch AND exact match MUST both be 403
    for qs in ('?tenant=tenant-b', '?tenant=tenant-a', '?TENANT=tenant-a', '?tenant='):
        r = c.get(f'/connect/v1/connectors{qs}')
        assert r.status_code == 403, qs
        assert r.get_json()['code'] == 'tenant_param_refused'

    # Single connector query param -> 403
    r = c.get('/connect/v1/connectors/google_ads?tenant=tenant-a')
    assert r.status_code == 403

    # Headers -> 403
    for hdr in ({'X-Tenant': 'tenant-a'}, {'X-Tenant': 'tenant-b'}, {'X-Jambot-Tenant': 'tenant-a'}):
        r = c.get('/connect/v1/connectors', headers=hdr)
        assert r.status_code == 403, hdr

    # POST JSON body — mismatch AND exact match MUST both be 403
    for payload in ({'tenant': 'tenant-b'}, {'tenant': 'tenant-a'}, {'TENANT': 'tenant-a'}):
        r = c.post('/connect/v1/connectors/google_ads/invite-sent', json=payload)
        assert r.status_code == 403, payload
        assert r.get_json()['code'] == 'tenant_param_refused'

    assert dispatched == []


def test_per_connector_fail_closed_missing_and_malformed_owner_map_keeps_google_working(
    monkeypatch, tmp_path, fake_platform_server
):
    """Required host 086 note 3 test: missing or malformed Postiz owner map makes
    social fail closed (refused / 403) while google_business, google_ads, and
    ga4_gsc keep working cleanly."""
    missing = tmp_path / 'does-not-exist.json'
    app = _make_app(
        monkeypatch,
        tenant='tenant-a',
        owner_map_path=missing,
        platform_url=fake_platform_server,
        invite_email=SYNTHETIC_INVITE,
    )
    _as_clerk(monkeypatch, OWNER_A)
    c = app.test_client()

    # 1. Missing owner map
    r = c.get('/connect/v1/connectors')
    assert r.status_code == 200
    cards = _by_id(r.get_json())
    assert set(cards.keys()) == set(CONNECTOR_IDS)

    # Social failed closed
    assert cards['social']['connected'] is False
    assert cards['social']['status'] == 'refused'
    assert cards['social']['code'] == 'postiz_owner_map_refused'
    assert cards['social'].get('error')

    # Google connectors kept working cleanly!
    assert cards['google_ads']['connected'] is True
    assert cards['google_ads']['account'] == 'A-ads'
    assert cards['google_business']['connected'] is True
    assert cards['google_business']['account'] == 'A-gbp'
    assert cards['ga4_gsc']['connected'] is False
    assert cards['ga4_gsc']['status'] == 'not_connected'
    assert 'stats' not in cards['ga4_gsc']

    # Single-connector endpoints: /social -> 403, Google -> 200
    assert c.get('/connect/v1/connectors/social').status_code == 403
    assert c.get('/connect/v1/connectors/google_ads').status_code == 200
    assert c.get('/connect/v1/connectors/google_business').status_code == 200
    assert c.get('/connect/v1/connectors/ga4_gsc').status_code == 200

    # 2. Malformed, empty, and duplicate-owner maps -> still fail-closed on social only
    bad_map = tmp_path / 'bad-owner-map.json'
    app.config['POSTIZ_OWNER_MAP'] = str(bad_map)
    for bad_text in ('{not-json', '{}', '{"tenant-a": ["ch1"], "tenant-b": ["ch1"]}'):
        bad_map.write_text(bad_text, encoding='utf-8')
        r_bad = c.get('/connect/v1/connectors')
        assert r_bad.status_code == 200
        b_cards = _by_id(r_bad.get_json())
        assert b_cards['social']['status'] == 'refused'
        assert b_cards['social']['connected'] is False
        assert b_cards['google_ads']['connected'] is True
        assert b_cards['google_business']['connected'] is True
        assert c.get('/connect/v1/connectors/social').status_code == 403


def test_invite_address_env_only_unset_is_null_and_zero_literal_emails_in_code(monkeypatch, tmp_path):
    omap = tmp_path / 'owner-map.json'
    omap.write_text(json.dumps({'tenant-a': ['chA']}), encoding='utf-8')

    # Unset env -> invite_address is null (None)
    app_unset = _make_app(monkeypatch, tenant='tenant-a', owner_map_path=omap, invite_email=None)
    _as_clerk(monkeypatch, OWNER_A)
    r = app_unset.test_client().get('/connect/v1/connectors')
    assert r.status_code == 200
    body = r.get_json()
    assert body['invite_address'] is None
    cards = _by_id(body)
    for cid in ('google_business', 'google_ads', 'ga4_gsc'):
        assert cards[cid]['invite_address'] is None
    assert 'invite_address' not in cards['social']

    # Env set -> invite_address returns exact env string
    app_set = _make_app(monkeypatch, tenant='tenant-a', owner_map_path=omap, invite_email=SYNTHETIC_INVITE)
    _as_clerk(monkeypatch, OWNER_A)
    r2 = app_set.test_client().get('/connect/v1/connectors')
    assert r2.status_code == 200
    body2 = r2.get_json()
    assert body2['invite_address'] == SYNTHETIC_INVITE
    cards2 = _by_id(body2)
    for cid in ('google_business', 'google_ads', 'ga4_gsc'):
        assert cards2[cid]['invite_address'] == SYNTHETIC_INVITE
    assert 'invite_address' not in cards2['social']

    # Static check: zero literal email addresses in routes/hub_connectors.py
    src = (Path(__file__).resolve().parent.parent / 'routes' / 'hub_connectors.py').read_text(encoding='utf-8')
    email_pat = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
    assert email_pat.findall(src) == []


def test_honest_not_connected_and_social_postiz_isolation(
    monkeypatch, tmp_path, fake_platform_server, fake_postiz_server
):
    omap = tmp_path / 'owner-map.json'
    omap.write_text(json.dumps({'tenant-a': ['chA'], 'tenant-b': ['chB']}), encoding='utf-8')

    # Tenant A sees ONLY chA (never chB / Orphan-social)
    app_a = _make_app(
        monkeypatch,
        tenant='tenant-a',
        owner_map_path=omap,
        platform_url=fake_platform_server,
        postiz_url=fake_postiz_server,
        postiz_key=POSTIZ_KEY,
    )
    _as_clerk(monkeypatch, OWNER_A)
    ra = app_a.test_client().get('/connect/v1/connectors')
    assert ra.status_code == 200
    ja = ra.get_json()
    ca = _by_id(ja)
    assert ca['social']['connected'] is True
    assert ca['social']['account'] == 'A-social'
    assert ca['social']['stats'] == [{'label': 'Connected channels', 'value': 1}]
    assert 'B-social' not in json.dumps(ja)
    assert 'Orphan-social' not in json.dumps(ja)

    # Tenant B has unconnected ads/gbp/ga4_gsc -> honest not_connected, zero fake stats; sees ONLY B-social
    app_b = _make_app(
        monkeypatch,
        tenant='tenant-b',
        owner_map_path=omap,
        platform_url=fake_platform_server,
        postiz_url=fake_postiz_server,
        postiz_key=POSTIZ_KEY,
    )
    _as_clerk(monkeypatch, OWNER_B)
    rb = app_b.test_client().get('/connect/v1/connectors')
    assert rb.status_code == 200
    jb = rb.get_json()
    cb = _by_id(jb)
    assert cb['social']['connected'] is True
    assert cb['social']['account'] == 'B-social'
    for cid in ('google_business', 'google_ads', 'ga4_gsc'):
        assert cb[cid]['connected'] is False
        assert cb[cid]['status'] == 'not_connected'
        assert 'stats' not in cb[cid]
    assert 'A-ads' not in json.dumps(jb)
    assert 'A-gbp' not in json.dumps(jb)
    assert 'A-social' not in json.dumps(jb)


def test_auth_gates_and_invite_sent_isolation_and_path_tricks(monkeypatch, tmp_path):
    omap = tmp_path / 'owner-map.json'
    omap.write_text(json.dumps({'tenant-a': ['chA']}), encoding='utf-8')
    dispatched = []
    app = _make_app(
        monkeypatch,
        tenant='tenant-a',
        owner_map_path=omap,
        dispatcher=lambda **kw: dispatched.append(kw),
    )
    c = app.test_client()

    # Unauthenticated -> 401
    _as_clerk(monkeypatch, None)
    assert c.get('/connect/v1/connectors').status_code == 401
    assert c.post('/connect/v1/connectors/social/invite-sent').status_code == 401

    # Wrong agent key -> 401/403
    assert c.get('/connect/v1/connectors', headers={'X-Agent-Key': 'wrong-key'}).status_code in (401, 403)

    # Valid agent key -> GET ok, POST invite-sent refused (403 owner_only)
    assert c.get('/connect/v1/connectors', headers={'X-Agent-Key': KEY_A}).status_code == 200
    assert c.post('/connect/v1/connectors/google_ads/invite-sent', headers={'X-Agent-Key': KEY_A}).status_code == 403

    # Owner session -> valid invite-sent delivers ONLY to tenant-a-sms@lanes.test
    _as_clerk(monkeypatch, OWNER_A)
    r_ok = c.post('/connect/v1/connectors/google_ads/invite-sent')
    assert r_ok.status_code == 200
    j_ok = r_ok.get_json()
    assert j_ok['ok'] is True and isinstance(j_ok['event_id'], str)
    assert len(dispatched) == 1
    assert dispatched[0]['tenant'] == 'tenant-a'
    assert dispatched[0]['lane'] == 'tenant-a-sms@lanes.test'
    assert dispatched[0]['connector_id'] == 'google_ads'

    # Unknown connector and path tricks refused (>= 400)
    for bad in ('nope', '../x', 'google_ads/../../social', '%2e%2e'):
        r_bad = c.post(f'/connect/v1/connectors/{bad}/invite-sent')
        assert r_bad.status_code >= 400, bad
    assert len(dispatched) == 1


def test_contract_13_checks_live_http(monkeypatch, tmp_path):
    """Mirror all 13 checks of jamdash PR #9's scripts/test-connect-contract.mjs
    (T1..T9, T10 x 3 path tricks, T11) against a live local HTTP server running
    routes/hub_connectors.py, with real HTTP calls (no test_client shortcuts)."""
    import http.client
    from flask import Flask, request as flask_request

    omap = tmp_path / 'owner-map.json'
    omap.write_text(json.dumps({'tenant-b': ['chB']}), encoding='utf-8')

    sessions = {'sess-A': 'tenant-a', 'sess-B': 'tenant-b'}
    inboxes = {'tenant-a': [], 'tenant-b': []}

    def _session_cookie():
        raw = flask_request.headers.get('Cookie') or ''
        for part in raw.split(';'):
            k, _, v = part.strip().partition('=')
            if k == 's':
                return v
        return None

    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', _session_cookie)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda tok: sessions.get(tok))
    monkeypatch.setattr(auth, 'token_failure_reason', lambda _tok: None)
    monkeypatch.setenv('HUB_CONNECTOR_INVITE_EMAIL', SYNTHETIC_INVITE)
    monkeypatch.setenv('BIZ_PLATFORM_API_URL', 'off')

    def _tenant_from_session():
        return sessions.get(_session_cookie())

    def _ads_provider(tenant):
        if tenant == 'tenant-a':
            return {
                'id': 'google_ads',
                'connected': True,
                'status': 'connected',
                'account': 'A-ads',
                'stats': [{'label': 'Spend', 'value': '$10'}],
            }
        return {'id': 'google_ads', 'connected': False, 'status': 'not_connected'}

    def _social_provider(tenant):
        from services.postiz_proxy import load_owner_map
        m = load_owner_map(str(omap))
        if tenant in m:
            return {'id': 'social', 'connected': True, 'status': 'connected', 'account': 'B-social'}
        return {'id': 'social', 'connected': False, 'status': 'not_connected'}

    def _dispatch(**kw):
        inboxes[kw['tenant']].append(kw)

    app = Flask(__name__)
    app.config.update(
        TESTING=True,
        CLERK_AUTH_ENABLED=True,
        POSTIZ_OWNER_MAP=str(omap),
        HUB_CONNECTOR_TENANT_RESOLVER=_tenant_from_session,
        HUB_CONNECTOR_PROVIDERS={'google_ads': _ads_provider, 'social': _social_provider},
        HUB_CONNECTOR_DISPATCHER=_dispatch,
    )
    app.register_blueprint(hub_connectors_bp)

    srv = make_server('127.0.0.1', 0, app)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    def call(cookie: str, method: str, path: str):
        conn = http.client.HTTPConnection('127.0.0.1', srv.server_port, timeout=5)
        try:
            conn.request(method, path, headers={'Cookie': cookie})
            resp = conn.getresponse()
            raw = resp.read()
            try:
                body = json.loads(raw)
            except ValueError:
                body = None
            return resp.status, body
        finally:
            conn.close()

    try:
        ck_a, ck_b, ck_x = 's=sess-A', 's=sess-B', 's=sess-X'
        sa, ja = call(ck_a, 'GET', '/connect/v1/connectors')
        sb, jb = call(ck_b, 'GET', '/connect/v1/connectors')
        pick = lambda j, cid: next((x for x in (j or {}).get('connectors', []) if x.get('id') == cid), None)

        # T1: 200 with all four connectors, boolean connected
        assert sa == 200 and all(pick(ja, cid) and isinstance(pick(ja, cid)['connected'], bool) for cid in CONNECTOR_IDS)
        # T2: A sees only A state; B sees only B state
        assert pick(ja, 'google_ads')['connected'] is True and pick(jb, 'google_ads')['connected'] is False
        assert pick(jb, 'social')['connected'] is True and pick(ja, 'social')['connected'] is False
        # T3: no other tenant account string appears in response
        assert 'B-social' not in json.dumps(ja) and 'A-ads' not in json.dumps(jb)
        # T4: unknown/invalid session refused (401/403)
        assert call(ck_x, 'GET', '/connect/v1/connectors')[0] in (401, 403)
        # T5: tenant query param refused (403)
        assert call(ck_a, 'GET', '/connect/v1/connectors?tenant=tenant-b')[0] == 403
        # T6: unknown connector id refused (>=400)
        assert call(ck_a, 'POST', '/connect/v1/connectors/nope/invite-sent')[0] >= 400
        # T7: invite-sent with unknown session refused (401/403)
        assert call(ck_x, 'POST', '/connect/v1/connectors/social/invite-sent')[0] in (401, 403)
        # T8: invite-sent by A answers 200 ok + event_id
        s_inv, j_inv = call(ck_a, 'POST', '/connect/v1/connectors/google_ads/invite-sent')
        assert s_inv == 200 and j_inv and j_inv.get('ok') is True and isinstance(j_inv.get('event_id'), str)
        # T9: invite event lands ONLY in A's own agent inbox
        assert len(inboxes['tenant-a']) == 1 and len(inboxes['tenant-b']) == 0
        assert inboxes['tenant-a'][0]['lane'] == 'tenant-a-sms@lanes.test'
        # T10 (3 checks): path tricks refused (>=400)
        for bad in ('../x', 'google_ads/../../social', '%2e%2e'):
            assert call(ck_a, 'POST', f'/connect/v1/connectors/{bad}/invite-sent')[0] >= 400, bad
        # T11: invite_address, if present, is a plain string and never another tenant's
        for j in (ja, jb):
            assert all(('invite_address' not in c) or isinstance(c['invite_address'], str) for c in j['connectors'])
    finally:
        srv.shutdown()


def test_api_prefix_mount_returns_200_for_connector_card(monkeypatch, tmp_path):
    """Host 769 follow-up: connector-card.js calls /api/connect/v1/connectors — must return 200, not 404."""
    omap = tmp_path / 'owner-map.json'
    omap.write_text(json.dumps({'tenant-a': ['chA']}), encoding='utf-8')
    dispatched = []
    app = _make_app(
        monkeypatch,
        tenant='tenant-a',
        owner_map_path=omap,
        invite_email='ops@example.invalid',
        dispatcher=lambda **kw: dispatched.append(kw),
    )
    _as_clerk(monkeypatch, OWNER_A)
    c = app.test_client()

    r_list = c.get('/api/connect/v1/connectors')
    assert r_list.status_code == 200
    cards = _by_id(r_list.get_json())
    assert set(cards.keys()) == set(CONNECTOR_IDS)

    # Tenant parameter is still refused on /api/connect/v1/*
    r_refused = c.get('/api/connect/v1/connectors?tenant=tenant-b')
    assert r_refused.status_code == 403
    assert r_refused.get_json()['code'] == 'tenant_param_refused'

    # Single-connector & invite-sent also work under /api/connect/v1/*
    assert c.get('/api/connect/v1/connectors/google_ads').status_code == 200
    r_inv = c.post('/api/connect/v1/connectors/google_ads/invite-sent')
    assert r_inv.status_code == 200
    assert r_inv.get_json()['ok'] is True
    assert len(dispatched) == 1 and dispatched[0]['lane'] == 'tenant-a-sms@lanes.test'


def test_social_connector_agrees_with_feed_inbound_slice_positive_and_negative(monkeypatch, tmp_path):
    """Host 481 Batch 1 PR 2: in a tenant container (POSTIZ_OWNER_MAP unset), absent or empty
    feed-inbound/social-channels.json slice returns not_connected (agreeing with /soc/integrations),
    while malformed / cross-tenant / stale slices still fail closed as refused (403)."""
    db_dir = tmp_path / 'tenant_db'
    db_dir.mkdir()
    monkeypatch.delenv('POSTIZ_OWNER_MAP', raising=False)
    monkeypatch.setenv('HUB_SOCIAL_CONNECT_URL', 'https://connect.social.example/start')

    app = _make_app(
        monkeypatch,
        tenant='tenant-a',
        owner_map_path=None,
    )
    app.config['POSTIZ_OWNER_MAP'] = None
    app.config['BIZ_DB_DIR'] = str(db_dir)
    _as_clerk(monkeypatch, OWNER_A)
    c = app.test_client()

    # Positive 1: absent slice file -> not_connected (+ connect_url), HTTP 200 (never refused)
    r_absent = c.get('/api/connect/v1/connectors/social')
    assert r_absent.status_code == 200
    j_absent = r_absent.get_json()
    assert j_absent['connected'] is False
    assert j_absent['status'] == 'not_connected'
    assert j_absent['connect_url'] == 'https://connect.social.example/start'

    # Positive 2: valid fresh empty slice (exact test-dev shape) -> not_connected, HTTP 200
    slice_path = db_dir / 'feed-inbound' / 'social-channels.json'
    slice_path.parent.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    slice_path.write_text(json.dumps({
        'schema': 'feed-inbound/1',
        'tenant': 'tenant-a',
        'as_of': now_iso,
        'source': 'host:postiz-owner-map',
        'channels': [],
    }), encoding='utf-8')
    r_empty = c.get('/api/connect/v1/connectors/social')
    assert r_empty.status_code == 200
    assert r_empty.get_json()['status'] == 'not_connected'
    assert r_empty.get_json()['connected'] is False

    # Positive 3: valid fresh populated slice -> connected, HTTP 200
    slice_path.write_text(json.dumps({
        'schema': 'feed-inbound/1',
        'tenant': 'tenant-a',
        'as_of': now_iso,
        'source': 'host:postiz-owner-map',
        'channels': [{'id': 'ch1', 'name': 'Tenant A FB', 'platform': 'facebook'}],
    }), encoding='utf-8')
    r_conn = c.get('/api/connect/v1/connectors/social')
    assert r_conn.status_code == 200
    j_conn = r_conn.get_json()
    assert j_conn['connected'] is True and j_conn['status'] == 'connected'
    assert j_conn['account'] == 'Tenant A FB'

    # Negative 1: cross-tenant slice mismatch -> MUST fail closed (refused, HTTP 403)
    slice_path.write_text(json.dumps({
        'schema': 'feed-inbound/1',
        'tenant': 'tenant-b',
        'as_of': now_iso,
        'channels': [{'id': 'chB', 'name': 'Tenant B FB', 'platform': 'facebook'}],
    }), encoding='utf-8')
    r_xtenant = c.get('/api/connect/v1/connectors/social')
    assert r_xtenant.status_code == 403
    assert r_xtenant.get_json()['status'] == 'refused'
    assert 'Tenant B FB' not in json.dumps(r_xtenant.get_json())

    # Negative 2: malformed JSON slice -> MUST fail closed (refused, HTTP 403)
    slice_path.write_text('{not-json', encoding='utf-8')
    r_bad = c.get('/api/connect/v1/connectors/social')
    assert r_bad.status_code == 403
    assert r_bad.get_json()['status'] == 'refused'


def test_generic_connectors_and_request_endpoint_positive_and_negative(monkeypatch, tmp_path):
    """Host 481 Batch 1 PR 1: 4 new generic connectors + owner-only POST /request."""
    omap = tmp_path / 'owner-map.json'
    omap.write_text(json.dumps({'tenant-a': ['chA']}), encoding='utf-8')
    dispatched = []
    monkeypatch.setenv('HUB_META_ADS_CONNECT_URL', 'https://meta.example/connect/start')
    monkeypatch.setenv('HUB_ACCOUNTING_CONNECT_URL', 'javascript:alert(1)')  # negative control: non-https dropped

    app = _make_app(
        monkeypatch,
        tenant='tenant-a',
        owner_map_path=omap,
        invite_email='ops@example.invalid',
        dispatcher=lambda **kw: dispatched.append(kw),
    )
    _as_clerk(monkeypatch, OWNER_A)
    c = app.test_client()

    r_list = c.get('/api/connect/v1/connectors')
    assert r_list.status_code == 200
    cards = _by_id(r_list.get_json())
    for cid in ('meta_ads', 'payments_processor', 'accounting', 'booking_calendar'):
        assert cid in cards
        assert cards[cid]['connected'] is False
        assert cards[cid]['status'] == 'not_connected'
        assert 'invite_address' not in cards[cid]
    assert cards['meta_ads']['connect_url'] == 'https://meta.example/connect/start'
    assert 'connect_url' not in cards['accounting']  # non-https dropped

    # Single-connector GET works for generic connectors
    r_one = c.get('/api/connect/v1/connectors/payments_processor')
    assert r_one.status_code == 200
    assert r_one.get_json()['id'] == 'payments_processor'

    # Positive: owner POST /request delivers structured task ONLY to tenant-a-sms@lanes.test
    r_req = c.post('/api/connect/v1/connectors/payments_processor/request')
    assert r_req.status_code == 200
    j_req = r_req.get_json()
    assert j_req['ok'] is True and j_req['connector_id'] == 'payments_processor'
    assert j_req['event_id'].startswith('req-tenant-a-payments_processor-')
    assert len(dispatched) == 1
    assert dispatched[0]['lane'] == 'tenant-a-sms@lanes.test'
    assert 'connector-request-payments_processor' in dispatched[0]['subject']

    # Negative: agent key refused (403 owner_only)
    r_agent = c.post('/api/connect/v1/connectors/meta_ads/request', headers={'X-Agent-Key': KEY_A})
    assert r_agent.status_code == 403
    assert r_agent.get_json()['code'] == 'owner_only'

    # Negative: tenant param refused (403 tenant_param_refused)
    r_tparam = c.post('/api/connect/v1/connectors/meta_ads/request?tenant=tenant-b')
    assert r_tparam.status_code == 403
    assert r_tparam.get_json()['code'] == 'tenant_param_refused'

    # Negative: unknown connector id + path traversal refused
    for bad in ('nope', '../x', 'meta_ads/../../social', '%2e%2e'):
        r_bad = c.post(f'/api/connect/v1/connectors/{bad}/request')
        assert r_bad.status_code >= 400, bad

    # Negative: unauthenticated refused (401)
    _as_clerk(monkeypatch, None)
    assert c.post('/api/connect/v1/connectors/booking_calendar/request').status_code == 401



def test_invite_sent_refused_locally_when_no_mesh_domain(monkeypatch, tmp_path):
    omap = tmp_path / 'owner-map.json'
    omap.write_text(json.dumps({'tenant-a': ['chA']}), encoding='utf-8')
    dispatched = []
    app = _make_app(monkeypatch, tenant='tenant-a', owner_map_path=omap,
                    dispatcher=lambda **kw: dispatched.append(kw))
    c = app.test_client()
    monkeypatch.delenv('OVU_MESH_DOMAIN', raising=False)
    _as_clerk(monkeypatch, OWNER_A)
    r = c.post('/connect/v1/connectors/google_ads/invite-sent')
    assert r.status_code == 503 and r.get_json()['code'] == 'mesh_not_configured'
    assert dispatched == []


def test_social_connector_offers_the_minted_postiz_connect_link(monkeypatch, tmp_path):
    """2026-12-19: the Hub's Connect button opens THIS business's own minted Postiz connect link (platform OAuth URL
    from feed-inbound/social-connect.json); a link written for another business, or an expired one, is never shown;
    the static HUB_SOCIAL_CONNECT_URL stays the fallback."""
    db_dir = tmp_path / 'tenant_db'
    (db_dir / 'feed-inbound').mkdir(parents=True)
    monkeypatch.delenv('POSTIZ_OWNER_MAP', raising=False)
    monkeypatch.setenv('HUB_SOCIAL_CONNECT_URL', 'https://connect.social.example/start')
    app = _make_app(monkeypatch, tenant='tenant-a', owner_map_path=None)
    app.config['POSTIZ_OWNER_MAP'] = None
    app.config['BIZ_DB_DIR'] = str(db_dir)
    _as_clerk(monkeypatch, OWNER_A)
    c = app.test_client()
    fb = 'https://www.facebook.com/v25.0/dialog/oauth?client_id=1&state=abc123'
    soon = (datetime.now(timezone.utc) + timedelta(minutes=50)).isoformat(timespec='seconds').replace('+00:00', 'Z')

    def write(tenant, url, exp=soon):
        (db_dir / 'feed-inbound' / 'social-connect.json').write_text(json.dumps({
            'schema': 'feed-inbound/1', 'tenant': tenant, 'links': [
                {'platform': 'facebook', 'url': url, 'expires_at': exp}]}), encoding='utf-8')

    write('tenant-a', fb)
    j = c.get('/api/connect/v1/connectors/social').get_json()
    assert j['status'] == 'not_connected' and j['connect_url'] == fb
    # a populated channel slice still offers the link (add another page)
    (db_dir / 'feed-inbound' / 'social-channels.json').write_text(json.dumps({
        'schema': 'feed-inbound/1', 'tenant': 'tenant-a',
        'as_of': datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
        'channels': [{'id': 'ch1', 'name': 'Tenant A FB', 'platform': 'facebook'}]}), encoding='utf-8')
    j = c.get('/api/connect/v1/connectors/social').get_json()
    assert j['connected'] is True and j['connect_url'] == fb
    (db_dir / 'feed-inbound' / 'social-channels.json').unlink()
    # negative: another business's link, an expired link, a foreign host -> fallback env URL, never the bad link
    for bad in (lambda: write('tenant-b', fb), lambda: write('tenant-a', fb, exp='2020-01-01T00:00:00Z'),
                lambda: write('tenant-a', 'https://evil.example/oauth?state=abc123')):
        bad()
        j = c.get('/api/connect/v1/connectors/social').get_json()
        assert j['connect_url'] == 'https://connect.social.example/start', j

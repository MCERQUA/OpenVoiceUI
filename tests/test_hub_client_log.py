"""Tests for POST /hub/client-log through real app.create_app() (host 353 / host 359):
- Auth required (anonymous 401, wrong agent key 403, sandbox key 403; Clerk session or own agent key 204)
- Size-capped (> 2048 bytes -> 413; invalid JSON / non-object -> 400)
- Zero client PII, secrets, or log-injection newlines in server log lines (positive + negative controls)
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
HUB_DIR = ROOT / 'hub'
OWN_KEY = 'own-hub-client-log-test-key'
SANDBOX_KEY = 'sandbox-hub-client-log-test-key'


def _make_app(monkeypatch):
    import routes.hub as hub
    from app import create_app

    monkeypatch.setattr(hub, 'HUB_DIR', HUB_DIR)
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_' + 'test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', OWN_KEY)
    monkeypatch.setenv('BIZ_SANDBOX_KEY', SANDBOX_KEY)
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    if hub.hub_bp.name not in app.blueprints:
        app.register_blueprint(hub.hub_bp)
    return app


def test_client_log_requires_auth_through_create_app(monkeypatch, caplog):
    app = _make_app(monkeypatch)
    client = app.test_client()
    payload = {'key': 'hub.summary', 'kind': 'shape', 'status': 200, 'reason': 'shape: hub.summary missing sections'}

    with caplog.at_level(logging.WARNING, logger='routes.hub'):
        # Anonymous -> 401
        r_anon = client.post('/hub/client-log', json=payload)
        assert r_anon.status_code == 401

        # Wrong X-Agent-Key -> 403 (never falls through)
        r_bad = client.post('/hub/client-log', json=payload, headers={'X-Agent-Key': 'wrong-key'})
        assert r_bad.status_code in (401, 403)

        # Sandbox key -> rejected
        r_sbx = client.post('/hub/client-log', json=payload, headers={'X-Agent-Key': SANDBOX_KEY})
        assert r_sbx.status_code in (401, 403)

    assert not [rec for rec in caplog.records if 'hub_client_error' in rec.getMessage()]


def test_client_log_accepts_own_agent_key_and_clerk_session(monkeypatch, caplog):
    app = _make_app(monkeypatch)
    client = app.test_client()
    payload = {
        'key': 'hub.summary',
        'kind': 'shape',
        'status': 200,
        'code': 'bad_shape',
        'view': 'home',
        'reason': 'shape: hub.summary missing sections',
    }

    with caplog.at_level(logging.WARNING, logger='routes.hub'):
        r = client.post('/hub/client-log', json=payload, headers={'X-Agent-Key': OWN_KEY})
    assert r.status_code == 204
    assert 'no-store' in (r.headers.get('Cache-Control') or '')
    msgs = [rec.getMessage() for rec in caplog.records if 'hub_client_error' in rec.getMessage()]
    assert len(msgs) == 1
    assert 'key=hub.summary' in msgs[0]
    assert 'kind=shape' in msgs[0]
    assert 'status=200' in msgs[0]
    assert 'shape: hub.summary missing sections' in msgs[0]

    # Clerk session path (Bearer + same-origin Origin header through require_auth)
    caplog.clear()
    with mock.patch('services.auth.verify_clerk_token', return_value='user_clerk_test_1'):
        with caplog.at_level(logging.WARNING, logger='routes.hub'):
            r2 = client.post(
                '/hub/client-log',
                json={'key': 'takeoff.list', 'kind': 'http', 'status': 500, 'reason': 'HTTP 500'},
                headers={
                    'Authorization': 'Bearer test-session-token',
                    'Origin': 'http://localhost',
                },
            )
    assert r2.status_code == 204
    msgs2 = [rec.getMessage() for rec in caplog.records if 'hub_client_error' in rec.getMessage()]
    assert len(msgs2) == 1
    assert 'key=takeoff.list' in msgs2[0]


def test_client_log_size_cap_and_json_validation(monkeypatch, caplog):
    app = _make_app(monkeypatch)
    client = app.test_client()
    hdrs = {'X-Agent-Key': OWN_KEY}

    with caplog.at_level(logging.WARNING, logger='routes.hub'):
        # Oversized body (> 2048 bytes) -> 413
        big = json.dumps({'key': 'hub.summary', 'reason': 'x' * 3000})
        r_big = client.post('/hub/client-log', data=big, content_type='application/json', headers=hdrs)
        assert r_big.status_code == 413

        # Malformed JSON -> 400
        r_bad = client.post('/hub/client-log', data='{bad', content_type='application/json', headers=hdrs)
        assert r_bad.status_code == 400

        # Non-object JSON -> 400
        r_arr = client.post('/hub/client-log', data='["a","b"]', content_type='application/json', headers=hdrs)
        assert r_arr.status_code == 400

    assert not [rec for rec in caplog.records if 'hub_client_error' in rec.getMessage()]


def test_client_log_scrubs_pii_secrets_extra_fields_and_newlines(monkeypatch, caplog):
    app = _make_app(monkeypatch)
    client = app.test_client()
    fake_jwt = 'eyJ' + 'hbGciOiJIUzI1NiJ9.' + 'payloadpart12345'
    fake_key = 'sk' + '_live_' + '9876543210abcdef'
    payload = {
        'key': 'alice@example.com',  # invalid key format -> replaced with 'invalid'
        'kind': 'arbitrary_unknown',
        'status': 9999,
        'code': 'bad\ncode',
        'view': 'home?secret=1',
        'reason': (
            f'fail for alice@example.com phone +1 (416) 555-0199 '
            f'url https://app.example/x?token=topsecret999 '
            f'Bearer {fake_jwt} key={fake_key} acct 12345678\r\nINJECTED_LINE'
        ),
        'customer_name': 'Jane Customer',
        'address': '123 Maple Street',
    }

    with caplog.at_level(logging.WARNING, logger='routes.hub'):
        r = client.post('/hub/client-log', json=payload, headers={'X-Agent-Key': OWN_KEY})
    assert r.status_code == 204
    msgs = [rec.getMessage() for rec in caplog.records if 'hub_client_error' in rec.getMessage()]
    assert len(msgs) == 1
    line = msgs[0]
    assert 'key=invalid' in line
    assert 'kind=other' in line
    assert 'status=None' in line
    assert '\r' not in line and '\n' not in line
    for forbidden in (
        'alice@example.com',
        '555-0199',
        'topsecret999',
        fake_jwt,
        fake_key,
        '12345678',
        'Jane Customer',
        '123 Maple Street',
    ):
        assert forbidden not in line, f'Leaked {forbidden!r} into server log: {line!r}'

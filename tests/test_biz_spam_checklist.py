"""Positive and negative controls for GET /api/biz/v1/spam/checklist + vendored JamDash wiring (host 444)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from services.biz.spam_checklist import read_spam_checklist


class _FakeStore:
    def __init__(self, db_dir: Path, tenant: str):
        self.db_dir = db_dir
        self.tenant = tenant


def _sample_slice(tenant: str) -> dict:
    return {
        'schema': 'feed-inbound/1',
        'tenant': tenant,
        'source': 'docs/jambot/client-spam-reduction-checklist.md',
        'as_of': '2026-12-11T21:20:00Z',
        'audit_date': '2026-12-10',
        'measured': True,
        'items': [
            {
                'id': 'A1',
                'section': 'inbound',
                'section_title': 'Less spam coming in',
                'title': 'Every site form has a bot gate',
                'why': 'Honeypot alone discards real leads',
                'how': 'scripts/client-spam-audit.py',
                'who': 'Tenant agent',
                'state': 'in_progress',
                'note': 'Honeypot only — needs Turnstile',
            },
            {
                'id': 'B6',
                'section': 'outbound',
                'section_title': 'Your mail reaching inboxes',
                'title': 'No public email from shared relays',
                'why': 'First touch in spam loses the lead',
                'how': 'public-email-gate-design.md',
                'who': 'Host',
                'state': 'done',
                'note': 'Enforced',
            },
        ],
    }


def test_spam_checklist_reader_positive_and_negative_controls(tmp_path: Path):
    db_td = tmp_path / 'test-dev'
    db_td.mkdir()

    # Missing slice -> honest missing (never fixture data)
    st, payload, err = read_spam_checklist(_FakeStore(db_td, 'test-dev'))
    assert st == 'missing' and payload is None and err

    # Positive control: test-dev reads its own valid slice
    fi = db_td / 'feed-inbound'
    fi.mkdir()
    (fi / 'spam-checklist.json').write_text(json.dumps(_sample_slice('test-dev')), encoding='utf-8')
    st, payload, err = read_spam_checklist(_FakeStore(db_td, 'test-dev'))
    assert st == 'ok' and err is None
    assert payload['tenant'] == 'test-dev'
    assert payload['counts'] == {'total': 2, 'done': 1, 'in_progress': 1, 'todo': 0}

    # Negative control 1: cross-tenant slice planted inside test-dev -> REFUSED
    (fi / 'spam-checklist.json').write_text(json.dumps(_sample_slice('allstate')), encoding='utf-8')
    st_x, payload_x, err_x = read_spam_checklist(_FakeStore(db_td, 'test-dev'))
    assert st_x == 'refused' and payload_x is None and 'mismatch' in (err_x or '')

    # Negative control 2: symlink refused fail-closed (O_NOFOLLOW)
    outside = tmp_path / 'outside-spam.json'
    outside.write_text(json.dumps(_sample_slice('test-dev')), encoding='utf-8')
    (fi / 'spam-checklist.json').unlink()
    (fi / 'spam-checklist.json').symlink_to(outside)
    st_sym, payload_sym, err_sym = read_spam_checklist(_FakeStore(db_td, 'test-dev'))
    assert st_sym == 'refused' and payload_sym is None and err_sym


def test_spam_checklist_http_route_auth_tenant_guard_and_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip('flask_cors')
    from app import create_app
    from routes.biz import biz_bp

    db_dir = tmp_path / 'db'
    db_dir.mkdir()
    monkeypatch.setenv('JAMBOT_TENANT', 'test-dev')
    monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', 'k_spam_ctl_test_0123456789')
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.setenv('ALLOWED_USER_IDS', 'user_owner_testdev')
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)

    created = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    app = created[0] if isinstance(created, tuple) else created
    if biz_bp.name not in app.blueprints:
        app.register_blueprint(biz_bp)
    client = app.test_client()
    hdrs = {'X-Agent-Key': 'k_spam_ctl_test_0123456789'}

    # Unauthenticated -> 401
    assert client.get('/api/biz/v1/spam/checklist').status_code == 401
    # Tenant param refused -> 400
    assert client.get('/api/biz/v1/spam/checklist?tenant=allstate', headers=hdrs).status_code == 400
    assert client.get('/api/biz/v1/spam/checklist', headers={**hdrs, 'X-Tenant': 'allstate'}).status_code == 400
    # Missing slice -> 404
    r404 = client.get('/api/biz/v1/spam/checklist', headers=hdrs)
    assert r404.status_code == 404
    assert r404.get_json()['code'] == 'spam_checklist_not_ready'

    # Positive control: test-dev slice -> 200
    fi = db_dir / 'feed-inbound'
    fi.mkdir()
    (fi / 'spam-checklist.json').write_text(json.dumps(_sample_slice('test-dev')), encoding='utf-8')
    r200 = client.get('/api/biz/v1/spam/checklist', headers=hdrs)
    assert r200.status_code == 200
    body = r200.get_json()
    assert body['tenant'] == 'test-dev'
    assert len(body['items']) == 2

    # Negative control: foreign tenant slice -> 403
    (fi / 'spam-checklist.json').write_text(json.dumps(_sample_slice('allstate')), encoding='utf-8')
    r403 = client.get('/api/biz/v1/spam/checklist', headers=hdrs)
    assert r403.status_code == 403
    assert r403.get_json()['code'] == 'spam_checklist_refused'


def test_vendored_hub_wires_spam_checklist_live_and_drops_fixtures():
    root = Path(__file__).resolve().parents[1]
    api_js = (root / 'hub' / 'assets' / 'js' / 'api.js').read_text(encoding='utf-8')
    assert "'spam.checklist':" in api_js
    assert "${BIZ_BASE}/spam/checklist" in api_js
    assert "ready:'live'" in api_js.split("'spam.checklist':")[1].splitlines()[0]
    assert not (root / 'hub' / 'data').exists()
    vendored = json.loads((root / 'hub' / 'VENDORED.json').read_text(encoding='utf-8'))
    assert vendored['fixtures_dropped'] is True

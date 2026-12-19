"""Controls for GET /api/biz/v1/spam/calls (per-business spam-call slice, read-only)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from services.biz.spam_calls import read_spam_calls


class _FakeStore:
    def __init__(self, db_dir: Path, tenant: str):
        self.db_dir = db_dir
        self.tenant = tenant


def _slice(tenant: str, **over) -> dict:
    d = {
        'schema': 'feed-inbound/1', 'tenant': tenant, 'source': 'recorded-line', 'as_of': '2026-12-19T22:00:00Z',
        'counts': {'total': 10, 'screened': 10, 'kept': 6, 'spam': 2, 'sales': 1, 'skipped_other': 1},
        'recent_spam': [{'started': '2026-12-18T10:00:00Z', 'caller_last4': '2065', 'reason': 'spam', 'recording_s': 12}],
    }
    d.update(over)
    return d


def _put(db: Path, doc) -> None:
    fi = db / 'feed-inbound'
    fi.mkdir(exist_ok=True)
    (fi / 'spam-calls.json').write_text(json.dumps(doc), encoding='utf-8')


def test_reader_controls(tmp_path: Path):
    db = tmp_path / 't'
    db.mkdir()
    st = _FakeStore(db, 'test-dev')
    assert read_spam_calls(st)[0] == 'missing'            # no line / no records -> honest missing

    _put(db, _slice('test-dev'))
    s, p, e = read_spam_calls(st)
    assert s == 'ok' and e is None and p['screened'] is True
    assert p['counts']['spam'] == 2 and p['recent_spam'][0]['caller_last4'] == '2065'

    # calls recorded but NEVER screened -> screened False (hub says "none screened yet")
    _put(db, _slice('test-dev', counts={'total': 56, 'screened': 0, 'kept': 0, 'spam': 0, 'sales': 0, 'skipped_other': 0}, recent_spam=[]))
    s, p, _ = read_spam_calls(st)
    assert s == 'ok' and p['screened'] is False and p['counts']['total'] == 56

    # negative controls: all refused, never returned
    bad = {
        'cross-tenant': _slice('acme'),
        'full number': _slice('test-dev', recent_spam=[{'started': 'x', 'caller_last4': '+14322172065', 'reason': 'spam', 'recording_s': 3}]),
        'five digits': _slice('test-dev', recent_spam=[{'started': 'x', 'caller_last4': '32065', 'reason': 'spam', 'recording_s': 3}]),
        'bad reason': _slice('test-dev', recent_spam=[{'started': 'x', 'caller_last4': '2065', 'reason': 'customer', 'recording_s': 3}]),
        'inconsistent': _slice('test-dev', counts={'total': 1, 'screened': 5, 'kept': 0, 'spam': 0, 'sales': 0, 'skipped_other': 0}),
        'negative count': _slice('test-dev', counts={'total': -1, 'screened': 0, 'kept': 0, 'spam': 0, 'sales': 0, 'skipped_other': 0}),
        'schema': _slice('test-dev', schema='x/9'),
    }
    for name, doc in bad.items():
        _put(db, doc)
        s, p, e = read_spam_calls(st)
        assert s == 'refused' and p is None and e, name

    # symlink refused
    outside = tmp_path / 'outside.json'
    outside.write_text(json.dumps(_slice('test-dev')), encoding='utf-8')
    link = db / 'feed-inbound' / 'spam-calls.json'
    link.unlink()
    link.symlink_to(outside)
    s, p, e = read_spam_calls(st)
    assert s == 'refused' and p is None


def test_http_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip('flask_cors')
    from app import create_app
    from routes.biz import biz_bp

    db_dir = tmp_path / 'db'
    db_dir.mkdir()
    monkeypatch.setenv('JAMBOT_TENANT', 'test-dev')
    monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', 'k_spam_calls_test_0123456789')
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.setenv('ALLOWED_USER_IDS', 'user_owner_testdev')
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)
    created = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    app = created[0] if isinstance(created, tuple) else created
    if biz_bp.name not in app.blueprints:
        app.register_blueprint(biz_bp)
    c = app.test_client()
    h = {'X-Agent-Key': 'k_spam_calls_test_0123456789'}
    u = '/api/biz/v1/spam/calls'

    assert c.get(u).status_code == 401
    assert c.get(u + '?tenant=acme', headers=h).status_code == 400
    r = c.get(u, headers=h)
    assert r.status_code == 404 and r.get_json()['code'] == 'spam_calls_not_ready'
    _put(db_dir, _slice('test-dev'))
    r = c.get(u, headers=h)
    assert r.status_code == 200 and r.get_json()['recent_spam'][0]['caller_last4'] == '2065'
    assert '+1' not in r.get_data(as_text=True)
    _put(db_dir, _slice('acme'))
    r = c.get(u, headers=h)
    assert r.status_code == 403 and r.get_json()['code'] == 'spam_calls_refused'

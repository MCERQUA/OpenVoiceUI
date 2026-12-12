"""Positive & negative isolation tests for GET /api/biz/v1/brand/vision (Step 1, host 494)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from services.biz.brand_vision import read_internal_brand_vision


class _FakeStore:
    def __init__(self, db_dir: Path, tenant: str):
        self.db_dir = db_dir
        self.tenant = tenant


def _sample_slice(tenant: str = 'test-dev', scope: str = 'jambot-internal') -> dict:
    return {
        'schema': 'feed-inbound/1',
        'payload_schema': 'brand-vision/1',
        'tenant': tenant,
        'scope': scope,
        'mode': 'internal',
        'enabled': True,
        'exported_at': '2026-12-12T00:07:05Z',
        'source_doc': 'docs/jambot/jambot-brand-vision-journey.md',
        'source_doc_sha256': 'a' * 64,
        'index_sha256': 'b' * 64,
        'watcher': {'node': 'ext:host:brand-vision', 'state': 'ok', 'why': '29 evidence, 2 sources, 0 unprocessed'},
        'counts': {'evidence': 1, 'sources': 1, 'unprocessed': 0, 'last_evidence': '2026-12-11'},
        'overview': {'one_paragraph_definition': 'Your own computer in the cloud.', 'promises': [], 'top_open_questions': []},
        'story': {'definition_bullets': [], 'audience': [], 'voice_rules': [], 'touchpoints': [], 'journey_stages': []},
        'present_background': {'background': [], 'present': []},
        'questions_tensions': {'open_questions': [], 'contradictions': []},
        'evidence': [{'id': 'E0001', 'date': '2026-12-11', 'tag': 'definition', 'who': 'Mike', 'source': 'S0001', 'quote': 'sample quote', 'verified': True}],
        'sources': [{'id': 'S0001', 'captured': '2026-12-11T23:20:10Z', 'sha256': 'c' * 64, 'processed': True}],
    }


def _make_app_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tenant: str):
    pytest.importorskip('flask_cors')
    from app import create_app
    from routes.biz import biz_bp

    db_dir = tmp_path / tenant / 'db'
    uploads_dir = tmp_path / tenant / 'uploads'
    db_dir.mkdir(parents=True, exist_ok=True)
    uploads_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv('JAMBOT_TENANT', tenant)
    monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', 'k_bv_ctl_test_0123456789')
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.setenv('ALLOWED_USER_IDS', 'user_owner_testdev')
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)

    created = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False, 'BRAND_KIT_UPLOADS_DIR': str(uploads_dir)})
    app = created[0] if isinstance(created, tuple) else created
    if biz_bp.name not in app.blueprints:
        app.register_blueprint(biz_bp)
    return app.test_client(), db_dir, uploads_dir


def _hdrs():
    return {'X-Agent-Key': 'k_bv_ctl_test_0123456789'}


def test_brand_vision_reader_positive_and_negative_controls(tmp_path: Path):
    db_td = tmp_path / 'test-dev'
    db_td.mkdir()

    # Missing slice on test-dev -> honest missing
    st, payload, err = read_internal_brand_vision(_FakeStore(db_td, 'test-dev'))
    assert st == 'missing' and payload is None and err

    # Positive control: test-dev valid slice -> ok
    fi = db_td / 'feed-inbound'
    fi.mkdir()
    (fi / 'brand-vision-internal.json').write_text(json.dumps(_sample_slice('test-dev')), encoding='utf-8')
    st, payload, err = read_internal_brand_vision(_FakeStore(db_td, 'test-dev'))
    assert st == 'ok' and err is None
    assert payload['tenant'] == 'test-dev'
    assert payload['payload_schema'] == 'brand-vision/1'

    # Negative control 1: non-test-dev tenant ALWAYS not_enabled (even with planted valid slice!)
    db_other = tmp_path / 'allstate'
    (db_other / 'feed-inbound').mkdir(parents=True)
    (db_other / 'feed-inbound' / 'brand-vision-internal.json').write_text(json.dumps(_sample_slice('test-dev')), encoding='utf-8')
    st_o1, p_o1, _ = read_internal_brand_vision(_FakeStore(db_other, 'allstate'))
    assert st_o1 == 'not_enabled' and p_o1 is None
    (db_other / 'feed-inbound' / 'brand-vision-internal.json').write_text(json.dumps(_sample_slice('allstate')), encoding='utf-8')
    st_o2, p_o2, _ = read_internal_brand_vision(_FakeStore(db_other, 'allstate'))
    assert st_o2 == 'not_enabled' and p_o2 is None

    # Negative control 2: wrong raw.tenant inside test-dev -> refused
    (fi / 'brand-vision-internal.json').write_text(json.dumps(_sample_slice('other-co')), encoding='utf-8')
    st_x, p_x, err_x = read_internal_brand_vision(_FakeStore(db_td, 'test-dev'))
    assert st_x == 'refused' and p_x is None and 'mismatch' in (err_x or '')

    # Negative control 3: symlink refused fail-closed (O_NOFOLLOW)
    outside = tmp_path / 'outside-bv.json'
    outside.write_text(json.dumps(_sample_slice('test-dev')), encoding='utf-8')
    os.rename(fi / 'brand-vision-internal.json', tmp_path / 'old-bv.json')
    os.symlink(outside, fi / 'brand-vision-internal.json')
    st_sym, p_sym, err_sym = read_internal_brand_vision(_FakeStore(db_td, 'test-dev'))
    assert st_sym == 'refused' and p_sym is None and err_sym


def test_brand_vision_http_route_test_dev_controls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client, db_dir, uploads_dir = _make_app_client(monkeypatch, tmp_path, 'test-dev')

    # Unauthenticated -> 401
    assert client.get('/api/biz/v1/brand/vision').status_code == 401
    # Caller tenant params refused -> 400
    assert client.get('/api/biz/v1/brand/vision?tenant=test-dev', headers=_hdrs()).status_code == 400
    assert client.get('/api/biz/v1/brand/vision?TENANT=test-dev', headers=_hdrs()).status_code == 400
    assert client.get('/api/biz/v1/brand/vision', headers={**_hdrs(), 'X-Tenant': 'test-dev'}).status_code == 400
    # Step 1 is strictly read-only -> POST 405
    assert client.post('/api/biz/v1/brand/vision', headers=_hdrs(), json={}).status_code == 405

    # Planted in uploads/ MUST be ignored -> 404 not_ready
    (uploads_dir / 'brand-vision-internal.json').write_text(json.dumps(_sample_slice('test-dev')), encoding='utf-8')
    r404 = client.get('/api/biz/v1/brand/vision', headers=_hdrs())
    assert r404.status_code == 404
    assert r404.get_json()['code'] == 'brand_vision_not_ready'

    # Positive control: valid slice in db/feed-inbound -> 200
    fi = db_dir / 'feed-inbound'
    fi.mkdir(parents=True, exist_ok=True)
    (fi / 'brand-vision-internal.json').write_text(json.dumps(_sample_slice('test-dev')), encoding='utf-8')
    r200 = client.get('/api/biz/v1/brand/vision', headers=_hdrs())
    assert r200.status_code == 200
    body = r200.get_json()
    assert body['tenant'] == 'test-dev'
    assert body['payload_schema'] == 'brand-vision/1'
    assert body['counts']['evidence'] == 1

    # Negative control: mismatched raw.tenant -> 403 refused
    (fi / 'brand-vision-internal.json').write_text(json.dumps(_sample_slice('allstate')), encoding='utf-8')
    r403 = client.get('/api/biz/v1/brand/vision', headers=_hdrs())
    assert r403.status_code == 403
    assert r403.get_json()['code'] == 'brand_vision_refused'


def test_brand_vision_http_route_non_test_dev_tenant_refused_403(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client, db_dir, _ = _make_app_client(monkeypatch, tmp_path, 'allstate')
    # No slice -> 403 brand_vision_not_enabled
    r1 = client.get('/api/biz/v1/brand/vision', headers=_hdrs())
    assert r1.status_code == 403
    assert r1.get_json()['code'] == 'brand_vision_not_enabled'

    # Even with a slice planted in allstate's db/feed-inbound -> STILL 403
    fi = db_dir / 'feed-inbound'
    fi.mkdir(parents=True, exist_ok=True)
    (fi / 'brand-vision-internal.json').write_text(json.dumps(_sample_slice('test-dev')), encoding='utf-8')
    r2 = client.get('/api/biz/v1/brand/vision', headers=_hdrs())
    assert r2.status_code == 403
    assert r2.get_json()['code'] == 'brand_vision_not_enabled'

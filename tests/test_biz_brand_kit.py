"""Tests for GET /api/biz/v1/brand-kit (services/biz/brand_kit.py, host ruling 763 PR 2).

Covers:
  - Read-only enforcement (POST/PUT/PATCH/DELETE -> 405)
  - Auth enforcement (unauthenticated -> 401, wrong agent key -> 403, owner/agent -> 200)
  - Server-side JAMBOT_TENANT only; rejection of any tenant param (query, case-insensitive query,
    X-Tenant, X-Jambot-Tenant, JSON body) -> 400 tenant_param_refused
  - Classification by type in common backend: logos, colors/palette, docs, other, completeness, checklist
  - Negative control (a): Tenant A can NEVER list Tenant B's files via tenant param OR symlinks /
    path traversal (file symlink, dir symlink, brand-kit.json symlink, .., null bytes)
  - Negative control (b): Empty uploads/ AND missing uploads/ return HTTP 200 with clean
    "nothing yet" state (connected=True, empty=True, empty arrays), NOT 404/500
  - Per-tenant metering to .api-usage.jsonl (ok + denied rows, contract fields, zero secrets/PII)
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

B = '/api/biz/v1'
KEY_A = 'brand-kit-test-agent-key-alpha-0001'
KEY_B = 'brand-kit-test-agent-key-bravo-0002'
OWNER = 'user_owner_test'


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if user else None)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: user)


def _make_client(uploads_dir: Path, usage_log: Path | None = None):
    from app import create_app
    from routes.biz import biz_bp
    cfg = {
        'TESTING': True,
        'RATELIMIT_ENABLED': False,
        'BRAND_KIT_UPLOADS_DIR': str(uploads_dir),
    }
    if usage_log is not None:
        cfg['BRAND_KIT_USAGE_LOG'] = str(usage_log)
    app, _ = create_app(config_override=cfg)
    app.register_blueprint(biz_bp)
    return app, app.test_client()


@pytest.fixture()
def tenant_dirs(tmp_path, monkeypatch):
    a_db = tmp_path / 'tenant-a' / 'db'
    a_up = tmp_path / 'tenant-a' / 'uploads'
    b_db = tmp_path / 'tenant-b' / 'db'
    b_up = tmp_path / 'tenant-b' / 'uploads'
    a_db.mkdir(parents=True)
    a_up.mkdir(parents=True)
    b_db.mkdir(parents=True)
    b_up.mkdir(parents=True)

    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', KEY_A)
    monkeypatch.setenv('JAMBOT_TENANT', 'test-dev')
    monkeypatch.setenv('BIZ_DB_DIR', str(a_db))
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    _as(monkeypatch, OWNER)
    return {'a_db': a_db, 'a_up': a_up, 'b_db': b_db, 'b_up': b_up}


def test_empty_uploads_returns_200_clean_nothing_yet_state(tenant_dirs):
    """Negative control (b): empty uploads/ returns 200 with connected=True, empty=True."""
    app, client = _make_client(tenant_dirs['a_up'])
    r = client.get(f'{B}/brand-kit')
    assert r.status_code == 200
    body = r.get_json()
    assert body['tenant'] == 'test-dev'
    assert body['connected'] is True
    assert body['empty'] is True
    assert 'nothing uploaded yet' in (body['empty_message'] or '').lower()
    assert body['logos'] == []
    assert body['colors'] == []
    assert body['palette'] == []
    assert body['docs'] == []
    assert body['other'] == []
    assert body['completeness'] == 0
    assert body['summary']['total_assets'] == 0


def test_missing_uploads_dir_returns_200_clean_nothing_yet_state(tmp_path, tenant_dirs):
    """Negative control (b): missing uploads/ directory still returns 200 clean empty state."""
    missing_dir = tmp_path / 'does-not-exist-yet' / 'uploads'
    assert not missing_dir.exists()
    app, client = _make_client(missing_dir)
    r = client.get(f'{B}/brand-kit')
    assert r.status_code == 200
    body = r.get_json()
    assert body['connected'] is True
    assert body['empty'] is True
    assert body['logos'] == []
    assert body['colors'] == []
    assert body['docs'] == []
    assert body['other'] == []


def test_classifies_logos_colors_docs_and_other_in_backend(tenant_dirs):
    up = tenant_dirs['a_up']
    (up / 'logos').mkdir()
    (up / 'logos' / 'primary-mark.svg').write_text('<svg/>', encoding='utf-8')
    (up / 'company_logo_dark__ab12cd34.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    (up / 'brand-guidelines.pdf').write_bytes(b'%PDF-1.4\n')
    (up / 'tone-of-voice.md').write_text('# Voice\nFriendly.\n', encoding='utf-8')
    (up / 'job-site-photo.jpg').write_bytes(b'\xff\xd8\xff\xe0')
    (up / 'brand-kit.json').write_text(json.dumps({
        'colors': [
            {'name': 'Navy', 'hex': '#0F2A43', 'role': 'primary', 'usage': 'Headers'},
            {'name': 'Amber', 'hex': '#F59E0B', 'role': 'accent', 'usage': 'Buttons'},
            {'name': 'Invalid', 'hex': 'not-a-color'},
        ],
        'fonts': [{'role': 'Display', 'name': 'Inter', 'stack': 'Inter, sans-serif', 'weight': 700}],
        'voice': {'traits': ['Clear', 'Direct'], 'like': 'Helpful', 'avoid': 'Jargon'},
    }), encoding='utf-8')
    # Hidden/secret files must NEVER appear
    (up / '.booking-secrets').write_text('secret', encoding='utf-8')
    (up / '.metered-spend.jsonl').write_text('{}\n', encoding='utf-8')
    (up / 'booking-config.json').write_text('{}', encoding='utf-8')
    (up / 'my_api_key.txt').write_text('nope', encoding='utf-8')

    app, client = _make_client(up)
    r = client.get(f'{B}/brand-kit')
    assert r.status_code == 200
    body = r.get_json()

    assert body['connected'] is True
    assert body['empty'] is False
    assert body['empty_message'] is None
    assert body['completeness'] == 100

    logo_paths = {x['path'] for x in body['logos']}
    assert logo_paths == {'logos/primary-mark.svg', 'company_logo_dark__ab12cd34.png'}
    assert all(x['formats'] for x in body['logos'])

    assert len(body['colors']) == 2
    assert body['colors'] == body['palette']
    assert {c['hex'] for c in body['colors']} == {'#0F2A43', '#F59E0B'}

    doc_paths = {x['path'] for x in body['docs']}
    assert doc_paths == {'brand-guidelines.pdf', 'tone-of-voice.md'}

    other_paths = {x['path'] for x in body['other']}
    assert other_paths == {'job-site-photo.jpg'}

    all_paths = logo_paths | doc_paths | other_paths
    for forbidden in ('.booking-secrets', '.metered-spend.jsonl', 'booking-config.json', 'my_api_key.txt', 'brand-kit.json'):
        assert forbidden not in all_paths


@pytest.mark.parametrize('kwargs', [
    {'query_string': {'tenant': 'tenant-b'}},
    {'query_string': {'tenant': 'test-dev'}},
    {'query_string': {'TENANT': 'tenant-b'}},
    {'headers': {'X-Tenant': 'tenant-b'}},
    {'headers': {'X-Jambot-Tenant': 'tenant-b'}},
    {'json': {'tenant': 'tenant-b'}},
])
def test_rejects_any_tenant_parameter(tenant_dirs, kwargs):
    """Negative control (a1): any caller-supplied tenant param is rejected with 400."""
    app, client = _make_client(tenant_dirs['a_up'])
    r = client.get(f'{B}/brand-kit', **kwargs)
    assert r.status_code == 400
    assert r.get_json()['code'] == 'tenant_param_refused'


def test_tenant_a_cannot_list_tenant_b_files_via_symlink_or_traversal(tenant_dirs):
    """Negative control (a2): symlinks escaping uploads/ into tenant-b are blocked by realpath guard."""
    a_up = tenant_dirs['a_up']
    b_up = tenant_dirs['b_up']

    # Seed Tenant B with sensitive assets
    (b_up / 'tenant-b-secret-logo.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    (b_up / 'tenant-b-guide.pdf').write_bytes(b'%PDF-1.4\n')
    (b_up / 'brand-kit.json').write_text(json.dumps({'colors': [{'name': 'TenantB', 'hex': '#112233'}]}), encoding='utf-8')

    # Seed Tenant A with one legitimate file + escaping symlinks to Tenant B
    (a_up / 'alpha-logo.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    os.symlink(str(b_up / 'tenant-b-secret-logo.png'), str(a_up / 'escaped-logo.png'))
    os.symlink(str(b_up), str(a_up / 'escaped-dir'))
    os.symlink(str(b_up / 'brand-kit.json'), str(a_up / 'brand-kit.json'))

    app, client = _make_client(a_up)
    r = client.get(f'{B}/brand-kit')
    assert r.status_code == 200
    body = r.get_json()

    all_names = [x['filename'] for x in body['logos'] + body['docs'] + body['other']]
    all_paths = [x['path'] for x in body['logos'] + body['docs'] + body['other']]
    assert 'alpha-logo.png' in all_names
    assert 'escaped-logo.png' not in all_names
    assert 'tenant-b-secret-logo.png' not in all_names
    assert 'tenant-b-guide.pdf' not in all_names
    assert not any('tenant-b' in p or 'escaped' in p for p in all_paths)
    # Symlinked brand-kit.json from Tenant B must NOT leak Tenant B's colors
    assert body['colors'] == []

    # Direct unit test of _is_within_root for '..' and null byte
    from services.biz.brand_kit import _is_within_root
    root_real = os.path.realpath(str(a_up))
    assert _is_within_root(root_real, os.path.join(root_real, '../tenant-b/uploads/tenant-b-secret-logo.png'))[0] is False
    assert _is_within_root(root_real, os.path.join(root_real, 'alpha-logo.png\x00.txt'))[0] is False


def test_read_only_methods_refused_and_auth_enforced(tenant_dirs, monkeypatch):
    app, client = _make_client(tenant_dirs['a_up'])
    for method in ('post', 'put', 'patch', 'delete'):
        r = getattr(client, method)(f'{B}/brand-kit', json={})
        assert r.status_code in (404, 405)

    # Agent key works
    _as(monkeypatch, None)
    assert client.get(f'{B}/brand-kit').status_code == 401
    assert client.get(f'{B}/brand-kit', headers={'X-Agent-Key': KEY_B}).status_code == 403
    assert client.get(f'{B}/brand-kit', headers={'X-Agent-Key': KEY_A}).status_code == 200


def test_missing_server_tenant_fails_closed(tenant_dirs, monkeypatch):
    monkeypatch.delenv('JAMBOT_TENANT', raising=False)
    app, client = _make_client(tenant_dirs['a_up'])
    r = client.get(f'{B}/brand-kit')
    assert r.status_code == 503
    assert r.get_json()['code'] in ('biz_tenant_unset', 'tenant_unconfigured')


def test_per_tenant_metering_records_ok_and_denied_calls(tenant_dirs):
    up = tenant_dirs['a_up']
    usage_log = up / '.api-usage.jsonl'
    app, client = _make_client(up)

    # 1. OK call
    r1 = client.get(f'{B}/brand-kit')
    assert r1.status_code == 200
    # 2. Denied call (tenant param)
    r2 = client.get(f'{B}/brand-kit?tenant=other')
    assert r2.status_code == 400

    assert usage_log.exists()
    rows = [json.loads(line) for line in usage_log.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(rows) == 2

    ok_row, denied_row = rows[0], rows[1]
    assert ok_row['api'] == 'brand-kit'
    assert ok_row['tool'] == 'GET /api/biz/v1/brand-kit'
    assert ok_row['tenant'] == 'test-dev'
    assert ok_row['units'] == 1
    assert ok_row['unit'] == 'call'
    assert ok_row['cost_est_usd'] is None
    assert ok_row['outcome'] == 'ok'
    assert ok_row['rc'] == 200
    assert isinstance(ok_row['dur_ms'], int) and ok_row['dur_ms'] >= 0

    assert denied_row['outcome'] == 'denied'
    assert denied_row['rc'] == 400
    assert denied_row['tenant'] == 'test-dev'
    # Never leaks keys or secrets into the usage log
    raw_text = usage_log.read_text(encoding='utf-8')
    assert KEY_A not in raw_text
    assert 'owner@example.invalid' not in raw_text


def test_hides_raw_hashes_skips_internal_backups_and_prefers_human_names(tenant_dirs):
    """Raw 32-hex/UUID uploads get clean human labels, .original backups are skipped, and human names sort first."""
    up = tenant_dirs['a_up']
    # Raw hash video, UUID photo & raw camera timestamp (would sort first alphabetically before our fix)
    (up / '02aeee6fdd80436a8fe827116f014879__f57b501f.mov').write_bytes(b'\x00\x00\x00\x18ftypqt  ')
    (up / '0969a7e4-87ab-4f9f-bab6-096b3b9d3645__be632ed5.jpg').write_bytes(b'\xff\xd8\xff\xe0')
    (up / '20191125T081132__a6cf45ca.jpeg').write_bytes(b'\xff\xd8\xff\xe0')
    # Internal backup files must be skipped completely
    (up / '0969a7e4-87ab-4f9f-bab6-096b3b9d3645__4708eb20.heic.original').write_bytes(b'orig')
    (up / 'hero-banner.png.bak').write_bytes(b'bak')
    # Hash-named photo with valid same-tenant sidecar gets sidecar title & has_human_name=True
    (up / '11223344556677889900aabbccddeeff.jpg').write_bytes(b'\xff\xd8\xff\xe0')
    (up / '.11223344556677889900aabbccddeeff.jpg.social.json').write_text(
        json.dumps({'tenant': 'test-dev', 'title': 'Spring Crew Feature Photo'}),
        encoding='utf-8',
    )
    # Hash-named photo with foreign-tenant sidecar MUST refuse foreign metadata
    (up / 'ffeeddccbbaa00998877665544332211.jpg').write_bytes(b'\xff\xd8\xff\xe0')
    (up / '.ffeeddccbbaa00998877665544332211.jpg.social.json').write_text(
        json.dumps({'tenant': 'other-tenant', 'title': 'Foreign Secret Campaign'}),
        encoding='utf-8',
    )
    # Regular human-named asset (sorts after hex alphabetically, must sort BEFORE unnamed hashes)
    (up / 'service-van-wrap__a1b2c3d4.jpg').write_bytes(b'\xff\xd8\xff\xe0')

    app, client = _make_client(up)
    r = client.get(f'{B}/brand-kit')
    assert r.status_code == 200
    body = r.get_json()

    other = body['other']
    filenames = [x['filename'] for x in other]
    assert '0969a7e4-87ab-4f9f-bab6-096b3b9d3645__4708eb20.heic.original' not in filenames
    assert 'hero-banner.png.bak' not in filenames
    assert len(other) == 6

    # Human-named assets (sidecar title + human filename) appear FIRST
    assert [x['has_human_name'] for x in other] == [True, True, False, False, False, False]
    by_file = {x['filename']: x for x in other}
    assert by_file['11223344556677889900aabbccddeeff.jpg']['name'] == 'Spring Crew Feature Photo'
    assert by_file['service-van-wrap__a1b2c3d4.jpg']['name'] == 'service van wrap'

    # Foreign-tenant sidecar title must NOT appear
    foreign_item = by_file['ffeeddccbbaa00998877665544332211.jpg']
    assert foreign_item['has_human_name'] is False
    assert 'Foreign Secret' not in foreign_item['name']
    assert foreign_item['name'].startswith('Uploaded photo')

    # Raw 32-hex and UUID filenames never leak into display name
    raw_vid = by_file['02aeee6fdd80436a8fe827116f014879__f57b501f.mov']
    assert raw_vid['name'].startswith('Uploaded video')
    assert '02aeee6f' not in raw_vid['name']

    raw_img = by_file['0969a7e4-87ab-4f9f-bab6-096b3b9d3645__be632ed5.jpg']
    assert raw_img['name'].startswith('Uploaded photo')
    assert '0969a7e4' not in raw_img['name']

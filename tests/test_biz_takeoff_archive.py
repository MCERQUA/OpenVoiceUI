"""Tests for GET /api/biz/v1/takeoff/archive and additive source_ref on POST /api/biz/v1/takeoff/jobs."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


def _make_app(monkeypatch, tmp_path: Path, *, tenant: str = 'tenant-a'):
    import routes.biz as biz_mod
    from app import create_app

    db_dir = tmp_path / 'db'
    takeoff_dir = db_dir / 'takeoff'
    ws_dir = tmp_path / 'workspace'
    canvas_dir = tmp_path / 'canvas-pages'
    db_dir.mkdir(parents=True, exist_ok=True)
    takeoff_dir.mkdir(parents=True, exist_ok=True)
    ws_dir.mkdir(parents=True, exist_ok=True)
    canvas_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))
    monkeypatch.setenv('JAMBOT_TENANT', tenant)
    monkeypatch.setenv('AGENT_API_KEY', 'test-agent-key-archive')
    monkeypatch.delenv('CLERK_PUBLISHABLE_KEY', raising=False)
    monkeypatch.delenv('VITE_CLERK_PUBLISHABLE_KEY', raising=False)
    monkeypatch.setattr(biz_mod, '_STORE', None, raising=False)

    app, _ = create_app(config_override={
        'TESTING': True,
        'RATELIMIT_ENABLED': False,
        'BIZ_DB_DIR': str(db_dir),
        'TAKEOFF_QUOTING_WORKSPACE': str(ws_dir),
        'TAKEOFF_CANVAS_PAGES_DIR': str(canvas_dir),
    })
    if biz_mod.biz_bp.name not in app.blueprints:
        app.register_blueprint(biz_mod.biz_bp)
    return app, takeoff_dir, ws_dir, canvas_dir


def test_archive_exact_counts_three_sources_and_full_chain(monkeypatch, tmp_path):
    app, takeoff_dir, ws_dir, canvas_dir = _make_app(monkeypatch, tmp_path)

    # 1. New-system takeoffs (2 jobs, 1 complete with verified marks + linked issued quote)
    (takeoff_dir / 'index.json').write_text(json.dumps({
        'schema_version': 'jamdash_takeoff_index_v1',
        'tenant': 'tenant-a',
        'generated_at': '2026-12-15T10:00:00Z',
        'lane_paused': False,
        'is_sample_fixture': False,
        'jobs': [
            {
                'job': 'barn-complete-20261215',
                'title': 'Maple Road Pole Barn',
                'tenant': 'tenant-a',
                'status': 'done',
                'rev': 'rev-a',
                'measured': {'items_measured': 4, 'total_sqft': 4800},
                'trust_summary': {'verified': 4, 'needs_review': 0, 'total': 4},
                'updated': '2026-12-15T09:00:00Z',
            },
            {
                'job': 'garage-draft-20261214',
                'title': 'Oak St Garage',
                'tenant': 'tenant-a',
                'status': 'needs_review',
                'rev': 'rev-a',
                'measured': {'items_measured': 2, 'total_sqft': 1200},
                'trust_summary': {'verified': 0, 'needs_review': 2, 'total': 2},
                'updated': '2026-12-14T15:00:00Z',
            },
        ],
    }), encoding='utf-8')

    # 2. Old-format business/jobs.json + quoting/ engine (3 jobs: 1 linked w/ issued quote, 1 unlinked w/ issued quote, 1 unissued)
    (ws_dir / 'quoting').mkdir()
    (ws_dir / 'quoting' / 'ratecard.json').write_text(json.dumps({'currency': 'USD'}), encoding='utf-8')
    (ws_dir / 'business').mkdir()
    (ws_dir / 'business' / 'jobs.json').write_text(json.dumps({
        'jobs': [
            {
                'id': 'job-001',
                'takeoff_job_id': 'barn-complete-20261215',
                'customer': {'name': 'Acme Builders'},
                'project': {'name': 'Maple Road Pole Barn', 'address': '100 Maple Rd'},
                'stage': 'preliminary_sent',
                'updated_at': '2026-12-15T09:30:00Z',
                'sections': [{'name': 'Roof Deck', 'area_sqft': 2400, 'product': 'closed_cell'}],
                'quotes': [{
                    'no': 'Q1',
                    'issued_at': '2026-12-15T09:30:00Z',
                    'subtotal': 4692.0,
                    'adders_total': 250.0,
                    'total': 4942.0,
                    'lines': [{'name': 'Roof Deck', 'product': 'closed_cell', 'quantity': 2400, 'unit': 'bf', 'rate': 1.955, 'amount': 4692.0}],
                    'adders': [{'label': 'Mobilization', 'amount': 250.0}],
                }],
            },
            {
                'id': 'job-002',
                'customer': 'River Farms',
                'project': 'Old Quonset Hut',
                'stage': 'quoting',
                'updated_at': '2026-12-10T12:00:00Z',
                'notes': 'Legacy manual measurement on paper',
                'sections': [{'name': 'Walls', 'area_sqft': 1800}],
                'quotes': [],
            },
            {
                'id': 'job-003',
                'customer': 'Cedar Homes',
                'project': 'Attic Retrofit',
                'stage': 'accepted',
                'updated_at': '2026-12-08T08:00:00Z',
                'quotes': [{'no': 'Q2', 'issued_at': '2026-12-08T08:00:00Z', 'total': 3200.0, 'lines': []}],
            },
        ],
    }), encoding='utf-8')

    # 3. Old-format standalone canvas-pages/*takeoff*.html (2 real + excluded viewer/backup/non-takeoff/dotfile/symlink)
    (canvas_dir / 'takeoff-oak-creek-rev-b.html').write_text(
        '<!doctype html><html><head><title>Oak Creek Takeoff Rev B</title>'
        '<meta name="description" content="Legacy standalone spray foam takeoff"></head><body></body></html>',
        encoding='utf-8',
    )
    (canvas_dir / 'north-shed-takeoff-20260115.html').write_text(
        '<!doctype html><html><body><h1>North Shed Takeoff</h1></body></html>',
        encoding='utf-8',
    )
    (canvas_dir / 'takeoff-viewer.html').write_text('<html><title>Viewer Loop</title></html>', encoding='utf-8')
    (canvas_dir / 'takeoff-oak-creek.prev-20261214-served.html').write_text('<html><title>Backup</title></html>', encoding='utf-8')
    (canvas_dir / 'other-dashboard.html').write_text('<html><title>Not a takeoff</title></html>', encoding='utf-8')
    (canvas_dir / '.hidden-takeoff.html').write_text('<html><title>Hidden</title></html>', encoding='utf-8')
    outside = tmp_path / 'outside-takeoff.html'
    outside.write_text('<html><title>Escaped</title></html>', encoding='utf-8')
    os.symlink(outside, canvas_dir / 'symlink-takeoff.html')

    client = app.test_client()
    r = client.get('/api/biz/v1/takeoff/archive')
    assert r.status_code == 200, r.get_data(as_text=True)
    d = r.get_json()

    assert d['schema_version'] == 'jamdash_takeoff_archive_v1'
    assert d['tenant'] == 'tenant-a'
    assert d['counts'] == {'new_system': 2, 'business_jobs': 3, 'canvas_takeoffs': 2, 'total': 7}
    assert d['sources']['business_jobs']['has_quote_engine'] is True

    # Full chain verification on complete job vs incomplete job
    by_job = {j['job']: j for j in d['new_system_takeoffs']}
    assert by_job['barn-complete-20261215']['chain']['complete'] is True
    assert by_job['barn-complete-20261215']['chain']['engine_record'] is True
    assert by_job['barn-complete-20261215']['linked_business_job_id'] == 'job-001'
    assert by_job['barn-complete-20261215']['viewer_url'] == '/takeoff/?job=barn-complete-20261215'
    assert by_job['garage-draft-20261214']['chain']['complete'] is False
    # Zero prices leaked inside new_system_takeoffs
    assert 'total' not in by_job['barn-complete-20261215']
    assert 'price' not in json.dumps(d['new_system_takeoffs']).lower()

    # Dollar figures verbatim from engine only; unissued job stays null
    by_biz = {j['id']: j for j in d['business_jobs']}
    assert by_biz['job-001']['latest_quote']['total'] == 4942.0
    assert by_biz['job-001']['latest_quote']['currency'] == 'USD'
    assert by_biz['job-002']['latest_quote'] is None
    assert by_biz['job-003']['latest_quote']['total'] == 3200.0

    # Canvas takeoffs: only the 2 safe regular *takeoff*.html files (takeoff-viewer.html and *.prev-*-served.html excluded)
    by_cv = {c['id']: c for c in d['canvas_takeoffs']}
    assert set(by_cv.keys()) == {'takeoff-oak-creek-rev-b', 'north-shed-takeoff-20260115'}
    assert by_cv['takeoff-oak-creek-rev-b']['title'] == 'Oak Creek Takeoff Rev B'
    assert by_cv['takeoff-oak-creek-rev-b']['summary'] == 'Legacy standalone spray foam takeoff'
    assert by_cv['takeoff-oak-creek-rev-b']['open_url'] == '/pages/takeoff-oak-creek-rev-b.html'
    assert by_cv['north-shed-takeoff-20260115']['title'] == 'North Shed Takeoff'
    assert by_cv['north-shed-takeoff-20260115']['open_url'] == '/pages/north-shed-takeoff-20260115.html'


def test_archive_verified_marks_requires_human_verified_true_verdict(monkeypatch, tmp_path):
    """Negative + positive controls: marks.jsonl with not_true/flagged/superseded/agent rows gives verified_marks=False."""
    app, takeoff_dir, _, _ = _make_app(monkeypatch, tmp_path)
    (takeoff_dir / 'index.json').write_text(json.dumps({
        'schema_version': 'jamdash_takeoff_index_v1',
        'tenant': 'tenant-a',
        'generated_at': '2026-12-15T10:00:00Z',
        'lane_paused': False,
        'is_sample_fixture': False,
        'jobs': [
            {
                'job': 'job-not-true-only',
                'title': 'Rejected Marks Only',
                'tenant': 'tenant-a',
                'status': 'needs_review',
                'rev': 'rev-a',
                'measured': {'items_measured': 2, 'total_sqft': 1200},
                'trust_summary': {'verified': 0, 'needs_review': 2, 'total': 2},
                'test_data': False,
            },
            {
                'job': 'job-superseded',
                'title': 'Superseded Mark',
                'tenant': 'tenant-a',
                'status': 'needs_review',
                'rev': 'rev-a',
                'measured': {'items_measured': 2, 'total_sqft': 1200},
                'trust_summary': {'verified': 0, 'needs_review': 2, 'total': 2},
                'test_data': False,
            },
            {
                'job': 'job-agent-only',
                'title': 'Agent Mark Refused',
                'tenant': 'tenant-a',
                'status': 'needs_review',
                'rev': 'rev-a',
                'measured': {'items_measured': 2, 'total_sqft': 1200},
                'trust_summary': {'verified': 0, 'needs_review': 2, 'total': 2},
                'test_data': False,
            },
            {
                'job': 'job-human-verified',
                'title': 'Human Verified Mark',
                'tenant': 'tenant-a',
                'status': 'done',
                'rev': 'rev-a',
                'measured': {'items_measured': 2, 'total_sqft': 1200},
                'trust_summary': {'verified': 0, 'needs_review': 1, 'total': 2},
                'test_data': False,
            },
        ],
    }), encoding='utf-8')

    def _write_marks(jid: str, rows: list[dict]):
        jd = takeoff_dir / 'jobs' / jid
        jd.mkdir(parents=True, exist_ok=True)
        (jd / 'marks.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

    # Negative control 1: not_true + flagged rows only -> False
    _write_marks('job-not-true-only', [
        {'tenant': 'tenant-a', 'job_id': 'job-not-true-only', 'item_id': 'w1', 'node_id': 'n1', 'aspect_group': 'qty', 'user_verdict': 'not_true', 'author': 'user_owner1', 'via': 'touch'},
        {'tenant': 'tenant-a', 'job_id': 'job-not-true-only', 'item_id': 'w2', 'node_id': 'n2', 'aspect_group': 'qty', 'user_verdict': 'flagged', 'author': 'user_owner1', 'via': 'touch'},
    ])
    # Negative control 2: verified row later superseded by not_true on same aspect -> False
    _write_marks('job-superseded', [
        {'tenant': 'tenant-a', 'job_id': 'job-superseded', 'item_id': 'w1', 'node_id': 'n1', 'aspect_group': 'qty', 'user_verdict': 'verified', 'author': 'user_owner1', 'via': 'touch'},
        {'tenant': 'tenant-a', 'job_id': 'job-superseded', 'item_id': 'w1', 'node_id': 'n1', 'aspect_group': 'qty', 'user_verdict': 'not_true', 'author': 'user_owner1', 'via': 'touch'},
    ])
    # Negative control 3: agent-authored verified row -> False
    _write_marks('job-agent-only', [
        {'tenant': 'tenant-a', 'job_id': 'job-agent-only', 'item_id': 'w1', 'node_id': 'n1', 'aspect_group': 'qty', 'user_verdict': 'verified', 'author': 'agent:bot', 'via': 'agent'},
    ])
    # Positive control: human-stamped verified row -> True
    _write_marks('job-human-verified', [
        {'tenant': 'tenant-a', 'job_id': 'job-human-verified', 'item_id': 'w1', 'node_id': 'n1', 'aspect_group': 'qty', 'user_verdict': 'verified', 'author': 'user_owner1', 'via': 'touch'},
    ])

    client = app.test_client()
    r = client.get('/api/biz/v1/takeoff/archive')
    assert r.status_code == 200
    by_job = {j['job']: j for j in r.get_json()['new_system_takeoffs']}
    assert by_job['job-not-true-only']['chain']['verified_marks'] is False
    assert by_job['job-superseded']['chain']['verified_marks'] is False
    assert by_job['job-agent-only']['chain']['verified_marks'] is False
    assert by_job['job-human-verified']['chain']['verified_marks'] is True


def test_archive_canvas_open_url_resolves_through_canvas_blueprint(monkeypatch, tmp_path):
    """Positive + negative control: archive canvas open_url resolves 200 via /pages/<file>; missing is 404."""
    import routes.canvas as canvas_mod

    app, _, _, canvas_dir = _make_app(monkeypatch, tmp_path)
    monkeypatch.setattr(canvas_mod, 'CANVAS_PAGES_DIR', canvas_dir, raising=False)
    monkeypatch.setattr(canvas_mod, 'CANVAS_REQUIRE_AUTH', False, raising=False)
    if canvas_mod.canvas_bp.name not in app.blueprints:
        app.register_blueprint(canvas_mod.canvas_bp)

    (canvas_dir / 'takeoff-redesign-v4.html').write_text(
        '<!doctype html><html><head><title>Redesign V4 Takeoff</title></head><body><h1>Redesign V4</h1></body></html>',
        encoding='utf-8',
    )

    client = app.test_client()
    r = client.get('/api/biz/v1/takeoff/archive')
    assert r.status_code == 200
    cv_rows = r.get_json()['canvas_takeoffs']
    assert len(cv_rows) == 1
    open_url = cv_rows[0]['open_url']
    assert open_url == '/pages/takeoff-redesign-v4.html'

    # Positive control: real canvas blueprint serves 200 for the archive row's open_url
    rp = client.get(open_url)
    assert rp.status_code == 200, rp.get_data(as_text=True)[:200]
    assert b'Redesign V4' in rp.get_data()

    # Negative control: missing canvas page returns 404
    rm = client.get('/pages/missing-takeoff-record.html')
    assert rm.status_code == 404


def test_archive_empty_tenant_and_no_engine_hides_prices(monkeypatch, tmp_path):
    app, _, ws_dir, _ = _make_app(monkeypatch, tmp_path, tenant='tenant-empty')
    client = app.test_client()

    # Truly empty tenant -> honest zeros, nothing invented
    r = client.get('/api/biz/v1/takeoff/archive')
    assert r.status_code == 200
    d = r.get_json()
    assert d['counts'] == {'new_system': 0, 'business_jobs': 0, 'canvas_takeoffs': 0, 'total': 0}

    # Tenant with jobs.json but NO quoting/ engine directory -> jobs listed, latest_quote MUST be None
    (ws_dir / 'business').mkdir()
    (ws_dir / 'business' / 'jobs.json').write_text(json.dumps({
        'jobs': [{
            'id': 'legacy-1',
            'customer': 'No Engine Co',
            'quotes': [{'no': 'Q1', 'total': 9999.0}],
        }],
    }), encoding='utf-8')
    r2 = client.get('/api/biz/v1/takeoff/archive')
    assert r2.status_code == 200
    d2 = r2.get_json()
    assert d2['counts']['business_jobs'] == 1
    assert d2['sources']['business_jobs']['has_quote_engine'] is False
    assert d2['business_jobs'][0]['latest_quote'] is None


def test_archive_refuses_tenant_param(monkeypatch, tmp_path):
    app, _, _, _ = _make_app(monkeypatch, tmp_path)
    client = app.test_client()
    r = client.get('/api/biz/v1/takeoff/archive?tenant=other-tenant')
    assert r.status_code == 400


def test_create_draft_with_source_ref_additive_and_validated(monkeypatch, tmp_path):
    app, takeoff_dir, ws_dir, canvas_dir = _make_app(monkeypatch, tmp_path)
    # Seed original old-format records to prove they are NEVER mutated
    (ws_dir / 'business').mkdir()
    orig_jobs_text = json.dumps({'jobs': [{'id': 'legacy-42', 'customer': 'Valley Barn'}]})
    (ws_dir / 'business' / 'jobs.json').write_text(orig_jobs_text, encoding='utf-8')
    (canvas_dir / 'takeoff-valley.html').write_text('<html><title>Valley Takeoff</title></html>', encoding='utf-8')

    client = app.test_client()
    # Positive control: valid business_job source_ref
    r = client.post('/api/biz/v1/takeoff/jobs', json={
        'title': 'Valley Barn (New Takeoff)',
        'source_ref': {
            'kind': 'business_job',
            'id': 'legacy-42',
            'title': 'Valley Barn',
        },
    })
    assert r.status_code == 201, r.get_data(as_text=True)
    pub = r.get_json()
    assert pub['source_ref'] == {'kind': 'business_job', 'id': 'legacy-42', 'title': 'Valley Barn'}
    # Original jobs.json untouched
    assert (ws_dir / 'business' / 'jobs.json').read_text(encoding='utf-8') == orig_jobs_text

    # Positive control: valid canvas_takeoff source_ref with safe /pages/ url
    r2 = client.post('/api/biz/v1/takeoff/jobs', json={
        'title': 'Valley Canvas Resume',
        'source_ref': {
            'kind': 'canvas_takeoff',
            'id': 'takeoff-valley',
            'title': 'Valley Takeoff',
            'url': '/pages/takeoff-valley.html',
        },
    })
    assert r2.status_code == 201
    assert r2.get_json()['source_ref']['url'] == '/pages/takeoff-valley.html'

    # Negative controls: dead /canvas/ url, javascript: url, traversal id, unknown kind
    for bad_ref in (
        {'kind': 'canvas_takeoff', 'id': 'takeoff-valley', 'url': '/canvas/takeoff-valley'},
        {'kind': 'canvas_takeoff', 'id': 'x', 'url': 'javascript:alert(1)'},
        {'kind': 'business_job', 'id': '../etc/passwd'},
        {'kind': 'external_evil', 'id': 'job-1'},
    ):
        rb = client.post('/api/biz/v1/takeoff/jobs', json={'title': 'Bad Ref', 'source_ref': bad_ref})
        assert rb.status_code == 422, (bad_ref, rb.status_code)

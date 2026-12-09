"""Tests for Phase A company-system enforcement (client-backend-design.md §12, host 250):
1. Per-turn [COMPANY_SYSTEM: ...] context tag in routes/conversation.py
   - Compact (<300 chars), even with all 9 canonical sections active
   - Tenant-only: own active allowlisted section slugs only, never creates business.db,
     never leaks free text/labels/PII, never reads a foreign tenant's business.db
   - Kill switch (COMPANY_SYSTEM_TAG=0)
2. Advisory BIZ-STORE lint in routes/canvas.py & routes/canvas_styles.py
   - NEVER blocks POST /api/canvas/pages (always 200 and writes file)
   - Flags localStorage / sessionStorage / IndexedDB
   - Flags /api/canvas/data on NEW pages only (existing legacy pages are NOT warned)
   - Clean /jb/v1/jb.js + /api/biz/v1 page emits zero BIZ-STORE warnings
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from unittest.mock import patch

import pytest


def _make_app(tmp_path: Path, monkeypatch, *, tenant: str = 'synth-alpha', db_dir: Path | None = None):
    pages_dir = tmp_path / 'canvas-pages'
    pages_dir.mkdir(parents=True, exist_ok=True)
    biz_dir = db_dir or (tmp_path / 'db')
    biz_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv('JAMBOT_TENANT', tenant)
    monkeypatch.setenv('BIZ_DB_DIR', str(biz_dir))
    monkeypatch.setenv('AGENT_API_KEY', 'synth-test-agent-key-0123456789abcdef')
    monkeypatch.setenv('COMPANY_SYSTEM_TAG', '1')
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.delenv('CLERK_PUBLISHABLE_KEY', raising=False)
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)

    import routes.canvas as canvas_mod
    import routes.canvas_styles as canvas_styles_mod
    import services.paths as paths_mod
    monkeypatch.setattr(canvas_mod, 'CANVAS_PAGES_DIR', pages_dir)
    monkeypatch.setattr(canvas_mod, 'CANVAS_MANIFEST_PATH', pages_dir / 'manifest.json')
    monkeypatch.setattr(paths_mod, 'CANVAS_PAGES_DIR', pages_dir)
    monkeypatch.setattr(paths_mod, 'CANVAS_MANIFEST_PATH', pages_dir / 'manifest.json')

    from app import create_app
    from routes.biz import biz_bp
    from routes.canvas import canvas_bp
    from routes.canvas_styles import canvas_styles_bp
    from routes.conversation import conversation_bp
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False, 'CLERK_AUTH_ENABLED': False})
    for bp in (biz_bp, canvas_bp, canvas_styles_bp, conversation_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    # Keep canvas_styles lint reading our isolated temp dir
    monkeypatch.setattr(canvas_styles_mod, 'CANVAS_PAGES_DIR', pages_dir, raising=False)
    return app, pages_dir, biz_dir


CLEAN_SDK_HTML = """<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="page-icon" content="document">
  <title>Synthetic Quotes</title>
  <script src="/jb/v1/jb.js"></script>
</head>
<body>
  <main><h1>Quotes</h1></main>
  <script>
    async function load() { return fetch('/api/biz/v1/estimate'); }
  </script>
</body>
</html>
"""


# ── [COMPANY_SYSTEM] per-turn context tag ───────────────────────────────────

def test_company_system_tag_when_no_db_does_not_create_db(tmp_path, monkeypatch):
    app, _pages, biz_dir = _make_app(tmp_path, monkeypatch, tenant='synth-empty')
    db_file = biz_dir / 'business.db'
    assert not db_file.exists()

    from routes.conversation import build_company_system_tag
    with app.app_context():
        tag = build_company_system_tag()

    assert tag.startswith('[COMPANY_SYSTEM:')
    assert tag.endswith(']')
    assert len(tag) < 300
    assert '/jb/v1/jb.js' in tag
    assert '/api/biz/v1' in tag
    assert 'sections=none' in tag
    assert not db_file.exists(), 'build_company_system_tag must never auto-create business.db'


def test_company_system_tag_lists_own_active_sections_and_stays_under_300_chars(tmp_path, monkeypatch):
    app, pages_dir, biz_dir = _make_app(tmp_path, monkeypatch, tenant='synth-alpha')
    from services.biz.pages import SECTION_IDS
    from services.biz.store import BizStore

    store = BizStore(biz_dir, 'synth-alpha')
    try:
        for sec in SECTION_IDS:
            fname = f'synth-{sec}.html'
            (pages_dir / fname).write_text(CLEAN_SDK_HTML, encoding='utf-8')
            store.page_register(
                {'file': fname, 'label': f'My {sec} page', 'section': sec, 'kind': 'tool'},
                by='clerk:synth-owner',
                pages_dir=pages_dir,
            )
        # Archive 'reports' to confirm archived pages are excluded
        store.page_set_archived('synth-reports', True, by='clerk:synth-owner')
    finally:
        store.close()

    from routes.conversation import build_company_system_tag
    with app.app_context():
        tag = build_company_system_tag()

    expected_secs = ','.join(s for s in SECTION_IDS if s != 'reports')
    assert len(tag) < 300, f'tag length {len(tag)} must be < 300'
    assert f'sections={expected_secs}' in tag
    assert 'reports' not in tag

    # Also verify ALL 9 sections active stays strictly < 300 chars
    store2 = BizStore(biz_dir, 'synth-alpha')
    try:
        store2.page_set_archived('synth-reports', False, by='clerk:synth-owner')
    finally:
        store2.close()
    with app.app_context():
        app.extensions.get('biz', {}).pop('store', None)
        tag_all = build_company_system_tag()
    assert len(tag_all) < 300, f'all-9-sections tag length {len(tag_all)} must be < 300'
    assert f'sections={",".join(SECTION_IDS)}' in tag_all


def test_company_system_tag_negative_never_leaks_labels_or_free_text(tmp_path, monkeypatch):
    app, pages_dir, biz_dir = _make_app(tmp_path, monkeypatch, tenant='synth-alpha')
    from services.biz.store import BizStore

    secret_marker = 'SYNTH-VIP-SECRET-5550199'
    fname = 'synth-quotes.html'
    (pages_dir / fname).write_text(CLEAN_SDK_HTML, encoding='utf-8')
    store = BizStore(biz_dir, 'synth-alpha')
    try:
        store.page_register(
            {'file': fname, 'label': secret_marker, 'section': 'sales', 'kind': 'tool'},
            by='clerk:synth-owner',
            pages_dir=pages_dir,
        )
    finally:
        store.close()

    from routes.conversation import build_company_system_tag
    with app.app_context():
        tag = build_company_system_tag()

    assert 'sections=sales' in tag
    assert secret_marker not in tag
    assert fname not in tag
    assert 'synth-alpha' not in tag
    assert len(tag) < 300


def test_company_system_tag_negative_foreign_tenant_db_refused(tmp_path, monkeypatch):
    # Create a business.db belonging to synth-beta with registered pages
    beta_dir = tmp_path / 'beta-db'
    beta_dir.mkdir()
    beta_pages = tmp_path / 'beta-pages'
    beta_pages.mkdir()
    (beta_pages / 'beta-sales.html').write_text(CLEAN_SDK_HTML, encoding='utf-8')

    from services.biz.store import BizStore
    beta_store = BizStore(beta_dir, 'synth-beta')
    try:
        beta_store.page_register(
            {'file': 'beta-sales.html', 'label': 'Beta Sales', 'section': 'sales', 'kind': 'tool'},
            by='clerk:beta-owner',
            pages_dir=beta_pages,
        )
    finally:
        beta_store.close()

    # Now boot container as synth-alpha pointing at beta's DB dir (misconfiguration / attack)
    app, _pages, _dir = _make_app(tmp_path, monkeypatch, tenant='synth-alpha', db_dir=beta_dir)

    from routes.conversation import build_company_system_tag
    with app.app_context():
        tag = build_company_system_tag()

    # Must refuse the foreign DB cleanly and leak ZERO sections from synth-beta
    assert 'sections=none' in tag
    assert 'sales' not in tag
    assert 'synth-beta' not in tag
    assert len(tag) < 300


def test_company_system_tag_kill_switch_disables_injection(tmp_path, monkeypatch):
    app, _pages, _dir = _make_app(tmp_path, monkeypatch, tenant='synth-alpha')
    monkeypatch.setenv('COMPANY_SYSTEM_TAG', '0')
    from routes.conversation import build_company_system_tag
    with app.app_context():
        assert build_company_system_tag() == ''


def test_conversation_endpoint_injects_company_system_tag(tmp_path, monkeypatch):
    app, pages_dir, biz_dir = _make_app(tmp_path, monkeypatch, tenant='synth-conv')
    (pages_dir / 'jobs-board.html').write_text(CLEAN_SDK_HTML, encoding='utf-8')
    from services.biz.store import BizStore
    store = BizStore(biz_dir, 'synth-conv')
    try:
        store.page_register(
            {'file': 'jobs-board.html', 'label': 'Jobs Board', 'section': 'jobs', 'kind': 'dashboard'},
            by='clerk:synth-owner',
            pages_dir=pages_dir,
        )
    finally:
        store.close()

    captured = {}

    def _fake_stream(event_queue, msg, session_key, captured_actions, **kwargs):
        captured['msg'] = msg
        event_queue.put(('done', 'Done.'))

    import routes.conversation as conv_mod
    conv_mod._ctx_static_cache.clear()
    with (
        patch.object(conv_mod.gateway_manager, 'is_configured', return_value=True),
        patch.object(conv_mod.gateway_manager, 'stream_to_queue', side_effect=_fake_stream),
        patch.object(conv_mod, 'log_conversation', return_value=None),
        patch.object(conv_mod, 'save_conversation_turn', return_value=None),
    ):
        client = app.test_client()
        resp = client.post('/api/conversation', json={
            'message': 'build a quote tracker',
            'session_id': 'synth-session-cs-tag',
            'skip_tts': True,
        })

    assert resp.status_code == 200
    sent_msg = captured.get('msg', '')
    match = re.search(r'\[COMPANY_SYSTEM:[^\]]+\]', sent_msg)
    assert match is not None, f'[COMPANY_SYSTEM: ...] missing from gateway prompt: {sent_msg[:400]}'
    tag = match.group(0)
    assert len(tag) < 300
    assert 'sections=jobs' in tag
    assert '/jb/v1/jb.js' in tag


# ── Advisory BIZ-STORE lint (routes/canvas.py & /api/canvas/lint) ───────────

def test_save_localstorage_flags_biz_store_warning_and_never_blocks(tmp_path, monkeypatch):
    app, pages_dir, _dir = _make_app(tmp_path, monkeypatch)
    html = """<!DOCTYPE html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="page-icon" content="document">
</head><body>
  <script>localStorage.setItem('quotes', JSON.stringify([]));</script>
</body></html>"""

    client = app.test_client()
    resp = client.post('/api/canvas/pages', json={
        'filename': 'quote-local.html',
        'title': 'Quote Local',
        'html': html,
    })

    assert resp.status_code == 200, 'Advisory BIZ-STORE lint must NEVER block a canvas save'
    body = resp.get_json()
    assert (pages_dir / 'quote-local.html').is_file()
    warnings = body.get('warnings') or []
    assert any(w.startswith('BIZ-STORE:') and 'localStorage' in w for w in warnings), warnings


def test_save_new_page_canvas_data_flags_biz_store_warning_and_never_blocks(tmp_path, monkeypatch):
    app, pages_dir, _dir = _make_app(tmp_path, monkeypatch)
    html = """<!DOCTYPE html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="page-icon" content="document">
</head><body>
  <script>
    fetch('/api/canvas/data/quotes.json', {method: 'POST', body: '{}'});
  </script>
</body></html>"""

    client = app.test_client()
    resp = client.post('/api/canvas/pages', json={
        'filename': 'new-quotes.html',
        'title': 'New Quotes',
        'html': html,
    })

    assert resp.status_code == 200, 'Advisory BIZ-STORE lint must NEVER block a canvas save'
    assert (pages_dir / 'new-quotes.html').is_file()
    warnings = resp.get_json().get('warnings') or []
    assert any(w.startswith('BIZ-STORE:') and '/api/canvas/data' in w for w in warnings), warnings


def test_save_existing_page_canvas_data_does_not_warn_for_canvas_data(tmp_path, monkeypatch):
    app, pages_dir, _dir = _make_app(tmp_path, monkeypatch)
    legacy_file = pages_dir / 'legacy-quotes.html'
    legacy_file.write_text('<!DOCTYPE html><html><body>old</body></html>', encoding='utf-8')

    updated_html = """<!DOCTYPE html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="page-icon" content="document">
</head><body>
  <script>
    fetch('/api/canvas/data/legacy-quotes.json', {method: 'POST', body: '{}'});
  </script>
</body></html>"""

    client = app.test_client()
    resp = client.post('/api/canvas/pages', json={
        'filename': 'legacy-quotes.html',
        'title': 'Legacy Quotes',
        'html': updated_html,
    })

    assert resp.status_code == 200
    warnings = resp.get_json().get('warnings') or []
    assert not any('/api/canvas/data' in w for w in warnings), (
        f'/api/canvas/data warning must apply to NEW pages only, got: {warnings}'
    )


def test_save_clean_jb_sdk_page_produces_zero_warnings(tmp_path, monkeypatch):
    app, pages_dir, _dir = _make_app(tmp_path, monkeypatch)
    client = app.test_client()
    resp = client.post('/api/canvas/pages', json={
        'filename': 'estimate-hub.html',
        'title': 'Estimate Hub',
        'html': CLEAN_SDK_HTML,
    })

    assert resp.status_code == 200
    assert (pages_dir / 'estimate-hub.html').is_file()
    body = resp.get_json()
    assert not body.get('warnings'), f'Clean /jb/v1/jb.js page should have zero warnings, got: {body.get("warnings")}'


def test_save_new_business_page_submitting_without_sdk_warns_advisory(tmp_path, monkeypatch):
    app, _pages, _dir = _make_app(tmp_path, monkeypatch)
    html = """<!DOCTYPE html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="page-icon" content="document">
</head><body>
  <form id="inv"><input name="amount"></form>
</body></html>"""
    client = app.test_client()
    resp = client.post('/api/canvas/pages', json={
        'filename': 'invoice-form.html',
        'title': 'Invoice Form',
        'html': html,
    })

    assert resp.status_code == 200
    warnings = resp.get_json().get('warnings') or []
    assert any(w.startswith('BIZ-STORE:') and '/jb/v1/jb.js' in w for w in warnings), warnings


def test_save_sessionstorage_and_indexeddb_warn_without_blocking(tmp_path, monkeypatch):
    app, _pages, _dir = _make_app(tmp_path, monkeypatch)
    client = app.test_client()
    for fname, snippet in (
        ('sess-page.html', "sessionStorage.setItem('k', 'v');"),
        ('idb-page.html', "indexedDB.open('mydb', 1);"),
    ):
        html = (
            '<!DOCTYPE html><html><head>'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="page-icon" content="document">'
            f'</head><body><script>{snippet}</script></body></html>'
        )
        resp = client.post('/api/canvas/pages', json={'filename': fname, 'title': fname, 'html': html})
        assert resp.status_code == 200
        warnings = resp.get_json().get('warnings') or []
        assert any(w.startswith('BIZ-STORE:') for w in warnings), (fname, warnings)


def test_lint_endpoint_surfaces_biz_store_warnings_advisory(tmp_path, monkeypatch):
    app, pages_dir, _dir = _make_app(tmp_path, monkeypatch)
    bad = pages_dir / 'planted-bad.html'
    bad.write_text(
        '<!DOCTYPE html><html><head>'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="page-icon" content="document">'
        '</head><body><script>localStorage.setItem("x","1");</script></body></html>',
        encoding='utf-8',
    )
    good = pages_dir / 'planted-good.html'
    good.write_text(CLEAN_SDK_HTML, encoding='utf-8')

    client = app.test_client()
    r_bad = client.get('/api/canvas/lint/planted-bad')
    assert r_bad.status_code == 200
    d_bad = r_bad.get_json()
    assert d_bad['ok'] is True  # advisory only — does not fail style ok
    assert any(w.startswith('BIZ-STORE:') for w in (d_bad.get('warnings') or []))

    r_good = client.get('/api/canvas/lint/planted-good')
    assert r_good.status_code == 200
    d_good = r_good.get_json()
    assert d_good['ok'] is True
    assert not d_good.get('warnings')

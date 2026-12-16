"""Tests for unified Tools & Canvas Pages catalog, owner-only safe mutations,
default shell='off' + iframe/embed suppression, honest hub site status, and top-level
Business Hub launcher.

All fixtures use neutral example names (tenant-a / tenant-b / example-a.com) to keep
the public repo 100% free of deployment-private details.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

OWNER = 'user_owner_a'
KEY_A = 'agent-key-tenant-a'
B = '/api/biz/v1'
AG = {'X-Agent-Key': KEY_A}
SRC = {'channel': 'voice', 'ref': 'tools catalog test'}
REPO_ROOT = Path(__file__).resolve().parent.parent


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


@pytest.fixture()
def dirs(tmp_path: Path):
    d = {
        'db_a': tmp_path / 'clients' / 'tenant-a' / 'db',
        'db_b': tmp_path / 'clients' / 'tenant-b' / 'db',
        'pages_a': tmp_path / 'clients' / 'tenant-a' / 'canvas-pages',
        'pages_b': tmp_path / 'clients' / 'tenant-b' / 'canvas-pages',
        'manifest_a': tmp_path / 'clients' / 'tenant-a' / 'canvas-manifest.json',
        'manifest_b': tmp_path / 'clients' / 'tenant-b' / 'canvas-manifest.json',
        'outside': tmp_path / 'outside-secret.html',
    }
    for k in ('pages_a', 'pages_b'):
        d[k].mkdir(parents=True)
    d['outside'].write_text('<html><body>OUTSIDE SECRET</body></html>', encoding='utf-8')
    return d


def _bind_env(monkeypatch, dirs, *, tenant='tenant-a', db_key='db_a', pages_key='pages_a', manifest_key='manifest_a'):
    import routes.canvas as canvas
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', KEY_A)
    monkeypatch.setenv('JAMBOT_TENANT', tenant)
    monkeypatch.setenv('BIZ_DB_DIR', str(dirs[db_key]))
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    monkeypatch.setattr(canvas, 'CANVAS_PAGES_DIR', dirs[pages_key])
    monkeypatch.setattr(canvas, 'CANVAS_MANIFEST_PATH', dirs[manifest_key])
    monkeypatch.setattr(canvas, 'CANVAS_REQUIRE_AUTH', True)
    canvas._manifest_cache['data'] = None
    canvas._manifest_cache['mtime'] = 0


def _make_app():
    from app import create_app
    from routes.biz import biz_bp, jb_sdk_bp
    import routes.canvas as canvas
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    for bp in (biz_bp, jb_sdk_bp, canvas.canvas_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    return app, app.test_client()


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if user else None)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: user)


@pytest.fixture()
def app_client(dirs, monkeypatch):
    _bind_env(monkeypatch, dirs)
    app, client = _make_app()
    yield app, client
    for st in list(app.extensions.get('biz', {}).values()):
        if hasattr(st, 'close'):
            st.close()


@pytest.fixture()
def client(app_client):
    return app_client[1]


@pytest.fixture()
def owner(monkeypatch):
    _as(monkeypatch, OWNER)


@pytest.fixture()
def anon(monkeypatch):
    _as(monkeypatch, None)


def _write_manifest(path: Path, pages: dict, categories: dict | None = None):
    payload = {
        'version': 1,
        'last_updated': _iso(datetime.now(timezone.utc)),
        'categories': categories or {},
        'pages': pages,
        'uncategorized': [],
        'recently_viewed': [],
    }
    path.write_text(json.dumps(payload, indent=2), encoding='utf-8')


# ── 1. GET /api/biz/v1/tools/catalog ─────────────────────────────────────────

def test_catalog_merges_manifest_app_pages_and_live_disk_incl_dot_filenames(client, owner, dirs):
    old_ts = _iso(datetime.now(timezone.utc) - timedelta(hours=2))
    # Page 1: in both manifest and app_pages
    (dirs['pages_a'] / 'quote-calc.html').write_text('<html><body>Quote Calc</body></html>')
    # Page 2: in manifest only, with dot-filename
    (dirs['pages_a'] / 'report.v2.2026.html').write_text('<html><body>Report v2</body></html>')
    # Page 3: brand new file written straight to disk (neither manifest nor app_pages yet)
    (dirs['pages_a'] / 'fresh-board.html').write_text('<html><body>Fresh Board</body></html>')
    # Noise/unsafe files that must NEVER appear
    (dirs['pages_a'] / '.hidden.html').write_text('<html><body>Hidden</body></html>')
    (dirs['pages_a'] / 'archived-old.bak').write_text('<html><body>Backup</body></html>')
    os.symlink(dirs['outside'], dirs['pages_a'] / 'escape-link.html')

    _write_manifest(dirs['manifest_a'], {
        'quote-calc': {
            'filename': 'quote-calc.html',
            'display_name': 'Spray Quote Calculator',
            'description': 'Interactive job quote calculator',
            'category': 'estimators',
            'tags': ['quotes', 'sales'],
            'is_public': True,
            'is_locked': False,
            'starred': True,
            'created': old_ts,
            'modified': old_ts,
            'access_count': 12,
        },
        'report.v2.2026': {
            'filename': 'report.v2.2026.html',
            'display_name': 'Annual Report v2',
            'description': 'Dot-filename report',
            'category': 'reports',
            'is_public': False,
            'is_locked': True,
            'starred': False,
            'created': old_ts,
            'modified': old_ts,
        },
    })

    reg = client.post(f'{B}/registry/pages', json={
        'file': 'quote-calc.html', 'label': 'Quotes', 'section': 'sales', 'kind': 'tool',
    })
    assert reg.status_code == 201, reg.get_json()

    r = client.get(f'{B}/tools/catalog')
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    by_slug = {p['slug']: p for p in body['pages']}

    assert set(by_slug) == {'quote-calc', 'report.v2.2026', 'fresh-board'}
    assert 'escape-link' not in by_slug
    assert '.hidden' not in by_slug

    q = by_slug['quote-calc']
    assert q['display_name'] == 'Spray Quote Calculator'
    assert q['description'] == 'Interactive job quote calculator'
    assert q['category'] == 'estimators'
    assert q['is_public'] is True
    assert q['is_locked'] is False
    assert q['starred'] is True
    assert q['url'] == '/pages/quote-calc.html'
    assert q['updated_at']
    assert q['source'] == 'both'
    assert q['registered'] is True

    dot = by_slug['report.v2.2026']
    assert dot['file'] == 'report.v2.2026.html'
    assert dot['url'] == '/pages/report.v2.2026.html'
    assert dot['display_name'] == 'Annual Report v2'
    assert dot['is_locked'] is True
    assert dot['source'] == 'manifest'

    fresh = by_slug['fresh-board']
    assert fresh['url'] == '/pages/fresh-board.html'
    assert fresh['source'] == 'disk'
    assert fresh['is_public'] is False
    assert fresh['is_locked'] is False
    assert fresh['starred'] is False


def test_catalog_auth_and_tenant_isolation(dirs, monkeypatch):
    (dirs['pages_a'] / 'alpha-tool.html').write_text('<html><body>A</body></html>')
    (dirs['pages_b'] / 'beta-tool.html').write_text('<html><body>B</body></html>')

    _as(monkeypatch, None)
    _bind_env(monkeypatch, dirs, tenant='tenant-a', db_key='db_a', pages_key='pages_a', manifest_key='manifest_a')
    app_a, ca = _make_app()
    try:
        assert ca.get(f'{B}/tools/catalog').status_code == 401
        _as(monkeypatch, OWNER)
        assert ca.get(f'{B}/tools/catalog?tenant=tenant-b').status_code == 400
        a_slugs = [p['slug'] for p in ca.get(f'{B}/tools/catalog').get_json()['pages']]
        assert a_slugs == ['alpha-tool']
    finally:
        for st in list(app_a.extensions.get('biz', {}).values()):
            if hasattr(st, 'close'):
                st.close()

    _bind_env(monkeypatch, dirs, tenant='tenant-b', db_key='db_b', pages_key='pages_b', manifest_key='manifest_b')
    app_b, cb = _make_app()
    try:
        b_slugs = [p['slug'] for p in cb.get(f'{B}/tools/catalog').get_json()['pages']]
        assert b_slugs == ['beta-tool']
    finally:
        for st in list(app_b.extensions.get('biz', {}).values()):
            if hasattr(st, 'close'):
                st.close()


# ── 2. Owner-only mutations + negative controls ──────────────────────────────

def test_agent_key_is_refused_on_all_tool_mutations(client, anon, dirs):
    """STRICT AUTH RULE: Clerk owner ONLY — X-Agent-Key MUST get 403 on visibility/star/archive."""
    old_ts = _iso(datetime.now(timezone.utc) - timedelta(minutes=10))
    (dirs['pages_a'] / 'estimator.html').write_text('<html><body>Estimator</body></html>')
    _write_manifest(dirs['manifest_a'], {
        'estimator': {
            'filename': 'estimator.html',
            'display_name': 'Estimator',
            'is_public': False,
            'is_locked': False,
            'starred': False,
            'created': old_ts,
        }
    })

    # Unauthenticated -> 401
    assert client.post(f'{B}/tools/estimator/visibility', json={'is_public': True}).status_code == 401
    assert client.post(f'{B}/tools/estimator/star', json={'starred': True}).status_code == 401
    assert client.post(f'{B}/tools/estimator/archive').status_code == 401

    # Valid X-Agent-Key -> MUST be refused 403 owner_only on EVERY mutation!
    r_vis = client.post(f'{B}/tools/estimator/visibility', json={'is_public': True}, headers=AG)
    assert r_vis.status_code == 403 and r_vis.get_json()['code'] == 'owner_only'

    r_star = client.post(f'{B}/tools/estimator/star', json={'starred': True}, headers=AG)
    assert r_star.status_code == 403 and r_star.get_json()['code'] == 'owner_only'

    r_arc = client.post(f'{B}/tools/estimator/archive', headers=AG)
    assert r_arc.status_code == 403 and r_arc.get_json()['code'] == 'owner_only'

    # File and flags must be completely untouched
    assert (dirs['pages_a'] / 'estimator.html').is_file()
    mf = json.loads(dirs['manifest_a'].read_text())
    assert mf['pages']['estimator']['is_public'] is False
    assert mf['pages']['estimator']['starred'] is False


def test_locked_pages_return_403_on_visibility_and_archive(client, owner, dirs):
    old_ts = _iso(datetime.now(timezone.utc) - timedelta(minutes=10))
    (dirs['pages_a'] / 'locked-explicit.html').write_text('<html><body>Locked</body></html>')
    (dirs['pages_a'] / 'locked-absent.html').write_text('<html><body>Absent key</body></html>')
    _write_manifest(dirs['manifest_a'], {
        'locked-explicit': {
            'filename': 'locked-explicit.html',
            'display_name': 'Locked Explicit',
            'is_public': False,
            'is_locked': True,
            'created': old_ts,
        },
        # Absent is_locked key must fail closed as locked
        'locked-absent': {
            'filename': 'locked-absent.html',
            'display_name': 'Locked Absent',
            'is_public': False,
            'created': old_ts,
        },
    })

    for slug in ('locked-explicit', 'locked-absent'):
        r1 = client.post(f'{B}/tools/{slug}/visibility', json={'is_public': True})
        assert r1.status_code == 403 and r1.get_json()['code'] == 'page_locked'
        r2 = client.post(f'{B}/tools/{slug}/visibility', json={'is_public': False})
        assert r2.status_code == 403 and r2.get_json()['code'] == 'page_locked'
        r3 = client.post(f'{B}/tools/{slug}/archive')
        assert r3.status_code == 403 and r3.get_json()['code'] == 'page_locked'
        assert (dirs['pages_a'] / f'{slug}.html').is_file()

    # Starring a locked page is allowed for the owner (organization only)
    rs = client.post(f'{B}/tools/locked-explicit/star', json={'starred': True})
    assert rs.status_code == 200 and rs.get_json()['starred'] is True


def test_public_toggle_30s_cooldown_returns_429_with_retry_after(client, owner, dirs):
    recent_ts = _iso(datetime.now(timezone.utc) - timedelta(seconds=5))
    old_ts = _iso(datetime.now(timezone.utc) - timedelta(minutes=10))
    (dirs['pages_a'] / 'brand-new.html').write_text('<html><body>New</body></html>')
    (dirs['pages_a'] / 'mature-page.html').write_text('<html><body>Mature</body></html>')
    _write_manifest(dirs['manifest_a'], {
        'brand-new': {
            'filename': 'brand-new.html',
            'display_name': 'Brand New',
            'is_public': False,
            'is_locked': False,
            'created': recent_ts,
        },
        'mature-page': {
            'filename': 'mature-page.html',
            'display_name': 'Mature Page',
            'is_public': False,
            'is_locked': False,
            'created': old_ts,
        },
    })

    # 1) Newly created page (<30s old) -> 429 with retry_after
    r_new = client.post(f'{B}/tools/brand-new/visibility', json={'is_public': True})
    assert r_new.status_code == 429
    j_new = r_new.get_json()
    assert j_new['code'] == 'publish_cooldown'
    assert j_new['retry_after'] >= 1
    assert 'Retry-After' in r_new.headers

    # 2) Mature page (>30s old) -> publish succeeds 200
    r_pub = client.post(f'{B}/tools/mature-page/visibility', json={'is_public': True})
    assert r_pub.status_code == 200 and r_pub.get_json()['is_public'] is True

    # 3) Closing a public page immediately is ALWAYS allowed (200)
    r_priv = client.post(f'{B}/tools/mature-page/visibility', json={'is_public': False})
    assert r_priv.status_code == 200 and r_priv.get_json()['is_public'] is False

    # 4) Re-publishing immediately within 30s of visibility change -> 429 with retry_after
    r_repub = client.post(f'{B}/tools/mature-page/visibility', json={'is_public': True})
    assert r_repub.status_code == 429
    j_repub = r_repub.get_json()
    assert j_repub['code'] == 'publish_cooldown'
    assert j_repub['retry_after'] >= 1
    assert 'Retry-After' in r_repub.headers

    # Non-boolean type rejection
    assert client.post(f'{B}/tools/mature-page/visibility', json={'is_public': 'true'}).status_code == 400
    assert client.post(f'{B}/tools/mature-page/star', json={'starred': 1}).status_code == 400


def test_archive_is_non_destructive_bak_rename_on_disk_and_no_delete_method(client, owner, dirs):
    old_ts = _iso(datetime.now(timezone.utc) - timedelta(minutes=10))
    orig_html = '<html><body><h1>Keep My Work Safe</h1></body></html>'
    (dirs['pages_a'] / 'retire-me.html').write_text(orig_html, encoding='utf-8')
    _write_manifest(dirs['manifest_a'], {
        'retire-me': {
            'filename': 'retire-me.html',
            'display_name': 'Retire Me',
            'category': 'operations',
            'is_public': False,
            'is_locked': False,
            'created': old_ts,
        }
    }, categories={'operations': {'name': 'Operations', 'pages': ['retire-me']}})
    assert client.post(f'{B}/registry/pages', json={
        'file': 'retire-me.html', 'label': 'Retire Me', 'section': 'jobs',
    }).status_code == 201

    # Negative control: DELETE is never registered under /api/biz/v1 (405 Method Not Allowed)
    assert client.delete(f'{B}/tools/retire-me').status_code == 405
    assert client.delete(f'{B}/tools/retire-me/archive').status_code == 405
    assert (dirs['pages_a'] / 'retire-me.html').is_file()

    r = client.post(f'{B}/tools/retire-me/archive')
    assert r.status_code == 200, r.get_json()
    j = r.get_json()
    assert j['ok'] is True and j['status'] == 'archived'
    assert j['archived_as'] == 'retire-me.bak' and j['archived_bak'] is True
    assert 'restorable' not in j
    assert 'Renamed to .bak on disk' in j['note']
    assert j['app_page_archived'] is True

    # Original .html moved to .bak with byte-identical content (NEVER hard deleted)
    assert not (dirs['pages_a'] / 'retire-me.html').exists()
    bak = dirs['pages_a'] / 'retire-me.bak'
    assert bak.is_file() and bak.read_text(encoding='utf-8') == orig_html

    # Removed from active catalog and manifest
    slugs = [p['slug'] for p in client.get(f'{B}/tools/catalog').get_json()['pages']]
    assert 'retire-me' not in slugs
    mf = json.loads(dirs['manifest_a'].read_text())
    assert 'retire-me' not in mf['pages']
    assert 'retire-me' not in mf['categories']['operations']['pages']

    # Re-create and archive again -> creates retire-me.bak.1 without clobbering retire-me.bak
    (dirs['pages_a'] / 'retire-me.html').write_text('<html><body>v2</body></html>', encoding='utf-8')
    r2 = client.post(f'{B}/tools/retire-me/archive')
    assert r2.status_code == 200 and r2.get_json()['archived_as'] == 'retire-me.bak.1'
    assert (dirs['pages_a'] / 'retire-me.bak').read_text(encoding='utf-8') == orig_html
    assert (dirs['pages_a'] / 'retire-me.bak.1').read_text(encoding='utf-8') == '<html><body>v2</body></html>'

    # Symlink archive attempt is refused (409 unsafe_path) and target untouched
    os.symlink(dirs['outside'], dirs['pages_a'] / 'sym-tool.html')
    r_sym = client.post(f'{B}/tools/sym-tool/archive')
    assert r_sym.status_code == 409 and r_sym.get_json()['code'] == 'unsafe_path'
    assert dirs['outside'].is_file()


# ── 3. Default shell='off' + embed suppression ───────────────────────────────

def test_pages_registry_defaults_to_shell_off_and_embed_suppresses_injection(client, owner, dirs):
    (dirs['pages_a'] / 'default-page.html').write_text('<html><body><h1>Default</h1></body></html>')
    (dirs['pages_a'] / 'optin-page.html').write_text('<html><body><h1>Opt-in</h1></body></html>')

    # Default registration omits `shell` -> MUST default to 'off'
    r_def = client.post(f'{B}/registry/pages', json={
        'file': 'default-page.html', 'label': 'Default', 'section': 'jobs',
    })
    assert r_def.status_code == 201 and r_def.get_json()['shell'] == 'off'
    assert '/jb/v1/shell.js' not in client.get('/pages/default-page.html').get_data(as_text=True)

    # Explicit opt-in shell='office' injects shell on top-level serve,
    # and suppresses server injection when ?embed=1 or ?preview=1
    r_opt = client.post(f'{B}/registry/pages', json={
        'file': 'optin-page.html', 'label': 'Opt-in', 'section': 'jobs', 'shell': 'office',
    })
    assert r_opt.status_code == 201 and r_opt.get_json()['shell'] == 'office'
    assert '/jb/v1/shell.js' in client.get('/pages/optin-page.html').get_data(as_text=True)
    assert '/jb/v1/shell.js' not in client.get('/pages/optin-page.html?embed=1').get_data(as_text=True)
    assert '/jb/v1/shell.js' not in client.get('/pages/optin-page.html?preview=1').get_data(as_text=True)


# ── 4. services/biz/hub.py site section honest status ────────────────────────

class _SitePlatform:
    def __init__(self, *, websites_payload=None, seo_projects=None):
        self.websites_payload = websites_payload
        self.seo_projects = seo_projects if seo_projects is not None else []
        plat = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split('?')[0]
                if path == '/api/leads/stats':
                    return self._send(200, {'stats': {'total': 0}})
                if path == '/api/leads':
                    return self._send(200, {'leads': []})
                if path == '/api/seo/projects':
                    return self._send(200, {'projects': plat.seo_projects})
                if path == '/api/seo/reports':
                    return self._send(200, {'reports': []})
                if path == '/api/ads/v1/meta':
                    return self._send(200, {'tenant': 'tenant-a', 'last_run': None, 'tables': []})
                if path == '/api/websites/available':
                    if plat.websites_payload is None:
                        return self._send(404, {'error': 'not found'})
                    return self._send(200, plat.websites_payload)
                return self._send(404, {'error': 'nope'})

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.url = f'http://127.0.0.1:{self.srv.server_address[1]}'
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def test_hub_site_section_honest_statuses(client, owner, monkeypatch):
    from services.biz import hub

    # Case A: Published domain + workspace dir -> live / ok, explicitly notes uptime is not polled
    p_pub = _SitePlatform(websites_payload={
        'tenant': 'tenant-a',
        'websites': [
            {'folder': 'example-a.com', 'domain': 'example-a.com', 'hasAI': True, 'hasTopicalMap': False, 'source': 'client-vault', 'external': True},
            {'folder': 'landing-draft', 'hasAI': False, 'hasTopicalMap': False, 'source': 'workspace'},
        ],
    })
    try:
        hub.clear_cache()
        monkeypatch.setenv('BIZ_PLATFORM_API_URL', p_pub.url)
        site = client.get(f'{B}/hub/summary').get_json()['sections']['site']
        assert site['state'] == 'live' and site['verdict'] == 'ok'
        assert site['primary_url'] == 'https://example-a.com'
        assert 'example-a.com' in site['domains']
        assert site['counts']['sites'] == 2 and site['counts']['workspace_sites'] == 1
        assert 'uptime is not polled' in site['reason']
    finally:
        p_pub.close()

    # Case B: Workspace static site dir only, NO published domain -> live / warn (zero fake green!)
    p_ws = _SitePlatform(websites_payload={
        'tenant': 'tenant-a',
        'websites': [{'folder': 'draft-site', 'hasAI': True, 'hasTopicalMap': False, 'source': 'workspace'}],
    })
    try:
        hub.clear_cache()
        monkeypatch.setenv('BIZ_PLATFORM_API_URL', p_ws.url)
        site = client.get(f'{B}/hub/summary').get_json()['sections']['site']
        assert site['state'] == 'live' and site['verdict'] == 'warn'
        assert site['primary_url'] is None
        assert 'no published domain configured yet' in site['reason']
    finally:
        p_ws.close()

    # Case C: Nothing configured -> empty / unknown
    p_empty = _SitePlatform(websites_payload={'tenant': 'tenant-a', 'websites': []})
    try:
        hub.clear_cache()
        monkeypatch.setenv('BIZ_PLATFORM_API_URL', p_empty.url)
        site = client.get(f'{B}/hub/summary').get_json()['sections']['site']
        assert site['state'] == 'empty' and site['verdict'] == 'unknown'
        assert 'No website configured yet' in site['reason']
    finally:
        p_empty.close()

    # Case D: Cross-tenant answer from platform -> refused (unreachable / unknown)
    p_leak = _SitePlatform(websites_payload={'tenant': 'tenant-b', 'websites': [{'folder': 'other.example', 'domain': 'other.example'}]})
    try:
        hub.clear_cache()
        monkeypatch.setenv('BIZ_PLATFORM_API_URL', p_leak.url)
        site = client.get(f'{B}/hub/summary').get_json()['sections']['site']
        assert site['state'] == 'unreachable' and site['verdict'] == 'unknown'
        assert 'another business' in site['reason']
    finally:
        p_leak.close()
        hub.clear_cache()


# ── 5. OVU top-level Business Hub launcher ───────────────────────────────────

def test_ovu_business_hub_launchers_open_top_level_tab():
    shell_js = (REPO_ROOT / 'src' / 'ui' / 'AppShell.js').read_text(encoding='utf-8')
    app_js = (REPO_ROOT / 'src' / 'app.js').read_text(encoding='utf-8')
    desktop_html = (REPO_ROOT / 'default-pages' / 'desktop.html').read_text(encoding='utf-8')

    assert 'id="cmm-business-hub-link"' in shell_js
    assert 'id="settings-business-hub-link"' in shell_js
    assert 'href="/hub/" target="_blank" rel="noopener"' in shell_js

    assert 'openBusinessHub()' in app_js
    assert "window.open('/hub/', '_blank', 'noopener')" in app_js
    assert '🏢' not in app_js

    assert "id:'business-hub'" in desktop_html
    assert "action:'openExternal',url:'/hub/'" in desktop_html
    assert "window.open(item.url, '_blank', 'noopener')" in desktop_html

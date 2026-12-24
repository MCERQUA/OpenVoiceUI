"""Anonymous canvas manifest read (2026-12-19).

app.py lets every GET under the public-read ``/api/canvas/`` prefix skip its global auth check, so each private
``/api/canvas/`` GET must gate itself. The manifest, a page's metadata entry (which for ``desktop`` is the whole
desktop layout), the category list, page mtimes and the storage findings did not: a logged-out GET returned the
tenant's full page inventory. They now take ``_private_canvas_api_denied`` (the gate ``/api/canvas/context``
already used): CANVAS_REQUIRE_AUTH off -> open, else the tenant's agent key or a verified Clerk session (Bearer
header or ``__session`` cookie).

What must stay anonymous, and is asserted here: ``is_public`` pages and the audited public ``_data`` files. The
desktop page needs the sign-in like a private page: it is the owner's own screen. These tests run with the app gate ENFORCED (Clerk key set), as hosted tenants do.
"""
import json
import os
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

AGENT_KEY = 'test-agent-key-manifest'
SECRET = 'private-page-marker-9c1e'
OLD = (datetime.now() - timedelta(hours=1)).isoformat()

PRIVATE_GETS = [
    '/api/canvas/manifest',
    '/api/canvas/manifest?sync=1',
    '/api/canvas/manifest/page/desktop',
    f'/api/canvas/manifest/page/{SECRET}',
    '/api/canvas/manifest/category',
    f'/api/canvas/mtime/{SECRET}.html',
    '/api/canvas/storage-findings',
]


@pytest.fixture
def canvas_env(tmp_path, monkeypatch):
    from routes import canvas
    pages = tmp_path / 'canvas-pages'
    (pages / '_data').mkdir(parents=True)
    (pages / f'{SECRET}.html').write_text(f'<html><body>{SECRET}</body></html>')
    (pages / 'pub.html').write_text('<html><head></head><body>public page</body></html>')
    (pages / 'desktop.html').write_text('<html><head></head><body>desktop shell</body></html>')
    (pages / '_data' / 'wallboard-layout.json').write_text('{"tiles": []}')
    manifest_path = tmp_path / 'canvas-manifest.json'
    manifest_path.write_text(json.dumps({
        'version': 1,
        'categories': {'work': {'name': 'Work', 'pages': [SECRET]}},
        'pages': {
            SECRET: {'filename': f'{SECRET}.html', 'display_name': SECRET, 'description': SECRET,
                     'category': 'work', 'created': OLD, 'is_public': False, 'is_locked': False},
            'pub': {'filename': 'pub.html', 'display_name': 'Pub', 'category': 'uncategorized',
                    'created': OLD, 'is_public': True, 'is_locked': False},
            'desktop': {'filename': 'desktop.html', 'display_name': 'Desktop', 'category': 'system',
                        'created': OLD, 'is_public': False, 'is_locked': True,
                        'description': json.dumps({'recycleBin': [SECRET]})},
        },
        'uncategorized': ['pub'], 'recently_viewed': [SECRET], 'user_custom_order': None,
    }))
    monkeypatch.setattr(canvas, 'CANVAS_PAGES_DIR', pages)
    monkeypatch.setattr(canvas, '_CANVAS_DATA_DIR', pages / '_data')
    monkeypatch.setattr(canvas, 'CANVAS_MANIFEST_PATH', manifest_path)
    monkeypatch.setattr(canvas, '_manifest_cache', {'data': None, 'mtime': 0})
    monkeypatch.setattr(canvas, '_last_sync_time', 0)
    monkeypatch.setattr(canvas, 'CANVAS_REQUIRE_AUTH', True)
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    # storage findings: one open finding that names the private page
    monkeypatch.setattr(canvas._storage_findings, 'open_findings', lambda: [{'page': f'{SECRET}.html'}])
    return canvas


@pytest.fixture(scope='module')
def app_client():
    saved = {k: os.environ.get(k) for k in ('CLERK_PUBLISHABLE_KEY', 'AGENT_API_KEY')}
    os.environ['CLERK_PUBLISHABLE_KEY'] = 'pk_test_manifest'
    os.environ['AGENT_API_KEY'] = AGENT_KEY
    try:
        from app import create_app
        app, _ = create_app(config_override={'TESTING': True})
        from routes.canvas import canvas_bp   # server.py registers it, create_app() does not
        if canvas_bp.name not in app.blueprints:
            app.register_blueprint(canvas_bp)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return app.test_client()


def _clerk_accepts(token):
    """Only this exact token verifies; the real get_token_from_request (header, then cookie) is NOT stubbed."""
    return patch('services.auth.verify_clerk_token', side_effect=lambda t: 'user_ok' if t == token else None)


@pytest.mark.parametrize('url', PRIVATE_GETS)
def test_anonymous_private_canvas_get_is_401_and_leaks_nothing(canvas_env, app_client, url):
    with _clerk_accepts('good-token'):
        r = app_client.get(url)
    assert r.status_code == 401, (url, r.status_code)
    assert SECRET.encode() not in r.data


@pytest.mark.parametrize('url', PRIVATE_GETS)
def test_forged_session_is_401(canvas_env, app_client, url):
    with _clerk_accepts('good-token'):
        assert app_client.get(url, headers={'Authorization': 'Bearer forged'}).status_code == 401
        app_client.set_cookie('__session', 'forged')
        try:
            assert app_client.get(url).status_code == 401
        finally:
            app_client.delete_cookie('__session')


@pytest.mark.parametrize('url', PRIVATE_GETS)
def test_bearer_session_gets_200(canvas_env, app_client, url):
    with _clerk_accepts('good-token'):
        r = app_client.get(url, headers={'Authorization': 'Bearer good-token'})
    assert r.status_code == 200, (url, r.status_code)


@pytest.mark.parametrize('url', PRIVATE_GETS)
def test_session_cookie_gets_200(canvas_env, app_client, url):
    """desktop.html and the main app fetch with plain fetch(): the same-origin __session cookie is the credential."""
    app_client.set_cookie('__session', 'good-token')
    try:
        with _clerk_accepts('good-token'):
            r = app_client.get(url)
    finally:
        app_client.delete_cookie('__session')
    assert r.status_code == 200, (url, r.status_code)


@pytest.mark.parametrize('url', PRIVATE_GETS)
def test_agent_key_gets_200_wrong_key_401(canvas_env, app_client, url):
    with _clerk_accepts('good-token'):
        assert app_client.get(url, headers={'X-Agent-Key': AGENT_KEY}).status_code == 200, url
        assert app_client.get(url, headers={'X-Agent-Key': 'wrong'}).status_code == 401, url


def test_signed_in_desktop_state_and_manifest_content(canvas_env, app_client):
    app_client.set_cookie('__session', 'good-token')
    try:
        with _clerk_accepts('good-token'):
            state = app_client.get('/api/canvas/manifest/page/desktop').get_json()
            manifest = app_client.get('/api/canvas/manifest').get_json()
    finally:
        app_client.delete_cookie('__session')
    assert json.loads(state['description'])['recycleBin'] == [SECRET]
    assert SECRET in manifest['pages'] and 'pub' in manifest['pages']


def test_manifest_etag_304_still_works_when_authed(canvas_env, app_client):
    with _clerk_accepts('good-token'):
        h = {'Authorization': 'Bearer good-token'}
        etag = app_client.get('/api/canvas/manifest', headers=h).headers['ETag']
        r = app_client.get('/api/canvas/manifest', headers={**h, 'If-None-Match': etag})
    assert r.status_code == 304


def test_page_metadata_writes_still_need_auth(canvas_env, app_client):
    with _clerk_accepts('good-token'):
        assert app_client.patch('/api/canvas/manifest/page/desktop', json={'description': '{}'}).status_code == 401
        assert app_client.delete(f'/api/canvas/manifest/page/{SECRET}').status_code == 401


# ── what must stay anonymous ────────────────────────────────────────────────────────────────────────────────────

def test_desktop_shell_page_needs_a_sign_in(canvas_env, app_client):
    with _clerk_accepts('good-token'):
        r = app_client.get('/pages/desktop.html')
        owner = app_client.get('/pages/desktop.html', headers={'Authorization': 'Bearer good-token'})
    assert r.status_code == 401 and b'desktop shell' not in r.data
    assert owner.status_code == 200 and b'desktop shell' in owner.data


def test_public_page_and_its_needs_still_anonymous(canvas_env, app_client):
    with _clerk_accepts('good-token'):
        page = app_client.get('/pages/pub.html')
        wall = app_client.get('/api/canvas/data/wallboard-layout.json')
        private_page = app_client.get(f'/pages/{SECRET}.html', headers={'Accept': 'application/json'})
    assert page.status_code == 200 and b'public page' in page.data
    assert wall.status_code == 200 and wall.get_json() == {'tiles': []}
    assert private_page.status_code in (401, 302)


def test_canvas_auth_off_keeps_self_hosted_default_open(canvas_env, app_client, monkeypatch):
    """CANVAS_REQUIRE_AUTH off is the self-hosted default where /pages/ is open too; the gate follows it."""
    monkeypatch.setattr(canvas_env, 'CANVAS_REQUIRE_AUTH', False)
    with _clerk_accepts('good-token'):
        assert app_client.get('/api/canvas/manifest').status_code == 200
        assert app_client.get('/api/canvas/manifest/page/desktop').status_code == 200

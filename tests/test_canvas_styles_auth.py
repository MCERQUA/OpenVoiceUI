"""Anonymous canvas styles / lint reads.

app.py waves every GET under the public-read ``/api/canvas/`` prefix past its global auth check, so each private
GET must gate itself. The style picker's reads (list, one style, preview, brand-review job state) and the page lint
returned tenant data to a logged-out caller. They now take ``_private_canvas_api_denied``, the gate the manifest
reads use: CANVAS_REQUIRE_AUTH off -> open, else the tenant agent key or a verified Clerk session (Bearer or
``__session`` cookie). Run with the app gate ENFORCED, as hosted tenants do.
"""
import os
from unittest.mock import patch

import pytest

AGENT_KEY = 'test-agent-key-styles'
SECRET = 'private-lint-page-4d2a'

STYLE_GETS = [
    '/api/canvas/styles',
    '/api/canvas/styles?archived=1',
    '/api/canvas/styles/from-website',
    '/api/canvas/styles/from-website/nosuchjob',
]
# Routes whose authenticated answer depends on fixtures (style id / page): status checked separately.
LINT = f'/api/canvas/lint/{SECRET}'


@pytest.fixture
def env(tmp_path, monkeypatch):
    from routes import canvas
    import services.paths as paths
    pages = tmp_path / 'canvas-pages'
    pages.mkdir()
    (pages / f'{SECRET}.html').write_text('<html><head></head><body>x</body></html>')
    monkeypatch.setattr(paths, 'CANVAS_PAGES_DIR', pages)
    monkeypatch.setattr(canvas, 'CANVAS_REQUIRE_AUTH', True)
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    return canvas


@pytest.fixture(scope='module')
def app_client():
    saved = {k: os.environ.get(k) for k in ('CLERK_PUBLISHABLE_KEY', 'AGENT_API_KEY')}
    os.environ['CLERK_PUBLISHABLE_KEY'] = 'pk_test_styles'
    os.environ['AGENT_API_KEY'] = AGENT_KEY
    try:
        from app import create_app
        app, _ = create_app(config_override={'TESTING': True})
        from routes.canvas import canvas_bp
        from routes.canvas_styles import canvas_styles_bp
        for bp in (canvas_bp, canvas_styles_bp):   # server.py registers these, create_app() may not
            if bp.name not in app.blueprints:
                app.register_blueprint(bp)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return app.test_client()


def _clerk_accepts(token):
    return patch('services.auth.verify_clerk_token', side_effect=lambda t: 'user_ok' if t == token else None)


def _first_style_id():
    from services import canvas_styles as store
    return store.list_styles()[0]['id']


def _all_urls():
    sid = _first_style_id()
    return STYLE_GETS + [f'/api/canvas/styles/{sid}', f'/api/canvas/styles/{sid}/preview', LINT]


def test_anonymous_style_and_lint_gets_are_401(env, app_client):
    with _clerk_accepts('good-token'):
        for url in _all_urls():
            r = app_client.get(url)
            assert r.status_code == 401, (url, r.status_code)
            assert SECRET.encode() not in r.data


def test_forged_session_is_401(env, app_client):
    with _clerk_accepts('good-token'):
        for url in _all_urls():
            assert app_client.get(url, headers={'Authorization': 'Bearer forged'}).status_code == 401, url
        app_client.set_cookie('__session', 'forged')
        try:
            for url in _all_urls():
                assert app_client.get(url).status_code == 401, url
        finally:
            app_client.delete_cookie('__session')


def test_wrong_agent_key_is_401(env, app_client):
    with _clerk_accepts('good-token'):
        for url in _all_urls():
            assert app_client.get(url, headers={'X-Agent-Key': 'wrong'}).status_code == 401, url


def test_bearer_session_gets_normal_answers(env, app_client):
    sid = _first_style_id()
    with _clerk_accepts('good-token'):
        h = {'Authorization': 'Bearer good-token'}
        assert app_client.get('/api/canvas/styles', headers=h).status_code == 200
        assert 'styles' in app_client.get('/api/canvas/styles', headers=h).get_json()
        assert app_client.get(f'/api/canvas/styles/{sid}', headers=h).status_code == 200
        assert app_client.get(f'/api/canvas/styles/{sid}/preview', headers=h).status_code == 200
        assert app_client.get('/api/canvas/styles/from-website', headers=h).status_code == 200
        assert app_client.get('/api/canvas/styles/from-website/nosuchjob', headers=h).status_code == 404
        assert app_client.get(LINT, headers=h).status_code == 200
        assert app_client.get('/api/canvas/lint/missing-page', headers=h).status_code == 404


def test_session_cookie_gets_200(env, app_client):
    """The style picker page fetches with plain fetch(): the same-origin __session cookie is the credential."""
    app_client.set_cookie('__session', 'good-token')
    try:
        with _clerk_accepts('good-token'):
            assert app_client.get('/api/canvas/styles').status_code == 200
            assert app_client.get(LINT).status_code == 200
    finally:
        app_client.delete_cookie('__session')


def test_agent_key_gets_200(env, app_client):
    with _clerk_accepts('good-token'):
        assert app_client.get('/api/canvas/styles', headers={'X-Agent-Key': AGENT_KEY}).status_code == 200
        assert app_client.get(LINT, headers={'X-Agent-Key': AGENT_KEY}).status_code == 200


def test_canvas_auth_off_keeps_self_hosted_default_open(env, app_client, monkeypatch):
    monkeypatch.setattr(env, 'CANVAS_REQUIRE_AUTH', False)
    with _clerk_accepts('good-token'):
        assert app_client.get('/api/canvas/styles').status_code == 200
        assert app_client.get(LINT).status_code == 200


def test_style_writes_still_need_auth(env, app_client):
    with _clerk_accepts('good-token'):
        assert app_client.post('/api/canvas/styles', json={}).status_code == 401

"""Tests for the standalone Takeoff System route served at /takeoff/ (routes/takeoff_app.py)."""
from __future__ import annotations

from pathlib import Path

import pytest

OWNER = 'user_owner_a'
KEY_A = 'agent-key-tenant-a'
SBX_KEY = 'sbx-one-' + 'k' * 40
REPO_TAKEOFF_APP = Path(__file__).resolve().parent.parent / 'takeoff_app'
HTML = {'Accept': 'text/html,application/xhtml+xml'}


@pytest.fixture()
def appdir(tmp_path):
    d = tmp_path / 'takeoff_app'
    (d / 'assets' / 'js').mkdir(parents=True)
    (d / 'data').mkdir()
    (d / 'index.html').write_text('<!DOCTYPE html><html><head><title>Takeoff</title></head><body>ok</body></html>')
    (d / 'assets' / 'js' / 'app.js').write_text('export const v = 1;')
    (d / 'data' / 'fixture.json').write_text('{"jobs":[]}')
    (d / 'notes.txt').write_text('disallowed')
    outside = tmp_path / 'secret.js'
    outside.write_text('secret')
    (d / 'assets' / 'js' / 'link.js').symlink_to(outside)
    (d / 'linkdir').symlink_to(tmp_path)
    return d


def _make(monkeypatch, appdir, clerk=True):
    import routes.takeoff_app as ta
    monkeypatch.setattr(ta, 'TAKEOFF_APP_DIR', appdir)
    if clerk:
        monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    else:
        monkeypatch.delenv('CLERK_PUBLISHABLE_KEY', raising=False)
        monkeypatch.delenv('VITE_CLERK_PUBLISHABLE_KEY', raising=False)
        monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.setenv('AGENT_API_KEY', KEY_A)
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    monkeypatch.setenv('BIZ_SANDBOXES', 'one')
    monkeypatch.setenv('BIZ_SANDBOX_KEY_ONE', SBX_KEY)
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    if ta.takeoff_app_bp.name not in app.blueprints:
        app.register_blueprint(ta.takeoff_app_bp)
    return app.test_client()


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if user else None)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: user)


@pytest.fixture()
def client(monkeypatch, appdir):
    return _make(monkeypatch, appdir)


def test_owner_session_gets_live_takeoff_page_and_csp(client, monkeypatch):
    _as(monkeypatch, OWNER)
    r = client.get('/takeoff/', headers=HTML)
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "globalThis.JAMDASH_MODE='live'" in body
    assert 'globalThis.JAMBOT_TAKEOFF=' in body
    assert '"tenant": "tenant-a"' in body
    assert '/takeoff/takeoff-auth.js' in body
    assert body.index('jambot-takeoff-boot') < body.index('<title>')
    assert 'no-store' in r.headers['Cache-Control'] and 'no-transform' in r.headers['Cache-Control']
    csp = r.headers['Content-Security-Policy']
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert 'tailwindcss' not in csp and 'googleapis' not in csp


def test_no_session_html_redirects_preserving_safe_query_only(client, monkeypatch):
    _as(monkeypatch, None)
    r = client.get('/takeoff/?job=smith-shop-01&from=hub&evil=http://bad.example', headers=HTML)
    assert r.status_code == 302
    loc = r.headers['Location']
    assert loc.startswith('/?redirect=/takeoff/')
    assert 'job=smith-shop-01' in loc
    assert 'from=hub' in loc
    assert 'evil' not in loc


def test_no_session_non_html_is_401(client, monkeypatch):
    _as(monkeypatch, None)
    for path in ('/takeoff/', '/takeoff/assets/js/app.js', '/takeoff/version.json'):
        r = client.get(path, headers={'Accept': 'application/json'})
        assert r.status_code == 401, path
        assert r.get_json()['code'] == 'auth_required'


def test_agent_key_and_sandbox_gate(client, monkeypatch):
    _as(monkeypatch, None)
    assert client.get('/takeoff/', headers={'X-Agent-Key': KEY_A}).status_code == 200
    assert client.get('/takeoff/assets/js/app.js', headers={'X-Agent-Key': KEY_A}).status_code == 200
    assert client.get('/takeoff/', headers={'X-Agent-Key': SBX_KEY}).status_code == 403
    _as(monkeypatch, OWNER)
    r = client.get('/takeoff/', headers={'X-Agent-Key': 'wrong-key'})
    assert r.status_code == 403 and r.get_json()['code'] == 'agent_key_invalid'


def test_local_without_clerk_is_open(monkeypatch, appdir):
    c = _make(monkeypatch, appdir, clerk=False)
    r = c.get('/takeoff/')
    assert r.status_code == 200
    assert '"auth": false' in r.get_data(as_text=True)
    csp = r.headers['Content-Security-Policy']
    assert 'http://' not in csp and 'https://' not in csp


def test_security_refusals_and_redirects(client, monkeypatch):
    _as(monkeypatch, OWNER)
    assert client.get('/takeoff?job=abc-123').status_code == 308
    assert client.get('/takeoff?job=abc-123').headers['Location'].endswith('/takeoff/?job=abc-123')
    assert client.get('/takeoff/index.html').status_code == 302
    assert client.get('/takeoff/data/fixture.json').status_code == 404
    assert client.get('/takeoff/assets/js/link.js').status_code == 404
    assert client.get('/takeoff/linkdir/secret.js').status_code == 404
    assert client.get('/takeoff/notes.txt').status_code == 404
    assert client.get('/takeoff/../app.py').status_code == 404
    v = client.get('/takeoff/version.json')
    assert v.status_code == 200 and v.get_json()['mode'] == 'live' and v.get_json()['tenant'] == 'tenant-a'


def test_repo_takeoff_app_ships_without_fixtures():
    assert (REPO_TAKEOFF_APP / 'index.html').is_file()
    assert not (REPO_TAKEOFF_APP / 'data').exists()
    # Full standalone system assets present, live Jambot -eyes art present, zero purple/blue chrome overrides
    for rel in (
        'takeoff-auth.js',
        'assets/img/jambot-eyes-bust.webp',
        'assets/css/takeoff.css',
        'assets/js/app.js',
        'assets/js/api.js',
        'assets/js/plans.js',
        'assets/js/verbs.js',
        'assets/vendor/three/three.module.min.js',
    ):
        assert (REPO_TAKEOFF_APP / rel).is_file(), f'missing {rel}'
    css = (REPO_TAKEOFF_APP / 'assets/css/takeoff.css').read_text(encoding='utf-8').lower()
    for banned in ('purple', 'violet', 'indigo', '#6d4c9f', '#9d7cd8', '#1d4ed8', '#006fd6', '#0088ff'):
        assert banned not in css, f'forbidden color token in takeoff.css: {banned}'


def test_pk_live_derives_clerk_fapi_origin_into_csp_directives(monkeypatch, appdir):
    import base64
    import routes.takeoff_app as ta

    fapi_host = 'clerk.acme.example.com'
    pk_live = 'pk_live_' + base64.b64encode(f'{fapi_host}$'.encode('utf-8')).decode('ascii').rstrip('=')
    monkeypatch.setattr(ta, 'TAKEOFF_APP_DIR', appdir)
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', pk_live)
    monkeypatch.setenv('AGENT_API_KEY', KEY_A)
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')

    from app import create_app
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    if ta.takeoff_app_bp.name not in app.blueprints:
        app.register_blueprint(ta.takeoff_app_bp)
    c = app.test_client()
    _as(monkeypatch, OWNER)
    r = c.get('/takeoff/', headers=HTML)
    assert r.status_code == 200
    csp = r.headers['Content-Security-Policy']
    directives = {
        part.strip().split(' ', 1)[0]: part.strip().split(' ', 1)[1]
        for part in csp.split(';')
        if ' ' in part.strip()
    }
    expected_origin = f'https://{fapi_host}'
    for name in ('connect-src', 'script-src', 'frame-src'):
        assert expected_origin in directives[name], f'{expected_origin} missing from {name}: {directives[name]}'
        assert 'https://*.clerk.accounts.dev' in directives[name]

    # Negative controls: malformed/injection pk values fail closed (return None)
    assert ta._clerk_fapi_origin('not-a-key') is None
    bad_inj = 'pk_live_' + base64.b64encode(b'evil.example; script-src *$').decode('ascii')
    assert ta._clerk_fapi_origin(bad_inj) is None
    assert ta._clerk_fapi_origin('pk_live_!!!invalid-base64!!!') is None


def test_probation_readonly_for_owner_and_writable_for_platform_admin(monkeypatch, appdir):
    import json
    import re
    import services.auth as auth

    ADMIN_UID = 'user_platform_admin_test'
    c = _make(monkeypatch, appdir, clerk=True)
    monkeypatch.setenv('TAKEOFF_PROBATION', '1')
    monkeypatch.setattr(auth, 'is_platform_admin', lambda uid: uid == ADMIN_UID)

    def _boot_cfg(resp):
        m = re.search(r'globalThis\.JAMBOT_TAKEOFF=(\{.*?\});', resp.get_data(as_text=True))
        assert m, 'missing JAMBOT_TAKEOFF boot JSON'
        return json.loads(m.group(1))

    # 1. Tenant owner (not platform admin): probation=True, is_admin=False, readonly=True
    _as(monkeypatch, OWNER)
    r_owner = c.get('/takeoff/', headers=HTML)
    assert r_owner.status_code == 200
    cfg_owner = _boot_cfg(r_owner)
    assert cfg_owner['probation'] is True
    assert cfg_owner['is_admin'] is False
    assert cfg_owner['readonly'] is True
    v_owner = c.get('/takeoff/version.json').get_json()
    assert v_owner['probation'] is True and v_owner['is_admin'] is False and v_owner['readonly'] is True

    # 2. Platform admin: probation=True, is_admin=True, readonly=False (keeps write controls)
    _as(monkeypatch, ADMIN_UID)
    r_admin = c.get('/takeoff/', headers=HTML)
    assert r_admin.status_code == 200
    cfg_admin = _boot_cfg(r_admin)
    assert cfg_admin['probation'] is True
    assert cfg_admin['is_admin'] is True
    assert cfg_admin['readonly'] is False
    v_admin = c.get('/takeoff/version.json').get_json()
    assert v_admin['probation'] is True and v_admin['is_admin'] is True and v_admin['readonly'] is False

    # 3. Agent key: fail-closed non-admin (readonly=True during probation)
    _as(monkeypatch, None)
    r_agent = c.get('/takeoff/', headers={'X-Agent-Key': KEY_A})
    assert r_agent.status_code == 200
    cfg_agent = _boot_cfg(r_agent)
    assert cfg_agent['probation'] is True and cfg_agent['is_admin'] is False and cfg_agent['readonly'] is True

    # 4. TAKEOFF_PROBATION=0 lifts read-only for owner
    monkeypatch.setenv('TAKEOFF_PROBATION', '0')
    _as(monkeypatch, OWNER)
    cfg_off = _boot_cfg(c.get('/takeoff/', headers=HTML))
    assert cfg_off['probation'] is False and cfg_off['is_admin'] is False and cfg_off['readonly'] is False

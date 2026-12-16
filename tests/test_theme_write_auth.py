"""POST /api/theme and /api/theme/reset need a login; GET stays public (2026-11-27).

'/api/theme' sat on app.py's ALL-METHOD public prefix list ("loaded before Clerk init"), so a logged-out POST could
rewrite or reset the tenant's UI colours. The only read the login screen needs is the GET (ThemeManager.init ->
loadFromServer); the writes come from ThemeManager.saveTheme / resetTheme, which only the signed-in settings panel and
profile switcher call (same-origin fetch, __session cookie). The prefix now sits on the public-READ list.

These tests run the real gate: CLERK_PUBLISHABLE_KEY is set, so app.require_auth is registered.
"""
import json
import os

import pytest

import routes.theme as theme

AGENT_KEY = 'agent-key-theme-auth'


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_theme_auth')
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    tf = tmp_path / 'theme.json'
    tf.write_text(json.dumps({'primary': '#111111', 'accent': '#222222'}))
    monkeypatch.setattr(theme, 'THEME_FILE', tf)
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True})
    if 'theme' not in app.blueprints:       # server.py registers it, create_app() does not
        app.register_blueprint(theme.theme_bp)
    return app.test_client(), tf


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if user else None)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: user)


NEW = {'primary': '#abcdef', 'accent': '#123456'}


def test_anonymous_get_still_public(env, monkeypatch):
    client, _ = env
    _as(monkeypatch, None)
    r = client.get('/api/theme')
    assert r.status_code == 200 and r.get_json() == {'primary': '#111111', 'accent': '#222222'}


@pytest.mark.parametrize('path, body', [('/api/theme', NEW), ('/api/theme/reset', None)])
def test_anonymous_write_refused_and_file_unchanged(env, monkeypatch, path, body):
    client, tf = env
    _as(monkeypatch, None)
    before = tf.read_bytes()
    r = client.post(path, json=body) if body else client.post(path)
    assert r.status_code == 401
    assert tf.read_bytes() == before


def test_wrong_agent_key_refused(env, monkeypatch):
    client, tf = env
    _as(monkeypatch, None)
    before = tf.read_bytes()
    assert client.post('/api/theme', json=NEW, headers={'X-Agent-Key': 'wrong'}).status_code == 401
    assert tf.read_bytes() == before


def test_signed_in_owner_saves_and_resets(env, monkeypatch):
    client, tf = env
    _as(monkeypatch, 'user_123')
    assert client.post('/api/theme', json=NEW).get_json() == NEW
    assert json.loads(tf.read_text()) == NEW
    assert client.post('/api/theme/reset').status_code == 200
    assert json.loads(tf.read_text()) == theme.DEFAULT_THEME


def test_agent_key_can_save(env, monkeypatch):
    client, tf = env
    _as(monkeypatch, None)
    r = client.post('/api/theme', json=NEW, headers={'X-Agent-Key': AGENT_KEY})
    assert r.status_code == 200 and json.loads(tf.read_text()) == NEW

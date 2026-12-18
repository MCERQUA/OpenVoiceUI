"""Teleprompter backend: /api/teleprompter (generate) and /api/teleprompter/drafts (save, list).

Runs the real auth gate (CLERK_PUBLISHABLE_KEY set) so the auth-refused case is the production path.
"""
import json
import types

import pytest

import routes.teleprompter as tp

AGENT_KEY = 'agent-key-teleprompter'
HDR = {'X-Agent-Key': AGENT_KEY}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_teleprompter')
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    monkeypatch.delenv('ZAI_API_KEY', raising=False)
    monkeypatch.delenv('ZAI_FALLBACK_API_KEY', raising=False)
    up = tmp_path / 'uploads'
    up.mkdir()
    monkeypatch.setattr(tp, 'TP_DIR', up / 'teleprompter')
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True})
    if 'teleprompter' not in app.blueprints:    # server.py registers it, create_app() does not
        app.register_blueprint(tp.teleprompter_bp)
    return app.test_client(), up


def _anon(monkeypatch):
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: None)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: None)


DRAFT = {'script': 'hello world', 'blogTitle': 'T', 'blogDraft': 'B', 'captions': ['c1', 'c2']}


@pytest.mark.parametrize('method, path', [
    ('post', '/api/teleprompter'), ('post', '/api/teleprompter/drafts'), ('get', '/api/teleprompter/drafts')])
def test_anonymous_refused(env, monkeypatch, method, path):
    client, up = env
    _anon(monkeypatch)
    r = getattr(client, method)(path, json={'topic': 'x'} if method == 'post' else None)
    assert r.status_code == 401
    assert not (up / 'teleprompter').exists()


def test_generate_not_configured_is_501(env):
    client, _ = env
    r = client.post('/api/teleprompter', json={'topic': 'roof leaks', 'niche': 'roofing'}, headers=HDR)
    assert r.status_code == 501
    assert 'not configured' in r.get_json()['error']


def test_generate_ok(env, monkeypatch):
    client, _ = env
    monkeypatch.setenv('ZAI_API_KEY', 'k')
    out = {'script': 'S', 'blogTitle': 'BT', 'blogDraft': 'BD', 'captions': ['a', 'b']}
    fake = types.SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: {'content': [{'type': 'text', 'text': 'here: ' + json.dumps(out)}]})
    import services.zai_direct as z
    monkeypatch.setattr(z, 'zai_messages_post', lambda payload, timeout=30, session=None: fake)
    r = client.post('/api/teleprompter', json={'topic': 'roof leaks', 'niche': 'roofing'}, headers=HDR)
    assert r.status_code == 200 and r.get_json() == out


def test_generate_validation_and_oversize(env):
    client, _ = env
    assert client.post('/api/teleprompter', json={'niche': 'x'}, headers=HDR).status_code == 400
    assert client.post('/api/teleprompter', json={'topic': 't' * (tp.MAX_TOPIC + 1)}, headers=HDR).status_code == 400
    assert client.post('/api/teleprompter', json={'topic': ['x']}, headers=HDR).status_code == 400
    big = {'topic': 'x', 'niche': 'y' * (tp.MAX_BODY_BYTES + 10)}
    assert client.post('/api/teleprompter', json=big, headers=HDR).status_code == 413


def test_drafts_roundtrip(env):
    client, up = env
    assert client.get('/api/teleprompter/drafts', headers=HDR).get_json() == {'drafts': []}
    r = client.post('/api/teleprompter/drafts', json=DRAFT, headers=HDR)
    assert r.status_code == 200 and r.get_json()['ok'] is True
    did = r.get_json()['id']
    client.post('/api/teleprompter/drafts', json=dict(DRAFT, script='second'), headers=HDR)
    drafts = client.get('/api/teleprompter/drafts', headers=HDR).get_json()['drafts']
    assert len(drafts) == 2 and drafts[1]['id'] == did and drafts[0]['script'] == 'second'
    assert {'id', 'createdAt', 'script', 'blogTitle', 'blogDraft', 'captions'} <= set(drafts[0])
    assert json.loads((up / 'teleprompter' / 'drafts.json').read_text())[0]['id'] == did


def test_drafts_oversize_and_bad_input(env):
    client, up = env
    assert client.post('/api/teleprompter/drafts', json=dict(DRAFT, script='s' * (tp.MAX_SCRIPT + 1)), headers=HDR).status_code == 400
    assert client.post('/api/teleprompter/drafts', json=dict(DRAFT, captions=['c'] * (tp.MAX_CAPTIONS + 1)), headers=HDR).status_code == 400
    assert client.post('/api/teleprompter/drafts', json=dict(DRAFT, captions=[1]), headers=HDR).status_code == 400
    assert client.post('/api/teleprompter/drafts', json={}, headers=HDR).status_code == 400
    assert client.post('/api/teleprompter/drafts', json=dict(DRAFT, blogDraft='b' * (tp.MAX_BODY_BYTES + 1)), headers=HDR).status_code == 413
    assert client.get('/api/teleprompter/drafts', headers=HDR).get_json() == {'drafts': []}

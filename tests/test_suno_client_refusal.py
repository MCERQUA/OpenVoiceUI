"""Client-tenant refusal for reseller Suno (host ruling 2026-12-10).

Stubbed HTTP only: no test reaches sunoapi.org or spends a credit.
"""
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

import routes.suno as suno
import routes.story as story
from services import suno_client_guard as guard


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.delenv('SUNO_CLIENT_REFUSAL', raising=False)
    monkeypatch.setattr(guard, '_KILL', [tmp_path / 'no-such.off'])
    monkeypatch.setattr(guard, '_ALLOWLIST_FILES', [tmp_path / 'no-such.txt'])
    monkeypatch.setattr(guard, '_LOGS', [tmp_path / 'refusal.jsonl'])
    return tmp_path


@pytest.fixture
def client():
    app = Flask(__name__)
    app.register_blueprint(suno.suno_bp)
    return app.test_client()


def _gen(client):
    with patch.object(suno, 'SUNO_API_KEY', 'stub-key'), \
         patch('routes.suno.http_requests') as req:
        req.post.return_value = MagicMock(status_code=200, json=lambda: {'data': {'taskId': 't'}})
        resp = client.get('/api/suno?action=generate&prompt=x')
        return resp, req


def test_default_off_client_not_refused(client, monkeypatch):
    monkeypatch.setenv('JAMBOT_TENANT', 'acme-client')
    resp, req = _gen(client)
    assert resp.status_code != 403
    assert guard.check('generate', tenant='acme-client') is None


def test_client_tenant_refused_on_route(client, monkeypatch, _isolate):
    monkeypatch.setenv('SUNO_CLIENT_REFUSAL', 'on')
    monkeypatch.setenv('JAMBOT_TENANT', 'acme-client')
    resp, req = _gen(client)
    assert resp.status_code == 403
    assert resp.get_json()['refused'] is True
    assert not req.post.called
    assert 'acme-client' in (_isolate / 'refusal.jsonl').read_text()


def test_test_dev_allowed_on_route(client, monkeypatch):
    monkeypatch.setenv('JAMBOT_TENANT', 'test-dev')
    resp, _ = _gen(client)
    assert resp.status_code != 403


def test_no_tenant_env_allowed(client, monkeypatch):
    monkeypatch.delenv('JAMBOT_TENANT', raising=False)
    resp, _ = _gen(client)
    assert resp.status_code != 403


def test_kill_switch_env_honoured(client, monkeypatch):
    monkeypatch.setenv('JAMBOT_TENANT', 'acme-client')
    monkeypatch.setenv('SUNO_CLIENT_REFUSAL', 'off')
    resp, _ = _gen(client)
    assert resp.status_code != 403


def test_kill_switch_file_honoured(client, monkeypatch, tmp_path):
    off = tmp_path / 'x.off'
    off.write_text('')
    monkeypatch.setattr(guard, '_KILL', [off])
    monkeypatch.setenv('JAMBOT_TENANT', 'acme-client')
    resp, _ = _gen(client)
    assert resp.status_code != 403


def test_read_only_action_not_refused(client, monkeypatch):
    monkeypatch.setenv('JAMBOT_TENANT', 'acme-client')
    resp = client.get('/api/suno?action=list')
    assert resp.status_code != 403


def test_story_sound_refused_for_client(monkeypatch, tmp_path):
    monkeypatch.setenv('SUNO_CLIENT_REFUSAL', 'on')
    monkeypatch.setenv('JAMBOT_TENANT', 'acme-client')
    with patch('routes.story.httpx') as h:
        ok = story.gen_suno_sound('p', False, 'Any', tmp_path / 'o.mp3')
    assert ok is False
    assert not h.post.called


def test_story_sound_allowed_for_test_dev(monkeypatch, tmp_path):
    monkeypatch.setenv('JAMBOT_TENANT', 'test-dev')
    with patch('routes.story.httpx') as h:
        h.post.return_value = MagicMock(status_code=500, text='stub')
        story.gen_suno_sound('p', False, 'Any', tmp_path / 'o.mp3')
    assert h.post.called


def test_story_sound_kill_switch(monkeypatch, tmp_path):
    monkeypatch.setenv('JAMBOT_TENANT', 'acme-client')
    monkeypatch.setenv('SUNO_CLIENT_REFUSAL', 'off')
    with patch('routes.story.httpx') as h:
        h.post.return_value = MagicMock(status_code=500, text='stub')
        story.gen_suno_sound('p', False, 'Any', tmp_path / 'o.mp3')
    assert h.post.called

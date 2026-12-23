"""Every open page hears about every song being made, whoever started it.

The page followed only the job its own tag started. routes/suno.py now tells a listener
(server.py: a `song_job` frame on each push socket) when a song starts, finishes or
fails, and GET /api/suno?action=active lists the running ones for a page that was not
connected. No test reaches sunoapi.org or the network.
"""
import json
import os
import queue
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import requests

import routes.music as music
import routes.suno as suno

from tests.test_push_socket import ROOT, SERVER_PY

AGENT_KEY = 'agent-key-suno-active'


def _resp(payload=None, body=b'ID3fake-mp3'):
    r = MagicMock()
    r.status_code = 200
    r.text = json.dumps(payload or {})
    r.json.return_value = payload or {}
    r.headers = {'Content-Length': str(len(body))}
    r.iter_content.return_value = [body]
    return r


class Provider:
    def __init__(self):
        self.status = {}     # task_id -> record-info 'data'
        self.n = 0

    def post(self, url, *a, **kw):
        self.n += 1
        return _resp({'code': 200, 'data': {'taskId': f'task-{self.n}'}})

    def get(self, url, *a, **kw):
        if 'record-info' in url:
            return _resp({'code': 200, 'data': self.status[kw['params']['taskId']]})
        return _resp()


@pytest.fixture(scope='module')
def app_client():
    """The real app with the sign-in gate ENFORCED."""
    saved = {k: os.environ.get(k) for k in ('CLERK_PUBLISHABLE_KEY', 'AGENT_API_KEY')}
    os.environ['CLERK_PUBLISHABLE_KEY'] = 'pk_test_suno_active'
    os.environ['AGENT_API_KEY'] = AGENT_KEY
    try:
        from app import create_app
        app, _ = create_app(config_override={'TESTING': True})
        if 'suno' not in app.blueprints:
            app.register_blueprint(suno.suno_bp)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return app.test_client()


@pytest.fixture
def env(tmp_path, monkeypatch, app_client):
    gm = tmp_path / 'generated_music'
    gm.mkdir()
    (gm / 'generated_metadata.json').write_text('{}')
    for mod in (suno, music):
        monkeypatch.setattr(mod, 'GENERATED_MUSIC_DIR', gm)
    monkeypatch.setattr(suno, 'GENERATED_METADATA_FILE', gm / 'generated_metadata.json')
    monkeypatch.setattr(suno, 'SUNO_API_KEY', 'test-key')
    monkeypatch.setattr(suno, 'SUNO_CALLBACK_URL', '')
    monkeypatch.setattr(suno, 'SUNO_WEBHOOK_SECRET', '')
    for name, value in (('suno_jobs', {}), ('completed_songs_queue', []), ('failed_songs_queue', []),
                        ('_collecting_jobs', set())):
        monkeypatch.setattr(suno, name, value)
    monkeypatch.setattr(suno, '_provider_receipt', lambda *a, **k: None)
    monkeypatch.setattr(suno, '_is_safe_download_url', lambda url: True)
    monkeypatch.setattr(suno, '_schedule_lyrics_fetch', lambda *a, **k: None)
    provider = Provider()
    monkeypatch.setattr(requests, 'post', provider.post)
    monkeypatch.setattr(requests, 'get', provider.get)
    heard = []
    monkeypatch.setattr(suno, '_job_listener', heard.append)
    e = MagicMock()
    e.client, e.provider, e.heard, e.gm = app_client, provider, heard, gm
    return e


def _api(env, query):
    return env.client.get(f'/api/suno?{query}', headers={'X-Agent-Key': AGENT_KEY}).get_json()


def _active(env):
    return _api(env, 'action=active')['jobs']


def _start(env, title):
    """A song asked for through the API, no page involved."""
    r = _api(env, f'action=generate&prompt=a+{title}&title={title}')
    assert r['action'] == 'generating', r
    return r['job_id'], r['task_id']


def _finished(env, job_id, task_id, title):
    suno.suno_jobs[job_id]['created_at'] -= 60
    env.provider.status[task_id] = {'status': 'SUCCESS', 'response': {'sunoData': [
        {'id': f'clip-{task_id}', 'title': title, 'duration': 30,
         'audioUrl': 'https://tempfile.aiquickdraw.com/a.mp3'}]}}


def _events(env):
    return [(f['event'], f['title']) for f in env.heard]


def test_a_song_started_by_api_shows_up_and_goes_away(env):
    job_id, task_id = _start(env, 'Alpha')
    assert [(j['job_id'], j['title'], j['kind']) for j in _active(env)] == [(job_id, 'Alpha', 'song')]
    _finished(env, job_id, task_id, 'Alpha')
    assert _api(env, f'action=status&job_id={job_id}')['status'] == 'complete'
    assert _active(env) == []
    assert _events(env) == [('started', 'Alpha'), ('done', 'Alpha')]


def test_two_songs_at_once(env):
    one, _ = _start(env, 'One')
    two, task_two = _start(env, 'Two')
    assert {j['job_id'] for j in _active(env)} == {one, two}
    _finished(env, two, task_two, 'Two')
    _api(env, f'action=status&job_id={two}')
    assert [j['job_id'] for j in _active(env)] == [one]


def test_failure_is_told_once_however_often_it_is_asked(env):
    job_id, task_id = _start(env, 'Bad')
    suno.suno_jobs[job_id]['created_at'] -= 60
    env.provider.status[task_id] = {'status': 'GENERATE_AUDIO_FAILED'}
    for _ in range(3):
        assert _api(env, f'action=status&job_id={job_id}')['status'] == 'failed'
    assert _events(env) == [('started', 'Bad'), ('failed', 'Bad')]
    assert len(suno.failed_songs_queue) == 1 and _active(env) == []


def test_completion_by_webhook_is_told(env):
    _, task_id = _start(env, 'Hook')
    env.client.post('/api/suno/callback', json={'code': 200, 'data': {
        'callbackType': 'complete', 'task_id': task_id,
        'data': [{'id': 'c1', 'title': 'Hook', 'audio_url': 'https://tempfile.aiquickdraw.com/a.mp3'}]}})
    assert _events(env) == [('started', 'Hook'), ('done', 'Hook')]


def test_one_request_at_a_time_collects_a_job(env):
    job_id, task_id = _start(env, 'Busy')
    _finished(env, job_id, task_id, 'Busy')
    suno._collecting_jobs.add(job_id)            # another page's poll is downloading it
    assert _api(env, f'action=status&job_id={job_id}')['status'] == 'generating'
    assert suno.completed_songs_queue == []


def test_effects_and_process_jobs_are_not_songs_and_old_jobs_drop_out(env):
    now = time.time()
    suno.suno_jobs.update({
        'sfx': {'status': 'generating', 'kind': 'sfx', 'created_at': now},
        'wav': {'status': 'generating', 'kind': 'wav_convert', 'process_only': True, 'created_at': now},
        'old': {'status': 'generating', 'created_at': now - suno.ACTIVE_JOB_MAX_AGE_S - 1},
        'ok': {'status': 'generating', 'kind': 'jingle', 'title': 'J', 'created_at': now - 7},
    })
    assert _active(env) == [{'job_id': 'ok', 'title': 'J', 'kind': 'jingle', 'elapsed_seconds': 7}]
    for key in ('sfx', 'wav'):
        suno._notify_job('done', key, suno.suno_jobs[key])
    assert env.heard == []


def test_a_broken_listener_never_breaks_making_a_song(env, monkeypatch):
    def boom(frame):
        raise RuntimeError('socket gone')
    monkeypatch.setattr(suno, '_job_listener', boom)
    job_id, task_id = _start(env, 'Still')
    _finished(env, job_id, task_id, 'Still')
    assert _api(env, f'action=status&job_id={job_id}')['status'] == 'complete'
    assert len(suno.completed_songs_queue) == 1


def test_unsigned_active_is_refused(env):
    _start(env, 'Private')
    with patch('services.auth.get_token_from_request', return_value=None), \
         patch('services.auth.verify_clerk_token', return_value=None):
        r = env.client.get('/api/suno?action=active')
        assert r.status_code == 401
        assert 'Private' not in r.get_data(as_text=True)


def test_server_sends_the_frame_to_every_open_page():
    import ast
    tree = ast.parse(SERVER_PY.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'push_song_job')
    a, b = queue.Queue(), queue.Queue()
    ns = {'json': json, '_push_clients_lock': threading.Lock(), '_push_clients': {'a': a, 'b': b}}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(SERVER_PY), 'exec'), ns)
    ns['push_song_job']({'event': 'started', 'job_id': 'j', 'title': 't', 'kind': 'song'})
    assert json.loads(a.get_nowait()) == json.loads(b.get_nowait()) == {
        'type': 'song_job', 'event': 'started', 'job_id': 'j', 'title': 't', 'kind': 'song'}
    assert 'set_job_listener(push_song_job)' in (ROOT / 'server.py').read_text()

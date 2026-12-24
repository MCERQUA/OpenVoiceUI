"""What an unsigned Suno callback may make the server download (SUNO_WEBHOOK_SECRET unset).

The known-task check (test_suno_callback_known_task.py) still let anyone holding a task id
point the download at any public https host. A webhook download is now limited to the
provider's file hosts, on every redirect hop, and a refusal marks nothing done.
No test reaches the network.
"""
import json
from unittest.mock import MagicMock

import pytest
import requests

import routes.suno as suno

from tests.test_suno_callback_known_task import (  # noqa: F401  (env is a fixture)
    _job, _log_submitted, _media, _meta, _mp3s, _song_cb, env)

GOOD = 'https://tempfile.aiquickdraw.com/s.mp3'


def _saved_files(gm):
    return [p.name for p in gm.rglob('*') if p.suffix in ('.mp3', '.wav', '.mp4')]


@pytest.mark.parametrize('url', [
    'https://evil.example/x.mp3',
    'http://tempfile.aiquickdraw.com/x.mp3',
    'https://aiquickdraw.com.evil.example/x.mp3',
    'https://evilaiquickdraw.com/x.mp3',
    'https://evil.example\\@tempfile.aiquickdraw.com/x.mp3',
    'https://user@tempfile.aiquickdraw.com/x.mp3',
    'https://tempfile.aiquickdraw.com:8443/x.mp3',
])
def test_song_from_a_foreign_address_is_refused_and_stays_retryable(env, url):
    _job('task-a')
    r = env.client.post('/api/suno/callback', json=_song_cb('task-a', url=url))
    assert r.status_code == 503 and r.get_json()['reason'] == 'download_refused'
    assert env.gets == [] and _mp3s(env.gm) == [] and _meta(env.gm) == {}
    assert suno.suno_jobs['job-task-a']['status'] == 'generating'
    assert '"refused"' in (env.gm / 'suno-task-log.jsonl').read_text()
    # the same task with the real address still lands
    assert env.client.post('/api/suno/callback', json=_song_cb('task-a', url=GOOD)).status_code == 200
    assert _mp3s(env.gm) == ['real-song.mp3']


def test_redirect_to_a_foreign_host_is_refused(env, monkeypatch):
    fetched = []

    def _get(url, *a, **kw):
        fetched.append(url)
        if url == GOOD:
            r = MagicMock()
            r.status_code, r.headers = 302, {'Location': 'https://evil.example/x.mp3'}
            return r
        return _media()
    monkeypatch.setattr(requests, 'get', _get)
    _job('task-b')
    r = env.client.post('/api/suno/callback', json=_song_cb('task-b', url=GOOD))
    assert r.status_code == 503
    assert fetched == [GOOD] and _mp3s(env.gm) == [] and suno.completed_songs_queue == []


@pytest.mark.parametrize('data', [
    {'task_id': 'task-c', 'audioWavUrl': 'https://evil.example/x.wav'},
    {'task_id': 'task-c', 'video_url': 'https://evil.example/v.mp4'},
    {'task_id': 'task-c', 'vocal_removal_info': {'vocal_url': 'https://evil.example/v.mp3'}},
])
def test_wav_video_and_stems_from_a_foreign_host_are_refused(env, data):
    _log_submitted(env.gm, 'task-c')
    r = env.client.post('/api/suno/callback', json={'code': 200, 'data': data})
    assert r.status_code == 503
    assert env.gets == [] and _saved_files(env.gm) == []


def test_the_id_that_was_checked_is_the_id_that_is_used(env):
    """A known `taskId` beside an unknown `task_id` must not steer the saved file."""
    _log_submitted(env.gm, 'known1')
    env.client.post('/api/suno/callback', json={'code': 200, 'data': {
        'taskId': 'known1', 'task_id': 'attacker', 'audioWavUrl': 'https://tempfile.aiquickdraw.com/x.wav'}})
    names = _saved_files(env.gm)
    assert len(names) == 1 and 'known1' in names[0] and 'attacker' not in names[0]


def test_a_real_song_finishing_after_a_restart_is_still_saved(env):
    """Nothing in memory: only the durable 'submitted' row knows the task."""
    _log_submitted(env.gm, 'before-restart')
    assert suno.suno_jobs == {}
    r = env.client.post('/api/suno/callback', json=_song_cb('before-restart', url=GOOD))
    assert r.get_json() == {'status': 'ok'}
    assert _mp3s(env.gm) == ['real-song.mp3']

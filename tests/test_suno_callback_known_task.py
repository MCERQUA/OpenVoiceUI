"""/api/suno/callback acts only for a taskId this tenant submitted (2026-11-27).

The callback is public (Suno posts from outside, no Clerk session) and SUNO_WEBHOOK_SECRET is unset fleet-wide, so a
logged-out caller could post a "complete" payload and the server downloaded the caller's https URL into
generated_music/ and wrote its title/lyrics into the metadata the agent and UI read, repeatably. Now a callback is
processed only when its taskId is in this worker's suno_jobs, a stem pending marker, or a 'submitted' row of the
durable suno-task-log.jsonl (so jobs submitted before a roll, or by another worker, still complete). A finished song
task is not saved twice.

No test reaches sunoapi.org or the network: requests.get is a recorder.
"""
import json
from unittest.mock import MagicMock

import pytest
import requests

import routes.music as music
import routes.suno as suno


def _media(body=b'ID3fake-mp3'):
    r = MagicMock()
    r.status_code = 200
    r.headers = {'Content-Length': str(len(body))}
    r.iter_content.return_value = [body]
    return r


@pytest.fixture
def env(tmp_path, monkeypatch):
    gm = tmp_path / 'generated_music'
    gm.mkdir()
    (gm / 'generated_metadata.json').write_text('{}')
    for mod in (suno, music):
        monkeypatch.setattr(mod, 'GENERATED_MUSIC_DIR', gm)
    monkeypatch.setattr(suno, 'GENERATED_METADATA_FILE', gm / 'generated_metadata.json')
    monkeypatch.setattr(suno, 'SUNO_API_KEY', 'test-key')
    monkeypatch.setattr(suno, 'SUNO_CALLBACK_URL', '')
    monkeypatch.setattr(suno, 'SUNO_WEBHOOK_SECRET', '')
    monkeypatch.setattr(suno, 'suno_jobs', {})
    monkeypatch.setattr(suno, 'completed_songs_queue', [])
    monkeypatch.setattr(suno, 'failed_songs_queue', [])
    monkeypatch.setattr(suno, '_provider_receipt', lambda *a, **k: None)
    monkeypatch.setattr(suno, '_is_safe_download_url', lambda url: True)
    monkeypatch.setattr(suno, '_schedule_lyrics_fetch', lambda *a, **k: None)
    monkeypatch.setattr(suno, '_stems_dir', lambda: tmp_path / 'no-stems')
    gets = []

    def _get(url, *a, **kw):
        gets.append(url)
        return _media()
    monkeypatch.setattr(requests, 'get', _get)
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True})
    if 'suno' not in app.blueprints:
        app.register_blueprint(suno.suno_bp)
    e = MagicMock()
    e.client, e.gm, e.gets = app.test_client(), gm, gets
    return e


def _song_cb(task_id, clip_id='aud-1', url='https://tempfile.aiquickdraw.com/s.mp3', title='Real Song', key='task_id'):
    return {'code': 200, 'msg': 'All generated successfully.',
            'data': {'callbackType': 'complete', key: task_id,
                     'data': [{'id': clip_id, 'audio_url': url, 'title': title,
                               'prompt': '[Verse]\nla', 'duration': 30}]}}


def _mp3s(gm):
    return sorted(p.name for p in gm.glob('*.mp3'))


def _meta(gm):
    return json.loads((gm / 'generated_metadata.json').read_text())


def _log_submitted(gm, task_id, event='submitted'):
    with open(gm / 'suno-task-log.jsonl', 'a') as f:
        f.write(json.dumps({'ts': '2026-11-27T00:00:00+00:00', 'event': event, 'op': 'song',
                            'task_id': task_id}) + '\n')


def _job(task_id):
    suno.suno_jobs[f'job-{task_id}'] = {'status': 'generating', 'task_id': task_id, 'kind': 'song',
                                        'prompt': 'p', 'title': 'Real Song', 'style': 'rock'}


# --- rejected: a taskId nobody here submitted ---------------------------------------------------

@pytest.mark.parametrize('key', ['task_id', 'taskId'])
def test_unknown_task_song_callback_ignored_no_side_effect(env, key):
    r = env.client.post('/api/suno/callback', json=_song_cb('forged-task-1', title='Injected', key=key))
    assert r.status_code == 200 and r.get_json()['status'] == 'ignored'
    assert _mp3s(env.gm) == [] and _meta(env.gm) == {}
    assert env.gets == [] and suno.completed_songs_queue == []


def test_callback_without_task_id_ignored(env):
    cb = _song_cb('x')
    del cb['data']['task_id']
    assert env.client.post('/api/suno/callback', json=cb).get_json()['status'] == 'ignored'
    assert _mp3s(env.gm) == [] and env.gets == []


def test_a_log_row_that_is_not_a_submission_does_not_count(env):
    _log_submitted(env.gm, 'seen-task', event='clip')
    _log_submitted(env.gm, 'seen-task-longer')          # substring of another id is not a match
    assert env.client.post('/api/suno/callback', json=_song_cb('seen-task')).get_json()['status'] == 'ignored'
    assert _mp3s(env.gm) == []


@pytest.mark.parametrize('cb', [
    {'code': 200, 'msg': 'ok', 'data': {'task_id': 'forged-wav', 'audioWavUrl': 'https://tempfile.aiquickdraw.com/x.wav'}},
    {'code': 200, 'msg': 'ok', 'data': {'task_id': 'forged-mp4', 'video_url': 'https://tempfile.aiquickdraw.com/v.mp4'}},
    {'code': 200, 'msg': 'ok', 'data': {'callbackType': 'complete', 'taskId': 'forged-lyr',
                                        'data': [{'text': 'injected', 'title': 't', 'status': 'complete'}]}},
    {'code': 200, 'msg': 'ok', 'data': {'task_id': 'forged-stem',
                                        'vocal_removal_info': {'vocal_url': 'https://tempfile.aiquickdraw.com/v.mp3'}}},
])
def test_unknown_task_process_and_stem_callbacks_ignored(env, cb):
    assert env.client.post('/api/suno/callback', json=cb).get_json()['status'] == 'ignored'
    assert env.gets == []
    assert [p for p in env.gm.rglob('*') if p.is_file() and p.name != 'generated_metadata.json'] == []


def test_unknown_task_error_callback_does_not_queue_a_failure(env):
    cb = {'code': 200, 'msg': 'x', 'data': {'callbackType': 'error', 'task_id': 'forged-err',
                                            'errorMessage': 'fake failure'}}
    assert env.client.post('/api/suno/callback', json=cb).get_json()['status'] == 'ignored'
    assert suno.failed_songs_queue == []


def test_non_json_body_ignored(env):
    r = env.client.post('/api/suno/callback', data='not json', content_type='text/plain')
    assert r.status_code == 200 and r.get_json()['status'] == 'ignored'


# --- accepted: a task this tenant submitted ------------------------------------------------------

def test_pending_job_in_memory_is_accepted(env):
    _job('real-task-1')
    r = env.client.post('/api/suno/callback', json=_song_cb('real-task-1'))
    assert r.get_json() == {'status': 'ok'}
    assert _mp3s(env.gm) == ['real-song.mp3']
    assert _meta(env.gm)['real-song.mp3']['task_id'] == 'real-task-1'
    assert len(suno.completed_songs_queue) == 1
    assert suno.suno_jobs['job-real-task-1']['status'] == 'complete'


def test_submitted_row_in_durable_log_is_accepted_without_memory(env):
    """A job submitted before the roll (or by another worker): only the task log knows it."""
    _log_submitted(env.gm, 'pre-roll-task')
    assert env.client.post('/api/suno/callback', json=_song_cb('pre-roll-task', key='taskId')).get_json() == {
        'status': 'ok'}
    assert _mp3s(env.gm) == ['real-song.mp3'] and len(suno.completed_songs_queue) == 1


def test_known_wav_task_still_saves(env):
    _log_submitted(env.gm, 'wav-task-9')
    cb = {'code': 200, 'msg': 'ok', 'data': {'task_id': 'wav-task-9', 'audioWavUrl': 'https://tempfile.aiquickdraw.com/x.wav'}}
    assert env.client.post('/api/suno/callback', json=cb).get_json() == {'status': 'ok'}
    assert len(list((env.gm / 'wav').glob('*.wav'))) == 1


# --- replay of a completed task -----------------------------------------------------------------

def test_replay_of_the_same_callback_makes_no_duplicate(env):
    _job('real-task-2')
    cb = _song_cb('real-task-2')
    env.client.post('/api/suno/callback', json=cb)
    r = env.client.post('/api/suno/callback', json=cb)
    assert r.status_code == 200
    assert _mp3s(env.gm) == ['real-song.mp3']
    assert len(suno.completed_songs_queue) == 1 and len(env.gets) == 1


def test_replay_with_a_different_clip_for_a_finished_task_makes_no_new_file(env):
    _job('real-task-3')
    env.client.post('/api/suno/callback', json=_song_cb('real-task-3'))
    r = env.client.post('/api/suno/callback', json=_song_cb('real-task-3', clip_id='aud-OTHER',
                                                             url='https://evil.example/x.mp3', title='Injected'))
    assert r.get_json() == {'status': 'ok', 'duplicate': True}
    assert _mp3s(env.gm) == ['real-song.mp3']
    assert _meta(env.gm)['real-song.mp3']['title'] == 'Real Song'
    assert len(suno.completed_songs_queue) == 1 and len(env.gets) == 1


def test_callback_after_the_poller_saved_the_song_is_a_no_op(env):
    _log_submitted(env.gm, 'polled-task')
    (env.gm / 'polled.mp3').write_bytes(b'mp3')
    (env.gm / 'generated_metadata.json').write_text(json.dumps(
        {'polled.mp3': {'title': 'Polled', 'suno_id': 'aud-p', 'task_id': 'polled-task'}}))
    r = env.client.post('/api/suno/callback', json=_song_cb('polled-task', clip_id='aud-p'))
    assert r.get_json()['duplicate'] is True
    assert _mp3s(env.gm) == ['polled.mp3'] and env.gets == [] and suno.completed_songs_queue == []

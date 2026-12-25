"""Every open page hears about every song being made, whoever started it.

The page followed only the job its own tag started. routes/suno.py now tells a listener
(server.py: a `song_job` frame on each push socket) when a song starts, finishes or
fails, and GET /api/suno?action=active lists the running ones for a page that was not
connected. No test reaches sunoapi.org or the network.
"""
import json
import os
import queue
import subprocess
import sys
import textwrap
import threading
import time
import types
from unittest.mock import MagicMock, patch

import pytest
import requests

import routes.music as music
import routes.suno as suno

from tests.test_push_socket import ROOT, SERVER_PY

AGENT_KEY = 'agent-key-suno-active'
_REAL_FETCH = suno._schedule_lyrics_fetch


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
                        ('_collecting_jobs', set()), ('_collector_on', False), ('_collector_thread', None)):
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


# --- the server collects its own songs: no page, no webhook ---------------------------------------

def _later(seconds=200):
    suno._collect_due(time.time() + seconds)


def _mp3s(env):
    return sorted(p.name for p in env.gm.glob('*.mp3'))


def _log(env, **row):
    with open(env.gm / 'suno-task-log.jsonl', 'a') as f:
        ts = suno.datetime.fromtimestamp(time.time() - 300, suno.timezone.utc).isoformat()
        f.write(json.dumps({'ts': ts, **row}) + '\n')


def test_the_server_collects_a_song_no_page_asks_for(env):
    job_id, task_id = _start(env, 'Locked')
    _finished(env, job_id, task_id, 'Locked')
    _later()
    assert _mp3s(env) == ['locked.mp3'] and suno.suno_jobs[job_id]['status'] == 'complete'
    assert _events(env) == [('started', 'Locked'), ('done', 'Locked')]
    _later(1000)                                   # nothing left: no second copy, no second notice
    assert _mp3s(env) == ['locked.mp3'] and len(suno.completed_songs_queue) == 1
    assert env.provider.n == 1                     # nothing was submitted again


def test_the_thread_collects_and_then_ends(env, monkeypatch):
    job_id, task_id = _start(env, 'Thread')
    assert suno._collector_thread is None          # not before server.py turns it on
    _finished(env, job_id, task_id, 'Thread')
    suno.suno_jobs[job_id]['created_at'] -= 600
    monkeypatch.setattr(suno, '_collector_sleep', lambda: time.sleep(0.01))
    suno.start_collector()
    thread = suno._collector_thread
    if thread is not None:
        thread.join(5)
    assert _mp3s(env) == ['thread.mp3'] and suno._collector_thread is None


def test_a_new_song_wakes_the_collector_and_an_empty_start_leaves_none(env, monkeypatch):
    started = []

    class Recorded:
        def __init__(self, **kw):
            started.append(kw)

        def start(self):
            pass
    # Only routes.suno gets the stand-in. Replacing threading.Thread itself left every Timer made
    # meanwhile (the rate limiter's) half built, and later requests failed on it.
    monkeypatch.setattr(suno, 'threading', types.SimpleNamespace(Thread=Recorded))
    assert threading.Timer(60, int).is_alive() is False
    monkeypatch.setattr(suno, '_collector_on', True)
    suno._collector_run(True)                      # no log, no jobs: returns at once
    assert suno.suno_jobs == {} and started == []
    _start(env, 'Wake')
    assert len(started) == 1


def test_an_unsaved_task_comes_back_after_a_restart(env):
    _log(env, event='submitted', op='song', task_id='lost-1', title='Lost')
    _log(env, event='submitted', op='song', task_id='saved-1', title='Saved')
    _log(env, filename='saved.mp3', task_id='saved-1', suno_id='c')
    _log(env, event='submitted', op='song', task_id='failed-1', title='F')
    _log(env, event='failed', op='song', task_id='failed-1')
    _log(env, event='submitted', op='song', task_id='gone-1', title='G')
    _log(env, event='gave_up', task_id='gone-1')
    _log(env, event='submitted', op='sfx', task_id='sfx-1', title='S')
    _log(env, ts='2026-01-01T00:00:00+00:00', event='submitted', op='song', task_id='old-1')
    suno._recover_jobs()
    assert list(suno.suno_jobs) == ['lost-1']
    env.provider.status['lost-1'] = {'status': 'SUCCESS', 'response': {'sunoData': [
        {'id': 'clip-l', 'title': 'Lost', 'audioUrl': 'https://tempfile.aiquickdraw.com/a.mp3'}]}}
    _later()
    assert _mp3s(env) == ['lost.mp3']


def test_a_webhook_from_an_unlisted_host_only_delays_the_song(env):
    job_id, task_id = _start(env, 'Delayed')
    r = env.client.post('/api/suno/callback', json={'code': 200, 'data': {
        'callbackType': 'complete', 'task_id': task_id,
        'data': [{'id': 'c1', 'title': 'Delayed', 'audio_url': 'https://newhost.example/a.mp3'}]}})
    assert r.status_code == 503 and _mp3s(env) == []
    _finished(env, job_id, task_id, 'Delayed')
    _later()
    assert _mp3s(env) == ['delayed.mp3']


def test_made_but_not_downloadable_leaves_the_banner_and_is_fetched_later(env, monkeypatch):
    job_id, task_id = _start(env, 'Retry')
    _finished(env, job_id, task_id, 'Retry')

    def refused(*a, **k):
        raise ValueError('refused')
    real = suno._safe_get
    monkeypatch.setattr(suno, '_safe_get', refused)
    answer = _api(env, f'action=status&job_id={job_id}')
    assert answer['status'] == 'complete_no_audio' and answer['final'] is False
    assert _active(env) == [] and _events(env) == [('started', 'Retry'), ('no_audio', 'Retry')]
    _later()                                       # still refused: said once only
    assert len(env.heard) == 2 and suno.failed_songs_queue == []
    monkeypatch.setattr(suno, '_safe_get', real)
    _later(1000)
    assert _mp3s(env) == ['retry.mp3'] and _events(env)[-1] == ('done', 'Retry')


def test_the_collector_gives_up_after_a_bounded_number_of_tries(env, monkeypatch):
    job_id, task_id = _start(env, 'Never')
    env.provider.status[task_id] = {'status': 'PENDING'}
    monkeypatch.setattr(suno, '_COLLECT_MAX_TRIES', 3)
    for n in range(1, 8):
        _later(4000 * n)
    assert suno.suno_jobs[job_id]['collect_tries'] == 3
    assert suno.suno_jobs[job_id]['final'] == 'gave_up' and _active(env) == []
    assert len(suno.failed_songs_queue) == 1
    suno.suno_jobs.clear()
    suno._recover_jobs()
    assert suno.suno_jobs == {}                    # not taken up again after a restart


def test_a_song_over_the_size_limit_is_not_fetched_again(env, monkeypatch):
    job_id, task_id = _start(env, 'Huge')
    _finished(env, job_id, task_id, 'Huge')
    monkeypatch.setattr(suno, 'SUNO_MAX_DOWNLOAD_BYTES', 3)
    _later()
    assert suno.suno_jobs[job_id]['final'] == 'too_large' and _mp3s(env) == []
    assert _api(env, f'action=status&job_id={job_id}')['final'] is True
    assert len(suno.failed_songs_queue) == 1


@pytest.mark.parametrize('code', [200, 500])
def test_a_failure_the_webhook_reports_ends_the_job_and_is_queued_once(env, code):
    job_id, task_id = _start(env, 'Err')
    body = {'code': code, 'msg': 'no', 'data': {'callbackType': 'error', 'task_id': task_id, 'data': None}}
    suno.suno_jobs[job_id]['created_at'] -= 60
    env.provider.status[task_id] = {'status': 'GENERATE_AUDIO_FAILED'}
    _api(env, f'action=status&job_id={job_id}')
    env.client.post('/api/suno/callback', json=body)
    env.client.post('/api/suno/callback', json=body)
    assert len(suno.failed_songs_queue) == 1
    other, other_task = _start(env, 'Err2')
    body['data']['task_id'] = other_task
    env.client.post('/api/suno/callback', json=body)
    assert suno.suno_jobs[other]['status'] == 'failed' and len(suno.failed_songs_queue) == 2


# --- rows written before this version: no `v`, no `instrumental`, no closing rows --------------

def _old(env, task_id, age=600, **row):
    ts = suno.datetime.fromtimestamp(time.time() - age, suno.timezone.utc).isoformat()
    _log(env, ts=ts, event='submitted', op='song', task_id=task_id, title=task_id, **row)


def _ready(env, task_id, lyrics='la la'):
    env.provider.status[task_id] = {'status': 'SUCCESS', 'response': {'sunoData': [
        {'id': f'clip-{task_id}', 'title': task_id, 'prompt': lyrics,
         'audioUrl': 'https://tempfile.aiquickdraw.com/a.mp3'}]}}


def _rows(env):
    out = []
    for line in (env.gm / 'suno-task-log.jsonl').read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def test_an_old_failure_is_closed_without_telling_anyone_again(env):
    _old(env, 'oldfail')
    env.provider.status['oldfail'] = {'status': 'GENERATE_AUDIO_FAILED'}
    suno._recover_jobs()
    assert _active(env) == []
    _later()
    assert suno.failed_songs_queue == [] and env.heard == []
    assert [r['task_id'] for r in _rows(env) if r.get('event') == 'failed'] == ['oldfail']
    suno.suno_jobs.clear()
    suno._recover_jobs()
    assert suno.suno_jobs == {}


def test_an_old_song_that_is_too_large_is_closed_quietly(env, monkeypatch):
    _old(env, 'oldbig')
    _ready(env, 'oldbig')
    monkeypatch.setattr(suno, 'SUNO_MAX_DOWNLOAD_BYTES', 3)
    suno._recover_jobs()
    _later()
    assert suno.failed_songs_queue == [] and env.heard == []
    assert [r['task_id'] for r in _rows(env) if r.get('event') == 'gave_up'] == ['oldbig']


def test_a_new_row_that_fails_after_a_restart_is_still_told(env):
    _old(env, 'newfail', v=2, instrumental=False)
    env.provider.status['newfail'] = {'status': 'GENERATE_AUDIO_FAILED'}
    suno._recover_jobs()
    _later()
    assert len(suno.failed_songs_queue) == 1 and env.heard[-1]['event'] == 'failed'


@pytest.mark.parametrize('row,paid', [
    ({}, None),                                  # old row: not known, never pay
    ({'instrumental': False}, None),             # says so, but not in the new format
    ({'v': 2}, None),
    ({'v': 2, 'instrumental': True}, True),      # known: the usual path, which makes no call
    ({'v': 2, 'instrumental': False}, False),
])
def test_only_a_row_that_says_it_has_words_may_lead_to_a_paid_call(env, monkeypatch, row, paid):
    """`paid` is the instrumental flag handed to the lyrics fetch; None = never reached."""
    asked = []
    monkeypatch.setattr(suno.suno_lyrics, 'schedule', lambda then=None, **kw: asked.append(kw['instrumental']))
    monkeypatch.setattr(suno, '_schedule_lyrics_fetch', _REAL_FETCH)
    monkeypatch.setattr(suno.song_cues, 'request', lambda *a, **k: None)
    monkeypatch.setattr(suno.quick_cues, 'on_song_saved', lambda *a, **k: None)
    _old(env, 'w', **row)
    _ready(env, 'w')
    suno._recover_jobs()
    _later()
    assert _mp3s(env) == ['w.mp3']
    assert asked == ([] if paid is None else [paid])


def test_a_webhook_for_a_recovered_old_task_pays_nothing_either(env, monkeypatch):
    asked = []
    monkeypatch.setattr(suno.suno_lyrics, 'schedule', lambda then=None, **kw: asked.append(kw))
    monkeypatch.setattr(suno, '_schedule_lyrics_fetch', _REAL_FETCH)
    monkeypatch.setattr(suno.song_cues, 'request', lambda *a, **k: None)
    monkeypatch.setattr(suno.quick_cues, 'on_song_saved', lambda *a, **k: None)
    _old(env, 'hookold')
    suno._recover_jobs()
    env.client.post('/api/suno/callback', json={'code': 200, 'data': {
        'callbackType': 'complete', 'task_id': 'hookold', 'data': [
            {'id': 'c', 'title': 'H', 'prompt': 'la', 'audio_url': 'https://tempfile.aiquickdraw.com/a.mp3'}]}})
    assert _mp3s(env) == ['h.mp3'] and asked == []


def test_new_submissions_are_marked(env):
    _, task_id = _start(env, 'Marked')
    row = next(r for r in _rows(env) if r.get('event') == 'submitted')
    assert row['v'] == 2 and row['instrumental'] is False


def test_callback_exception_is_not_a_failed_song(env):
    job_id, task_id = _start(env, 'Cbx')
    _finished(env, job_id, task_id, 'Cbx')
    env.provider.status[task_id]['status'] = 'CALLBACK_EXCEPTION'
    _later()
    assert _mp3s(env) == ['cbx.mp3'] and suno.failed_songs_queue == []
    other, other_task = _start(env, 'Cbx2')
    env.provider.status[other_task] = {'status': 'CALLBACK_EXCEPTION', 'response': None}
    suno.suno_jobs[other]['created_at'] -= 60
    _later()
    assert suno.suno_jobs[other]['status'] == 'generating' and suno.failed_songs_queue == []


@pytest.mark.parametrize('response,expected', [
    ({'audioWavUrl': 'https://tempfile.aiquickdraw.com/x.wav'}, 'complete'),
    ({}, 'generating'),
])
def test_callback_exception_on_a_wav_task(env, response, expected):
    suno.suno_jobs['w'] = {'status': 'generating', 'task_id': 'wav-cbx', 'kind': 'wav_convert',
                           'process_only': True, 'created_at': time.time()}
    env.provider.status['wav-cbx'] = {'successFlag': 'CALLBACK_EXCEPTION', 'response': response}
    assert _api(env, 'action=status&job_id=w')['status'] == expected


def test_a_torn_last_line_does_not_swallow_the_next_row(env):
    (env.gm / 'suno-task-log.jsonl').write_text('{"event": "clip", "task_')
    _, task_id = _start(env, 'Torn')
    assert [r['task_id'] for r in _rows(env) if r.get('event') == 'submitted'] == [task_id]


def test_tasks_left_behind_are_counted_in_one_line(env, monkeypatch):
    monkeypatch.setattr(suno, '_COLLECT_RECOVER_MAX', 1)
    warned = []
    monkeypatch.setattr(suno.logger, 'warning', warned.append)
    _old(env, 'first', age=100)
    _old(env, 'second', age=200)
    _old(env, 'ancient', age=30 * 3600)
    suno._recover_jobs()
    assert list(suno.suno_jobs) == ['first']
    assert len(warned) == 1 and ' 2 task(s)' in warned[0]


def test_the_ready_notice_is_queued_once_when_collector_and_webhook_meet(env, monkeypatch):
    job_id, task_id = _start(env, 'Both')
    _finished(env, job_id, task_id, 'Both')
    real = suno._songs
    wrapped = real()
    original = wrapped.publish

    def publish_with_webhook(*a, **k):
        monkeypatch.setattr(suno, '_songs', real)
        env.client.post('/api/suno/callback', json={'code': 200, 'data': {
            'callbackType': 'complete', 'task_id': task_id, 'data': [
                {'id': f'clip-{task_id}', 'title': 'Both',
                 'audio_url': 'https://tempfile.aiquickdraw.com/a.mp3'}]}})
        return original(*a, **k)
    wrapped.publish = publish_with_webhook
    monkeypatch.setattr(suno, '_songs', lambda: wrapped)
    _later()
    assert _mp3s(env) == ['both.mp3'] and len(suno.completed_songs_queue) == 1


# --- server.py is run as __main__, then imported again ------------------------------------------

def _server_job_wiring():
    """server.py's own statements that wire songs up, under the guards they sit under."""
    import ast

    def wires(node):
        return any(isinstance(n, ast.Call) and getattr(n.func, 'id', '') in (
            'set_job_listener', 'start_collector') for n in ast.walk(node))

    body = []
    for node in ast.parse(SERVER_PY.read_text()).body:
        if not wires(node):
            continue
        if isinstance(node, ast.If):
            node.body = [n for n in node.body if wires(n)]
        body.append(node)
    return 'from fake_suno import set_job_listener, start_collector\npush_song_job = object()\n' + ast.unparse(
        ast.Module(body=body, type_ignores=[]))


def test_importing_server_a_second_time_leaves_the_listener_alone(tmp_path, monkeypatch):
    import importlib
    import runpy
    calls = []
    fake = types.ModuleType('fake_suno')
    fake.set_job_listener = lambda fn: calls.append(('listener', fn))
    fake.start_collector = lambda: calls.append(('collector',))
    monkeypatch.setitem(sys.modules, 'fake_suno', fake)
    copy = tmp_path / 'server_wiring_copy.py'
    copy.write_text(_server_job_wiring())
    runpy.run_path(str(copy), run_name='__main__')     # `python3 server.py`
    first = list(calls)
    assert [c[0] for c in first] == ['listener', 'collector']
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, 'server_wiring_copy', raising=False)
    importlib.import_module('server_wiring_copy')      # the second run of the same file
    assert calls == first


def test_the_real_server_start_keeps_its_listener_after_a_second_import(tmp_path):
    """The real server.py, in its own process: running it rewires process-wide handlers."""
    pytest.importorskip('flask_cors')
    (tmp_path / 'plugins').mkdir()          # the built-in path /app/plugins exists only in the image
    code = textwrap.dedent('''
        import os, runpy, sys
        from pathlib import Path
        import flask
        import services.gateways.openclaw as gateway
        import services.plugins
        services.plugins.PLUGIN_DIR = Path(sys.argv[1])
        import routes.suno as suno
        calls = []
        gateway.set_proactive_handler = lambda fn: calls.append('messages')
        suno.set_job_listener = lambda fn: calls.append('listener')
        suno.start_collector = lambda: calls.append('collector')
        flask.Flask.run = lambda self, *a, **k: None
        running = runpy.run_path('server.py', run_name='__main__')     # `python3 server.py`
        print('RESULT start', calls)
        import server                                        # routes/conversation.py's fallback
        print('RESULT second', calls)
        print('RESULT same app', server.app is running['app'], flush=True)
        os._exit(0)                                          # server.py leaves daemon threads
    ''')
    run = subprocess.run([sys.executable, '-c', code, str(tmp_path / 'plugins')], cwd=ROOT,
                         env={**os.environ, 'BIZ_DB_DIR': str(tmp_path / 'db')},
                         capture_output=True, text=True, timeout=180)
    assert run.returncode == 0, run.stderr[-3000:]
    assert [line for line in run.stdout.splitlines() if line.startswith('RESULT')] == [
        "RESULT start ['messages', 'listener', 'collector']", "RESULT second ['messages', 'listener', 'collector']",
        "RESULT same app True"], run.stderr[-3000:]

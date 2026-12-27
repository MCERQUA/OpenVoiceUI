"""The song limit on /api/suno. Made-up data only; every provider call is a mock.
MIKEAI_DIR=<host checkout> also runs the check that both copies of suno_guard.py are the same."""
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, g as g_, request
from urllib3.exceptions import MaxRetryError, NewConnectionError

import routes.suno as suno
from services import private_dir, suno_limit
from services import suno_guard as g

OWNER = {'X-Test-Login': 'user_owner_madeup'}

NOW = datetime(2026, 11, 20, 13, 0, tzinfo=timezone.utc).timestamp()


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def kept_count(tmp_path, monkeypatch):
    """A count folder that the made-up mount table says is mounted from the host."""
    folder = tmp_path / 'count'
    folder.mkdir(mode=0o700, exist_ok=True)
    (tmp_path / 'mountinfo').write_text(f'30 22 8:1 /kept {folder} rw - ext4 /dev/made-up rw\n')
    monkeypatch.setenv('SUNO_COUNT_DIR', str(folder))
    monkeypatch.setattr(suno_limit, 'MOUNTINFO', str(tmp_path / 'mountinfo'), raising=False)


@pytest.fixture
def env(tmp_path, monkeypatch):
    music, holds = tmp_path / 'music', tmp_path / 'holds'
    music.mkdir(), holds.mkdir()
    holds.chmod(0o555)
    monkeypatch.setattr(suno, 'SUNO_API_KEY', 'made-up')
    monkeypatch.setattr(suno, 'GENERATED_MUSIC_DIR', music)
    monkeypatch.setattr(suno, '_RECEIPT_TENANT', 'clienta')
    monkeypatch.setattr(suno.time, 'time', lambda: NOW)
    monkeypatch.setenv('SUNO_GUARD_MODE', 'enforce')
    monkeypatch.setenv('HOST_HOLDS_DIR', str(holds))
    monkeypatch.delenv('SUNO_DAILY_CAP', raising=False)
    del suno.failed_songs_queue[:]
    (tmp_path / 'alarms').mkdir()
    monkeypatch.setattr(private_dir, 'PRIVATE_DIR', tmp_path / 'private')
    monkeypatch.setenv('SUNO_ALARM_DIR', str(tmp_path / 'alarms'))
    kept_count(tmp_path, monkeypatch)
    monkeypatch.setenv('SUNO_OWNER_LOGIN_IDS', 'user_owner_madeup')
    monkeypatch.delenv('SUNO_REPEAT_RULE', raising=False)
    monkeypatch.setattr(suno, '_song_log_failed', False)
    monkeypatch.setattr(suno, 'SUNO_WEBHOOK_SECRET', '')
    for kept in (suno._guard_inflight, suno_limit._alarm_logged, suno_limit._alarm_sent, suno_limit._taken,
                 suno.suno_jobs, suno._unconfirmed):
        kept.clear()
    app = Flask(__name__)

    @app.before_request
    def signed_in():                       # stands in for app.py require_auth
        if request.headers.get('X-Test-Login'):
            g_.clerk_user_id = request.headers['X-Test-Login']
    app.register_blueprint(suno.suno_bp)
    yield {'music': music, 'holds': holds, 'app': app, 'mp': monkeypatch}
    holds.chmod(0o755)


def seed(env, n, t=NOW - 3600):
    with open(env['music'] / 'suno-task-log.jsonl', 'a') as f:
        for i in range(n):
            f.write(json.dumps({'ts': iso(t + i), 'event': 'submitted', 'op': 'song',
                                'task_id': f's{t}-{i}', 'fp': f'old{i}'}) + '\n')


def lift(env, tenant, day):
    env['holds'].chmod(0o755)
    p = env['holds'] / f'{tenant}.song-lift'
    p.write_text(day + '\n')
    p.chmod(0o444)
    env['holds'].chmod(0o555)
    return p


def post(env, delay=0, calls=None, **extra):
    calls = [] if calls is None else calls

    def fake(url, headers=None, json=None, timeout=None):
        time.sleep(delay)
        calls.append(url)
        r = MagicMock(status_code=200, text='{}')
        r.json.return_value = {'code': 200, 'data': {'taskId': f'new-{len(calls)}-{threading.get_ident()}'}}
        return r
    body = {'action': 'generate', 'prompt': 'a made-up tune about rain', 'title': 'Rain', **extra}
    with patch.object(suno.http_requests, 'post', side_effect=fake):
        r = env['app'].test_client().post('/api/suno', json=body)
    return r, calls


def test_seventh_song_refused_for_a_client(env):
    seed(env, 6)
    r, calls = post(env)
    assert r.status_code == 429 and calls == []


def test_sixth_song_still_allowed(env):
    seed(env, 5)
    assert post(env)[0].status_code == 200


@pytest.mark.parametrize('who', ['test-dev', 'mike', 'clienta'])
def test_seventh_song_allowed_for_exempt(env, who):
    env['mp'].setattr(suno, '_RECEIPT_TENANT', who)          # r5: exempt is the owner's LOGIN, on any account
    env['mp'].setattr(suno, '_owner_login', lambda: True)
    seed(env, 6)
    assert post(env)[0].status_code == 200
    row = json.loads((env['music'] / 'suno-guard-log.jsonl').read_text().splitlines()[-1])
    assert row['never_refused'] is True


def test_switch_off_refuses_nothing(env):
    env['mp'].delenv('SUNO_GUARD_MODE')
    seed(env, 6)
    assert post(env)[0].status_code == 200


def test_lift_one_client_one_day(env):
    seed(env, 6)
    lift(env, 'clienta', '2026-11-20')
    assert post(env)[0].status_code == 200                    # that client, that day
    env['mp'].setattr(suno, '_RECEIPT_TENANT', 'clientb')
    assert post(env)[0].status_code == 429                    # another client
    env['mp'].setattr(suno, '_RECEIPT_TENANT', 'clienta')
    env['mp'].setattr(suno.time, 'time', lambda: NOW + 86400)
    seed(env, 6, t=NOW + 86400 - 3600)
    assert post(env)[0].status_code == 429                    # the next day it has ended by itself


def test_a_mark_the_app_can_write_is_ignored(env):
    seed(env, 6)
    p = lift(env, 'clienta', '2026-11-20')
    p.chmod(0o644)
    assert post(env)[0].status_code == 429
    p.chmod(0o444)
    env['holds'].chmod(0o755)
    assert post(env)[0].status_code == 429
    env['holds'].chmod(0o555)
    assert post(env)[0].status_code == 200
    print('mark', oct(p.stat().st_mode & 0o777), 'dir', oct(env['holds'].stat().st_mode & 0o777))


def test_container_user_cannot_write_the_mark(env):
    p = lift(env, 'clienta', '2026-11-20')
    with pytest.raises(PermissionError):
        p.write_text('2099-01-01')
    with pytest.raises(PermissionError):
        (env['holds'] / 'clientb.song-lift').write_text('2026-11-20')


@pytest.mark.parametrize('cap_left', [1])
def test_two_songs_at_the_same_moment_at_the_limit(env, cap_left):
    for _ in range(5):                                         # repeat: a race is not found once
        (env['music'] / 'suno-task-log.jsonl').write_text('')
        (env['music'].parent / 'count' / 'songs.json').write_text('[]')   # round 9: an emptied log gives nothing back
        seed(env, 6 - cap_left)
        calls, codes = [], []
        with patch.object(suno.http_requests, 'post') as fake:
            def slow(url, **kw):
                time.sleep(0.15)
                calls.append(url)
                r = MagicMock(status_code=200, text='{}')
                r.json.return_value = {'code': 200, 'data': {'taskId': f't{len(calls)}{time.monotonic()}'}}
                return r
            fake.side_effect = slow

            def one(n):
                codes.append(env['app'].test_client().post('/api/suno', json={
                    'action': 'generate', 'prompt': f'tune {n}'}).status_code)
            ts = [threading.Thread(target=one, args=(n,)) for n in range(2)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        assert sorted(codes) == [200, 429] and len(calls) == 1
    assert suno._guard_inflight == {}


def test_failed_submit_gives_the_slot_back(env):
    seed(env, 5)          # round 8: only a clear refusal gives it back; a 500 keeps it (test_r8_limit A2)
    with patch.object(suno.http_requests, 'post', return_value=MagicMock(status_code=400, text='no')):
        env['app'].test_client().post('/api/suno', json={'action': 'generate', 'prompt': 'x'})
    assert post(env)[0].status_code == 200


def test_extend_is_refused_at_the_cap_too(env):
    seed(env, 6)
    env['mp'].setattr(suno, '_resolve_song', lambda q, b: {
        'audio_id': 'a1', 'task_id': 't1', 'title': 'T', 'style': 's', 'lyrics': '', 'upload_url': 'u', 'filename': 'f'})
    with patch.object(suno.http_requests, 'post') as fake:
        r = env['app'].test_client().post('/api/suno', json={'action': 'extend'})
    assert r.status_code == 429 and not fake.called


def test_day_changes_at_midnight_utc(env):
    midnight = datetime(2026, 11, 21, 0, 0, tzinfo=timezone.utc).timestamp()
    seed(env, 6, t=midnight - 3600)
    env['mp'].setattr(suno.time, 'time', lambda: midnight - 1)
    assert post(env)[0].status_code == 429
    env['mp'].setattr(suno.time, 'time', lambda: midnight)
    assert post(env)[0].status_code == 200


@pytest.mark.parametrize('how', ['directory', 'mode000', 'symlink'])
def test_unreadable_log_refuses_a_client_and_says_so(env, how, caplog):
    log = env['music'] / 'suno-task-log.jsonl'
    if how == 'directory':
        log.mkdir()
    elif how == 'mode000':
        seed(env, 6)
        log.chmod(0)
    else:
        log.symlink_to('/etc/hosts')
    with caplog.at_level('WARNING'):
        r, calls = post(env)
    assert r.status_code == 429 and calls == []
    assert r.get_json()['response'] == g.CANNOT_CHECK
    assert 'cannot tell' in caplog.text
    rows = (env['music'] / 'suno-guard-log.jsonl').read_text()
    assert '"cannot_tell": true' in rows


def test_a_refusal_gives_the_agent_facts_and_no_line_to_recite(env):
    from routes.conversation import _suno_failure_prefix
    seed(env, 6)
    body = post(env)[0].get_json()
    assert body['response'] == 'Song not started: daily limit reached.'
    for fact in ('daily limit', '6 new songs', 'starts over in about 11 hours', 'does not help'):
        assert fact in body['facts']
    note = _suno_failure_prefix()
    assert body['facts'] in note and 'your own words' in note
    for line in ('exactly this', 'as written', 'try again', body['response']):
        assert line not in note and line not in body['agent_note']


def test_both_copies_identical():
    host = os.environ.get('MIKEAI_DIR')
    if not host:
        pytest.skip('set MIKEAI_DIR')
    assert Path(g.__file__).read_bytes() == (Path(host) / 'scripts/lib/suno_guard.py').read_bytes()


# ====================================================================== round 2
import itertools

REAL_TIME = time.time


def real_clock(env):
    """Rows the app writes are stamped with the real clock, so repeat tests use it too."""
    env['mp'].setattr(suno.time, 'time', REAL_TIME)


def act(env, **body):
    calls = []

    def fake(url, headers=None, json=None, timeout=None):
        calls.append(url)
        r = MagicMock(status_code=200, text='{}')
        r.json.return_value = {'code': 200, 'data': {'taskId': f'id-{time.monotonic_ns()}'}}
        return r
    with patch.object(suno.http_requests, 'post', side_effect=fake):
        r = env['app'].test_client().post('/api/suno', json=body)
    return r


def raw_line(env, text):
    with open(env['music'] / 'suno-task-log.jsonl', 'a') as f:
        f.write(text + '\n')


def rows_of(env, name):
    return [json.loads(x) for x in (env['music'] / name).read_text().splitlines()]


GOOD = {'ts': iso(NOW - 100), 'event': 'submitted', 'op': 'song', 'task_id': 'odd', 'fp': 'z'}
BAD_LINES = {
    'ts-text': json.dumps({**GOOD, 'ts': 'yesterday'}),
    'ts-nan': json.dumps({**GOOD, 'ts': float('nan')}),
    'ts-huge': json.dumps({**GOOD, 'ts': 1e300}),
    'ts-bigint': '{"event":"submitted","op":"song","ts":1' + '0' * 400 + '}',
    'op-list': json.dumps({**GOOD, 'op': ['song']}),
    'not-a-dict': '["submitted"]',
    'cut-off': '{"event":"submitted", "op"',
    'deep': '[' * 100000 + '"submitted"',
}


@pytest.mark.parametrize('name', sorted(BAD_LINES))
def test_m1_a_bad_line_is_skipped_and_the_cap_stays(env, name, caplog):
    seed(env, 3)
    raw_line(env, BAD_LINES[name])
    seed(env, 3, t=NOW - 1800)
    with caplog.at_level('WARNING'):
        r, calls = post(env)
    assert r.status_code == 429 and calls == []
    assert 'skipped 1 unreadable line' in caplog.text and 'Suno guard skipped' not in caplog.text
    assert rows_of(env, 'suno-guard-log.jsonl')[-1]['bad_lines'] == 1


@pytest.mark.parametrize('field,value', [('task_id', [1]), ('task_id', {'a': 1}), ('fp', ['x']), ('prompt', 7)])
def test_m1_an_odd_field_does_not_drop_the_song(env, field, value):
    seed(env, 5)
    row = {**GOOD, field: value}
    if field == 'prompt':
        del row['fp']
    raw_line(env, json.dumps(row))
    assert post(env)[0].status_code == 429                 # five good rows + the odd one = six


def test_m1_unreadable_log_is_visible_with_switches_off_too(env, caplog):
    env['mp'].delenv('SUNO_GUARD_MODE')
    (env['music'] / 'suno-task-log.jsonl').mkdir()
    with caplog.at_level('WARNING'):
        assert post(env)[0].status_code == 200
    assert [r for r in caplog.records if r.levelname == 'ERROR' and 'cannot tell' in r.message]


def test_m1_a_guard_fault_says_cannot_tell(env, caplog):
    env['mp'].setattr(suno.suno_guard, 'evaluate', MagicMock(side_effect=TypeError('odd')))
    with caplog.at_level('WARNING'):
        r, calls = post(env)
    assert r.status_code == 429 and calls == [] and r.get_json()['response'] == g.CANNOT_CHECK
    assert 'cannot tell' in caplog.text
    assert rows_of(env, 'suno-guard-log.jsonl')[-1]['cannot_tell'] is True


def again(env, **extra):
    """The same song request each time, with a new task id from the provider each time."""
    return act(env, action='generate', prompt='a made-up tune about rain', title='Rain', **extra)


# ---- M2: the repeat rule has its own switch and compares whole requests
def repeat_on(env, cap='100'):
    real_clock(env)
    env['mp'].setenv('SUNO_REPEAT_RULE', 'enforce')
    env['mp'].setenv('SUNO_DAILY_CAP', cap)


@pytest.mark.parametrize('value', [None, '', 'on', '1', 'enforced', 'true'])
def test_m2_repeat_rule_is_off_by_default(env, value):
    real_clock(env)
    env['mp'].setenv('SUNO_DAILY_CAP', '100')
    if value is not None:
        env['mp'].setenv('SUNO_REPEAT_RULE', value)
    assert [again(env).status_code for _ in range(5)] == [200] * 5
    last = rows_of(env, 'suno-guard-log.jsonl')[-1]          # still seen and logged
    assert last['repeat_rule'] == 'off' and last['would_block'] and not last['refused']


def test_m2_repeat_switch_on_refuses_the_fourth_identical_request(env):
    repeat_on(env)
    assert [again(env).status_code for _ in range(3)] == [200] * 3
    r = again(env)
    assert r.status_code == 429 and 'same request' in r.get_json()['response']
    assert 'ordered again in about 6 hours' in r.get_json()['facts']


def test_m2_repeat_switch_alone_does_not_switch_the_cap_on(env):
    repeat_on(env, cap='1')
    env['mp'].delenv('SUNO_GUARD_MODE')
    assert [post(env, title=f't{i}', prompt=f'tune number {i}')[0].status_code for i in range(3)] == [200] * 3


@pytest.mark.parametrize('action,varies', [
    ('add_instrumental', [{'song_url': f'https://x.test/{d}/track.mp3'} for d in 'abcd']),
    ('cover', [{'song_url': 'https://x.test/a/track.mp3', 'style': s} for s in ('jazz', 'rock', 'folk', 'trap')]),
    ('cover', [{'song_url': 'https://x.test/a/track.mp3', 'style': 'jazz', 'model': m} for m in ('V5', 'V5_5', 'V4', 'V4_5')]),
    ('extend', [{'audio_id': 'a1', 'continue_at': n} for n in (10, 20, 30, 40)]),
    ('generate', [{'prompt': 'a made-up tune about rain', 'vocal_gender': v, 'instrumental': i}
                  for v in 'mf' for i in (False, True)]),
    ('generate', [{'prompt': w} for w in ('歌一', '歌二', 'песня раз', 'песня два')]),
    ('jingle', [{'brand': 'Acme Made Up', 'style': s} for s in ('soul', 'punk', 'polka', 'lofi')]),
])
def test_m2_different_requests_are_not_the_same_song(env, action, varies):
    repeat_on(env)
    assert [act(env, action=action, **v).status_code for v in varies] == [200] * 4


@pytest.mark.parametrize('action,body', [
    ('add_instrumental', {'song_url': 'https://x.test/a/track.mp3'}),
    ('cover', {'song_url': 'https://x.test/a/track.mp3', 'style': 'jazz'}),
    ('extend', {'audio_id': 'a1', 'continue_at': 10}),
    ('jingle', {'brand': 'Acme Made Up'}),                     # the random style preset does not hide it
])
def test_m2_the_same_request_again_is_caught_on_every_action(env, action, body):
    repeat_on(env)
    assert [act(env, action=action, **body).status_code for _ in range(4)] == [200, 200, 200, 429]


def test_m2_request_id(env):
    f = g.request_fingerprint
    a = {'prompt': 'Rain, rain!', 'uploadUrl': 'https://x.test/a-1.mp3'}
    assert f('cover', a) == f('cover', {**a, 'prompt': 'rain  RAIN', 'callBackUrl': 'https://y.test'})
    assert f('cover', a) != f('add_vocals', a)
    assert f('cover', a) != f('cover', {**a, 'uploadUrl': 'https://x.test/a_1.mp3'})
    assert f('song', {'prompt': 'की'}) != f('song', {'prompt': 'कू'})


def test_lift_does_not_clear_the_repeat_rule(env):
    repeat_on(env, cap='2')
    assert [again(env).status_code for _ in range(3)] == [200, 200, 429]
    lift(env, 'clienta', datetime.now(timezone.utc).date().isoformat())
    assert again(env).status_code == 200                        # the cap is lifted
    r = again(env)                                            # the fourth identical one still is not
    assert r.status_code == 429 and 'same request' in r.get_json()['response']


# ---- M3: one test per half of the race fix
def test_m3_fails_without_the_lock(env):
    seed(env, 5)
    real = suno.suno_guard.evaluate

    def slow(*a, **k):
        verdict = real(*a, **k)
        time.sleep(0.5)                                          # between the count and the reservation
        return verdict
    env['mp'].setattr(suno.suno_guard, 'evaluate', slow)
    codes = []
    with patch.object(suno.http_requests, 'post', return_value=MagicMock(status_code=500, text='no')):
        def one(n):
            codes.append(env['app'].test_client().post('/api/suno', json={
                'action': 'generate', 'prompt': f'tune {n}'}).status_code)
        ts = [threading.Thread(target=one, args=(n,)) for n in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    assert sorted(codes) == [200, 429]


def test_m3_fails_when_the_clock_is_read_before_the_lock(env):
    seed(env, 5)
    ticks = itertools.count()
    env['mp'].setattr(suno.time, 'time', lambda: NOW + next(ticks) * 0.001)
    real = suno._guard_lock
    first_at_lock, first_may_go, second_reserved, second_may_end = (threading.Event() for _ in range(4))

    class Gate:
        def __enter__(self):
            if threading.current_thread().name == 'first' and not first_at_lock.is_set():
                first_at_lock.set()
                assert first_may_go.wait(10)
            real.acquire()

        def __exit__(self, *a):
            real.release()
    env['mp'].setattr(suno, '_guard_lock', Gate())
    codes = {}

    def fake(url, **kw):
        if threading.current_thread().name == 'second':           # still in flight while `first` counts
            second_reserved.set()
            assert second_may_end.wait(10)
        return MagicMock(status_code=500, text='no')

    def one():
        name = threading.current_thread().name
        codes[name] = env['app'].test_client().post('/api/suno', json={
            'action': 'generate', 'prompt': name}).status_code
    with patch.object(suno.http_requests, 'post', side_effect=fake):
        first, second = threading.Thread(target=one, name='first'), threading.Thread(target=one, name='second')
        first.start()
        assert first_at_lock.wait(10)
        second.start()
        assert second_reserved.wait(10)
        first_may_go.set()
        first.join(10)
        second_may_end.set()
        second.join(10)
    assert codes == {'first': 429, 'second': 200}


def test_reservation_goes_the_moment_the_row_is_logged(env):
    from flask import g as flask_g
    with env['app'].test_request_context():
        suno._guard_inflight['r1'] = {'ts': NOW, 'op': 'song', 'task_id': 'r1', 'fp': 'x'}
        flask_g.suno_reservation = 'r1'
        suno._task_log('submitted', op='song', task_id='t1')
        assert 'r1' not in suno._guard_inflight                   # or it is counted twice


def test_extend_and_cover_rows_carry_their_id(env):
    real_clock(env)
    act(env, action='extend', audio_id='a1')
    act(env, action='cover', song_url='https://x.test/a/track.mp3', style='jazz')
    rows = [r for r in rows_of(env, 'suno-task-log.jsonl') if r['event'] == 'submitted']
    assert [r['op'] for r in rows] == ['extend', 'cover']
    assert all(len(r['fp']) == 16 and r['fp'] == r['req_fp'] for r in rows) and rows[0]['fp'] != rows[1]['fp']


# ---- switches off = today's behaviour
def test_off_rows_and_ids_are_the_old_ones(env):
    env['mp'].delenv('SUNO_GUARD_MODE')
    env['mp'].setattr(suno, '_RECEIPT_TENANT', 'ClientA')
    seed(env, 6)
    assert post(env)[0].status_code == 200
    row = rows_of(env, 'suno-guard-log.jsonl')[-1]
    assert sorted(row) == sorted(['ts', 'mode', 'op', 'fp', 'would_block', 'day_count', 'retry_count',
                                  'reasons', 'tenant'])
    assert row['tenant'] == 'ClientA' and row['fp'] == g.fingerprint('a made-up tune about rain', 'Rain')
    assert 'req_fp' not in rows_of(env, 'suno-task-log.jsonl')[-1]


def test_off_five_revisions_of_one_song_are_five_songs(env, caplog):
    env['mp'].delenv('SUNO_GUARD_MODE')
    real_clock(env)
    opening = '[Verse]\n' + 'the same made-up opening line\n' * 8        # well past 160 characters
    with caplog.at_level('WARNING'):
        for n in ('one', 'two', 'three', 'four', 'five'):
            assert post(env, prompt=f'{opening}ending {n}')[0].status_code == 200
    ids = [r['fp'] for r in rows_of(env, 'suno-task-log.jsonl') if r['event'] == 'submitted']
    assert len(set(ids)) == 5
    assert 'would-block' not in caplog.text and not (env['music'] / 'suno-guard-log.jsonl').exists()


def test_off_extend_is_not_looked_at(env):
    env['mp'].delenv('SUNO_GUARD_MODE')
    seed(env, 6)
    assert act(env, action='extend', audio_id='a1').status_code == 200
    assert not (env['music'] / 'suno-guard-log.jsonl').exists()
    last = rows_of(env, 'suno-task-log.jsonl')[-1]
    assert last['op'] == 'extend' and 'fp' not in last and 'req_fp' not in last


# ====================================================================== round 3
import ast
import inspect

LIST, DICT, NESTED = ['made up words'], {'a': 'made up words'}, {'a': [{'b': ['c', {'d': None}]}], 'e': 1.5}
DEEP = json.loads('[' * 300 + '"x"' + ']' * 300)
NOT_TEXT = {'list': LIST, 'empty-list': [], 'dict': DICT, 'empty-dict': {}, 'int': 7, 'zero': 0,
            'float': 2.5, 'true': True, 'false': False, 'nested': NESTED, 'deep': DEEP}
NOT_SCALAR = {k: NOT_TEXT[k] for k in ('list', 'empty-list', 'dict', 'empty-dict', 'nested', 'deep')}

TEXT = ('prompt', 'style', 'title', 'lyrics', 'brand', 'tags', 'full_lyrics', 'negative_tags', 'model', 'filename',
        'audio_id', 'task_id', 'song_url', 'vocal_gender', 'persona_id', 'personaId', 'persona_model',
        'personaModel')
SCALAR = ('instrumental', 'voice', 'bare', 'repeat', 'continue_at', 'start_time', 'end_time', 'owner_confirmed')

_SRC = {'audio_id': 'a1', 'task_id': 't1', 'song_url': 'https://example.invalid/x.mp3'}
VALID = {
    'generate': {'prompt': 'a made-up tune'},
    'jingle': {'brand': 'Madeup Co'},
    'extend': {**_SRC, 'prompt': 'more'},
    'cover': {**_SRC, 'prompt': 'again'},
    'add_vocals': {**_SRC, 'prompt': 'sing'},
    'add_instrumental': {**_SRC},
    'replace_section': {**_SRC, 'prompt': 'new bit', 'start_time': 1, 'end_time': 12},
}
READERS = {a: getattr(suno, f'_action_{a}') for a in VALID}


def fields_read(fn):
    """Every name the function takes from the request: _q('x'), _yes('x'), body.get('x')."""
    out = set()
    for node in ast.walk(ast.parse(inspect.getsource(fn))):
        if not (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)):
            continue
        f = node.func
        if ((isinstance(f, ast.Name) and f.id in ('_q', '_yes'))
                or (isinstance(f, ast.Attribute) and f.attr == 'get' and getattr(f.value, 'id', '') == 'body')):
            out.add(node.args[0].value)
    return out


def test_r3_every_field_a_song_action_reads_is_in_the_lists():
    read = set()
    for a, fn in READERS.items():
        read |= fields_read(fn)
        if a not in ('generate', 'jingle'):
            read |= fields_read(suno._resolve_song)
    read |= fields_read(suno._spend_guard_switched_on)
    assert read - set(TEXT) - set(SCALAR) == set()
    assert read - set(suno._SONG_TEXT_FIELDS) - set(suno._SONG_SCALAR_FIELDS) == set()


CASES = [(a, f, v) for a in VALID for f in TEXT for v in NOT_TEXT] \
    + [(a, f, v) for a in VALID for f in SCALAR for v in NOT_SCALAR]


def _send(env, body):
    calls = []

    def fake(url, headers=None, json=None, timeout=None):
        calls.append(url)
        r = MagicMock(status_code=200, text='{}')
        r.json.return_value = {'code': 200, 'data': {'taskId': f'id-{time.monotonic_ns()}'}}
        return r
    with patch.object(suno.http_requests, 'post', side_effect=fake):
        r = env['app'].test_client().post('/api/suno', json=body)
    return r, calls


def _cannot_tell(env):
    log = env['music'] / 'suno-guard-log.jsonl'
    return [x for x in (log.read_text().splitlines() if log.exists() else []) if 'cannot_tell' in x]


@pytest.mark.parametrize('action', sorted(VALID))
def test_r3_the_valid_request_of_each_action_is_capped_at_six(env, action):
    seed(env, 6)
    r, calls = _send(env, {'action': action, **VALID[action]})
    assert r.status_code == 429 and calls == []


@pytest.mark.parametrize('action', sorted(VALID))
def test_r3_odd_values_never_get_a_song_past_a_full_cap(env, action):
    seed(env, 6)
    wrong = []
    for a, field, name in CASES:
        if a != action:
            continue
        value = NOT_TEXT[name]
        r, calls = _send(env, {'action': action, **VALID[action], field: value})
        if calls or (r.status_code == 200 and r.get_json().get('action') == 'generating') or _cannot_tell(env):
            wrong.append(f'{field}={name}: {r.status_code} calls={len(calls)}')
    assert wrong == []


@pytest.mark.parametrize('action', sorted(VALID))
def test_r3_odd_values_are_refused_cleanly_under_the_cap(env, action):
    wrong = []
    for a, field, name in CASES:
        if a != action:
            continue
        r, calls = _send(env, {'action': action, **VALID[action], field: NOT_TEXT[name]})
        if r.status_code != 400 or calls or field not in r.get_json()['response']:
            wrong.append(f'{field}={name}: {r.status_code} calls={len(calls)}')
    assert wrong == []
    assert not _cannot_tell(env)


@pytest.mark.parametrize('field', ['lyrics', 'style', 'title', 'prompt'])
def test_r3_the_readers_case_a_list_at_six_of_six(env, field):
    seed(env, 6)
    for _ in range(4):
        r, calls = _send(env, {'action': 'generate', 'lyrics': 'la la', 'style': 'pop', field: ['made up']})
        assert r.status_code == 400 and calls == []


@pytest.mark.parametrize('action', sorted(VALID))
@pytest.mark.parametrize('field', TEXT + SCALAR)
def test_r3_null_means_not_sent_and_never_skips_the_cap(env, action, field):
    seed(env, 6)
    r, calls = _send(env, {'action': action, **VALID[action], field: None})
    assert calls == [] and not _cannot_tell(env)
    assert r.status_code != 400 or 'plain text' not in r.get_json()['response']


def test_r3_null_beside_real_words_still_makes_the_song(env):
    r, calls = _send(env, {'action': 'generate', 'lyrics': 'la la', 'prompt': 'rain', 'title': None,
                           'persona_id': None, 'instrumental': None})
    assert r.status_code == 200 and len(calls) == 1


def test_r3_ordinary_numbers_and_yes_no_still_work(env):
    for body in ({'action': 'jingle', 'brand': 'Madeup Co', 'repeat': 3, 'bare': True, 'instrumental': False},
                 {'action': 'extend', **VALID['extend'], 'continue_at': 12.5},
                 {'action': 'replace_section', **VALID['replace_section'], 'start_time': 2, 'end_time': 14.5}):
        r, calls = _send(env, body)
        assert r.status_code == 200 and len(calls) == 1, r.get_json()


def test_r3_exempt_account_is_not_refused_for_an_odd_value(env):
    env['mp'].setattr(suno, '_owner_login', lambda: True)
    r, _calls = _send(env, {'action': 'generate', 'lyrics': ['x'], 'style': 'pop'})
    assert r.status_code != 400


def test_r3_switches_off_nothing_new_is_refused(env):
    env['mp'].delenv('SUNO_GUARD_MODE')
    env['mp'].delenv('SUNO_REPEAT_RULE', raising=False)
    r, calls = _send(env, {'action': 'generate', 'lyrics': ['x'], 'style': 'pop'})
    assert r.status_code == 200 and len(calls) == 1


def test_r3_the_repeat_switch_alone_also_refuses_odd_values(env):
    env['mp'].delenv('SUNO_GUARD_MODE')
    env['mp'].setenv('SUNO_REPEAT_RULE', 'enforce')
    r, calls = _send(env, {'action': 'generate', 'lyrics': ['x'], 'style': 'pop'})
    assert r.status_code == 400 and calls == []


def test_r3_the_shared_guard_file_holds_no_server_path():
    text = Path(g.__file__).read_text()
    assert '/home/' not in text and 'host order' not in text
    assert '<operator repo>/scripts/lib/suno_guard.py' in text


# ====================================================================== round 4
# A GET body is not part of the request: the handler ignores it, so the guard must too.
NON_OBJECT = {'list': b'[1]', 'string': b'"x"', 'int': b'1', 'float': b'2.5', 'true': b'true',
              'list-of-object': b'[{"a":1}]', 'empty-list': b'[]', 'null': b'null', 'zero': b'0',
              'empty-string': b'""', 'false': b'false', 'broken': b'{"a":', 'too-deep': b'[' * 100000}


def _raw(env, method, action, raw, in_url=True):
    """One request with a raw body. in_url: the song fields travel in the address (the GET way)."""
    calls = []

    def fake(url, headers=None, json=None, timeout=None):
        calls.append(url)
        r = MagicMock(status_code=200, text='{}')
        r.json.return_value = {'code': 200, 'data': {'taskId': f'id-{time.monotonic_ns()}'}}
        return r
    query = {'action': action, **(VALID[action] if in_url else {})}
    with patch.object(suno.http_requests, 'post', side_effect=fake):
        r = env['app'].test_client().open('/api/suno', method=method, query_string=query, data=raw,
                                          content_type='application/json')
    return r, calls


@pytest.mark.parametrize('action', sorted(VALID))
def test_r4_get_with_an_odd_body_never_passes_a_full_cap(env, action):
    seed(env, 6)
    wrong = []
    for name, raw in NON_OBJECT.items():
        r, calls = _raw(env, 'GET', action, raw)
        if calls or r.status_code != 429 or _cannot_tell(env):
            wrong.append(f'{name}: {r.status_code} calls={len(calls)}')
    assert wrong == []


@pytest.mark.parametrize('action', sorted(VALID))
def test_r4_get_with_an_odd_body_is_counted_under_the_cap(env, action):
    real_clock(env)
    seed(env, 5, t=REAL_TIME() - 60)
    r, calls = _raw(env, 'GET', action, b'[1]')
    assert r.status_code == 200 and len(calls) == 1 and not _cannot_tell(env)
    r, calls = _raw(env, 'GET', action, b'[1]')
    assert r.status_code == 429 and calls == []


@pytest.mark.parametrize('action', sorted(VALID))
def test_r4_owner_confirmed_in_a_get_body_is_not_read(env, action):
    seed(env, 6)
    r, calls = _raw(env, 'GET', action, b'{"owner_confirmed": true}')
    assert r.status_code == 429 and calls == []


def test_r4_get_with_an_odd_body_does_not_skip_the_repeat_rule(env):
    repeat_on(env)
    codes = [_raw(env, 'GET', 'extend', b'[1]')[0].status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


@pytest.mark.parametrize('action', sorted(VALID))
def test_r4_post_with_a_non_object_body_buys_nothing_at_a_full_cap(env, action):
    seed(env, 6)
    wrong = []
    for name, raw in NON_OBJECT.items():
        for in_url in (True, False):
            r, calls = _raw(env, 'POST', action, raw, in_url)
            if calls or r.status_code == 200 and r.get_json().get('action') == 'generating' or _cannot_tell(env):
                wrong.append(f'{name} in_url={in_url}: {r.status_code} calls={len(calls)}')
    assert wrong == []


@pytest.mark.parametrize('who', ['Mike', ' TEST-DEV '])
def test_r4_an_exempt_account_is_exempt_however_it_is_spelled(env, who):
    env['mp'].setattr(suno, '_RECEIPT_TENANT', who)
    env['mp'].setattr(suno.suno_guard, 'evaluate', MagicMock(side_effect=TypeError('odd')))
    r, calls = _send(env, {'action': 'generate', 'lyrics': 'x', 'style': 'pop'})
    assert r.status_code == 200 and len(calls) == 1       # own account: a broken check does not stop it


@pytest.mark.parametrize('action', sorted(VALID))
def test_r4_owner_confirmed_in_a_post_body_no_longer_counts(env, action):
    seed(env, 6)
    r, calls = _send(env, {'action': action, **VALID[action], 'owner_confirmed': True})
    assert r.status_code == 429 and calls == []


# ---- songs that fail after the order
def last_task(env):
    return [r for r in rows_of(env, 'suno-task-log.jsonl') if r['event'] == 'submitted'][-1]['task_id']


def one_a_day(env):
    real_clock(env)
    env['mp'].setenv('SUNO_DAILY_CAP', '1')


def provider(status, http=200):
    """What the provider answers when asked about an order."""
    r = MagicMock(status_code=http, text='{}')
    r.json.return_value = {'code': 200, 'data': {'status': status, 'errorMessage': 'made-up failure'}}
    return r


FAILED = 'GENERATE_AUDIO_FAILED'


def order(env):
    """One accepted order: (job id, the provider's task id)."""
    r = again(env)
    assert r.status_code == 200, r.get_json()
    return r.get_json()['job_id'], last_task(env)


def web_call(env, task_id, answer):
    """The provider's web call says the song failed; `answer` is what asking the provider then gets."""
    body = {'code': 501, 'msg': 'made-up failure', 'data': {'callbackType': 'error', 'task_id': task_id}}
    with patch.object(suno.http_requests, 'get', side_effect=[answer]) as asked:
        assert env['app'].test_client().post('/api/suno/callback', json=body).status_code == 200
    return asked


def status_question(env, job_id, answer):
    """An open page or the agent asks how the song is doing, a minute after the order."""
    env['mp'].setattr(suno.time, 'time', lambda: REAL_TIME() + 60)
    with patch.object(suno.http_requests, 'get', side_effect=[answer]):
        r = env['app'].test_client().get('/api/suno', query_string={'action': 'status', 'job_id': job_id})
    real_clock(env)
    return r


def collector(env, answer, after=90):
    """The server's own collector looks again, `after` seconds from now."""
    with patch.object(suno.http_requests, 'get', return_value=answer) as asked:
        suno._collect_due(REAL_TIME() + after)
    return asked


def test_a_failed_song_leaves_the_count_on_the_web_call(env):
    one_a_day(env)
    _job, task = order(env)
    assert again(env).status_code == 429
    web_call(env, task, provider(FAILED))
    assert again(env).status_code == 200 and suno._unconfirmed == {}


NOT_YET = {'still-open': provider('PENDING'), 'server-error': provider(FAILED, http=500),
           'no-answer': TimeoutError('made-up')}


@pytest.mark.parametrize('first', sorted(NOT_YET))
def test_a_web_call_nobody_confirmed_gives_nothing_back_until_the_provider_does(env, first):
    one_a_day(env)
    wake = MagicMock()
    env['mp'].setattr(suno, '_wake_collector', wake)
    _job, task = order(env)
    web_call(env, task, NOT_YET[first])
    assert again(env).status_code == 429 and task in suno._unconfirmed and wake.called
    assert not collector(env, provider(FAILED), after=5).called         # not before its turn
    collector(env, provider('PENDING'))
    assert again(env).status_code == 429 and task in suno._unconfirmed
    collector(env, provider(FAILED), after=600)
    assert again(env).status_code == 200 and suno._unconfirmed == {}


def test_a_song_that_was_made_after_all_stays_counted(env):
    one_a_day(env)
    _job, task = order(env)
    web_call(env, task, provider('PENDING'))
    collector(env, provider('SUCCESS'))
    assert suno._unconfirmed == {} and again(env).status_code == 429


def test_a_late_web_call_about_a_saved_song_gives_nothing_back(env):
    one_a_day(env)
    _job, task = order(env)
    env['mp'].setattr(suno, '_song_saved_for_task', lambda t: 'made-up.mp3' if t == task else '')
    assert not web_call(env, task, provider(FAILED)).called
    assert suno._unconfirmed == {} and again(env).status_code == 429


def test_the_status_question_gives_a_failed_song_back(env):
    one_a_day(env)
    job, _task = order(env)
    assert status_question(env, job, provider(FAILED)).get_json()['status'] == 'failed'
    assert again(env).status_code == 200


@pytest.mark.parametrize('first', ['web-call', 'status-question'])
def test_both_reports_of_one_failure_give_one_order_back(env, first):
    real_clock(env)
    env['mp'].setenv('SUNO_DAILY_CAP', '2')
    job, task = order(env)
    order(env)
    steps = [lambda: web_call(env, task, provider(FAILED)),
             lambda: status_question(env, job, provider(FAILED))]
    for step in steps if first == 'web-call' else steps[::-1]:
        step()
    assert [again(env).status_code for _ in range(2)] == [200, 429]


def test_a_failure_the_count_could_not_take_is_marked_later(env):
    one_a_day(env)
    job, task = order(env)
    with patch.object(suno_limit, '_count_save', side_effect=OSError('full')):
        status_question(env, job, provider(FAILED))
    assert task in suno._unconfirmed
    collector(env, provider(FAILED), after=200)
    assert suno._unconfirmed == {} and again(env).status_code == 200
    assert suno_limit.count_failed(time.time(), 'not-counted-yet') is False   # asked again, not dropped


def test_an_unconfirmed_failure_is_asked_about_again_after_a_restart(env):
    one_a_day(env)
    _job, task = order(env)
    web_call(env, task, provider('PENDING'))
    suno.suno_jobs.clear(), suno._unconfirmed.clear()           # what a restart forgets
    suno._recover_jobs()
    assert list(suno._unconfirmed) == [task]
    collector(env, provider(FAILED))
    assert again(env).status_code == 200


def give_up_on(env, job_id):
    """The collector's last try: the provider still says the song is open."""
    env['mp'].setattr(suno, '_COLLECT_MAX_TRIES', 1)
    with patch.object(suno.http_requests, 'get', return_value=provider('PENDING')):
        suno._collect_due(REAL_TIME() + 200)
    assert suno.suno_jobs[job_id]['final'] == 'gave_up'


@pytest.mark.parametrize('restart', [False, True])
def test_a_song_that_fails_after_the_collector_gave_up_is_given_back(env, restart):
    one_a_day(env)
    job, task = order(env)
    give_up_on(env, job)
    if restart:
        suno.suno_jobs.clear(), suno._unconfirmed.clear()
        suno._recover_jobs()
    assert list(suno._unconfirmed) == [task] and again(env).status_code == 429
    collector(env, provider(FAILED), after=600)                  # no web call ever came
    assert suno._unconfirmed == {} and again(env).status_code == 200


def test_off_giving_up_asks_nothing_more(env):
    env['mp'].delenv('SUNO_GUARD_MODE')
    real_clock(env)
    job, _task = order(env)
    give_up_on(env, job)
    suno.suno_jobs.clear()
    suno._recover_jobs()
    assert suno._unconfirmed == {}


def test_the_collector_stays_until_the_failure_is_settled(env):
    one_a_day(env)
    _job, task = order(env)
    web_call(env, task, provider('PENDING'))
    suno.suno_jobs.clear()
    ticks = itertools.count(1)
    env['mp'].setattr(suno, '_collector_sleep',
                      lambda: env['mp'].setattr(suno.time, 'time', lambda t=next(ticks): REAL_TIME() + 90 * t))
    with patch.object(suno.http_requests, 'get', return_value=provider(FAILED)):
        suno._collector_run(False)
    real_clock(env)
    assert suno._unconfirmed == {} and again(env).status_code == 200


def test_at_most_the_cap_is_given_back_in_a_day(env):
    one_a_day(env)
    for _ in range(2):
        _job, task = order(env)
        web_call(env, task, provider(FAILED))
    assert again(env).status_code == 429


# ---- the server's own count
def test_an_unwritten_replacement_is_still_one_order(env):
    row = {'ts': NOW, 'op': 'song', 'task_id': 'slot', 'rfp': 'r'}
    assert suno_limit.count_add(NOW, row)
    with patch.object(suno_limit, '_count_save', side_effect=OSError('full')):
        assert not suno_limit.count_add(NOW, {**row, 'task_id': 'unclear-slot'}, replaces='slot')
    assert [r['task_id'] for r in suno_limit._count_read(NOW)] == ['unclear-slot']


def test_a_damaged_count_refuses(env):
    path = Path(os.environ['SUNO_COUNT_DIR']) / suno_limit.COUNT_FILE
    path.write_text('{broken')
    env['mp'].setattr(suno.time, 'time', REAL_TIME)
    r, calls = post(env)
    assert r.status_code == 429 and calls == []


def test_a_song_whose_log_row_could_not_be_written_keeps_its_place(env):
    one_a_day(env)
    with patch.object(suno, '_append_log_row', side_effect=OSError('full')):
        assert again(env).status_code == 200
    assert again(env).status_code == 429


@pytest.mark.parametrize('extra,left_alone', [(suno_limit.TALLY_MAX, True), (0, False)])
def test_a_repeat_tally_that_is_too_long_is_left_alone(env, extra, left_alone):
    path = env['music'] / suno_limit.TALLY_FILE
    day = datetime.fromtimestamp(NOW, timezone.utc).date().isoformat()
    text = json.dumps({'first_day': day, 'last_day': day, 'songs_looked_at': 0, 'would_refuse': 0,
                       'by_day': {}, 'pad': 'x' * extra})
    path.write_text(text)
    suno_limit.tally_look(NOW, 'r', 3, 3600, env['music'])
    assert (path.read_text() == text) is left_alone


# ---- an order that never left gives its place back; one that may have arrived keeps it
UNREACHED = suno.http_requests.exceptions.ConnectionError(
    MaxRetryError(None, '/x', reason=NewConnectionError(None, 'made-up')))


@pytest.mark.parametrize('broke,next_order', [
    (suno.http_requests.exceptions.ConnectTimeout('made-up'), 200),
    (UNREACHED, 200),
    (suno.http_requests.exceptions.ConnectionError('dropped after sending'), 429),
    (suno.http_requests.exceptions.ReadTimeout('made-up'), 429),
], ids=['connect-timeout', 'connection-refused', 'dropped', 'read-timeout'])
def test_only_an_order_that_never_connected_gives_its_place_back(env, broke, next_order):
    one_a_day(env)
    with patch.object(suno.http_requests, 'post', side_effect=broke) as sent:
        env['app'].test_client().post('/api/suno', json={'action': 'generate', 'prompt': 'x'})
    assert sent.called
    assert again(env).status_code == next_order


# ---- "cannot check": no order goes out, and the host is told which check it was
def alarms(env):
    """The alarm types in the account's host folder and beside the songs."""
    out = []
    for path in (env['music'].parent / 'alarms' / 'clienta.jsonl', env['music'] / 'suno-guard-alarm.jsonl'):
        rows = path.read_text().splitlines() if path.exists() else []
        out.append([json.loads(x)['type'] for x in rows if x])
    return out


def refused_as(env, kind):
    r, calls = post(env)
    assert r.status_code == 429 and calls == [] and r.get_json()['response'] == g.CANNOT_CHECK
    assert alarms(env) == [[kind], [kind]]


@pytest.mark.parametrize('where,kind', [('/somewhere/else', 'ext4'), ('{folder}', 'tmpfs'), ('{folder}', 'ramfs')],
                         ids=['not-mounted', 'tmpfs', 'ramfs'])
def test_a_count_folder_that_would_not_survive_refuses(env, where, kind):
    mount = where.format(folder=os.environ['SUNO_COUNT_DIR'])
    Path(suno_limit.MOUNTINFO).write_text(f'30 22 8:1 /kept {mount} rw - {kind} /dev/made-up rw\n')
    refused_as(env, 'count-not-kept')


def test_a_count_folder_of_another_user_refuses(env):
    class AnotherUser:                        # only the limit's own view of who it is
        def __getattr__(self, name):
            return getattr(os, name)

        def geteuid(self):
            return os.geteuid() + 1
    env['mp'].setattr(suno_limit, 'os', AnotherUser())
    refused_as(env, 'count-not-kept')


def test_an_unreadable_song_log_refuses_by_that_name(env):
    (env['music'] / 'suno-task-log.jsonl').mkdir()
    refused_as(env, 'log-unreadable')


def test_a_song_log_that_cannot_be_written_refuses(env):
    seed(env, 1)
    (env['music'] / 'suno-task-log.jsonl').chmod(0o444)
    refused_as(env, 'log-unwritable')


def test_one_alarm_an_hour_however_many_refusals(env):
    (env['music'] / 'suno-task-log.jsonl').mkdir()
    assert [post(env)[0].status_code for _ in range(3)] == [429] * 3
    assert alarms(env) == [['log-unreadable'], ['log-unreadable']]


# ---- who is let through
def test_two_server_processes_refuse_nothing(env):
    env['mp'].setattr(suno_limit, 'server_processes', lambda: 2)
    seed(env, 6)
    assert post(env)[0].status_code == 200


@pytest.mark.parametrize('login,status', [('user_owner_madeup', 200), ('user_owner_madeup2', 429)])
def test_only_the_owner_login_is_let_through(env, login, status):
    seed(env, 6)
    with env['app'].test_request_context():
        g_.clerk_user_id = login
        assert suno._owner_login() is (status == 200)

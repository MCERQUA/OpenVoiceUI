"""POST /api/canvas/data/<f>.json?merge=1: two writers never wipe each other, and a damaged file is never thrown away.
Without the flag the route keeps replacing the file, as before."""
import json
import multiprocessing
import os
import stat

import pytest
from flask import Flask

from routes import canvas

URL = '/api/canvas/data/marks.json'


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(canvas, '_CANVAS_DATA_DIR', tmp_path / '_data')
    app = Flask(__name__)
    app.register_blueprint(canvas.canvas_bp)
    return app.test_client(), tmp_path / '_data' / 'marks.json'


def send(client, marks, url=URL + '?merge=1'):
    return client.post(url, json={'marks': marks})


def test_two_devices_keep_each_others_fields(store):
    client, path = store
    send(client, {'move:clap': {'verdict': 'fix'}, 'move:bow': {'verdict': 'good'}})
    send(client, {'move:clap': {'note': 'hands miss'}})                  # a phone that never saw the verdict
    reply = send(client, {'move:wave': {'verdict': 'good'}})
    assert reply.status_code == 200
    assert reply.get_json() == json.loads(path.read_text()) == {'marks': {
        'move:clap': {'verdict': 'fix', 'note': 'hands miss'}, 'move:bow': {'verdict': 'good'}, 'move:wave': {'verdict': 'good'}}}


def test_an_empty_string_is_a_value(store):
    client, path = store
    send(client, {'a': {'verdict': 'fix', 'note': 'x'}})
    send(client, {'a': {'verdict': '', 'note': ''}})
    assert json.loads(path.read_text())['marks']['a'] == {'verdict': '', 'note': ''}


def _writer(n, barrier):
    app = Flask(__name__)
    app.register_blueprint(canvas.canvas_bp)
    client = app.test_client()
    barrier.wait()
    for i in range(25):
        assert send(client, {f'{n}-{i}': {'verdict': 'good'}}).status_code == 200


def test_processes_writing_at_once_lose_nothing(store):
    client, path = store
    send(client, {'first': {'note': 'x' * 200000}})                      # a big file makes the race wide
    ctx = multiprocessing.get_context('fork')                            # the patched folder comes along
    barrier = ctx.Barrier(2)
    jobs = [ctx.Process(target=_writer, args=(n, barrier)) for n in range(2)]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join(60)
    assert [j.exitcode for j in jobs] == [0, 0]
    assert len(json.loads(path.read_text())['marks']) == 51


@pytest.mark.parametrize('damaged', [b'{"marks": {', b'', b'[1, 2]', b'\xff\xfe'])
def test_a_damaged_file_is_refused_and_left_alone(store, damaged):
    client, path = store
    path.parent.mkdir()
    path.write_bytes(damaged)
    assert send(client, {'a': {'verdict': 'good'}}).status_code == 409
    assert path.read_bytes() == damaged


@pytest.mark.skipif(os.geteuid() == 0, reason='root reads anything')
def test_an_unreadable_file_is_not_taken_for_empty(store):
    client, path = store
    send(client, {'a': {'note': 'keep'}})
    path.chmod(0)
    assert send(client, {'b': {'verdict': 'good'}}).status_code == 409
    path.chmod(0o666)
    assert json.loads(path.read_text()) == {'marks': {'a': {'note': 'keep'}}}


def test_a_link_is_not_followed(store, tmp_path):
    client, path = store
    other = tmp_path / 'other.json'
    other.write_text('{"secret": 1}')
    path.parent.mkdir()
    path.symlink_to(other)
    assert send(client, {'a': {}}).status_code == 409
    assert other.read_text() == '{"secret": 1}'


def test_the_agent_can_still_edit_and_one_backup_an_hour_is_kept(store):
    client, path = store
    for i in range(4):
        send(client, {str(i): {'verdict': 'good'}})
    assert stat.S_IMODE(path.stat().st_mode) == 0o666
    backups = list((path.parent / '.backups').iterdir())
    assert 1 <= len(backups) <= 2                                        # 2 only if the hour turned during the test
    assert json.loads(sorted(backups)[0].read_text()) == {'marks': {'0': {'verdict': 'good'}}}


def test_merge_takes_objects_only(store):
    client, path = store
    assert client.post(URL + '?merge=1', json=[1]).status_code == 400
    assert not path.exists()


def test_without_the_flag_the_file_is_replaced_as_before(store):
    client, path = store
    send(client, {'a': {'verdict': 'good'}})
    reply = send(client, {'b': {}}, url=URL)
    assert reply.get_json() == {'ok': True}
    assert json.loads(path.read_text()) == {'marks': {'b': {}}}
    assert client.get(URL).get_json() == {'marks': {'b': {}}}


@pytest.mark.parametrize('name', ['website-setup.json', 'website-creator.json'])
def test_the_protected_records_cannot_be_merged_into(store, name):
    client, path = store
    url = '/api/canvas/data/' + name
    assert client.post(url, json={'stitch': 'design'}).status_code == 200
    reply = client.post(url + '?merge=1', json={'stitch': ''})
    assert reply.status_code == 400
    assert json.loads((path.parent / name).read_text()) == {'stitch': 'design'}
    assert not list(path.parent.glob('.backups/*merge*'))


def test_a_numbered_request_that_arrives_late_changes_nothing(store):
    client, path = store
    post = lambda body: client.post(URL + '?merge=1', json=body).get_json()
    post({'_seq': {'p1': 2}, 'marks': {'a': {'note': 'new'}}})
    assert post({'_seq': {'p1': 1}, 'marks': {'a': {'note': 'old'}}})['marks'] == {'a': {'note': 'new'}}
    assert json.loads(path.read_text())['marks'] == {'a': {'note': 'new'}}
    post({'_seq': {'p2': 1}, 'marks': {'b': {'note': 'another page'}}})   # each page counts for itself
    post({'_seq': {'p1': 3}, 'marks': {'a': {'note': 'newest'}}})
    assert json.loads(path.read_text()) == {'_seq': {'p1': 3, 'p2': 1}, 'marks': {'a': {'note': 'newest'}, 'b': {'note': 'another page'}}}


def backups(path):
    return sorted(p.name for p in (path.parent / '.backups').glob('*'))


@pytest.mark.parametrize('body', [{}, {'marks': {}}, {'marks': {'a': {'verdict': 'good'}}}], ids=['empty', 'empty-part', 'the-same'])
def test_a_merge_that_changes_nothing_writes_nothing(store, body):
    client, path = store
    path.parent.mkdir()
    path.write_text('{"marks":{"a":{"verdict":"good"}}}')         # as a person wrote it
    os.utime(path, (1000, 1000))
    reply = client.post(URL + '?merge=1', json=body)
    assert reply.status_code == 200 and reply.get_json() == {'marks': {'a': {'verdict': 'good'}}}
    assert path.stat().st_mtime == 1000 and path.read_text() == '{"marks":{"a":{"verdict":"good"}}}'
    assert backups(path) == []


def test_an_empty_merge_with_no_file_creates_none(store):
    client, path = store
    reply = client.post(URL + '?merge=1', json={})
    assert reply.status_code == 200 and reply.get_json() == {}
    assert not path.exists() and not (path.parent / '.backups').exists()


def test_a_real_change_is_still_written_and_backed_up(store):
    client, path = store
    send(client, {'a': {'n': 1}})
    os.utime(path, (1000, 1000))
    send(client, {'a': {'n': True}})                             # equal to 1 in Python, not in the file
    assert path.stat().st_mtime != 1000 and json.loads(path.read_text())['marks']['a']['n'] is True
    assert len(backups(path)) == 1

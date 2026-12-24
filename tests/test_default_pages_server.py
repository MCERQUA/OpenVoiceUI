"""What two of the ready-made pages need from the server.

Website setup: "Clear the form" has to replace the stored record, because a plain save keeps every
answer already there. Camera: several removed photos arrive at the same moment.
"""
import fcntl
import json
import threading

import pytest
from flask import Flask

from routes import canvas, capture

RECORD = '/api/canvas/data/website-creator.json'


@pytest.fixture
def records(tmp_path, monkeypatch):
    monkeypatch.setattr(canvas, '_CANVAS_DATA_DIR', tmp_path / '_data')
    app = Flask(__name__)
    app.register_blueprint(canvas.canvas_bp)
    return app.test_client(), tmp_path / '_data'


def test_a_plain_save_keeps_what_is_there(records):
    client, data = records
    client.post(RECORD, json={'basics': {'name': 'Example Bakery'}, 'services': ['bread']})
    reply = client.post(RECORD, json={'basics': {'name': ''}, 'services': []})
    assert reply.get_json() == {'ok': True}
    assert json.loads((data / 'website-creator.json').read_text()) == {'basics': {'name': 'Example Bakery'}, 'services': ['bread']}


def test_replace_clears_the_record_and_keeps_a_backup(records):
    client, data = records
    client.post(RECORD, json={'basics': {'name': 'Example Bakery'}, 'services': ['bread']})
    reply = client.post(RECORD + '?replace=1', json={'basics': {'name': ''}, 'services': []})
    assert reply.get_json() == {'ok': True, 'replaced': True}
    assert json.loads((data / 'website-creator.json').read_text()) == {'basics': {'name': ''}, 'services': []}
    assert client.get(RECORD).get_json() == {'basics': {'name': ''}, 'services': []}
    kept = [json.loads(p.read_text()) for p in (data / '.backups').glob('website-creator.*.json')]
    assert {'basics': {'name': 'Example Bakery'}, 'services': ['bread']} in kept


@pytest.fixture
def album(tmp_path, monkeypatch):
    root = tmp_path / 'captures'
    monkeypatch.setattr(capture, 'CAPTURES_DIR', root)
    monkeypatch.setattr(capture, 'ALBUMS_SUBDIR', root / 'albums')
    monkeypatch.setattr(capture, 'INDEX_PATH', root / 'index.json')
    path = root / 'albums' / 'a1' / 'album.json'
    path.parent.mkdir(parents=True)
    photos = [{'id': f'p{n}', 'type': 'photo', 'caption': 'x' * 20000} for n in range(9)]
    path.write_text(json.dumps({'id': 'a1', 'name': 'Example job', 'photos': photos}))
    app = Flask(__name__)
    app.register_blueprint(capture.capture_bp, url_prefix='/api/capture')
    return app, root, path


def test_the_list_entry_is_written_while_the_album_is_locked(album, monkeypatch):
    app, _, path = album
    locked = []
    real = capture._update_index_for_album

    def watched(data):
        with open(path) as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked.append(False)
                fcntl.flock(other, fcntl.LOCK_UN)
            except BlockingIOError:
                locked.append(True)
        real(data)

    monkeypatch.setattr(capture, '_update_index_for_album', watched)
    assert app.test_client().delete('/api/capture/albums/a1/photos/p0').status_code == 200
    assert locked == [True]


def test_photos_removed_at_the_same_moment_are_all_removed(album):
    app, root, path = album
    barrier = threading.Barrier(9)
    codes = []

    def remove(n):
        client = app.test_client()
        barrier.wait()
        codes.append(client.delete(f'/api/capture/albums/a1/photos/p{n}').status_code)

    jobs = [threading.Thread(target=remove, args=(n,)) for n in range(9)]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join(30)
    assert codes == [200] * 9
    assert all(p['deleted'] for p in json.loads(path.read_text())['photos'])
    assert [(e['id'], e['photo_count']) for e in json.loads((root / 'index.json').read_text())] == [('a1', 0)]


def test_three_removals_at_once_keep_the_whole_record(album):
    app, _, path = album
    start = json.dumps({'id': 'a1', 'name': 'Example job', 'photos': [{'id': f'p{n}', 'type': 'photo'} for n in range(9)]})
    for round_no in range(25):
        path.write_text(start)        # small: all of it fits in the write buffer
        barrier = threading.Barrier(3)
        codes = []

        def remove(n):
            client = app.test_client()
            barrier.wait()
            codes.append(client.delete(f'/api/capture/albums/a1/photos/p{n}').status_code)

        jobs = [threading.Thread(target=remove, args=(n,)) for n in range(3)]
        for job in jobs:
            job.start()
        for job in jobs:
            job.join(30)
        photos = json.loads(path.read_text() or '{}').get('photos', [])
        assert codes == [200] * 3, round_no
        assert [(p['id'], p.get('deleted', False)) for p in photos] == [(f'p{n}', n < 3) for n in range(9)], round_no


@pytest.mark.parametrize('case', ['a loop', 'half a character'])
def test_a_record_that_cannot_be_written_stays_as_it_was(album, case):
    _, _, path = album
    before = path.read_bytes()
    with pytest.raises(ValueError):
        with capture._locked_json(path) as (data, _):
            if case == 'a loop':
                data['self'] = data
            else:
                data['name'] = '\ud800'
    assert path.read_bytes() == before


def test_a_photo_that_is_not_there(album):
    app, root, _ = album
    assert app.test_client().delete('/api/capture/albums/a1/photos/nope').status_code == 404
    assert not (root / 'index.json').exists()

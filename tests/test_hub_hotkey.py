"""The signed-in person's push-to-talk hotkey (/hub/hotkey, services/appearance.py).

The hotkey lives in the same per-person server storage as the light / dark choice: one small file per person in the
db appearance folder; the person comes from the sign-in only; a missing or broken file reads as no hotkey; saving one
keeps the other choice.
"""
import json
import os

import pytest

from tests.test_hub import HTML, KEY_A, OWNER, _as, _make, hubdir  # noqa: F401  (hubdir is a fixture)

OTHER = 'user_owner_hotkey_b'
KEY_HOTKEY = {'type': 'key', 'code': 'KeyK', 'label': 'K'}
MOUSE_HOTKEY = {'type': 'mouse', 'code': 3, 'label': 'Mouse Back'}


@pytest.fixture()
def db(monkeypatch, tmp_path):
    d = tmp_path / 'db'
    monkeypatch.setenv('BIZ_DB_DIR', str(d))
    return d


@pytest.fixture()
def client(monkeypatch, hubdir, db):  # noqa: F811
    c = _make(monkeypatch, hubdir)
    _as(monkeypatch, OWNER)
    return c


def save(c, hotkey):
    return c.post('/hub/hotkey', json={'hotkey': hotkey})


def only_file(db):
    files = list((db / 'appearance').iterdir())
    assert len(files) == 1, files
    return files[0]


def test_nothing_saved_is_no_hotkey(client):
    r = client.get('/hub/hotkey')
    assert r.status_code == 200 and r.get_json() == {'hotkey': None, 'saved': False}
    assert 'no-store' in r.headers['Cache-Control']


@pytest.mark.parametrize('hotkey', [KEY_HOTKEY, MOUSE_HOTKEY])
def test_saved_hotkey_comes_back(client, hotkey):
    r = save(client, hotkey)
    assert r.status_code == 200 and r.get_json() == {'hotkey': hotkey, 'saved': True}
    assert client.get('/hub/hotkey').get_json() == {'hotkey': hotkey, 'saved': True}


def test_hotkey_and_theme_share_one_file_per_person(client, db):
    assert client.post('/hub/appearance', json={'theme': 'dark'}).status_code == 200
    assert save(client, KEY_HOTKEY).status_code == 200
    assert client.get('/hub/appearance').get_json() == {'theme': 'dark', 'saved': True}
    assert client.get('/hub/hotkey').get_json() == {'hotkey': KEY_HOTKEY, 'saved': True}
    assert len(list((db / 'appearance').iterdir())) == 1
    assert save(client, None).status_code == 200
    assert client.get('/hub/hotkey').get_json() == {'hotkey': None, 'saved': False}
    assert client.get('/hub/appearance').get_json() == {'theme': 'dark', 'saved': True}


def test_one_persons_hotkey_is_not_anothers(client, monkeypatch, db):
    save(client, KEY_HOTKEY)
    _as(monkeypatch, OTHER)
    assert client.get('/hub/hotkey').get_json() == {'hotkey': None, 'saved': False}
    save(client, MOUSE_HOTKEY)
    _as(monkeypatch, OWNER)
    assert client.get('/hub/hotkey').get_json() == {'hotkey': KEY_HOTKEY, 'saved': True}
    assert len(list((db / 'appearance').iterdir())) == 2
    assert not any(OWNER in p.name or OTHER in p.name for p in (db / 'appearance').iterdir())


@pytest.mark.parametrize('body', [
    {}, {'hotkey': 'KeyK'}, {'hotkey': 3}, {'hotkey': []}, {'hotkey': True},
    {'hotkey': {'type': 'key', 'code': 'KeyK'}},
    {'hotkey': {'type': 'key', 'code': 'KeyK', 'label': 'K', 'extra': 1}},
    {'hotkey': {'type': 'gamepad', 'code': 'Button0', 'label': 'A'}},
    {'hotkey': {'type': 'key', 'code': 11, 'label': 'K'}},
    {'hotkey': {'type': 'key', 'code': '', 'label': 'K'}},
    {'hotkey': {'type': 'key', 'code': 'KeyK', 'label': ''}},
    {'hotkey': {'type': 'key', 'code': 'KeyK', 'label': 'x' * 65}},
    {'hotkey': {'type': 'mouse', 'code': '3', 'label': 'Back'}},
    {'hotkey': {'type': 'mouse', 'code': -1, 'label': 'Back'}},
    {'hotkey': {'type': 'mouse', 'code': True, 'label': 'Back'}},
    {'hotkey': {'type': 'mouse', 'code': 17, 'label': 'Back'}},
    {'hotkey': KEY_HOTKEY, 'theme': 'dark'},
    {'key': KEY_HOTKEY},  # legacy browser name is not a request field
    [KEY_HOTKEY], KEY_HOTKEY,
])
def test_anything_else_is_refused(client, body, db):
    r = client.post('/hub/hotkey', json=body)
    assert r.status_code == 400 and r.get_json()['code'] == 'bad_hotkey'
    assert not (db / 'appearance').exists()


def test_clear_is_null_and_only_json_and_only_small(client, db):
    assert save(client, KEY_HOTKEY).status_code == 200
    assert save(client, None).status_code == 200
    assert client.get('/hub/hotkey').get_json() == {'hotkey': None, 'saved': False}
    assert client.post('/hub/hotkey', data={'hotkey': KEY_HOTKEY}).status_code == 400
    assert client.post('/hub/hotkey', data='{"hotkey":null}', content_type='text/plain').status_code == 400
    big = json.dumps({'hotkey': KEY_HOTKEY}) + ' ' * 600
    assert client.post('/hub/hotkey', data=big, content_type='application/json').status_code == 413


def test_cross_site_post_is_refused(client, db):
    r = client.post('/hub/hotkey', json={'hotkey': KEY_HOTKEY}, headers={'Origin': 'https://elsewhere.example'})
    assert r.status_code == 403
    assert not (db / 'appearance').exists()


def test_needs_the_same_sign_in_as_the_hub(client, monkeypatch, db):
    _as(monkeypatch, None)
    assert client.get('/hub/hotkey').status_code == 401
    assert save(client, KEY_HOTKEY).status_code == 401
    assert client.get('/hub/hotkey', headers={'X-Agent-Key': 'wrong'}).status_code == 403
    assert client.post('/hub/hotkey', json={'hotkey': KEY_HOTKEY}, headers={'X-Agent-Key': 'wrong'}).status_code == 403
    assert not (db / 'appearance').exists()


def test_the_agent_key_is_not_a_person(client, monkeypatch, db):
    _as(monkeypatch, None)
    for r in (client.get('/hub/hotkey', headers={'X-Agent-Key': KEY_A}),
              client.post('/hub/hotkey', json={'hotkey': KEY_HOTKEY}, headers={'X-Agent-Key': KEY_A})):
        assert r.status_code == 403 and r.get_json()['code'] == 'person_required'
    assert not (db / 'appearance').exists()


@pytest.mark.parametrize('junk', ['', '{', '[]', '"dark"', '{"hotkey":{"type":"key"}}', '{"hotkey":"x"}', 'x' * 5000])
def test_broken_file_reads_as_no_hotkey(client, db, junk):
    save(client, KEY_HOTKEY)
    only_file(db).write_text(junk)
    assert client.get('/hub/hotkey').get_json() == {'hotkey': None, 'saved': False}
    assert save(client, MOUSE_HOTKEY).status_code == 200
    assert client.get('/hub/hotkey').get_json() == {'hotkey': MOUSE_HOTKEY, 'saved': True}


def test_failed_write_keeps_the_old_hotkey_and_says_so(client, db, monkeypatch):
    save(client, KEY_HOTKEY)

    def boom(*a, **k):
        raise OSError('disk full')

    monkeypatch.setattr(os, 'replace', boom)
    r = save(client, MOUSE_HOTKEY)
    assert r.status_code == 503 and r.get_json()['code'] == 'not_saved'
    assert client.get('/hub/hotkey').get_json() == {'hotkey': KEY_HOTKEY, 'saved': True}
    assert [p.name for p in (db / 'appearance').iterdir() if p.name.startswith('.new-')] == []


def test_write_goes_through_a_temp_file(client, db, monkeypatch):
    seen = []
    real = os.replace
    monkeypatch.setattr(os, 'replace', lambda a, b: (seen.append((str(a), str(b))), real(a, b)))
    save(client, KEY_HOTKEY)
    assert len(seen) == 1 and seen[0][0] != seen[0][1] and seen[0][1] == str(only_file(db))


def test_no_durable_storage_is_no_hotkey_and_not_saved(client, monkeypatch):
    monkeypatch.delenv('BIZ_DB_DIR')
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)
    assert client.get('/hub/hotkey').get_json() == {'hotkey': None, 'saved': False}
    assert client.get('/hub/', headers=HTML).status_code == 200
    assert save(client, KEY_HOTKEY).status_code == 503


def test_local_install_without_clerk(monkeypatch, hubdir, db):  # noqa: F811
    c = _make(monkeypatch, hubdir, clerk=False)
    assert save(c, KEY_HOTKEY).status_code == 200
    assert c.get('/hub/hotkey').get_json() == {'hotkey': KEY_HOTKEY, 'saved': True}


@pytest.mark.parametrize('method', ['get', 'post'])
def test_no_person_is_never_let_through(client, monkeypatch, db, method):
    import routes.hub as h
    monkeypatch.setattr(h, '_who', lambda: (None, None))
    monkeypatch.setattr(h, '_gate', lambda: None)
    r = client.get('/hub/hotkey') if method == 'get' else save(client, KEY_HOTKEY)
    assert r.status_code == 401 and r.get_json()['code'] == 'auth_required'
    assert not (db / 'appearance').exists()

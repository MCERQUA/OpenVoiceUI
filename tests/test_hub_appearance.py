"""The signed-in person's light / dark choice (/hub/appearance, services/appearance.py).

One choice per person in this business's db directory; the person comes from the sign-in only; anything but
system / light / dark is refused; a missing or broken file reads as system; the page arrives with the choice.
"""
import json
import os

import pytest

from tests.test_hub import HTML, KEY_A, OWNER, _as, _make, hubdir  # noqa: F401  (hubdir is a fixture)

OTHER = 'user_owner_b'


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


def save(c, theme):
    return c.post('/hub/appearance', json={'theme': theme})


def page_cfg(c):
    html = c.get('/hub/', headers=HTML).get_data(as_text=True)
    cfg = json.loads(html.split('globalThis.JAMBOT_HUB=', 1)[1].split(';globalThis.JAMDASH_TENANT', 1)[0])
    return cfg, html


def only_file(db):
    files = list((db / 'appearance').iterdir())
    assert len(files) == 1, files
    return files[0]


def test_nothing_saved_is_system(client):
    r = client.get('/hub/appearance')
    assert r.status_code == 200 and r.get_json() == {'theme': 'system', 'saved': False}
    assert 'no-store' in r.headers['Cache-Control']
    cfg, _ = page_cfg(client)
    assert (cfg['theme'], cfg['themeSaved']) == ('system', False)


@pytest.mark.parametrize('theme', ['dark', 'light', 'system'])
def test_saved_choice_comes_back_and_arrives_with_the_page(client, theme):
    r = save(client, theme)
    assert r.status_code == 200 and r.get_json() == {'theme': theme, 'saved': True}
    assert client.get('/hub/appearance').get_json() == {'theme': theme, 'saved': True}
    cfg, html = page_cfg(client)
    assert (cfg['theme'], cfg['themeSaved']) == (theme, True)
    # applied by the first script in <head>, ahead of every stylesheet and module
    first = html.split('<script', 2)[1]
    assert 'JAMBOT_HUB=' in first and "setAttribute('data-theme',t)" in first


def test_one_persons_choice_is_not_anothers(client, monkeypatch, db):
    save(client, 'dark')
    _as(monkeypatch, OTHER)
    assert client.get('/hub/appearance').get_json() == {'theme': 'system', 'saved': False}
    save(client, 'light')
    _as(monkeypatch, OWNER)
    assert client.get('/hub/appearance').get_json()['theme'] == 'dark'
    assert len(list((db / 'appearance').iterdir())) == 2
    assert not any(OWNER in p.name or OTHER in p.name for p in (db / 'appearance').iterdir())


@pytest.mark.parametrize('body', [
    {'theme': 'purple'}, {'theme': 'Dark'}, {'theme': ''}, {'theme': None}, {'theme': ['dark']}, {},
    {'theme': 'dark', 'user': OTHER}, ['dark'], 'dark',
])
def test_anything_else_is_refused(client, body, db):
    r = client.post('/hub/appearance', json=body)
    assert r.status_code == 400 and r.get_json()['code'] == 'bad_theme'
    assert not (db / 'appearance').exists()


def test_only_json_and_only_small(client, db):
    assert client.post('/hub/appearance', data={'theme': 'dark'}).status_code == 400
    assert client.post('/hub/appearance', data='{"theme":"dark"}', content_type='text/plain').status_code == 400
    big = '{"theme":"dark"' + ' ' * 400 + '}'
    assert client.post('/hub/appearance', data=big, content_type='application/json').status_code == 413
    assert not (db / 'appearance').exists()


def test_cross_site_post_is_refused(client, db):
    r = client.post('/hub/appearance', json={'theme': 'dark'}, headers={'Origin': 'https://elsewhere.example'})
    assert r.status_code == 403
    assert not (db / 'appearance').exists()


def test_needs_the_same_sign_in_as_the_hub(client, monkeypatch, db):
    _as(monkeypatch, None)
    assert client.get('/hub/appearance').status_code == 401
    assert save(client, 'dark').status_code == 401
    assert client.get('/hub/appearance', headers={'X-Agent-Key': 'wrong'}).status_code == 403
    assert client.post('/hub/appearance', json={'theme': 'dark'}, headers={'X-Agent-Key': 'wrong'}).status_code == 403
    assert not (db / 'appearance').exists()


def test_the_agent_key_is_not_a_person(client, monkeypatch, db):
    _as(monkeypatch, None)
    for r in (client.get('/hub/appearance', headers={'X-Agent-Key': KEY_A}),
              client.post('/hub/appearance', json={'theme': 'dark'}, headers={'X-Agent-Key': KEY_A})):
        assert r.status_code == 403 and r.get_json()['code'] == 'person_required'
    assert not (db / 'appearance').exists()


@pytest.mark.parametrize('junk', ['', '{', '[]', '"dark"', '{"theme":"blue"}', '{"theme":["dark"]}', 'x' * 5000])
def test_broken_file_reads_as_system(client, db, junk):
    save(client, 'dark')
    only_file(db).write_text(junk)
    assert client.get('/hub/appearance').get_json() == {'theme': 'system', 'saved': False}
    assert page_cfg(client)[0]['theme'] == 'system'
    assert save(client, 'light').status_code == 200          # and can be saved over
    assert client.get('/hub/appearance').get_json()['theme'] == 'light'


def test_failed_write_keeps_the_old_choice_and_says_so(client, db, monkeypatch):
    save(client, 'dark')

    def boom(*a, **k):
        raise OSError('disk full')

    monkeypatch.setattr(os, 'replace', boom)
    r = save(client, 'light')
    assert r.status_code == 503 and r.get_json()['code'] == 'not_saved'
    assert client.get('/hub/appearance').get_json()['theme'] == 'dark'
    assert [p.name for p in (db / 'appearance').iterdir() if p.name.startswith('.new-')] == []


def test_write_goes_through_a_temp_file(client, db, monkeypatch):
    seen = []
    real = os.replace
    monkeypatch.setattr(os, 'replace', lambda a, b: (seen.append((str(a), str(b))), real(a, b)))
    save(client, 'dark')
    assert len(seen) == 1 and seen[0][0] != seen[0][1] and seen[0][1] == str(only_file(db))


def test_no_durable_storage_is_system_and_not_saved(client, monkeypatch):
    monkeypatch.delenv('BIZ_DB_DIR')
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)
    assert client.get('/hub/appearance').get_json() == {'theme': 'system', 'saved': False}
    assert client.get('/hub/', headers=HTML).status_code == 200
    assert save(client, 'dark').status_code == 503


def test_local_install_without_clerk(monkeypatch, hubdir, db):  # noqa: F811
    c = _make(monkeypatch, hubdir, clerk=False)
    assert save(c, 'dark').status_code == 200
    assert c.get('/hub/appearance').get_json()['theme'] == 'dark'


@pytest.mark.parametrize('method', ['get', 'post'])
def test_no_person_is_never_let_through(client, monkeypatch, db, method):
    import routes.hub as h
    monkeypatch.setattr(h, '_who', lambda: (None, None))
    monkeypatch.setattr(h, '_gate', lambda: None)
    r = client.get('/hub/appearance') if method == 'get' else save(client, 'dark')
    assert r.status_code == 401 and r.get_json()['code'] == 'auth_required'
    assert not (db / 'appearance').exists()


def test_saved_file_can_be_read_by_a_backup_under_another_account(client, db):
    save(client, 'dark')
    assert only_file(db).stat().st_mode & 0o777 == 0o644
    save(client, 'light')
    assert only_file(db).stat().st_mode & 0o777 == 0o644

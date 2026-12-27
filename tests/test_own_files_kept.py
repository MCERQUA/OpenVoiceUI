"""The app's and the Hub's own program files are kept by the browser and asked about each time.

What an owner gets: the second visit does not load the program again. What must stay true: a changed file is
always sent again, a signed-out browser is refused before "not changed" is ever said, and pages, pictures and
data answers are not kept.
"""
import gzip
import os

import pytest

from services import own_files
from test_hub import KEY_A, OWNER, _as, _make, hubdir  # noqa: F401 (hubdir is a fixture)

KEPT = 'private, no-cache'
SCRIPT = ('export const x = 1;\n' * 200).encode()


@pytest.fixture()
def shipped(hubdir):
    (hubdir / 'assets' / 'css').mkdir(exist_ok=True)
    (hubdir / 'assets' / 'img').mkdir(exist_ok=True)
    (hubdir / 'assets' / 'js' / 'app.js').write_bytes(SCRIPT)
    (hubdir / 'assets' / 'css' / 'jamdash.css').write_bytes(b'.a{color:red}\n' * 200)
    (hubdir / 'assets' / 'img' / 'mark.svg').write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    (hubdir / 'assets' / 'img' / 'mark.jpg').write_bytes(b'\xff\xd8\xff picture')
    (hubdir / 'assets' / 'img' / 'letters.woff2').write_bytes(b'wOF2' + bytes(range(256)) * 8)
    return hubdir


@pytest.fixture()
def client(monkeypatch, shipped):
    c = _make(monkeypatch, shipped)
    _as(monkeypatch, OWNER)
    return c


APP_JS = '/hub/assets/js/app.js'
HUB_FILES = [APP_JS, '/hub/assets/css/jamdash.css', '/hub/assets/img/mark.svg',
             '/hub/assets/img/letters.woff2', '/shared/jamdash.css']


def _get(client, path, **headers):
    return client.get(path, headers={k.replace('_', '-'): v for k, v in headers.items()})


# ── the Hub's files ─────────────────────────────────────────────────────────
@pytest.mark.parametrize('path', HUB_FILES)
def test_hub_file_is_kept_and_answers_not_changed(client, path):
    for accept in ('gzip, deflate, br', 'identity'):
        first = _get(client, path, Accept_Encoding=accept)
        assert first.status_code == 200
        assert first.headers['Cache-Control'] == KEPT
        assert first.headers['X-Robots-Tag'] == 'noindex, nofollow'  # a business's Hub is for no search engine
        tag = first.headers['ETag']
        assert tag.startswith('"')                                   # strong
        again = _get(client, path, Accept_Encoding=accept, If_None_Match=tag)
        assert again.status_code == 304 and again.data == b''
        assert again.headers['ETag'] == tag and again.headers['Cache-Control'] == KEPT
        assert again.headers['X-Robots-Tag'] == 'noindex, nofollow'
        assert ('Accept-Encoding' in again.headers.get('Vary', '')) == (not path.endswith('.woff2'))


def test_text_is_compressed_only_for_a_browser_that_takes_it(client):
    small = _get(client, APP_JS, Accept_Encoding='gzip, deflate, br')
    assert small.headers['Content-Encoding'] == 'gzip' and gzip.decompress(small.data) == SCRIPT
    assert len(small.data) < len(SCRIPT) and int(small.headers['Content-Length']) == len(small.data)
    assert 'Accept-Encoding' in small.headers['Vary']
    for accept in ('br', 'identity', 'gzip;q=0', 'compress, zstd', ''):
        plain = _get(client, APP_JS, Accept_Encoding=accept)
        assert plain.data == SCRIPT and 'Content-Encoding' not in plain.headers, accept
        assert plain.headers['ETag'] != small.headers['ETag'], accept
    # the tag of the compressed copy does not stand for the plain file
    assert _get(client, APP_JS, If_None_Match=small.headers['ETag']).status_code == 200
    font = _get(client, '/hub/assets/img/letters.woff2', Accept_Encoding='gzip')
    assert 'Content-Encoding' not in font.headers                     # already compressed


@pytest.mark.parametrize('accept', ['gzip', 'identity'])
def test_other_content_with_same_name_size_and_date_is_sent(client, shipped, accept):
    f = shipped / 'assets' / 'js' / 'app.js'
    before = os.stat(f)
    tag = _get(client, APP_JS, Accept_Encoding=accept).headers['ETag']
    new = SCRIPT.replace(b'= 1;', b'= 2;')
    f.write_bytes(new)
    os.utime(f, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (os.stat(f).st_size, os.stat(f).st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    r = _get(client, APP_JS, Accept_Encoding=accept, If_None_Match=tag)
    assert r.status_code == 200 and r.headers['ETag'] != tag
    assert (gzip.decompress(r.data) if accept == 'gzip' else r.data) == new


@pytest.mark.parametrize('path', HUB_FILES[:4])
def test_sign_in_is_asked_before_not_changed(client, monkeypatch, path):
    tag = _get(client, path).headers['ETag']
    assert _get(client, path, If_None_Match=tag).status_code == 304
    _as(monkeypatch, None)                            # signed out, or a person this business does not know
    for held in (tag, '*'):
        assert _get(client, path, If_None_Match=held).status_code == 401
    assert _get(client, path, If_None_Match=tag, X_Agent_Key='agent-key-tenant-b').status_code == 403
    assert _get(client, path, If_None_Match=tag, X_Agent_Key=KEY_A).status_code == 304


def test_tags_ranges_and_head(client):
    tag = _get(client, APP_JS).headers['ETag']
    assert _get(client, APP_JS, If_None_Match='"nothing"').status_code == 200
    assert _get(client, APP_JS, If_None_Match='"nothing", "else"').status_code == 200
    assert _get(client, APP_JS, If_None_Match='"nothing", %s, "else"' % tag).status_code == 304
    assert _get(client, APP_JS, If_None_Match='W/' + tag).status_code == 304    # a store on the way may weaken it
    ranged = _get(client, APP_JS, Range='bytes=0-9')
    assert ranged.status_code == 200 and ranged.data == SCRIPT                  # the whole file, never a wrong part
    head = client.head(APP_JS, headers={'Accept-Encoding': 'gzip'})
    full = _get(client, APP_JS, Accept_Encoding='gzip')
    assert head.status_code == 200 and head.data == b''
    for h in ('ETag', 'Content-Length', 'Content-Encoding', 'Cache-Control'):
        assert head.headers[h] == full.headers[h], h
    assert client.head(APP_JS, headers={'If-None-Match': tag}).status_code == 304


def test_page_pictures_and_data_answers_are_not_kept(client):
    for path in ('/hub/', '/hub/version.json', '/hub/assets/img/mark.jpg', '/hub/ext/manifest.json'):
        r = _get(client, path, If_None_Match='*')
        assert r.status_code == 200, path
        assert 'no-store' in r.headers['Cache-Control'] and 'no-transform' in r.headers['Cache-Control'], path
        assert 'ETag' not in r.headers, path


def test_refused_paths_stay_refused_with_any_tag(client):
    for path in ('/hub/assets/js/link.js', '/hub/linkdir/secret.js', '/hub/data/jobs.json', '/hub/notes.txt',
                 '/hub/assets/js/.hidden.js', '/hub/assets/%2e%2e/%2e%2e/secret.js'):
        assert _get(client, path, If_None_Match='*').status_code == 404, path


# ── the app's files under /src/ ─────────────────────────────────────────────
@pytest.fixture()
def src(monkeypatch, tmp_path):
    from flask import Flask
    import routes.static_files as static_files
    d = tmp_path / 'src'
    d.mkdir()
    (d / 'app.js').write_bytes(SCRIPT)
    (d / 'face.css').write_bytes(b'body{}')
    (d / 'face.glb').write_bytes(b'glTF' + bytes(64))
    (d / 'admin.html').write_text('<!DOCTYPE html><title>admin</title>')
    (d / 'NOTES.md').write_text('notes')
    monkeypatch.setattr(static_files, 'APP_ROOT', tmp_path)
    app = Flask(__name__)
    app.register_blueprint(static_files.static_files_bp)
    return app.test_client(), d


@pytest.mark.parametrize('name', ['app.js', 'face.css', 'face.glb'])
def test_src_file_is_kept_and_answers_not_changed(src, name):
    c, d = src
    first = c.get('/src/' + name)
    assert first.status_code == 200 and first.data == (d / name).read_bytes()
    assert first.headers['Cache-Control'] == KEPT
    assert 'Last-Modified' not in first.headers
    again = c.get('/src/' + name, headers={'If-None-Match': '"other", ' + first.headers['ETag']})
    assert again.status_code == 304 and again.data == b'' and again.headers['Cache-Control'] == KEPT


def test_src_changed_content_is_sent_even_with_same_size_and_date(src):
    c, d = src
    before = os.stat(d / 'app.js')
    tag = c.get('/src/app.js').headers['ETag']
    new = SCRIPT.replace(b'= 1;', b'= 2;')
    (d / 'app.js').write_bytes(new)
    os.utime(d / 'app.js', ns=(before.st_atime_ns, before.st_mtime_ns))
    r = c.get('/src/app.js', headers={'If-None-Match': tag})
    assert r.status_code == 200 and r.data == new and r.headers['ETag'] != tag
    later = {'If-Modified-Since': 'Fri, 01 Jan 2100 00:00:00 GMT'}
    assert c.get('/src/app.js', headers=later).status_code == 200       # a date alone never says "not changed"


def test_src_ranges_and_head(src):
    c, d = src
    tag = c.get('/src/app.js').headers['ETag']
    part = c.get('/src/app.js', headers={'Range': 'bytes=0-9'})
    assert part.status_code == 206 and part.data == SCRIPT[:10]
    stale = c.get('/src/app.js', headers={'Range': 'bytes=0-9', 'If-Range': '"older"'})
    assert stale.status_code == 200 and stale.data == SCRIPT
    head = c.head('/src/app.js')
    assert head.status_code == 200 and head.data == b'' and head.headers['ETag'] == tag
    assert int(head.headers['Content-Length']) == len(SCRIPT)


def test_src_pages_and_other_files_are_not_kept(src):
    c, _ = src
    for name in ('admin.html', 'NOTES.md'):
        assert 'no-store' in c.get('/src/' + name).headers['Cache-Control'], name
    assert c.get('/src/none.js', headers={'If-None-Match': '*'}).status_code == 404
    assert c.get('/src/%2e%2e/%2e%2e/etc/hostname', headers={'If-None-Match': '*'}).status_code in (400, 404)


# ── the compressed copies (standard library only) ───────────────────────────
def test_a_copy_is_made_once(monkeypatch):
    made = []
    real = gzip.compress
    monkeypatch.setattr(own_files.gzip, 'compress', lambda *a, **k: made.append(1) or real(*a, **k))
    data = os.urandom(500) * 4
    tag = own_files.content_tag(data)
    assert own_files.compressed(data, tag) == own_files.compressed(data, tag)
    assert gzip.decompress(own_files.compressed(data, tag)) == data and len(made) == 1


def test_copies_never_hold_more_than_the_limit(monkeypatch):
    assert own_files.CACHE_LIMIT < 5 * 1024 * 1024
    monkeypatch.setattr(own_files, 'CACHE_LIMIT', 20_000)
    for _ in range(40):
        data = os.urandom(3000)
        assert gzip.decompress(own_files.compressed(data, own_files.content_tag(data))) == data
        assert own_files.held_bytes() <= 20_000
    big = os.urandom(50_000)                                          # larger than the room: sent, not kept
    assert gzip.decompress(own_files.compressed(big, own_files.content_tag(big))) == big
    assert own_files.held_bytes() <= 20_000
    assert sum(len(v) for v in own_files._copies.values()) == own_files.held_bytes()

"""A ready-made page that carries its own changes stays; an unmodified one goes on being updated.

At start the app places missing pages and replaces a stamped page whose installed stamp differs, but only
when the installed copy is a version the app has shipped (default-pages/.shipped.json). Every page here
is made up.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from services import default_pages as dp

ROOT = Path(__file__).resolve().parent.parent
TOOL = 'tools/write_shipped_pages.py'


def page(stamp, body, head=''):
    stamp_line = f'<!-- openvoiceui-version: {stamp} -->\n' if stamp else ''
    return f'<!DOCTYPE html>\n{stamp_line}<html>\n<head>\n{head}<title>t</title>\n</head>\n<body>\n{body}\n</body>\n</html>\n'


OLD, NEW = page('1', '<p>old tool</p>'), page('2', '<p>new tool</p>')
OWN = page('1', '<p>old tool</p>\n<p>a button the owner asked for</p>')


@pytest.fixture
def box(tmp_path, monkeypatch):
    from services import canvas_versioning as cv

    class Box:
        source, pages, state = tmp_path / 'default-pages', tmp_path / 'canvas-pages', tmp_path / 'db' / 'kept.json'

        def ship(self, name, text, *earlier):
            (self.source / name).write_text(text)
            listed = self.source / dp.SHIPPED_LIST
            data = json.loads(listed.read_text()) if listed.exists() else {'pages': {}}
            data['pages'][name] = [dp.content_hash(v.encode()) for v in (text, *earlier)]
            listed.write_text(json.dumps(data))

        def install(self, name, text):
            (self.pages / name).write_text(text, newline='')

        def read(self, name='tool.html'):
            return (self.pages / name).read_text()

        def versions(self):
            return [p.read_text() for p in sorted((self.pages / '.versions').glob('*'))]

        def start(self):
            dp.seed_default_pages(self.source, self.pages, self.state)

        def kept(self):
            return dp.read_kept(self.state)

    Box.source.mkdir()
    Box.pages.mkdir()
    monkeypatch.setattr(cv, 'CANVAS_PAGES_DIR', Box.pages)
    return Box()


def test_a_missing_page_is_placed_and_the_list_is_not(box):
    box.ship('tool.html', NEW)
    box.start()
    assert box.read() == NEW
    assert sorted(p.name for p in box.pages.iterdir()) == ['tool.html']
    assert not box.state.exists()


def test_an_unmodified_page_is_updated_and_the_old_one_kept_as_a_version(box):
    box.ship('tool.html', NEW, OLD)
    box.install('tool.html', OLD)
    box.start()
    assert box.read() == NEW and box.versions() == [OLD] and box.kept() == {}


def test_a_page_with_its_own_changes_stays_and_is_listed(box, caplog):
    box.ship('tool.html', NEW, OLD)
    box.install('tool.html', OWN)
    with caplog.at_level(logging.INFO, logger='services.default_pages'):
        box.start()
    assert box.read() == OWN and not (box.pages / '.versions').exists()
    entry = box.kept()['tool.html']
    assert (entry['installed'], entry['shipped']) == ('1', '2') and entry['since'].endswith('Z')
    assert sum('carries its own changes' in r.getMessage() for r in caplog.records) == 1


def test_since_stays_through_later_releases_and_the_entry_goes_once_the_page_is_current(box):
    box.ship('tool.html', NEW, OLD)
    box.install('tool.html', OWN)
    box.state.parent.mkdir()
    box.state.write_text(json.dumps({'pages': {'tool.html': {'installed': '1', 'shipped': '2',
                                                             'since': '2001-02-03T04:05:06Z'}}}))
    box.ship('tool.html', page('3', '<p>newer</p>'), NEW, OLD)
    box.start()
    assert box.kept()['tool.html'] == {'installed': '1', 'shipped': '3', 'since': '2001-02-03T04:05:06Z'}
    box.install('tool.html', page('3', '<p>merged by hand</p>'))
    box.start()
    assert box.kept() == {} and 'merged by hand' in box.read()


@pytest.mark.parametrize('installed', [
    OLD.replace('<title>', '<meta name="page-icon" content="wrench">\n<title>'),
    OLD.replace('<head>', '<head><meta name="page-icon" content="wrench">'),
    OLD.replace('</head>', '<style id="frame-fix-20261207">html{background:#000}/* padding */</style></head>'),
    OLD.replace('</head>', '  <style id="frame-fix-20261207">\nhtml{background:#000}\n</style>\n</head>'),
    OLD.replace('\n', '  \r\n'),
    OLD + '\n\n',
    OLD.replace('<!-- openvoiceui-version: 1 -->\n', ''),
], ids=['icon-line', 'icon-inline', 'frame-inline', 'frame-block', 'line-ends', 'final-lines', 'no-stamp'])
def test_what_hosting_adds_does_not_make_a_page_the_owners(box, installed):
    box.ship('tool.html', NEW, OLD)
    box.install('tool.html', installed)
    box.start()
    assert box.read() == NEW


@pytest.mark.parametrize('installed', [
    OLD.replace('<head>', '<head><meta name="page-icon" content="wrench"><style>body{color:red}</style>'),
    OLD.replace('</head>', '<style id="my-colours">body{color:red}</style>\n</head>'),
    OLD.replace('<p>old tool</p>', '  <p>old tool</p>'),
    OLD.replace('<p>old tool</p>\n', ''),
    OLD.replace('</head>', '<style id="frame-fix-20261207">html{background:#000}body{color:red}</style></head>'),
    OLD.replace('</head>', '<style id="frame-fix-20261207">\nbody{color:red}\n</style>\n</head>'),
], ids=['beside-an-addition', 'own-style', 'indentation', 'line-removed', 'rule-in-frame-style', 'own-frame-style'])
def test_any_other_difference_keeps_the_page(box, installed):
    box.ship('tool.html', NEW, OLD)
    box.install('tool.html', installed)
    box.start()
    assert box.read() == installed and 'tool.html' in box.kept()


def test_an_own_page_under_the_same_name_stays(box):
    box.ship('tool.html', NEW, OLD)
    mine = '<html><body>my own job list</body></html>\n'
    box.install('tool.html', mine)
    box.start()
    assert box.read() == mine and box.kept()['tool.html']['installed'] is None


def test_an_unstamped_page_is_never_replaced(box):
    box.ship('tool.html', page(None, '<p>new</p>'), OLD)
    box.install('tool.html', OLD)
    box.start()
    assert box.read() == OLD and box.kept() == {}


@pytest.mark.parametrize('listed', [None, 'not json', '{"pages": []}'])
def test_without_the_list_no_installed_page_is_replaced(box, listed):
    box.ship('tool.html', NEW, OLD)
    path = box.source / dp.SHIPPED_LIST
    path.rename(path.with_name('set-aside')) if listed is None else path.write_text(listed)
    box.install('tool.html', OLD)
    box.start()
    assert box.read() == OLD and 'tool.html' in box.kept()


@pytest.mark.skipif(os.geteuid() == 0, reason='root may write everything')
def test_a_page_the_app_may_not_write_is_skipped_and_the_rest_goes_on(box):
    box.ship('locked.html', NEW, OLD)
    box.ship('tool.html', NEW, OLD)
    box.install('locked.html', OLD)
    box.install('tool.html', OLD)
    (box.pages / 'locked.html').chmod(0o444)
    box.start()
    assert box.read('locked.html') == OLD and box.read() == NEW


def test_a_link_in_place_of_a_page_is_not_followed(box, tmp_path):
    box.ship('tool.html', NEW, OLD)
    target = tmp_path / 'elsewhere.html'
    target.write_text(OLD)
    (box.pages / 'tool.html').symlink_to(target)
    box.start()
    assert target.read_text() == OLD and (box.pages / 'tool.html').is_symlink()


def test_a_page_stays_when_its_old_bytes_cannot_be_saved(box):
    box.ship('tool.html', NEW, OLD)
    box.install('tool.html', OLD)
    (box.pages / '.versions').write_text('not a folder')
    box.start()
    assert box.read() == OLD


@pytest.mark.parametrize('empty', ['', '\n \n'])
def test_an_empty_page_is_placed_again(box, empty):
    box.ship('tool.html', NEW, OLD)
    box.install('tool.html', empty)
    box.start()
    assert box.read() == NEW and box.kept() == {}


def test_a_full_disk_while_placing_leaves_no_empty_page(box, monkeypatch):
    box.ship('tool.html', NEW)
    real = os.write

    def full(fd, data):
        if bytes(data[:9]) == NEW.encode()[:9]:
            raise OSError(28, 'No space left on device')
        return real(fd, data)

    monkeypatch.setattr(os, 'write', full)
    box.start()
    assert list(box.pages.iterdir()) == []
    monkeypatch.setattr(os, 'write', real)
    box.start()
    assert box.read() == NEW


SHORTCUT = ("  {id:'hub-takeoffs',name:'Takeoffs',icon:'estimate-builder',action:'openExternal',"
            "url:'/hub/#/takeoffs'},\n")
ITEMS = "const ITEMS = [\n  {id:'business-hub',name:'Business Hub'},\n%s];"


def test_the_hosting_shortcut_is_no_own_change_and_stays_through_updates(box):
    first, second, third = (page(n, ITEMS % extra) for n, extra in (('1', ''), ('2', "  'b',\n"), ('3', "  'c',\n")))
    box.ship('tool.html', second, first)
    box.install('tool.html', page('1', ITEMS % SHORTCUT))
    box.start()
    assert box.read() == second.replace("Hub'},\n", "Hub'},\n" + SHORTCUT) and box.kept() == {}
    box.ship('tool.html', third, second, first)
    box.start()
    assert box.read() == third.replace("Hub'},\n", "Hub'},\n" + SHORTCUT)


def test_a_new_page_without_the_shortcuts_place_is_written_as_shipped(box):
    box.ship('tool.html', NEW, page('1', ITEMS % ''))
    box.install('tool.html', page('1', ITEMS % SHORTCUT))
    box.start()
    assert box.read() == NEW


@pytest.mark.parametrize('when', ['before the old bytes are read again', 'while the version is written'])
def test_a_change_saved_during_the_update_stays(box, monkeypatch, when):
    from services import canvas_versioning as cv
    box.ship('tool.html', NEW, OLD)
    box.install('tool.html', OLD)
    name = 'overwrite_keeping_old' if when.startswith('before') else '_save_version'
    real = getattr(cv, name)

    def saved_meanwhile(*a, **kw):
        box.install('tool.html', OWN)
        return real(*a, **kw)

    monkeypatch.setattr(cv, name, saved_meanwhile)
    box.start()
    assert box.read() == OWN


@pytest.mark.parametrize('broken', ['{{{', '[]', '{"pages": []}', '{"pages": {"tool.html": 5}}', '\udcff'],
                         ids=['not-json', 'a-list', 'pages-a-list', 'entry-a-number', 'not-utf8'])
def test_a_broken_state_file_is_written_anew(box, broken):
    box.ship('tool.html', NEW, OLD)
    box.install('tool.html', OWN)
    box.state.parent.mkdir()
    box.state.write_bytes(broken.encode('utf-8', 'surrogateescape'))
    box.start()
    assert box.read() == OWN and box.kept()['tool.html']['shipped'] == '2'


@pytest.mark.skipif(os.geteuid() == 0, reason='root may write everything')
def test_a_state_folder_that_cannot_be_written_stops_nothing(box, caplog):
    box.ship('other.html', NEW, OLD)
    box.ship('tool.html', NEW, OLD)
    box.install('other.html', OLD)
    box.install('tool.html', OWN)
    box.state.parent.mkdir()
    box.state.parent.chmod(0o555)
    try:
        box.start()
    finally:
        box.state.parent.chmod(0o755)
    assert box.read('other.html') == NEW and box.read() == OWN and not box.state.exists()
    assert any('Could not record' in r.getMessage() for r in caplog.records)


def test_a_page_that_is_not_utf8_stays(box):
    box.ship('other.html', NEW, OLD)
    box.ship('tool.html', NEW, OLD)
    mine = OWN.encode().replace(b'a button', b'caf\xe9 button')
    (box.pages / 'tool.html').write_bytes(mine)
    box.install('other.html', OLD)
    box.start()
    assert (box.pages / 'tool.html').read_bytes() == mine and box.read('other.html') == NEW
    assert box.kept()['tool.html']['installed'] == '1'


def test_the_app_places_pages_through_this_function_only():
    server = (ROOT / 'server.py').read_text(encoding='utf-8')
    assert server.count('seed_default_pages(DEFAULT_PAGES_DIR, CANVAS_PAGES_DIR, KEPT_PAGES_PATH)') == 1
    assert 'DEFAULT_PAGES_DIR.iterdir' not in server


# ---- the list that ships with the app ----

def unlisted(source_dir):
    """Stamped pages whose present content the list lacks."""
    shipped = dp.load_shipped(source_dir)
    return [p.name for p in sorted(source_dir.iterdir())
            if p.is_file() and not p.name.startswith('.')
            and dp.VERSION_RE.search('\n'.join(p.read_text(encoding='utf-8').split('\n')[:5]))
            and dp.content_hash(p.read_bytes()) not in shipped.get(p.name, ())]


def test_every_stamped_page_is_in_the_shipped_list():
    missing = unlisted(ROOT / 'default-pages')
    assert not missing, (f'{", ".join(missing)} changed and the new content is not in default-pages/.shipped.json. '
                         f'Run `python3 {TOOL}` and commit the list with the page.')


def test_the_check_notices_a_changed_page(box):
    box.ship('tool.html', NEW)
    assert unlisted(box.source) == []
    (box.source / 'tool.html').write_text(page('3', '<p>changed</p>'))
    assert unlisted(box.source) == ['tool.html']


def _writer():
    spec = importlib.util.spec_from_file_location('write_shipped_pages', ROOT / TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git_answer(*args):
    return subprocess.run(['git', '-C', str(ROOT), *args], capture_output=True, text=True).stdout.strip()


@pytest.mark.skipif(_git_answer('rev-parse', '--is-shallow-repository') != 'false',
                    reason='needs the git history (CI checks it out in full)')
def test_every_committed_version_is_in_the_shipped_list():
    """A version that is missing leaves every unchanged copy of it behind for good."""
    complete, listed = _writer().shipped_versions(ROOT)
    missing = sorted(n for n, hashes in complete.items() if set(hashes) - set(listed.get(n, ())))
    assert not missing, f'earlier versions of {", ".join(missing)} are not listed. Run `python3 {TOOL}`.'


def test_ci_checks_out_the_history_that_check_needs():
    part = (ROOT / '.github' / 'workflows' / 'tests.yml').read_text().split('\n  test:\n')[0]
    assert 'fetch-depth: 0' in part


def test_the_writer_lists_earlier_versions_and_drops_none(tmp_path):
    repo = tmp_path / 'repo'
    for part in ('default-pages', 'tools', 'services'):
        (repo / part).mkdir(parents=True)
    for rel in (TOOL, 'services/default_pages.py', 'services/safe_open.py'):
        (repo / rel).write_bytes((ROOT / rel).read_bytes())

    def git(*a):
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                        *a], check=True, capture_output=True)

    def tool(*a):
        return subprocess.run([sys.executable, str(repo / TOOL), *a], capture_output=True, text=True)

    git('init', '-q')
    for text in (OLD, NEW):
        (repo / 'default-pages' / 'tool.html').write_text(text)
        git('add', '.')
        git('commit', '-qm', 'page')
    check = tool('--check')
    assert check.returncode == 1 and 'tool.html: 2 shipped version(s)' in check.stdout
    listed = repo / 'default-pages' / dp.SHIPPED_LIST
    assert not listed.exists()
    listed.write_text(json.dumps({'pages': {'tool.html': ['listed-before'], 'gone.html': ['kept-too']}}))
    assert tool().returncode == 0
    assert dp.load_shipped(repo / 'default-pages') == {
        'gone.html': {'kept-too'},
        'tool.html': {'listed-before'} | {dp.content_hash(t.encode()) for t in (OLD, NEW)}}
    assert tool('--check').returncode == 0


# ---- who may read what was held back ----

@pytest.mark.parametrize('user, status', [('user_platform', 200), ('user_tenant_admin', 403), (None, 403)])
def test_the_kept_list_is_for_the_platform_admin(monkeypatch, tmp_path, user, status):
    from flask import Flask, g
    for name in ('psutil', 'websockets'):   # routes/admin imports them; this route uses neither
        if name not in sys.modules and not importlib.util.find_spec(name):
            monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    from routes.admin import admin_bp
    import services.auth as auth
    import services.paths as paths
    state = tmp_path / 'kept.json'
    state.write_text(json.dumps({'pages': {'tool.html': {'installed': '1', 'shipped': '2', 'since': 'x'}}}))
    monkeypatch.setattr(paths, 'KEPT_PAGES_PATH', state)
    monkeypatch.setattr(auth, '_PLATFORM_ADMIN_USER_IDS', {'user_platform'})
    app = Flask(__name__)
    app.config['CLERK_AUTH_ENABLED'] = True
    app.before_request(lambda: setattr(g, 'clerk_user_id', user))
    app.register_blueprint(admin_bp)
    answer = app.test_client().get('/api/admin/default-pages/kept')
    assert answer.status_code == status
    assert ('tool.html' in answer.get_data(as_text=True)) == (status == 200)

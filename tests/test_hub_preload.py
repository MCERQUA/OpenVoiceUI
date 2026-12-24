"""The Hub's page names the scripts it needs, so that the browser asks for them all at once.

The list comes from the files: the static imports, followed from the page's module script. What must stay true:
nothing that is only loaded on demand is named, a missing file is not named, and the page works without the list.
"""
import re

import pytest

from services import hub_preload
from test_hub import OWNER, _as, _make, hubdir  # noqa: F401 (hubdir is a fixture)

PAGE = ('<!DOCTYPE html><html><head><title>JamDash</title></head><body>'
        '<!-- <script type="module" src="assets/js/old-entry.js"></script> -->'
        '<script src="assets/js/classic.js"></script>'
        '<script type="module" src="assets/js/app.js"></script></body></html>')

TREE = {
    'app.js': """// import './in-line-comment.js';
/* import { x } from './in-block-comment.js';
   export * from './in-block-comment.js'; */
import {
  one,
  "a name" as two,
} from './chain1.js';
import * as ui from "./views/circle-a.js";
import './only-effects.js?v=3';
import gone from './missing.js';
import outside from '../../../secret.js';
import bare from 'some-package';
const text = "import './in-a-string.js'";
const tpl = `import './in-a-template.js' ${ui.name(`inner ${'}'} `)} from './in-a-template.js'`;
const pattern = /['"`]+\\/*/g;
const half = one / 2; const url = 'https://example.com/x';
const lazy = () => import('./on-demand.js');
if (lazy) { import('./on-demand-too.js'); }
export const from = './not-an-import.js';
export * from './re-exported.js';
export { three, four as five } from './named-again.js';
""",
    'chain1.js': "import a from './chain2.js';\nexport const one = 1;",
    'chain2.js': "import b from './views/chain3.js';",
    'views/chain3.js': "export default 3;",
    'views/circle-a.js': "import b from './circle-b.js';\nimport up from '../chain1.js';",
    'views/circle-b.js': "import a from './circle-a.js';",
}
LEAVES = ['only-effects.js', 're-exported.js', 'named-again.js']
NEVER = ['in-line-comment.js', 'in-block-comment.js', 'in-a-string.js', 'in-a-template.js', 'on-demand.js',
         'on-demand-too.js', 'not-an-import.js', 'old-entry.js', 'classic.js']
WANTED = {'assets/js/' + n for n in list(TREE) + LEAVES}


def _files():
    files = dict(TREE)
    for name in LEAVES + NEVER:
        files[name] = 'export default 0;'
    return {'assets/js/' + k: v for k, v in files.items()}


def test_the_graph_of_a_made_up_tree():
    files = _files()
    got = hub_preload.module_graph(PAGE, '/hub/', files.get)
    assert got[0] == '/hub/assets/js/app.js'
    assert len(got) == len(set(got))                                   # a circle names each file once
    assert {u[len('/hub/'):].split('?')[0] for u in got} == WANTED     # chain, circle; no missing, no on-demand
    assert '/hub/assets/js/only-effects.js?v=3' in got                 # the same address the import asks for


def test_the_lines_are_relative_and_only_for_what_is_still_served():
    files = _files()
    served = lambda rel: rel in files                                  # noqa: E731
    first = hub_preload.links('made-up', PAGE, '/hub/', files.get, served)
    assert '<link rel="modulepreload" fetchpriority="low" href="assets/js/views/chain3.js">\n' in first
    assert first.count('<link ') == len(WANTED) == first.count('fetchpriority="low"')    # the styles go first
    del files['assets/js/views/chain3.js']                             # read once; gone later: no line for it
    again = hub_preload.links('made-up', PAGE, '/hub/', files.get, served)
    assert 'chain3' not in again and again.count('<link ') == len(WANTED) - 1


def test_a_page_without_module_scripts_gets_no_lines():
    assert hub_preload.module_graph('<head></head><script src="a.js"></script>', '/hub/', lambda rel: 'x') == []


# ── in the page the route sends ─────────────────────────────────────────────
@pytest.fixture()
def shipped(hubdir):
    (hubdir / 'index.html').write_text(PAGE)
    for rel, code in _files().items():
        f = hubdir / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(code)
    (hubdir / 'assets' / 'js' / 'only-effects.js').write_bytes(b'\xff\xfe not text')    # cannot be read as a script
    hub_preload._known.clear()
    return hubdir


def _named(html):
    return re.findall(r'<link rel="modulepreload" fetchpriority="low" href="([^"]+)">', html)


def test_the_page_names_its_scripts_in_the_head(monkeypatch, shipped):
    client = _make(monkeypatch, shipped)
    _as(monkeypatch, OWNER)
    r = client.get('/hub/', headers={'Accept': 'text/html'})
    assert r.status_code == 200 and 'no-store' in r.headers['Cache-Control']
    html = r.get_data(as_text=True)
    names = _named(html)
    assert {n.split('?')[0] for n in names} == WANTED - {'assets/js/only-effects.js'}
    assert html.index('modulepreload') < html.index('</head>') and html.count('<script') == PAGE.count('<script') + 2
    for name in names:                                                 # every named file is one the Hub serves
        assert client.get('/hub/' + name).status_code == 200, name


def test_a_signed_out_browser_is_told_no_names(monkeypatch, shipped):
    client = _make(monkeypatch, shipped)
    _as(monkeypatch, None)
    r = client.get('/hub/', headers={'Accept': 'text/html'})
    assert r.status_code == 302 and 'modulepreload' not in r.get_data(as_text=True)


def test_the_page_still_comes_when_the_list_cannot_be_made(monkeypatch, shipped):
    client = _make(monkeypatch, shipped)
    _as(monkeypatch, OWNER)

    def broken(*args, **kwargs):
        raise RecursionError

    monkeypatch.setattr(hub_preload, 'links', broken)
    r = client.get('/hub/', headers={'Accept': 'text/html'})
    assert r.status_code == 200 and 'modulepreload' not in r.get_data(as_text=True)


def test_the_hub_in_this_image_is_walked_completely():
    from pathlib import Path
    top = Path(__file__).resolve().parent.parent / 'hub'
    read = lambda rel: (top / rel).read_text(encoding='utf-8') if (top / rel).is_file() else None    # noqa: E731
    got = hub_preload.module_graph((top / 'index.html').read_text(encoding='utf-8'), '/hub/', read)
    assert '/hub/assets/js/app.js' in got and '/hub/assets/js/api.js' in got
    named = {u[len('/hub/'):].split('?')[0] for u in got}
    for rel in named:                                                  # nothing named that is not there
        assert (top / rel).is_file(), rel

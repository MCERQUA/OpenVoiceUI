"""The install check-in page shows what it was given as text: nothing in it is ever read as markup.

Its return address comes from the address line and its error text from the registry's answer. The page's own script is run
here in node with a stand-in page that records what the script puts where.
"""
import json
import re
import shutil
import subprocess

import pytest
from flask import Flask

ODD = 'https://x.example/"><b onclick=y()>z</b>'

STAND_IN = """
const made = [];
function node(tag) {
  const n = { tag, kids: [], style: {}, appendChild(k) { this.kids.push(k); return k; } };
  Object.defineProperty(n, 'innerHTML', { set() { throw new Error('markup was written into the page'); } });
  let text = '';
  Object.defineProperty(n, 'textContent', { get: () => text, set(v) { text = String(v); n.kids = []; } });
  made.push(n);
  return n;
}
const msg = node('div');
const went = [];
global.document = { getElementById: () => msg, createElement: node };
global.history = { replaceState() {} };
global.setTimeout = (f) => { f(); };
global.window = { location: { hash: HASH, pathname: '/registry/checkin', search: '',
  get href() { return ''; }, set href(v) { went.push(v); } } };
global.fetch = async () => ({ ok: false, json: async () => ({ ok: false, error: '<i>no</i>', detail: '<img src=q>' }) });
SCRIPT
setImmediate(() => setImmediate(() => {
  const show = (n) => ({ tag: n.tag, text: n.textContent, href: n.href || null, kids: n.kids.map(show) });
  console.log(JSON.stringify({ msg: show(msg), went }));
}));
"""


def _open(**query):
    from routes.registry import registry_bp
    app = Flask(__name__)
    app.register_blueprint(registry_bp)
    return app.test_client().get('/registry/checkin', query_string=query).get_data(as_text=True)


@pytest.fixture()
def page():
    return _open(**{'return': ODD, 'app': 'a'})


def _run(page, url_hash):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed here')
    script = re.search(r'<script>(.*?)</script>', page, re.S).group(1)
    source = STAND_IN.replace('HASH', json.dumps(url_hash)).replace('SCRIPT', script)
    done = subprocess.run([node, '-e', source], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-600:]
    return json.loads(done.stdout)


def test_nothing_is_written_as_markup(page):
    assert 'innerHTML' not in page and 'outerHTML' not in page and 'insertAdjacentHTML' not in page


def test_the_return_address_is_only_a_links_address(page):
    link = _run(page, '')['msg']['kids'][0]
    assert (link['tag'], link['href'], link['text']) == ('a', ODD, 'Complete Check-in on Pinokio')


def test_the_way_back_is_a_web_address_or_none():
    assert '"returnUrl": ""' in _open(**{'return': 'javascript:x()'})


def test_no_text_can_end_the_pages_script():
    assert _open(repo='</script><b>x</b>').count('</script>') == 1


def test_the_registrys_answer_is_shown_as_text(page):
    out = _run(page, '#token=t')
    assert out['msg']['kids'][0]['tag'] == 'span'
    assert '<i>no</i>' in out['msg']['kids'][0]['text'] and '<img src=q>' in out['msg']['kids'][0]['text']
    assert out['went'] == [ODD + '?error=checkin_failed']

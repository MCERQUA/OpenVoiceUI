"""A sign-in cookie that has just run out, on an address that is not below /api/.

A page load goes to the sign-in and comes back. Inside a frame a small page asks the app around it for a fresh
sign-in and loads again (never the whole app inside its own frame). Scripts, pictures and style sheets get 401.
"""
import json
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest

from services.sign_in_page import FRAME_PAGE

ADDRESSES = ['/website-dev/about', '/openclaw-ui/', '/canvas-proxy']


@pytest.fixture()
def client(monkeypatch):
    for package in ('flask_cors', 'flask_limiter', 'flask_sock'):
        pytest.importorskip(package)
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZHVtbXkuY2xlcmsuYWNjb3VudHMuZGV2JA')
    monkeypatch.setenv('AGENT_API_KEY', 'agent-key-page-load')
    import services.auth as auth
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda token: None)     # every cookie has run out
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})

    @app.route('/<path:anything>')
    def reached(anything):
        return 'reached'

    return app.test_client(use_cookies=False)


def _ask(client, path, dest=None, accept='*/*', method='GET'):
    headers = {'Cookie': '__session=run.out.now', 'Accept': accept}
    if dest:
        headers['Sec-Fetch-Dest'] = dest
    return client.open(path, method=method, headers=headers)


@pytest.mark.parametrize('path', ADDRESSES + ['/website-dev/a%20b?next=%2Fx&y=1'])
def test_a_page_load_goes_to_the_sign_in_and_comes_back(client, path):
    answer = _ask(client, path, 'document', 'text/html')
    assert answer.status_code == 302
    location = urlsplit(answer.headers['Location'])
    assert location.path == '/' and parse_qs(location.query) == {'redirect': [path]}


@pytest.mark.parametrize('dest', ['iframe', 'frame'])
@pytest.mark.parametrize('path', ADDRESSES)
def test_a_frame_gets_the_small_page_not_the_app(client, path, dest):
    answer = _ask(client, path, dest, 'text/html')
    assert answer.status_code == 401 and 'Location' not in answer.headers
    assert answer.mimetype == 'text/html' and answer.data.decode() == FRAME_PAGE
    assert answer.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('dest,accept,method', [
    ('script', '*/*', 'GET'), ('style', 'text/css,*/*', 'GET'), ('image', 'image/*', 'GET'),
    ('empty', '*/*', 'GET'), (None, '*/*', 'GET'), (None, 'image/png', 'GET'), ('document', 'text/html', 'POST'),
    ('iframe', 'text/html', 'POST'),
])
@pytest.mark.parametrize('path', ADDRESSES)
def test_a_part_of_a_page_gets_401_and_no_page(client, path, dest, accept, method):
    answer = _ask(client, path, dest, accept, method)
    assert answer.status_code == 401 and answer.mimetype == 'application/json', (dest, accept, method)
    assert 'Location' not in answer.headers


def test_a_browser_that_does_not_say_what_it_loads_gets_the_page_that_finds_out(client):
    answer = _ask(client, '/website-dev/about', None, 'text/html,application/xhtml+xml')
    assert answer.status_code == 401 and answer.data.decode() == FRAME_PAGE


HARNESS = r"""
const vm = require('vm');
const [script, framed, state, event] = JSON.parse(process.argv[1]);
const did = { posted: [], waits: [], reloads: 0, replaced: null, link: null, cookie: '' };
const origin = 'https://app.example';
const location = { pathname: '/website-dev/a', search: '?b=1', hash: '', origin,
                   reload: () => did.reloads++, replace: (to) => { did.replaced = to; } };
const listeners = [];
const say = { textContent: '', appendChild: (a) => { did.link = [a.href, a.target]; } };
const window = { addEventListener: (_, f) => listeners.push(f) };
const around = { postMessage: (m, to) => did.posted.push([m.action, to]) };
window.top = framed ? around : window;
window.parent = framed ? around : window;
const history = { state, replaceState: (s) => { history.state = s; } };
const document = { getElementById: () => say, createElement: () => ({}), set cookie(v) { did.cookie = v; } };
vm.runInNewContext(script, { window, location, history, document, Date, encodeURIComponent,
                             setTimeout: (f, ms) => did.waits.push(ms) });
if (event) {
  const source = event.from === 'around' ? around : {};
  listeners.forEach((f) => f({ origin: event.origin, source, data: event.data }));
}
did.tries = history.state && history.state.signInTries;
console.log(JSON.stringify(did));
"""


def _run(framed=True, state=None, event=None):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    script = FRAME_PAGE.split('<script>')[1].split('</script>')[0]
    run = subprocess.run([node, '-e', HARNESS, json.dumps([script, framed, state, event])],
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_the_small_page_asks_the_app_around_it_and_loads_again_later():
    did = _run()
    assert did['posted'] == [['request-auth-token', 'https://app.example']]
    assert did['waits'] == [3000] and did['reloads'] == 0 and did['replaced'] is None


def test_the_small_page_takes_a_fresh_sign_in_only_from_the_app_around_it():
    good = {'origin': 'https://app.example', 'from': 'around', 'data': {'type': 'auth-token', 'token': 't1'}}
    did = _run(event=good)
    assert did['reloads'] == 1 and did['cookie'].startswith('__session=t1;') and did['tries'] == 1
    for bad in ({**good, 'origin': 'https://elsewhere.example'}, {**good, 'from': 'someone else'},
                {**good, 'data': {'type': 'other', 'token': 't1'}}):
        did = _run(event=bad)
        assert did['reloads'] == 0 and did['cookie'] == '', bad


def test_the_small_page_stops_after_four_tries_and_offers_the_sign_in_on_top():
    import time
    now = int(time.time() * 1000)
    did = _run(state={'signInTries': 4, 'signInAt': now})
    assert did['waits'] == [] and did['reloads'] == 0
    assert did['link'] == ['/?redirect=%2Fwebsite-dev%2Fa%3Fb%3D1', '_top']
    assert _run(state={'signInTries': 4, 'signInAt': now - 3_600_000})['waits'] == [3000]   # an hour later


def test_the_small_page_on_top_goes_to_the_sign_in():
    assert _run(framed=False)['replaced'] == '/?redirect=%2Fwebsite-dev%2Fa%3Fb%3D1'

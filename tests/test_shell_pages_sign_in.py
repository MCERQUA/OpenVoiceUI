"""Canvas pages asked for without a valid sign-in, and the sign-in the app's own screens need.

With CANVAS_REQUIRE_AUTH on, the desktop, the file explorer and the terminal need the same sign-in as a private page.
A frame without a valid one gets a small page of its own, which waits and loads again; a tab of its own goes to the
sign-in and comes back. With the setting off (the self-hosted default) the pages are open.
"""
import json
import shutil
import subprocess

import pytest

from services.waiting_page import FRAME_PAGE, OWN_SCREEN_PAGE

SHELL = ['desktop', 'file-explorer', 'terminal']
MARK = 'marker-of-the-page-7f3a'
AGENT = 'agent-key-shell-pages'
TS = 1709510400


@pytest.fixture()
def canvas(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import services.canvas_versioning as cv
    root = tmp_path / 'canvas-pages'
    (root / '.versions').mkdir(parents=True)
    for name in SHELL:
        html = f'<html><head></head><body>{MARK}<img src="{name}-picture.png"></body></html>'
        (root / f'{name}.html').write_text(html)
        (root / f'{name}-picture.png').write_bytes(b'picture-bytes')
        (root / '.versions' / f'{name}.{TS}.html').write_text(f'<html>{MARK} old</html>')
    manifest = tmp_path / 'canvas-manifest.json'
    manifest.write_text(json.dumps({'pages': {'desktop': {'filename': 'desktop.html', 'is_public': False}}}))
    monkeypatch.setattr(canvas, 'CANVAS_PAGES_DIR', root)
    monkeypatch.setattr(canvas, 'CANVAS_MANIFEST_PATH', manifest)
    monkeypatch.setattr(canvas, '_manifest_cache', {'data': None, 'mtime': 0})
    monkeypatch.setattr(canvas, 'CANVAS_REQUIRE_AUTH', True)
    monkeypatch.setattr(cv, 'CANVAS_PAGES_DIR', root)
    monkeypatch.setenv('AGENT_API_KEY', AGENT)
    import services.auth as auth
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda token: 'user_owner' if token == 'good' else None)
    return canvas


@pytest.fixture()
def client(canvas):
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    if 'canvas' not in app.blueprints:
        app.register_blueprint(canvas.canvas_bp)
    return app.test_client()


def _spellings(name):
    return [f'/pages/{name}.html', f'/pages/{name}.html?t=1', f'/pages/{name.title()}.html', f'/pages/{name.upper()}.HTML',
            f'/pages/{name}%2ehtml', f'/pages//{name}.html', f'/pages/{name}.html.',
            f'/pages/{name}', f'/pages/./{name}.html', f'/pages/{name}.html/']


@pytest.mark.parametrize('name', SHELL)
@pytest.mark.parametrize('headers', [{'Sec-Fetch-Dest': 'iframe'}, {}, {'Sec-Fetch-Dest': 'empty'}],
                         ids=['frame', 'unsaid', 'fetch'])
def test_a_stranger_gets_401_and_nothing_of_the_page(client, name, headers):
    for path in _spellings(name):
        answer = client.get(path, headers=headers, follow_redirects=True)
        assert answer.status_code == 401, (path, answer.status_code)
        assert MARK.encode() not in answer.data, path
    # two slashes in front name no address of the app (a web server in front usually merges them first)
    leading = client.get(f'http://localhost//pages/{name}.html', headers=headers, follow_redirects=True)
    assert leading.status_code in (401, 404) and MARK.encode() not in leading.data


@pytest.mark.parametrize('name', SHELL)
def test_a_frame_gets_the_small_page_and_is_not_sent_elsewhere(client, name):
    for headers in ({'Sec-Fetch-Dest': 'iframe', 'Accept': 'text/html'}, {'Accept': 'text/html'},
                    {'Sec-Fetch-Dest': 'empty', 'Sec-Fetch-Mode': 'navigate', 'Accept': 'text/html'}):
        answer = client.get(f'/pages/{name}.html', headers=headers)
        assert answer.status_code == 401 and answer.data.decode() == OWN_SCREEN_PAGE
        assert 'no-store' in answer.headers['Cache-Control'] and 'Location' not in answer.headers
        assert 'Set-Cookie' not in answer.headers
    assert name not in OWN_SCREEN_PAGE


@pytest.mark.parametrize('name', SHELL)
def test_a_tab_of_its_own_goes_to_the_sign_in_and_comes_back(client, name):
    answer = client.get(f'/pages/{name}.html', headers={'Sec-Fetch-Dest': 'document', 'Accept': 'text/html'})
    assert answer.status_code == 302 and answer.headers['Location'] == f'/?redirect=/pages/{name}.html'


@pytest.mark.parametrize('name', SHELL)
def test_the_signed_in_owner_gets_the_page_and_its_pictures(client, name):
    picture = f'/pages/{name}-picture.png'
    assert client.get(picture).status_code == 401
    client.set_cookie('__session', 'good')
    page = client.get(f'/pages/{name}.html', headers={'Sec-Fetch-Dest': 'iframe'})
    assert page.status_code == 200 and MARK.encode() in page.data
    assert any(c.startswith('ovu_canvas_assets=') for c in page.headers.getlist('Set-Cookie'))
    # the sign-in runs out a minute later: the pictures still load with what the page view set
    client.set_cookie('__session', 'run-out')
    cookie = next(c for c in page.headers.getlist('Set-Cookie') if c.startswith('ovu_canvas_assets='))
    client.set_cookie('ovu_canvas_assets', cookie.split(';')[0].split('=', 1)[1], path='/pages/')
    assert client.get(picture).data == b'picture-bytes'


@pytest.mark.parametrize('name', SHELL)
def test_the_version_history_follows_the_page(client, name):
    for url in (f'/api/canvas/versions/{name}', f'/api/canvas/versions/{name}/{TS}'):
        refused = client.get(url, headers={'Accept': 'text/html'})
        assert refused.status_code == 401 and MARK.encode() not in refused.data, url
        assert client.get(url, headers={'X-Agent-Key': AGENT}).status_code == 200, url
        client.set_cookie('__session', 'good')
        assert client.get(url).status_code == 200, url
        client.delete_cookie('__session')


@pytest.mark.parametrize('name', SHELL)
def test_self_hosted_stays_open(client, canvas, monkeypatch, name):
    monkeypatch.setattr(canvas, 'CANVAS_REQUIRE_AUTH', False)
    for path in (f'/pages/{name}.html', f'/pages/{name}-picture.png', f'/api/canvas/versions/{name}/{TS}'):
        assert client.get(path).status_code == 200, path


# ── the small page itself, run in node with a stubbed window ────────────────────────────────────────────────────
HARNESS = r"""
const origin = 'https://app.example';
const spec = JSON.parse(process.argv[1]);
const did = { posted: [], toApp: [], waits: [], reloads: 0, replaced: null, shown: false, say: '', label: '', looks: 0,
              cookie: '', prevented: false };
const on = {};
const timers = [];
const theApp = () => ({ pathname: '/', search: '', hash: '' });
const parent = { postMessage: (m, o) => did.posted.push([m.action, o]), location: theApp() };
const app = { postMessage: (m, o) => did.toApp.push([m.action, o]), location: theApp() };
// the window around everything: the app, another page of ours (spec.around), or one the browser does not let us read
if (spec.around === 'not-ours') Object.defineProperty(parent, 'location', { get: () => { throw new Error('denied'); } });
else if (spec.around) parent.location = spec.around;
global.window = { addEventListener: (type, fn) => { on[type] = fn; }, parent };
window.top = spec.ontop ? window : spec.nested ? app : parent;
global.location = { origin, pathname: '/pages/report.html', search: spec.search || '?job=42&t=1', hash: '#part-3',
                    reload: () => did.reloads++, replace: (u) => { did.replaced = u; } };
global.history = { state: spec.state || null, replaceState: (s) => { history.state = s; } };
const say = { set textContent(t) { did.say = t; } };
const again = { style: { set display(v) { did.shown = v !== 'none'; } }, hasAttribute: () => !!spec.ownScreen,
                set href(v) { did.button = v; }, set textContent(t) { did.label = t; }, set target(v) { did.target = v; },
                addEventListener: (type, fn) => { on[type] = fn; } };
const click = () => on.click({ preventDefault: () => { did.prevented = true; } });
const pass = (source = parent) => on.message({ origin, source, data: { type: 'auth-token', token: 't1' } });
const nobody = (source = parent) => on.message({ origin, source, data: { type: 'auth-signed-out' } });
global.document = { visibilityState: 'visible', addEventListener: (type, fn) => { on[type] = fn; },
                    getElementById: (id) => (id === 'say' ? say : again),
                    set cookie(v) { did.cookie = v; } };
global.setTimeout = (fn, ms) => { timers.push(fn); did.waits.push(ms); };
global.fetch = async (url, opts) => { did.looks++; did.method = opts.method; return { ok: did.looks >= (spec.okAt || 99) }; };
"""


def _run(script_after, **spec):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    body = FRAME_PAGE.split('<script>')[1].split('</script>')[0]
    program = (HARNESS + body + '\n(async () => {\n'
               'const tick = async () => { const fn = timers.shift(); if (fn) fn(); await null; await null; };\n'
               + script_after + '\ndid.state = history.state;\nconsole.log(JSON.stringify(did));\n})();')
    done = subprocess.run([node, '-e', program, json.dumps(spec)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_it_asks_the_app_and_offers_another_try_only_after_three_tries():
    early = _run('await tick(); await tick();')
    assert early['posted'][0] == ['request-auth-token', 'https://app.example']
    assert early['shown'] is False and early['say'] == ''
    third = _run('await tick(); await tick(); await tick();')
    assert third['shown'] is True and (third['say'], third['label']) == ('Still signing you in\u2026', 'Try again')
    assert third['waits'][:3] == [1000, 2000, 4000]


def test_it_says_sign_in_again_only_when_the_app_says_nobody_is_signed_in():
    did = _run('nobody(); for (let i = 0; i < 6; i++) await tick(); click();')
    assert (did['shown'], did['say'], did['label']) == (True, 'Please sign in again.', 'Sign in again')
    assert did['prevented'] is False and did['reloads'] == 0      # the link goes its way, to the sign-in
    later = _run('nobody(); pass();')                             # somebody signed in meanwhile
    assert later['reloads'] == 1


def test_from_a_page_inside_a_page_it_asks_the_app_itself():
    did = _run('pass(app);', nested=True)
    assert did['toApp'] == [['request-auth-token', 'https://app.example']] == did['posted']
    assert did['reloads'] == 1 and did['cookie'].startswith('__session=t1; path=/')
    assert _run('nobody(app);', nested=True)['say'] == 'Please sign in again.'


def test_try_again_loads_again_and_starts_the_count_afresh():
    did = _run("history.state = { passLoads: 4, passAt: Date.now() }; pass(); click();")
    assert did['prevented'] is True and did['reloads'] == 1 and did['state'] is None
    silent = _run('for (let i = 0; i < 3; i++) await tick(); click();')      # no word from the app
    assert silent['prevented'] is False and silent['reloads'] == 0              # the link: through the sign-in


def test_it_stops_looking_after_about_two_minutes():
    did = _run('for (let i = 0; i < 30; i++) await tick();')
    assert did['waits'] == [1000, 2000, 4000, 8000, 16000, 32000, 64000]
    assert (did['looks'], did['method'], did['reloads']) == (7, 'HEAD', 0)


def test_it_loads_again_when_the_page_opens_now():
    did = _run('for (let i = 0; i < 6; i++) await tick();', okAt=5)     # the cookie was renewed later
    assert did['reloads'] == 1


def test_a_fresh_sign_in_from_the_app_loads_the_page_without_a_click():
    did = _run("on.message({ origin, source: parent, data: { type: 'auth-token', token: 't1' } });")
    assert did['reloads'] == 1 and did['cookie'].startswith('__session=t1; path=/')


@pytest.mark.parametrize('message', [
    "{ origin: 'https://elsewhere.example', source: parent, data: { type: 'auth-token', token: 't' } }",
    "{ origin, source: {}, data: { type: 'auth-token', token: 't' } }",
    "{ origin, source: parent, data: { type: 'something-else', token: 't' } }",
    "{ origin: 'https://elsewhere.example', source: parent, data: { type: 'auth-signed-out' } }",
    "{ origin, source: {}, data: { type: 'auth-signed-out' } }",
])
def test_nobody_else_can_hand_it_a_sign_in(message):
    did = _run(f'on.message({message});')
    assert did['reloads'] == 0 and did['cookie'] == '' and did['say'] == ''


def test_after_four_loads_only_the_button_goes_on():
    state = {'passLoads': 4, 'passAt': 9_999_999_999_999}
    after = 'pass(); history.state.passAt = 1; pass(); for (let i = 0; i < 30; i++) await tick();'
    did = _run(after, state=state, okAt=1)
    assert did['reloads'] == 0 and did['looks'] == 0 and did['shown'] is True
    assert (did['say'], did['label']) == ('This page did not open.', 'Try again')
    old = _run('pass();', state={'passLoads': 4, 'passAt': 1})     # a visit long ago does not count
    assert old['reloads'] == 1


BACK = '/?redirect=%2Fpages%2Freport.html%3Fjob%3D42%26t%3D1%23part-3'


def test_on_top_it_goes_to_the_sign_in_with_the_whole_address():
    assert _run('', ontop=True)['replaced'] == BACK


@pytest.mark.parametrize('length, kept', [(2047, True), (2048, True), (2049, False), (4000, False)])
def test_a_very_long_question_part_is_left_out_of_the_way_to_the_sign_in(length, kept):
    start, end = '/?redirect=%2Fpages%2Freport.html', '%23part-3'
    letters = 'a' * (length - len(start + '%3Fq%3D' + end))
    did = _run('', ontop=True, search='?q=' + letters)
    assert did['replaced'] == start + ('%3Fq%3D' + letters if kept else '') + end


# another page of ours around the frame, in its own tab: nobody there hands out a sign-in
AROUND = {'pathname': '/pages/outer.html', 'search': '?a=1', 'hash': '#b'}
AROUND_BACK = '/?redirect=%2Fpages%2Fouter.html%3Fa%3D1%23b'


def test_the_button_does_not_leave_another_page_of_ours_that_is_around():
    before = _run('for (let i = 0; i < 3; i++) await tick();', around=AROUND)
    assert before['button'] == BACK and before['replaced'] is None       # nothing happens by itself
    did = _run('for (let i = 0; i < 3; i++) await tick(); click();', around=AROUND)
    assert did['button'] == AROUND_BACK and did['prevented'] is False and 'target' not in did
    own = _run('click();', around=AROUND, ownScreen=True)
    assert own['button'] == AROUND_BACK


def test_around_the_app_the_button_leads_to_the_page_that_was_wanted():
    did = _run('click();')
    assert did['button'] == BACK and 'target' not in did


def test_a_page_around_that_is_not_ours_is_not_left():
    did = _run('click();', around='not-ours')
    assert did['target'] == '_blank' and did['button'] == BACK


def test_the_button_leads_back_to_the_page_that_was_wanted():
    assert _run('')['button'] == BACK
    assert 'button' not in _run('', ownScreen=True)      # stays the start page
    assert 'data-start' in OWN_SCREEN_PAGE and '<a id="again" href="/"' in FRAME_PAGE


# ── every private page asked for in a frame ─────────────────────────────────────────────────────────────────────
FRAME = {'Sec-Fetch-Dest': 'iframe', 'Accept': 'text/html,application/xhtml+xml'}


@pytest.fixture()
def private(canvas):
    (canvas.CANVAS_PAGES_DIR / 'report.html').write_text(f'<html><head></head><body>{MARK}</body></html>')
    return canvas


# what arrives when the app's service worker hands a page load on
WORKER = {'Sec-Fetch-Dest': 'empty', 'Sec-Fetch-Mode': 'navigate', 'Accept': 'text/html,application/xhtml+xml'}


@pytest.mark.parametrize('headers', [FRAME, {'Sec-Fetch-Dest': 'frame', 'Accept': 'text/html'}, {'Accept': 'text/html'},
                                     WORKER],
                         ids=['iframe', 'frame', 'unsaid', 'service-worker'])
def test_a_private_page_in_a_frame_waits_and_says_nothing_about_the_page(client, private, headers):
    there = client.get('/pages/report.html?job=42', headers=headers)
    missing = client.get('/pages/no-such-page.html?job=42', headers=headers)
    for answer in (there, missing):
        assert answer.status_code == 401 and answer.data.decode() == FRAME_PAGE
        assert 'no-store' in answer.headers['Cache-Control'] and 'Location' not in answer.headers
        assert 'Set-Cookie' not in answer.headers
    assert MARK.encode() not in there.data


def test_a_private_page_in_a_tab_keeps_the_way_over_the_sign_in_with_its_query(client, private):
    from urllib.parse import parse_qs, urlsplit
    for path, wanted in (('/pages/report.html', '/pages/report.html'),
                         ('/pages/report.html?job=42&t=1&q=a%26b', '/pages/report.html?job=42&t=1&q=a%26b'),
                         ('/pages/my%20report.html?x=1', '/pages/my%20report.html?x=1')):
        answer = client.get(path, headers={'Sec-Fetch-Dest': 'document', 'Accept': 'text/html'})
        assert answer.status_code == 302, path
        assert parse_qs(urlsplit(answer.headers['Location']).query)['redirect'] == [wanted], path


@pytest.mark.parametrize('page', ['report', 'desktop'])
@pytest.mark.parametrize('length, kept', [(2047, True), (2048, True), (2049, False), (4000, False)])
def test_the_address_kept_over_the_sign_in_has_at_most_2048_characters(client, private, page, length, kept):
    start = f'/?redirect=/pages/{page}.html'
    letters = 'a' * (length - len(start + '%3Fq%3D'))
    answer = client.get(f'/pages/{page}.html?q={letters}', headers={'Sec-Fetch-Dest': 'document', 'Accept': 'text/html'})
    assert answer.status_code == 302
    assert answer.headers['Location'] == (start + '%3Fq%3D' + letters if kept else start)


def test_a_path_too_long_by_itself_leads_to_the_start_page(client, private):
    path = '/pages/' + 'abcdefghi/' * 300 + 'report.html'
    answer = client.get(path, headers={'Sec-Fetch-Dest': 'document', 'Accept': 'text/html'})
    assert answer.status_code == 302 and answer.headers['Location'] == '/'


@pytest.mark.parametrize('method, headers, status', [
    ('GET', {'Sec-Fetch-Dest': 'iframe'}, 401),                                   # asks for no HTML
    ('GET', {'Sec-Fetch-Dest': 'iframe', 'Accept': '*/*'}, 401),
    ('GET', {'Sec-Fetch-Dest': 'empty', 'Accept': 'text/html'}, 302),             # a script's own request
    ('GET', {'Sec-Fetch-Dest': 'empty', 'Sec-Fetch-Mode': 'cors', 'Accept': 'text/html'}, 302),
    ('GET', {'Sec-Fetch-Dest': 'empty', 'Sec-Fetch-Mode': 'same-origin', 'Accept': 'text/html'}, 302),
    ('HEAD', FRAME, 302),
    ('GET', {'Accept': 'text/html', 'X-Agent-Key': 'not-the-key'}, 302),
    ('GET', {'Accept': 'text/html', 'Authorization': 'Bearer run-out'}, 302),
    ('GET', {**FRAME, 'X-Agent-Key': AGENT}, 302),
])
def test_other_requests_for_a_private_page_are_answered_as_before(client, private, method, headers, status):
    answer = client.open('/pages/report.html', method=method, headers=headers)
    assert answer.status_code == status and answer.data.decode() != FRAME_PAGE and MARK.encode() not in answer.data
    if status == 302:
        assert answer.headers['Location'] == '/?redirect=/pages/report.html'


def test_the_signed_in_owner_gets_the_private_page_in_the_frame(client, private):
    client.set_cookie('__session', 'good')
    answer = client.get('/pages/report.html', headers=FRAME)
    assert answer.status_code == 200 and MARK.encode() in answer.data

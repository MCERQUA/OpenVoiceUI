"""Everything the app answers without a sign-in stands on this list, with the reason.

app.py opens whole prefixes and passes some addresses on to their own handler, so every route below one of
those needs a decision. The app is started as server.py starts it, and every rule in its url_map is asked
signed out (tests/running_app_probe.py):

- an address whose handler a stranger reaches fails here until it is named: OPEN (nothing private in the answer,
  or a write anybody may make) or OWN_GATE (the handler itself refuses);
- every OWN_GATE address is asked once with its real handler and has to refuse;
- every path in ``_PRIVATE_READS`` (app.py) has to be a route and has to refuse;
- a name on a list that nobody reaches any more fails as well, so the lists stay true.

A name is the rule as Flask holds it; a write has its method in front. Two things are not in a test run and are
not covered here: extensions from OVU_EXT_DIR, and plugins that are not bundled in plugins/. A bundled plugin
whose module cannot be imported is read from its source instead.
"""
import ast
import functools
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Nothing private in the answer, or public on purpose.
OPEN = {
    '/quote-approval': 'empty quote page, data requires a private token',
    '/': 'the app page, which holds the sign-in',
    '/pi': 'the same page for a small screen',
    '/api/auth/check': 'says whether the token sent along is good',
    '/api/config': 'public settings of the page, loaded before sign-in',
    '/api/version': 'version of the app, for the update notice',
    '/health/live': 'the server is up',
    '/health/ready': 'the server and its parts are up',
    '/manifest.json': 'fetched by the browser before sign-in',
    '/sw.js': 'fetched by the browser before sign-in',
    '/shared/jamdash.css': 'style sheet',
    '/review': 'page of a review link, no data',
    '/review/review.js': 'script of that page',
    '/review/review.css': 'style sheet of that page',
    '/api/custom-faces': 'the faces to choose from',
    '/api/custom-faces/<face_id>': 'one face',
    '/api/custom-faces/template': 'the template for a face',
    '/api/icons/global-library': 'shared icon list',
    '/api/icons/global-library/image/<path:icon_path>': 'one shared icon',
    '/api/icons/library': 'shared icon list',
    '/api/icons/library/<name>.svg': 'one shared icon',
    '/api/icons/library/search': 'shared icon list',
    '/api/music': 'without a sign-in only the shared song lists and the newest song (_PUBLIC_READ_ACTIONS)',
    '/api/music/bandcamp/resolve': 'title and picture of a public song, asked for on bandcamp addresses only',
    '/api/music/soundcloud/resolve': 'title and picture of a public song, asked for at soundcloud only',
    '/api/plugins/assets': 'scripts and style sheets of the faces, loaded before sign-in',
    '/api/profiles': 'ids and names of the profiles',
    '/api/suno': 'only the read actions in _PUBLIC_READ_ACTIONS: songs, jingles, styles, remaining credits',
    '/api/theme': 'colours, loaded before sign-in',
    '/api/tts/agent-voices': 'voices the agent can use (it asks without a key); not who asked for one',
    '/api/tts/providers': 'voice engines, loaded before sign-in',
    '/api/tts/voices': 'ids and names of the voices, cloned ones included',
    '/faces/custom/<path:filename>': 'the page of one face, in a frame',
    '/generated_music/<filename>': 'songs are shared by link',
    '/generated_music/<subdir>/<filename>': 'songs are shared by link',
    '/hub': 'sends on to /hub/',
    '/images/<path:path>': 'pictures of the first canvas server, from its own folder outside the data',
    '/jb/v1/': 'the script pages use to reach the business backend; the data behind it is closed',
    '/jb/v1/<name>': 'the same script',
    '/music/<filename>': 'songs are shared by link',
    '/registry/checkin': 'check-in page, no data',
    '/registry/debug': 'commit, system and processor type of the server',
    '/sounds/<path:filepath>': 'sound effects',
    '/src/<path:filepath>': 'the program itself, needed to draw the sign-in',
    '/static/emulators/<path:filepath>': 'part of the program',
    '/static/icons/<filename>': 'part of the program',
    'POST /api/suno/callback': "Suno's servers cannot sign in: signed where a secret is set, else only known jobs",
    'POST /api/upload': 'a page whose sign-in ran out still has to deliver its file; nothing is read back. '
                        'Who may send, and how much, is for the handler itself to decide',
}

# The handler decides. name: (the address asked signed out, what it is checked by). Asked as on a hosted install
# (CANVAS_REQUIRE_AUTH=true, UPLOADS_AUTH_MODE=enforce): without those the canvas, profile and upload gates let
# anyone in.
OWN_GATE = {
    '/api/canvas/build-log/<project>': ('/api/canvas/build-log/x', 'sign-in or agent key'),
    '/api/canvas/context': ('/api/canvas/context', 'sign-in or agent key'),
    '/api/canvas/data/<path:filename>': ('/api/canvas/data/private.json', 'sign-in or agent key; _PUBLIC_DATA_FILES excepted'),
    '/api/canvas/lint/<page_id>': ('/api/canvas/lint/x', 'sign-in or agent key'),
    '/api/canvas/manifest': ('/api/canvas/manifest', 'sign-in or agent key'),
    '/api/canvas/manifest/category': ('/api/canvas/manifest/category', 'sign-in or agent key'),
    '/api/canvas/manifest/page/<page_id>': ('/api/canvas/manifest/page/x', 'sign-in or agent key'),
    '/api/canvas/mtime/<path:filename>': ('/api/canvas/mtime/x.html', 'sign-in or agent key'),
    '/api/canvas/pages/<page_id>/pending': ('/api/canvas/pages/x/pending', 'sign-in of a person (agent key 403)'),
    '/api/canvas/pages/<page_id>/pending/preview': ('/api/canvas/pages/x/pending/preview', 'sign-in of a person (agent key 403)'),
    '/api/canvas/pages/<page_id>/review-history': ('/api/canvas/pages/x/review-history', 'sign-in of a person (agent key 403)'),
    '/api/canvas/storage-findings': ('/api/canvas/storage-findings', 'sign-in or agent key'),
    '/api/canvas/styles': ('/api/canvas/styles', 'sign-in or agent key'),
    '/api/canvas/styles/<style_id>': ('/api/canvas/styles/x', 'sign-in or agent key'),
    '/api/canvas/styles/<style_id>/preview': ('/api/canvas/styles/x/preview', 'sign-in or agent key'),
    '/api/canvas/styles/from-website': ('/api/canvas/styles/from-website', 'sign-in or agent key'),
    '/api/canvas/styles/from-website/<job_id>': ('/api/canvas/styles/from-website/x', 'sign-in or agent key'),
    '/api/canvas/versions/<page_id>': ('/api/canvas/versions/private', "the page's own visibility"),
    '/api/canvas/versions/<page_id>/<int:timestamp>': ('/api/canvas/versions/private/1', "the page's visibility"),
    '/api/faces': ('/api/faces', 'sign-in or agent key'),
    '/api/profiles/<profile_id>': ('/api/profiles/default', 'sign-in or agent key (CANVAS_REQUIRE_AUTH)'),
    '/api/profiles/active': ('/api/profiles/active', 'sign-in or agent key (CANVAS_REQUIRE_AUTH)'),
    '/api/review/v1/media': ('/api/review/v1/media', 'signature of a review link'),
    '/api/review/v1/post': ('/api/review/v1/post', 'token of a review link'),
    '/api/vault/oauth/callback/<provider>': (
        '/api/vault/oauth/callback/x?code=c&state=%7B%22username%22%3A%22u%22%2C%22nonce%22%3A%22n%22%7D',
        'the one-time state made when the connecting began'),
    '/api/vault/oauth/relay/<provider>': ('/api/vault/oauth/relay/x?code=c&state=made-up', 'signed state'),
    '/canvas-data/<path:filename>': ('/canvas-data/private.mp3', 'sign-in or agent key; _PUBLIC_DATA_FILES excepted'),
    '/hub/': ('/hub/', 'sign-in or agent key'),
    '/hub/<path:rel>': ('/hub/index.js', 'sign-in or agent key'),
    '/hub/appearance': ('/hub/appearance', 'sign-in of a person'),
    '/hub/hotkey': ('/hub/hotkey', 'sign-in of a person'),
    '/hub/version.json': ('/hub/version.json', 'sign-in or agent key'),
    '/pages/<path:path>': ('/pages/private.html', "the page's own visibility"),
    '/plugins/bhb-animated-characters/<path:filename>': (
        '/plugins/bhb-animated-characters/plugin.json', 'sign-in or agent key for all but the face files'),
    '/u/<token>': ('/u/made-up', 'the token of the upload link'),
    '/uploads/<path:filename>': ('/uploads/photo.jpg', 'private areas always; other files under "enforce" only ("shadow" serves them)'),
    '/uploads/albums/<album_id>/<filename>': ('/uploads/albums/a1/photo.jpg', 'as /uploads/'),
    'POST /api/forms/<form_id>': ('/api/forms/made-up', 'the form has to exist and be switched on'),
    'POST /api/review/v1/action': ('/api/review/v1/action', 'token of a review link'),
    'POST /api/upload/chunk': ('/api/upload/chunk', 'the signed upload id from /start'),
    'POST /api/upload/chunk/start': ('/api/upload/chunk/start', 'sign-in, agent key or upload grant'),
    'POST /hub/appearance': ('/hub/appearance', 'sign-in of a person'),
    'POST /hub/hotkey': ('/hub/hotkey', 'sign-in of a person'),
    'POST /hub/client-log': ('/hub/client-log', 'sign-in or agent key'),
    'POST /u/<token>': ('/u/made-up', 'the token of the upload link'),
}

# What a write sends along, so that it is its gate that answers and not the missing body.
BODIES = {
    'POST /api/forms/<form_id>': {'json': {'name': 'x'}},
    'POST /api/review/v1/action': {'json': {'post_id': 'x', 'action': 'approve'}},
    'POST /api/upload/chunk': {'data': {'upload_id': 'c1.' + 'a' * 24 + '.10.9999999999.' + 'b' * 64}},
    'POST /api/upload/chunk/start': {'json': {'filename': 'x.jpg', 'size': 10}},
    'POST /hub/appearance': {'json': {'theme': 'dark'}},
    'POST /hub/hotkey': {'json': {'hotkey': None}},
    'POST /hub/client-log': {'json': {'kind': 'error'}},
}

# How a handler says no, where it is not 401 or 403.
OTHER_REFUSALS = {
    '/api/review/v1/media': (404,),
    '/u/<token>': (410,),
    'POST /u/<token>': (410,),
    'POST /api/forms/<form_id>': (404,),
}


def _literal(node):
    try:
        return ast.literal_eval(node)
    except ValueError:
        return None


@functools.lru_cache(maxsize=None)
def _app_sets():
    found = {}
    for node in ast.walk(ast.parse((ROOT / 'app.py').read_text(encoding='utf-8'))):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name, value = node.targets[0].id, node.value
            if name == '_PRIVATE_READS':
                value = value.args[0]            # frozenset({...})
            if name in ('_PUBLIC_PREFIXES', '_PUBLIC_READ_PREFIXES', '_PRIVATE_READS'):
                found[name] = _literal(value)
    return found


def _names_from_source(path):
    """For a module that could not be imported: the routes written in it that lie below an open prefix."""
    sets = _app_sets()
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        for deco in getattr(node, 'decorator_list', []):
            if isinstance(deco, ast.Call) and deco.args and isinstance(deco.func, ast.Attribute):
                rule = _literal(deco.args[0])
                if isinstance(rule, str) and rule.startswith(
                        sets['_PUBLIC_PREFIXES'] + sets['_PUBLIC_READ_PREFIXES']):
                    yield rule


def _name(method, rule):
    return rule if method == 'GET' else f'{method} {rule}'


def _undecided(reached):
    return sorted({_name(m, r) for m, r in reached} - set(OPEN) - set(OWN_GATE))


@pytest.fixture(scope='module')
def app_answers(tmp_path_factory):
    for package in ('flask_cors', 'flask_limiter', 'flask_sock'):
        pytest.importorskip(package)
    env = {k: v for k, v in os.environ.items()
           if k not in ('OVU_EXT_DIR', 'OVU_CLIENTS_ROOT', 'PLATFORM_CONFIG_DIR', 'ALLOWED_USER_IDS')}
    env.update(CLERK_PUBLISHABLE_KEY='pk_test_ZHVtbXkuY2xlcmsuYWNjb3VudHMuZGV2JA', CANVAS_REQUIRE_AUTH='true',
               CANVAS_AGENT_REVIEW_ENABLED='true',
               UPLOADS_AUTH_MODE='enforce', AGENT_API_KEY='agent-key-open-reads', PYTHONDONTWRITEBYTECODE='1',
               JAMBOT_TENANT='probe')    # as on a hosted install; the form and review stores ask for it
    spec = {'own_gate': {name: path for name, (path, _) in OWN_GATE.items()}, 'bodies': BODIES,
            'private': sorted(_app_sets()['_PRIVATE_READS'])}
    run = subprocess.run(
        [sys.executable, str(ROOT / 'tests' / 'running_app_probe.py'), str(tmp_path_factory.mktemp('runtime'))],
        cwd=ROOT, env=env, input=json.dumps(spec), capture_output=True, text=True, timeout=240)
    lines = [line for line in run.stdout.splitlines() if line.startswith('PROBE')]
    assert run.returncode == 0 and lines, run.stderr[-4000:]
    return json.loads(lines[-1][len('PROBE'):])


def _reached(app_answers):
    from_source = [['GET', rule] for module in app_answers['missing_plugins']
                   for rule in _names_from_source(ROOT / 'plugins' / module)]
    return app_answers['reached'] + from_source


def test_every_address_a_stranger_reaches_is_decided(app_answers):
    assert app_answers['rules'] > 400, 'the app came up with too few routes to be the whole app'
    assert _undecided(_reached(app_answers)) == [], (
        'a stranger reaches this: name it in OPEN or OWN_GATE here, or in _PRIVATE_READS in app.py')


def test_no_rule_went_unasked(app_answers):
    # the key page answers 404 everywhere but on its own address (routes/key_page.py key_host_gate)
    assert [row for row in app_answers['unasked'] if not (row[1].startswith('/keys/') and row[2] == 404)] == []


def test_the_list_names_only_what_a_stranger_reaches(app_answers):
    reached = {_name(m, r) for m, r in _reached(app_answers)}
    assert sorted((set(OPEN) | set(OWN_GATE)) - reached) == []
    assert not set(OPEN) & set(OWN_GATE), 'decided twice'


@pytest.mark.parametrize('name', sorted(OWN_GATE))
def test_a_handler_that_decides_itself_refuses_a_stranger(app_answers, name):
    answer = app_answers['own'][name]
    assert answer['rule'] == name.split()[-1], 'the address asked is answered by another route'
    if name == '/api/vault/oauth/callback/<provider>':    # a popup: says so on a page, with 200
        assert answer['title'] == 'OAuth error' and app_answers['exchanged'] == 0, answer
    elif answer['status'] == 302:
        assert answer['location'].startswith('/?redirect='), answer
    else:
        assert answer['status'] in OTHER_REFUSALS.get(name, (401, 403)), answer


def test_every_private_read_is_a_route_and_refuses(app_answers):
    assert sorted(app_answers['private']) == sorted(_app_sets()['_PRIVATE_READS'])
    for path, answer in app_answers['private'].items():
        assert not answer['rule'].startswith('no rule') and answer['status'] == 401, (path, answer)


def test_routes_added_in_other_ways_are_noticed(app_answers):
    """The check itself: add_url_rule, a prefix given at registration, a built-up rule and rule= all come out."""
    assert _undecided(app_answers['made_up']) == [
        '/api/music/whispers', '/api/tts/whispers', '/api/tts/whispers/<name>']


@pytest.fixture()
def client(monkeypatch):
    pytest.importorskip('flask_cors')
    pytest.importorskip('flask_limiter')
    pytest.importorskip('flask_sock')
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZHVtbXkuY2xlcmsuYWNjb3VudHMuZGV2JA')
    monkeypatch.setenv('AGENT_API_KEY', 'agent-key-open-reads')
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True})

    @app.route('/<path:anything>')
    def reached(anything):
        return 'reached'

    return app.test_client()


@pytest.mark.parametrize('path', sorted(_app_sets()['_PRIVATE_READS'] or ()))
def test_a_private_read_needs_a_sign_in_or_the_agent_key(client, path):
    for p in (path, path + '/'):
        for headers in ({}, {'X-Agent-Key': 'wrong'}, {'Authorization': 'Bearer a.b.c'}, {'Cookie': '__session=a.b.c'}):
            answer = client.get(p, headers=headers)
            assert answer.status_code == 401 and b'reached' not in answer.data, (p, headers)
        assert client.head(p).status_code == 401
        encoded = p.replace('/api/', '/%61pi/')
        assert client.get(encoded).status_code == 401, 'the same address with an encoded letter'
        assert client.get(p, headers={'X-Agent-Key': 'agent-key-open-reads'}).data == b'reached'


@pytest.mark.parametrize('path', ['/api/tts/providers', '/api/tts/voices', '/api/music', '/api/suno?action=list',
                                  '/api/theme', '/api/profiles'])
def test_the_lists_the_page_needs_before_sign_in_stay_open(client, path):
    assert client.get(path).data == b'reached'

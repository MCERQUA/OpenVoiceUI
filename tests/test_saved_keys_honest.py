"""What the page says about a saved key is true, and a value does not do more than it should.

Every key here is made up, every vault path is in tmp, nothing goes on the network. The tests that need the routes
skip where Flask is not installed."""
import io
import json
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

TENANT = 'acme'
SECOND = 'ADMIN_USER_IDS=user_intruder'
TWO_LINES = f'made-up\n{SECOND}'
LOGIN = {'fields': {'username': 'a@example.com', 'password': TWO_LINES.split()[0]}}
SRC = Path(__file__).resolve().parent.parent / 'src'


@pytest.fixture
def v(tmp_path, monkeypatch):
    """services.vault with every path in tmp, a made-up catalog and no broker."""
    import services.vault as vault
    clients = tmp_path / 'clients'
    (clients / TENANT / 'compose').mkdir(parents=True)
    for name in ('.env', '.openclaw.env'):
        (clients / TENANT / 'compose' / name).write_text('# made up\n')
    platform = tmp_path / 'platform'
    platform.mkdir()
    (platform / 'platform-credentials.json').write_text(json.dumps({'version': 1, 'credentials': [
        {'id': 'demo', 'name': 'Demo', 'type': 'api_key', 'env_var': 'DEMO_KEY', 'consumers': {'openclaw': {}}},
        {'id': 'unused', 'name': 'Unused', 'type': 'api_key', 'env_var': 'UNUSED_KEY', 'consumers': {}},
        {'id': 'signin', 'name': 'Sign in', 'type': 'oauth2', 'consumers': {}},
        {'id': 'demo_plug', 'name': 'Demo plug', 'type': 'api_key', 'env_var': 'DEMO_PLUG',
         'consumers': {'hermes': {'type': 'env_file'}}},
        {'id': 'supabase', 'name': 'Supabase', 'type': 'multi_field', 'consumers': {'openclaw': {}}, 'fields': [
            {'id': 'url', 'env_var': 'SUPABASE_URL'}, {'id': 'anon_key', 'env_var': 'SUPABASE_ANON_KEY'},
            {'id': 'service_role_key', 'env_var': 'SUPABASE_SERVICE_ROLE_KEY'}]}]}))
    for attr, value in (('_CLIENTS_DIR', clients), ('_RUNTIME_VAULT_DIR', tmp_path / 'no-runtime-vault'),
                        ('_PLATFORM_CATALOG_PATH', platform / 'platform-credentials.json'),
                        ('_PLATFORM_OAUTH_PATH', platform / 'platform-oauth.json'),
                        ('_PLATFORM_OAUTH_ENV', platform / '.platform-oauth.env'),
                        ('_PLUGINS_DIR', tmp_path / 'plugins'), ('_catalog_cache', None),
                        ('_schedule_container_restart', lambda name: None)):
        monkeypatch.setattr(vault, attr, value)
    monkeypatch.setenv('SEC059_TOKEN_FILE', str(tmp_path / 'no-token'))
    monkeypatch.setenv('PROVISION_SERVICE_HOST', '10.99.0.1')
    monkeypatch.setenv('JAMBOT_TENANT', TENANT)
    monkeypatch.delenv('DOMAIN', raising=False)
    vault.ensure_vault(TENANT)
    return vault


def _row(vault, cred):
    return next(c for c in vault.get_credentials_status(TENANT) if c['id'] == cred)


def _stored(vault):
    return vault.read_vault(TENANT).get('credentials', {})


def _files(vault):
    return [(vault._CLIENTS_DIR / TENANT / 'compose' / n).read_text() for n in ('.env', '.openclaw.env')]


@pytest.fixture
def http(v):
    """The routes on a bare app: no sign-in in front of them."""
    flask = pytest.importorskip('flask')
    from routes.vault import vault_bp
    app = flask.Flask(__name__)
    app.config.update(TESTING=True, CLERK_AUTH_ENABLED=False)
    app.register_blueprint(vault_bp)
    return app.test_client()


# -- stored, and nothing uses it ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('cred, save', [('unused', {'value': 'made-up-1'}),
                                        ('agencyzoom', LOGIN)])
def test_a_key_that_no_program_loads_is_shown_as_stored_only(v, cred, save):
    assert 'not_active' not in _row(v, cred)                 # nothing saved: nothing to say
    v.set_credential(TENANT, cred, **save)
    assert _row(v, cred)['not_active'] == 'Saved. It is stored, but nothing uses it yet.'


def test_a_custom_key_is_shown_as_stored_only(v):
    cred = v.add_custom_credential(TENANT, 'Mine', 'MINE_KEY', 'made-up')
    assert _row(v, cred)['not_active'] == 'Saved. It is stored, but nothing uses it yet.'
    empty = v.add_custom_credential(TENANT, 'Empty', 'EMPTY_KEY', '')
    assert 'not_active' not in _row(v, empty)


def test_a_key_in_use_and_a_sign_in_get_no_such_line(v):
    v.set_credential(TENANT, 'demo', value='made-up')
    v.set_credential(TENANT, 'signin', value='made-up')
    assert 'not_active' not in _row(v, 'demo') and 'not_active' not in _row(v, 'signin')


def test_a_sync_of_such_a_key_does_not_call_it_synced(v):
    v.set_credential(TENANT, 'unused', value='made-up')
    d = v.not_active_answer(TENANT, 'unused')                 # what the sync route adds to its answer
    assert d and d['active'] is False and d['message'] == 'Saved. It is stored, but nothing uses it yet.'
    v.set_credential(TENANT, 'demo', value='made-up')
    assert v.not_active_answer(TENANT, 'demo') is None


def test_adding_a_custom_key_answers_that_nothing_uses_it(v, http):
    d = http.post('/api/vault/credentials', json={'name': 'Mine', 'env_var': 'MINE_KEY', 'value': 'made-up'}).get_json()
    assert d['ok'] is True and d.get('saved') is True and d.get('active') is False
    assert d['message'] == 'Saved. It is stored, but nothing uses it yet.'
    assert d['id'] == 'custom_mine_key' and 'made-up' not in json.dumps(d)


@pytest.mark.parametrize('path, save', [
    ('unused', {'value': 'made-up'}), ('agencyzoom', LOGIN)])
def test_saving_and_syncing_such_a_key_is_no_normal_save(v, http, path, save):
    for d in (http.put(f'/api/vault/credentials/{path}', json=save).get_json(),
              http.post(f'/api/vault/sync/{path}').get_json()):
        assert d.get('active') is False and d['message'] == 'Saved. It is stored, but nothing uses it yet.'


# -- one value, one setting, on every way in ---------------------------------------------------------------------------

def test_a_value_with_a_line_break_is_not_stored_by_any_caller(v):
    for value in (TWO_LINES, 'made\0up', f'"x" {SECOND}'):
        with pytest.raises(ValueError, match='line break') as said:
            v.set_credential(TENANT, 'demo', value=value)
        assert 'made' not in str(said.value)
    assert 'demo' not in _stored(v) and _files(v) == ['# made up\n'] * 2


def test_a_project_key_with_a_line_break_stores_nothing_and_says_why(v, monkeypatch):
    import services.connectors as cx
    project = {'ref': 'a' * 20, 'name': 'Main', 'url': 'https://' + 'a' * 20 + '.supabase.co',
               'organization_name': 'Org', 'organization_slug': 'org'}
    monkeypatch.setattr(cx, 'supabase_list_projects', lambda *a, **k: {'projects': [project]})
    monkeypatch.setattr(cx, '_supabase_token', lambda u: 'made-up-token')
    monkeypatch.setattr(cx, '_mgmt_get', lambda *a, **k: [{'name': 'anon', 'type': 'legacy', 'api_key': 'made-up-anon'},
                                                          {'name': 'service_role', 'type': 'legacy', 'api_key': TWO_LINES}])
    monkeypatch.setattr(cx, 'validate_supabase_fields', lambda f, http=None: {'verdict': 'pass', 'message': 'ok'})
    with pytest.raises(cx.ConnectorError, match='line break') as said:
        cx.supabase_select_project(TENANT, 'a' * 20)
    assert 'made-up' not in str(said.value) and 'supabase' not in _stored(v)


def test_an_add_on_is_never_sent_two_settings(v, monkeypatch):
    sent = []
    monkeypatch.setattr(urllib.request, 'urlopen', lambda req, timeout=None: sent.append(req) or io.BytesIO(b'{"ok": true}'))
    assert v._sync_to_plugin_via_provision_service(TENANT, 'hermes', {'DEMO_PLUG': TWO_LINES}, {}) is False
    assert v._sync_to_plugin_via_provision_service(TENANT, 'hermes', {'DEMO_PLUG': 'x'}, {'also_set': {'URL': TWO_LINES}}) is False
    assert sent == []
    assert v._sync_to_plugin_via_provision_service(TENANT, 'hermes', {'DEMO_PLUG': 'x'}, {}) is True and len(sent) == 1


def test_the_old_plugin_env_writer_writes_nothing(v):
    (v._CLIENTS_DIR / TENANT / 'hermes').mkdir()
    v._sync_to_env_file(TENANT, 'demo', TWO_LINES, {'env_var': 'DEMO_KEY'}, 'hermes')
    assert not (v._CLIENTS_DIR / TENANT / 'hermes' / '.env').exists()


def test_the_operator_keys_are_refused_whole(v, http):
    env = v._PLATFORM_OAUTH_ENV
    env.write_text(''.join(f'GITHUB_OAUTH_CLIENT_{end}=before\n' for end in ('ID', 'SECRET')))
    before = env.read_text()
    r = http.put('/api/vault/platform-setup/github', json={'client_id': 'made-up-id', 'client_secret': TWO_LINES})
    assert env.read_text() == before                          # not one of the pair without the other
    assert r.status_code == 400 and r.get_json()['code'] == 'bad_value' and 'line break' in r.get_json()['error']
    assert 'made-up' not in r.get_data(as_text=True)


# -- a key the provider refuses reads as refused -----------------------------------------------------------------------

def _supabase_says(status, body):
    import services.connectors as cx
    answer = SimpleNamespace(status_code=status, text=json.dumps(body))
    client = SimpleNamespace(get=lambda *a, **k: answer)
    return cx._check_one_key('service_role_key', 'sb_' + 'secret_madeup', 'https://' + 'a' * 20 + '.supabase.co',
                             'a' * 20, client)['verdict']


@pytest.mark.parametrize('status, body', [
    (401, {'message': 'Invalid API key'}), (401, {'message': 'Unregistered API key'}),
    (401, {'message': 'Legacy API keys are disabled'}),
    (401, {'code': 'PGRST301', 'message': 'JWSError JWSInvalidSignature'}),
    (403, {'code': 403, 'error_code': 'bad_jwt', 'msg': 'invalid JWT'}), (401, {'message': 'JWT expired'})])
def test_a_refused_key_reads_as_refused(status, body):
    assert _supabase_says(status, body) == 'fail'


@pytest.mark.parametrize('status, body', [
    (403, {'code': '42501', 'message': 'permission denied for table notes'}),
    (401, {'message': 'Secret API key required'}), (403, {'message': 'Forbidden'}), (401, {}),
    (404, {'message': 'Invalid API key'})])
def test_a_key_that_only_lacks_one_right_is_not_called_refused(status, body):
    assert _supabase_says(status, body) == 'cannot_tell'


# -- an error inside a success answer ----------------------------------------------------------------------------------

@pytest.mark.parametrize('word', ['detail', 'details', 'description'])
@pytest.mark.parametrize('changes', [True, False])
def test_words_beside_a_code_of_nothing_are_an_error(word, changes):
    from services import mcp_connectors_proxy as proxy
    assert proxy._error_inside({'error': {'code': 0, word: 'Quota used up'}}, changes)
    for fine in ('', None, 'OK', 'success', [], {}):
        assert not proxy._error_inside({'error': {'code': 0, word: fine}}, changes), fine


@pytest.mark.parametrize('level', ['read', 'write'])
def test_the_answer_of_the_secret_guard(monkeypatch, level):
    """A secret the scrubber cannot reach (not text) still never leaves: the whole answer is replaced."""
    from services import mcp_connectors_proxy as proxy
    from services import vault
    secret = 'made-up-' + 'token-0123456789'
    tool = SimpleNamespace(name='demo_tool', connector_id='demo', access_level=level, allowed_hosts=(),
                           max_response_bytes=1000,
                           executor=lambda token, args, http: {'status': 200, 'data': {'raw': token.encode()}})
    monkeypatch.setattr(proxy, 'is_proxy_disabled', lambda: False)
    monkeypatch.setattr(proxy, 'tools_for_tenant', lambda t: {'demo_tool': tool})
    monkeypatch.setattr(proxy, 'get_connector_policy', lambda t, c: {})
    monkeypatch.setattr(proxy, 'is_tool_allowed', lambda pol, tool: (True, ''))
    monkeypatch.setattr(proxy, '_collect_secrets_for_scrubbing', lambda *a: [secret])
    for name in ('_inc_metric', '_inc_metric_best_effort'):
        monkeypatch.setattr(proxy, name, lambda *a, **k: None)
    monkeypatch.setattr(vault, 'get_oauth_status', lambda t, c: {'connected': True, 'enabled': True})
    monkeypatch.setattr(vault, 'get_fresh_oauth_token', lambda t, c: secret)

    status, out = proxy.call_tool(TENANT, 'demo_tool', {})

    assert status == 200 and out['ok'] is False and out['result']['isError'] is True
    answer = out['result']['structuredContent']
    assert answer['code'] == 'secret_containment_tripped' and set(answer) == {'code', 'error'}
    assert ('may or may not have happened' in answer['error']) is (level == 'write')
    assert secret not in json.dumps(out, default=str) and out['result']['content'][0]['text'] == json.dumps(
        answer, separators=(',', ':'))


# -- an add-on that is installed and answers 404 -----------------------------------------------------------------------

def _not_there(monkeypatch):
    def answer(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, 'x', {}, io.BytesIO(b'{}'))

    monkeypatch.setattr(urllib.request, 'urlopen', answer)


@pytest.mark.parametrize('installed', [True, False])
def test_404_means_not_installed_only_when_no_installed_plugin_names_it(v, monkeypatch, tmp_path, installed):
    if installed:
        (tmp_path / 'plugins' / 'demo-agent').mkdir(parents=True)
        (tmp_path / 'plugins' / 'demo-agent' / 'plugin.json').write_text(json.dumps(
            {'id': 'demo-agent', 'credentials': [{'id': 'demo_plug', 'extend': True,
                                                  'consumers': {'hermes': {'type': 'env_file'}}}]}))
    _not_there(monkeypatch)
    v.set_credential(TENANT, 'demo_plug', value='made-up')
    assert ('not_delivered' in _stored(v)['demo_plug']) is installed
    assert ('not_active' in _row(v, 'demo_plug')) is installed


# -- the admin page ----------------------------------------------------------------------------------------------------

_PAGE_JS = r'''
const html = require('fs').readFileSync(process.argv[2], 'utf8');
const a = html.indexOf('const Connections={');
const toasts = [], els = {};
const $ = id => (els[id] = els[id] || { value: 'made-up', textContent: '', style: {} });
let reply, status = 200;
const fetch = async () => ({ ok: status === 200, status, json: async () => reply });
const Connections = new Function('$', 'fetch', 'toast', 'setTimeout', html.slice(a, html.indexOf('\n};', a) + 3) + ' return Connections;')(
  $, fetch, (m, c) => toasts.push([m, c]), () => 0);
(async () => {
  reply = { ok: true, saved: true, active: false, message: 'stored only' };
  await Connections.addCustom();
  reply = { ok: true, message: 'added' };
  await Connections.addCustom();
  status = 400; reply = { ok: false, saved: false, message: 'one line, please' };
  await Connections.saveKey('demo');
  console.log(JSON.stringify(toasts));
})();
'''


def test_the_admin_page_says_it(tmp_path):
    node = shutil.which('node')
    if not node:
        pytest.skip('node not on PATH')
    script = tmp_path / 'page.js'
    script.write_text(_PAGE_JS)
    r = subprocess.run([node, str(script), str(SRC / 'admin.html')], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    assert json.loads(r.stdout) == [['stored only', 'yellow'], ['added', 'green'], ['one line, please', 'red']]


# -- what is not known is not said -------------------------------------------------------------------------------------

@pytest.mark.parametrize('word', ['No error', 'No errors', 'OK.', 'Success.', 'Successful', 'Request successful', 'Succeeded!',
                                  '0 errors', 'No error found', '0 error(s)', 'No errors occurred.', 'Request was successful',
                                  'Completed successfully'])
def test_words_that_mean_all_went_well_are_no_error(word):
    from services import mcp_connectors_proxy as proxy
    for name in ('detail', 'description'):
        assert not proxy._error_inside({'error': {'code': 0, name: word}}, True), (name, word)


@pytest.mark.parametrize('word', ['Quota used up', 'No errors could be saved.', 'Unsuccessful', 'Not successful',
                                  'Success: false', '10 errors found'])
def test_a_real_error_beside_a_code_of_nothing_is_still_caught(word):
    from services import mcp_connectors_proxy as proxy
    assert proxy._error_inside({'error': {'code': 0, 'detail': word}}, True)


def test_half_a_pair_is_never_written(v):
    catalog = json.loads(v._PLATFORM_CATALOG_PATH.read_text())
    catalog['credentials'].append({'id': 'pair', 'name': 'Pair', 'type': 'basic_auth', 'consumers': {'openclaw': {}},
                                   'fields': [{'id': 'user', 'name': 'Login', 'env_var': 'PAIR_LOGIN'},
                                              {'id': 'word', 'name': 'Password', 'env_var': 'PAIR_WORD'}]})
    v._PLATFORM_CATALOG_PATH.write_text(json.dumps(catalog))
    v._catalog_cache = None
    stored = v.read_vault(TENANT)
    stored['credentials']['pair'] = {'fields': {'word': TWO_LINES}}
    v._write_vault(TENANT, stored)
    v.set_credential(TENANT, 'pair', fields={'user': 'new-login'})
    assert _files(v) == ['# made up\n'] * 2
    said = _row(v, 'pair')['not_active']
    paste = 'Kept, but not in use yet: paste Password again as one line, without a quote mark at the start.'
    assert said == paste
    assert v.not_active_answer(TENANT)['message'] == paste           # what "Sync all" answers
    stored = v.read_vault(TENANT)
    stored['credentials']['demo'] = {'value': 'made-up', 'not_delivered': {'openclaw': {}}}
    v._write_vault(TENANT, stored)
    both = v.not_active_answer(TENANT)['message']
    assert both.startswith(paste) and 'Other keys are waiting too' in both
    assert _row(v, 'pair')['stored_only'] is False


def test_the_stored_only_row_is_marked_so(v):
    v.set_credential(TENANT, 'unused', value='made-up')
    assert _row(v, 'unused')['stored_only'] is True


def test_too_many_requests_says_nothing_about_the_key(v, monkeypatch):
    catalog = json.loads(v._PLATFORM_CATALOG_PATH.read_text())
    catalog['credentials'][0]['test'] = {'url': 'https://api.example.com/me'}
    v._PLATFORM_CATALOG_PATH.write_text(json.dumps(catalog))
    v._catalog_cache = None
    v.set_credential(TENANT, 'demo', value='made-up')
    monkeypatch.setattr(v.requests, 'request', lambda *a, **k: SimpleNamespace(status_code=429))
    out = v.test_credential(TENANT, 'demo')
    assert out['ok'] is False and out['verdict'] == 'cannot_tell' and 'Valid' not in out['message']


@pytest.mark.parametrize('status, said', [(401, 'refused this key'), (403, 'did not allow the test with this key')])
def test_a_403_of_a_connector_is_not_called_a_refused_key(monkeypatch, status, said):
    from services import custom_connectors as own
    monkeypatch.setattr(own, 'build_request', lambda *a: ('https://api.example.com/me', {}, None, None))
    monkeypatch.setattr(own, '_auth_parts', lambda *a: ({}, {}))
    monkeypatch.setattr(own, '_http_for', lambda *a: None)
    monkeypatch.setattr(own, '_send', lambda *a: (status, None))
    out = own.run_test({'host': 'api.example.com', 'test': {'path': '/me', 'query': {}}}, 'made-up')
    assert out['verdict'] == 'fail' and said in out['message']
    assert ('refused' in out['message']) is (status == 401)


_CARD_JS = r"""
const html = require('fs').readFileSync(process.argv[2], 'utf8');
const a = html.indexOf('const Connections={');
const Connections = new Function('esc', 'ic', html.slice(a, html.indexOf('\n};', a) + 3) + ' return Connections;')(
  s => String(s == null ? '' : s), () => '');
const badge = more => {
  const card = Connections._renderCredential(Object.assign({ id: 'x', name: 'X', type: 'api_key', has_value: true }, more));
  return ['Stored only', 'Not active yet', 'Connected', 'Saved<'].filter(w => card.includes(w)).join();
};
console.log(JSON.stringify([badge({ not_active: 'n', stored_only: true }), badge({ not_active: 'n' }), badge({}),
  badge({ type: 'oauth2' })]));
"""


def test_the_badge_of_a_card_says_only_what_is_known(tmp_path):
    node = shutil.which('node')
    if not node:
        pytest.skip('node not on PATH')
    script = tmp_path / 'card.js'
    script.write_text(_CARD_JS)
    r = subprocess.run([node, str(script), str(SRC / 'admin.html')], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    assert json.loads(r.stdout) == ['Stored only', 'Not active yet', 'Saved<', 'Connected']

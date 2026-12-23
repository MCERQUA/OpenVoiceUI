"""A key the owner saves becomes one setting in the account's env files, never two.

The vault writes saved keys into compose/.env and compose/.openclaw.env. A line break in a key, or a quote mark that
closes early, would let the rest of it stand there as a setting of its own, for example who counts as an admin."""
import json

import pytest

TENANT, LOGIN = 'acme', 'user_owner1'
SECOND = 'ADMIN_USER_IDS=user_intruder'


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The real app with sign-in ON, the vault routes, and every vault path in tmp."""
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_' + 'test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('JAMBOT_TENANT', TENANT)
    monkeypatch.delenv('DOMAIN', raising=False)          # the vault then names the business from JAMBOT_TENANT
    import services.auth as auth
    import services.vault as vault
    monkeypatch.setattr(auth, '_ADMIN_USER_IDS', {LOGIN})
    clients = tmp_path / 'clients'
    (clients / TENANT / 'compose').mkdir(parents=True)
    for name in ('.env', '.openclaw.env'):
        (clients / TENANT / 'compose' / name).write_text('# made up\n')
    platform = tmp_path / 'platform'
    platform.mkdir()
    (platform / 'platform-credentials.json').write_text(json.dumps({'version': 1, 'credentials': [
        {'id': 'demo', 'name': 'Demo', 'type': 'api_key', 'env_var': 'DEMO_KEY', 'consumers': {'openvoiceui': {}, 'openclaw': {}}},
        {'id': 'demo_two', 'name': 'Demo two', 'type': 'multi_field', 'consumers': {'openvoiceui': {}},
         'fields': [{'id': 'user', 'env_var': 'DEMO_USER'}, {'id': 'word', 'env_var': 'DEMO_WORD'}]},
        {'id': 'demo_file', 'name': 'Demo file', 'type': 'api_key'},
        {'id': 'demo_box', 'name': 'Demo box', 'type': 'api_key', 'env_var': 'DEMO_BOX', 'consumers': {'elsewhere': {'type': 'off_box_file'}}}]}))
    for attr, value in (('_CLIENTS_DIR', clients), ('_RUNTIME_VAULT_DIR', tmp_path / 'no-runtime-vault'),
                        ('_PLATFORM_CATALOG_PATH', platform / 'platform-credentials.json'),
                        ('_PLATFORM_OAUTH_PATH', platform / 'platform-oauth.json'),
                        ('_PLATFORM_OAUTH_ENV', platform / '.platform-oauth.env'),
                        ('_PLUGINS_DIR', tmp_path / 'no-plugins'), ('_catalog_cache', None)):
        monkeypatch.setattr(vault, attr, value)
    vault.ensure_vault(TENANT)
    from app import create_app
    from routes.vault import vault_bp
    application, _ = create_app(config_override={'TESTING': True})
    if vault_bp.name not in application.blueprints:
        application.register_blueprint(vault_bp)

    def as_user(uid):
        monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if uid else None)
        monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: uid)

    as_user(None)
    application.as_user = as_user
    application.clients = clients
    return application


BREAKS = ['\n', '\r', '\r\n', '\x0b', '\x0c', '\x1c', '\x85', '\u2028', '\u2029']
# One line, yet two settings to docker compose: what follows a closing quote is the next one.
QUOTES = [f'"x" {SECOND}', f"'x' {SECOND}", f' \t"x"{SECOND}', f'"" {SECOND}', '"never closed', "'never closed", '"x\\"', f'"a\\" {SECOND} "',
          f'"it\'s" {SECOND}']
FINE = ['made=up #1', 'it"s fine\'s', '"one pair"', "'one pair'", '"it\'s"', '\'say "x"\'', 'a\\b', '{"json": "in one line"}', "x'", ' y ']


def _files(app):
    return [app.clients / TENANT / 'compose' / n for n in ('.env', '.openclaw.env')]


@pytest.mark.parametrize('value', FINE)
def test_an_ordinary_key_reaches_both_files(app, value):
    app.as_user(LOGIN)
    assert app.test_client().put('/api/vault/credentials/demo', json={'value': value}).status_code == 200
    for f in _files(app):
        assert f'DEMO_KEY={value.strip()}' in [line.replace(value, value.strip()) for line in f.read_text().split('\n')]


@pytest.mark.parametrize('value', [f'x{b}{SECOND}' for b in BREAKS] + ['x\n', 'a\0b'] + QUOTES)
def test_a_key_that_is_more_than_one_setting_is_refused_before_it_is_kept(app, value):
    import services.vault as vault
    app.as_user(LOGIN)
    client = app.test_client()
    r = client.put('/api/vault/credentials/demo', json={'value': value})
    assert r.status_code == 400 and r.get_json()['saved'] is False and 'line break' in r.get_json()['message']
    r = client.put('/api/vault/credentials/demo_two', json={'fields': {'user': 'a', 'word': value}})
    assert r.status_code == 400
    assert not {'demo', 'demo_two'} & set(vault.read_vault(TENANT).get('credentials', {}))
    assert all(f.read_text() == '# made up\n' for f in _files(app))
    assert client.put('/api/vault/credentials/demo_file', json={'value': value}).status_code == 200      # goes into no env file


@pytest.mark.parametrize('value', [f'x{b}{SECOND}' for b in BREAKS] + QUOTES)
def test_the_writer_itself_leaves_such_a_value_out_and_keeps_the_rest(tmp_path, value):
    """Keys stored before this rule existed reach it too, through a sync."""
    from services.vault import _update_env_file
    env = tmp_path / '.env'
    env.write_text('A=1\n')
    assert _update_env_file(env, {'A': value, f'C\n{SECOND}': '4', 'E=5': '6', f'export {SECOND}': 'x'}) is None
    assert env.read_text() == 'A=1\n'
    assert _update_env_file(env, {'A': value, 'G': '7'}) is True
    assert env.read_text().split() == ['A=1', 'G=7']


@pytest.mark.parametrize('b', [b for b in BREAKS if '\n' not in b])
def test_saving_another_key_does_not_split_a_line_that_was_one(tmp_path, b):
    """Compose reads such a line as one setting. It must stay one when the file is written again."""
    from services.vault import _update_env_file
    env = tmp_path / '.env'
    env.write_bytes(f'# note\n\nOLD=x{b}{SECOND}\nA=1\n'.encode())
    assert _update_env_file(env, {'A': '2'}) is True
    assert env.read_bytes() == f'# note\n\nOLD=x{b}{SECOND}\nA=2\n'.encode()
    assert _update_env_file(env, {'OLD': 'y'}) is True
    assert env.read_bytes() == b'# note\n\nOLD=y\nA=2\n'


@pytest.mark.parametrize('before, after', [(b'A=1\r\nB=2\r\n', b'A=9\nB=2\n'), (b'A=1', b'A=9\n'), (b'', b'A=9\n'), (b'A=1\n\n', b'A=9\n')])
def test_ordinary_files_are_written_as_before(tmp_path, before, after):
    from services.vault import _update_env_file
    env = tmp_path / '.env'
    env.write_bytes(before)
    assert _update_env_file(env, {'A': '9'}) is True and env.read_bytes() == after


def test_the_log_names_the_setting_that_was_left_out_and_never_its_value(tmp_path, caplog):
    from services.vault import _update_env_file
    _update_env_file(tmp_path / '.env', {'DEMO_KEY': f'secret\n{SECOND}', f'X\n{SECOND}': '1'})
    text = '\n'.join(r.getMessage() for r in caplog.records)
    assert 'DEMO_KEY' in text and 'secret' not in text and 'user_intruder' not in text


# -- a key that is stored but does not arrive is never called a normal save -------------------------------------------

@pytest.fixture
def cut_off(app, monkeypatch, tmp_path):
    """The owner signed in, the compose folder not there, the host broker a list of what it was asked."""
    import services.host_broker as hb
    import services.vault as vault
    asked = []
    restarts = []
    token = tmp_path / 'broker-token'
    monkeypatch.setenv('SEC059_TOKEN_FILE', str(token))
    monkeypatch.setenv('PROVISION_SERVICE_HOST', '10.99.0.1')
    monkeypatch.setattr(vault, '_schedule_container_restart', restarts.append)

    class Broker:
        status, body = 200, {'ok': True}

        def post(self, url, json=None, headers=None, timeout=None):
            asked.append((url, json))
            return type('R', (), {'status_code': self.status, 'text': '', 'json': lambda _: self.body})()

    broker = Broker()
    monkeypatch.setattr(hb.requests, 'post', broker.post)
    compose = app.clients / TENANT / 'compose'
    compose.rename(compose.with_name('compose.aside'))
    app.as_user(LOGIN)

    def put(cred='demo', value='made-up-key-1234'):
        r = app.test_client().put(f'/api/vault/credentials/{cred}', json={'value': value})
        assert r.status_code == 200
        return r.get_json()

    return type('C', (), {'put': staticmethod(put), 'asked': asked, 'restarts': restarts, 'token': token,
                          'broker': broker, 'back': staticmethod(lambda: compose.with_name('compose.aside').rename(compose)),
                          'entry': staticmethod(lambda c='demo': vault.read_vault(TENANT)['credentials'][c])})


def _row(app, cred='demo'):
    rows = app.test_client().get('/api/vault/credentials').get_json()['groups']
    return next(c for g in rows for c in g['credentials'] if c['id'] == cred)


def test_a_key_that_cannot_arrive_is_answered_as_not_active(app, cut_off, monkeypatch):
    from services.vault import NOT_ACTIVE
    monkeypatch.setenv('VAULT_USERNAME', TENANT)
    d = cut_off.put()
    assert d['ok'] is True and d['saved'] is True and d['active'] is False and d['told_host'] is False
    assert d['message'] == NOT_ACTIVE and d['restarting'] == [] and d['eta_seconds'] == 0
    assert d['not_delivered'] == ['openclaw', 'openvoiceui'] and cut_off.restarts == []
    assert 'restart' not in d['message'].lower() and 'connect' not in d['message'].lower()
    assert cut_off.asked == []                       # no broker token: not a brokered install, nothing is sent
    entry = cut_off.entry()
    assert set(entry['not_delivered']) == {'openclaw', 'openvoiceui'} and all(entry['not_delivered'].values())
    assert 'made-up' not in json.dumps(entry['not_delivered'])
    assert _row(app)['not_active'] == NOT_ACTIVE     # still said after a reload
    from routes.services import _credential_status  # the voice keys page reads this one
    with app.test_request_context():
        assert _credential_status()['demo']['not_active'] == NOT_ACTIVE


def test_it_stays_until_a_save_arrives_and_keeps_its_first_time(app, cut_off):
    cut_off.put()
    first = cut_off.entry()['not_delivered']
    cut_off.put(value='made-up-key-5678')
    assert cut_off.entry()['not_delivered'] == first
    cut_off.back()
    d = cut_off.put(value='made-up-key-5678')
    assert 'active' not in d and d['restarting'] == [f'openclaw-{TENANT}', f'openvoiceui-{TENANT}']
    assert 'not_delivered' not in cut_off.entry() and 'not_active' not in _row(app)


def test_a_file_that_already_says_the_same_counts_as_arrived(app, cut_off):
    cut_off.put()
    cut_off.back()
    for f in _files(app):
        f.write_text('DEMO_KEY=made-up-key-1234\n')
    d = cut_off.put()
    assert 'active' not in d and d['restarting'] == [] and 'not_delivered' not in cut_off.entry()


def test_the_host_is_told_the_id_and_the_consumers_only(app, cut_off):
    from services.vault import NOT_ACTIVE_TOLD
    cut_off.token.write_text('t' * 64)
    d = cut_off.put()
    assert d['told_host'] is True and d['message'] == NOT_ACTIVE_TOLD
    assert cut_off.asked == [(f'http://10.99.0.1:5200/key-not-active/{TENANT}',
                              {'id': 'demo', 'consumers': ['openclaw', 'openvoiceui']})]
    assert _row(app)['not_active'] == NOT_ACTIVE_TOLD
    cut_off.back()
    cut_off.put()
    assert 'host_told' not in cut_off.entry() and len(cut_off.asked) == 1


@pytest.mark.parametrize('status, body', [(400, {'error': 'Expected /provision/...'}), (404, {'error': 'Not found'}),
                                          (502, {'ok': False, 'error': 'mesh-send failed'}), (200, {}), (200, ['other'])])
def test_a_host_that_does_not_take_it_is_never_claimed_as_told(app, cut_off, status, body):
    from services.vault import NOT_ACTIVE
    cut_off.token.write_text('t' * 64)
    cut_off.broker.status, cut_off.broker.body = status, body
    d = cut_off.put()
    assert d['told_host'] is False and d['message'] == NOT_ACTIVE and _row(app)['not_active'] == NOT_ACTIVE


@pytest.mark.parametrize('cred', ['demo_file', 'demo_box'])
def test_a_key_that_needs_no_env_file_gets_no_such_message(app, cut_off, cred):
    cut_off.token.write_text('t' * 64)
    d = cut_off.put(cred)
    assert 'active' not in d and 'no container restart needed' in d['message'] and cut_off.asked == []
    assert 'not_delivered' not in cut_off.entry(cred) and 'not_active' not in _row(app, cred)


def test_a_stored_value_the_writer_refuses_or_a_write_that_breaks_is_not_delivered(app, monkeypatch):
    import services.vault as vault
    vault_data = vault.read_vault(TENANT)
    vault_data['credentials']['demo_two'] = {'fields': {'user': 'a', 'word': f'x\n{SECOND}'}}
    vault._write_vault(TENANT, vault_data)
    vault.sync_credential(TENANT, 'demo_two')          # the other field still reaches the file
    assert 'DEMO_USER=a' in _files(app)[0].read_text()
    assert set(vault.read_vault(TENANT)['credentials']['demo_two']['not_delivered']) == {'openvoiceui'}

    def broken(path, updates):
        raise PermissionError('no')

    monkeypatch.setattr(vault, '_update_env_file', broken)
    monkeypatch.setattr(vault, '_schedule_container_restart', lambda name: None)
    vault.set_credential(TENANT, 'demo', value='made-up-key')
    assert set(vault.read_vault(TENANT)['credentials']['demo']['not_delivered']) == {'openclaw', 'openvoiceui'}


def test_the_writer_tells_written_same_and_not_delivered_apart(tmp_path):
    from services.vault import _update_env_file
    env = tmp_path / '.env'
    assert _update_env_file(env, {'A': '1'}) is True
    assert _update_env_file(env, {'A': '1'}) is False
    assert _update_env_file(tmp_path / 'gone' / '.env', {'A': '1'}) is None
    (tmp_path / 'folder').mkdir()
    assert _update_env_file(tmp_path / 'folder', {'A': '1'}) is None
    (tmp_path / 'link').symlink_to(env)
    assert _update_env_file(tmp_path / 'link', {'A': '2'}) is None and env.read_text() == 'A=1\n'

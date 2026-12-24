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
        {'id': 'demo_plug', 'name': 'Demo plug', 'type': 'api_key', 'env_var': 'DEMO_PLUG', 'consumers': {'hermes': {'type': 'env_file'}}},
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


def test_a_key_that_needs_no_env_file_gets_no_such_message(app, cut_off):
    cred = 'demo_box'                    # one that nothing loads at all: test_saved_keys_honest.py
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


def _creds():
    import services.vault as vault
    return vault.read_vault(TENANT)['credentials']


def test_the_mark_holds_names_and_their_fields_never_values(app, cut_off):
    cut_off.put()
    r = app.test_client().put('/api/vault/credentials/demo_two', json={'fields': {'user': 'made-up-u', 'word': 'made-up-w'}})
    assert r.status_code == 200
    assert _creds()['demo']['not_delivered']['openclaw']['names'] == {'DEMO_KEY': ''}
    mark = _creds()['demo_two']['not_delivered']
    assert mark['openvoiceui']['names'] == {'DEMO_USER': 'user', 'DEMO_WORD': 'word'} and 'made-up' not in json.dumps(mark)


def test_told_is_about_this_save_only(app, cut_off):
    from services.vault import NOT_ACTIVE
    cut_off.token.write_text('t' * 64)
    assert cut_off.put()['told_host'] is True
    cut_off.broker.status = 502
    d = cut_off.put(value='made-up-key-5678')
    assert d['told_host'] is False and d['message'] == NOT_ACTIVE and 'host_told' not in cut_off.entry()


def test_a_key_saved_while_the_host_is_asked_is_not_lost(app, cut_off, monkeypatch):
    import threading
    import services.host_broker as hb
    import services.vault as vault
    cut_off.token.write_text('t' * 64)
    asking, answer = threading.Event(), threading.Event()

    def slow_once(tenant, cred_id, consumers):
        if cred_id == 'demo':
            asking.set()
            assert answer.wait(20)
        return True

    monkeypatch.setattr(hb, 'report_key_not_active', slow_once)
    first = threading.Thread(target=vault.set_credential, args=(TENANT, 'demo'), kwargs={'value': 'made-up-1'})
    second = threading.Thread(target=vault.set_credential, args=(TENANT, 'demo_two'), kwargs={'fields': {'user': 'u', 'word': 'w'}})
    first.start()
    assert asking.wait(20)
    second.start()
    second.join(10)
    waited_for_the_host = second.is_alive()
    answer.set()
    first.join(20)
    second.join(20)
    assert not waited_for_the_host, 'the vault lock was held while the host was asked'
    assert _creds()['demo']['host_told'] is True
    assert _creds()['demo_two']['fields'] == {'user': 'u', 'word': 'w'} and _creds()['demo_two']['not_delivered']


def test_an_answer_about_an_older_save_marks_nothing_as_told(app, cut_off, monkeypatch):
    import services.host_broker as hb
    import services.vault as vault
    seen = []

    def saved_again_meanwhile(tenant, cred_id, consumers):
        seen.append(cred_id)
        if len(seen) == 1:
            monkeypatch.setattr(hb, 'report_key_not_active', lambda *a: False)
            vault.set_credential(TENANT, 'demo', value='made-up-2')
        return True

    monkeypatch.setattr(hb, 'report_key_not_active', saved_again_meanwhile)
    vault.set_credential(TENANT, 'demo', value='made-up-1')
    assert _creds()['demo']['value'] == 'made-up-2' and 'host_told' not in _creds()['demo']


def test_two_writers_at_the_same_time_both_keep_their_key(app, monkeypatch):
    import threading
    import time
    import services.vault as vault
    real = vault._read_json

    def slow(path):
        data = real(path)
        time.sleep(0.2)
        return data

    monkeypatch.setattr(vault, '_read_json', slow)
    monkeypatch.setattr(vault, '_schedule_container_restart', lambda name: None)
    writers = [threading.Thread(target=vault.add_custom_credential, args=(TENANT, n, n, 'made-up')) for n in ('ONE', 'TWO')]
    writers += [threading.Thread(target=vault.set_credential, args=(TENANT, 'demo_file'), kwargs={'value': 'made-up'})]
    for t in writers:
        t.start()
    for t in writers:
        t.join(30)
    assert {'custom_one', 'custom_two', 'demo_file'} <= set(_creds())


def test_a_writer_waits_for_the_lock_another_process_holds(app):
    import fcntl
    import os
    import threading
    import services.vault as vault
    fd = os.open(str(vault._vault_dir(TENANT)), os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    t = threading.Thread(target=vault.add_custom_credential, args=(TENANT, 'n', 'WAITS', 'made-up'))
    t.start()
    t.join(0.5)
    blocked = t.is_alive()
    os.close(fd)
    t.join(20)
    assert blocked and 'custom_waits' in _creds()


def test_every_write_of_the_vault_is_under_the_lock():
    import ast
    import inspect
    import services.vault as vault
    loose = []

    def walk(node, locked):
        if isinstance(node, ast.With):
            locked = locked or any(getattr(getattr(i.context_expr, 'func', None), 'id', '') == '_vault_lock' for i in node.items)
        if isinstance(node, ast.Call) and getattr(node.func, 'id', '') == '_write_vault' and not locked:
            loose.append(node.lineno)
        for child in ast.iter_child_nodes(node):
            walk(child, locked)

    walk(ast.parse(inspect.getsource(vault)), False)
    assert loose == []


def test_the_host_takes_the_mark_off_only_for_the_same_save_and_keeps_the_mode(app, cut_off):
    import services.vault as vault
    cut_off.put()
    path = vault._vault_creds_path(TENANT)
    path.chmod(0o640)
    saved = cut_off.entry()['updated']
    assert vault.mark_delivered(TENANT, 'demo', ['openclaw'], 'an older save') is None
    assert set(cut_off.entry()['not_delivered']) == {'openclaw', 'openvoiceui'}
    assert vault.mark_delivered(TENANT, 'demo', ['openclaw'], saved) == ['openvoiceui']
    assert vault.mark_delivered(TENANT, 'demo', ['openvoiceui'], saved) == []
    assert 'not_delivered' not in cut_off.entry() and path.stat().st_mode & 0o777 == 0o640


def test_a_key_that_arrived_in_part_says_both_in_one_sentence(app, cut_off):
    cut_off.back()
    env = _files(app)[0]
    env.rename(env.with_name('.env.aside'))
    env.mkdir()                                   # the app's file cannot be written, the agent's can
    d = cut_off.put()
    assert d['active'] is False and d['not_delivered'] == ['openvoiceui']
    assert d['restarting'] == [f'openclaw-{TENANT}'] and d['eta_seconds'] == 15
    assert d['message'] == ('Saved. Your agent restarts in about 15 seconds; it is not active yet for the app, '
                            'so please ask whoever looks after your account to switch it on.')
    cut_off.token.write_text('t' * 64)
    d = cut_off.put(value='made-up-key-5678')
    assert d['message'].endswith('it is not active yet for the app, and we have been told and will switch it on.')


@pytest.mark.parametrize('path', ['/api/vault/sync', '/api/vault/sync/demo'])
def test_sync_does_not_claim_a_key_it_could_not_deliver(app, cut_off, path):
    from services.vault import NOT_ACTIVE
    cut_off.put()
    d = app.test_client().post(path).get_json()
    assert d['active'] is False and d['message'] == NOT_ACTIVE and d['not_delivered'] == ['openclaw', 'openvoiceui']
    cut_off.back()
    d = app.test_client().post(path).get_json()
    assert 'active' not in d and 'synced' in d['message']


@pytest.mark.parametrize('pushed, active', [(True, True), (None, True), (False, False)])
def test_a_plugin_push_that_failed_is_not_a_normal_save(app, cut_off, monkeypatch, pushed, active):
    import services.vault as vault
    monkeypatch.setattr(vault, '_sync_to_plugin_via_provision_service', lambda *a: pushed)
    d = cut_off.put('demo_plug')
    assert ('active' not in d) is active
    if not active:
        assert d['not_delivered'] == ['hermes'] and d['message'] == vault.NOT_ACTIVE
        assert _creds()['demo_plug']['not_delivered']['hermes']['names'] == {'DEMO_PLUG': ''}

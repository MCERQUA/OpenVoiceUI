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
        {'id': 'demo_file', 'name': 'Demo file', 'type': 'api_key'}]}))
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
    assert _update_env_file(env, {'A': value, f'C\n{SECOND}': '4', 'E=5': '6', f'export {SECOND}': 'x'}) is False
    assert env.read_text() == 'A=1\n'
    assert _update_env_file(env, {'A': value, 'G': '7'}) is True
    assert env.read_text().split() == ['A=1', 'G=7']

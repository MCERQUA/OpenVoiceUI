"""
Removing a login or key the owner saved: DELETE /api/vault/credentials/<id>.

The value has to leave the vault and every place it was written for use, what the server had there comes back, and
nothing the owner did not save can be taken away through this route. Every value here is made up; every path is under
tmp_path.
"""
import json
import os

import pytest
from flask import Flask

import services.vault as vault
from routes.vault import vault_bp

TENANT = 'pilot'
MINE = 'made-up-owner-value'
SERVER = 'made-up-server-value'


def _key(cred_id, name, env, consumers=('openclaw', 'openvoiceui'), **more):
    return {'id': cred_id, 'name': name, 'type': 'api_key', 'group': 'Services', 'env_var': env,
            'consumers': {c: {} for c in consumers}, **more}


CATALOG = [
    _key('demo', 'Demo', 'DEMO_RM_KEY'),
    _key('included', 'Included', 'DEMO_RM_INCLUDED', platform_default=True),
    _key('twin', 'Twin', 'DEMO_RM_KEY'),
    _key('addon', 'Addon', 'DEMO_RM_ADDON', consumers=('openclaw',)),
    {'id': 'pair', 'name': 'Pair', 'type': 'multi_field', 'group': 'Services', 'consumers': {'openclaw': {}},
     'fields': [{'id': 'user', 'name': 'Email', 'env_var': 'DEMO_RM_USER', 'secret': False},
                {'id': 'word', 'name': 'Password', 'env_var': 'DEMO_RM_WORD'}]},
    {'id': 'signin', 'name': 'Sign-in', 'type': 'oauth2', 'group': 'Services', 'consumers': {}},
]
CATALOG[3]['consumers']['helper'] = {'type': 'env_file'}
NAMES = ('DEMO_RM_KEY', 'DEMO_RM_INCLUDED', 'DEMO_RM_ADDON', 'DEMO_RM_USER', 'DEMO_RM_WORD')


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.monkeypatch, self.restarts = tmp_path, monkeypatch, []
        platform = tmp_path / 'platform'
        platform.mkdir()
        catalog = platform / 'platform-credentials.json'
        catalog.write_text(json.dumps({'version': 1, 'credentials': CATALOG}))
        for name, value in (('_CLIENTS_DIR', tmp_path / 'clients'), ('_RUNTIME_VAULT_DIR', tmp_path / 'no-runtime-vault'),
                            ('_PLATFORM_CATALOG_PATH', catalog), ('_PLUGINS_DIR', tmp_path / 'no-plugins'),
                            ('_catalog_cache', None)):
            monkeypatch.setattr(vault, name, value)
        monkeypatch.setattr(vault, '_schedule_container_restart', self.restarts.append)
        monkeypatch.setattr(vault.host_broker, 'report_key_not_active', lambda *a: False)
        monkeypatch.setattr('services.vault_crypto.DEFAULT_KEK_PATH', str(tmp_path / 'absent'))
        monkeypatch.setenv('VAULT_USERNAME', TENANT)
        for name in ('DOMAIN', 'VAULT_KEK_PATH', 'JAMBOT_TENANT') + NAMES:
            monkeypatch.delenv(name, raising=False)
        self.compose = tmp_path / 'clients' / TENANT / 'compose'
        self.compose.mkdir(parents=True)
        self.env_files = {'openclaw': self.compose / '.openclaw.env', 'openvoiceui': self.compose / '.env'}
        for path in self.env_files.values():
            path.write_text('# account settings\nOTHER=kept\n')
        app = Flask(__name__)
        app.config['CLERK_AUTH_ENABLED'] = False
        app.register_blueprint(vault_bp)
        self.client = app.test_client()

    def server_has(self, name, value=SERVER):
        for path in self.env_files.values():
            path.write_text(path.read_text() + f'{name}={value}\n')

    def save(self, cred='demo', **body):
        r = self.client.put(f'/api/vault/credentials/{cred}', json=body or {'value': MINE})
        assert r.status_code == 200 and r.get_json()['ok'], r.get_json()
        self.restarts.clear()

    def remove(self, cred='demo', **kw):
        r = self.client.delete(f'/api/vault/credentials/{cred}', **kw)
        return r.status_code, r.get_json()

    def stored(self):
        return vault.read_vault(TENANT)['credentials']

    def texts(self):
        return {c: p.read_text() for c, p in self.env_files.items()}

    def files_holding(self, value):
        return sorted(str(p.relative_to(self.tmp)) for p in self.tmp.rglob('*')
                      if p.is_file() and value in p.read_text(errors='replace'))


@pytest.fixture()
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_the_value_leaves_the_vault_and_every_place_it_was_written(world):
    world.save()
    world.monkeypatch.setenv('DEMO_RM_KEY', MINE)        # the app restarted since the save and read its env file
    status, d = world.remove()
    assert status == 200 and d['ok'] and d['removed'], d
    assert 'demo' not in world.stored(), 'the vault'
    assert MINE not in vault._vault_creds_path(TENANT).read_text(), 'anywhere else in the vault file'
    assert 'DEMO_RM_KEY' not in world.env_files['openclaw'].read_text(), "the agent's env file"
    assert 'DEMO_RM_KEY' not in world.env_files['openvoiceui'].read_text(), "the app's env file"
    assert 'DEMO_RM_KEY' not in os.environ, 'the environment of the running app'
    assert world.files_holding(MINE) == [], 'any file at all, temporary and backup files too'
    assert all('OTHER=kept' in t and '# account settings' in t for t in world.texts().values())
    # restarted the way a save restarts, and the answer says the running programs have it until then
    assert sorted(world.restarts) == ['openclaw-pilot', 'openvoiceui-pilot'] == d['restarting']
    assert d['message'] == ('Removed. The app and your agent still have the old value until they restart, '
                            'in about 15 seconds.')
    row = next(r for r in vault.owner_logins(TENANT) if r['id'] == 'demo')
    assert row['saved'] is False and row['removable'] is False


def test_a_login_of_two_fields_leaves_with_both(world):
    world.save('pair', fields={'user': 'owner@example.org', 'word': MINE})
    world.save('pair', fields={'word': MINE + '-2'})
    status, d = world.remove('pair')
    assert status == 200 and d['removed'], d
    assert 'pair' not in world.stored() and 'DEMO_RM' not in ''.join(world.texts().values())
    assert world.files_holding(MINE) == [] and world.files_holding('owner@example.org') == []
    assert d['message'] == ('Removed. Your agent still has the old value until it restarts, in about 15 seconds.')


def test_what_the_server_had_there_comes_back_after_any_number_of_saves(world):
    world.server_has('DEMO_RM_INCLUDED')
    world.monkeypatch.setenv('DEMO_RM_INCLUDED', MINE + '-2')
    world.save('included')
    world.save('included', value=MINE + '-2')
    status, d = world.remove('included')
    assert status == 200 and d['removed'], d
    assert all(f'DEMO_RM_INCLUDED={SERVER}' in t for t in world.texts().values())
    assert os.environ['DEMO_RM_INCLUDED'] == SERVER and world.files_holding(MINE) == []


@pytest.mark.parametrize('cred', ['demo', 'included', 'pair', 'addon'])
def test_what_the_owner_did_not_save_cannot_be_removed(world, cred):
    for name in NAMES:
        world.server_has(name)
        world.monkeypatch.setenv(name, SERVER)
    before = world.texts()
    for kw in ({}, {'json': {'force': True, 'source': 'user', 'value': SERVER, 'fields': {'word': SERVER}}},
               {'query_string': {'force': '1', 'source': 'user'}}):
        status, d = world.remove(cred, **kw)
        assert status == 404 and d['removed'] is False and 'nothing to remove' in d['message'], (status, d)
    assert world.texts() == before and world.restarts == [] and all(os.environ[n] == SERVER for n in NAMES)


def test_a_platform_key_stays_whatever_the_request_looks_like(world):
    for name in NAMES:
        world.server_has(name)
    vault.set_credential(TENANT, 'included', value=SERVER, source='platform')
    world.restarts.clear()
    before, entry = world.texts(), world.stored()['included']
    status, d = world.remove('included')
    assert status == 404 and 'nothing to remove' in d['message'] and world.stored()['included'] == entry
    # other spellings, a path, the model choice, a made-up name
    for cred in ('INCLUDED', 'included%20', 'included.', '..%2Fincluded', '_model_selection', 'DEMO_RM_INCLUDED'):
        r = world.client.delete(f'/api/vault/credentials/{cred}')
        assert r.status_code in (400, 404, 405, 308) and not (r.get_json(silent=True) or {}).get('ok'), cred
    # a key of the owner's own, named after the platform's setting, takes only itself
    made = world.client.post('/api/vault/credentials', json={'name': 'x', 'env_var': 'DEMO_RM_INCLUDED', 'value': SERVER})
    status, d = world.remove(made.get_json()['id'])
    assert status == 200 and d['removed'], d
    assert world.texts() == before and world.restarts == []
    # the owner's own value over a platform entry: removing gives the platform's entry back
    world.save('included')
    status, d = world.remove('included')
    assert status == 200 and d['removed'], d
    assert world.stored()['included']['source'] == 'platform' and world.stored()['included']['value'] == SERVER
    assert world.texts() == before and world.files_holding(MINE) == []
    assert world.remove('included')[0] == 404


def test_a_line_the_server_wrote_over_later_is_left(world):
    world.save()
    path = world.env_files['openclaw']
    path.write_text(path.read_text().replace(MINE, SERVER))
    status, d = world.remove()
    assert status == 200 and d['removed'], d
    assert f'DEMO_RM_KEY={SERVER}' in path.read_text() and world.restarts == ['openvoiceui-pilot']


def test_a_sign_in_keeps_its_own_disconnect(world):
    token = vault._vault_oauth_path(TENANT, 'signin')
    token.parent.mkdir(parents=True)
    token.write_text('{"access_token": "made-up"}')
    status, d = world.remove('signin')
    assert status == 400 and d['removed'] is False and 'Use Disconnect' in d['message'], d
    assert token.read_text() == '{"access_token": "made-up"}'


def test_an_id_nobody_knows(world):
    status, d = world.remove('nothing-by-this-name')
    assert status == 404 and 'no login or key with that name' in d['message'], d


def test_another_account_on_the_same_disk_is_not_touched(world):
    other = world.tmp / 'clients' / 'other' / 'compose'
    other.mkdir(parents=True)
    (other / '.openclaw.env').write_text(f'DEMO_RM_KEY={MINE}\n')
    vault.set_credential('other', 'demo', value=MINE)
    theirs = vault._vault_creds_path('other').read_text(), (other / '.openclaw.env').read_text()
    world.save()
    status, d = world.remove(query_string={'username': 'other', 'tenant': 'other'}, json={'username': 'other'})
    assert status == 200 and d['removed'] and 'demo' not in world.stored(), d
    assert (vault._vault_creds_path('other').read_text(), (other / '.openclaw.env').read_text()) == theirs


def test_only_the_signed_in_owner_can_remove(world, monkeypatch):
    world.save()
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_placeholder')
    import services.auth as auth
    who = {'id': None}
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: who['id'])
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda token: who['id'])
    monkeypatch.setattr(auth, 'is_platform_admin', lambda user: user == 'owner')
    monkeypatch.setattr(auth, 'ADMIN_USER_IDS', {'owner'}, raising=False)
    monkeypatch.setattr(auth, '_ADMIN_USER_IDS', {'owner'}, raising=False)
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True})
    if 'vault' not in app.blueprints:
        app.register_blueprint(vault_bp)
    client = app.test_client()
    for user, codes in ((None, (401,)), ('somebody-else', (401, 403))):
        who['id'] = user
        assert client.delete('/api/vault/credentials/demo').status_code in codes, user
        assert world.stored()['demo']['value'] == MINE
    who['id'] = 'owner'
    r = client.delete('/api/vault/credentials/demo')
    assert r.status_code == 200 and r.get_json()['removed'], r.get_json()


def test_a_file_that_cannot_be_written_is_not_called_removed_and_can_be_tried_again(world):
    world.save()
    real = vault._update_env_file
    world.monkeypatch.setattr(vault, '_update_env_file',
                              lambda path, up: None if path.name == '.openclaw.env' else real(path, up))
    status, d = world.remove()
    assert status == 200 and d['ok'] is False and d['removed'] is False, d
    assert d['message'].startswith('Not removed: your agent may still have it.')
    assert world.stored()['demo']['value'] == MINE
    world.monkeypatch.setattr(vault, '_update_env_file', real)
    status, d = world.remove()
    assert d['removed'] and world.files_holding(MINE) == [], d


def test_a_folder_the_app_cannot_reach_that_the_host_wrote_to_is_said(world):
    world.compose.rename(world.compose.with_name('elsewhere'))
    world.save()                                            # nothing could be written from here
    vault.mark_delivered(TENANT, 'demo', ['openclaw'], world.stored()['demo']['updated'])
    status, d = world.remove()
    assert status == 200 and d['ok'] and d['removed'] is False, d
    assert d['message'] == ('Removed from your saved logins. Your agent stops having it once the server has taken it out. '
                            'Please ask whoever looks after your account to take it out.'), d
    assert 'demo' not in world.stored()


def test_a_value_that_never_arrived_is_simply_removed(world):
    world.compose.rename(world.compose.with_name('elsewhere'))
    world.save()
    status, d = world.remove()
    assert status == 200 and d['removed'] and d['message'] == 'Removed.', d


@pytest.mark.parametrize('took_it', [True, False])
def test_an_add_on_that_took_the_value_is_not_claimed_as_cleaned(world, took_it):
    world.monkeypatch.setattr(vault, '_sync_to_plugin_via_provision_service', lambda *a: True if took_it else None)
    world.save('addon')
    status, d = world.remove('addon')
    assert status == 200 and d['ok'] and d['removed'] is (not took_it), d
    assert ('one of your add-ons may still have it' in d['message']) is took_it
    assert 'addon' not in world.stored() and 'DEMO_RM_ADDON' not in world.texts()['openclaw']


def test_a_key_saved_before_this_was_noted_still_leaves(world):
    world.server_has('DEMO_RM_INCLUDED', MINE)
    vault.ensure_vault(TENANT)
    vault._write_vault(TENANT, {'credentials': {'included': {'value': MINE, 'source': 'user', 'updated': 'then'}}})
    world.save('included', value=MINE + '-2')
    status, d = world.remove('included')
    assert status == 200 and d['removed'] and world.files_holding(MINE) == [], d
    assert 'included one may not be back yet' in d['message']


def test_two_logins_under_one_setting_do_not_bring_a_removed_one_back(world):
    world.save('demo')
    world.save('twin', value=MINE + '-twin')
    assert world.remove('demo')[1]['removed']
    assert world.remove('twin')[1]['removed']
    assert world.files_holding(MINE) == [] and 'DEMO_RM_KEY' not in ''.join(world.texts().values())


def test_the_admin_list_says_which_rows_can_be_removed(world):
    world.save()
    vault.set_credential(TENANT, 'included', value=SERVER, source='platform')
    rows = {r['id']: r for r in vault.get_credentials_status(TENANT)}
    assert [rows[i]['removable'] for i in ('demo', 'included', 'pair', 'signin')] == [True, False, False, False]

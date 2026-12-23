"""A wrong, missing or unset key must refuse, and must leave the stored sign-ins as they are."""
import base64
import os

import pytest

from services import vault_crypto as vc

T = 'made-up-tenant'
MADE_UP = {'access_token': 'made-up-value'}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.delenv('OVU_CLIENTS_ROOT', raising=False)
    monkeypatch.delenv('VAULT_REQUIRE_ENCRYPTION', raising=False)
    monkeypatch.setattr(vc, 'DEFAULT_KEK_PATH', str(tmp_path / 'absent'))
    good, wrong = tmp_path / 'good', tmp_path / 'wrong'
    good.write_text(os.urandom(32).hex())
    wrong.write_text(os.urandom(32).hex())
    vault = tmp_path / 't' / 'vault'
    token = vault / 'oauth' / 'a.json'
    token.parent.mkdir(parents=True)
    monkeypatch.setenv('VAULT_KEK_PATH', str(good))
    vc.write_oauth_token_file(T, 'a', MADE_UP, token, vault)
    return vault, token, wrong, monkeypatch


def _refuses_and_keeps(vault, token):
    before = token.read_bytes()
    with pytest.raises(vc.VaultCryptoError):
        vc.load_kek(vault)
    with pytest.raises(vc.VaultCryptoError):
        vc.write_oauth_token_file(T, 'a', {'access_token': 'other'}, token, vault)
    with pytest.raises(vc.VaultCryptoError):
        vc.write_oauth_token_file(T, 'b', MADE_UP, token.with_name('b.json'), vault)
    assert token.read_bytes() == before and not token.with_name('b.json').exists()


def test_the_right_key_still_works(env):
    vault, token, _, _ = env
    assert vc.read_oauth_token_file(T, 'a', token, vault) == MADE_UP


def test_every_key_format_in_use_is_still_read():
    whole = os.urandom(32)
    for raw in (whole, whole.hex().encode(), whole.hex().upper().encode() + b'\r\n', base64.b64encode(whole) + b'\n'):
        assert vc._parse_key_bytes(raw) == whole
    short = whole.hex()[:32].encode()      # 32 characters are 32 raw bytes: sign-ins stored with such a key stay readable
    assert vc._parse_key_bytes(short) == short


@pytest.mark.parametrize('default', [False, True])
def test_a_key_folder_that_cannot_be_entered_is_a_refusal(env, default):
    vault, token, wrong, mp = env

    def no_entry(self):
        raise PermissionError(13, 'Permission denied', str(self))
    if default:
        mp.setenv('VAULT_KEK_PATH', '')
    mp.setattr(vc.Path, 'is_file', no_entry)
    with pytest.raises(vc.VaultCryptoError):
        vc.load_kek(vault)


def test_wrong_key(env):
    vault, token, wrong, mp = env
    mp.setenv('VAULT_KEK_PATH', str(wrong))
    _refuses_and_keeps(vault, token)


def test_no_key_configured(env):
    vault, token, _, mp = env
    mp.setenv('VAULT_KEK_PATH', '')
    _refuses_and_keeps(vault, token)


def test_data_key_file_gone(env):
    vault, token, _, _ = env
    (vault / '.dek-wrap.json').rename(vault / 'moved')
    _refuses_and_keeps(vault, token)
    assert not (vault / '.dek-wrap.json').exists()


def test_data_key_path_is_a_dead_link(env):
    vault, token, _, _ = env
    (vault / '.dek-wrap.json').rename(vault / 'moved')
    (vault / '.dek-wrap.json').symlink_to(vault / 'nowhere')
    _refuses_and_keeps(vault, token)


# -- an unrelated file in oauth/ -------------------------------------------------------

def _unrelated_bad_files(oauth):
    unreadable = oauth / '0-unreadable.json'
    unreadable.write_text('{}')
    unreadable.chmod(0)
    (oauth / '0-gone.json').symlink_to(oauth / 'nowhere')
    return unreadable


def test_unrelated_unreadable_file_and_dead_link_block_nothing(env):
    vault, token, _, _ = env
    unreadable = _unrelated_bad_files(token.parent)
    try:
        assert vc.read_oauth_token_file(T, 'a', token, vault) == MADE_UP
        vc.write_oauth_token_file(T, 'a', MADE_UP, token, vault)
    finally:
        unreadable.chmod(0o600)


def test_install_without_a_key_is_unchanged_by_unreadable_files(tmp_path, monkeypatch):
    monkeypatch.delenv('VAULT_KEK_PATH', raising=False)
    monkeypatch.delenv('VAULT_REQUIRE_ENCRYPTION', raising=False)
    monkeypatch.delenv('OVU_CLIENTS_ROOT', raising=False)
    monkeypatch.setattr(vc, 'DEFAULT_KEK_PATH', str(tmp_path / 'absent'))
    vault = tmp_path / 't' / 'vault'
    token = vault / 'oauth' / 'a.json'
    token.parent.mkdir(parents=True)
    unreadable = _unrelated_bad_files(token.parent)
    (token.parent / 'torn.json').write_text('{')
    try:
        assert vc.load_kek(vault) is None
        vc.write_oauth_token_file(T, 'a', MADE_UP, token, vault)
        assert vc.read_oauth_token_file(T, 'a', token, vault) == MADE_UP
        token.parent.chmod(0o300)   # writable, cannot be listed
        vc.write_oauth_token_file(T, 'a', MADE_UP, token, vault)
    finally:
        token.parent.chmod(0o700)
        unreadable.chmod(0o600)


def test_sign_in_renamed_away_during_the_check(env, monkeypatch):
    vault, token, _, _ = env
    (vault / '.dek-wrap.json').rename(vault / 'moved')     # the path that reads every file
    token.rename(token.with_suffix('.revoked'))
    real = vc.os.scandir

    class Listing(list):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Entry:
        name, path = 'a.json', str(token)                  # listed, then gone

    monkeypatch.setattr(vc.os, 'scandir', lambda p: Listing([Entry()]))
    monkeypatch.setattr(vc.Path, 'glob', lambda self, pat: [token])
    try:
        assert vc.load_kek(vault) is not None
    finally:
        monkeypatch.setattr(vc.os, 'scandir', real)


# -- nothing may be written over -------------------------------------------------------

def test_damaged_sign_in_and_no_data_key_file(env):
    vault, token, _, _ = env
    (vault / '.dek-wrap.json').rename(vault / 'moved')
    token.write_text(token.read_text()[:40])
    _refuses_and_keeps(vault, token)
    assert not (vault / '.dek-wrap.json').exists()


def test_folder_that_cannot_be_listed(env):
    vault, token, _, _ = env
    (vault / '.dek-wrap.json').rename(vault / 'moved')
    token.parent.chmod(0o300)
    try:
        with pytest.raises(vc.VaultCryptoError):
            vc.load_kek(vault)
        with pytest.raises(vc.VaultCryptoError):
            vc.write_oauth_token_file(T, 'a', MADE_UP, token, vault)
        assert not (vault / '.dek-wrap.json').exists()
    finally:
        token.parent.chmod(0o700)


def test_two_first_writers(env, monkeypatch):
    """The other writer finishes while this one is still looking at the sign-ins."""
    vault, token, _, _ = env
    (vault / '.dek-wrap.json').rename(vault / 'first-wrap')
    stored = token.read_text()
    token.rename(token.parent / 'first-token')
    real = vc.os.scandir

    def scandir_then_other_writer_finishes(path):
        monkeypatch.setattr(vc.os, 'scandir', real)
        (vault / 'first-wrap').rename(vault / '.dek-wrap.json')
        token.write_text(stored)
        return real(path)

    monkeypatch.setattr(vc.os, 'scandir', scandir_then_other_writer_finishes)
    assert vc.load_kek(vault) is not None


# -- migration of an old plain entry into a vault that cannot be written ----------------

def test_failing_migration_keeps_one_copy_and_raises_nothing_raw(env):
    vault, token, _, _ = env
    (vault / '.dek-wrap.json').rename(vault / 'moved')
    token.write_text('{"access_token": "made-up-old"}')
    vault.chmod(0o500)      # oauth/ stays writable, the vault folder does not (test-dev today)
    (vault / '.dek-wrap.lock').chmod(0o400)
    try:
        for _ in range(3):
            assert vc.read_oauth_token_file(T, 'a', token, vault)['access_token'] == 'made-up-old'
        with pytest.raises(vc.VaultCryptoError):
            vc.write_oauth_token_file(T, 'a', MADE_UP, token, vault)
        assert len(list(token.parent.glob('a.json.bak-*'))) == 1
        assert 'made-up-old' in token.read_text()
    finally:
        vault.chmod(0o700)
        (vault / '.dek-wrap.lock').chmod(0o600)


# -- the two callers answer with a message, not a 500 -----------------------------------

def _refuse(*a, **k):
    raise vc.VaultCryptoError('made-up refusal')


def test_sign_in_callback_reports_a_refused_vault(tmp_path, monkeypatch):
    from services import vault
    monkeypatch.setattr(vault, '_RUNTIME_VAULT_DIR', tmp_path)
    monkeypatch.setattr(vault, 'get_catalog_credential', lambda c: {'type': 'oauth2', 'oauth': {'provider': 'made-up'}})
    monkeypatch.setattr(vault, '_get_oauth_app_creds', lambda *a: {'redirect_uri': 'https://example.invalid/cb'})
    monkeypatch.setattr(vault, '_token_request', lambda *a: {'access_token': 'made-up'})
    monkeypatch.setattr(vault, '_get_oauth_account_detail', lambda *a: {})
    monkeypatch.setattr(vault, 'ensure_vault', lambda u: None)
    monkeypatch.setattr(vault, '_write_oauth_token', _refuse)
    result = vault.exchange_oauth_code('made-up', 'code', T)
    assert result['ok'] is False and 'nothing was saved' in result['error']


def test_tool_call_reports_a_refused_vault(monkeypatch):
    from types import SimpleNamespace
    from services import mcp_connectors_proxy as proxy, vault
    tool = SimpleNamespace(connector_id='made-up', name='made_up_read', access_level='read')
    monkeypatch.setattr(proxy, 'is_proxy_disabled', lambda: False)
    monkeypatch.setattr(proxy, 'all_registered_tools', lambda: {'made_up_read': tool})
    monkeypatch.setattr(proxy, 'get_connector_policy', lambda *a: {})
    monkeypatch.setattr(proxy, 'is_tool_allowed', lambda *a: (True, None))
    monkeypatch.setattr(proxy, '_inc_metric', lambda *a: None)
    monkeypatch.setattr(proxy, '_inc_metric_best_effort', lambda *a: None)
    monkeypatch.setattr(vault, 'get_oauth_status', lambda *a: {'connected': True, 'enabled': True})
    monkeypatch.setattr(vault, 'get_fresh_oauth_token', _refuse)
    status, body = proxy.call_tool(T, 'made_up_read', {})
    assert status == 503 and body['code'] == 'vault_unavailable'


# -- a refresh is only tried when its result can be saved --------------------------------

def _expired_plain_entry(tmp_path, monkeypatch):
    from services import vault
    monkeypatch.delenv('OVU_CLIENTS_ROOT', raising=False)
    key = tmp_path / 'key'
    key.write_text(os.urandom(32).hex())
    monkeypatch.setenv('VAULT_KEK_PATH', str(key))
    folder = tmp_path / 't' / 'vault'
    (folder / 'oauth').mkdir(parents=True)
    (folder / 'oauth' / 'made-up.json').write_text(
        '{"access_token": "old", "refresh_token": "r", "expires_at": "2000-01-01T00:00:00+00:00"}')
    monkeypatch.setattr(vault, '_RUNTIME_VAULT_DIR', folder)
    calls = []
    monkeypatch.setattr(vault, '_refresh_oauth_token',
                        lambda *a: calls.append(a) or {'access_token': 'new', 'expires_at': ''})
    return vault, folder, calls


def test_no_refresh_when_the_vault_cannot_be_written(tmp_path, monkeypatch):
    vault, folder, calls = _expired_plain_entry(tmp_path, monkeypatch)
    folder.chmod(0o500)
    try:
        try:
            token = vault.get_fresh_oauth_token(T, 'made-up')
        except vc.VaultCryptoError:
            token = 'raised'
        assert len(calls) == 0 and token is None
    finally:
        folder.chmod(0o700)


def test_refresh_still_happens_when_the_vault_can_be_written(tmp_path, monkeypatch):
    vault, _, calls = _expired_plain_entry(tmp_path, monkeypatch)
    assert vault.get_fresh_oauth_token(T, 'made-up') == 'new' and len(calls) == 1


# -- an entry that does not open is copied before it is replaced -------------------------

@pytest.mark.parametrize('damage', ['other-entry', 'garbage'])
def test_entry_that_does_not_open_is_set_aside(env, damage):
    vault, token, _, _ = env
    if damage == 'other-entry':     # ciphertext of another credential id: authentication fails
        vc.write_oauth_token_file(T, 'b', MADE_UP, token.with_name('b.json'), vault)
        token.write_bytes(token.with_name('b.json').read_bytes())
    else:
        token.write_text('{"enc": "aes-256-gcm-v1", "tru')
    before = token.read_bytes()
    vc.write_oauth_token_file(T, 'a', {'access_token': 'new'}, token, vault)
    assert [p.read_bytes() for p in token.parent.glob('a.json.bak-*')] == [before]
    assert vc.read_oauth_token_file(T, 'a', token, vault) == {'access_token': 'new'}


def test_normal_replacement_makes_no_copy(env):
    vault, token, _, _ = env
    vc.write_oauth_token_file(T, 'a', {'access_token': 'new'}, token, vault)
    assert not list(token.parent.glob('a.json.bak-*'))


# -- Supabase answers with the same message ----------------------------------------------

def test_supabase_project_list_reports_a_refused_vault(monkeypatch):
    from services import connectors, vault
    monkeypatch.setattr(vault, 'get_fresh_oauth_token', _refuse)
    with pytest.raises(connectors.ConnectorError) as caught:
        connectors.supabase_list_projects(T)
    assert 'nothing was saved' in str(caught.value)


def test_supabase_project_choice_reports_a_refused_vault(monkeypatch):
    from services import connectors, vault
    ref = 'abcdefghijklmnopqrst'
    monkeypatch.setattr(connectors, 'supabase_list_projects', lambda *a, **k: {'projects': [{'ref': ref}]})
    monkeypatch.setattr(vault, 'get_fresh_oauth_token', _refuse)
    with pytest.raises(connectors.ConnectorError) as caught:
        connectors.supabase_select_project(T, ref)
    assert 'nothing was saved' in str(caught.value)

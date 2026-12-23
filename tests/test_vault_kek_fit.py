"""A wrong, missing or unset key must refuse, and must leave the stored sign-ins as they are."""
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

"""
Connectors PR 1 (host 2026-12-21-538) controls:
  1. HMAC-signed, expiring, single-use OAuth relay `state` (unsigned/expired/replayed/corrupt nonce store -> 403, 0 redirects).
  2. AES-256-GCM per-tenant DEK wrapped by a host-only KEK OUTSIDE `<clients-root>/<tenant>/vault`.
     - Cross-tenant negative control: tenant-alpha key CANNOT decrypt tenant-beta ciphertext.
     - KEK-inside-vault and KEK-inside-clients-root negative controls: refused fail-closed.
     - Legacy plaintext migration writes immutable `.bak-<stamp>` strictly inside `_oauth_refresh_lock`, never overwrites or deletes.
  3. Per-tenant per-credential `fcntl.flock` refresh-token rotation lock (4 concurrent threads -> 1 upstream refresh).
  4. Synthetic tenant IDs ONLY (`tenant-alpha`, `tenant-beta`); zero secrets or real client names.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from flask import Flask


def _runtime_hex_key(seed: bytes) -> str:
    return hashlib.sha256(seed).hexdigest()


class _FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body or {}
        self.text = json.dumps(self._body)

    @property
    def ok(self):
        return 200 <= self.status_code < 300

    def json(self):
        return self._body


@pytest.fixture()
def pr1_env(tmp_path, monkeypatch):
    import services.connectors as connectors
    import services.vault as vault
    import services.vault_crypto as vault_crypto

    clients_root = tmp_path / 'clients-root'
    for t in ('tenant-alpha', 'tenant-beta'):
        (clients_root / t / 'vault' / 'oauth').mkdir(parents=True)

    host_keys = tmp_path / 'host-only-etc-jambot'
    host_keys.mkdir(mode=0o700)
    kek_file = host_keys / 'vault-kek.key'
    kek_file.write_text(_runtime_hex_key(b'pr1-host-kek-seed-20261221'), encoding='utf-8')
    os.chmod(kek_file, 0o600)

    relay_key_file = host_keys / 'oauth-relay-signing.key'
    relay_key_file.write_text(_runtime_hex_key(b'pr1-relay-signing-seed-20261221'), encoding='utf-8')
    os.chmod(relay_key_file, 0o600)

    nonce_store_file = host_keys / 'relay-used-nonces.json'

    platform = tmp_path / 'platform'
    platform.mkdir()
    qbo_entry = {
        'id': 'quickbooks',
        'name': 'QuickBooks Online',
        'type': 'oauth2',
        'group': 'Connections',
        'oauth': {
            'provider': 'intuit',
            'scopes': ['com.intuit.quickbooks.accounting'],
            'auth_url': 'https://appcenter.intuit.com/connect/oauth2',
            'token_url': 'https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer',
            'redirect': 'relay',
        },
    }
    (platform / 'platform-credentials.json').write_text(
        json.dumps({'version': 1, 'credentials': [qbo_entry]}),
        encoding='utf-8',
    )

    monkeypatch.setattr(vault, '_CLIENTS_DIR', clients_root)
    monkeypatch.setattr(vault, '_RUNTIME_VAULT_DIR', tmp_path / 'no-runtime-vault')
    monkeypatch.setattr(vault, '_PLATFORM_CATALOG_PATH', platform / 'platform-credentials.json')
    monkeypatch.setattr(vault, '_PLATFORM_OAUTH_PATH', platform / 'platform-oauth.json')
    monkeypatch.setattr(vault, '_PLUGINS_DIR', tmp_path / 'no-plugins')
    monkeypatch.setattr(vault, '_catalog_cache', None)

    monkeypatch.setenv('VAULT_KEK_PATH', str(kek_file))
    monkeypatch.setenv('VAULT_REQUIRE_ENCRYPTION', '1')
    monkeypatch.setenv('OAUTH_RELAY_BASE_URL', 'https://connect.jam-bot.com')
    monkeypatch.setenv('OAUTH_RELAY_ALLOWED_DOMAINS', '.jam-bot.com')
    monkeypatch.setenv('OAUTH_RELAY_SIGNING_KEY_FILE', str(relay_key_file))
    monkeypatch.setenv('OAUTH_RELAY_NONCE_STORE', str(nonce_store_file))
    monkeypatch.setenv('INTUIT_OAUTH_CLIENT_ID', 'intuit-test-cid')
    monkeypatch.setenv('INTUIT_OAUTH_CLIENT_SECRET', 'intuit-test-csec')
    monkeypatch.setenv('DOMAIN', 'tenant-alpha.jam-bot.com')

    from routes.vault import vault_bp
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.register_blueprint(vault_bp)

    return SimpleNamespace(
        clients=clients_root,
        host_keys=host_keys,
        kek_file=kek_file,
        relay_key_file=relay_key_file,
        nonce_store_file=nonce_store_file,
        vault=vault,
        vault_crypto=vault_crypto,
        connectors=connectors,
        client=app.test_client(),
        monkeypatch=monkeypatch,
    )


# ---------------------------------------------------------------------------
# 1. Relay state: HMAC-signed, expiring, single-use nonce (positive & negative)
# ---------------------------------------------------------------------------
class TestSignedRelayState:
    def test_positive_signed_state_redirects_once_with_302(self, pr1_env):
        st = pr1_env.connectors.sign_relay_state(
            'tenant-alpha.jam-bot.com', 'quickbooks', 'tenant-alpha', 'nonce-pos-001', ttl_s=300
        )
        assert st.startswith('v1.') and 'tenant-alpha' not in st
        r = pr1_env.client.get(
            '/api/vault/oauth/relay/intuit',
            query_string={'code': 'auth-code-123', 'state': st},
        )
        assert r.status_code == 302
        loc = urlparse(r.headers['Location'])
        assert (loc.scheme, loc.netloc, loc.path) == (
            'https', 'tenant-alpha.jam-bot.com', '/api/vault/oauth/callback/intuit'
        )
        qs = {k: v[0] for k, v in parse_qs(loc.query).items()}
        assert qs == {'code': 'auth-code-123', 'state': st}
        assert r.headers['Cache-Control'] == 'no-store'

    def test_negative_replayed_signed_state_returns_403_zero_redirects(self, pr1_env):
        st = pr1_env.connectors.sign_relay_state(
            'tenant-alpha.jam-bot.com', 'quickbooks', 'tenant-alpha', 'nonce-replay-001', ttl_s=300
        )
        r1 = pr1_env.client.get('/api/vault/oauth/relay/intuit', query_string={'code': 'c1', 'state': st})
        assert r1.status_code == 302
        # Exact replay MUST fail closed with 403 and NO Location header
        r2 = pr1_env.client.get('/api/vault/oauth/relay/intuit', query_string={'code': 'c1', 'state': st})
        assert r2.status_code == 403
        assert 'Location' not in r2.headers
        assert b'replay' in r2.data.lower() or b'already been used' in r2.data.lower()

    @pytest.mark.parametrize('bad_state', [
        'tenant-alpha',
        'tenant-alpha.jam-bot.com',
        json.dumps({'d': 'tenant-alpha.jam-bot.com', 'nonce': 'n1', 'cred_id': 'quickbooks', 'username': 'tenant-alpha'}),
        '',
        'v1.not-valid-base64.bad-sig',
    ])
    def test_negative_unsigned_or_bare_state_returns_403_zero_redirects(self, pr1_env, bad_state):
        r = pr1_env.client.get('/api/vault/oauth/relay/intuit', query_string={'code': 'c', 'state': bad_state})
        assert r.status_code == 403
        assert 'Location' not in r.headers

    def test_negative_expired_state_returns_403_zero_redirects(self, pr1_env):
        past = time.time() - 900
        st = pr1_env.connectors.sign_relay_state(
            'tenant-alpha.jam-bot.com', 'quickbooks', 'tenant-alpha', 'nonce-exp-001', ttl_s=60, now=past
        )
        r = pr1_env.client.get('/api/vault/oauth/relay/intuit', query_string={'code': 'c', 'state': st})
        assert r.status_code == 403
        assert 'Location' not in r.headers
        assert b'expired' in r.data.lower()

    def test_negative_tampered_signature_returns_403_zero_redirects(self, pr1_env):
        st = pr1_env.connectors.sign_relay_state(
            'tenant-alpha.jam-bot.com', 'quickbooks', 'tenant-alpha', 'nonce-tamper-001', ttl_s=300
        )
        parts = st.split('.')
        tampered = f'{parts[0]}.{parts[1]}.{"A" * len(parts[2])}'
        r = pr1_env.client.get('/api/vault/oauth/relay/intuit', query_string={'code': 'c', 'state': tampered})
        assert r.status_code == 403
        assert 'Location' not in r.headers

    def test_negative_wrong_signing_key_returns_403_zero_redirects(self, pr1_env):
        wrong_key = _runtime_hex_key(b'attacker-signing-key').encode('utf-8')
        st = pr1_env.connectors.sign_relay_state(
            'tenant-alpha.jam-bot.com', 'quickbooks', 'tenant-alpha', 'nonce-wrongkey-001',
            ttl_s=300, signing_key=wrong_key,
        )
        r = pr1_env.client.get('/api/vault/oauth/relay/intuit', query_string={'code': 'c', 'state': st})
        assert r.status_code == 403
        assert 'Location' not in r.headers

    def test_negative_disallowed_redirect_host_even_when_signed_returns_403(self, pr1_env):
        st = pr1_env.connectors.sign_relay_state(
            'evil.example.com', 'quickbooks', 'tenant-alpha', 'nonce-evil-001', ttl_s=300
        )
        r = pr1_env.client.get('/api/vault/oauth/relay/intuit', query_string={'code': 'c', 'state': st})
        assert r.status_code == 403
        assert 'Location' not in r.headers

    def test_negative_relay_enabled_without_signing_key_fails_closed(self, pr1_env):
        pr1_env.monkeypatch.delenv('OAUTH_RELAY_SIGNING_KEY_FILE', raising=False)
        pr1_env.monkeypatch.delenv('OAUTH_RELAY_SIGNING_KEY', raising=False)
        assert pr1_env.vault.build_oauth_url('quickbooks', 'tenant-alpha', 'tenant-alpha.jam-bot.com') is None

    @pytest.mark.parametrize('corrupt_content', ['{not valid json', '["a-list-not-dict"]', ''])
    def test_negative_corrupt_nonce_store_fails_closed_403(self, pr1_env, corrupt_content):
        pr1_env.nonce_store_file.write_text(corrupt_content, encoding='utf-8')
        st = pr1_env.connectors.sign_relay_state(
            'tenant-alpha.jam-bot.com', 'quickbooks', 'tenant-alpha', 'nonce-corrupt-001', ttl_s=300
        )
        r = pr1_env.client.get('/api/vault/oauth/relay/intuit', query_string={'code': 'c', 'state': st})
        assert r.status_code == 403
        assert 'Location' not in r.headers


# ---------------------------------------------------------------------------
# 2. AES-256-GCM per-tenant DEK + host-only KEK + .bak-<stamp> migration
# ---------------------------------------------------------------------------
class TestVaultEncryptionAndIsolation:
    def test_positive_encrypt_at_rest_and_decrypt_roundtrip(self, pr1_env):
        vault_dir = pr1_env.vault._vault_dir('tenant-alpha')
        token_path = pr1_env.vault._vault_oauth_path('tenant-alpha', 'quickbooks')
        payload = {
            'access_token': 'qbo-access-alpha-001',
            'refresh_token': 'qbo-refresh-alpha-001',
            'expires_at': '2099-01-01T00:00:00+00:00',
            'connected_account': 'ops@alpha.example',
        }
        pr1_env.vault_crypto.write_oauth_token_file('tenant-alpha', 'quickbooks', payload, token_path, vault_dir)

        on_disk_text = token_path.read_text(encoding='utf-8')
        assert 'qbo-access-alpha-001' not in on_disk_text
        assert 'qbo-refresh-alpha-001' not in on_disk_text
        on_disk = json.loads(on_disk_text)
        assert on_disk['enc'] == 'aes-256-gcm-v1'
        assert on_disk['tenant'] == 'tenant-alpha'
        assert oct(token_path.stat().st_mode & 0o777) == '0o600'
        assert (vault_dir / '.dek-wrap.json').is_file()

        recovered = pr1_env.vault_crypto.read_oauth_token_file('tenant-alpha', 'quickbooks', token_path, vault_dir)
        assert recovered == payload

    def test_negative_tenant_alpha_key_cannot_decrypt_tenant_beta_ciphertext(self, pr1_env):
        alpha_dir = pr1_env.vault._vault_dir('tenant-alpha')
        beta_dir = pr1_env.vault._vault_dir('tenant-beta')
        beta_path = pr1_env.vault._vault_oauth_path('tenant-beta', 'quickbooks')
        alpha_path = pr1_env.vault._vault_oauth_path('tenant-alpha', 'quickbooks')

        # Ensure tenant-alpha also has its own wrapped DEK
        pr1_env.vault_crypto.write_oauth_token_file(
            'tenant-alpha', 'quickbooks', {'access_token': 'alpha-secret'}, alpha_path, alpha_dir
        )
        pr1_env.vault_crypto.write_oauth_token_file(
            'tenant-beta', 'quickbooks', {'access_token': 'beta-secret-only'}, beta_path, beta_dir
        )
        beta_envelope = json.loads(beta_path.read_text(encoding='utf-8'))

        # Attempt 1: direct decrypt of beta envelope under tenant-alpha identity
        with pytest.raises(pr1_env.vault_crypto.VaultCryptoError):
            pr1_env.vault_crypto.decrypt_oauth_token('tenant-alpha', 'quickbooks', beta_envelope, alpha_dir)

        # Attempt 2: forge envelope tenant header to tenant-alpha while keeping beta ciphertext
        forged_envelope = dict(beta_envelope, tenant='tenant-alpha')
        with pytest.raises(pr1_env.vault_crypto.VaultCryptoError):
            pr1_env.vault_crypto.decrypt_oauth_token('tenant-alpha', 'quickbooks', forged_envelope, alpha_dir)

        # Attempt 3: copy beta file into alpha vault -> vault service fails closed (returns None)
        alpha_path.write_text(json.dumps(forged_envelope), encoding='utf-8')
        assert pr1_env.vault.get_fresh_oauth_token('tenant-alpha', 'quickbooks') is None

    def test_negative_kek_inside_vault_directory_is_refused(self, pr1_env):
        alpha_dir = pr1_env.vault._vault_dir('tenant-alpha')
        bad_kek = alpha_dir / 'vault-kek.key'
        bad_kek.write_text(_runtime_hex_key(b'bad-kek-inside-vault'), encoding='utf-8')
        pr1_env.monkeypatch.setenv('VAULT_KEK_PATH', str(bad_kek))
        with pytest.raises(pr1_env.vault_crypto.VaultCryptoError, match='OUTSIDE'):
            pr1_env.vault_crypto.load_kek(alpha_dir)

    def test_negative_kek_inside_configured_clients_root_is_refused(self, pr1_env):
        alpha_dir = pr1_env.vault._vault_dir('tenant-alpha')
        pr1_env.monkeypatch.setenv('OVU_CLIENTS_ROOT', str(pr1_env.clients))
        bad_kek = pr1_env.clients / 'shared-kek.key'
        bad_kek.write_text(_runtime_hex_key(b'bad-kek-inside-clients-root'), encoding='utf-8')
        pr1_env.monkeypatch.setenv('VAULT_KEK_PATH', str(bad_kek))
        with pytest.raises(pr1_env.vault_crypto.VaultCryptoError, match='OUTSIDE'):
            pr1_env.vault_crypto.load_kek(alpha_dir)

    def test_negative_tampered_ciphertext_fails_closed(self, pr1_env):
        alpha_dir = pr1_env.vault._vault_dir('tenant-alpha')
        token_path = pr1_env.vault._vault_oauth_path('tenant-alpha', 'quickbooks')
        pr1_env.vault_crypto.write_oauth_token_file(
            'tenant-alpha', 'quickbooks', {'access_token': 'live-secret'}, token_path, alpha_dir
        )
        env_obj = json.loads(token_path.read_text(encoding='utf-8'))
        # Flip one character in ct
        ct = env_obj['ct']
        env_obj['ct'] = ('B' if ct[0] != 'B' else 'C') + ct[1:]
        token_path.write_text(json.dumps(env_obj), encoding='utf-8')
        with pytest.raises(pr1_env.vault_crypto.VaultCryptoError):
            pr1_env.vault_crypto.read_oauth_token_file('tenant-alpha', 'quickbooks', token_path, alpha_dir)
        assert pr1_env.vault.get_fresh_oauth_token('tenant-alpha', 'quickbooks') is None

    def test_legacy_plaintext_migration_writes_bak_stamp_never_deletes(self, pr1_env):
        alpha_dir = pr1_env.vault._vault_dir('tenant-alpha')
        token_path = pr1_env.vault._vault_oauth_path('tenant-alpha', 'quickbooks')
        legacy_payload = {
            'access_token': 'legacy-plain-access',
            'refresh_token': 'legacy-plain-refresh',
            'expires_at': '2099-01-01T00:00:00+00:00',
            'connected_account': 'legacy@alpha.example',
        }
        original_bytes = json.dumps(legacy_payload, indent=2).encode('utf-8')
        token_path.write_bytes(original_bytes)

        # Reading with KEK active migrates atomically AND preserves .bak-<stamp>
        recovered = pr1_env.vault_crypto.read_oauth_token_file('tenant-alpha', 'quickbooks', token_path, alpha_dir)
        assert recovered == legacy_payload

        baks = list(token_path.parent.glob('quickbooks.json.bak-*'))
        assert len(baks) == 1, f'Expected 1 .bak-<stamp> file, found {baks}'
        assert baks[0].read_bytes() == original_bytes
        assert oct(baks[0].stat().st_mode & 0o777) == '0o600'

        migrated_raw = token_path.read_text(encoding='utf-8')
        assert 'legacy-plain-access' not in migrated_raw
        assert json.loads(migrated_raw)['enc'] == 'aes-256-gcm-v1'


# ---------------------------------------------------------------------------
# 3. Per-tenant per-credential fcntl.flock refresh-token rotation lock
# ---------------------------------------------------------------------------
class TestRefreshRotationFlock:
    def test_concurrent_refresh_race_calls_upstream_exactly_once(self, pr1_env):
        alpha_dir = pr1_env.vault._vault_dir('tenant-alpha')
        token_path = pr1_env.vault._vault_oauth_path('tenant-alpha', 'quickbooks')
        pr1_env.vault_crypto.write_oauth_token_file(
            'tenant-alpha',
            'quickbooks',
            {
                'access_token': 'expired-access-v1',
                'refresh_token': 'single-use-rt-v1',
                'expires_at': '2000-01-01T00:00:00+00:00',
                'connected_account': 'books@alpha.example',
            },
            token_path,
            alpha_dir,
        )

        call_lock = threading.Lock()
        refresh_calls = []
        valid_rt = {'current': 'single-use-rt-v1'}

        def fake_post(url, data=None, **kwargs):
            # Simulate realistic Intuit single-use rotating refresh token
            time.sleep(0.08)
            with call_lock:
                presented = (data or {}).get('refresh_token')
                refresh_calls.append(presented)
                if presented != valid_rt['current']:
                    return _FakeResp(400, {'error': 'invalid_grant'})
                valid_rt['current'] = 'single-use-rt-v2'
                return _FakeResp(200, {
                    'access_token': 'fresh-access-v2',
                    'refresh_token': 'single-use-rt-v2',
                    'expires_in': 3600,
                })

        pr1_env.monkeypatch.setattr(pr1_env.vault.requests, 'post', fake_post)

        barrier = threading.Barrier(4)

        def worker():
            barrier.wait()
            return pr1_env.vault.get_fresh_oauth_token('tenant-alpha', 'quickbooks')

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: worker(), range(4)))

        assert results == ['fresh-access-v2'] * 4
        assert len(refresh_calls) == 1, f'Expected 1 locked refresh call, saw {len(refresh_calls)}: {refresh_calls}'

        # Persisted token on disk is still encrypted AND holds rotated rt-v2
        persisted_raw = token_path.read_text(encoding='utf-8')
        assert 'single-use-rt-v2' not in persisted_raw
        decrypted = pr1_env.vault_crypto.read_oauth_token_file('tenant-alpha', 'quickbooks', token_path, alpha_dir)
        assert decrypted['refresh_token'] == 'single-use-rt-v2'
        assert decrypted['access_token'] == 'fresh-access-v2'

    def test_negative_legacy_migrate_on_read_runs_inside_lock_never_loses_rotated_rt(self, pr1_env):
        """Regression guard (host 560 #6): a legacy plaintext token hit concurrently
        by get_oauth_status() and 4 expired get_fresh_oauth_token() callers must
        migrate strictly inside _oauth_refresh_lock so the rotated refresh_token
        is NEVER overwritten by a stale unlocked migration."""
        alpha_dir = pr1_env.vault._vault_dir('tenant-alpha')
        token_path = pr1_env.vault._vault_oauth_path('tenant-alpha', 'quickbooks')
        legacy = {
            'access_token': 'legacy-expired-v1',
            'refresh_token': 'legacy-rt-v1',
            'expires_at': '2000-01-01T00:00:00+00:00',
            'connected_account': 'books@alpha.example',
        }
        token_path.write_text(json.dumps(legacy, indent=2), encoding='utf-8')

        # Read-only status check MUST NOT migrate/write outside lock
        st = pr1_env.vault.get_oauth_status('tenant-alpha', 'quickbooks')
        assert st['connected'] is True
        assert 'legacy-expired-v1' in token_path.read_text(encoding='utf-8')
        assert list(token_path.parent.glob('quickbooks.json.bak-*')) == []

        # Concurrent get_fresh_oauth_token callers must serialize migration + refresh
        calls = []
        call_lock = threading.Lock()

        def fake_post(url, data=None, **kwargs):
            time.sleep(0.06)
            with call_lock:
                calls.append((data or {}).get('refresh_token'))
            return _FakeResp(200, {
                'access_token': 'fresh-access-after-legacy',
                'refresh_token': 'rotated-rt-after-legacy',
                'expires_in': 3600,
            })

        pr1_env.monkeypatch.setattr(pr1_env.vault.requests, 'post', fake_post)
        barrier = threading.Barrier(4)

        def worker():
            barrier.wait()
            return pr1_env.vault.get_fresh_oauth_token('tenant-alpha', 'quickbooks')

        with ThreadPoolExecutor(max_workers=4) as pool:
            res = list(pool.map(lambda _: worker(), range(4)))

        assert res == ['fresh-access-after-legacy'] * 4
        assert calls == ['legacy-rt-v1']
        assert len(list(token_path.parent.glob('quickbooks.json.bak-*'))) == 1
        final = pr1_env.vault_crypto.read_oauth_token_file('tenant-alpha', 'quickbooks', token_path, alpha_dir)
        assert final['refresh_token'] == 'rotated-rt-after-legacy'
        assert final['access_token'] == 'fresh-access-after-legacy'

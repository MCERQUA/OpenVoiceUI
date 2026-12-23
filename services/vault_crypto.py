"""
Per-tenant OAuth token envelope encryption (AES-256-GCM) with host-only KEK.

Security invariants (Connectors PR 1 / host 2026-12-21-538):
  - Each tenant gets its own random 32-byte AES-256 Data Encryption Key (DEK),
    stored wrapped inside `<vault_dir>/.dek-wrap.json` (mode 0600) with
    tenant-bound AAD (`jambot-dek-wrap:v1:<tenant>`).
  - The Key Encryption Key (KEK) lives at a host-only path OUTSIDE
    `<clients-root>/<tenant>/vault` (configured via `VAULT_KEK_PATH`, default
    `/etc/jambot/vault-kek/vault-kek.key`). It is NEVER read from a tenant
    compose `.env`, repo, or fixture, and `validate_kek_path()` refuses any KEK
    path inside the tenant vault directory or configured `<clients-root>`
    (`OVU_CLIENTS_ROOT` / `VAULT_FORBIDDEN_KEK_ROOT`).
  - Every encrypted OAuth token blob authenticates BOTH `tenant` and `cred_id`
    via AES-256-GCM AAD (`jambot-oauth-token:v1:<tenant>:<cred_id>`), so
    `tenant-alpha`'s key can NEVER decrypt `tenant-beta`'s ciphertext even if
    the file is copied across vaults.
  - Legacy plaintext migration ALWAYS writes an immutable `<file>.bak-<stamp>`
    copy (mode 0600, byte-verified) BEFORE atomically replacing the token file
    with ciphertext — never overwrites or deletes legacy plaintext.
"""
from __future__ import annotations

import base64
import fcntl
import glob
import json
import logging
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ENVELOPE_FORMAT = 'aes-256-gcm-v1'
DEK_WRAP_FORMAT = 'jambot-dek-wrap-v1'
DEFAULT_KEK_PATH = '/etc/jambot/vault-kek/vault-kek.key'
logger = logging.getLogger(__name__)


class VaultCryptoError(RuntimeError):
    """Raised on any fail-closed vault crypto violation (bad KEK, wrong tenant, tamper)."""


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode('ascii')


def _b64d(text: str) -> bytes:
    if not isinstance(text, str) or not text:
        raise VaultCryptoError('Invalid base64 field in encrypted envelope')
    pad = '=' * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + pad)
    except Exception as exc:
        raise VaultCryptoError(f'Corrupted base64 encoding: {exc}') from exc


def _chmod_0600(path: Path) -> None:
    try:
        os.chmod(str(path), 0o600)
    except OSError:
        pass


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f'.{path.name}.', suffix='.tmp')
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp_path), str(path))
        _chmod_0600(path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.rename(tmp_path.with_suffix('.failed'))
        except OSError:
            pass
        raise


def resolve_kek_path() -> Optional[Path]:
    """Return configured host-only KEK file path, or None if encryption is unconfigured."""
    explicit = os.environ.get('VAULT_KEK_PATH', '').strip()
    if explicit:
        return Path(explicit)
    default = Path(DEFAULT_KEK_PATH)
    try:
        return default if default.is_file() else None
    except OSError as exc:                # a folder this user may not enter: nobody can say there is no key
        raise VaultCryptoError('Cannot look for the default KEK file') from exc


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _forbidden_kek_roots() -> list[Path]:
    """Return configured client data roots that must NEVER hold the host KEK."""
    roots: list[Path] = []
    try:
        from services.paths import clients_root
        cr = clients_root()
        if cr is not None:
            roots.append(cr.resolve(strict=False))
    except Exception:
        pass
    extra = os.environ.get('VAULT_FORBIDDEN_KEK_ROOT', '').strip()
    if extra:
        for item in extra.split(os.pathsep):
            item = item.strip()
            if item:
                roots.append(Path(item).resolve(strict=False))
    return roots


def validate_kek_path(kek_path: Path, vault_dir: Path) -> Path:
    """Refuse any KEK stored inside the tenant vault or configured <clients-root>."""
    try:
        resolved_kek = kek_path.resolve(strict=False)
    except (RuntimeError, OSError):       # a link that leads back to itself; its error text names the path
        raise VaultCryptoError('The KEK path cannot be followed (a link that leads back to itself?)') from None
    resolved_vault = vault_dir.resolve(strict=False)
    vault_parent = resolved_vault.parent  # <clients-root>/<tenant>

    if _is_relative_to(resolved_kek, resolved_vault):
        raise VaultCryptoError(
            f'KEK path {resolved_kek} must live OUTSIDE tenant vault {resolved_vault}'
        )
    if vault_parent.name and resolved_vault.name == 'vault' and _is_relative_to(resolved_kek, vault_parent):
        raise VaultCryptoError(
            f'KEK path {resolved_kek} must live OUTSIDE tenant directory {vault_parent}'
        )
    for forbidden_root in _forbidden_kek_roots():
        if _is_relative_to(resolved_kek, forbidden_root):
            raise VaultCryptoError(
                f'KEK path {resolved_kek} must live OUTSIDE clients root {forbidden_root}'
            )
    return resolved_kek


def _parse_key_bytes(raw: bytes) -> bytes:
    """Accept raw 32 bytes, 64-char hex, or base64/urlsafe-base64 decoding to 32 bytes."""
    if len(raw) == 32:
        return raw
    try:
        text = raw.decode('utf-8').strip()
    except UnicodeDecodeError:            # its error text would show the bytes: refused below, without them
        text = ''
    if len(text) == 64:
        try:
            decoded = bytes.fromhex(text)
            if len(decoded) == 32:
                return decoded
        except ValueError:
            pass
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            pad = '=' * (-len(text) % 4)
            decoded = decoder(text + pad)
            if len(decoded) == 32:
                return decoded
        except Exception:
            pass
    raise VaultCryptoError('KEK file must hold a 32-byte (256-bit) key in raw, hex, or base64 format')


def _require_kek_fits(vault_dir: Path, kek: Optional[bytes]) -> None:
    """Refuse when the configured key (or the lack of one) does not fit what is already stored.

    Without this a missing `.dek-wrap.json` got a new data key over old sign-ins, an unset
    VAULT_KEK_PATH wrote plain text over an encrypted one, and a wrong key was only noticed
    at the first operation.

    With a data-key file only that file is checked, so one bad file in `oauth/` blocks nothing.
    Without a key, what cannot be looked at changes nothing: such installs behave as before.
    """
    wrap_path = vault_dir / '.dek-wrap.json'

    def has_wrap() -> bool:
        try:
            os.lstat(wrap_path)   # a dead link counts: something was meant to be there
        except FileNotFoundError:
            return False
        except OSError as exc:
            if kek is None:
                return False
            raise VaultCryptoError(f'Cannot look for {wrap_path}: {exc}') from exc
        return True

    wrapped = has_wrap()
    try:
        with os.scandir(vault_dir / 'oauth') as entries:
            sign_ins = sorted(e.path for e in entries if e.name.endswith('.json'))
    except FileNotFoundError:
        sign_ins = []
    except OSError as exc:
        if kek is not None or wrapped:
            raise VaultCryptoError(f'Cannot list the stored sign-ins in {vault_dir}: {exc}') from exc
        sign_ins = []

    encrypted, doubt = False, ''
    if not wrapped:
        for path in sign_ins:
            try:
                with open(path, encoding='utf-8') as f:
                    data = json.load(f)
            except FileNotFoundError:
                continue   # renamed away just now (disconnect), or a dead link
            except (OSError, ValueError):
                doubt = path
                continue
            if not isinstance(data, dict):
                doubt = path
            encrypted = encrypted or is_encrypted_envelope(data)
        # looked at again AFTER the sign-ins: a first writer makes the data key before its sign-in file
        wrapped = has_wrap()

    if kek is None:
        if wrapped or encrypted:
            raise VaultCryptoError('Stored sign-ins are encrypted but no VAULT_KEK_PATH is configured')
        return
    if wrapped:
        try:
            blob = json.loads(wrap_path.read_text(encoding='utf-8'))
            AESGCM(kek).decrypt(_b64d(blob['nonce']), _b64d(blob['wrapped_dek']), _dek_aad(blob['tenant']))
        except (OSError, ValueError, KeyError, TypeError, InvalidTag, VaultCryptoError) as exc:
            raise VaultCryptoError(f'The configured key does not fit the stored data in {vault_dir}') from exc
    elif encrypted or doubt:
        what = 'Encrypted sign-ins exist' if encrypted else f'A stored sign-in is damaged or unreadable ({doubt})'
        raise VaultCryptoError(f'{what} but {wrap_path} is missing; refusing to make a new data key')


def load_kek(vault_dir: Path) -> Optional[bytes]:
    """Load the host-only 256-bit KEK from VAULT_KEK_PATH (never from raw env).

    Returns None only when no KEK path is configured AND VAULT_REQUIRE_ENCRYPTION != '1'.
    If VAULT_KEK_PATH is set but missing/unreadable/invalid/inside-vault, fails closed.
    """
    require = os.environ.get('VAULT_REQUIRE_ENCRYPTION', '').strip().lower() in ('1', 'true', 'yes')
    kek_path = resolve_kek_path()
    if kek_path is None:
        if require:
            raise VaultCryptoError('VAULT_REQUIRE_ENCRYPTION is set but VAULT_KEK_PATH is not configured')
        _require_kek_fits(vault_dir, None)
        return None

    resolved = validate_kek_path(kek_path, vault_dir)
    try:
        if not resolved.is_file():
            raise VaultCryptoError(f'KEK file does not exist: {resolved}')
        raw = resolved.read_bytes()
    except OSError as exc:
        raise VaultCryptoError(f'Cannot read KEK file {resolved}: {exc}') from exc
    kek = _parse_key_bytes(raw)
    _require_kek_fits(vault_dir, kek)
    return kek


def derive_key(vault_dir: Path, purpose: str) -> Optional[bytes]:
    """A 32-byte secret for one purpose (HKDF-SHA256 of the KEK, the purpose is the label). It says nothing about
    the KEK or about the secret of another purpose. None without a KEK; fails closed like load_kek()."""
    kek = load_kek(vault_dir)
    if kek is None:
        return None
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=f'jambot-derived-key:v1:{purpose}'.encode('utf-8')).derive(kek)


@contextmanager
def _dek_lock(vault_dir: Path):
    vault_dir.mkdir(parents=True, exist_ok=True)
    lock_path = vault_dir / '.dek-wrap.lock'
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _dek_aad(tenant: str) -> bytes:
    return f'jambot-dek-wrap:v1:{tenant}'.encode('utf-8')


def _token_aad(tenant: str, cred_id: str) -> bytes:
    return f'jambot-oauth-token:v1:{tenant}:{cred_id}'.encode('utf-8')


def _get_or_create_tenant_dek(tenant: str, vault_dir: Path, kek: bytes, *, create: bool = True) -> bytes:
    """Return the unwrapped 32-byte per-tenant DEK, creating and wrapping it on first use."""
    if not tenant:
        raise VaultCryptoError('Tenant identifier is required for per-tenant DEK')
    wrap_path = vault_dir / '.dek-wrap.json'
    aes_kek = AESGCM(kek)

    with _dek_lock(vault_dir):
        if wrap_path.is_file():
            try:
                blob = json.loads(wrap_path.read_text(encoding='utf-8'))
            except Exception as exc:
                raise VaultCryptoError(f'Corrupted wrapped DEK file {wrap_path}: {exc}') from exc
            if not isinstance(blob, dict) or blob.get('format') != DEK_WRAP_FORMAT:
                raise VaultCryptoError(f'Unsupported wrapped DEK format in {wrap_path}')
            if blob.get('tenant') != tenant:
                raise VaultCryptoError(
                    f'Tenant DEK mismatch: expected {tenant!r}, wrapped for {blob.get("tenant")!r}'
                )
            nonce = _b64d(blob.get('nonce', ''))
            ct = _b64d(blob.get('wrapped_dek', ''))
            try:
                dek = aes_kek.decrypt(nonce, ct, _dek_aad(tenant))
            except InvalidTag as exc:
                raise VaultCryptoError(f'Failed to unwrap DEK for tenant {tenant!r} (wrong KEK or tampered)') from exc
            if len(dek) != 32:
                raise VaultCryptoError('Unwrapped DEK has invalid length')
            return dek

        if not create:
            raise VaultCryptoError(f'Wrapped DEK missing for tenant {tenant!r}')

        dek = os.urandom(32)
        nonce = os.urandom(12)
        wrapped = aes_kek.encrypt(nonce, dek, _dek_aad(tenant))
        _atomic_write_json(wrap_path, {
            'format': DEK_WRAP_FORMAT,
            'v': 1,
            'tenant': tenant,
            'nonce': _b64e(nonce),
            'wrapped_dek': _b64e(wrapped),
            'created_at': datetime.now(timezone.utc).isoformat(),
        })
        return dek


def is_encrypted_envelope(data: Any) -> bool:
    return isinstance(data, dict) and data.get('enc') == ENVELOPE_FORMAT


def encrypt_oauth_token(tenant: str, cred_id: str, payload: dict, vault_dir: Path) -> dict:
    """Encrypt an OAuth token payload using the tenant's wrapped DEK (AES-256-GCM)."""
    kek = load_kek(vault_dir)
    if kek is None:
        return payload
    dek = _get_or_create_tenant_dek(tenant, vault_dir, kek, create=True)
    nonce = os.urandom(12)
    plaintext = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('utf-8')
    ct = AESGCM(dek).encrypt(nonce, plaintext, _token_aad(tenant, cred_id))
    return {
        'enc': ENVELOPE_FORMAT,
        'v': 1,
        'tenant': tenant,
        'cred_id': cred_id,
        'nonce': _b64e(nonce),
        'ct': _b64e(ct),
    }


def decrypt_oauth_token(tenant: str, cred_id: str, raw_data: dict, vault_dir: Path) -> dict:
    """Decrypt an AES-256-GCM OAuth token envelope. Fails closed on any mismatch or tamper."""
    if not is_encrypted_envelope(raw_data):
        return raw_data
    kek = load_kek(vault_dir)
    if kek is None:
        raise VaultCryptoError(
            f'Encrypted OAuth token for {tenant}/{cred_id} cannot be decrypted without VAULT_KEK_PATH'
        )
    if raw_data.get('tenant') != tenant or raw_data.get('cred_id') != cred_id:
        raise VaultCryptoError(
            f'Envelope identity mismatch: expected {tenant}/{cred_id}, '
            f'got {raw_data.get("tenant")}/{raw_data.get("cred_id")}'
        )
    dek = _get_or_create_tenant_dek(tenant, vault_dir, kek, create=False)
    nonce = _b64d(raw_data.get('nonce', ''))
    ct = _b64d(raw_data.get('ct', ''))
    try:
        plaintext = AESGCM(dek).decrypt(nonce, ct, _token_aad(tenant, cred_id))
    except InvalidTag as exc:
        raise VaultCryptoError(
            f'AES-256-GCM authentication failed for {tenant}/{cred_id} (wrong tenant key or tampered ciphertext)'
        ) from exc
    try:
        parsed = json.loads(plaintext.decode('utf-8'))
    except Exception as exc:
        raise VaultCryptoError(f'Decrypted payload is not valid JSON: {exc}') from exc
    if not isinstance(parsed, dict):
        raise VaultCryptoError('Decrypted OAuth token payload must be a JSON object')
    return parsed


def backup_legacy_plaintext(token_path: Path) -> Path:
    """Copy a legacy plaintext token file to `<file>.bak-<UTCstamp>` before migration.

    Never overwrites an existing backup and never deletes the original. A backup that already
    holds these exact bytes is enough: a migration that keeps failing must not add one each time.
    """
    raw_bytes = token_path.read_bytes()
    for earlier in token_path.parent.glob(f'{glob.escape(token_path.name)}.bak-*'):
        try:
            if earlier.read_bytes() == raw_bytes:
                return earlier
        except OSError:
            continue
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    candidate = Path(f'{token_path}.bak-{stamp}')
    seq = 1
    while candidate.exists():
        candidate = Path(f'{token_path}.bak-{stamp}-{seq}')
        seq += 1
    fd = os.open(str(candidate), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(raw_bytes)
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        raise
    _chmod_0600(candidate)
    if candidate.read_bytes() != raw_bytes:
        raise VaultCryptoError(f'Legacy plaintext backup verification failed for {candidate}')
    return candidate


def read_oauth_token_file(
    tenant: str,
    cred_id: str,
    token_path: Path,
    vault_dir: Path,
    *,
    auto_migrate: bool = True,
) -> dict:
    """Read and decrypt a per-tenant OAuth token file.

    If the file holds legacy plaintext and a host KEK is active, automatically
    preserves a `.bak-<stamp>` backup and atomically migrates the file to
    AES-256-GCM ciphertext.
    """
    if not token_path.is_file():
        return {}
    try:
        raw_data = json.loads(token_path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise VaultCryptoError(f'Cannot parse OAuth token file {token_path}: {exc}') from exc
    if not isinstance(raw_data, dict):
        raise VaultCryptoError(f'Invalid OAuth token object in {token_path}')

    if is_encrypted_envelope(raw_data):
        return decrypt_oauth_token(tenant, cred_id, raw_data, vault_dir)

    if auto_migrate and raw_data and load_kek(vault_dir) is not None:
        try:
            backup_legacy_plaintext(token_path)
            encrypted = encrypt_oauth_token(tenant, cred_id, raw_data, vault_dir)
            _atomic_write_json(token_path, encrypted)
        except OSError as exc:
            # the sign-in itself is readable and unchanged: use it, encrypt it another time
            logger.warning('[vault] %s/%s not encrypted yet, the vault cannot be written (%s)',
                           tenant, cred_id, exc.__class__.__name__)
    return raw_data


def _may_be_replaced(tenant: str, cred_id: str, token_path: Path, vault_dir: Path) -> bool:
    """True only for an empty entry or one that opens with the current data key."""
    try:
        existing = json.loads(token_path.read_text(encoding='utf-8'))
        if existing == {}:
            return True
        if not is_encrypted_envelope(existing):
            return False
        decrypt_oauth_token(tenant, cred_id, existing, vault_dir)
    except (VaultCryptoError, ValueError, TypeError):
        return False
    return True


def write_oauth_token_file(
    tenant: str,
    cred_id: str,
    payload: dict,
    token_path: Path,
    vault_dir: Path,
) -> Path:
    """Atomically write a per-tenant OAuth token file (AES-256-GCM when KEK is active).

    With encryption active, an existing file that is legacy plaintext, damaged, or does not
    open with the current data key is copied to `<file>.bak-<stamp>` before it is replaced.
    """
    kek = load_kek(vault_dir)
    if kek is None:
        _atomic_write_json(token_path, payload)
        return token_path
    try:
        if token_path.is_file() and not _may_be_replaced(tenant, cred_id, token_path, vault_dir):
            backup_legacy_plaintext(token_path)
        _atomic_write_json(token_path, encrypt_oauth_token(tenant, cred_id, payload, vault_dir))
    except OSError as exc:
        raise VaultCryptoError(f'The vault cannot be written ({exc.__class__.__name__}): {vault_dir}') from exc
    return token_path

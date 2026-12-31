"""
Credential Vault Service — unified key management and OAuth token storage.

Single source of truth for ALL API keys, OAuth tokens, and service credentials.
Replaces the fragmented .platform-keys.env / .openclaw-keys.env / admin ai-config system.

Architecture:
  - Platform catalog (platform-credentials.json) defines known credential types
  - Installed plugins add credentials via plugin.json "credentials" array
  - Per-client vault (vault/credentials.json) stores actual values
  - Sync engine pushes credentials to consumers (openclaw.json, plugin .env files, etc.)
"""
import fcntl
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import requests

from services import host_broker

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Paths — install-mode aware (Docker / Pinokio / npm)
# ---------------------------------------------------------------------------
def _platform_config_dir() -> Path:
    """Resolve the platform config directory based on install mode.

    Order of precedence:
      1. PLATFORM_CONFIG_DIR env var (explicit override — set by Pinokio
         install.js, npm postinstall, or a multi-tenant operator's compose env)
      2. $XDG_CONFIG_HOME/openvoiceui — XDG standard for desktop installs
      3. Current working directory — last-resort fallback for dev/test

    All platform-level config files (platform-credentials.json,
    .platform-oauth.env, .platform-keys.env, etc.) are located here.
    """
    explicit = os.getenv('PLATFORM_CONFIG_DIR', '').strip()
    if explicit:
        return Path(explicit)
    xdg_config = Path(os.getenv('XDG_CONFIG_HOME', str(Path.home() / '.config')))
    xdg_path = xdg_config / 'openvoiceui'
    if xdg_path.is_dir():
        return xdg_path
    return Path.cwd()


_PLATFORM_CONFIG_DIR = _platform_config_dir()
_TENANT_SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')


def resolve_vault_tenant(*, allow_default: bool = False) -> Optional[str]:
    """Canonical server-side tenant resolver shared by vault routes & MCP proxy.

    Resolves DOMAIN FIRST (matching all existing stored vault keys so no
    previously encrypted key can ever become unreadable when DOMAIN and
    JAMBOT_TENANT differ), falling back to JAMBOT_TENANT then VAULT_USERNAME
    only when DOMAIN is absent or not a *.jam-bot.com host.
    Returns 'default' ONLY when allow_default=True (single-user local mode);
    MCP proxy calls with allow_default=False so unbound containers fail closed.
    """
    domain = (os.getenv('DOMAIN') or '').strip().lower()
    if domain and '.jam-bot.com' in domain:
        slug = domain.split('.', 1)[0].strip()
        if _TENANT_SLUG_RE.fullmatch(slug):
            return slug
    for env_name in ('JAMBOT_TENANT', 'VAULT_USERNAME'):
        raw = (os.getenv(env_name) or '').strip().lower()
        if raw and _TENANT_SLUG_RE.fullmatch(raw):
            return raw
    return 'default' if allow_default else None
_PLATFORM_CATALOG_PATH = _PLATFORM_CONFIG_DIR / 'platform-credentials.json'
_PLATFORM_OAUTH_PATH = _PLATFORM_CONFIG_DIR / 'platform-oauth.json'  # legacy
_PLATFORM_OAUTH_ENV = _PLATFORM_CONFIG_DIR / '.platform-oauth.env'   # Phase 1.5
from services.paths import clients_root as _clients_root, PLUGIN_DIR as _PLUGINS_DIR
_CLIENTS_DIR = _clients_root() or Path('/nonexistent-ovu-clients-root')
_OPENCLAW_CONFIG_PATH = Path('/app/runtime/openclaw.json')

# Inside container, vault is mounted at /app/runtime/vault
# which maps to <OVU_CLIENTS_ROOT>/<user>/vault on the host
_RUNTIME_VAULT_DIR = Path('/app/runtime/vault')

# Fallback paths for local / dev mode. NEVER a shared dir: hosted tenant
# containers have no OVU_CLIENTS_ROOT mount, and the old '/tmp/vault-clients' fallback was
# writable by the terminal's sandbox user, which could pre-plant the compose env
# file and its '.vault-tmp' name as a symlink so a credential save wrote the key
# plus sandbox-chosen lines into /app/server.py (review 2 of PR #597, H-A). The
# fallback is now a server-private 0700 dir; an override must be private too.
if not _CLIENTS_DIR.exists():
    from services.private_dir import is_private_dir, private_subdir
    _override = os.getenv('VAULT_CLIENTS_DIR', '').strip()
    if _override and is_private_dir(_override):
        _CLIENTS_DIR = Path(_override)
    else:
        _CLIENTS_DIR = private_subdir('vault-clients')
if not _PLATFORM_CATALOG_PATH.exists():
    _alt_path = os.getenv('VAULT_CATALOG_PATH', '').strip()
    if _alt_path:
        _alt = Path(_alt_path)
        if _alt.is_file():
            _PLATFORM_CATALOG_PATH = _alt


def _load_platform_oauth_env():
    """Load .platform-oauth.env into os.environ if it exists.

    In Docker mode, the compose `env_file:` mount loads this file already
    and `os.environ.setdefault` is a no-op (we don't override what compose
    set). In Pinokio/npm mode, the file isn't auto-loaded by anything, so
    this function does the loading.

    Silent no-op when the file is missing — OAuth is opt-in.
    Comments and blank lines are ignored. Quoted values are unquoted.
    """
    path = _PLATFORM_OAUTH_ENV
    try:
        if not path.is_file():
            return
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith('#'):
                continue
            if '=' not in line:
                continue
            k, v = line.split('=', 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k:
                os.environ.setdefault(k, v)
    except (PermissionError, OSError) as exc:
        logger.warning(f"[vault] Cannot read {path}: {exc}")


_load_platform_oauth_env()


def _is_oauth_platform_configured(catalog_entry: dict) -> bool:
    """Check whether the platform operator has registered an OAuth app for
    this credential. Returns True for non-OAuth credentials (no operator
    setup needed). For OAuth, requires both client_id and client_secret
    env vars to be set and non-empty.

    Convention: provider 'google' looks for GOOGLE_OAUTH_CLIENT_ID and
    GOOGLE_OAUTH_CLIENT_SECRET. Provider 'facebook' uses
    FACEBOOK_OAUTH_APP_ID + FACEBOOK_OAUTH_APP_SECRET (Facebook's preferred
    naming). Custom var names can be specified in the catalog entry's
    `oauth.client_id_env` / `oauth.client_secret_env` if needed.
    """
    if catalog_entry.get('type') != 'oauth2':
        return True
    oauth = catalog_entry.get('oauth', {}) or {}
    provider = oauth.get('provider', '').strip().lower()
    if not provider:
        return False
    cid_var = oauth.get('client_id_env') or f'{provider.upper()}_OAUTH_CLIENT_ID'
    csec_var = oauth.get('client_secret_env') or f'{provider.upper()}_OAUTH_CLIENT_SECRET'
    cid = (os.environ.get(cid_var, '') or
           os.environ.get(f'{provider.upper()}_OAUTH_APP_ID', '')).strip()
    csec = (os.environ.get(csec_var, '') or
            os.environ.get(f'{provider.upper()}_OAUTH_APP_SECRET', '')).strip()
    if not (cid and csec):
        return False
    if oauth.get('redirect') == 'relay':        # comes back over the shared address: that has to be complete as well
        from services.connectors import load_relay_signing_key, relay_base_url
        return not relay_base_url() or load_relay_signing_key() is not None
    return True


# ---------------------------------------------------------------------------
# JSONC parser — string-aware so URLs and other // inside strings are preserved
# ---------------------------------------------------------------------------
def _parse_jsonc(text: str) -> dict:
    """Parse JSONC / JS object literal — JSON plus:
      - // and /* */ comments
      - trailing commas before } or ]
      - unquoted identifier keys (e.g., `agents: {` instead of `"agents": {`)

    Walks character-by-character so comment markers and key-quoting regexes
    only apply OUTSIDE of string literals (so URLs like "postgresql://..."
    and string values like "foo: bar" aren't touched).
    """
    out = []
    i = 0
    n = len(text)
    in_string = False
    escape = False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if escape:
                escape = False
            elif c == '\\':
                escape = True
            elif c == '"':
                in_string = False
            i += 1
            continue
        # Not in a string
        if c == '"':
            in_string = True
            out.append(c)
            i += 1
        elif c == '/' and i + 1 < n and text[i + 1] == '/':
            # Line comment — skip to newline
            while i < n and text[i] != '\n':
                i += 1
        elif c == '/' and i + 1 < n and text[i + 1] == '*':
            # Block comment — skip to closing */
            i += 2
            while i + 1 < n and not (text[i] == '*' and text[i + 1] == '/'):
                i += 1
            i += 2  # skip the */
        else:
            out.append(c)
            i += 1
    stripped = ''.join(out)

    # Quote unquoted identifier keys. Matches `identifier:` at the start
    # of a line (after whitespace or `{` or `,`), followed by a colon.
    # Only rewrites when the identifier is NOT already in quotes.
    # (?<![\"\w]) ensures we don't eat part of a larger identifier/string.
    stripped = re.sub(
        r'([\{\,\n]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)',
        r'\1"\2"\3',
        stripped,
    )

    # Strip trailing commas before } or ]
    stripped = re.sub(r',(\s*[}\]])', r'\1', stripped)
    return json.loads(stripped)


def _safe_exists(path: Path) -> bool:
    """Path.exists() that returns False on PermissionError instead of raising.
    Needed because stat() requires directory search permission on every
    ancestor, which fails when openvoiceui container tries to stat paths
    under <clients-root>/<user>/openclaw/ (chmod 700 mike:mike).
    """
    try:
        return path.is_file()
    except (PermissionError, OSError):
        return False


def _read_json(path: Path) -> dict:
    """Read a JSON or JSONC file. Tries plain JSON first for speed/safety,
    falls back to JSONC only if plain JSON fails (e.g., openclaw.json with
    comments). Vault credential files are pure JSON so they take the fast path.
    Returns {} on any error (missing file, permission denied, parse error).
    """
    if not _safe_exists(path):
        return {}
    try:
        text = path.read_text()
        if not text.strip():
            return {}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return _parse_jsonc(text)
    except (PermissionError, OSError) as exc:
        logger.warning(f"Cannot read {path}: {exc}")
        return {}
    except Exception as exc:
        logger.error(f"Failed to read {path}: {exc}")
        return {}


def _write_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def _write_json_inplace(path: Path, data: dict):
    """Write JSON in place (same inode) — required for single-file bind mounts.

    openclaw.json reaches this container as a single-file docker bind; a
    tmp+rename there fails with EBUSY, and even where it succeeds it swaps the
    inode so the change never reaches the host file the openclaw container
    watches. One serialized write + fsync keeps the mount intact.
    """
    serialized = json.dumps(data, indent=2)
    with open(path, 'w') as fh:
        fh.write(serialized)
        fh.flush()
        os.fsync(fh.fileno())


def _mask_key(key: str) -> str:
    """Mask an API key for display: show first 6 and last 4 chars."""
    if not key or len(key) < 12:
        return '***' if key else ''
    return key[:6] + '...' + key[-4:]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Vault paths per client
# ---------------------------------------------------------------------------
def _vault_dir(username: str) -> Path:
    """
    Get vault directory for a client.
    Inside container: /app/runtime/vault (mounted from <clients-root>/<user>/vault)
    On host: <clients-root>/<user>/vault
    """
    if _RUNTIME_VAULT_DIR.exists():
        return _RUNTIME_VAULT_DIR
    return _CLIENTS_DIR / username / 'vault'


def _vault_creds_path(username: str) -> Path:
    return _vault_dir(username) / 'credentials.json'


def _vault_oauth_dir(username: str) -> Path:
    return _vault_dir(username) / 'oauth'


def _vault_oauth_path(username: str, provider: str) -> Path:
    return _vault_oauth_dir(username) / f'{provider}.json'


@contextmanager
def _oauth_refresh_lock(username: str, cred_id: str):
    """Per-tenant, per-credential exclusive fcntl.flock preventing concurrent
    refresh-token rotation races (e.g. Intuit QuickBooks invalid_grant)."""
    oauth_dir = _vault_oauth_dir(username)
    oauth_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r'[^A-Za-z0-9_.-]+', '_', cred_id or 'default')
    lock_path = oauth_dir / f'.{safe_id}.lock'
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_oauth_token(username: str, cred_id: str, *, auto_migrate: bool = False) -> dict:
    """Read + decrypt a per-tenant OAuth token (fail-closed on crypto errors).

    Defaults to `auto_migrate=False` so read-only callers outside
    `_oauth_refresh_lock` NEVER write to disk or race a concurrent refresh.
    """
    token_path = _vault_oauth_path(username, cred_id)
    if not _safe_exists(token_path):
        return {}
    from services.vault_crypto import VaultCryptoError, read_oauth_token_file
    try:
        return read_oauth_token_file(
            username,
            cred_id,
            token_path,
            _vault_dir(username),
            auto_migrate=auto_migrate,
        )
    except VaultCryptoError as exc:
        logger.error('[vault] Failed to decrypt OAuth token %s/%s: %s', username, cred_id, exc)
        return {}
    except OSError as exc:      # decrypting takes a lock file, which a read-only disk does not give
        logger.error('[vault] Cannot open OAuth token %s/%s (%s)', username, cred_id, exc.__class__.__name__)
        return {}


def _needs_plaintext_migration(username: str, cred_id: str) -> bool:
    """True when the on-disk token file is legacy plaintext and a host KEK is active."""
    token_path = _vault_oauth_path(username, cred_id)
    if not _safe_exists(token_path):
        return False
    from services.vault_crypto import VaultCryptoError, is_encrypted_envelope, load_kek
    try:
        if load_kek(_vault_dir(username)) is None:
            return False
        raw = json.loads(token_path.read_text(encoding='utf-8'))
    except (VaultCryptoError, OSError, ValueError):
        return False
    return isinstance(raw, dict) and bool(raw) and not is_encrypted_envelope(raw)


def _migrate_oauth_token_locked(username: str, cred_id: str) -> dict:
    """Migrate a legacy plaintext token to AES-256-GCM strictly inside _oauth_refresh_lock.

    Re-reads inside the lock so a concurrent refresh rotation is never overwritten.
    """
    with _oauth_refresh_lock(username, cred_id):
        return _read_oauth_token(username, cred_id, auto_migrate=True)


def _write_oauth_token(username: str, cred_id: str, token_file: dict) -> Path:
    """Encrypt (when KEK is active) + atomically write a per-tenant OAuth token."""
    from services.vault_crypto import write_oauth_token_file
    token_path = _vault_oauth_path(username, cred_id)
    return write_oauth_token_file(
        username,
        cred_id,
        token_file,
        token_path,
        _vault_dir(username),
    )


# ---------------------------------------------------------------------------
# Container restart (Phase 1.5 Cycle A)
# ---------------------------------------------------------------------------
import threading

# Debounce window for credential-triggered restarts. Multiple writes within
# this window collapse into a single restart.
_RESTART_DEBOUNCE_SECONDS = 5.0

# Active debounce timers keyed by container name.
_restart_timers: dict[str, threading.Timer] = {}
_restart_lock = threading.Lock()


# SEC-059 (2026-10-14): restarts go through the host broker (:5200) instead of a
# docker.sock mounted into this container. Frozen at import on purpose: the container's
# env is fixed at exec, and the migration script's P2 gate reads this attribute to decide
# whether THIS running container will use the broker before it takes the socket away.
#   RESTART_VIA_BROKER=1        -> broker (services/host_broker.py)
#   VAULT_RESTART_VIA_DOCKER=1  -> legacy in-container docker subprocess (explicit opt-in)
#   neither                     -> legacy path + a loud warning naming both flags
RESTART_VIA_BROKER = host_broker.via_broker()

# Last outcome per container, so a status endpoint can show whether the restart that a
# credential save scheduled actually happened (the save's HTTP response returns before
# the 5 s debounce fires, so the save itself cannot carry the verdict).
_restart_outcomes: dict[str, dict] = {}


def _record_restart_outcome(container_name: str, ok: bool, detail: str, mode: str):
    _restart_outcomes[container_name] = {
        'ok': ok, 'detail': detail, 'mode': mode,
        'at': datetime.now(timezone.utc).isoformat(),
    }


def last_restart_outcome(container_name: str) -> Optional[dict]:
    return _restart_outcomes.get(container_name)


def _restart_via_broker(service: str, username: str, container_name: str) -> bool:
    """POST /restart/<service>/<tenant> on the host broker. True only when the broker
    answered ok. Every failure is logged at ERROR with the reason — a credential save
    whose restart did not happen must never look like one that did."""
    logger.info(f"[vault] Asking host broker to recreate {container_name} (new credentials)...")
    try:
        res = host_broker.restart_container(service, username)
    except host_broker.BrokerError as exc:
        if exc.status == 0 and (service == 'openvoiceui' or getattr(exc, 'outcome_unknown', False)):
            # Recreating openvoiceui-<t> recreates THIS process; the broker's answer can
            # only reach the new one. Unknown is not success — say so, and point at the
            # instrument that can tell (docker inspect .Created on the host).
            msg = (f"no answer from the broker while it was recreating {container_name}; "
                   f"outcome UNKNOWN — verify with `docker inspect -f "
                   f"'{{{{.Created}}}}' {container_name}` on the host: {exc}")
            logger.warning(f"[vault] {msg}")
            _record_restart_outcome(container_name, False, msg, 'broker')
            return False
        msg = (f"RESTART DID NOT HAPPEN for {container_name}: {exc} — the saved credential "
               f"is on disk but the agent is still running with the old values")
        logger.error(f"[vault] {msg}")
        _record_restart_outcome(container_name, False, msg, 'broker')
        return False
    logger.info(f"[vault] {container_name} recreated via host broker: created={res.get('created')} "
                f"jambot-shared={res.get('jambot_shared')}")
    _record_restart_outcome(container_name, True, f"created={res.get('created')}", 'broker')
    return True


def _restart_via_docker_subprocess(service: str, username: str, container_name: str) -> bool:
    """Legacy Phase 1.5 path: this container holds /var/run/docker.sock and runs compose
    itself. Kept ONLY behind VAULT_RESTART_VIA_DOCKER=1 (and as the un-flagged default
    until the fleet is on the broker). On JamBot the socket is being removed (SEC-059)."""
    import subprocess
    compose_file = _CLIENTS_DIR / username / 'compose' / 'docker-compose.yml'
    env_file = _CLIENTS_DIR / username / 'compose' / '.env'
    if not compose_file.is_file():
        msg = f"compose file not found: {compose_file}"
        logger.error(f"[vault] {msg}")
        _record_restart_outcome(container_name, False, msg, 'docker')
        return False

    cmd = [
        'docker', 'compose',
        '-f', str(compose_file),
        '--env-file', str(env_file),
        'up', '-d', '--force-recreate', '--no-deps',
        service,
    ]
    logger.info(f"[vault] Recreating {container_name} to apply new credentials...")
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode == 0:
            logger.info(f"[vault] {container_name} recreated successfully")
            # Reconnect shared network (compose up -d disconnects cross-project networks)
            try:
                subprocess.run(
                    ['docker', 'network', 'connect', 'jambot-shared', container_name],
                    capture_output=True, text=True, timeout=10,
                )
            except Exception:
                pass
            _record_restart_outcome(container_name, True, 'compose up rc=0', 'docker')
            return True
        msg = (f"docker compose up failed for {container_name}: "
               f"stdout={result.stdout} stderr={result.stderr}")
    except subprocess.TimeoutExpired:
        msg = f"docker compose up timed out for {container_name}"
    except Exception as exc:
        msg = f"Failed to recreate {container_name}: {exc}"
    logger.error(f"[vault] {msg}")
    _record_restart_outcome(container_name, False, msg, 'docker')
    return False


def _do_restart_container(container_name: str) -> bool:
    """Recreate a compose-managed container (openclaw / openvoiceui) to pick
    up new env_file values. Must be a RECREATE, not a plain restart — Docker
    only loads env_file: values at container creation time.

    SEC-059: with RESTART_VIA_BROKER=1 this is a request to the host broker,
    which binds the caller to its own tenant and runs the same compose command on
    the host; the container holds no docker socket. VAULT_RESTART_VIA_DOCKER=1
    keeps the legacy in-container subprocess. See services/host_broker.py.

    Plugin containers (e.g. hermes-<user>) are NOT handled here — the vault
    syncs to them via the provisioning service (_sync_to_plugin_via_provision_service)
    which owns plugin file writes + restart in one HTTP call.

    Called by the debounce timer; do not call directly. Returns True only when
    the recreate is known to have happened.
    """
    if '-' not in container_name:
        logger.error(f"[vault] Unexpected container name format: {container_name}")
        return False
    service, username = container_name.split('-', 1)
    if service not in ('openclaw', 'openvoiceui'):
        logger.error(
            f"[vault] _do_restart_container only handles openclaw/openvoiceui, "
            f"got {container_name}"
        )
        return False

    try:
        mode = host_broker.restart_mode()
        if mode == 'broker':
            return _restart_via_broker(service, username, container_name)
        if mode == 'legacy-docker':
            logger.warning(
                f"[vault] SEC-059: neither RESTART_VIA_BROKER=1 nor VAULT_RESTART_VIA_DOCKER=1 "
                f"is set — recreating {container_name} through the legacy in-container docker "
                f"path. Set RESTART_VIA_BROKER=1 once the host broker token is minted."
            )
        return _restart_via_docker_subprocess(service, username, container_name)
    finally:
        with _restart_lock:
            _restart_timers.pop(container_name, None)


def _schedule_container_restart(container_name: str):
    """Schedule a debounced restart of the given container. If another
    schedule call comes in within _RESTART_DEBOUNCE_SECONDS, the earlier
    timer is cancelled and replaced. This collapses rapid credential
    writes into a single restart at the end."""
    with _restart_lock:
        existing = _restart_timers.get(container_name)
        if existing is not None:
            existing.cancel()
        timer = threading.Timer(_RESTART_DEBOUNCE_SECONDS, _do_restart_container, args=[container_name])
        timer.daemon = True
        timer.start()
        _restart_timers[container_name] = timer
        logger.info(f"[vault] Scheduled restart of {container_name} in {_RESTART_DEBOUNCE_SECONDS}s")


def restart_container_now(container_name: str) -> bool:
    """Immediately recreate a container (bypasses the debounce). Used for
    explicit 'Apply now' API calls if we add one later. Returns True on success."""
    with _restart_lock:
        existing = _restart_timers.get(container_name)
        if existing is not None:
            existing.cancel()
            _restart_timers.pop(container_name, None)
    return _do_restart_container(container_name)


# ---------------------------------------------------------------------------
# Platform catalog
# ---------------------------------------------------------------------------
_catalog_cache: Optional[dict] = None
_catalog_mtime: float = 0

# Built-in one-click connectors shipped with the app (Supabase, GitHub, Netlify).
# They live in the repo so the feature lands with the code that serves it; the
# operator's platform-credentials.json still wins on any id it also defines.
_BUILTIN_CATALOG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'connectors-catalog.json'


def _builtin_catalog() -> list[dict]:
    try:
        data = json.loads(_BUILTIN_CATALOG_PATH.read_text())
    except (OSError, ValueError) as exc:
        logger.warning(f"[vault] built-in connector catalog unreadable: {exc}")
        return []
    return [c for c in data.get('credentials', []) if isinstance(c, dict) and c.get('id')]


def get_platform_catalog() -> list[dict]:
    """Load platform credential catalog (cached, reloads on file change), with
    the built-in connectors appended for any id the platform file lacks."""
    global _catalog_cache, _catalog_mtime
    try:
        mtime = _PLATFORM_CATALOG_PATH.stat().st_mtime
    except OSError:
        mtime = -1.0  # no platform file (local/Pinokio): built-ins still apply
    if _catalog_cache is not None and mtime == _catalog_mtime:
        return _catalog_cache
    data = _read_json(_PLATFORM_CATALOG_PATH) if mtime >= 0 else {}
    platform = list(data.get('credentials', []))
    have = {c.get('id') for c in platform}
    platform.extend(c for c in _builtin_catalog() if c['id'] not in have)
    _catalog_cache = platform
    _catalog_mtime = mtime
    return _catalog_cache


def get_catalog_credential(cred_id: str) -> Optional[dict]:
    """Get a single credential definition from the platform catalog."""
    for c in get_platform_catalog():
        if c['id'] == cred_id:
            return c
    return None


# ---------------------------------------------------------------------------
# Plugin credentials — merge installed plugins' declared credentials
# ---------------------------------------------------------------------------
def get_plugin_credentials() -> list[dict]:
    """Collect credentials declared by installed plugins."""
    result = []
    if not _PLUGINS_DIR.exists():
        return result
    for plugin_dir in _PLUGINS_DIR.iterdir():
        if not plugin_dir.is_dir():
            continue
        manifest_path = plugin_dir / 'plugin.json'
        if not manifest_path.exists():
            continue
        try:
            manifest = json.loads(manifest_path.read_text())
        except Exception:
            continue
        plugin_id = manifest.get('id', plugin_dir.name)
        for cred in manifest.get('credentials', []):
            cred_copy = dict(cred)
            cred_copy['_plugin_id'] = plugin_id
            cred_copy['_plugin_name'] = manifest.get('name', plugin_id)
            result.append(cred_copy)
    return result


# ---------------------------------------------------------------------------
# Merged credential catalog — platform + plugins
# ---------------------------------------------------------------------------
def get_merged_catalog() -> list[dict]:
    """
    Merge platform catalog with plugin credentials.
    Plugin credentials with "extend": true add consumers to existing entries.
    Plugin credentials without extend add new entries.
    """
    platform = [dict(c) for c in get_platform_catalog()]
    by_id = {c['id']: c for c in platform}

    for pcred in get_plugin_credentials():
        cred_id = pcred['id']
        if pcred.get('extend') and cred_id in by_id:
            # Merge consumers into existing platform credential
            existing = by_id[cred_id]
            for consumer_name, consumer_cfg in pcred.get('consumers', {}).items():
                existing.setdefault('consumers', {})[consumer_name] = consumer_cfg
            # Track which plugin added this consumer
            existing.setdefault('_extended_by', []).append(pcred.get('_plugin_name', ''))
        elif cred_id not in by_id:
            # New credential from plugin
            by_id[cred_id] = pcred
            platform.append(pcred)
        else:
            # Same ID, not extend — merge consumers only
            existing = by_id[cred_id]
            for consumer_name, consumer_cfg in pcred.get('consumers', {}).items():
                existing.setdefault('consumers', {})[consumer_name] = consumer_cfg

    return platform


# ---------------------------------------------------------------------------
# Per-client vault CRUD
# ---------------------------------------------------------------------------
def ensure_vault(username: str):
    """Create vault directory structure for a client."""
    vdir = _vault_dir(username)
    vdir.mkdir(parents=True, exist_ok=True)
    _vault_oauth_dir(username).mkdir(parents=True, exist_ok=True)
    creds_path = _vault_creds_path(username)
    if not creds_path.exists():
        with _vault_lock(username):
            if not creds_path.exists():
                _write_json(creds_path, {
                    'version': 1,
                    'updated': _now_iso(),
                    'credentials': {},
                })
    # Permissions: owner read/write only
    try:
        os.chmod(str(vdir), 0o700)
        os.chmod(str(creds_path), 0o600)
    except OSError:
        pass


@contextmanager
def _vault_lock(username: str):
    """One writer at a time for the vault file, across threads and processes (flock on the vault folder, so no extra
    file is made). Hold it around a read-change-write only: never around a network call, never twice in a thread."""
    vdir = _vault_dir(username)
    vdir.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(vdir), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def read_vault(username: str) -> dict:
    """Read a client's credential vault."""
    return _read_json(_vault_creds_path(username))


def _write_vault(username: str, vault: dict):
    """Write a client's credential vault."""
    vault['updated'] = _now_iso()
    _write_json(_vault_creds_path(username), vault)


def get_credential_value(username: str, cred_id: str) -> Optional[str]:
    """Get the raw value of a credential from the vault."""
    vault = read_vault(username)
    entry = vault.get('credentials', {}).get(cred_id)
    if not entry:
        return None
    return entry.get('value', '')


def get_credential_fields(username: str, cred_id: str) -> Optional[dict]:
    """Get multi-field credential values (for basic_auth, multi_field types)."""
    vault = read_vault(username)
    entry = vault.get('credentials', {}).get(cred_id)
    if not entry:
        return None
    return entry.get('fields', {})


def set_credential(username: str, cred_id: str, value: str = None,
                   fields: dict = None, source: str = 'user',
                   validation: dict = None, meta: dict = None) -> set[str]:
    """
    Set a credential value in the vault, then sync to consumers and schedule
    a restart of affected containers so the new env values take effect.

    Args:
        username: Client username
        cred_id: Credential ID from catalog
        value: For single-key credentials
        fields: For multi-field credentials (e.g. {"login": "x", "password": "y"})
        source: "platform", "user", "plugin" or "oauth" (filled by a connector)
        validation: verdict record from a credential validator (no secrets) —
            written in the same vault write, so a saved value and the verdict
            about it never disagree
        meta: extra non-secret keys to keep on the entry (e.g. oauth_project)

    Returns: set of container names that will be restarted. Caller can use
        this to inform the user that the agent is restarting.

    Raises NotOneSetting, with nothing stored, for a value that would become more than one setting in an env file.
    """
    if not saves_as_one_setting(cred_id, value, fields):
        raise NotOneSetting(NOT_ONE_SETTING)
    cat = next((c for c in get_merged_catalog() if c['id'] == cred_id), None)
    with _vault_lock(username):
        vault = read_vault(username)
        creds = vault.setdefault('credentials', {})

        entry = creds.get(cred_id, {})
        if cat and source != 'platform':
            new_vars = _env_vars_for_credential(cat, value or '', fields or {})
            _take_back(vault, cred_id, entry, new_vars)
            _note_before(username, cat, entry, new_vars)
        entry['updated'] = _now_iso()
        entry['source'] = source
        entry.pop('host_told', None)     # that was about the save before this one

        if value is not None:
            entry['value'] = value
        if fields is not None:
            # MERGE, never replace (2026-09-26). The admin page sends only the boxes that have
            # text in them, and the route drops masked '***' values: "not sent" means UNCHANGED.
            # Replacing wiped every other field of a multi-field credential. A client re-saving
            # only his Supabase secret key lost the project URL and publishable key saved minutes
            # earlier. Fields in this save win; fields not in it are kept.
            entry['fields'] = {**(entry.get('fields') or {}), **fields}
        if validation is not None:
            entry['validation'] = validation
        if meta:
            entry.update({k: v for k, v in meta.items()
                          if k not in ('value', 'fields', 'validation', 'source', 'updated',
                                       'env_undo', 'sent_to', 'host_wrote', 'platform_saved')})

        creds[cred_id] = entry
        _write_vault(username, vault)

    # Sync to consumers — this writes env vars to the per-client env files
    # and returns the set of containers that need to be restarted.
    to_restart = sync_credential(username, cred_id)
    _tell_host_if_not_delivered(username, cred_id)

    # Schedule debounced restart so rapid successive writes collapse.
    for container_name in to_restart:
        _schedule_container_restart(container_name)

    return to_restart


def delete_credential(username: str, cred_id: str):
    """Remove a credential from the vault (custom credentials only)."""
    with _vault_lock(username):
        vault = read_vault(username)
        creds = vault.get('credentials', {})
        if cred_id in creds:
            del creds[cred_id]
            _write_vault(username, vault)

    try:
        from services.mcp_connectors_proxy import notify_tools_list_changed
        notify_tools_list_changed(username, reason='credential_deleted', connector_id=cred_id)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Removing what the owner saved
#
# So that it can be taken back, an entry keeps: env_undo {consumer: {env name: {before: what the file said before the
# first save here (None: nothing; absent: not known), sha: fingerprint of what was last written}}}, sent_to (add-ons
# that took a value), host_wrote (consumers the host delivered to) and platform_saved (the platform's entry that a
# save replaced).
# ---------------------------------------------------------------------------
def _has_saved(entry: dict) -> bool:
    return bool(entry.get('value') or any((entry.get('fields') or {}).values()))


def _removable(entry: dict) -> bool:
    """Something the owner saved. What the platform put in the vault is not theirs to remove."""
    written = any('sha' in r for records in (entry.get('env_undo') or {}).values() for r in records.values())
    return bool(entry.get('custom') or _has_saved(entry) or written) and entry.get('source') != 'platform'


def _sha(value) -> str:
    """Fingerprint of a setting as a program reads it: without the one pair of quotes a line may have around it."""
    return hashlib.sha256(_unquoted(str(value)).encode()).hexdigest()


def _unquoted(raw: str) -> str:
    text = raw.strip()
    return text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in '"\'' else text


def _env_path(username: str, consumer: str) -> Path:
    return _CLIENTS_DIR / username / 'compose' / _ENV_FILES[consumer]


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _env_lines(path: Path) -> Optional[dict]:
    """Env name -> what stands behind its '='. None when the file cannot be looked at (no folder, no right, a link)."""
    if not _safe_is_dir(path.parent):
        return None
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(os.dup(fd), 'r', newline='') as f:
            text = f.read()
    except (OSError, UnicodeError):
        return None
    finally:
        os.close(fd)
    pairs = (line.strip().split('=', 1) for line in text.replace('\r\n', '\n').split('\n')
             if '=' in line and not line.strip().startswith('#'))
    return {name.strip(): raw for name, raw in pairs}


def _note_before(username: str, cat: dict, entry: dict, new_vars: dict):
    """Before a save: note what each env file says under the names this save is about to write."""
    theirs = entry.get('source') != 'platform'
    old = _env_vars_for_credential(cat, entry.get('value', ''), entry.get('fields') or {})
    if not theirs and _has_saved(entry):
        entry.setdefault('platform_saved', {k: entry[k] for k in ('value', 'fields') if k in entry})
    if not _has_saved(entry):
        entry.setdefault('sent_to', [])
    for consumer in (c for c in cat.get('consumers', {}) if c in _ENV_FILES):
        records = entry.setdefault('env_undo', {}).setdefault(consumer, {})
        lines = _env_lines(_env_path(username, consumer))
        for name, new in new_vars.items():
            had = theirs and name in old
            if not (theirs and name in records):      # what the platform wrote is noted afresh
                if had:                  # saved earlier with no note: what the file said first is not known
                    records[name] = {'sha': _sha(old[name])}
                elif lines is not None:
                    records[name] = {'before': lines.get(name)}
            if had and str(old[name]) != str(new):
                # where the app cannot write, a file may hold any value that was saved here, not only the last
                record = records.setdefault(name, {})
                record['older'] = [*(s for s in record.get('older', []) if s != _sha(old[name])), _sha(old[name])][-8:]


# ---------------------------------------------------------------------------
# Where the app cannot reach an env file (a hosted container sees only the vault), the server has to take the value out.
# The vault then keeps: not_removed {cred_id: {consumer: {since, told, names: {env name: {sha, older?, before?}}}}}
# sha/older: fingerprints of what was saved here, never a value. before: what stood there before the first save, only
# when that is known; it can be a secret and lies in the vault like every other value.
# ---------------------------------------------------------------------------
def _gone_shas(marks: dict) -> set:
    """Fingerprints of everything a mark says was removed: not to be used or shown, wherever it still turns up."""
    return {sha for mark in marks.values() for item in mark.get('names', {}).values()
            for sha in (item.get('sha'), *item.get('older', [])) if sha}


def _server_value(name: str, gone: set) -> str:
    value = os.environ.get(name, '') if name else ''
    return '' if value and gone and _sha(value) in gone else value


def _leaving_note(marks: dict) -> str:
    """What the owner reads while a removed value may still be in use. '' when there is no mark."""
    if not marks:
        return ''
    who = sorted({_PLACES[c] for c in marks if c in _PLACES})
    text = ' and '.join(who)
    note = (f'Removed from your saved logins. {text[0].upper()}{text[1:]} {"stops" if len(who) == 1 else "stop"} having '
            'it once the server has taken it out')
    return note + ('; we are told.' if all(m.get('told') for m in marks.values())
                   else '. Please ask whoever looks after your account to take it out.')


def _take_back(vault: dict, cred_id: str, entry: dict, new_vars: dict):
    """A new save before the server came: the names it writes are no longer to be taken out, and what was known
    about them goes back onto the entry, so that what stood there first is not lost."""
    marks = vault.get('not_removed', {}).get(cred_id)
    if not marks:
        return
    for consumer, mark in list(marks.items()):
        for name in set(mark['names']) & set(new_vars):
            entry.setdefault('env_undo', {}).setdefault(consumer, {})[name] = mark['names'].pop(name)
        if not mark['names']:
            del marks[consumer]
    if not marks:
        del vault['not_removed'][cred_id]


def _mark_not_removed(vault: dict, cred_id: str, away: dict):
    marks = vault.setdefault('not_removed', {}).setdefault(cred_id, {})
    for consumer, names in away.items():
        left = marks.get(consumer, {}).get('names', {})
        for name, item in names.items():
            was = left.get(name)
            if was:                  # still waiting from an earlier removal
                older = {*item.get('older', []), *was.get('older', []), was['sha']} - {item['sha']}
                item = {**was, **item, **({'older': sorted(older)} if older else {})}
                if 'before' in was:
                    item['before'] = was['before']
            left[name] = item
        marks[consumer] = {'since': _now_iso(), 'told': False, 'names': left}


def _tell_host_not_removed(username: str, cred_id: str, consumers: list) -> bool:
    since = {c: m['since'] for c, m in read_vault(username).get('not_removed', {}).get(cred_id, {}).items()
             if c in consumers}
    if not host_broker.report_key_not_removed(username, cred_id, sorted(consumers)):
        return False
    with _vault_lock(username):
        vault = read_vault(username)         # again: the owner may have saved while the host was asked
        for consumer, mark in vault.get('not_removed', {}).get(cred_id, {}).items():
            if since.get(consumer) == mark['since']:
                mark['told'] = True
        _write_vault(username, vault)
    return True


def mark_removed(username: str, cred_id: str, gone: dict) -> Optional[list]:
    """For the host, after it measured that these consumers no longer have the removed value: take their mark off.
    `gone` is {consumer: the mark's since}. Returns the consumers still marked, or None (nothing changed) when none of
    those marks is there any more in that state."""
    with _vault_lock(username):
        vault = read_vault(username)
        marks = vault.get('not_removed', {}).get(cred_id, {})
        done = [c for c, since in gone.items() if c in marks and marks[c]['since'] == since]
        if not done:
            return None
        for consumer in done:
            del marks[consumer]
        left = sorted(marks)
        if not marks:
            del vault['not_removed'][cred_id]
        path = _vault_creds_path(username)
        mode = stat.S_IMODE(path.stat().st_mode)
        _write_vault(username, vault)
        os.chmod(path, mode)
        return left


class NotRemovable(ValueError):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def _places(consumers) -> str:
    return ' and '.join(sorted({_PLACES.get(c, 'one of your add-ons') for c in consumers}))


def _still_running_with_it(changed) -> str:
    """A file is read when a program starts: until the restart the running one has the old value."""
    who = sorted({_PLACES[c.split('-', 1)[0]] for c in changed})
    if not who:
        return ''
    one = len(who) == 1
    text = ' and '.join(who)
    return (f' {text[0].upper()}{text[1:]} still {"has" if one else "have"} the old value until '
            f'{"it restarts" if one else "they restart"}, in about 15 seconds.')


def _names_to_take_out(env_vars: dict, records: dict, platform_vars: dict) -> dict:
    """For a file the app cannot look at: env name -> the fingerprints of what was saved here and what was there first."""
    names = {}
    for name in set(env_vars) | set(records):
        record = records.get(name, {})
        sha = _sha(env_vars[name]) if name in env_vars else record.get('sha')
        if not sha:
            continue
        item = {'sha': sha}
        older = sorted({*record.get('older', []), record.get('sha')} - {sha, None})
        if older:
            item['older'] = older
        if 'before' in record:
            item['before'] = record['before']
        elif name in platform_vars:
            item['before'] = str(platform_vars[name])
        names[name] = item
    return names


def remove_credential(username: str, cred_id: str) -> dict:
    """Take back a login or key the owner saved: out of the vault and out of every env file it was written to, with
    what stood there before put back. Only a line that still says what was saved here is touched.

    Returns {ok, removed, message, restarting}. removed is False when some consumer may still hold the value: with
    ok False nothing was taken out of the vault (try again), with ok True it is out of the vault but cannot be cleaned
    from here. Raises NotRemovable when there is nothing of the owner's to remove."""
    cat = next((c for c in get_merged_catalog() if c['id'] == cred_id), None)
    failed, unreachable, cleaned, changed, away = [], [], {}, set(), {}
    same_as_before = before_unknown = False
    hosted = bool(host_broker.tenant_token(username))     # a host that writes env files, and can be asked to
    with _vault_lock(username):
        vault = read_vault(username)
        creds = vault.get('credentials', {})
        entry = creds.get(cred_id) or {}
        if cat and cat.get('type') == 'oauth2':
            raise NotRemovable('This is a sign-in. Use Disconnect to remove it.', 400)
        if not cat and not entry:
            raise NotRemovable('There is no login or key with that name.', 404)
        if not _removable(entry):
            raise NotRemovable('You have not saved anything here, so there is nothing to remove.', 404)

        env_vars = {k: str(v) for k, v in _env_vars_for_credential(
            cat or {}, entry.get('value', ''), entry.get('fields') or {}).items()}
        missed = entry.get('not_delivered') or {}
        undo = entry.get('env_undo') or {}
        platform_vars = _env_vars_for_credential(
            cat or {}, (entry.get('platform_saved') or {}).get('value', ''),
            (entry.get('platform_saved') or {}).get('fields') or {})
        consumers = (cat or {}).get('consumers', {})
        for consumer in sorted((set(consumers) | set(undo)) & set(_ENV_FILES)):
            records = undo.get(consumer, {})
            path = _env_path(username, consumer)
            lines = _env_lines(path)
            if lines is None:
                # hosted: a value that "did not arrive" may have been put there by hand a moment ago, so always ask
                if (hosted or consumer not in missed or consumer in entry.get('host_wrote', [])
                        or any('sha' in r for r in records.values())):
                    if _safe_is_dir(path.parent):
                        failed.append(consumer)        # a file that will not open may open later: try again
                        continue
                    names = _names_to_take_out(env_vars, records, platform_vars)
                    if names:
                        away[consumer] = names
                continue
            edit = {}
            for name in set(env_vars) | set(records):
                if name not in lines:
                    continue
                now, record = _unquoted(lines[name]), records.get(name, {})
                saved_here = {_sha(env_vars[name]) if name in env_vars else None, record.get('sha'),
                              *record.get('older', [])}
                if _sha(now) not in saved_here:
                    continue            # not what was saved here: the server's, leave it
                before = record.get('before')
                if before is not None and _unquoted(before) == now:
                    same_as_before = True
                    continue
                before_unknown = before_unknown or 'before' not in record
                edit[name] = before     # None takes the line out
            written = _update_env_file(path, edit) if edit else False
            if written is None:
                failed.append(consumer)
                continue
            cleaned[consumer] = edit
            if written:
                changed.add(f'{consumer}-{username}')

        sent = entry.get('sent_to')
        for consumer, cfg in consumers.items():
            if consumer not in _ENV_FILES and cfg.get('type') == 'env_file' and (
                    consumer in sent if sent is not None else _named_by_installed_plugin(consumer)):
                unreachable.append(consumer)
        if not cat and not entry.get('custom') and not undo:
            unreachable.append('unknown')

        if not failed:
            platform = entry.get('platform_saved')
            if platform:
                creds[cred_id] = {**platform, 'source': 'platform', 'updated': _now_iso()}
            else:
                del creds[cred_id]
            # another login saved under the same env name may have noted this value as what stood there before
            for other in creds.values():
                for consumer, records in (other.get('env_undo') or {}).items():
                    for name, record in records.items():
                        if name in env_vars and record.get('before') is not None \
                                and _sha(record['before']) == _sha(env_vars[name]):
                            record['before'] = undo.get(consumer, {}).get(name, {}).get('before')
            if away:
                _mark_not_removed(vault, cred_id, away)
            _write_vault(username, vault)

    # This process was given its env file at start: say now what it will say after the restart.
    for name in away.get('openvoiceui', {}) if not failed else ():
        if not _server_value(name, _gone_shas({'openvoiceui': {'names': away['openvoiceui']}})):
            os.environ.pop(name, None)
    for name, before in cleaned.get('openvoiceui', {}).items():
        if name in env_vars and os.environ.get(name) == _unquoted(env_vars[name]):
            if before:
                os.environ[name] = _unquoted(before)
            else:
                os.environ.pop(name, None)

    if not failed and entry.get('platform_saved'):
        changed |= sync_credential(username, cred_id)
    for container_name in changed:
        _schedule_container_restart(container_name)

    running = _still_running_with_it(changed)
    if failed:
        return {'ok': False, 'removed': False, 'restarting': sorted(changed),
                'message': f'Not removed: {_places(failed + unreachable)} may still have it. Please try again, or ask '
                           'whoever looks after your account.'}
    try:
        from services.mcp_connectors_proxy import notify_tools_list_changed
        notify_tools_list_changed(username, reason='credential_deleted', connector_id=cred_id)
    except Exception:
        pass
    if away:
        _tell_host_not_removed(username, cred_id, list(away))
        message = _leaving_note(read_vault(username).get('not_removed', {}).get(cred_id, {}))
        if unreachable:
            who = _places(unreachable)
            message += (f' {who[0].upper()}{who[1:]} may also still have it; please ask whoever looks after your '
                        'account to take it out there.')
        return {'ok': True, 'removed': False, 'restarting': sorted(changed), 'message': message + running}
    if unreachable:
        return {'ok': True, 'removed': False, 'restarting': sorted(changed),
                'message': f'Taken out of your saved logins, but {_places(unreachable)} may still have it. Please ask '
                           'whoever looks after your account to take it out there.' + running}
    message = 'Removed.' + running
    if same_as_before:
        message += ' Your account already had this same value set up, and that stays.'
    if before_unknown and (cat or {}).get('platform_default'):
        message += ' The included one may not be back yet; please ask whoever looks after your account.'
    return {'ok': True, 'removed': True, 'restarting': sorted(changed), 'message': message}


def add_custom_credential(username: str, name: str, env_var: str, value: str,
                          group: str = 'Custom'):
    """Add a user-defined custom credential not in any catalog."""
    # Generate ID from env_var
    cred_id = f"custom_{env_var.lower()}"

    with _vault_lock(username):
        vault = read_vault(username)
        vault.setdefault('credentials', {})[cred_id] = {
            'value': value,
            'source': 'user',
            'updated': _now_iso(),
            'custom': True,
            'name': name,
            'env_var': env_var,
            'group': group,
        }
        _write_vault(username, vault)
    return cred_id


# ---------------------------------------------------------------------------
# Credential validators — check saved values against the provider itself.
#
# Keyed by credential id (or a catalog entry's "validator" field). A validator
# takes the credential's fields and returns {verdict: pass|fail|cannot_tell,
# message, checks[]}. Three verdicts, never two: an unreachable provider is
# CANNOT-TELL, not a pass and not a fail.
# ---------------------------------------------------------------------------
def _validator_for(entry: dict):
    name = (entry or {}).get('validator') or (entry or {}).get('id')
    if name == 'supabase':
        from services.connectors import validate_supabase_fields
        return validate_supabase_fields
    return None


def _has_validator(entry: dict) -> bool:
    name = (entry or {}).get('validator') or (entry or {}).get('id')
    return name == 'supabase'


def validate_credential_fields(cred_id: str, fields: dict) -> Optional[dict]:
    """Run the credential's validator on the given field values. None when the
    credential has no validator."""
    entry = get_catalog_credential(cred_id)
    fn = _validator_for(entry) if entry else None
    if not fn:
        return None
    return fn(fields)


def _current_validation(vault_entry: dict, resolved_fields: dict) -> dict:
    """The stored verdict, if it was computed for the values saved now;
    otherwise an explicit 'unchecked' state."""
    from services.connectors import fields_fingerprint
    v = (vault_entry or {}).get('validation') or {}
    if v and v.get('fingerprint') == fields_fingerprint(resolved_fields):
        return {k: v.get(k) for k in ('verdict', 'message', 'checked_at', 'checks')}
    return {'verdict': 'unchecked',
            'message': 'Saved, but not checked against the provider yet. Press Test.',
            'checked_at': None, 'checks': []}


def _resolved_fields(cat_entry: dict, vault_entry: dict, gone: set = frozenset()) -> dict:
    """Field values as consumers see them: vault first, env var fallback."""
    out = {}
    fields = (vault_entry or {}).get('fields', {}) or {}
    for f in (cat_entry or {}).get('fields', []) or []:
        fid = f['id']
        val = fields.get(fid, '')
        if not val and f.get('env_var'):
            val = _server_value(f['env_var'], gone)
        if val:
            out[fid] = val
    return out


def _oauth_token_connected(token_data: dict) -> bool:
    """Connected = we can still get a working access token: a refresh token
    that has not been rejected by the provider (`needs_reconnect`), or an
    access token that has not expired (providers such as Netlify issue no
    refresh token and no expiry)."""
    if not isinstance(token_data, dict):
        return False
    if token_data.get('needs_reconnect'):
        return False
    if token_data.get('refresh_token'):
        return True
    if not token_data.get('access_token'):
        return False
    exp = token_data.get('expires_at', '')
    if not exp:
        return True
    try:
        return datetime.fromisoformat(exp).timestamp() > time.time()
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Credential status — merge catalog + vault into displayable list
# ---------------------------------------------------------------------------
def get_credentials_status(username: str) -> list[dict]:
    """
    Get full credential status for a client — merged catalog with vault state.
    Returns list suitable for admin UI rendering.
    """
    catalog = get_merged_catalog()
    vault = read_vault(username)
    vault_creds = vault.get('credentials', {})

    result = []
    seen_ids = set()

    for entry in catalog:
        cred_id = entry['id']
        seen_ids.add(cred_id)
        vault_entry = vault_creds.get(cred_id, {})
        leaving = vault.get('not_removed', {}).get(cred_id, {})
        gone = _gone_shas(leaving)

        cred_type = entry.get('type', 'api_key')
        has_value = False
        masked_value = ''

        account_detail = None
        connected_at = ''
        token_scopes = []
        needs_reconnect = False
        resolved = {}
        if cred_type == 'oauth2':
            # Check for OAuth token file (supports AES-256-GCM envelope & legacy migration)
            token_path = _vault_oauth_path(username, cred_id)
            if _safe_exists(token_path):
                token_data = _read_oauth_token(username, cred_id)
                needs_reconnect = bool(token_data.get('needs_reconnect'))
                has_value = _oauth_token_connected(token_data)
                masked_value = (token_data.get('connected_account', '') or 'Connected') if has_value else ''
                account_detail = token_data.get('account_detail')
                connected_at = token_data.get('connected_at', '') or ''
                raw_scopes = token_data.get('scopes')
                if isinstance(raw_scopes, list):
                    token_scopes = [str(s) for s in raw_scopes if s]
                elif isinstance(raw_scopes, str) and raw_scopes.strip():
                    token_scopes = [s for s in raw_scopes.split() if s]
        elif cred_type in ('multi_field', 'basic_auth'):
            fields = vault_entry.get('fields', {})
            field_defs = entry.get('fields', [])
            # Phase 1.5 fix: check env var fallback for each field. A credential
            # configured via .platform-keys.env (without a vault entry) should
            # still show as connected, otherwise the UI lies about state.
            for f in field_defs:
                fid = f['id']
                fval = fields.get(fid, '')
                if not fval and f.get('env_var'):
                    fval = _server_value(f['env_var'], gone)
                if fval:
                    resolved[fid] = fval
            has_value = all(resolved.get(f['id']) for f in field_defs)
            if has_value:
                # Mask the first field as representative
                first_field = field_defs[0]['id'] if field_defs else ''
                masked_value = _mask_key(resolved.get(first_field, ''))
        else:
            raw_val = vault_entry.get('value', '')
            # Also check env var as fallback
            if not raw_val and entry.get('env_var'):
                raw_val = _server_value(entry['env_var'], gone)
            has_value = bool(raw_val)
            masked_value = _mask_key(raw_val)

        # Build consumer list
        consumers = []
        for cname, ccfg in entry.get('consumers', {}).items():
            consumers.append(cname)

        item = {
            'id': cred_id,
            'name': entry.get('name', cred_id),
            'description': entry.get('description', ''),
            'type': cred_type,
            'group': entry.get('group', 'Other'),
            'has_value': has_value,
            'masked_value': masked_value,
            'consumers': consumers,
            'source': vault_entry.get('source', 'platform' if entry.get('platform_default') else 'none'),
            'env_var': entry.get('env_var', ''),
            'docs_url': entry.get('docs_url', ''),
            'has_test': bool(entry.get('test')) or _has_validator(entry),
            'fields': entry.get('fields'),  # For multi-field rendering
            # Phase 1.5 Cycle B: tells UI whether the platform operator has
            # set up this provider. Only meaningful for OAuth — for non-OAuth
            # creds it's always True (operator setup not required).
            'platform_configured': _is_oauth_platform_configured(entry),
            'icon': entry.get('icon', ''),
            'unlocks': entry.get('unlocks', ''),
            'removable': cred_type != 'oauth2' and _removable(vault_entry),
        }

        if cred_type == 'oauth2':
            oauth_cfg = entry.get('oauth') or {}
            item['oauth'] = {k: v for k, v in oauth_cfg.items()
                             if k in ('provider', 'scopes', 'app_scopes', 'redirect')}
            item['fills'] = entry.get('fills', '')
            # Single source of truth for connector ON/OFF state: stored on the
            # same credentials.json entry. Defaults to True while connected.
            item['enabled'] = bool(vault_entry.get('enabled', True)) if has_value else False
            item['connected_at'] = connected_at if has_value else ''
            fallback_scopes = oauth_cfg.get('scopes') or oauth_cfg.get('app_scopes') or []
            item['scopes'] = token_scopes or [str(s) for s in fallback_scopes if s]
            if account_detail:
                item['account_detail'] = account_detail
            if needs_reconnect:
                item['needs_reconnect'] = True

        # Validator-backed credentials (e.g. Supabase): the card shows the
        # VERDICT about the values saved now, never just "has a value". A
        # verdict computed for different values is stale and reads as unchecked.
        if _has_validator(entry):
            item['has_validator'] = True
            item['validation'] = (_current_validation(vault_entry, resolved)
                                  if (has_value or vault_entry.get('validation')) else None)
            proj = vault_entry.get('oauth_project') or {}
            if proj.get('ref') and proj['ref'] in (resolved.get('url') or ''):
                item['oauth_project'] = {k: proj.get(k) for k in ('ref', 'name', 'organization', 'key_type')}

        # Plugin source info
        if entry.get('_plugin_id'):
            item['plugin_id'] = entry['_plugin_id']
            item['plugin_name'] = entry['_plugin_name']

        pending = save_state(cred_id, vault_entry, catalog=catalog)
        if pending:
            item.update(not_active=pending['message'], stored_only=pending['message'] == STORED_ONLY)
        if leaving and not _has_saved(vault_entry):
            item['not_removed'] = _leaving_note(leaving)

        result.append(item)

    # Add custom vault credentials not in catalog
    for cred_id, vault_entry in vault_creds.items():
        if cred_id in seen_ids:
            continue
        if not vault_entry.get('custom'):
            continue
        pending = save_state(cred_id, vault_entry, catalog=catalog)
        result.append({
            **({'not_active': pending['message'], 'stored_only': pending['message'] == STORED_ONLY} if pending else {}),
            'id': cred_id,
            'name': vault_entry.get('name', cred_id),
            'description': '',
            'type': 'api_key',
            'group': vault_entry.get('group', 'Custom'),
            'has_value': bool(vault_entry.get('value')),
            'masked_value': _mask_key(vault_entry.get('value', '')),
            'consumers': [],
            'source': 'user',
            'env_var': vault_entry.get('env_var', ''),
            'custom': True,
            'has_test': False,
            'removable': True,
        })

    return result


# Keys that run the assistant itself: the installation's business, not an app the owner connects.
_NOT_AN_APP = frozenset({'LLM Providers', 'Voice'})


def owner_logins(username: str, status: Optional[list] = None) -> list[dict]:
    """The logins and keys the owner can type in themselves under Connections on this account, with what is true
    about each. `saved`: the owner saved it. `used`: something reads it once it is saved. `complete`: every field
    has a value. No saved value is in the answer.

    Left out: the model and voice keys, keys the platform provides (its own default, or a value the server
    already holds that the owner never saved) and credentials the owner named themselves."""
    catalog = {c['id']: c for c in get_merged_catalog()}
    vault = read_vault(username)
    entries, marks = vault.get('credentials', {}), vault.get('not_removed', {})
    rows = []
    for item in (get_credentials_status(username) if status is None else status):
        cat, entry = catalog.get(item['id']), entries.get(item['id']) or {}
        if not cat or item['type'] not in ('api_key', 'multi_field', 'basic_auth'):
            continue
        if cat.get('platform_default') or item['group'] in _NOT_AN_APP:
            continue
        saved = bool(entry.get('value') or any((entry.get('fields') or {}).values()))
        secrets = [f.get('env_var') for f in cat.get('fields', []) if f.get('secret') is not False] \
            if item['type'] != 'api_key' else [cat.get('env_var')]
        leaving = '' if saved else _leaving_note(marks.get(item['id'], {}))
        if not saved and not leaving and any(os.environ.get(name) for name in secrets if name):
            continue
        validation = item.get('validation') or {}
        rows.append({
            'id': item['id'], 'name': item['name'], 'saved': saved, 'used': bool(item['consumers']),
            'removable': item['removable'], 'leaving': leaving,
            # what a form needs; never a saved value, not even a masked one
            'type': item['type'], 'description': item['description'], 'docs_url': item['docs_url'],
            'fields': [{'id': f['id'], 'name': f.get('name') or f['id'], 'secret': f.get('secret') is not False,
                        'required': f.get('required') is not False} for f in item['fields'] or []],
            'complete': item['has_value'], 'verdict': validation.get('verdict', '') if saved else '',
            'pending': item.get('not_active', '') if saved else '',
        })
    return rows


# ---------------------------------------------------------------------------
# Sync engine — push credentials to consumers
#
# Phase 1.5 architecture:
#   - Credentials are stored in <clients-root>/<user>/vault/credentials.json
#   - Sync writes the corresponding env vars to the per-client env files
#     that Docker loads at container startup:
#       openclaw consumers   → <clients-root>/<user>/compose/.openclaw.env
#       openvoiceui consumers → <clients-root>/<user>/compose/.env
#   - openclaw.json uses ${MINIMAX_API_KEY} substitution, so setting the
#     env var is sufficient — we NEVER write into openclaw.json directly
#   - After writes, the affected container(s) are restarted via docker socket
#     so the new env values take effect
#
# Returns the set of container names that should be restarted.
# ---------------------------------------------------------------------------
# The consumers that load a saved value from an env file.
_ENV_FILES = {'openclaw': '.openclaw.env', 'openvoiceui': '.env'}


def sync_credential(username: str, cred_id: str) -> set[str]:
    """Push a credential to all its declared consumers. Returns set of
    container names that should be restarted for the new values to apply."""
    catalog = get_merged_catalog()
    cat_entry = None
    for c in catalog:
        if c['id'] == cred_id:
            cat_entry = c
            break

    if not cat_entry:
        logger.debug(f"No catalog entry for {cred_id}, skipping sync")
        return set()

    # Connectors PR 2 zero-trust boundary: OAuth2 tokens NEVER sync into
    # .openclaw.env or any agent env file (served strictly via the loopback MCP proxy).
    if cat_entry.get('type') == 'oauth2':
        logger.debug(f"Skipping env sync for OAuth2 connector {cred_id} (zero-trust MCP proxy custody)")
        return set()

    vault = read_vault(username)
    vault_entry = vault.get('credentials', {}).get(cred_id, {})
    saved = vault_entry.get('updated')      # which save this run is about
    raw_value = vault_entry.get('value', '')
    raw_fields = vault_entry.get('fields', {})

    # Build the dict of env vars to set for this credential
    env_vars = _env_vars_for_credential(cat_entry, raw_value, raw_fields)
    if not env_vars:
        logger.debug(f"No env vars to sync for {cred_id}")
        return set()

    containers_to_restart: set[str] = set()
    missed: dict = {}           # consumer this value did not reach -> env names and their vault field
    wrote: dict = {}            # env file consumer -> names it now says as saved
    sent: list = []             # add-ons that took it
    names = _env_names(cat_entry, env_vars)
    for consumer_name, consumer_cfg in cat_entry.get('consumers', {}).items():
        try:
            if consumer_name in _ENV_FILES:
                # whatever the consumer_type: these two load the value from their env file
                env_path = _CLIENTS_DIR / username / 'compose' / _ENV_FILES[consumer_name]
                refused = [k for k, val in env_vars.items() if not one_setting(val)]
                if refused:      # nothing of it: the other half of a pair alone would not match what is there
                    logger.error('Nothing of %s written to %s, not one setting: %s', cred_id, env_path.name,
                                 ', '.join(refused))
                    missed[consumer_name] = names
                    continue
                written = _update_env_file(env_path, env_vars)
                if written is None:
                    missed[consumer_name] = names
                else:
                    wrote[consumer_name] = {k: _sha(val) for k, val in env_vars.items()}
                if written:
                    containers_to_restart.add(f'{consumer_name}-{username}')
                    logger.info(f"Synced {cred_id} → {env_path.name} ({len(env_vars)} var(s))")
            else:
                # Plugin consumer (e.g., "hermes") — route credential updates
                # through the JamBot provisioning service's PUT /config/<plugin>/<user>
                # endpoint instead of writing the plugin's .env directly. The
                # provision service runs as mike on the host with full access
                # to <clients-root>/<user>/<plugin>/ (chmod 700 mike:mike) which
                # the openvoiceui container cannot reach. The service handles
                # the file write AND the container restart in one call.
                #
                # This is a NETWORK call, not a file write, so it doesn't
                # participate in the debounce + docker restart dispatch path.
                # Instead it's fired directly here and the provision service
                # restarts the plugin container itself.
                consumer_type = consumer_cfg.get('type', 'env_var')
                if consumer_type == 'env_file':
                    plugin_id = consumer_name
                    pushed = _sync_to_plugin_via_provision_service(
                        username, plugin_id, env_vars, consumer_cfg
                    )
                    if pushed:
                        sent.append(plugin_id)
                        logger.info(
                            f"Synced {cred_id} → {plugin_id}-{username} via provision service"
                        )
                    # None: the service knows no such plugin for this account. That is "not installed" only when
                    # no installed plugin names it; else it is installed and broken.
                    elif pushed is not None or _named_by_installed_plugin(consumer_name):
                        missed[plugin_id] = names
                elif consumer_type == 'oauth_token':
                    pass  # OAuth tokens are read directly, no push needed
                else:
                    logger.debug(f"Unhandled consumer {consumer_name} (type={consumer_type}) for {cred_id}")
        except Exception as exc:
            logger.error(f"Sync {cred_id} → {consumer_name} failed: {exc}")
            if consumer_name in _ENV_FILES or consumer_cfg.get('type') == 'env_file':
                missed[consumer_name] = names

    _note_delivery(username, cred_id, saved, missed, wrote, sent)
    return containers_to_restart


STORED_ONLY = 'Saved. It is stored, but nothing uses it yet.'
NOT_ACTIVE_TOLD = 'Saved. It is not active yet; we have been told and will switch it on.'
NOT_ACTIVE = 'Saved. It is not active yet. Please ask whoever looks after your account to switch it on.'
_PLACES = {'openclaw': 'your agent', 'openvoiceui': 'the app'}


def _named_by_installed_plugin(consumer: str) -> bool:
    return any(consumer in (c.get('consumers') or {}) for c in get_plugin_credentials())


def _env_names(cat_entry: dict, env_vars: dict) -> dict:
    """Env name -> the vault field it is filled from ('' for a single value). Names only, never a value."""
    if cat_entry.get('type') in ('multi_field', 'basic_auth'):
        return {f['env_var']: f.get('id', '') for f in cat_entry.get('fields', []) if f.get('env_var') in env_vars}
    return {name: '' for name in env_vars}


def _note_delivery(username: str, cred_id: str, saved: str, missed: dict, wrote: dict, sent: list):
    """Keep on the vault entry which consumers the save did not reach, since when, and under which names."""
    with _vault_lock(username):
        vault = read_vault(username)
        entry = vault.get('credentials', {}).get(cred_id)
        if entry is None or entry.get('updated') != saved:
            return      # saved again meanwhile: that save's own run notes it
        before = entry.get('not_delivered') or {}
        was = json.dumps(entry, sort_keys=True)
        for consumer, hashes in wrote.items():
            records = entry.setdefault('env_undo', {}).setdefault(consumer, {})
            for name, digest in hashes.items():
                records.setdefault(name, {})['sha'] = digest
        if sent:
            entry['sent_to'] = sorted(set(entry.get('sent_to') or []) | set(sent))
        if missed:
            entry['not_delivered'] = {c: {'since': (before.get(c) or {}).get('since') or _now_iso(), 'names': names}
                                      for c, names in missed.items()}
        elif before:
            del entry['not_delivered']
            entry.pop('host_told', None)
        elif json.dumps(entry, sort_keys=True) == was:
            return
        _write_vault(username, vault)


def _tell_host_if_not_delivered(username: str, cred_id: str):
    entry = read_vault(username).get('credentials', {}).get(cred_id) or {}
    missed = entry.get('not_delivered')
    if not missed or not host_broker.report_key_not_active(username, cred_id, sorted(missed)):
        return
    with _vault_lock(username):
        vault = read_vault(username)        # again: other saves went on while the host was asked
        now = vault.get('credentials', {}).get(cred_id) or {}
        if now.get('not_delivered') and now.get('updated') == entry.get('updated'):
            now['host_told'] = True
            _write_vault(username, vault)


def mark_delivered(username: str, cred_id: str, consumers: list, saved: str) -> Optional[list]:
    """For the host, after it measured that these consumers' env files hold the value: take their mark off.
    Returns the consumers still marked, or None (nothing changed) when the key was saved again since."""
    with _vault_lock(username):
        vault = read_vault(username)
        entry = vault.get('credentials', {}).get(cred_id)
        if entry is None or entry.get('updated') != saved:
            return None
        came = set(consumers) & set(entry.get('not_delivered') or {})
        if came:
            entry['host_wrote'] = sorted(set(entry.get('host_wrote') or []) | came)
        left = {c: m for c, m in (entry.get('not_delivered') or {}).items() if c not in consumers}
        if left:
            entry['not_delivered'] = left
        else:
            entry.pop('not_delivered', None)
            entry.pop('host_told', None)
        path = _vault_creds_path(username)
        mode = stat.S_IMODE(path.stat().st_mode)
        _write_vault(username, vault)
        os.chmod(path, mode)
        return sorted(left)


def not_active(entry: dict, restarting=()) -> Optional[dict]:
    """What to answer and show while a saved value has not reached every consumer that needs it, else None.
    `restarting`: containers this same save restarts, for a value that arrived in part."""
    missed = (entry or {}).get('not_delivered')
    if not missed:
        return None
    told = bool(entry.get('host_told'))
    message = NOT_ACTIVE_TOLD if told else NOT_ACTIVE
    came = sorted({name.split('-', 1)[0] for name in restarting} - set(missed))
    if came:
        first = ' and '.join(_PLACES[c] for c in came)
        rest = ' and '.join(sorted(_PLACES.get(c, 'one of your add-ons') for c in missed))
        message = (f'Saved. {first[0].upper()}{first[1:]} {"restarts" if len(came) == 1 else "restart"} in about 15 '
                   f'seconds; it is not active yet for {rest}'
                   + (', and we have been told and will switch it on.' if told
                      else ', so please ask whoever looks after your account to switch it on.'))
    return {'saved': True, 'active': False, 'not_delivered': sorted(missed), 'told_host': told, 'message': message}


def _refused_fields(cat_entry: dict, vault_entry: dict) -> list:
    """What the saved values that would be more than one setting are called. Names only, never a value."""
    if cat_entry.get('type') in ('multi_field', 'basic_auth'):
        saved = vault_entry.get('fields') or {}
        return [f.get('name') or f['id'] for f in cat_entry.get('fields', [])
                if f.get('env_var') and not one_setting(saved.get(f['id'], ''))]
    if cat_entry.get('env_var') and not one_setting(vault_entry.get('value', '')):
        return [cat_entry.get('name') or cat_entry['id']]
    return []


def _paste_again(names: list) -> str:
    return (f'Kept, but not in use yet: paste {" and ".join(names)} again as one line, '
            'without a quote mark at the start.')


def save_state(cred_id: str, vault_entry: dict, restarting=(), catalog: Optional[list] = None) -> Optional[dict]:
    """The one answer to "is what was saved here in use?": None when nothing speaks against it, else what to say.

    A sign-in (oauth2) is used through the connector proxy. Every other value reaches a program only through the
    consumers its catalog entry names, so with none named (also a custom key, which has no entry) nothing uses it."""
    entry, cat = vault_entry or {}, None
    if entry.get('value') or any((entry.get('fields') or {}).values()):
        cat = next((c for c in (get_merged_catalog() if catalog is None else catalog) if c['id'] == cred_id), None)
        if not cat or (cat.get('type') != 'oauth2' and not cat.get('consumers')):
            return {'saved': True, 'active': False, 'not_delivered': [], 'told_host': False, 'message': STORED_ONLY}
    pending = not_active(entry, restarting)
    refused = _refused_fields(cat, entry) if pending and cat else []
    if refused:
        pending['message'] = _paste_again(refused)
    return pending


def not_active_answer(username: str, cred_id: str = None) -> Optional[dict]:
    """save_state for one saved key, or not_active for all of them together."""
    creds = read_vault(username).get('credentials', {})
    if cred_id:
        return save_state(cred_id, creds.get(cred_id))
    marked = {i: e for i, e in creds.items() if e.get('not_delivered')}
    pending = not_active({'not_delivered': {c for e in marked.values() for c in e['not_delivered']},
                          'host_told': all(e.get('host_told') for e in marked.values())})
    if not pending:
        return None
    refused = {c['id']: names for c in get_merged_catalog()
               if c['id'] in marked and (names := _refused_fields(c, marked[c['id']]))}
    if refused:      # the owner can mend these himself
        message = _paste_again([n for names in refused.values() for n in names])
        if len(refused) < len(marked):
            message += (' Other keys are waiting too' + ('; we have been told and will switch them on.'
                        if pending['told_host'] else '; please ask whoever looks after your account to switch them on.'))
        pending['message'] = message
    return pending


def _env_vars_for_credential(cat_entry: dict, raw_value: str,
                              raw_fields: dict) -> dict:
    """Extract the env var name → value mapping for a credential.
    Handles single-value (env_var), multi_field, and basic_auth types.
    Never extracts env vars for OAuth2 connectors (zero-trust token custody).
    """
    result = {}
    cred_type = cat_entry.get('type', 'api_key')
    if cred_type == 'oauth2':
        return result
    if cred_type in ('multi_field', 'basic_auth'):
        for fdef in cat_entry.get('fields', []):
            fval = raw_fields.get(fdef.get('id', ''), '')
            env_var = fdef.get('env_var', '')
            if env_var and fval:
                result[env_var] = fval
    else:
        env_var = cat_entry.get('env_var', '')
        if env_var and raw_value:
            result[env_var] = raw_value
    return result


_ENV_NAME_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_QUOTED_RE = re.compile(r"""\s*("[^"\\]*"|'[^'\\]*')\s*""")
NOT_ONE_SETTING = 'This has a line break in it or starts with a quote mark. Copy only the key and paste it as one line.'


class NotOneSetting(ValueError):
    """A value that would stand in an env file as more than one setting."""


def one_setting(value) -> bool:
    """Is this one value and nothing more once it stands in an env file? Two ways it is not: a line break in it (every
    kind that splitlines() knows, since other readers of these files split them with it), and a quote mark at its start: docker compose reads what follows the closing quote as the next setting, and
    without a closing quote the lines below as part of this one. One pair around the whole value is fine."""
    text = str(value)
    if '\0' in text or len((text + 'x').splitlines()) != 1:
        return False
    return text.lstrip()[:1] not in ('"', "'") or _QUOTED_RE.fullmatch(text) is not None


def saves_as_one_setting(cred_id: str, value: str = None, fields: dict = None) -> bool:
    """False when saving this would put more than one setting into an env file."""
    entry = next((c for c in get_merged_catalog() if c['id'] == cred_id), None)
    return not entry or all(one_setting(v) for v in _env_vars_for_credential(entry, value or '', fields or {}).values())


def _update_env_file(path: Path, updates: dict) -> Optional[bool]:
    """Update an env file in place, preserving comments, blank lines, and order.

    Any key in `updates` that already exists gets its value replaced.
    Keys not present in the file are appended at the end.
    Writes atomically via tmp + rename.
    A value that would become more than one setting is left out. None takes the key's lines out.
    Returns True if the file was changed, False if it already said the same,
    None if nothing could be delivered (no folder, not writable, value refused).
    """
    refused = [k for k, v in updates.items()
               if not _ENV_NAME_RE.fullmatch(k) or not one_setting(v)]
    if refused:
        logger.error('Not written to %s, the value would become more than one setting: %s', path.name,
                     ', '.join(k if _ENV_NAME_RE.fullmatch(k) else '(name with odd characters)' for k in refused))
        updates = {k: v for k, v in updates.items() if k not in refused}
    if not updates:
        return None if refused else False
    if not path.parent.exists():
        logger.warning(f"Parent dir missing for env file {path}")
        return None

    # No symlink is ever followed here, for read or write (review 2 of PR #597,
    # H-A): the file is opened O_NOFOLLOW, the temp name is random + O_EXCL.
    try:
        try:
            _rfd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except FileNotFoundError:
            existing_text = ''
            _mode = 0o644
        else:
            try:
                _st = os.fstat(_rfd)
                _mode = stat.S_IMODE(_st.st_mode)
                if not stat.S_ISREG(_st.st_mode):
                    logger.error(f"Refusing env file {path}: not a regular file")
                    return None
                with os.fdopen(os.dup(_rfd), 'r', newline='') as _f:
                    existing_text = _f.read()
            finally:
                os.close(_rfd)
    except (PermissionError, OSError) as exc:
        logger.error(f"Cannot read env file {path} (or it is a symlink): {exc}")
        return None

    # Lines as docker compose sees them. splitlines() also breaks at characters compose reads as part of a value, and would
    # write what stands behind them back as a line, so a setting, of its own.
    lines = existing_text.replace('\r\n', '\n').removesuffix('\n').split('\n') if existing_text else []
    seen_keys: set[str] = set()
    new_lines: list[str] = []
    changed = False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            new_lines.append(line)
            continue
        if '=' in stripped:
            k = stripped.split('=', 1)[0].strip()
            if k in updates:
                new_val = updates[k]
                if new_val is None:
                    changed = True
                    continue
                new_line = f'{k}={new_val}'
                if new_line != line:
                    changed = True
                new_lines.append(new_line)
                seen_keys.add(k)
                continue
        new_lines.append(line)

    # Append any keys not already in the file
    missing = [k for k, v in updates.items() if k not in seen_keys and v is not None]
    if missing:
        if new_lines and new_lines[-1].strip():
            new_lines.append('')  # blank line separator
        for k in missing:
            new_lines.append(f'{k}={updates[k]}')
        changed = True

    if not changed:
        return False

    new_text = '\n'.join(new_lines)
    if not new_text.endswith('\n'):
        new_text += '\n'

    # Try atomic write via tmp + rename first (works when parent dir is writable).
    # Fall back to direct write if the parent dir isn't writable but the file
    # itself is — this is the case for <platform-dir>/.platform-oauth.env
    # which is bind-mounted as a single file rw, with parent dir read-only.
    tmp = None
    try:
        _tfd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f'.{path.name}.', suffix='.vault-tmp')
        with os.fdopen(_tfd, 'w') as f:
            os.fchmod(f.fileno(), _mode)  # keep the file's mode (host compose reads it)
            f.write(new_text)
        os.replace(tmp, path)
    except (PermissionError, OSError) as exc:
        # Parent dir not writable — try direct write to the existing file
        if tmp:
            try:
                os.unlink(tmp)
            except Exception:
                pass
        try:
            _wfd = os.open(str(path), os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(_wfd, 'w') as f:
                f.write(new_text)
                f.flush()
                os.fsync(f.fileno())
            logger.info(f"Wrote env file {path} via direct write (parent dir not writable: {exc})")
        except (PermissionError, OSError) as exc2:
            logger.error(f"Cannot write env file {path}: {exc2}")
            return None
    return True


def _sync_to_plugin_via_provision_service(
    username: str, plugin_id: str, env_vars: dict, consumer_cfg: dict
) -> Optional[bool]:
    """Update a plugin's per-user config via the JamBot provisioning service.

    The provision service (scripts/jambot-provision-service.py on the host,
    port 5200) exposes PUT /config/<plugin>/<user> which:
      1. Writes the plugin's .env + config.yaml from the posted body
      2. Restarts the plugin container so new values take effect

    We use this instead of writing env files directly because plugin data
    dirs are typically <clients-root>/<user>/<plugin>/ owned 700 mike:mike —
    not accessible from inside the openvoiceui container. The provision
    service runs as mike on the host and has full access.

    The service expects config field IDs (e.g. `openrouter_api_key`) in the
    body, not the env var names (`OPENROUTER_API_KEY`). We map from env var
    back to field ID using a lowercase snake_case convention that matches
    how the service's _HERMES_KEY_MAP is structured:
        OPENROUTER_API_KEY → openrouter_api_key
        HF_TOKEN           → hf_token
        GITHUB_TOKEN       → github_token

    Returns True when the service took it, None when the plugin is not installed here, else False.
    """
    if not env_vars:
        return False
    # The service writes these into the plugin's env file: the same rule as for our own writer.
    if not all(one_setting(v) for v in [*env_vars.values(), *consumer_cfg.get('also_set', {}).values()]):
        logger.error('Not sent to %s, a value would become more than one setting: %s', plugin_id, ', '.join(env_vars))
        return False

    # Build config body in the provision service's field-ID format.
    # Convention: env var names are UPPERCASE_SNAKE → lowercase_snake field IDs.
    body = {}
    for env_var, value in env_vars.items():
        field_id = env_var.lower()
        body[field_id] = value

    # Companion vars (GLM_BASE_URL etc.) go in as-is with their own field IDs.
    # Most provision services ignore unknown field IDs.
    for k, v in consumer_cfg.get('also_set', {}).items():
        body[k.lower()] = v

    # POST to PUT /config/<plugin>/<username>
    # We use urllib from stdlib so services/vault.py has no new deps
    import urllib.request
    import urllib.error
    import socket

    url = f"{_get_provision_url()}/config/{plugin_id}/{username}"
    data = json.dumps(body).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=data,
        method='PUT',
        # SEC-059: the broker binds this route to the tenant; send its token.
        headers={'Content-Type': 'application/json', **host_broker.auth_headers(username)},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read())
            if result.get('ok'):
                return True
            logger.warning(f"[vault] provision service returned: {result}")
            return False
    except urllib.error.HTTPError as exc:
        # Non-2xx from provision service — log the body for diagnosis
        try:
            err_body = exc.read().decode('utf-8', errors='replace')
        except Exception:
            err_body = '(no body)'
        # 404 means the plugin isn't installed for this user — not an error
        if exc.code == 404:
            logger.debug(
                f"[vault] plugin {plugin_id} not installed for {username}, skipping sync"
            )
            return None
        logger.warning(
            f"[vault] provision service {exc.code} for {plugin_id}/{username}: {err_body}"
        )
        return False
    except (urllib.error.URLError, socket.timeout, ConnectionError) as exc:
        logger.warning(
            f"[vault] provision service unreachable (port 5200): {exc}. "
            f"Plugin {plugin_id} env will not update until service is back."
        )
        return False


def _get_provision_url() -> str:
    """Resolve the provision service URL. Same logic as services/plugins.py."""
    import os
    port = os.getenv("PROVISION_SERVICE_PORT", "5200")
    host = os.getenv("PROVISION_SERVICE_HOST", "").strip()
    if host:
        return f"http://{host}:{port}"
    # Auto-detect the Docker gateway IP from /proc/net/route
    try:
        with open("/proc/net/route") as f:
            next(f)  # skip header
            for line in f:
                fields = line.strip().split()
                if len(fields) > 2 and fields[1] == "00000000":
                    h = fields[2]
                    ip = f"{int(h[6:8],16)}.{int(h[4:6],16)}.{int(h[2:4],16)}.{int(h[0:2],16)}"
                    return f"http://{ip}:{port}"
    except Exception:
        pass
    return f"http://172.17.0.1:{port}"


def sync_all(username: str):
    """Re-sync ALL credentials for a client."""
    vault = read_vault(username)
    for cred_id in vault.get('credentials', {}):
        sync_credential(username, cred_id)


# NOTE (Phase 1.5): _sync_to_openclaw and _sync_to_env_var are no longer
# called by sync_credential — they used to write into openclaw.json and a
# locally-scoped .openclaw.env respectively. That path had two fundamental
# problems: (1) openclaw.json uses ${MINIMAX_API_KEY} style substitution so
# overwriting apiKey with a raw value broke the template, and (2) cross-
# container writes failed on permissions. Both are gone.
#
# Sync now goes through _update_env_file() dispatched per consumer name in
# the new sync_credential() above, and the container is restarted via the
# docker socket so the new env values take effect.
#
# The old functions are kept as no-ops below to preserve any external imports.


def _sync_to_openclaw(username: str, cred_id: str, key_value: str, consumer_cfg: dict):
    """DEPRECATED in Phase 1.5. No-op — sync now happens via _update_env_file()."""
    logger.debug(f"_sync_to_openclaw called for {cred_id} — no-op in Phase 1.5")


def _sync_to_env_file(username: str, cred_id: str, key_value: str,
                      consumer_cfg: dict, plugin_id: str):
    """DEPRECATED in Phase 1.5. No-op: an env file is written only through _update_env_file(), which checks values."""
    logger.debug(f"_sync_to_env_file called for {cred_id} — no-op in Phase 1.5")


def _sync_to_env_var(username: str, cred_id: str, raw_value: str,
                     raw_fields: dict, cat_entry: dict):
    """DEPRECATED in Phase 1.5. No-op — sync now happens via _update_env_file().

    The old implementation destroyed comments and blank lines by loading
    the env file into a dict and writing it back. _update_env_file() preserves
    everything and writes atomically.
    """
    logger.debug(f"_sync_to_env_var called for {cred_id} — no-op in Phase 1.5")


# ---------------------------------------------------------------------------
# Credential testing
# ---------------------------------------------------------------------------
def test_credential(username: str, cred_id: str) -> dict:
    """
    Test a credential by hitting the provider's test endpoint.
    Returns: {"ok": bool, "status_code": int, "message": str, "latency_ms": int}
    """
    cat_entry = get_catalog_credential(cred_id)
    if not cat_entry:
        # Check merged catalog (includes plugin creds)
        for c in get_merged_catalog():
            if c['id'] == cred_id:
                cat_entry = c
                break
    if cat_entry and not cat_entry.get('test') and _has_validator(cat_entry):
        return _test_with_validator(username, cred_id, cat_entry)
    if not cat_entry or not cat_entry.get('test'):
        return {'ok': False, 'message': 'No test configuration for this credential'}

    test_cfg = cat_entry['test']
    vault = read_vault(username)
    vault_entry = vault.get('credentials', {}).get(cred_id, {})

    # Get the key value
    cred_type = cat_entry.get('type', 'api_key')
    key_value = vault_entry.get('value', '')
    if not key_value and cat_entry.get('env_var'):
        key_value = _server_value(cat_entry['env_var'], _gone_shas(vault.get('not_removed', {}).get(cred_id, {})))

    if not key_value and cred_type not in ('basic_auth', 'multi_field'):
        return {'ok': False, 'message': 'No key configured'}

    # Build request
    url = test_cfg['url']
    method = test_cfg.get('method', 'GET').upper()
    headers = {}
    auth = None

    auth_type = test_cfg.get('auth_type', '')
    if auth_type == 'basic':
        fields = vault_entry.get('fields', {})
        field_defs = cat_entry.get('fields', [])
        if len(field_defs) >= 2:
            login = fields.get(field_defs[0]['id'], '')
            password = fields.get(field_defs[1]['id'], '')
            if not login or not password:
                return {'ok': False, 'message': 'Missing login or password'}
            auth = (login, password)
    else:
        auth_header = test_cfg.get('auth_header', 'Authorization')
        auth_prefix = test_cfg.get('auth_prefix', '')
        headers[auth_header] = f"{auth_prefix}{key_value}"

    start = time.time()
    try:
        kwargs = {'headers': headers, 'timeout': 10}
        if auth:
            kwargs['auth'] = auth
        if method == 'POST' and test_cfg.get('test_body'):
            kwargs['json'] = test_cfg['test_body']
            if 'Content-Type' not in headers:
                headers['Content-Type'] = 'application/json'

        resp = requests.request(method, url, **kwargs)
        latency = int((time.time() - start) * 1000)

        expect = test_cfg.get('expect_status', [200])
        if resp.status_code in expect or resp.status_code == 200:
            return {
                'ok': True,
                'status_code': resp.status_code,
                'message': 'Connected',
                'latency_ms': latency,
            }
        elif resp.status_code == 401:
            return {
                'ok': False,
                'status_code': 401,
                'message': 'Invalid API key',
                'latency_ms': latency,
            }
        elif resp.status_code == 429:
            return {
                'ok': False,
                'verdict': 'cannot_tell',
                'status_code': 429,
                'message': 'The service answered 429, so this does not say whether the key works.',
                'latency_ms': latency,
            }
        else:
            return {
                'ok': False,
                'status_code': resp.status_code,
                'message': f'Unexpected response: {resp.status_code}',
                'latency_ms': latency,
            }
    except requests.Timeout:
        return {'ok': False, 'message': 'Connection timed out', 'latency_ms': 10000}
    except requests.ConnectionError as e:
        return {'ok': False, 'message': f'Connection failed: {e}'}
    except Exception as e:
        return {'ok': False, 'message': str(e)}


def _test_with_validator(username: str, cred_id: str, cat_entry: dict) -> dict:
    """Test button for validator-backed credentials. Stores the verdict next
    to the credential (no sync, no restart) so the card reflects it."""
    from services.connectors import validation_record
    vault = read_vault(username)
    vault_entry = vault.get('credentials', {}).get(cred_id, {}) or {}
    fields = _resolved_fields(cat_entry, vault_entry, _gone_shas(vault.get('not_removed', {}).get(cred_id, {})))
    start = time.time()
    v = _validator_for(cat_entry)(fields)
    latency = int((time.time() - start) * 1000)
    with _vault_lock(username):
        vault = read_vault(username)        # again: the provider took its time
        if cred_id in vault.get('credentials', {}):
            vault['credentials'][cred_id]['validation'] = validation_record(v, fields)
            _write_vault(username, vault)
    return {
        'ok': v['verdict'] == 'pass',
        'verdict': v['verdict'],
        'message': v['message'],
        'checks': v.get('checks', []),
        'latency_ms': latency,
    }


# ---------------------------------------------------------------------------
# OAuth token management
#
# Phase 1.5 Cycle B: OAuth app credentials (client_id + client_secret) come
# from .platform-oauth.env via os.environ — they're loaded at module import
# by _load_platform_oauth_env(). The legacy platform-oauth.json reader is
# kept as a fallback for any deployments still using the old format.
# ---------------------------------------------------------------------------
def _get_oauth_app_creds(catalog_entry: dict, domain: str) -> Optional[dict]:
    """Resolve OAuth app credentials for a catalog entry. Returns
    {client_id, client_secret, redirect_uri} or None if not configured.

    Reads from os.environ first (Phase 1.5 .platform-oauth.env), falls back
    to legacy platform-oauth.json for backwards compat.

    Redirect URI is built from the requesting domain — every client serves
    its own /api/vault/oauth/callback/<provider> endpoint.
    """
    oauth_cfg = catalog_entry.get('oauth', {}) or {}
    provider = oauth_cfg.get('provider', '').strip().lower()
    if not provider:
        return None

    cid_var = oauth_cfg.get('client_id_env') or f'{provider.upper()}_OAUTH_CLIENT_ID'
    csec_var = oauth_cfg.get('client_secret_env') or f'{provider.upper()}_OAUTH_CLIENT_SECRET'

    cid = (os.environ.get(cid_var, '') or
           os.environ.get(f'{provider.upper()}_OAUTH_APP_ID', '')).strip()
    csec = (os.environ.get(csec_var, '') or
            os.environ.get(f'{provider.upper()}_OAUTH_APP_SECRET', '')).strip()

    if cid and csec:
        return {
            'client_id': cid,
            'client_secret': csec,
            'redirect_uri': oauth_redirect_uri(catalog_entry, domain),
        }

    # Legacy fallback — platform-oauth.json (deprecated, kept for backcompat)
    legacy = _read_json(_PLATFORM_OAUTH_PATH).get(provider)
    if legacy and legacy.get('client_id') and legacy.get('client_secret'):
        return legacy

    return None


def oauth_redirect_uri(catalog_entry: dict, domain: str) -> str:
    """The redirect_uri sent to the provider — identical at authorize, token
    exchange and in the Platform Setup list, or the provider rejects the code.

    Default: the tenant's own callback, one registered URI per tenant.
    `oauth.redirect: "relay"` + OAUTH_RELAY_BASE_URL: ONE platform URI for every
    tenant (for providers that accept one or a handful of callback URLs); the
    relay forwards the browser to the tenant named in `state`, and the tenant
    verifies its own single-use nonce exactly as before.
    """
    oauth_cfg = (catalog_entry or {}).get('oauth', {}) or {}
    provider = oauth_cfg.get('provider', '').strip().lower()
    if oauth_cfg.get('redirect') == 'relay':
        from services.connectors import relay_redirect_uri
        relayed = relay_redirect_uri(provider)
        if relayed:
            return relayed
    return f'https://{domain}/api/vault/oauth/callback/{provider}'


def get_oauth_apps() -> dict:
    """DEPRECATED — kept for backwards compatibility with legacy callers.
    Phase 1.5 reads OAuth app creds from os.environ via _get_oauth_app_creds().
    """
    return _read_json(_PLATFORM_OAUTH_PATH)


def set_oauth_app(provider: str, client_id: str, client_secret: str, redirect_uri: str):
    """DEPRECATED — kept for backwards compatibility. Cycle C will replace
    this with a proper Platform Setup endpoint that writes to
    .platform-oauth.env."""
    apps = get_oauth_apps()
    apps[provider] = {
        'client_id': client_id,
        'client_secret': client_secret,
        'redirect_uri': redirect_uri,
    }
    _write_json(_PLATFORM_OAUTH_PATH, apps)


# ── F-6 (2026-07-15): OAuth CSRF state nonce ─────────────────────────────────────
# The OAuth `state` param previously carried only {cred_id, username} — no unguessable,
# session-bound token — so an attacker could forge the callback (login/connection CSRF,
# e.g. connecting the attacker's account into the victim's vault). We now mint a random
# nonce per authorize request, persist it server-side (per-user, 10-min TTL, single-use),
# and require the callback's state.nonce to match before exchanging the code.
_OAUTH_NONCE_TTL_SEC = 600


def _oauth_nonce_path(username: str) -> Path:
    return _vault_dir(username) / 'oauth-nonces.json'


def _mint_oauth_nonce(username: str, cred_id: str, code_verifier: str = '') -> str:
    """Mint + persist a single-use state nonce. A PKCE code_verifier, when the
    provider uses PKCE, is stored WITH the nonce: it never leaves the tenant,
    so an authorization code that lands anywhere else cannot be redeemed."""
    import secrets
    nonce = secrets.token_urlsafe(24)
    p = _oauth_nonce_path(username)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        store = {}
        if p.exists():
            try:
                store = json.loads(p.read_text())
            except Exception:
                store = {}
        now = time.time()
        # prune expired while we're here
        store = {k: v for k, v in store.items()
                 if isinstance(v, dict) and (now - v.get('ts', 0)) < _OAUTH_NONCE_TTL_SEC}
        store[nonce] = {'cred_id': cred_id, 'ts': now}
        if code_verifier:
            store[nonce]['cv'] = code_verifier
        tmp = p.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(store))
        tmp.replace(p)
    except Exception as e:
        logger.warning(f'oauth nonce store failed for {username}: {e}')
    return nonce


def verify_oauth_nonce(username: str, cred_id: str, nonce: str) -> bool:
    """Single-use, TTL-bound verification of an OAuth state nonce. Consumes on success."""
    return consume_oauth_nonce(username, cred_id, nonce) is not None


def consume_oauth_nonce(username: str, cred_id: str, nonce: str) -> Optional[dict]:
    """Verify + consume a state nonce. Returns the stored entry (which carries
    the PKCE code_verifier as 'cv' when one was used) or None. Consumed
    whether or not it matched: a nonce is good for exactly one callback."""
    if not nonce:
        return None
    p = _oauth_nonce_path(username)
    try:
        if not p.exists():
            return None
        store = json.loads(p.read_text())
    except Exception:
        return None
    entry = store.get(nonce)
    ok = (isinstance(entry, dict)
          and entry.get('cred_id') == cred_id
          and (time.time() - entry.get('ts', 0)) < _OAUTH_NONCE_TTL_SEC)
    # consume (single-use) regardless of ok, and prune expired
    now = time.time()
    store = {k: v for k, v in store.items()
             if k != nonce and isinstance(v, dict) and (now - v.get('ts', 0)) < _OAUTH_NONCE_TTL_SEC}
    try:
        tmp = p.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(store))
        tmp.replace(p)
    except Exception:
        pass
    return entry if ok else None


def build_oauth_url(cred_id: str, username: str, domain: str) -> Optional[str]:
    """
    Build the OAuth authorization URL for a credential.
    Returns the URL the user should be redirected to, or None if the
    platform operator hasn't registered an OAuth app for this provider.
    """
    cat_entry = get_catalog_credential(cred_id)
    if not cat_entry or cat_entry.get('type') != 'oauth2':
        return None

    app_creds = _get_oauth_app_creds(cat_entry, domain)
    if not app_creds:
        oauth_cfg = cat_entry.get('oauth', {})
        provider = oauth_cfg.get('provider', '')
        logger.warning(
            f"OAuth not configured for provider '{provider}' — "
            f"set {provider.upper()}_OAUTH_CLIENT_ID and "
            f"{provider.upper()}_OAUTH_CLIENT_SECRET in .platform-oauth.env"
        )
        return None

    oauth_cfg = cat_entry.get('oauth', {})
    import urllib.parse
    from services.connectors import load_relay_signing_key, relay_base_url, sign_relay_state

    code_verifier, code_challenge = '', ''
    if oauth_cfg.get('pkce'):
        from services.connectors import pkce_pair
        code_verifier, code_challenge = pkce_pair()

    nonce = _mint_oauth_nonce(username, cred_id, code_verifier)
    using_relay = oauth_cfg.get('redirect') == 'relay' and bool(relay_base_url())
    signing_key = load_relay_signing_key()
    if signing_key is not None:
        state_val = sign_relay_state(domain, cred_id, username, nonce, signing_key=signing_key)
    elif using_relay:
        logger.warning(
            "OAuth relay enabled for '%s' without OAUTH_RELAY_SIGNING_KEY(_FILE) — refusing unsigned relay state",
            cred_id,
        )
        return None
    else:
        state_val = json.dumps({
            'cred_id': cred_id,
            'username': username,
            'nonce': nonce,
            'd': domain,
        })

    params = {
        'client_id': app_creds['client_id'],
        'redirect_uri': app_creds['redirect_uri'],
        'response_type': 'code',
        # F-6 + PR 1 (538): signed, expiring, single-use state when relay signing key is configured.
        'state': state_val,
    }
    scopes = oauth_cfg.get('scopes', [])
    if scopes:
        # Only when there are any: Supabase deprecated the param (scopes are set on
        # the app) and Netlify has none. An empty `scope=` is noise at best.
        params['scope'] = ' '.join(scopes)
    if code_challenge:
        params['code_challenge'] = code_challenge
        params['code_challenge_method'] = 'S256'
    # Extra params (e.g. access_type=offline for Google)
    params.update(oauth_cfg.get('extra_params', {}))

    return oauth_cfg['auth_url'] + '?' + urllib.parse.urlencode(params)


# Answers that say OUR app details or the request are wrong. They hit every client of that service at once
# and go away when we repair the setting, so they must never mark a client's own sign-in as gone.
_NOT_THE_GRANT = {'invalid_client', 'unauthorized_client', 'invalid_request', 'unsupported_grant_type',
                  'invalid_scope', 'temporarily_unavailable', 'server_error', 'slow_down'}
_GRANT_CODES = {'invalid_grant', 'invalid_refresh_token', 'bad_refresh_token', 'token_revoked', 'token_expired',
                'refresh_token_expired', 'refresh_token_revoked'}
_GRANT_TEXT_RE = re.compile(r'refresh[ _-]?token[^.]{0,60}(invalid|not valid|expired|revoked|rejected|already)'
                            r'|(invalid|expired|revoked)[^.]{0,30}(refresh[ _-]?token|grant)', re.I)


def _grant_rejected(code: str, text: str) -> bool:
    """True only when the provider says the saved sign-in itself is no longer good."""
    code = str(code or '').strip().lower()
    if code in _NOT_THE_GRANT:
        return False
    return code in _GRANT_CODES or bool(_GRANT_TEXT_RE.search(str(text or '')[:500]))


def _token_request(oauth_cfg: dict, app_creds: dict, data: dict) -> dict:
    """POST to the provider's token endpoint. Returns the parsed token dict,
    or {'error': ...}.

    Client authentication follows the catalog: `token_auth: "basic"` sends
    client_id/secret as an HTTP Basic header (Supabase documents this), the
    default "body" sends them as form fields (Google, Facebook, Intuit, GitHub,
    Netlify). Accept: application/json because GitHub answers form-encoded
    without it. GitHub also reports a bad code as 200 + {"error": ...}.
    """
    data = dict(data)
    kwargs = {'headers': {'Accept': 'application/json'}, 'timeout': 15}
    if oauth_cfg.get('token_auth') == 'basic':
        kwargs['auth'] = (app_creds['client_id'], app_creds['client_secret'])
    else:
        data['client_id'] = app_creds['client_id']
        data['client_secret'] = app_creds['client_secret']
    try:
        resp = requests.post(oauth_cfg['token_url'], data=data, **kwargs)
    except Exception as exc:
        return {'error': f'Token request failed: {exc.__class__.__name__}', '_provider_rejected': False}
    try:
        body = resp.json()
    except ValueError:
        import urllib.parse
        body = {k: v[0] for k, v in urllib.parse.parse_qs(resp.text or '').items()}
    if not isinstance(body, dict):
        body = {}
    err_code = str(body.get('error') or '').strip()
    if resp.status_code != 200:
        detail = body.get('error_description') or err_code or (resp.text or '')[:200]
        provider_rejected = (
            resp.status_code in (400, 401, 403)
            and _grant_rejected(err_code, body.get('error_description') or body.get('message') or resp.text)
        )
        return {
            'error': f'Token exchange failed: {resp.status_code} {detail}',
            'error_code': err_code or f'http_{resp.status_code}',
            '_provider_rejected': provider_rejected,
        }
    if not body.get('access_token'):
        detail = body.get('error_description') or err_code or 'no access token'
        provider_rejected = _grant_rejected(err_code, detail)
        return {
            'error': f'Token exchange failed: {detail}',
            'error_code': err_code or 'missing_access_token',
            '_provider_rejected': provider_rejected,
        }
    return body


def _expires_at_from(token_data: dict) -> str:
    """ISO expiry, or '' when the provider issued a non-expiring token (no
    expires_in — Netlify, GitHub with expiring tokens off). Never invent one:
    a made-up 1h expiry turns a working token into 'disconnected' after an hour."""
    try:
        expires_in = int(token_data.get('expires_in'))
    except (TypeError, ValueError):
        return ''
    if expires_in <= 0:
        return ''
    return datetime.fromtimestamp(time.time() + expires_in, tz=timezone.utc).isoformat()


def exchange_oauth_code(cred_id: str, code: str, username: str,
                        code_verifier: str = '') -> dict:
    """
    Exchange an authorization code for tokens and store them.
    Returns: {"ok": bool, "account": str, "error": str}
    """
    cat_entry = get_catalog_credential(cred_id)
    if not cat_entry or cat_entry.get('type') != 'oauth2':
        return {'ok': False, 'error': 'Not an OAuth credential'}

    # Phase 1.5 Cycle B: read OAuth app creds from .platform-oauth.env
    # via _get_oauth_app_creds, which uses the same domain the auth URL
    # was built with so the redirect_uri matches what the provider expects.
    domain = os.getenv('DOMAIN', 'localhost')
    app_creds = _get_oauth_app_creds(cat_entry, domain)
    oauth_cfg = cat_entry.get('oauth', {})
    provider = oauth_cfg.get('provider', '')
    if not app_creds:
        logger.error('[vault] No OAuth app configured for provider %s', provider)
        return {'ok': False, 'error': 'This cannot be connected at the moment.'}

    data = {
        'code': code,
        'redirect_uri': app_creds['redirect_uri'],
        'grant_type': 'authorization_code',
    }
    if code_verifier:
        data['code_verifier'] = code_verifier
    token_data = _token_request(oauth_cfg, app_creds, data)
    if token_data.get('error') and not token_data.get('access_token'):
        return {'ok': False, 'error': token_data['error']}

    # Try to get connected account info
    detail = _get_oauth_account_detail(provider, token_data.get('access_token', ''))
    account_email = detail.get('account', '')

    # Store token
    token_file = {
        'access_token': token_data.get('access_token', ''),
        'refresh_token': token_data.get('refresh_token', ''),
        'token_type': token_data.get('token_type', 'Bearer'),
        'expires_at': _expires_at_from(token_data),
        'scopes': oauth_cfg.get('scopes', []) or oauth_cfg.get('app_scopes', []),
        'connected_account': account_email,
        'connected_at': _now_iso(),
    }
    if detail.get('detail'):
        token_file['account_detail'] = detail['detail']

    ensure_vault(username)
    from services.vault_crypto import VaultCryptoError
    try:
        with _oauth_refresh_lock(username, cred_id):
            _write_oauth_token(username, cred_id, token_file)
    except VaultCryptoError as exc:
        logger.error('[vault] Sign-in for %s/%s not stored: %s', username, cred_id, exc)
        return {'ok': False, 'error': 'The sign-in could not be stored safely, so nothing was saved. '
                                      'Please try again later.'}

    # Also mark in vault credentials
    with _vault_lock(username):
        vault = read_vault(username)
        vault.setdefault('credentials', {})[cred_id] = {
            'type': 'oauth2',
            'source': 'user',
            'connected_account': account_email,
            'token_file': f'oauth/{cred_id}.json',
            'updated': _now_iso(),
        }
        _write_vault(username, vault)

    try:
        from services.mcp_connectors_proxy import notify_tools_list_changed
        notify_tools_list_changed(username, reason='oauth_connected', connector_id=cred_id)
    except Exception:
        pass

    return {'ok': True, 'account': account_email}


def _get_oauth_account_info(provider: str, access_token: str) -> str:
    """Get the email/account name for the connected OAuth account."""
    return _get_oauth_account_detail(provider, access_token).get('account', '')


def _get_oauth_account_detail(provider: str, access_token: str) -> dict:
    """{'account': display string, 'detail': optional dict}. Best effort."""
    if not access_token:
        return {'account': ''}
    try:
        if provider == 'google':
            resp = requests.get(
                'https://www.googleapis.com/oauth2/v2/userinfo',
                headers={'Authorization': f'Bearer {access_token}'},
                timeout=5,
            )
            if resp.ok:
                return {'account': resp.json().get('email', '')}
        elif provider == 'facebook':
            resp = requests.get(
                'https://graph.facebook.com/me?fields=name,email',
                headers={'Authorization': f'Bearer {access_token}'},
                timeout=5,
            )
            if resp.ok:
                data = resp.json()
                return {'account': data.get('email', data.get('name', ''))}
        elif provider == 'github':
            resp = requests.get(
                'https://api.github.com/user',
                headers={'Authorization': f'Bearer {access_token}',
                         'Accept': 'application/vnd.github+json'},
                timeout=5,
            )
            if resp.ok:
                data = resp.json()
                return {'account': data.get('login', '') or data.get('name', '')}
        elif provider == 'netlify':
            resp = requests.get(
                'https://api.netlify.com/api/v1/user',
                headers={'Authorization': f'Bearer {access_token}'},
                timeout=5,
            )
            if resp.ok:
                data = resp.json()
                return {'account': data.get('email', '') or data.get('full_name', '')}
        elif provider == 'supabase':
            from services.connectors import supabase_account_info
            info = supabase_account_info(access_token)
            orgs = ', '.join(o['name'] for o in info.get('orgs', []) if o.get('name'))
            return {'account': info.get('email') or orgs, 'detail': info}
        elif provider == 'jobber':
            from services.mcp_connectors_proxy import _JOBBER_GRAPHQL_URL, _JOBBER_GRAPHQL_VERSION
            resp = requests.post(
                _JOBBER_GRAPHQL_URL,
                headers={
                    'Authorization': f'Bearer {access_token}',
                    'X-JOBBER-GRAPHQL-VERSION': _JOBBER_GRAPHQL_VERSION,
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                },
                json={'query': 'query AccountInfo { account { id name } }'},
                timeout=5,
            )
            if resp.ok:
                body = resp.json()
                if isinstance(body, dict) and not body.get('errors'):
                    data = body.get('data')
                    acct = data.get('account') if isinstance(data, dict) else None
                    if isinstance(acct, dict):
                        return {'account': acct.get('name', '') or acct.get('id', ''), 'detail': acct}
    except Exception:
        pass
    return {'account': ''}


def _token_fresh(token_data: dict, now: Optional[float] = None) -> tuple[bool, Optional[str]]:
    """Return (is_fresh_or_non_expiring, access_token_or_None)."""
    access = token_data.get('access_token')
    if not access:
        return False, None
    expires_at = token_data.get('expires_at', '')
    if not expires_at:
        return True, access  # non-expiring token
    try:
        exp_ts = datetime.fromisoformat(expires_at).timestamp()
    except ValueError:
        exp_ts = 0
    now_ts = time.time() if now is None else now
    if exp_ts > now_ts + 60:
        return True, access
    return False, None


def get_fresh_oauth_token(username: str, cred_id: str) -> Optional[str]:
    """
    Get a fresh OAuth access token, auto-refreshing if expired.
    Uses per-tenant per-credential fcntl.flock with double-checked re-read so
    concurrent callers never race rotating refresh tokens (e.g. Intuit QBO)
    and legacy plaintext migration NEVER runs outside the lock.
    Returns the access_token string or None.
    """
    token_path = _vault_oauth_path(username, cred_id)
    if not _safe_exists(token_path):
        return None

    # Read-only fast path (NEVER mutates disk outside _oauth_refresh_lock).
    token_data = _read_oauth_token(username, cred_id, auto_migrate=False)
    if token_data.get('needs_reconnect'):
        return None
    fresh, access = _token_fresh(token_data)
    if fresh:
        if _needs_plaintext_migration(username, cred_id):
            token_data = _migrate_oauth_token_locked(username, cred_id)
            _, access = _token_fresh(token_data)
        return access
    if not token_data.get('access_token'):
        return None

    with _oauth_refresh_lock(username, cred_id):
        # Double-check after acquiring lock: another worker may have rotated/refreshed already.
        # Legacy plaintext migration (if any) happens safely here inside the lock.
        token_data = _read_oauth_token(username, cred_id, auto_migrate=True)
        if token_data.get('needs_reconnect'):
            return None
        fresh, access = _token_fresh(token_data)
        if fresh:
            return access
        if _needs_plaintext_migration(username, cred_id):
            # the vault cannot be written: a refresh would spend the old refresh token and lose the new one
            logger.error('[vault] %s/%s not refreshed: the vault cannot be written', username, cred_id)
            return None
        rt = token_data.get('refresh_token', '')
        if not rt:
            return None
        refreshed = _refresh_oauth_token(cred_id, rt)
        if not refreshed:
            return None
        if refreshed.get('_provider_rejected'):
            token_data['needs_reconnect'] = True
            token_data['needs_reconnect_at'] = _now_iso()
            if refreshed.get('error_code'):
                token_data['needs_reconnect_reason'] = str(refreshed['error_code'])[:120]
            try:
                _write_oauth_token(username, cred_id, token_data)
            except Exception as exc:
                logger.error('[vault] %s/%s failed to persist needs_reconnect: %s', username, cred_id, exc)
            else:
                try:
                    from services.mcp_connectors_proxy import notify_tools_list_changed
                    notify_tools_list_changed(username, reason='oauth_needs_reconnect', connector_id=cred_id)
                except Exception:
                    pass
            return None
        token_data.pop('needs_reconnect', None)
        token_data.pop('needs_reconnect_at', None)
        token_data.pop('needs_reconnect_reason', None)
        token_data.update(refreshed)
        _write_oauth_token(username, cred_id, token_data)
        return token_data.get('access_token')


def _refresh_oauth_token(cred_id: str, refresh_token: str) -> Optional[dict]:
    """Refresh an OAuth token.

    Uses the same app-credential resolution as authorize/exchange
    (.platform-oauth.env first, legacy platform-oauth.json second). It used to
    read ONLY the legacy json, so every env-configured provider failed to
    refresh and went dark when its first access token expired.
    """
    cat_entry = get_catalog_credential(cred_id)
    if not cat_entry:
        return None

    oauth_cfg = cat_entry.get('oauth', {})
    app_creds = _get_oauth_app_creds(cat_entry, os.getenv('DOMAIN', 'localhost'))
    if not app_creds:
        return None

    data = _token_request(oauth_cfg, app_creds, {
        'refresh_token': refresh_token,
        'grant_type': 'refresh_token',
    })
    if not data.get('access_token'):
        logger.error(f"OAuth refresh failed for {cred_id}: {data.get('error', 'no access token')}")
        if data.get('_provider_rejected'):
            return {
                '_provider_rejected': True,
                'error_code': data.get('error_code') or 'refresh_rejected',
            }
        return None
    return {
        'access_token': data['access_token'],
        'expires_at': _expires_at_from(data),
        # Some providers rotate the refresh token (GitHub always does)
        'refresh_token': data.get('refresh_token', refresh_token),
    }


def _revoke_provider_grant(cat_entry: dict, token_data: dict):
    """Best effort: tell the provider we are done, so the grant does not stay
    live on their side after a Disconnect. Never blocks the disconnect."""
    oauth_cfg = (cat_entry or {}).get('oauth', {}) or {}
    provider = oauth_cfg.get('provider', '')
    app_creds = _get_oauth_app_creds(cat_entry, os.getenv('DOMAIN', 'localhost'))
    if not app_creds:
        return
    try:
        if provider == 'supabase' and token_data.get('refresh_token'):
            # POST /v1/oauth/revoke {client_id, client_secret, refresh_token} (Management API spec)
            requests.post('https://api.supabase.com/v1/oauth/revoke', json={
                'client_id': app_creds['client_id'],
                'client_secret': app_creds['client_secret'],
                'refresh_token': token_data['refresh_token'],
            }, timeout=10)
        elif provider == 'github' and token_data.get('access_token'):
            # DELETE /applications/{client_id}/grant — revokes the user's grant
            requests.delete(
                f"https://api.github.com/applications/{app_creds['client_id']}/grant",
                auth=(app_creds['client_id'], app_creds['client_secret']),
                json={'access_token': token_data['access_token']},
                headers={'Accept': 'application/vnd.github+json'}, timeout=10)
    except Exception as exc:
        logger.warning(f"[vault] revoke at {provider} failed (disconnect continues): {exc.__class__.__name__}")


def disconnect_oauth(username: str, cred_id: str):
    """Disconnect an OAuth connection — revoke at the provider (best effort),
    then move the token file aside (never deleted)."""
    token_path = _vault_oauth_path(username, cred_id)
    if _safe_exists(token_path):
        with _oauth_refresh_lock(username, cred_id):
            if _safe_exists(token_path):
                cat_entry = get_catalog_credential(cred_id)
                if cat_entry:
                    _revoke_provider_grant(cat_entry, _read_oauth_token(username, cred_id, auto_migrate=False))
                # Rename to .revoked instead of deleting
                revoked_path = token_path.with_suffix('.revoked')
                token_path.rename(revoked_path)

    with _vault_lock(username):
        vault = read_vault(username)
        creds = vault.get('credentials', {})
        if cred_id in creds:
            del creds[cred_id]
            _write_vault(username, vault)

    try:
        from services.mcp_connectors_proxy import notify_tools_list_changed
        notify_tools_list_changed(username, reason='oauth_disconnected', connector_id=cred_id)
    except Exception:
        pass


def _read_vault_strict(username: str) -> tuple[Optional[dict], bool]:
    """Read credentials.json distinguishing missing vs corrupt/unreadable.

    Returns (vault_dict_or_None, is_corrupt):
      - Missing file -> ({}, False)
      - Non-regular path (dir/symlink), unreadable, bad JSON, or non-dict -> (None, True)
    """
    p = _vault_creds_path(username)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return {}, False
    except OSError:
        return None, True
    if not stat.S_ISREG(st.st_mode):
        return None, True
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        return None, True
    if not isinstance(data, dict):
        return None, True
    if 'credentials' in data and not isinstance(data['credentials'], dict):
        return None, True
    return data, False


def _entry_enabled_strict(vault_data: dict, cred_id: str) -> bool:
    creds = vault_data.get('credentials', {})
    if cred_id not in creds:
        return True
    entry = creds[cred_id]
    if not isinstance(entry, dict):
        return False
    if 'enabled' not in entry:
        return True
    return entry['enabled'] is True


def get_oauth_status(username: str, cred_id: str) -> dict:
    """Get the status of an OAuth connection.

    Fails closed (enabled=False, vault_corrupt=True) if credentials.json is corrupt
    or unreadable so a paused connector can never quietly resume on disk corruption.
    """
    token_path = _vault_oauth_path(username, cred_id)
    if not _safe_exists(token_path):
        return {'connected': False}

    token_data = _read_oauth_token(username, cred_id)
    if not _oauth_token_connected(token_data):
        out = {'connected': False}
        if token_data.get('needs_reconnect'):
            out['needs_reconnect'] = True
        return out

    vault_data, vault_corrupt = _read_vault_strict(username)
    if vault_corrupt or vault_data is None:
        logger.error('vault: credentials.json corrupt/unreadable for %s; failing closed on enabled state', cred_id)
        out = {
            'connected': True,
            'enabled': False,
            'vault_corrupt': True,
            'account': token_data.get('connected_account', ''),
            'connected_at': token_data.get('connected_at', ''),
            'scopes': token_data.get('scopes', []),
        }
        if token_data.get('account_detail'):
            out['account_detail'] = token_data['account_detail']
        return out

    out = {
        'connected': True,
        'enabled': _entry_enabled_strict(vault_data, cred_id),
        'account': token_data.get('connected_account', ''),
        'connected_at': token_data.get('connected_at', ''),
        'scopes': token_data.get('scopes', []),
    }
    if token_data.get('account_detail'):
        out['account_detail'] = token_data['account_detail']
    return out


def is_connector_enabled(username: str, cred_id: str) -> bool:
    """Return True iff the OAuth connector is connected, vault is intact, and not paused."""
    st = get_oauth_status(username, cred_id)
    return bool(st.get('connected') and st.get('enabled') is True and not st.get('vault_corrupt'))


def set_connector_enabled(username: str, cred_id: str, enabled: bool) -> dict:
    """Toggle a connected OAuth connector ON or OFF in vault/credentials.json.

    Single source of truth shared across the chat + menu, Plugin & Connector
    Explorer, and Admin Panel. Fails closed on unknown or unconnected ids.
    """
    cat = get_catalog_credential(cred_id)
    if not cat:
        from services.custom_connectors import is_active as _custom_active
        known = _custom_active(username, cred_id)   # one the owner created
    else:
        known = cat.get('type') == 'oauth2'
    if not known:
        return {
            'ok': False,
            'code': 'unknown_connector',
            'error': f'Unknown connector: {cred_id}',
            'status': 404,
        }

    token_path = _vault_oauth_path(username, cred_id)
    if not _safe_exists(token_path) or not _oauth_token_connected(_read_oauth_token(username, cred_id, auto_migrate=False)):
        return {
            'ok': False,
            'code': 'not_connected',
            'error': 'Connect this service before toggling it on or off.',
            'status': 409,
        }

    ensure_vault(username)
    with _vault_lock(username):
        vault = read_vault(username)
        creds = vault.setdefault('credentials', {})
        entry = dict(creds.get(cred_id, {}) or {})
        if not cat and enabled and not _entry_enabled_strict(vault, cred_id):
            # Also here: taking it back when it was switched off may have failed.
            from services.custom_connectors import take_back_writing
            if not take_back_writing(username, cred_id):
                return {
                    'ok': False,
                    'code': 'policy_corrupt',
                    'error': 'It stays switched off: the permission to change things could not be taken back.',
                    'status': 503,
                }
        if not cat and enabled:
            # One the owner created is also off when its permissions say so. This switch is the only one they see.
            from services import mcp_connectors_proxy as _proxy
            policy = _proxy.get_connector_policy(username, cred_id)
            if not policy['enabled'] and not policy.get('corrupt_policy'):
                _proxy.set_connector_policy(username, cred_id, enabled=True, allow_write=False, allow_destructive=False)
        entry['enabled'] = bool(enabled)
        entry['updated'] = _now_iso()
        entry.setdefault('source', 'oauth')
        creds[cred_id] = entry
        _write_vault(username, vault)
    if not cat and not enabled:
        from services.custom_connectors import take_back_writing
        if not take_back_writing(username, cred_id):
            return {
                'ok': False,
                'code': 'policy_corrupt',
                'error': 'It is switched off, but the permission to change things could not be taken back.',
                'status': 503,
            }

    try:
        from services.mcp_connectors_proxy import _policy_path, notify_tools_list_changed
        if _policy_path(username).exists():
            notify_tools_list_changed(
                username,
                reason='connector_enabled' if enabled else 'connector_paused',
                connector_id=cred_id,
            )
    except Exception:
        pass

    return {
        'ok': True,
        'id': cred_id,
        'connected': True,
        'enabled': bool(enabled),
    }


# ---------------------------------------------------------------------------
# Model selection helpers — for the model dropdown in connections UI
# ---------------------------------------------------------------------------
def get_available_models(username: str) -> list[dict]:
    """
    Get all models available to a client based on their connected LLM providers.
    Returns list of {"id": "mx/ModelName", "name": "...", "provider": "...", ...}
    """
    catalog = get_merged_catalog()
    vault = read_vault(username)
    vault_creds = vault.get('credentials', {})

    models = []
    for entry in catalog:
        cred_id = entry['id']
        if entry.get('group') != 'LLM Providers':
            continue

        # Check if key exists
        vault_entry = vault_creds.get(cred_id, {})
        has_key = bool(vault_entry.get('value'))
        if not has_key and entry.get('env_var'):
            has_key = bool(os.environ.get(entry['env_var'], ''))

        if not has_key:
            continue

        # Get models from openclaw consumer config
        oc_cfg = entry.get('consumers', {}).get('openclaw', {})
        if oc_cfg.get('type') != 'openclaw_provider':
            continue

        provider_id = oc_cfg['provider_id']
        for model in oc_cfg.get('models', []):
            models.append({
                'id': f"{provider_id}/{model['id']}",
                'name': model.get('name', model['id']),
                'provider': entry['name'],
                'provider_id': provider_id,
                'contextWindow': model.get('contextWindow', 0),
            })

    return models


def get_current_model_selection(username: str) -> dict:
    """Get current primary/fallback model selection from openclaw.json.

    Resolution order:
      1. /app/runtime/openclaw-client.json — Phase 1.5 single-file bind mount
         (bypasses 700-perm parent dir; read-only)
      2. <clients-root>/<user>/openclaw/openclaw.json — direct host path
         (usually fails PermissionError from the openvoiceui container)
      3. /app/runtime/openclaw.json — fallback runtime path

    The read is guarded against PermissionError so the Connections page
    still loads gracefully if none of the paths work.
    """
    _phase15_path = Path('/app/runtime/openclaw-client.json')
    if _safe_exists(_phase15_path):
        config_path = _phase15_path
    else:
        config_path = _CLIENTS_DIR / username / 'openclaw' / 'openclaw.json'
        if not _safe_exists(config_path):
            config_path = _OPENCLAW_CONFIG_PATH
    if not _safe_exists(config_path):
        return {'primary': '', 'fallback': '', 'unreadable': True}

    try:
        config = _parse_jsonc(config_path.read_text())
    except (PermissionError, OSError) as exc:
        logger.warning(
            f"Cannot read {config_path} for model selection ({exc}); "
            f"returning empty defaults. This is expected when openvoiceui "
            f"and openclaw containers run as different UIDs."
        )
        return {'primary': '', 'fallback': '', 'unreadable': True}
    except Exception as exc:
        logger.error(f"Failed to parse {config_path}: {exc}")
        return {'primary': '', 'fallback': '', 'unreadable': True}

    defaults = config.get('agents', {}).get('defaults', {})
    model_cfg = defaults.get('model', {})
    fallbacks = model_cfg.get('fallbacks', [])

    return {
        'primary': model_cfg.get('primary', ''),
        'fallback': fallbacks[0] if fallbacks else '',
    }


def set_model_selection(username: str, primary: str = None, fallback: str = None):
    """Update primary/fallback model selection in openclaw.json.

    Guarded the same way as get_current_model_selection — Phase 1 avoids
    crashing when the openvoiceui container can't write openclaw.json.
    Phase 2 (Vault v2) moves this into the vault itself.
    """
    config_path = _CLIENTS_DIR / username / 'openclaw' / 'openclaw.json'
    if not _safe_exists(config_path):
        config_path = _OPENCLAW_CONFIG_PATH
    if not _safe_exists(config_path):
        return {'ok': False, 'error': 'openclaw.json not found — cannot set model selection'}

    try:
        config = _parse_jsonc(config_path.read_text())
    except (PermissionError, OSError) as exc:
        logger.warning(
            f"Cannot read {config_path} to set model selection ({exc}); "
            f"skipping. Phase 2 will store model selection in the vault."
        )
        return {'ok': False, 'error': f'Cannot read openclaw.json ({exc})'}
    except Exception as exc:
        logger.error(f"Failed to parse {config_path}: {exc}")
        return {'ok': False, 'error': f'Failed to parse openclaw.json ({exc})'}

    defaults = config.setdefault('agents', {}).setdefault('defaults', {})
    model_cfg = defaults.setdefault('model', {})

    if primary:
        model_cfg['primary'] = primary
        defaults.setdefault('models', {})[primary] = {}
        defaults.setdefault('subagents', {})['model'] = primary

    if fallback is not None:
        model_cfg['fallbacks'] = [fallback] if fallback else []
        if fallback:
            defaults.setdefault('models', {})[fallback] = {}

    try:
        # In-place, NOT _write_json: openclaw.json is a single-file bind mount
        # on template-shaped tenants — tmp+rename breaks the mount.
        _write_json_inplace(config_path, config)
    except (PermissionError, OSError) as exc:
        # Report the failure honestly instead of returning success — a silent
        # no-op here is exactly the "model saved but nothing changed" bug
        # (ADMIN-BUG-1). Callers surface this to the admin.
        logger.warning(
            f"Cannot write {config_path} ({exc}); model selection update "
            f"failed. Use PUT /api/admin/ai-config (gateway config.patch) instead."
        )
        return {'ok': False, 'error': f'Cannot write openclaw.json ({exc})'}
    return {'ok': True}

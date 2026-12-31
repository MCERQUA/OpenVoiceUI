"""Zero-trust per-tenant loopback MCP connector proxy (Connectors PR 2).

Exposes vaulted OAuth2 credentials to each tenant's agent container as
Streamable HTTP MCP tools WITHOUT ever exposing raw access_token or
refresh_token values to the agent filesystem (.openclaw.env), env vars,
logs, or LLM tool outputs.

Security invariants:
  - Tenant identity comes ONLY from server-side JAMBOT_TENANT / DOMAIN
    (resolved via shared resolve_vault_tenant(), never caller params).
  - Read-only default: write and destructive tools are DISABLED until explicitly
    enabled per-connector in the tenant's server-side mcp-connector-policy.json
    (strict JSON booleans only; writable only via owner-gated /api/vault/ routes,
    never X-Agent-Key).
  - Fresh tokens are fetched on-demand via services.vault.get_fresh_oauth_token()
    and injected strictly into outbound Authorization: Bearer headers.
  - Outbound HTTPS requests enforce a per-tool upstream host allowlist, resolve
    DNS via services.connectors._resolve_addresses, refuse if ANY resolved IP is
    non-public, pin the TCP connection to the vetted IP with TLS SNI + cert
    hostname verification preserved, and disable redirects.
  - Metrics and notifications/tools/list_changed events are persisted atomically
    under flock in mcp-connector-state.json so multi-worker Gunicorn processes
    share consistent counters and notifications.
  - Every tool response and error string is scrubbed for raw access/refresh
    tokens (plus URL-encoded and Bearer-prefixed echoes), followed by a
    fail-closed final containment assertion before returning to the caller.
  - Kill switch: MCP_CONNECTORS_PROXY_OFF=1 disables all tool execution (503).
"""
from __future__ import annotations

import base64
import contextlib
import dataclasses
import fcntl
import html
import functools
import json
import logging
import os
import re
import stat
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote, quote_plus, urlparse, urlunparse

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

_TENANT_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
_CRED_ID_RE = re.compile(r'^[a-z0-9_-]{1,64}$')
_SAFE_SLUG_RE = re.compile(r'^[A-Za-z0-9_.-]{1,100}$')
_SAFE_HOST_RE = re.compile(
    r'^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    r'(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$'
)
_BEARER_ECHO_RE = re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}')
_REDACTED = '[REDACTED_SECRET]'
_POLICY_FILENAME = 'mcp-connector-policy.json'
_POLICY_LOCK_FILENAME = 'mcp-connector-policy.lock'
_STATE_FILENAME = 'mcp-connector-state.json'
_STATE_LOCK_FILENAME = 'mcp-connector-state.lock'
_MAX_NOTIFICATIONS = 50
_VALID_ACCESS_LEVELS = frozenset({'read', 'write', 'destructive'})


class PolicyCorruptError(RuntimeError):
    """Raised when mcp-connector-policy.json on disk is corrupt/malformed and must not be overwritten."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_proxy_disabled() -> bool:
    """Kill switch: MCP_CONNECTORS_PROXY_OFF=1|true|yes disables proxy cleanly."""
    val = (os.getenv('MCP_CONNECTORS_PROXY_OFF') or '').strip().lower()
    return val in ('1', 'true', 'yes', 'on')


def resolve_vault_tenant(*, allow_default: bool = False) -> Optional[str]:
    """Re-export single canonical DOMAIN-first resolver from services.vault."""
    from services.vault import resolve_vault_tenant as _resolve
    return _resolve(allow_default=allow_default)


def _is_safe_slug(value: str) -> bool:
    """Validate path-segment slugs (owner/repo/site_id), strictly refusing '.' / '..'."""
    if not value or not _SAFE_SLUG_RE.fullmatch(value):
        return False
    if value in ('.', '..') or '..' in value:
        return False
    return True


def _validate_tenant(tenant: str) -> str:
    t = str(tenant or '').strip()
    if not _TENANT_RE.fullmatch(t):
        raise ValueError('Invalid tenant identifier')
    return t


def is_cred_id(value: Any) -> bool:
    """The one place that says what a credential or connector id is. Exactly that spelling: an id that
    would have to be cleaned first is not an id, so a check on it and the code after it mean the same one."""
    return isinstance(value, str) and _CRED_ID_RE.fullmatch(value) is not None


def refuse_other_spellings():
    """before_request for every blueprint with an id in its addresses, ahead of any other check there."""
    from flask import jsonify, request
    if all(is_cred_id(v) for v in (request.view_args or {}).values()):
        return None
    return jsonify({'ok': False, 'code': 'invalid_id', 'error': 'That is not a valid id.'}), 400


def _validate_cred_id(cred_id: str) -> str:
    if not is_cred_id(cred_id):
        raise ValueError('Invalid connector identifier')
    return cred_id


def _require_bool(value: Any, field_name: str) -> bool:
    """Accept ONLY real Python/JSON booleans (never bool('false') -> True)."""
    if not isinstance(value, bool):
        raise ValueError(f'{field_name} must be a JSON boolean (true or false)')
    return value


def _require_str_list(value: Any, field_name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ValueError(f'{field_name} must be a list of strings')
    return sorted({x.strip() for x in value if x.strip()})


def _policy_path(tenant: str) -> Path:
    from services import vault as _vault
    return _vault._vault_dir(_validate_tenant(tenant)) / _POLICY_FILENAME


def _policy_lock_path(tenant: str) -> Path:
    from services import vault as _vault
    return _vault._vault_dir(_validate_tenant(tenant)) / _POLICY_LOCK_FILENAME


def _state_path(tenant: str) -> Path:
    from services import vault as _vault
    return _vault._vault_dir(_validate_tenant(tenant)) / _STATE_FILENAME


def _state_lock_path(tenant: str) -> Path:
    from services import vault as _vault
    return _vault._vault_dir(_validate_tenant(tenant)) / _STATE_LOCK_FILENAME


@contextlib.contextmanager
def _file_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f'.{path.name}.', suffix='.tmp')
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(payload, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, str(path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _default_policy_doc() -> dict[str, Any]:
    return {
        'version': 1,
        'tools_list_version': 1,
        'connectors': {},
    }


def _default_connector_policy() -> dict[str, Any]:
    return {
        'enabled': True,
        'allow_write': False,
        'allow_destructive': False,
        'allowed_tools': [],
        'denied_tools': [],
    }


def _corrupt_policy_doc() -> dict[str, Any]:
    return {
        'version': 1,
        'tools_list_version': 1,
        'connectors': {},
        '_corrupt': True,
    }


def _read_policy_unlocked(tenant: str) -> dict[str, Any]:
    p = _policy_path(tenant)
    try:
        st_pol = os.lstat(p)
    except FileNotFoundError:
        return _default_policy_doc()
    except OSError:
        logger.error('mcp_connectors_proxy: policy path unreadable for tenant; failing closed')
        return _corrupt_policy_doc()
    if not stat.S_ISREG(st_pol.st_mode):
        logger.error('mcp_connectors_proxy: policy path is not a regular file (dir/symlink); failing closed')
        return _corrupt_policy_doc()
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        # Fail CLOSED on corrupt/unparseable policy: never re-enable disabled
        # connectors or drop denied_tools.
        logger.error('mcp_connectors_proxy: corrupt policy file for tenant; failing closed (all tools refused)')
        return _corrupt_policy_doc()
    if not isinstance(data, dict):
        logger.error('mcp_connectors_proxy: non-object policy file for tenant; failing closed')
        return _corrupt_policy_doc()
    connectors = data.get('connectors')
    if not isinstance(connectors, dict):
        logger.error('mcp_connectors_proxy: invalid connectors map in policy file; failing closed')
        return _corrupt_policy_doc()
    ver = data.get('tools_list_version', 1)
    if not isinstance(ver, int) or isinstance(ver, bool) or ver < 1:
        ver = 1
    return {
        'version': 1,
        'tools_list_version': ver,
        'connectors': connectors,
        '_corrupt': False,
    }


def _connector_entry_valid_lists(raw: dict[str, Any]) -> bool:
    """True iff optional allowed_tools / denied_tools fields are valid lists of strings."""
    for key in ('allowed_tools', 'denied_tools'):
        if key in raw:
            val = raw[key]
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                return False
    return True


def _corrupt_connector_policy(cid: str, version: int) -> dict[str, Any]:
    return {
        'connector_id': cid,
        'tools_list_version': version,
        'enabled': False,
        'allow_write': False,
        'allow_destructive': False,
        'allowed_tools': [],
        'denied_tools': [],
        'corrupt_policy': True,
    }


def get_connector_policy(tenant: str, cred_id: str) -> dict[str, Any]:
    cid = _validate_cred_id(cred_id)
    doc = _read_policy_unlocked(tenant)
    if doc.get('_corrupt'):
        return _corrupt_connector_policy(cid, doc['tools_list_version'])
    connectors = doc.get('connectors', {})
    base = _default_connector_policy()
    if cid in connectors:
        raw = connectors[cid]
        # Malformed connector entry on disk (e.g. `"github": null`, list, string, or
        # non-list denied_tools/allowed_tools) MUST fail closed — never default to enabled!
        if not isinstance(raw, dict) or not _connector_entry_valid_lists(raw):
            logger.error(
                'mcp_connectors_proxy: malformed policy entry for connector=%s on disk; failing closed',
                cid,
            )
            return _corrupt_connector_policy(cid, doc['tools_list_version'])
        # Non-boolean values stored on disk (e.g. "false" or 1) MUST read as disabled (False).
        if 'enabled' in raw:
            base['enabled'] = raw['enabled'] is True
        if 'allow_write' in raw:
            base['allow_write'] = raw['allow_write'] is True
        if 'allow_destructive' in raw:
            base['allow_destructive'] = raw['allow_destructive'] is True
        if 'allowed_tools' in raw:
            base['allowed_tools'] = list(raw['allowed_tools'])
        if 'denied_tools' in raw:
            base['denied_tools'] = list(raw['denied_tools'])
        if raw.get('updated_at'):
            base['updated_at'] = str(raw['updated_at'])
    return {
        'connector_id': cid,
        'tools_list_version': doc['tools_list_version'],
        **base,
    }


def set_connector_policy(
    tenant: str,
    cred_id: str,
    *,
    enabled: Optional[bool] = None,
    allow_write: Optional[bool] = None,
    allow_destructive: Optional[bool] = None,
    allowed_tools: Optional[list[str]] = None,
    denied_tools: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Persist per-connector scope policy atomically and emit tools/list_changed.

    Strictly validates JSON booleans (rejects strings like 'false' or ints with ValueError).
    NEVER overwrites a corrupt policy file on disk (raises PolicyCorruptError and leaves
    the original bytes untouched so disabled connectors/denied_tools cannot be resurrected).
    """
    t = _validate_tenant(tenant)
    cid = _validate_cred_id(cred_id)
    parsed_enabled = _require_bool(enabled, 'enabled') if enabled is not None else None
    parsed_write = _require_bool(allow_write, 'allow_write') if allow_write is not None else None
    parsed_destr = _require_bool(allow_destructive, 'allow_destructive') if allow_destructive is not None else None
    parsed_allowed = _require_str_list(allowed_tools, 'allowed_tools') if allowed_tools is not None else None
    parsed_denied = _require_str_list(denied_tools, 'denied_tools') if denied_tools is not None else None

    with _file_lock(_policy_lock_path(t)):
        doc = _read_policy_unlocked(t)
        if doc.get('_corrupt'):
            raise PolicyCorruptError(
                'Connector policy file is corrupt; refusing write to preserve fail-closed state'
            )
        connectors = doc['connectors']
        if cid in connectors:
            existing = connectors[cid]
            if not isinstance(existing, dict) or not _connector_entry_valid_lists(existing):
                raise PolicyCorruptError(
                    f'Stored policy entry for {cid} is malformed; refusing overwrite to preserve fail-closed state'
                )
        else:
            existing = None

        entry = dict(_default_connector_policy())
        if isinstance(existing, dict):
            if 'enabled' in existing:
                entry['enabled'] = existing['enabled'] is True
            if 'allow_write' in existing:
                entry['allow_write'] = existing['allow_write'] is True
            if 'allow_destructive' in existing:
                entry['allow_destructive'] = existing['allow_destructive'] is True
            if 'allowed_tools' in existing:
                entry['allowed_tools'] = list(existing['allowed_tools'])
            if 'denied_tools' in existing:
                entry['denied_tools'] = list(existing['denied_tools'])
        if parsed_enabled is not None:
            entry['enabled'] = parsed_enabled
        if parsed_write is not None:
            entry['allow_write'] = parsed_write
        if parsed_destr is not None:
            entry['allow_destructive'] = parsed_destr
        if parsed_allowed is not None:
            entry['allowed_tools'] = parsed_allowed
        if parsed_denied is not None:
            entry['denied_tools'] = parsed_denied
        entry['updated_at'] = _now_iso()
        connectors[cid] = entry
        new_ver = int(doc.get('tools_list_version', 1)) + 1
        to_write = {
            'version': 1,
            'tools_list_version': new_ver,
            'connectors': connectors,
        }
        _atomic_write_json(_policy_path(t), to_write)

    _record_notification_best_effort(t, new_ver, reason='policy_updated', connector_id=cid)
    return {
        'connector_id': cid,
        'tools_list_version': new_ver,
        **entry,
    }


def notify_tools_list_changed(tenant: str, *, reason: str, connector_id: str = '') -> int:
    """Bump tools_list_version and persist a notifications/tools/list_changed event.

    NEVER overwrites a corrupt policy file on disk: if mcp-connector-policy.json is
    corrupt/unparseable, original bytes stay untouched, an error is logged, and the
    caller (e.g. credential delete / OAuth disconnect) completes cleanly.
    """
    t = _validate_tenant(tenant)
    cid = str(connector_id or '').strip()
    with _file_lock(_policy_lock_path(t)):
        doc = _read_policy_unlocked(t)
        if doc.get('_corrupt'):
            logger.error(
                'mcp_connectors_proxy: policy file is corrupt; skipping policy rewrite during %s (connector=%s)',
                reason,
                cid,
            )
            cur_ver = int(doc.get('tools_list_version', 1))
        else:
            cur_ver = int(doc.get('tools_list_version', 1)) + 1
            to_write = {
                'version': 1,
                'tools_list_version': cur_ver,
                'connectors': doc['connectors'],
            }
            _atomic_write_json(_policy_path(t), to_write)
    _record_notification_best_effort(t, cur_ver, reason=reason, connector_id=cid)
    return cur_ver


# ---------------------------------------------------------------------------
# Multi-worker file-backed per-tenant telemetry & notifications
# ---------------------------------------------------------------------------

def _default_state_doc() -> dict[str, Any]:
    return {
        'version': 1,
        'calls_ok': 0,
        'calls_refused': 0,
        'scrubber_trips': 0,
        'notifications_sent': 0,
        'last_event_at': None,
        'notifications': [],
    }


def _read_state_unlocked(tenant: str) -> dict[str, Any]:
    p = _state_path(tenant)
    if not p.is_file():
        return _default_state_doc()
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        return _default_state_doc()
    if not isinstance(data, dict):
        return _default_state_doc()
    out = _default_state_doc()
    for k in ('calls_ok', 'calls_refused', 'scrubber_trips', 'notifications_sent'):
        v = data.get(k, 0)
        out[k] = int(v) if isinstance(v, int) and v >= 0 else 0
    out['last_event_at'] = data.get('last_event_at') if isinstance(data.get('last_event_at'), str) else None
    notifs = data.get('notifications')
    out['notifications'] = list(notifs[-_MAX_NOTIFICATIONS:]) if isinstance(notifs, list) else []
    return out


def _inc_metric(tenant: str, key: str, delta: int = 1) -> None:
    t = _validate_tenant(tenant)
    with _file_lock(_state_lock_path(t)):
        st = _read_state_unlocked(t)
        st[key] = int(st.get(key, 0)) + int(delta)
        st['last_event_at'] = _now_iso()
        _atomic_write_json(_state_path(t), st)


def _inc_metric_best_effort(tenant: str, key: str, delta: int = 1) -> None:
    """Persist metrics without turning a completed upstream call into HTTP 500."""
    try:
        _inc_metric(tenant, key, delta)
    except Exception as exc:  # noqa: BLE001 -- never fail caller after upstream write
        logger.error(
            'mcp_connectors_proxy: failed to persist metric %s (%s); returning upstream result cleanly',
            key,
            exc.__class__.__name__,
        )


def _record_notification(tenant: str, version: int, *, reason: str, connector_id: str = '') -> dict[str, Any]:
    t = _validate_tenant(tenant)
    event = {
        'jsonrpc': '2.0',
        'method': 'notifications/tools/list_changed',
        'params': {
            'version': int(version),
            'reason': str(reason),
            'connector_id': str(connector_id),
            'ts': _now_iso(),
        },
    }
    with _file_lock(_state_lock_path(t)):
        st = _read_state_unlocked(t)
        notifs = list(st.get('notifications') or [])
        notifs.append(event)
        st['notifications'] = notifs[-_MAX_NOTIFICATIONS:]
        st['notifications_sent'] = int(st.get('notifications_sent', 0)) + 1
        st['last_event_at'] = event['params']['ts']
        _atomic_write_json(_state_path(t), st)
    return event


def _record_notification_best_effort(tenant: str, version: int, *, reason: str, connector_id: str = '') -> None:
    """Persist notification without turning an already-saved policy/vault update into HTTP 500."""
    try:
        _record_notification(tenant, version, reason=reason, connector_id=connector_id)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            'mcp_connectors_proxy: failed to persist notification for %s (%s); policy save preserved',
            reason,
            exc.__class__.__name__,
        )


def get_notifications(tenant: str, since_version: int = 0) -> list[dict[str, Any]]:
    t = _validate_tenant(tenant)
    st = _read_state_unlocked(t)
    return [
        dict(ev)
        for ev in st.get('notifications', [])
        if isinstance(ev, dict) and int(ev.get('params', {}).get('version', 0)) > int(since_version)
    ]


def reset_runtime_state_for_tests(tenant: Optional[str] = None) -> None:
    """Reset state file for a synthetic test tenant (no-op if tenant is None)."""
    if not tenant:
        return
    t = _validate_tenant(tenant)
    p = _state_path(t)
    if p.parent.is_dir():
        with _file_lock(_state_lock_path(t)):
            _atomic_write_json(p, _default_state_doc())


# ---------------------------------------------------------------------------
# Secret Scrubber (zero-leak guarantee)
# ---------------------------------------------------------------------------

def _expand_secret_variants(secrets: list[str]) -> list[str]:
    """Build concrete secret substrings (raw + url-encoded + b64 + hex) to scrub."""
    variants: list[str] = []
    seen: set[str] = set()
    for raw in secrets:
        if not isinstance(raw, str):
            continue
        s = raw.strip()
        if len(s) < 6:
            continue
        encoded = [quote(s, safe=''), quote(s), quote_plus(s), quote_plus(s, safe='/')]
        candidates = [s, *encoded, html.escape(s)]
        try:
            data = s.encode('utf-8')
            candidates.append(data.hex())      # capitals are matched as well
            for b64 in (base64.b64encode(data).decode('ascii'), base64.urlsafe_b64encode(data).decode('ascii')):
                if len(b64) >= 8:
                    candidates += [b64, b64.rstrip('=')]
        except Exception:
            pass
        for cand in candidates:
            if cand and cand not in seen:
                seen.add(cand)
                variants.append(cand)
    variants.sort(key=len, reverse=True)
    return variants


def scrub_secrets(value: Any, secrets: list[str]) -> tuple[Any, int]:
    """Recursively scrub all secret variants and echoed Bearer tokens.

    Returns (scrubbed_value, trip_count).
    """
    variants = _expand_secret_variants(secrets)
    trips = 0

    def _scrub_str(text: str) -> str:
        nonlocal trips
        out = text
        for v in variants:
            # Any letter case: %2f for %2F, or an app that answers in capitals.
            if v.lower() in out.lower():
                out, n = re.subn(re.escape(v), _REDACTED, out, flags=re.IGNORECASE)
                trips += n
        if _BEARER_ECHO_RE.search(out):
            out, n = _BEARER_ECHO_RE.subn(f'Bearer {_REDACTED}', out)
            trips += n
        return out

    def _walk(obj: Any) -> Any:
        if isinstance(obj, str):
            return _scrub_str(obj)
        if isinstance(obj, dict):
            return {
                (_scrub_str(k) if isinstance(k, str) else k): _walk(v)
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [_walk(x) for x in obj]
        if isinstance(obj, tuple):
            return [_walk(x) for x in obj]
        return obj

    return _walk(value), trips


def _contains_any_secret(serialized: str, secrets: list[str]) -> bool:
    for v in _expand_secret_variants(secrets):
        if v.lower() in serialized.lower():
            return True
    return False


# ---------------------------------------------------------------------------
# Tool Definitions & SSRF-Safe Pinned-IP Outbound HTTPS Execution
# ---------------------------------------------------------------------------

HttpCallable = Callable[..., Any]


@dataclasses.dataclass(frozen=True)
class ConnectorTool:
    name: str
    connector_id: str
    description: str
    access_level: str  # 'read' | 'write' | 'destructive'
    input_schema: dict[str, Any]
    executor: Callable[[str, dict[str, Any], HttpCallable], dict[str, Any]]
    allowed_hosts: tuple[str, ...]
    required_scope: str = ''
    max_response_bytes: Optional[int] = None  # set for connectors the owner created (strict reading)

    def to_mcp_descriptor(self) -> dict[str, Any]:
        return {
            'name': self.name,
            'description': self.description,
            'inputSchema': self.input_schema,
            'annotations': {
                'connectorId': self.connector_id,
                'accessLevel': self.access_level,
                'readOnlyHint': self.access_level == 'read',
                'destructiveHint': self.access_level == 'destructive',
            },
        }


class _PinnedIPHTTPSAdapter(HTTPAdapter):
    """HTTPAdapter pinning TCP connections to a vetted public IP while keeping
    original TLS SNI (`server_hostname`) and cert hostname check (`assert_hostname`)."""

    def __init__(self, target_host: str, pinned_ip: str, **kwargs: Any):
        self.target_host = target_host
        self.pinned_ip = pinned_ip
        super().__init__(**kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pool_kwargs['assert_hostname'] = self.target_host
        pool_kwargs['server_hostname'] = self.target_host
        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)


def _pin_url_to_ip(url: str, host: str, port: int, pinned_ip: str) -> str:
    parsed = urlparse(url)
    ip_host = f'[{pinned_ip}]' if ':' in pinned_ip else pinned_ip
    netloc = ip_host if port == 443 else f'{ip_host}:{port}'
    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, ''))


def _resolve_and_vet_host(host: str, port: int, allowed_hosts: Optional[tuple[str, ...]] = None) -> str:
    """Enforce host allowlist + resolve DNS + verify EVERY resolved IP is public.

    Returns the first vetted public IP string; raises PermissionError on any violation.
    """
    clean_host = (host or '').strip().lower()
    if not clean_host or not _SAFE_HOST_RE.fullmatch(clean_host):
        raise PermissionError('Invalid or disallowed upstream connector hostname')
    if allowed_hosts is not None:
        normalized_allow = {h.strip().lower() for h in allowed_hosts if h and h.strip()}
        if clean_host not in normalized_allow:
            raise PermissionError(f'Upstream host {clean_host} is not on the tool allowlist')

    from services import connectors as _connectors
    try:
        addrs = _connectors._resolve_addresses(clean_host, port)
    except (OSError, UnicodeError, ValueError) as exc:
        raise PermissionError(f'Upstream host {clean_host} failed DNS resolution') from exc
    if not addrs:
        raise PermissionError(f'Upstream host {clean_host} resolved to no addresses')

    bad = [a for a in addrs if not _connectors._is_public_address(a)]
    if bad:
        raise PermissionError(f'Blocked non-public upstream connector address for {clean_host}')
    return addrs[0]


class ResponseTooLarge(RuntimeError):
    """The upstream answer passed the size limit; nothing of it is returned."""


class ResponseCompressed(ResponseTooLarge):
    """The answer came packed, so its real size is not known and it is not unpacked."""


def _read_capped(resp: Any, max_bytes: int) -> str:
    # No decompression: a small packed answer could unpack to any size.
    if (resp.headers.get('Content-Encoding') or 'identity').strip().lower() != 'identity':
        raise ResponseCompressed('compressed answer refused')
    body = bytearray()
    for chunk in resp.iter_content(16384):
        body += chunk
        if len(body) > max_bytes:
            raise ResponseTooLarge(f'answer larger than {max_bytes} bytes')
    return body.decode('utf-8', errors='replace')


def _default_ssrf_safe_http(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    params: Optional[dict[str, Any]] = None,
    json_body: Optional[dict[str, Any]] = None,
    timeout: float = 15.0,
    allowed_hosts: Optional[tuple[str, ...]] = None,
    max_bytes: Optional[int] = None,
) -> tuple[int, Any]:
    """SSRF-guarded outbound HTTPS request:
      1. Requires https:// and valid public hostname.
      2. Enforces per-tool allowed_hosts allowlist when provided.
      3. Resolves DNS via services.connectors._resolve_addresses and refuses if ANY
         resolved address is non-public (loopback, RFC1918, CGNAT, link-local, etc.).
      4. Pins the connection to the vetted public IP (prevents DNS rebinding) while
         preserving Host header, TLS SNI, and cert hostname verification.
      5. Disables HTTP redirects (allow_redirects=False).
      6. With max_bytes: reads at most that much, refuses compressed answers, and ignores
         proxy and .netrc settings from the environment (either could reroute or replace the key).
    """
    parsed = urlparse(url)
    if parsed.scheme != 'https' or not parsed.hostname:
        raise ValueError('Only HTTPS upstream connector URLs are permitted')
    host = parsed.hostname.lower()
    port = parsed.port or 443
    pinned_ip = _resolve_and_vet_host(host, port, allowed_hosts=allowed_hosts)
    pinned_url = _pin_url_to_ip(url, host, port, pinned_ip)

    req_headers = dict(headers or {})
    req_headers['Host'] = host if port == 443 else f'{host}:{port}'

    session = requests.Session()
    strict: dict[str, Any] = {}
    if max_bytes is not None:
        session.trust_env = False
        req_headers['Accept-Encoding'] = 'identity'
        strict['stream'] = True
    adapter = _PinnedIPHTTPSAdapter(target_host=host, pinned_ip=pinned_ip)
    session.mount('https://', adapter)
    try:
        resp = session.request(
            method.upper(),
            pinned_url,
            headers=req_headers,
            params=params,
            json=json_body,
            timeout=timeout,
            allow_redirects=False,
            verify=True,
            **strict,
        )
        text = _read_capped(resp, max_bytes) if max_bytes is not None else None
    finally:
        session.close()
    if text is not None:
        try:
            return resp.status_code, json.loads(text)
        except (ValueError, RecursionError):
            # Not shortened here: a cut through an echoed key would leave a piece the scrubber cannot see.
            return resp.status_code, {'text': text}
    try:
        payload = resp.json()
    except ValueError:
        payload = {'text': (resp.text or '')[:4000]}
    return resp.status_code, payload


def _bearer_headers(token: str, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    hdrs = {
        'Authorization': f'Bearer {token}',
        'Accept': 'application/json',
        'User-Agent': 'jambot-connector-mcp/1',
    }
    if extra:
        hdrs.update(extra)
    return hdrs


def _exec_github_get_user(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    status, data = http_fn(
        'GET',
        'https://api.github.com/user',
        headers=_bearer_headers(token, {'Accept': 'application/vnd.github+json'}),
    )
    return {'status': status, 'data': data}


def _exec_github_list_repos(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    per_page = max(1, min(100, int(args.get('per_page', 20))))
    status, data = http_fn(
        'GET',
        'https://api.github.com/user/repos',
        headers=_bearer_headers(token, {'Accept': 'application/vnd.github+json'}),
        params={'per_page': per_page, 'sort': 'updated'},
    )
    return {'status': status, 'data': data}


def _exec_github_create_issue(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    owner = str(args.get('owner', '')).strip()
    repo = str(args.get('repo', '')).strip()
    title = str(args.get('title', '')).strip()
    body = str(args.get('body', ''))
    if not _is_safe_slug(owner) or not _is_safe_slug(repo):
        raise ValueError('Invalid owner or repo slug')
    if not title:
        raise ValueError('title is required')
    status, data = http_fn(
        'POST',
        f'https://api.github.com/repos/{owner}/{repo}/issues',
        headers=_bearer_headers(token, {'Accept': 'application/vnd.github+json'}),
        json_body={'title': title, 'body': body},
    )
    return {'status': status, 'data': data}


def _exec_netlify_list_sites(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    per_page = max(1, min(100, int(args.get('per_page', 20))))
    status, data = http_fn(
        'GET',
        'https://api.netlify.com/api/v1/sites',
        headers=_bearer_headers(token),
        params={'per_page': per_page},
    )
    return {'status': status, 'data': data}


def _exec_netlify_trigger_build(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    site_id = str(args.get('site_id', '')).strip()
    if not _is_safe_slug(site_id):
        raise ValueError('Invalid site_id')
    status, data = http_fn(
        'POST',
        f'https://api.netlify.com/api/v1/sites/{site_id}/builds',
        headers=_bearer_headers(token),
        json_body={},
    )
    return {'status': status, 'data': data}


def _exec_supabase_list_projects(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    status, data = http_fn(
        'GET',
        'https://api.supabase.com/v1/projects',
        headers=_bearer_headers(token),
    )
    return {'status': status, 'data': data}


def _exec_supabase_list_orgs(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    status, data = http_fn(
        'GET',
        'https://api.supabase.com/v1/organizations',
        headers=_bearer_headers(token),
    )
    return {'status': status, 'data': data}


_JOBBER_GRAPHQL_URL = 'https://api.getjobber.com/api/graphql'
_JOBBER_GRAPHQL_VERSION = '2025-04-16'


def _jobber_headers(token: str) -> dict[str, str]:
    return _bearer_headers(token, {
        'X-JOBBER-GRAPHQL-VERSION': _JOBBER_GRAPHQL_VERSION,
        'Content-Type': 'application/json',
    })


def _jobber_bounded_first(raw: Any, default: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError('first must be an integer between 1 and 100')
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError('first must be an integer between 1 and 100') from exc
    return max(1, min(100, val))


def _exec_jobber_find_clients(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    first = _jobber_bounded_first(args.get('first'), 50)
    after = str(args.get('after') or '').strip() or None
    search_term = str(args.get('search_term') or '').strip()
    if search_term:
        query = (
            'query FindClients($first: Int!, $after: String, $searchTerm: String) {'
            ' clients(first: $first, after: $after, searchTerm: $searchTerm) {'
            ' nodes { id firstName lastName companyName isCompany'
            ' emails { address primary } phones { number primary }'
            ' defaultProperty { id } }'
            ' pageInfo { endCursor hasNextPage } } }'
        )
        variables: dict[str, Any] = {'first': first, 'after': after, 'searchTerm': search_term}
    else:
        query = (
            'query ListClients($first: Int!, $after: String) {'
            ' clients(first: $first, after: $after) {'
            ' nodes { id firstName lastName companyName isCompany'
            ' emails { address primary } phones { number primary }'
            ' defaultProperty { id } }'
            ' pageInfo { endCursor hasNextPage } } }'
        )
        variables = {'first': first, 'after': after}
    status, data = http_fn(
        'POST',
        _JOBBER_GRAPHQL_URL,
        headers=_jobber_headers(token),
        json_body={'query': query, 'variables': variables},
    )
    return {'status': status, 'data': data}


def _exec_jobber_create_client(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    first_name = str(args.get('first_name') or '').strip()[:120]
    last_name = str(args.get('last_name') or '').strip()[:120]
    company_name = str(args.get('company_name') or '').strip()[:200]
    email = str(args.get('email') or '').strip()[:254]
    phone = str(args.get('phone') or '').strip()[:64]
    is_company = args.get('is_company') is True

    if not first_name and not last_name and not company_name:
        raise ValueError('At least one of first_name, last_name, or company_name is required')

    client_input: dict[str, Any] = {}
    if first_name:
        client_input['firstName'] = first_name
    if last_name:
        client_input['lastName'] = last_name
    if company_name:
        client_input['companyName'] = company_name
    if is_company or (company_name and not first_name and not last_name):
        client_input['isCompany'] = True
    if email:
        client_input['emails'] = [{'address': email, 'description': 'MAIN', 'primary': True}]
    if phone:
        client_input['phones'] = [{'number': phone, 'description': 'MAIN', 'primary': True}]

    query = (
        'mutation CreateClient($input: ClientCreateInput!) {'
        ' clientCreate(input: $input) {'
        ' client { id firstName lastName companyName isCompany'
        ' emails { address primary } phones { number primary }'
        ' defaultProperty { id } }'
        ' userErrors { message path } } }'
    )
    status, data = http_fn(
        'POST',
        _JOBBER_GRAPHQL_URL,
        headers=_jobber_headers(token),
        json_body={'query': query, 'variables': {'input': client_input}},
    )
    return {'status': status, 'data': data}


def _exec_jobber_find_requests(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    first = _jobber_bounded_first(args.get('first'), 25)
    after = str(args.get('after') or '').strip() or None
    client_id = str(args.get('client_id') or '').strip()
    if client_id:
        query = (
            'query FindClientRequests($first: Int!, $after: String, $clientId: EncodedId!) {'
            ' requests(first: $first, after: $after, filter: { clientId: $clientId }) {'
            ' nodes { id title requestStatus createdAt client { id } }'
            ' pageInfo { endCursor hasNextPage } } }'
        )
        variables: dict[str, Any] = {'first': first, 'after': after, 'clientId': client_id}
    else:
        query = (
            'query ListRequests($first: Int!, $after: String) {'
            ' requests(first: $first, after: $after) {'
            ' nodes { id title requestStatus createdAt client { id } }'
            ' pageInfo { endCursor hasNextPage } } }'
        )
        variables = {'first': first, 'after': after}
    status, data = http_fn(
        'POST',
        _JOBBER_GRAPHQL_URL,
        headers=_jobber_headers(token),
        json_body={'query': query, 'variables': variables},
    )
    return {'status': status, 'data': data}


def _exec_jobber_create_request(token: str, args: dict[str, Any], http_fn: HttpCallable) -> dict[str, Any]:
    client_id = str(args.get('client_id') or '').strip()
    title = str(args.get('title') or '').strip()[:240]
    property_id = str(args.get('property_id') or '').strip()[:200]
    instructions = str(args.get('assessment_instructions') or '').strip()[:4000]
    start_at = str(args.get('assessment_start_at') or '').strip()[:64]
    end_at = str(args.get('assessment_end_at') or '').strip()[:64]

    if not client_id:
        raise ValueError('client_id is required')
    if not title:
        raise ValueError('title is required')

    req_input: dict[str, Any] = {
        'clientId': client_id,
        'title': title,
    }
    if property_id:
        req_input['propertyId'] = property_id
    if instructions or start_at or end_at:
        assessment: dict[str, Any] = {}
        if instructions:
            assessment['instructions'] = instructions
        if start_at:
            assessment['startAt'] = start_at
        if end_at:
            assessment['endAt'] = end_at
        req_input['assessment'] = assessment

    query = (
        'mutation CreateRequest($input: RequestCreateInput!) {'
        ' requestCreate(input: $input) {'
        ' request { id title requestStatus createdAt }'
        ' userErrors { message path } } }'
    )
    status, data = http_fn(
        'POST',
        _JOBBER_GRAPHQL_URL,
        headers=_jobber_headers(token),
        json_body={'query': query, 'variables': {'input': req_input}},
    )
    return {'status': status, 'data': data}


_BUILTIN_TOOLS: tuple[ConnectorTool, ...] = (
    ConnectorTool(
        name='github.get_user',
        connector_id='github',
        description='Read the connected GitHub account profile.',
        access_level='read',
        input_schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
        executor=_exec_github_get_user,
        allowed_hosts=('api.github.com',),
    ),
    ConnectorTool(
        name='github.list_repos',
        connector_id='github',
        description='List repositories accessible to the connected GitHub account.',
        access_level='read',
        input_schema={
            'type': 'object',
            'properties': {'per_page': {'type': 'integer', 'minimum': 1, 'maximum': 100}},
            'additionalProperties': False,
        },
        executor=_exec_github_list_repos,
        allowed_hosts=('api.github.com',),
    ),
    ConnectorTool(
        name='github.create_issue',
        connector_id='github',
        description='Create a GitHub issue in a repository (write scope; opt-in required).',
        access_level='write',
        input_schema={
            'type': 'object',
            'required': ['owner', 'repo', 'title'],
            'properties': {
                'owner': {'type': 'string'},
                'repo': {'type': 'string'},
                'title': {'type': 'string'},
                'body': {'type': 'string'},
            },
            'additionalProperties': False,
        },
        executor=_exec_github_create_issue,
        allowed_hosts=('api.github.com',),
    ),
    ConnectorTool(
        name='netlify.list_sites',
        connector_id='netlify_connect',
        description='List Netlify sites for the connected account.',
        access_level='read',
        input_schema={
            'type': 'object',
            'properties': {'per_page': {'type': 'integer', 'minimum': 1, 'maximum': 100}},
            'additionalProperties': False,
        },
        executor=_exec_netlify_list_sites,
        allowed_hosts=('api.netlify.com',),
    ),
    ConnectorTool(
        name='netlify.trigger_build',
        connector_id='netlify_connect',
        description='Trigger a new Netlify deploy build (write scope; opt-in required).',
        access_level='write',
        input_schema={
            'type': 'object',
            'required': ['site_id'],
            'properties': {'site_id': {'type': 'string'}},
            'additionalProperties': False,
        },
        executor=_exec_netlify_trigger_build,
        allowed_hosts=('api.netlify.com',),
    ),
    ConnectorTool(
        name='supabase.list_projects',
        connector_id='supabase_connect',
        description='List Supabase projects for the connected account.',
        access_level='read',
        input_schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
        executor=_exec_supabase_list_projects,
        allowed_hosts=('api.supabase.com',),
    ),
    ConnectorTool(
        name='supabase.list_orgs',
        connector_id='supabase_connect',
        description='List Supabase organizations for the connected account.',
        access_level='read',
        input_schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
        executor=_exec_supabase_list_orgs,
        allowed_hosts=('api.supabase.com',),
    ),
    ConnectorTool(
        name='jobber.find_clients',
        connector_id='jobber',
        description='Read existing Jobber clients to match by phone or email before creating.',
        access_level='read',
        input_schema={
            'type': 'object',
            'properties': {
                'first': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                'after': {'type': 'string'},
                'search_term': {'type': 'string'},
            },
            'additionalProperties': False,
        },
        executor=_exec_jobber_find_clients,
        allowed_hosts=('api.getjobber.com',),
        required_scope='clients:read',
        max_response_bytes=2_097_152,
    ),
    ConnectorTool(
        name='jobber.create_client',
        connector_id='jobber',
        description='Create a new Jobber client (one-way create only; never edits or deletes; write opt-in required).',
        access_level='write',
        input_schema={
            'type': 'object',
            'properties': {
                'first_name': {'type': 'string'},
                'last_name': {'type': 'string'},
                'company_name': {'type': 'string'},
                'is_company': {'type': 'boolean'},
                'email': {'type': 'string'},
                'phone': {'type': 'string'},
            },
            'additionalProperties': False,
        },
        executor=_exec_jobber_create_client,
        allowed_hosts=('api.getjobber.com',),
        required_scope='clients:write',
        max_response_bytes=2_097_152,
    ),
    ConnectorTool(
        name='jobber.find_requests',
        connector_id='jobber',
        description='Read Jobber work requests (for retry deduplication; read-only).',
        access_level='read',
        input_schema={
            'type': 'object',
            'properties': {
                'first': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                'after': {'type': 'string'},
                'client_id': {'type': 'string'},
            },
            'additionalProperties': False,
        },
        executor=_exec_jobber_find_requests,
        allowed_hosts=('api.getjobber.com',),
        required_scope='requests:read',
        max_response_bytes=2_097_152,
    ),
    ConnectorTool(
        name='jobber.create_request',
        connector_id='jobber',
        description='Create a new Jobber request for a client (one-way create only; never edits or deletes; write opt-in required).',
        access_level='write',
        input_schema={
            'type': 'object',
            'required': ['client_id', 'title'],
            'properties': {
                'client_id': {'type': 'string'},
                'title': {'type': 'string'},
                'property_id': {'type': 'string'},
                'assessment_instructions': {'type': 'string'},
                'assessment_start_at': {'type': 'string'},
                'assessment_end_at': {'type': 'string'},
            },
            'additionalProperties': False,
        },
        executor=_exec_jobber_create_request,
        allowed_hosts=('api.getjobber.com',),
        required_scope='requests:write',
        max_response_bytes=2_097_152,
    ),
)

_TOOL_REGISTRY_LOCK = threading.Lock()
_EXTRA_TOOLS: dict[str, ConnectorTool] = {}


def register_tool(tool: ConnectorTool) -> None:
    if tool.access_level not in _VALID_ACCESS_LEVELS:
        raise ValueError(f'Invalid access_level: {tool.access_level}')
    if not tool.allowed_hosts or not all(
        isinstance(h, str) and _SAFE_HOST_RE.fullmatch(h.strip().lower())
        for h in tool.allowed_hosts
    ):
        raise ValueError('Tool must declare at least one valid public hostname in allowed_hosts')
    with _TOOL_REGISTRY_LOCK:
        _EXTRA_TOOLS[tool.name] = tool


def unregister_tool(name: str) -> None:
    with _TOOL_REGISTRY_LOCK:
        _EXTRA_TOOLS.pop(name, None)


def all_registered_tools() -> dict[str, ConnectorTool]:
    out = {t.name: t for t in _BUILTIN_TOOLS}
    with _TOOL_REGISTRY_LOCK:
        out.update(_EXTRA_TOOLS)
    return out


def tools_for_tenant(tenant: str) -> dict[str, ConnectorTool]:
    """Built-in tools plus this tenant's own confirmed connectors. A built-in name always wins."""
    from services import custom_connectors as _custom
    return {**_custom.tools_for(tenant), **all_registered_tools()}


# ---------------------------------------------------------------------------
# Policy Evaluation, Tool Listing, Tool Execution & Health
# ---------------------------------------------------------------------------

def is_tool_allowed(policy: dict[str, Any], tool: ConnectorTool) -> tuple[bool, str]:
    """Evaluate per-tenant policy for one tool (default: read-only, fail-closed on corrupt)."""
    if policy.get('corrupt_policy'):
        return False, 'policy_corrupt'
    if policy.get('enabled') is not True:
        return False, 'connector_disabled'
    denied = set(policy.get('denied_tools') or ())
    if tool.name in denied:
        return False, 'scope_disabled'
    allowed = set(policy.get('allowed_tools') or ())
    if tool.access_level == 'read':
        return True, ''
    if tool.access_level == 'write':
        # allow_write: false MUST win even if a write tool is listed in allowed_tools.
        if policy.get('allow_write') is not True:
            return False, 'scope_disabled'
        if allowed and tool.name not in allowed:
            return False, 'scope_disabled'
        return True, ''
    if tool.access_level == 'destructive':
        # allow_destructive: false MUST win even if listed in allowed_tools.
        if policy.get('allow_destructive') is not True:
            return False, 'scope_disabled'
        if allowed and tool.name not in allowed:
            return False, 'scope_disabled'
        return True, ''
    return False, 'scope_disabled'


def _connected_connectors(tenant: str) -> set[str]:
    """Return connector IDs that are connected, unpaused (enabled is True), and have intact vault."""
    from services import vault as _vault
    connected: set[str] = set()
    connector_ids = {t.connector_id for t in tools_for_tenant(tenant).values()}
    for cid in connector_ids:
        try:
            st = _vault.get_oauth_status(tenant, cid)
            if st.get('connected') and st.get('enabled') is True and not st.get('vault_corrupt'):
                connected.add(cid)
        except Exception:
            continue
    return connected


def list_tools(tenant: str) -> dict[str, Any]:
    """Return MCP tools/list payload for connected & policy-enabled tools only."""
    t = _validate_tenant(tenant)
    doc = _read_policy_unlocked(t)
    connected = _connected_connectors(t)
    tools_out: list[dict[str, Any]] = []
    for tool in sorted(tools_for_tenant(t).values(), key=lambda x: x.name):
        if tool.connector_id not in connected:
            continue
        pol = get_connector_policy(t, tool.connector_id)
        ok, _why = is_tool_allowed(pol, tool)
        if ok:
            tools_out.append(tool.to_mcp_descriptor())
    return {
        'tools': tools_out,
        '_meta': {
            'tools_list_version': doc['tools_list_version'],
            'connected_connectors_count': len(connected),
        },
    }


def _collect_secrets_for_scrubbing(tenant: str, cred_id: str, access_token: str) -> list[str]:
    from services import vault as _vault
    secrets = [access_token] if access_token else []
    try:
        raw = _vault._read_oauth_token(tenant, cred_id, auto_migrate=False)
        if isinstance(raw, dict):
            for k in ('access_token', 'refresh_token', 'id_token', 'basic_password', 'basic_user'):
                v = raw.get(k)
                if isinstance(v, str) and v.strip():
                    secrets.append(v.strip())
    except Exception:
        pass
    return secrets


_MAYBE = ' It may or may not have happened: look in the app before you try again.'


_ERROR_NAME_RE = re.compile(r'error|.*(errors?|exceptions?|(?<!de)faults?|failures?|failed|rejected)$')
_NOTHING = {'', 'false', 'none', 'null', 'no', 'ok', 'success', 'successful', 'succeeded', 'requestsuccessful',
            'requestwassuccessful', 'completedsuccessfully',
            'noerror', 'noerrors', '[]', '{}'}
_NO_ERRORS_RE = re.compile(r'(0|no)errors?(found|occurred|reported)?')
_BAD_STATES = {'error', 'fail', 'failed', 'failure', 'rejected', 'refused', 'denied', 'declined', 'invalid', 'notsaved'}
_ERROR_TEXT_RE = re.compile(r"\W*(error|fail|exception|invalid|denied|rejected|forbidden|unauthori[sz]ed|unable|"
                            r"could ?n[o']t|can ?not|can't|not (saved|found|allowed|accepted))", re.IGNORECASE)
_XML_FAULT_RE = re.compile(r'<(\w{1,20}:)?(fault|errors?)\b', re.IGNORECASE)


@functools.lru_cache(maxsize=4096)
def _kind_of_key(key: str) -> str:
    name = re.sub(r'[^a-z]', '', key.lower())
    if _ERROR_NAME_RE.match(name):
        return 'error'
    if name in ('ok', 'success', 'successful', 'succeeded', 'saved'):
        return 'yes_no'
    if name in ('status', 'result', 'outcome'):
        return 'state'
    return 'code' if name in ('statuscode', 'httpstatus', 'httpcode', 'code') else ''


def _is_nothing(value: Any) -> bool:
    if isinstance(value, dict) and 'code' in value and not value.get('message'):
        # "error": {"code": "ok", "message": ""}. A code of nothing beside words that say something is still an error.
        return _is_nothing(value['code']) and all(_is_nothing(value.get(k)) for k in ('detail', 'details', 'description', 'reason', 'title', 'msg', 'text', 'error'))
    if value is None or isinstance(value, (dict, list)):
        return not value
    word = str(value).strip().lower()
    plain = re.sub(r'[\W_]+', '', word)                     # "No errors", "OK.", "Request successful"
    if word in _NOTHING or plain and plain in _NOTHING or _NO_ERRORS_RE.fullmatch(plain):
        return True
    return not word.strip('0.')


def _says_error(record: dict) -> bool:
    """Does one of this record's own fields say that something went wrong?"""
    for key, v in record.items():
        kind = _kind_of_key(str(key)[:100])           # cut before the cache keeps it
        if not kind:
            continue
        if kind == 'error':
            if not _is_nothing(v):
                return True
        elif isinstance(v, (dict, list)) or v is None:
            continue
        elif kind == 'yes_no':
            if str(v).strip().lower() in ('false', '0', 'no'):
                return True
        else:
            word = str(v)[:40].strip().lower()
            if kind == 'state' and re.sub(r'[^a-z]', '', word) in _BAD_STATES:
                return True
            if re.fullmatch(r'[45]\d\d', word) and (key != 'code' or 'message' in record):
                return True
    return False


def _any_says_error(data: Any) -> bool:
    level = [data]
    for _ in range(6):                                   # deep enough for data > orderCreate > order > lines > line
        for value in level:
            if isinstance(value, dict) and _says_error(value):
                return True
        level = [v for value in level if isinstance(value, (dict, list))
                 for v in (value.values() if isinstance(value, dict) else value) if isinstance(v, (dict, list))]
        if not level:
            break
    return False


def _is_web_page(text: str) -> bool:
    """A page's first tag comes after at most a byte-order mark, comments and an XML line. No pattern with a loop in a
    loop here: the text comes from outside, and such a pattern can take minutes on a few hundred characters."""
    rest = text[:4000].lstrip('\ufeff\ufffd \t\r\n')
    while rest.startswith(('<!--', '<?')):
        end = '-->' if rest.startswith('<!--') else '?>'
        rest = rest.partition(end)[2].lstrip()
    return rest[:15].lower().startswith(('<!doctype html', '<html'))


def _error_inside(data: Any, changes: bool) -> str:
    """An answer with a success code that may be no success: "" or what to tell the agent.

    After a change every sign of an error counts, also a small one deep inside: the agent then reads the answer instead
    of saying "done", which costs little when all went well. The answer to a read is the agent's to read anyway, so there
    only a plain "no" on the outside counts, and a record that carries an id is an answer whatever its fields say."""
    text = data.get('text') if isinstance(data, dict) and len(data) == 1 else data
    if isinstance(text, str) and _is_web_page(text):
        return 'The app answered with a web page, not with data. Do not report anything as done.' + (_MAYBE if changes else '')
    if not changes:
        said_no = isinstance(data, dict) and (
            any(str(data.get(k)).strip().lower() == 'false' for k in ('ok', 'success'))
            or not any(data.get(k) for k in ('id', 'Id', 'ID', 'sid'))
            and not all(_is_nothing(data.get(k)) for k in ('error', 'errors')))
        return 'The app answered, but its answer reports an error. Tell the owner what it says.' if said_no else ''
    if isinstance(text, str):
        found = _ERROR_TEXT_RE.match(text[:2000]) or _XML_FAULT_RE.search(text[:20000])
    else:
        found = _any_says_error(data)
    if not found:
        return ''
    return ('The app answered, but its answer speaks of an error. It may have worked in part or in full: read the answer, '
            'tell the owner exactly what it says went through and what did not, and look in the app before you try again.')


def _not_done(status: int, changes: bool) -> str:
    """What an answer that is no success means, in plain words for the agent to pass on."""
    if 300 <= status < 400:
        said = 'The app answered with a redirect, which we did not follow'
    elif status in (401, 403):
        said = 'The app refused: the key or its permission was not accepted'
    elif status == 404:
        said = 'The app found nothing there'
    elif status == 429:
        said = 'The app said there were too many requests, so wait a while'
    elif status >= 500:
        said = 'The app had a problem of its own'
    else:
        said = 'The app did not accept the request'
    text = f'{said} (code {status}). Do not report anything as done.'
    if changes and (300 <= status < 400 or status == 408 or status >= 500):
        text += _MAYBE
    return text


def call_tool(
    tenant: str,
    tool_name: str,
    arguments: Optional[dict[str, Any]] = None,
    *,
    http_request: Optional[HttpCallable] = None,
) -> tuple[int, dict[str, Any]]:
    """Execute one MCP tool for the bound tenant with zero-trust token custody."""
    t = _validate_tenant(tenant)
    if is_proxy_disabled():
        _inc_metric(t, 'calls_refused')
        return 503, {'ok': False, 'code': 'proxy_disabled', 'error': 'MCP connectors proxy is disabled'}

    tools = tools_for_tenant(t)
    tool = tools.get(tool_name) if isinstance(tool_name, str) else None
    if tool is None:
        _inc_metric(t, 'calls_refused')
        return 404, {'ok': False, 'code': 'tool_not_found', 'error': f'Unknown connector tool: {tool_name}'}

    from services import vault as _vault
    st = _vault.get_oauth_status(t, tool.connector_id)
    if not st.get('connected'):
        _inc_metric_best_effort(t, 'calls_refused')
        return 403, {
            'ok': False,
            'code': 'connector_not_connected',
            'error': f'Connector {tool.connector_id} is not connected for this business',
        }
    if st.get('vault_corrupt'):
        _inc_metric_best_effort(t, 'calls_refused')
        return 403, {
            'ok': False,
            'code': 'vault_corrupt',
            'error': f'Vault metadata is corrupt; refusing {tool.connector_id} tool call (fail-closed)',
        }
    if st.get('enabled') is not True:
        _inc_metric_best_effort(t, 'calls_refused')
        return 403, {
            'ok': False,
            'code': 'connector_paused',
            'error': f'Connector {tool.connector_id} is paused by the owner',
        }

    pol = get_connector_policy(t, tool.connector_id)
    allowed, deny_code = is_tool_allowed(pol, tool)
    if not allowed:
        _inc_metric(t, 'calls_refused')
        return 403, {
            'ok': False,
            'code': deny_code or 'scope_disabled',
            'error': (
                f'Tool {tool.name} requires {tool.access_level} permission, which is disabled '
                f'in connector policy for {tool.connector_id}'
            ),
        }

    from services.vault_crypto import VaultCryptoError
    try:
        access_token = _vault.get_fresh_oauth_token(t, tool.connector_id)
    except VaultCryptoError as exc:
        logger.error('mcp_connectors_proxy: vault refused connector=%s: %s', tool.connector_id, exc)
        _inc_metric_best_effort(t, 'calls_refused')
        return 503, {
            'ok': False,
            'code': 'vault_unavailable',
            'error': f'Connector {tool.connector_id}: the stored sign-in cannot be used at the moment.',
        }
    if not access_token:
        _inc_metric(t, 'calls_refused')
        return 401, {
            'ok': False,
            'code': 'token_unavailable',
            'error': f'Connector {tool.connector_id} token could not be refreshed; reconnect required',
        }

    secrets = _collect_secrets_for_scrubbing(t, tool.connector_id, access_token)
    caller_args = arguments if isinstance(arguments, dict) else {}

    def _bound_http(method: str, url: str, *, headers: dict[str, str],
                    params: Optional[dict[str, Any]] = None,
                    json_body: Optional[dict[str, Any]] = None,
                    timeout: float = 15.0):
        if http_request is not None:
            return http_request(method, url, headers=headers, params=params, json_body=json_body, timeout=timeout)
        return _default_ssrf_safe_http(
            method,
            url,
            headers=headers,
            params=params,
            json_body=json_body,
            timeout=timeout,
            allowed_hosts=tool.allowed_hosts,
            max_bytes=tool.max_response_bytes,
        )

    is_error = False
    try:
        raw_result = tool.executor(access_token, caller_args, _bound_http)
        status = raw_result.get('status') if isinstance(raw_result, dict) else None
        if isinstance(status, int) and not 200 <= status < 300:
            is_error = True
            raw_result = {**raw_result, 'code': 'upstream_status',
                          'error': _not_done(status, tool.access_level != 'read')}
        elif isinstance(status, int) and (inside := _error_inside(raw_result.get('data'), tool.access_level != 'read')):
            is_error = True
            raw_result = {**raw_result, 'code': 'error_in_answer', 'error': inside}
    except ValueError as exc:
        is_error = True
        raw_result = {'error': str(exc), 'code': 'invalid_arguments'}
    except PermissionError as exc:
        is_error = True
        raw_result = {'error': str(exc), 'code': 'upstream_blocked'}
    except Exception as exc:  # noqa: BLE001 -- scrub any exception text before returning
        is_error = True
        raw_result = {
            'error': f'Upstream connector call failed: {exc.__class__.__name__}: {exc}',
            'code': 'upstream_error',
        }
        if tool.access_level != 'read' and not tool.connector_id.startswith('cx_'):
            raw_result['error'] += '. Do not report it as done.' + _MAYBE      # the owner's own connectors say which it was

    scrubbed, trips = scrub_secrets(raw_result, secrets)
    if trips > 0:
        _inc_metric_best_effort(t, 'scrubber_trips', trips)
        logger.warning(
            'mcp_connectors_proxy: scrubbed %d leaked secret occurrence(s) on connector=%s tool=%s',
            trips,
            tool.connector_id,
            tool.name,
        )

    serialized = json.dumps(scrubbed, separators=(',', ':'), default=str)
    if _contains_any_secret(serialized, secrets):
        _inc_metric_best_effort(t, 'scrubber_trips', 1)
        logger.error(
            'mcp_connectors_proxy: fail-closed containment tripped on connector=%s tool=%s',
            tool.connector_id,
            tool.name,
        )
        scrubbed = {'error': 'Response redacted by secret containment guard.' + (_MAYBE if tool.access_level != 'read' else ''), 'code': 'secret_containment_tripped'}
        serialized = json.dumps(scrubbed, separators=(',', ':'))
        is_error = True

    if is_error:
        _inc_metric_best_effort(t, 'calls_refused')
    else:
        _inc_metric_best_effort(t, 'calls_ok')

    return 200, {
        'ok': not is_error,
        'result': {
            'content': [{'type': 'text', 'text': serialized}],
            'structuredContent': scrubbed,
            'isError': is_error,
        },
    }


def get_health(tenant: str) -> dict[str, Any]:
    """Honest multi-worker per-tenant proxy telemetry snapshot (counts only, zero secrets/names)."""
    t = _validate_tenant(tenant)
    doc = _read_policy_unlocked(t)
    connected = _connected_connectors(t)
    listed = list_tools(t)['tools']
    st = _read_state_unlocked(t)
    return {
        'ok': not is_proxy_disabled(),
        'service': 'jambot-connector-mcp',
        'scope': 'tenant_shared_file',
        'kill_switch_active': is_proxy_disabled(),
        'tools_list_version': doc['tools_list_version'],
        'connected_connectors_count': len(connected),
        'enabled_tools_count': len(listed),
        'calls_ok': st['calls_ok'],
        'calls_refused': st['calls_refused'],
        'scrubber_trips': st['scrubber_trips'],
        'notifications_sent': st['notifications_sent'],
        'pending_notifications': len(st.get('notifications', [])),
        'last_event_at': st['last_event_at'],
        'checked_at': _now_iso(),
    }

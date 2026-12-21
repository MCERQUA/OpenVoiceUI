"""Zero-trust per-tenant loopback MCP connector proxy (Connectors PR 2).

Exposes vaulted OAuth2 credentials to each tenant's agent container as
Streamable HTTP MCP tools WITHOUT ever exposing raw access_token or
refresh_token values to the agent filesystem (.openclaw.env), env vars,
logs, or LLM tool outputs.

Security invariants:
  - Tenant identity comes ONLY from server-side JAMBOT_TENANT (never caller params).
  - Read-only default: write and destructive tools are DISABLED until explicitly
    enabled per-connector in the tenant's server-side mcp-connector-policy.json
    (which is only writable via owner-authenticated /api/vault/ routes, never X-Agent-Key).
  - Fresh tokens are fetched on-demand via services.vault.get_fresh_oauth_token()
    and injected strictly into outbound Authorization: Bearer headers.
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
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote, urlparse

import requests

logger = logging.getLogger(__name__)

_TENANT_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
_CRED_ID_RE = re.compile(r'^[a-z0-9_-]{1,64}$')
_SAFE_SLUG_RE = re.compile(r'^[A-Za-z0-9_.-]{1,100}$')
_BEARER_ECHO_RE = re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}')
_REDACTED = '[REDACTED_SECRET]'
_POLICY_FILENAME = 'mcp-connector-policy.json'
_POLICY_LOCK_FILENAME = 'mcp-connector-policy.lock'
_VALID_ACCESS_LEVELS = frozenset({'read', 'write', 'destructive'})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_proxy_disabled() -> bool:
    """Kill switch: MCP_CONNECTORS_PROXY_OFF=1|true|yes disables proxy cleanly."""
    val = (os.getenv('MCP_CONNECTORS_PROXY_OFF') or '').strip().lower()
    return val in ('1', 'true', 'yes', 'on')


def _validate_tenant(tenant: str) -> str:
    t = str(tenant or '').strip()
    if not _TENANT_RE.fullmatch(t):
        raise ValueError('Invalid tenant identifier')
    return t


def _validate_cred_id(cred_id: str) -> str:
    c = str(cred_id or '').strip()
    if not _CRED_ID_RE.fullmatch(c):
        raise ValueError('Invalid connector identifier')
    return c


def _policy_path(tenant: str) -> Path:
    from services import vault as _vault
    return _vault._vault_dir(_validate_tenant(tenant)) / _POLICY_FILENAME


def _policy_lock_path(tenant: str) -> Path:
    from services import vault as _vault
    return _vault._vault_dir(_validate_tenant(tenant)) / _POLICY_LOCK_FILENAME


@contextlib.contextmanager
def _policy_lock(tenant: str):
    lp = _policy_lock_path(tenant)
    lp.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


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


def _read_policy_unlocked(tenant: str) -> dict[str, Any]:
    p = _policy_path(tenant)
    if not p.is_file():
        return _default_policy_doc()
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        # Fail safe on corrupt policy: default read-only, never escalate privileges.
        logger.warning('mcp_connectors_proxy: corrupt policy file for tenant; using read-only defaults')
        return _default_policy_doc()
    if not isinstance(data, dict):
        return _default_policy_doc()
    connectors = data.get('connectors')
    if not isinstance(connectors, dict):
        connectors = {}
    ver = data.get('tools_list_version', 1)
    if not isinstance(ver, int) or ver < 1:
        ver = 1
    return {
        'version': 1,
        'tools_list_version': ver,
        'connectors': connectors,
    }


def _write_policy_unlocked(tenant: str, doc: dict[str, Any]) -> None:
    p = _policy_path(tenant)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix='.mcp-policy.', suffix='.tmp')
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(doc, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, str(p))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def get_connector_policy(tenant: str, cred_id: str) -> dict[str, Any]:
    cid = _validate_cred_id(cred_id)
    doc = _read_policy_unlocked(tenant)
    raw = doc.get('connectors', {}).get(cid)
    base = _default_connector_policy()
    if isinstance(raw, dict):
        base['enabled'] = bool(raw.get('enabled', True))
        base['allow_write'] = bool(raw.get('allow_write', False))
        base['allow_destructive'] = bool(raw.get('allow_destructive', False))
        base['allowed_tools'] = [str(x) for x in raw.get('allowed_tools', []) if isinstance(x, str)]
        base['denied_tools'] = [str(x) for x in raw.get('denied_tools', []) if isinstance(x, str)]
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
    """Persist per-connector scope policy atomically and emit tools/list_changed."""
    t = _validate_tenant(tenant)
    cid = _validate_cred_id(cred_id)
    with _policy_lock(t):
        doc = _read_policy_unlocked(t)
        entry = dict(_default_connector_policy())
        existing = doc['connectors'].get(cid)
        if isinstance(existing, dict):
            entry.update({
                'enabled': bool(existing.get('enabled', True)),
                'allow_write': bool(existing.get('allow_write', False)),
                'allow_destructive': bool(existing.get('allow_destructive', False)),
                'allowed_tools': [str(x) for x in existing.get('allowed_tools', []) if isinstance(x, str)],
                'denied_tools': [str(x) for x in existing.get('denied_tools', []) if isinstance(x, str)],
            })
        if enabled is not None:
            entry['enabled'] = bool(enabled)
        if allow_write is not None:
            entry['allow_write'] = bool(allow_write)
        if allow_destructive is not None:
            entry['allow_destructive'] = bool(allow_destructive)
        if allowed_tools is not None:
            entry['allowed_tools'] = sorted({str(x).strip() for x in allowed_tools if isinstance(x, str) and x.strip()})
        if denied_tools is not None:
            entry['denied_tools'] = sorted({str(x).strip() for x in denied_tools if isinstance(x, str) and x.strip()})
        entry['updated_at'] = _now_iso()
        doc['connectors'][cid] = entry
        doc['tools_list_version'] = int(doc.get('tools_list_version', 1)) + 1
        _write_policy_unlocked(t, doc)
        new_ver = doc['tools_list_version']

    _record_notification(t, new_ver, reason='policy_updated', connector_id=cid)
    return {
        'connector_id': cid,
        'tools_list_version': new_ver,
        **entry,
    }


def notify_tools_list_changed(tenant: str, *, reason: str, connector_id: str = '') -> int:
    """Bump tools_list_version and queue a notifications/tools/list_changed event.

    Called when a connector is connected, disconnected, or policy-toggled so MCP
    clients refresh their tool catalog without restarting any container.
    """
    t = _validate_tenant(tenant)
    cid = str(connector_id or '').strip()
    with _policy_lock(t):
        doc = _read_policy_unlocked(t)
        doc['tools_list_version'] = int(doc.get('tools_list_version', 1)) + 1
        _write_policy_unlocked(t, doc)
        new_ver = doc['tools_list_version']
    _record_notification(t, new_ver, reason=reason, connector_id=cid)
    return new_ver


# ---------------------------------------------------------------------------
# Per-tenant runtime telemetry & notifications ring buffer (in-memory)
# ---------------------------------------------------------------------------

_STATE_LOCK = threading.Lock()
_TENANT_METRICS: dict[str, dict[str, Any]] = {}
_TENANT_NOTIFICATIONS: dict[str, deque] = {}


def _metrics_for(tenant: str) -> dict[str, Any]:
    m = _TENANT_METRICS.get(tenant)
    if m is None:
        m = {
            'calls_ok': 0,
            'calls_refused': 0,
            'scrubber_trips': 0,
            'notifications_sent': 0,
            'last_event_at': None,
        }
        _TENANT_METRICS[tenant] = m
    return m


def _inc_metric(tenant: str, key: str, delta: int = 1) -> None:
    with _STATE_LOCK:
        m = _metrics_for(tenant)
        m[key] = int(m.get(key, 0)) + delta
        m['last_event_at'] = _now_iso()


def _record_notification(tenant: str, version: int, *, reason: str, connector_id: str = '') -> dict[str, Any]:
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
    with _STATE_LOCK:
        buf = _TENANT_NOTIFICATIONS.get(tenant)
        if buf is None:
            buf = deque(maxlen=100)
            _TENANT_NOTIFICATIONS[tenant] = buf
        buf.append(event)
        m = _metrics_for(tenant)
        m['notifications_sent'] = int(m.get('notifications_sent', 0)) + 1
        m['last_event_at'] = event['params']['ts']
    return event


def get_notifications(tenant: str, since_version: int = 0) -> list[dict[str, Any]]:
    t = _validate_tenant(tenant)
    with _STATE_LOCK:
        buf = _TENANT_NOTIFICATIONS.get(t)
        if not buf:
            return []
        return [
            dict(ev)
            for ev in buf
            if int(ev.get('params', {}).get('version', 0)) > int(since_version)
        ]


def reset_runtime_state_for_tests(tenant: Optional[str] = None) -> None:
    """Clear in-memory counters/notifications (used by unit tests)."""
    with _STATE_LOCK:
        if tenant is None:
            _TENANT_METRICS.clear()
            _TENANT_NOTIFICATIONS.clear()
        else:
            _TENANT_METRICS.pop(tenant, None)
            _TENANT_NOTIFICATIONS.pop(tenant, None)


# ---------------------------------------------------------------------------
# Secret Scrubber (zero-leak guarantee)
# ---------------------------------------------------------------------------

def _expand_secret_variants(secrets: list[str]) -> list[str]:
    """Build concrete secret substrings (raw + url-encoded + b64) to scrub."""
    variants: list[str] = []
    seen: set[str] = set()
    for raw in secrets:
        if not isinstance(raw, str):
            continue
        s = raw.strip()
        if len(s) < 6:
            continue
        candidates = [s, quote(s, safe='')]
        try:
            b64 = base64.b64encode(s.encode('utf-8')).decode('ascii')
            if len(b64) >= 8:
                candidates.append(b64)
        except Exception:
            pass
        for cand in candidates:
            if cand and cand not in seen:
                seen.add(cand)
                variants.append(cand)
    # Longest first so partial overlaps don't leave fragments.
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
            if v in out:
                count = out.count(v)
                out = out.replace(v, _REDACTED)
                trips += count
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
        if v in serialized:
            return True
    return False


# ---------------------------------------------------------------------------
# Tool Definitions & Outbound HTTP Execution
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
    required_scope: str = ''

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


def _default_ssrf_safe_http(method: str, url: str, *, headers: dict[str, str],
                            params: Optional[dict[str, Any]] = None,
                            json_body: Optional[dict[str, Any]] = None,
                            timeout: float = 15.0) -> tuple[int, Any]:
    """SSRF-guarded outbound HTTPS request with redirects disabled."""
    parsed = urlparse(url)
    if parsed.scheme != 'https' or not parsed.hostname:
        raise ValueError('Only HTTPS upstream connector URLs are permitted')
    from services.connectors import _is_public_address
    if not _is_public_address(parsed.hostname):
        raise PermissionError('Blocked non-public upstream connector host')
    resp = requests.request(
        method.upper(),
        url,
        headers=headers,
        params=params,
        json=json_body,
        timeout=timeout,
        allow_redirects=False,
    )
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
    if not _SAFE_SLUG_RE.fullmatch(owner) or not _SAFE_SLUG_RE.fullmatch(repo):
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
    if not _SAFE_SLUG_RE.fullmatch(site_id):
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


_BUILTIN_TOOLS: tuple[ConnectorTool, ...] = (
    ConnectorTool(
        name='github.get_user',
        connector_id='github',
        description='Read the connected GitHub account profile.',
        access_level='read',
        input_schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
        executor=_exec_github_get_user,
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
    ),
    ConnectorTool(
        name='supabase.list_projects',
        connector_id='supabase_connect',
        description='List Supabase projects for the connected account.',
        access_level='read',
        input_schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
        executor=_exec_supabase_list_projects,
    ),
    ConnectorTool(
        name='supabase.list_orgs',
        connector_id='supabase_connect',
        description='List Supabase organizations for the connected account.',
        access_level='read',
        input_schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
        executor=_exec_supabase_list_orgs,
    ),
)

_TOOL_REGISTRY_LOCK = threading.Lock()
_EXTRA_TOOLS: dict[str, ConnectorTool] = {}


def register_tool(tool: ConnectorTool) -> None:
    if tool.access_level not in _VALID_ACCESS_LEVELS:
        raise ValueError(f'Invalid access_level: {tool.access_level}')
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


# ---------------------------------------------------------------------------
# Policy Evaluation, Tool Listing, Tool Execution & Health
# ---------------------------------------------------------------------------

def is_tool_allowed(policy: dict[str, Any], tool: ConnectorTool) -> tuple[bool, str]:
    """Evaluate per-tenant policy for one tool (default: read-only)."""
    if not policy.get('enabled', True):
        return False, 'connector_disabled'
    denied = set(policy.get('denied_tools') or ())
    if tool.name in denied:
        return False, 'scope_disabled'
    allowed = set(policy.get('allowed_tools') or ())
    if tool.access_level == 'read':
        return True, ''
    if tool.access_level == 'write':
        if policy.get('allow_write') or tool.name in allowed:
            return True, ''
        return False, 'scope_disabled'
    if tool.access_level == 'destructive':
        if policy.get('allow_destructive') or tool.name in allowed:
            return True, ''
        return False, 'scope_disabled'
    return False, 'scope_disabled'


def _connected_connectors(tenant: str) -> set[str]:
    from services import vault as _vault
    connected: set[str] = set()
    connector_ids = {t.connector_id for t in all_registered_tools().values()}
    for cid in connector_ids:
        try:
            st = _vault.get_oauth_status(tenant, cid)
            if st.get('connected'):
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
    for tool in sorted(all_registered_tools().values(), key=lambda x: x.name):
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
        # Read-only lookup strictly to feed the scrubber; never logged or returned.
        if hasattr(_vault, '_read_oauth_token'):
            raw = _vault._read_oauth_token(tenant, cred_id, auto_migrate=False)
        else:
            raw = _vault._read_json(_vault._vault_oauth_path(tenant, cred_id))
        if isinstance(raw, dict):
            for k in ('access_token', 'refresh_token', 'id_token'):
                v = raw.get(k)
                if isinstance(v, str) and v.strip():
                    secrets.append(v.strip())
    except Exception:
        pass
    return secrets


def call_tool(
    tenant: str,
    tool_name: str,
    arguments: Optional[dict[str, Any]] = None,
    *,
    http_request: Optional[HttpCallable] = None,
) -> tuple[int, dict[str, Any]]:
    """Execute one MCP tool for the bound tenant with zero-trust token custody.

    Returns (http_status, payload_dict).
    """
    t = _validate_tenant(tenant)
    if is_proxy_disabled():
        _inc_metric(t, 'calls_refused')
        return 503, {'ok': False, 'code': 'proxy_disabled', 'error': 'MCP connectors proxy is disabled'}

    tools = all_registered_tools()
    tool = tools.get(str(tool_name or '').strip())
    if tool is None:
        _inc_metric(t, 'calls_refused')
        return 404, {'ok': False, 'code': 'tool_not_found', 'error': f'Unknown connector tool: {tool_name}'}

    from services import vault as _vault
    st = _vault.get_oauth_status(t, tool.connector_id)
    if not st.get('connected'):
        _inc_metric(t, 'calls_refused')
        return 403, {
            'ok': False,
            'code': 'connector_not_connected',
            'error': f'Connector {tool.connector_id} is not connected for this business',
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

    access_token = _vault.get_fresh_oauth_token(t, tool.connector_id)
    if not access_token:
        _inc_metric(t, 'calls_refused')
        return 401, {
            'ok': False,
            'code': 'token_unavailable',
            'error': f'Connector {tool.connector_id} token could not be refreshed; reconnect required',
        }

    secrets = _collect_secrets_for_scrubbing(t, tool.connector_id, access_token)
    caller_args = arguments if isinstance(arguments, dict) else {}
    http_fn = http_request or _default_ssrf_safe_http

    is_error = False
    try:
        raw_result = tool.executor(access_token, caller_args, http_fn)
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

    scrubbed, trips = scrub_secrets(raw_result, secrets)
    if trips > 0:
        _inc_metric(t, 'scrubber_trips', trips)
        logger.warning(
            'mcp_connectors_proxy: scrubbed %d leaked secret occurrence(s) on connector=%s tool=%s',
            trips,
            tool.connector_id,
            tool.name,
        )

    serialized = json.dumps(scrubbed, separators=(',', ':'), default=str)
    if _contains_any_secret(serialized, secrets):
        _inc_metric(t, 'scrubber_trips', 1)
        logger.error(
            'mcp_connectors_proxy: fail-closed containment tripped on connector=%s tool=%s',
            tool.connector_id,
            tool.name,
        )
        scrubbed = {'error': 'Response redacted by secret containment guard', 'code': 'secret_containment_tripped'}
        serialized = json.dumps(scrubbed, separators=(',', ':'))
        is_error = True

    if is_error:
        _inc_metric(t, 'calls_refused')
    else:
        _inc_metric(t, 'calls_ok')

    return 200, {
        'ok': not is_error,
        'result': {
            'content': [{'type': 'text', 'text': serialized}],
            'structuredContent': scrubbed,
            'isError': is_error,
        },
    }


def get_health(tenant: str) -> dict[str, Any]:
    """Honest per-tenant proxy telemetry snapshot (counts only, zero secrets/names)."""
    t = _validate_tenant(tenant)
    doc = _read_policy_unlocked(t)
    connected = _connected_connectors(t)
    listed = list_tools(t)['tools']
    with _STATE_LOCK:
        m = dict(_metrics_for(t))
        pending_notifs = len(_TENANT_NOTIFICATIONS.get(t, ()))
    return {
        'ok': not is_proxy_disabled(),
        'service': 'jambot-connector-mcp',
        'kill_switch_active': is_proxy_disabled(),
        'tools_list_version': doc['tools_list_version'],
        'connected_connectors_count': len(connected),
        'enabled_tools_count': len(listed),
        'calls_ok': m['calls_ok'],
        'calls_refused': m['calls_refused'],
        'scrubber_trips': m['scrubber_trips'],
        'notifications_sent': m['notifications_sent'],
        'pending_notifications': pending_notifs,
        'last_event_at': m['last_event_at'],
        'checked_at': _now_iso(),
    }

"""routes/mcp_connectors.py — Zero-trust per-tenant Streamable HTTP MCP proxy (Connectors PR 2).

Endpoints (internal tenant Docker bridge / loopback ONLY; self-gated via AGENT_API_KEY):
  POST /mcp/connectors                — Streamable HTTP MCP JSON-RPC 2.0
                                        (initialize, notifications/initialized, ping,
                                         tools/list, tools/call)
  GET  /mcp/connectors/health         — Honest metrics & status (counts only, zero secrets)
  GET  /mcp/connectors/notifications  — Recent notifications/tools/list_changed events

Security guarantees:
  - Internal network enforcement: refuses any request with reverse-proxy headers
    (X-Forwarded-For / X-Real-IP / Forwarded) or a non-loopback/non-RFC1918
    remote_addr with HTTP 403 `internal_network_only`.
  - Fail-closed authentication: requires AGENT_API_KEY via X-Agent-Key or
    Authorization: Bearer <AGENT_API_KEY> checked with hmac.compare_digest.
    Unset AGENT_API_KEY -> HTTP 503; missing key -> 401; wrong key -> 403.
  - Recursive ZERO tenant parameter policy: any tenant override key
    (`tenant`, `tenant_id`, `tenantid`, `jambot_tenant`) anywhere in query string,
    headers (`Tenant`, `X-Tenant`, `X-Jambot-Tenant`, `X-Tenant-Id`, `Tenant-Id`),
    form body, or recursively anywhere inside JSON body dicts/lists (`params`,
    `params.arguments.*`, `_meta`, etc.) is refused with HTTP 403
    `tenant_param_refused` — even when it matches this container's own tenant.
  - Tenant comes ONLY from server-side JAMBOT_TENANT / DOMAIN via shared
    `services.mcp_connectors_proxy.resolve_vault_tenant()`.
  - Kill switch: MCP_CONNECTORS_PROXY_OFF=1 -> HTTP 503 `proxy_disabled`.
"""
from __future__ import annotations

import hmac
import ipaddress
import os
import re
from typing import Any

from flask import Blueprint, current_app, g, jsonify, request

from services import mcp_connectors_proxy as _proxy

mcp_connectors_bp = Blueprint('mcp_connectors', __name__)

_TENANT_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
_PROTOCOL_VERSION = '2025-03-26'
_TENANT_PARAM_KEYS = frozenset({'tenant', 'tenant_id', 'tenantid', 'jambot_tenant'})
_TENANT_HEADERS = frozenset({'tenant', 'x-tenant', 'x-jambot-tenant', 'x-tenant-id', 'tenant-id'})
_PROXY_FORWARD_HEADERS = ('X-Forwarded-For', 'X-Real-IP', 'Forwarded')
_MAX_RECURSION_DEPTH = 16
_INTERNAL_NETS = (
    ipaddress.ip_network('127.0.0.0/8'),
    ipaddress.ip_network('10.0.0.0/8'),
    ipaddress.ip_network('172.16.0.0/12'),
    ipaddress.ip_network('192.168.0.0/16'),
    ipaddress.ip_network('::1/128'),
    ipaddress.ip_network('fc00::/7'),
)


def _fail(status: int, code: str, message: str, *, req_id: Any = None):
    payload: dict[str, Any] = {'error': message, 'code': code}
    if req_id is not None:
        payload = {
            'jsonrpc': '2.0',
            'id': req_id,
            'code': code,
            'error': {
                'code': -32003 if status == 403 else (-32601 if status == 404 else -32000),
                'message': message,
                'data': {'code': code},
            },
        }
    return jsonify(payload), status


@mcp_connectors_bp.after_request
def _no_store(resp):
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Referrer-Policy'] = 'no-referrer'
    return resp


def _is_internal_origin() -> bool:
    """True ONLY for direct loopback or private Docker-bridge clients (never public nginx)."""
    for hdr in _PROXY_FORWARD_HEADERS:
        if request.headers.get(hdr) is not None:
            return False
    remote = (request.remote_addr or '').strip()
    if not remote:
        return False
    try:
        ip = ipaddress.ip_address(remote.split('%', 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, 'ipv4_mapped', None)
    if mapped is not None:
        ip = mapped
    return any(ip in net for net in _INTERNAL_NETS)


def _contains_tenant_key_recursive(obj: Any, depth: int = 0) -> bool:
    if depth > _MAX_RECURSION_DEPTH:
        return True  # fail closed on pathological nesting
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.strip().lower() in _TENANT_PARAM_KEYS:
                return True
            if _contains_tenant_key_recursive(v, depth + 1):
                return True
    elif isinstance(obj, list):
        for item in obj:
            if _contains_tenant_key_recursive(item, depth + 1):
                return True
    return False


def _has_tenant_param() -> bool:
    if any(k.strip().lower() in _TENANT_PARAM_KEYS for k in request.args.keys()):
        return True
    if any(k.strip().lower() in _TENANT_HEADERS for k in request.headers.keys()):
        return True
    if any(k.strip().lower() in _TENANT_PARAM_KEYS for k in request.form.keys()):
        return True
    if request.is_json or request.data:
        body = request.get_json(silent=True)
        if body is not None and _contains_tenant_key_recursive(body):
            return True
    return False


def _presented_agent_key() -> str | None:
    hdr = request.headers.get('X-Agent-Key')
    if hdr is not None:
        return hdr
    auth = request.headers.get('Authorization', '')
    if auth.startswith('Bearer '):
        return auth[len('Bearer '):].strip()
    return None


def _resolve_tenant() -> str | None:
    resolver = current_app.config.get('MCP_CONNECTORS_TENANT_RESOLVER')
    if callable(resolver):
        raw = str(resolver() or '').strip()
        return raw if _TENANT_RE.fullmatch(raw) else None
    return _proxy.resolve_vault_tenant()


@mcp_connectors_bp.before_request
def _gate():
    if not _is_internal_origin():
        return _fail(
            403,
            'internal_network_only',
            'MCP connector proxy accepts loopback and internal tenant bridge requests only',
        )

    if _proxy.is_proxy_disabled():
        return _fail(503, 'proxy_disabled', 'MCP connectors proxy is disabled')

    own_key = (os.getenv('AGENT_API_KEY') or '').strip()
    if not own_key:
        return _fail(503, 'agent_key_unconfigured', 'AGENT_API_KEY is not configured for this container')

    presented = _presented_agent_key()
    if presented is None or presented == '':
        return _fail(401, 'auth_required', 'X-Agent-Key or Bearer AGENT_API_KEY is required')
    if not hmac.compare_digest(presented.encode('utf-8'), own_key.encode('utf-8')):
        return _fail(403, 'agent_key_invalid', 'This agent key is not valid for this business')

    if _has_tenant_param():
        return _fail(
            403,
            'tenant_param_refused',
            'Tenant is derived server-side only; a tenant parameter is never accepted',
        )

    tenant = _resolve_tenant()
    if not tenant:
        return _fail(403, 'tenant_unbound', 'Server tenant identity is not configured')

    g.mcp_connector_tenant = tenant
    return None


@mcp_connectors_bp.route('/mcp/connectors', methods=['POST'])
def mcp_rpc():
    """Streamable HTTP MCP JSON-RPC 2.0 handler."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get('jsonrpc') != '2.0' or not isinstance(body.get('method'), str):
        return jsonify({
            'jsonrpc': '2.0',
            'id': body.get('id') if isinstance(body, dict) else None,
            'error': {'code': -32600, 'message': 'Invalid JSON-RPC 2.0 request'},
        }), 400

    req_id = body.get('id')
    method = body['method'].strip()
    params = body.get('params') if isinstance(body.get('params'), dict) else {}
    tenant = g.mcp_connector_tenant

    if method == 'initialize':
        return jsonify({
            'jsonrpc': '2.0',
            'id': req_id,
            'result': {
                'protocolVersion': _PROTOCOL_VERSION,
                'capabilities': {'tools': {'listChanged': True}},
                'serverInfo': {'name': 'jambot-connector-mcp', 'version': '1.0.0'},
            },
        }), 200

    if method == 'notifications/initialized':
        return ('', 202)

    if method == 'ping':
        return jsonify({'jsonrpc': '2.0', 'id': req_id, 'result': {}}), 200

    if method == 'tools/list':
        result = _proxy.list_tools(tenant)
        return jsonify({'jsonrpc': '2.0', 'id': req_id, 'result': result}), 200

    if method == 'tools/call':
        tool_name = str(params.get('name') or '').strip()
        arguments = params.get('arguments') if isinstance(params.get('arguments'), dict) else {}
        http_override = current_app.config.get('MCP_CONNECTORS_HTTP_CLIENT')
        status, outcome = _proxy.call_tool(
            tenant,
            tool_name,
            arguments,
            http_request=http_override if callable(http_override) else None,
        )
        if status != 200:
            return _fail(status, outcome.get('code', 'call_refused'), outcome.get('error', 'Refused'), req_id=req_id)
        return jsonify({'jsonrpc': '2.0', 'id': req_id, 'result': outcome['result']}), 200

    return jsonify({
        'jsonrpc': '2.0',
        'id': req_id,
        'error': {'code': -32601, 'message': f'Method not found: {method}'},
    }), 404


@mcp_connectors_bp.route('/mcp/connectors/health', methods=['GET'])
def mcp_health():
    return jsonify(_proxy.get_health(g.mcp_connector_tenant)), 200


@mcp_connectors_bp.route('/mcp/connectors/notifications', methods=['GET'])
def mcp_notifications():
    try:
        since_ver = int(request.args.get('since_version', '0'))
    except (TypeError, ValueError):
        since_ver = 0
    events = _proxy.get_notifications(g.mcp_connector_tenant, since_version=since_ver)
    return jsonify({'ok': True, 'notifications': events, 'count': len(events)}), 200

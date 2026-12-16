"""routes/takeoff_app.py — Standalone Takeoff System served at /takeoff/ on the business's host.

Ships inside the OpenVoiceUI image (versioned, live-only, zero per-job pages, zero client copies,
zero third-party origins), using the exact same Clerk / own-agent-key authentication gate as
`routes/hub.py`.

JamDash (`#/takeoffs`) remains the overview + summaries layer; opening a job or clicking
"Open Takeoff System" navigates to `/takeoff/?job=<id>&from=hub` and "Back to JamDash" returns
to `/hub/#/takeoffs`.

Routes:
  GET /takeoff                -> 308 /takeoff/
  GET /takeoff/               -> index.html + live boot block + /hub/_ovu/hub-auth.js
  GET /takeoff/version.json   -> {app: 'takeoff', mode: 'live', tenant}
  GET /takeoff/<path:rel>     -> static asset beneath takeoff_app/ (no symlinks, no data/)
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import quote, urlencode

from flask import Blueprint, Response, current_app, jsonify, redirect, request

logger = logging.getLogger(__name__)

takeoff_app_bp = Blueprint('takeoff_app', __name__)

TAKEOFF_APP_DIR = Path(
    os.getenv('TAKEOFF_APP_DIR') or (Path(__file__).resolve().parent.parent / 'takeoff_app')
)

_TYPES = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'application/javascript',
    '.mjs': 'application/javascript',
    '.css': 'text/css',
    '.json': 'application/json',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.ico': 'image/x-icon',
    '.woff2': 'font/woff2',
}
_SEGMENT = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,100}$')
_REFUSED_TOP = ('data',)
_SAFE_JOB_RE = re.compile(r'^[a-z0-9][a-z0-9-]{2,63}$')
_SAFE_REV_RE = re.compile(r'^(?:rev-)?[a-z0-9][a-z0-9._-]{0,31}$')
_SAFE_VIEW_RE = re.compile(r'^[a-z0-9_-]{1,32}$')
_SAFE_HOST_RE = re.compile(
    r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$'
)


def _clerk_fapi_origin(publishable_key: str | None = None) -> str | None:
    """Derive https://<fapi-host> from a Clerk publishable key (pk_live_ / pk_test_).

    Clerk encodes its Frontend API domain as base64 after the prefix, terminated by '$'.
    Never hardcode a tenant or platform domain in this public repository; return None on
    missing, malformed, or non-hostname values so CSP stays fail-closed.
    """
    raw = (
        publishable_key
        if publishable_key is not None
        else (os.getenv('CLERK_PUBLISHABLE_KEY') or os.getenv('VITE_CLERK_PUBLISHABLE_KEY') or '')
    ).strip()
    if raw.startswith('pk_live_'):
        encoded = raw[len('pk_live_'):]
    elif raw.startswith('pk_test_'):
        encoded = raw[len('pk_test_'):]
    else:
        return None
    if not encoded:
        return None
    pad = '=' * (-len(encoded) % 4)
    try:
        decoded = base64.b64decode(encoded + pad, validate=True).decode('utf-8')
    except Exception:                              # noqa: BLE001 -- fail closed
        return None
    host = decoded.rstrip('$').strip().lower()
    if not host or len(host) > 253 or not _SAFE_HOST_RE.fullmatch(host):
        return None
    return f'https://{host}'


def _csp_header() -> str:
    # Strict self-only CSP for the Takeoff app. When Clerk session auth is enabled,
    # permit ONLY Clerk's SDK/API origins (matching /hub/_ovu/hub-auth.js) so the
    # 60s __session cookie stays fresh; the takeoff app itself loads zero external assets.
    if _auth_enabled():
        fapi = _clerk_fapi_origin()
        extra = f' {fapi}' if fapi else ''
        clerk_script = f' https://cdn.jsdelivr.net https://*.clerk.accounts.dev{extra}'
        clerk_connect = f' https://*.clerk.accounts.dev{extra}'
        clerk_frame = f' https://*.clerk.accounts.dev{extra}'
    else:
        clerk_script = ''
        clerk_connect = ''
        clerk_frame = ''
    return (
        "default-src 'self'; "
        f"script-src 'self' 'unsafe-inline'{clerk_script}; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' blob: data:; "
        "font-src 'self'; "
        f"connect-src 'self' blob:{clerk_connect}; "
        f"frame-src 'self'{clerk_frame}; "
        "worker-src 'self' blob:; "
        "frame-ancestors 'self'; "
        "base-uri 'self'; "
        "object-src 'none'"
    )


def _auth_enabled() -> bool:
    return bool(current_app.config.get('CLERK_AUTH_ENABLED'))


def _probation_enabled() -> bool:
    """True while the Takeoff dashboard is in [probation] mode (defaults ON)."""
    cfg_val = current_app.config.get('TAKEOFF_PROBATION')
    if cfg_val is not None:
        return bool(cfg_val)
    raw = (os.getenv('TAKEOFF_PROBATION') or '1').strip().lower()
    return raw not in ('0', 'false', 'no', 'off')


def _is_admin_caller(kind: str | None, uid: str | None) -> bool:
    """True ONLY for platform admins (PLATFORM_ADMIN_USER_IDS), never tenant owners.

    Fail-closed: returns False on missing env, errors, agent keys, or tenant owners.
    When Clerk auth is disabled (local/self-test), respects TAKEOFF_LOCAL_ADMIN (default True).
    """
    if kind == 'local':
        return bool(current_app.config.get('TAKEOFF_LOCAL_ADMIN', True))
    if kind != 'clerk' or not uid:
        return False
    try:
        from services.auth import is_platform_admin
        return bool(is_platform_admin(uid))
    except Exception as exc:                       # noqa: BLE001 -- fail closed
        logger.warning('takeoff_app: admin check failed closed: %s', exc)
        return False


def _who():
    """('clerk', user_id) | ('agent', None) | ('local', None) | ('refused', reason) | (None, None)."""
    if not _auth_enabled():
        return 'local', None
    presented = request.headers.get('X-Agent-Key')
    if presented is not None:
        own = (os.getenv('AGENT_API_KEY') or '').strip()
        if own and presented == own:
            return 'agent', None
        return 'refused', 'agent_key_invalid'
    try:
        from services.auth import get_token_from_request, verify_clerk_token
        token = get_token_from_request()
        uid = verify_clerk_token(token) if token else None
    except Exception as exc:                       # noqa: BLE001 -- fail closed
        logger.warning('takeoff_app: auth check failed closed: %s', exc)
        uid = None
    return ('clerk', uid) if uid else (None, None)


def _safe_redirect_target() -> str:
    """Build a safe same-origin redirect path preserving only allowlisted query params."""
    params: dict[str, str] = {}
    job = (request.args.get('job') or '').strip()
    if job and _SAFE_JOB_RE.fullmatch(job):
        params['job'] = job
    rev = (request.args.get('rev') or '').strip()
    if rev and _SAFE_REV_RE.fullmatch(rev):
        params['rev'] = rev
    view = (request.args.get('view') or '').strip()
    if view and _SAFE_VIEW_RE.fullmatch(view):
        params['view'] = view
    if request.args.get('from') == 'hub':
        params['from'] = 'hub'
    if not params:
        return '/takeoff/'
    return '/takeoff/?' + urlencode(params)


def _gate_caller():
    """Return (refusal_response, kind, uid). refusal_response is None when allowed."""
    kind, detail = _who()
    if kind in ('clerk', 'agent', 'local'):
        return None, kind, detail
    if kind == 'refused':
        return jsonify({'error': 'This agent key is not valid for this business', 'code': detail}), 403, None
    accept = request.headers.get('Accept', '')
    if request.method == 'GET' and 'text/html' in accept and not request.headers.get('X-Requested-With'):
        target = _safe_redirect_target()
        return redirect('/?redirect=' + quote(target, safe='/?=&'), code=302), None, None
    return (
        jsonify({
            'error': 'Unauthorized',
            'code': 'auth_required',
            'accepted_credentials': [
                'Authorization: Bearer <Clerk session JWT>',
                '__session cookie (Clerk)',
                'X-Agent-Key: <AGENT_API_KEY> (this business only)',
            ],
        }),
        401,
        None,
    )


def _gate():
    """None when the caller may read /takeoff/, else the response that refuses it."""
    refused, kind, _ = _gate_caller()
    if refused is None:
        return None
    if isinstance(refused, tuple):
        return refused
    if isinstance(kind, int):
        return refused, kind
    return refused


def _tenant_label() -> str:
    t = (os.getenv('JAMBOT_TENANT') or '').strip()
    return t if re.fullmatch(r'[a-z0-9][a-z0-9-]{0,40}', t) else ''


def _no_store(resp: Response, *, is_html: bool = False) -> Response:
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, no-transform'
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    if is_html:
        resp.headers['Content-Security-Policy'] = _csp_header()
    return resp


def _safe_file(rel: str) -> Path | None:
    """Resolve `rel` beneath TAKEOFF_APP_DIR. Every segment checked; no symlink anywhere."""
    parts = [p for p in rel.split('/') if p != '']
    if not parts or parts[0] in _REFUSED_TOP:
        return None
    if any(not _SEGMENT.match(p) or p in ('.', '..') for p in parts):
        return None
    if Path(parts[-1]).suffix.lower() not in _TYPES:
        return None
    cur = TAKEOFF_APP_DIR
    for p in parts:
        cur = cur / p
        if cur.is_symlink():
            return None
    return cur if cur.is_file() else None


def _boot_block(kind: str | None = None, uid: str | None = None) -> str:
    probation = _probation_enabled()
    is_admin = _is_admin_caller(kind, uid)
    cfg = {
        'mode': 'live',
        'tenant': _tenant_label(),
        'auth': _auth_enabled(),
        'clerkPublishableKey': (
            os.getenv('CLERK_PUBLISHABLE_KEY') or os.getenv('VITE_CLERK_PUBLISHABLE_KEY', '')
        ).strip() if _auth_enabled() else '',
        'hubUrl': '/hub/#/takeoffs',
        'apiBase': '/api/biz/v1/takeoff',
        'probation': probation,
        'is_admin': is_admin,
        'readonly': bool(probation and not is_admin),
    }
    data = json.dumps(cfg).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    return (
        '<meta name="jambot-takeoff" content="live">\n'
        '<script id="jambot-takeoff-boot">'
        "globalThis.JAMDASH_MODE='live';"
        'globalThis.JAMBOT_TAKEOFF=%s;'
        'globalThis.JAMBOT_HUB=globalThis.JAMBOT_HUB||globalThis.JAMBOT_TAKEOFF;'
        '</script>\n'
        '<script src="/takeoff/takeoff-auth.js"></script>\n'
    ) % data


@takeoff_app_bp.get('/takeoff')
def takeoff_bare():
    qs = request.query_string.decode('utf-8', errors='ignore')
    dest = f'/takeoff/?{qs}' if qs else '/takeoff/'
    return redirect(dest, code=308)


@takeoff_app_bp.get('/takeoff/')
def takeoff_index():
    refused, kind, uid = _gate_caller()
    if refused is not None:
        return (refused, kind) if isinstance(kind, int) else refused
    index = _safe_file('index.html')
    if index is None:
        return jsonify({'error': 'Takeoff system is not installed in this image', 'code': 'takeoff_not_installed'}), 404
    html = index.read_text(encoding='utf-8')
    if '<head>' not in html:
        return jsonify({'error': 'Takeoff index.html has no <head>', 'code': 'takeoff_broken'}), 500
    html = html.replace('<head>', '<head>\n' + _boot_block(kind, uid), 1)
    return _no_store(Response(html, mimetype='text/html'), is_html=True)


@takeoff_app_bp.get('/takeoff/version.json')
def takeoff_version():
    refused, kind, uid = _gate_caller()
    if refused is not None:
        return (refused, kind) if isinstance(kind, int) else refused
    index = _safe_file('index.html')
    if index is None:
        return jsonify({'error': 'Takeoff system is not installed in this image', 'code': 'takeoff_not_installed'}), 404
    probation = _probation_enabled()
    is_admin = _is_admin_caller(kind, uid)
    return _no_store(jsonify({
        'app': 'takeoff',
        'mode': 'live',
        'tenant': _tenant_label(),
        'api_base': '/api/biz/v1/takeoff',
        'hub_url': '/hub/#/takeoffs',
        'probation': probation,
        'is_admin': is_admin,
        'readonly': bool(probation and not is_admin),
    }))


@takeoff_app_bp.get('/takeoff/<path:rel>')
def takeoff_file(rel):
    refused = _gate()
    if refused is not None:
        return refused
    if rel.rstrip('/') == 'index.html':
        return redirect('/takeoff/', code=302)
    f = _safe_file(rel)
    if f is None:
        return jsonify({'error': 'Not found', 'code': 'not_found'}), 404
    resp = Response(f.read_bytes(), mimetype=_TYPES[f.suffix.lower()])
    return _no_store(resp, is_html=(f.suffix.lower() == '.html'))

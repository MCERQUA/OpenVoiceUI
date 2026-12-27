"""routes/hub.py — the JamBot Hub (JamDash) served on the business's own hostname at /hub/.

The Hub is a static app (MCERQUA/jamdash) that reads business data only
through the common backend (/api/biz/v1, routes/biz.py) and the existing per-tenant read-throughs.
It ships INSIDE this image, vendored from a pinned jamdash commit into hub/ (tools/hub/vendor-hub.sh),
so every business runs the same versioned Hub, exactly like the rest of OpenVoiceUI.

What this blueprint guarantees (tests: tests/test_hub.py):
  * Same people as /api/biz/v1: a Clerk session of an allowed user of THIS business (__session cookie or
    Bearer), or this business's own X-Agent-Key (read-only static files; the agent can check its own Hub).
    A presented but wrong X-Agent-Key is 403. A dev-sandbox key is not a Hub credential.
    No session: a page navigation goes to the sign-in shell and comes back (/?redirect=/hub/), anything else
    gets 401. Auth off (local install, no Clerk key): open, like the rest of the app.
  * Live mode only. The served index.html carries `globalThis.JAMDASH_MODE='live'`; the vendored tree never
    contains the fixture folder data/ (the vendor script drops it, and this route refuses data/ anyway), so a
    business never sees the demo's made-up numbers: a key with no live source renders "unknown".
  * No tenant from the request. The tenant shown is JAMBOT_TENANT (display only); the data API takes its
    tenant from the container, never from the page.
  * Only files that ship in the image are served: no symlink is followed, no dot-segment, no path outside hub/,
    and only the listed file types.

GET /hub                 -> 308 /hub/
GET /hub/                index.html + the live-mode boot block + /hub/_ovu/hub-auth.js
GET /hub/version.json    {hub: 'jamdash', repo, commit, vendored_at, files} (the vendored pin)
GET /hub/<path>          a static file of the vendored app (its scripts and styles are kept by the browser and
                         asked about each time; the sign-in check runs first)
POST /hub/client-log     authenticated, size-capped, PII-scrubbed client error log (server log only, 204)
GET  /hub/appearance     the signed-in person's light / dark choice {theme, saved}
POST /hub/appearance     save it: {"theme": "system" | "light" | "dark"} and nothing else
GET  /hub/hotkey         the signed-in person's push-to-talk hotkey {hotkey, saved}
POST /hub/hotkey         save it: {"hotkey": null | {"type", "code", "label"}} and nothing else
GET /shared/jamdash.css  stamped JamDash design tokens stylesheet served same-origin (public static CSS, zero tenant data)
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, redirect, request

from services import appearance

logger = logging.getLogger(__name__)

hub_bp = Blueprint('hub', __name__)

HUB_DIR = Path(os.getenv('HUB_DIR') or (Path(__file__).resolve().parent.parent / 'hub'))
PIN_FILE = 'VENDORED.json'

_TYPES = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'application/javascript',
    '.mjs': 'application/javascript',
    '.css': 'text/css',
    '.json': 'application/json',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.ico': 'image/x-icon',
    '.woff2': 'font/woff2',
    '.webmanifest': 'application/manifest+json',
}
_SEGMENT = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,100}$')
_REFUSED_TOP = ('data',)          # the fixture folder: never served on a business's host

_APPEARANCE_MAX_BYTES = 256
_HOTKEY_MAX_BYTES = 512
_CLIENT_LOG_MAX_BYTES = 2048
_CLIENT_LOG_KINDS = frozenset({'shape', 'unreachable', 'render_error', 'error', 'http', 'timeout'})
_CLIENT_LOG_KEY_RE = re.compile(r'^[A-Za-z0-9._:-]{1,64}$')
_CLIENT_LOG_VIEW_RE = re.compile(r'^[A-Za-z0-9._:/-]{1,64}$')
_PII_EMAIL_RE = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
_PII_PHONE_RE = re.compile(r'(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)(?!\w)')
_PII_QUERY_RE = re.compile(r'(https?://[^\s?#]+)\?[^\s#]*')
_PII_TOKEN_RE = re.compile(r'(?i)(?:bearer\s+\S+|eyJ[A-Za-z0-9._-]{10,}|(?:sk|pk|ghp|xox|aia)[A-Za-z0-9_-]{8,})')
_PII_LONG_DIGITS_RE = re.compile(r'\b\d{6,}\b')


def _scrub_client_log_reason(raw) -> str:
    """Sanitize a technical client error reason for server logs: single line, length-capped, zero client PII."""
    s = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(raw or '')).strip()
    if not s:
        return ''
    s = _PII_QUERY_RE.sub(r'\1', s)
    s = _PII_TOKEN_RE.sub('[redacted]', s)
    s = _PII_EMAIL_RE.sub('[email]', s)
    s = _PII_PHONE_RE.sub('[phone]', s)
    s = _PII_LONG_DIGITS_RE.sub('[num]', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s[:160]


def _auth_enabled() -> bool:
    return bool(current_app.config.get('CLERK_AUTH_ENABLED'))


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
        logger.warning('hub: auth check failed closed: %s', exc)
        uid = None
    return ('clerk', uid) if uid else (None, None)


def _is_clerk_admin(kind: str | None, detail: str | None) -> bool:
    """Fail-closed Clerk admin check matching app.py (services.auth.is_admin_user)."""
    if kind != 'clerk' or not detail:
        return False
    try:
        from services.auth import is_admin_user
        return bool(is_admin_user(detail))
    except Exception as exc:                       # noqa: BLE001 -- fail closed
        logger.warning('hub: admin check failed closed: %s', exc)
        return False


def _gate_actor():
    """Return (refused_response_or_None, is_admin)."""
    kind, detail = _who()
    if kind in ('clerk', 'agent', 'local'):
        return None, _is_clerk_admin(kind, detail)
    if kind == 'refused':
        return (jsonify({'error': 'This agent key is not valid for this business', 'code': detail}), 403), False
    accept = request.headers.get('Accept', '')
    if request.method == 'GET' and 'text/html' in accept and not request.headers.get('X-Requested-With'):
        return redirect('/?redirect=/hub/', code=302), False
    return (jsonify({'error': 'Unauthorized', 'code': 'auth_required',
                     'accepted_credentials': ['Authorization: Bearer <Clerk session JWT>', '__session cookie (Clerk)',
                                              'X-Agent-Key: <AGENT_API_KEY> (this business only)']}), 401), False


def _gate():
    """None when the caller may read the Hub, else the response that refuses it."""
    refused, _ = _gate_actor()
    return refused


def _pin() -> dict:
    try:
        return json.loads((HUB_DIR / PIN_FILE).read_text())
    except (OSError, ValueError):
        return {}


def _tenant_label() -> str:
    t = (os.getenv('JAMBOT_TENANT') or '').strip()
    return t if re.fullmatch(r'[a-z0-9][a-z0-9-]{0,40}', t) else ''


# JamDash's own scripts, styles, drawings and fonts are the same for every business: the browser keeps them and asks
# each time whether they changed (services/own_files.py). Pictures, the page itself and every data answer do not.
_KEPT = ('.js', '.mjs', '.css', '.svg', '.woff2')


def _own_file(f: Path):
    from services import own_files
    suffix = f.suffix.lower()
    resp = own_files.answer(f.read_bytes(), _TYPES[suffix], suffix)
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return resp


def _no_store(resp):
    # no-transform: Cloudflare must not rewrite the Hub (it injects its analytics beacon into HTML otherwise, which the
    # CSP blocks: a console error on every page view, and a script on the page that this image did not ship).
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, no-transform'
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return resp


def _safe_file(rel: str) -> Path | None:
    """The vendored file at rel, or None. Every segment checked; no symlink anywhere on the way."""
    parts = [p for p in rel.split('/') if p != '']
    if not parts or parts[0] in _REFUSED_TOP:
        return None
    if any(not _SEGMENT.match(p) or p in ('.', '..') for p in parts):
        return None
    if Path(parts[-1]).suffix.lower() not in _TYPES:
        return None
    cur = HUB_DIR
    for p in parts:
        cur = cur / p
        if cur.is_symlink():
            return None
    return cur if cur.is_file() else None


def _module_text(rel: str) -> str | None:
    f = _safe_file(rel)
    try:
        return f.read_text(encoding='utf-8') if f and f.suffix.lower() in ('.js', '.mjs') else None
    except (OSError, UnicodeError):
        return None


def _with_preload(html: str) -> str:
    """The page with one modulepreload line per script it needs before it can run (services/hub_preload.py), so the
    browser asks for them together. Any trouble leaves the page as it was: it loads without the lines."""
    try:
        from services import hub_preload
        lines = hub_preload.links(str(HUB_DIR), html, '/hub/', _module_text, lambda rel: _safe_file(rel) is not None)
    except Exception as exc:                       # noqa: BLE001 -- the preload is only a speed-up
        logger.warning('hub: no script preload (%s)', type(exc).__name__)
        return html
    return html.replace('</head>', lines + '</head>', 1)


def _boot_block() -> str:
    pin = _pin()
    theme, theme_saved = appearance.read_theme(appearance.person_for(*_who()))
    cfg = {
        'theme': theme,
        'themeSaved': theme_saved,
        'tenant': _tenant_label(),
        'commit': str(pin.get('commit') or '')[:40],
        'auth': _auth_enabled(),
        'clerkPublishableKey': (os.getenv('CLERK_PUBLISHABLE_KEY') or os.getenv('VITE_CLERK_PUBLISHABLE_KEY', '')).strip()
        if _auth_enabled() else '',
    }
    data = json.dumps(cfg).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    return ('<meta name="jambot-hub" content="%s">\n'
            '<script id="jambot-hub-boot">globalThis.JAMDASH_MODE=\'live\';'
            'globalThis.JAMBOT_HUB=%s;globalThis.JAMDASH_TENANT=globalThis.JAMBOT_HUB.tenant||undefined;'
            # set before the first paint, so a saved choice never flashes the device's colours first
            # "?theme=" is a choice whose save was still on the way when a link was followed (theme.js)
            '(function(t){var q=/[?&]theme=(system|light|dark)(&|$)/.exec(location.search);if(q)t=q[1];'
            'if(t===\'light\'||t===\'dark\'){var r=document.documentElement;'
            'r.setAttribute(\'data-theme\',t);r.style.colorScheme=t}})(globalThis.JAMBOT_HUB.theme)</script>\n'
            '<script src="/hub/_ovu/hub-auth.js"></script>\n') % (cfg['commit'] or 'unpinned', data)


@hub_bp.get('/hub')
def hub_bare():
    return redirect('/hub/', code=308)


@hub_bp.get('/hub/')
def hub_index():
    refused = _gate()
    if refused is not None:
        return refused
    index = _safe_file('index.html')
    if index is None:
        return jsonify({'error': 'The Hub is not installed in this image', 'code': 'hub_not_installed'}), 404
    html = index.read_text(encoding='utf-8')
    if '<head>' not in html:
        return jsonify({'error': 'The vendored Hub index.html has no <head>', 'code': 'hub_broken'}), 500
    html = html.replace('<head>', '<head>\n' + _boot_block(), 1)
    return _no_store(Response(_with_preload(html), mimetype='text/html'))


@hub_bp.get('/hub/version.json')
def hub_version():
    refused = _gate()
    if refused is not None:
        return refused
    pin = _pin()
    if not pin:
        return jsonify({'error': 'The Hub is not installed in this image', 'code': 'hub_not_installed'}), 404
    return _no_store(jsonify({'hub': 'jamdash', 'repo': pin.get('repo'), 'commit': pin.get('commit'),
                              'vendored_at': pin.get('vendored_at'), 'files': pin.get('file_count'),
                              'mode': 'live', 'tenant': _tenant_label()}))


def _appearance_person():
    """(person, None) for a signed-in person, else (None, refusal)."""
    kind, uid = _who()
    person = appearance.person_for(kind, uid)
    if person:
        return person, None
    if kind == 'agent':
        return None, (jsonify({'error': 'An agent key has no appearance setting', 'code': 'person_required'}), 403)
    refused = _gate()
    if refused is None:                            # nobody to act for: never go on without a person
        refused = (jsonify({'error': 'Sign in first', 'code': 'auth_required'}), 401)
    return None, refused


@hub_bp.get('/hub/appearance')
def hub_appearance():
    person, refused = _appearance_person()
    if refused is not None:
        return refused
    theme, saved = appearance.read_theme(person)
    return _no_store(jsonify({'theme': theme, 'saved': saved}))


@hub_bp.post('/hub/appearance')
def hub_appearance_save():
    person, refused = _appearance_person()
    if refused is not None:
        return refused
    if (request.content_length or 0) > _APPEARANCE_MAX_BYTES:
        return _no_store(jsonify({'error': 'Payload too large', 'code': 'payload_too_large'})), 413
    body = request.get_json(silent=True)           # application/json only
    if not isinstance(body, dict) or set(body) != {'theme'} or body['theme'] not in appearance.THEMES:
        return _no_store(jsonify({'error': 'Send only theme: system, light or dark', 'code': 'bad_theme'})), 400
    try:
        appearance.save_theme(person, body['theme'])
    except Exception as exc:                       # noqa: BLE001 -- the page keeps the choice and says so
        logger.warning('hub: appearance not saved (%s)', type(exc).__name__)
        return _no_store(jsonify({'error': 'Not saved', 'code': 'not_saved'})), 503
    return _no_store(jsonify({'theme': body['theme'], 'saved': True}))


@hub_bp.get('/hub/hotkey')
def hub_hotkey():
    person, refused = _appearance_person()
    if refused is not None:
        return refused
    hotkey, saved = appearance.read_hotkey(person)
    return _no_store(jsonify({'hotkey': hotkey, 'saved': saved}))


@hub_bp.post('/hub/hotkey')
def hub_hotkey_save():
    person, refused = _appearance_person()
    if refused is not None:
        return refused
    if (request.content_length or 0) > _HOTKEY_MAX_BYTES:
        return _no_store(jsonify({'error': 'Payload too large', 'code': 'payload_too_large'})), 413
    body = request.get_json(silent=True)           # application/json only
    if (not isinstance(body, dict) or set(body) != {'hotkey'}
            or (body['hotkey'] is not None and not appearance.valid_hotkey(body['hotkey']))):
        return _no_store(jsonify({'error': 'Send only hotkey: null or a key/mouse hotkey', 'code': 'bad_hotkey'})), 400
    try:
        appearance.save_hotkey(person, body['hotkey'])
    except Exception as exc:                       # noqa: BLE001 -- the page keeps the hotkey and says so
        logger.warning('hub: hotkey not saved (%s)', type(exc).__name__)
        return _no_store(jsonify({'error': 'Not saved', 'code': 'not_saved'})), 503
    return _no_store(jsonify({'hotkey': body['hotkey'], 'saved': True}))


@hub_bp.get('/hub/<path:rel>')
def hub_file(rel):
    refused, is_admin = _gate_actor()
    if refused is not None:
        return refused
    if rel == 'ext/manifest.json':
        from services import extensions as _extensions
        return _no_store(jsonify(_extensions.get_hub_ext_manifest(current_app, is_admin=is_admin)))
    if rel.startswith('ext/assets/'):
        from services import extensions as _extensions
        rest = rel[len('ext/assets/'):]
        ext_name, sep, asset_rel = rest.partition('/')
        if not sep or not ext_name or not asset_rel:
            return jsonify({'error': 'Not found', 'code': 'not_found'}), 404
        status, asset_path, mime = _extensions.resolve_hub_ext_asset(
            ext_name, asset_rel, current_app, is_admin=is_admin
        )
        if status == 'forbidden':
            return jsonify({'error': 'Forbidden', 'code': 'forbidden'}), 403
        if status != 'ok' or asset_path is None or mime is None:
            return jsonify({'error': 'Not found', 'code': 'not_found'}), 404
        return _no_store(Response(asset_path.read_bytes(), mimetype=mime))
    if rel == PIN_FILE or rel.rstrip('/') == 'index.html':
        return redirect('/hub/', code=302) if rel.rstrip('/') == 'index.html' else (
            jsonify({'error': 'Not found', 'code': 'not_found'}), 404)
    f = _safe_file(rel)
    if f is None:
        return jsonify({'error': 'Not found', 'code': 'not_found'}), 404
    if f.suffix.lower() in _KEPT:
        return _own_file(f)
    resp = Response(f.read_bytes(), mimetype=_TYPES[f.suffix.lower()])
    return _no_store(resp)


@hub_bp.post('/hub/client-log')
def hub_client_log():
    """Accept authenticated, size-capped technical Hub client errors and write sanitized lines to server logs only."""
    refused = _gate()
    if refused is not None:
        return refused
    cl = request.content_length
    if cl is not None and cl > _CLIENT_LOG_MAX_BYTES:
        return _no_store(jsonify({'error': 'Payload too large', 'code': 'payload_too_large'})), 413
    raw = request.get_data(cache=False, as_text=False)
    if len(raw) > _CLIENT_LOG_MAX_BYTES:
        return _no_store(jsonify({'error': 'Payload too large', 'code': 'payload_too_large'})), 413
    try:
        payload = json.loads(raw.decode('utf-8')) if raw else None
    except (UnicodeDecodeError, ValueError):
        return _no_store(jsonify({'error': 'Invalid JSON', 'code': 'invalid_json'})), 400
    if not isinstance(payload, dict):
        return _no_store(jsonify({'error': 'JSON object required', 'code': 'invalid_json'})), 400

    raw_key = str(payload.get('key') or '').strip()
    key = raw_key if _CLIENT_LOG_KEY_RE.match(raw_key) else 'invalid'
    raw_kind = str(payload.get('kind') or 'error').strip().lower()
    kind = raw_kind if raw_kind in _CLIENT_LOG_KINDS else 'other'
    raw_status = payload.get('status')
    status = raw_status if (isinstance(raw_status, int) and not isinstance(raw_status, bool) and 0 <= raw_status <= 599) else None
    raw_code = str(payload.get('code') or '').strip()
    code = raw_code if (raw_code and _CLIENT_LOG_KEY_RE.match(raw_code)) else ''
    raw_view = str(payload.get('view') or '').strip()
    view = raw_view if (raw_view and _CLIENT_LOG_VIEW_RE.match(raw_view)) else ''
    reason = _scrub_client_log_reason(payload.get('reason'))

    logger.warning(
        'hub_client_error: key=%s kind=%s status=%s code=%s view=%s reason=%s',
        key, kind, status, code or '-', view or '-', reason or '-',
    )
    return _no_store(Response('', status=204))


@hub_bp.get('/shared/jamdash.css')
def shared_jamdash_css():
    """Serve the vendored stamped JamDash token stylesheet same-origin on every tenant.

    Public static CSS design tokens only (zero tenant data), so Hub, extensions,
    and canvas pages can all link /shared/jamdash.css under strict style-src 'self'
    CSP without cross-origin exceptions.
    """
    f = _safe_file('assets/css/jamdash.css')
    if f is None:
        return jsonify({'error': 'Shared JamDash stylesheet is not installed in this image',
                        'code': 'shared_css_not_installed'}), 404
    data = f.read_bytes()
    from services import own_files
    resp = own_files.answer(data, 'text/css', '.css')
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
    pin = _pin()
    if pin.get('commit'):
        resp.headers['X-JamDash-Commit'] = str(pin['commit'])[:40]
    resp.headers['X-JamDash-CSS-Sha256'] = hashlib.sha256(data).hexdigest()
    return resp

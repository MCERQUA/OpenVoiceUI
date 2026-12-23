"""routes/key_page.py: the page where an owner types a key, on an address of its own.

Why it is not in the app: canvas pages are written by the agent and run on the app's origin with the
owner's session. A script in one of them can read a field the owner types into, and can press the
buttons the owner can press. What must be the owner's alone therefore needs another origin.

  OWNER_KEY_ORIGIN=https://keys-<tenant>.example.com

  set      On that host this app serves the paths below and nothing else, and the app itself no longer
           takes keys or widens what a connector of the owner's own may do, or says yes to offering how
           it connects (needs_key_page()).
           The name has to start with keys-: that is what the owner is told to look for, and it cannot be
           the address of the app by mistake. Anything else is refused with a line in the log, and then
           keys can be entered nowhere (check_setting()).
  not set  Nothing changes in the app (self-hosted: the key is typed there, as for the built-in ones).
           A host called keys-* answers 404 to everything, so a DNS name alone never opens the app twice.

  GET  /keys/connector/<id>           the card, the key field, the "may change things" switch
  POST /keys/connector/<id>/confirm   {digest, key[, username, share]}
  POST /keys/connector/<id>/write     {allow}
  POST /keys/connector/<id>/share     {share}
  GET  /keys/signin, POST /keys/session, POST /keys/signout, GET /keys/assets/<file>

Signing in, cookie, page token and headers are the ones of the staff origin (routes/biz.py): a session
token issued to this origin (azp) becomes a host-only httpOnly cookie, and every write also carries a
token that only the page itself was given. Both last TTL_S here. Signing out of the app calls
/keys/signout; a cookie copied before that stays valid until its TTL_S end. Other key fields can move here
as further pages.

They are signed with a secret of this page alone, derived from the key that encrypts the vault
(VAULT_KEK_PATH). Without that key no key can be saved either, so the page then only says so (503). It needs
no business database, and nothing signed here is worth anything on the staff origin, or the other way round.

What this cannot stop: a page in the app can send the owner to a look-alike address. The connector's
card therefore says which address is the right one before the owner goes there.
"""
from __future__ import annotations

import difflib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from pathlib import Path
from urllib.parse import quote, urlparse

from flask import Blueprint, Response, current_app, g, jsonify, redirect, request

from routes import biz
from routes import custom_connectors as _routes
from services import custom_connectors as _custom
from services import mcp_connectors_proxy as _proxy
from services import vault as _vault
from services.vault_crypto import VaultCryptoError, derive_key

logger = logging.getLogger(__name__)

SETTING = 'OWNER_KEY_ORIGIN'
PREFIX = '/keys/'
HOST_START = 'keys-'
TTL_S = 15 * 60
NOT_READY = 'You cannot enter a key at the moment.'
LOOKS_LIKE = 0.7
_UI = Path(__file__).resolve().parent.parent / 'src' / 'ui' / 'connectors'
_ASSETS = {'ConnectorsMenu.css': 'text/css', 'CreateConnector.js': 'text/javascript', 'KeyPage.js': 'text/javascript'}

key_page_bp = Blueprint('key_page', __name__, url_prefix='/keys')


def key_origin() -> str | None:
    so = biz.staff_origin(SETTING)
    return so if so and so.startswith(f'https://{HOST_START}') else None


def check_setting() -> None:
    """Once at start: say in the log when the setting is there and not used, or without a sign-in, or seems to
    be misspelled."""
    from services import auth
    if needs_key_page() and not key_origin():
        host = urlparse(os.getenv(SETTING).strip()).hostname
        why = 'it is the address of the app itself' if host and host == (os.getenv('DOMAIN') or '').strip().lower() \
            else f'it has to be https://{HOST_START}<name>, nothing after it'
        logger.error('%s is not used: %s. The app runs, but no key can be entered for a connector the owner creates.', SETTING, why)
    elif needs_key_page() and not auth._CLERK_CONFIGURED:
        logger.error('%s is set, but there is no sign-in with Clerk. The page for keys then cannot tell the owner '
                     'from the agent, so it protects nothing.', SETTING)
    for name in sorted(os.environ):
        if name != SETTING and difflib.SequenceMatcher(None, SETTING, name.upper()).ratio() >= LOOKS_LIKE:
            logger.warning('%s is not a setting of this app. Is %s meant?', name[:60], SETTING)


def needs_key_page() -> bool:
    """True as soon as the setting is there, also when it is misspelled: then keys can be entered nowhere."""
    return bool((os.getenv(SETTING) or '').strip())


def keys_can_be_entered(tenant: str) -> bool:
    """True when the owner can finish a connector here and the agent can use it: the vault encrypts the key, there
    is a place to type it, and the agent's way in is open."""
    from services.custom_connectors import key_storage_ready
    return key_storage_ready(tenant) and not (needs_key_page() and not key_origin()) and \
        not _proxy.is_proxy_disabled() and bool((os.getenv('AGENT_API_KEY') or '').strip())


def page_url(cid: str) -> str:
    return f'{key_origin()}{PREFIX}connector/{cid}' if key_origin() else ''


def _refuse(status: int, code: str, message: str):
    return jsonify({'ok': False, 'code': code, 'error': message}), status


def _not_ready():
    """No usable vault key. Whoever opens a page reads it as a page."""
    if request.method != 'GET':
        return _refuse(503, 'vault_not_encrypted', NOT_READY)
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Enter a key</title></head>
<body><main><h1>Enter a key</h1><p>{NOT_READY}</p></main></body></html>"""
    return biz._staff_headers(Response(html, status=503, mimetype='text/html'), (
        "default-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"))


def _page_mac():
    """The signature of this page's cookie and page token, or None: no vault key, so nobody can be signed in."""
    tenant = _routes._tenant()
    try:
        secret = derive_key(_vault._vault_dir(tenant), f'key-page-signing:{tenant}')
    except (VaultCryptoError, OSError, ValueError) as exc:
        logger.error('key page: the vault key cannot be used (%s)', exc.__class__.__name__)
        return None
    if secret is None:
        return None
    return lambda *parts: hmac.new(secret, '|'.join(str(p) for p in parts).encode(), hashlib.sha256).hexdigest()


def key_host_gate():
    """App-level before_request, after the staff origin's: the key host serves the key page only, and the
    key page is served only there."""
    host = (request.host or '').lower()
    so = key_origin()
    here = bool(so) and host == urlparse(so).netloc
    if here or host.startswith(HOST_START):
        g.staff_host = True                       # biz.staff_host_headers: no framing, no CORS, no caching
    if here and request.blueprint == key_page_bp.name and request.method in ('GET', 'POST'):
        g.staff_host_ok = True                    # app.py: signed in by this origin's cookie, checked below
        g.key_host = True
        return None
    if here or host.startswith(HOST_START) or request.path.startswith(PREFIX):
        return _refuse(404, 'not_found', 'Not found')
    return None


@key_page_bp.before_request
def _owner_on_this_page():
    if not g.get('key_host'):
        return _refuse(404, 'not_found', 'Not found')
    if 'cid' in (request.view_args or {}) and _proxy.refuse_other_spellings():
        return _proxy.refuse_other_spellings()
    if request.headers.get('X-Agent-Key') is not None:
        return _refuse(403, 'owner_only', 'This page is for the owner, not for the agent.')
    if _routes._has_tenant_param():
        return _refuse(403, 'tenant_param_refused', 'A tenant parameter is never accepted.')
    if _routes._too_large():
        return _routes._too_large()
    if request.endpoint in ('key_page.signout', 'key_page.asset'):
        return None
    g.key_page_mac = _page_mac()
    if g.key_page_mac is None:
        return _not_ready()
    if request.endpoint in ('key_page.signin', 'key_page.session'):
        return None
    so = key_origin()
    by = biz.staff_session_by(request.cookies.get(biz.STAFF_COOKIE), so, g.key_page_mac)
    if not by:
        if request.method == 'GET':
            return redirect(f'{PREFIX}signin?next={quote(request.path, safe="")}')
        return _refuse(401, 'signed_out', 'You were signed out. Reload this page.')
    from services.auth import is_admin_user
    user = by[len('clerk:'):] if by.startswith('clerk:') else None
    if (user is not None or current_app.config.get('CLERK_AUTH_ENABLED')) and not is_admin_user(user):
        return _refuse(403, 'owner_only', 'Only the owner of this app can enter keys.')
    if request.method == 'POST':
        token = request.headers.get(biz.STAFF_SURFACE_HEADER)
        if request.headers.get('Origin') != so or biz._site_refusal(so) or \
                not biz.staff_surface_token_ok(token, by, request.view_args.get('cid'), so, g.key_page_mac):
            return _refuse(403, 'not_this_page', 'This did not come from this page. Reload it and try again.')
    g.key_page_by = by
    return None


@key_page_bp.route('/signin', methods=['GET'])
def signin():
    wanted = request.args.get('next', '')
    if not re.fullmatch(r'/keys/connector/cx_[a-z0-9_]{1,40}', wanted):
        return _refuse(404, 'not_found', 'Not found')
    return biz.staff_signin_page('Sign in', 'Sign in to enter a key. It is the same sign-in as in the app.', wanted, PREFIX + 'session')


@key_page_bp.route('/session', methods=['POST'])
def session():
    return biz.staff_session_exchange(key_origin(), TTL_S, g.key_page_mac)


@key_page_bp.route('/signout', methods=['POST'])
def signout():
    """The app calls this from its own address when the owner signs out there. All it can do is forget the
    cookie, so it takes the call from any page; the answer is readable by none."""
    return biz.staff_signed_out()


@key_page_bp.route('/assets/<name>', methods=['GET'])
def asset(name):
    if name not in _ASSETS:
        return _refuse(404, 'not_found', 'Not found')
    return Response((_UI / name).read_bytes(), mimetype=_ASSETS[name])


def _item(cid: str) -> dict | None:
    return next((i for i in _custom.list_items(_routes._tenant())['items'] if i['id'] == cid), None)


@key_page_bp.route('/connector/<cid>', methods=['GET'])
def connector(cid):
    if request.headers.get('Sec-Fetch-Dest', 'document') != 'document' or request.headers.get('Sec-Fetch-Mode', 'navigate') != 'navigate':
        return _refuse(403, 'navigation_only', 'This page only opens by itself, never inside another page.')
    item = _item(cid)
    if item is None:
        return _refuse(404, 'not_found', 'This connector is not there any more.')
    nonce = secrets.token_urlsafe(18)
    boot = {'item': item, 'minutes': TTL_S // 60,
            'token': biz.mint_staff_surface(g.key_page_by, cid, key_origin(), TTL_S, g.key_page_mac)}
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Enter a key</title>
<link rel="stylesheet" href="{PREFIX}assets/ConnectorsMenu.css"></head>
<body class="cc-page"><main id="page"></main>
<script nonce="{nonce}" type="application/json" id="boot">{json.dumps(boot).replace("<", chr(92) + "u003c")}</script>
<script nonce="{nonce}" src="{PREFIX}assets/CreateConnector.js"></script>
<script nonce="{nonce}" src="{PREFIX}assets/KeyPage.js"></script></body></html>"""
    return biz._staff_headers(Response(html, mimetype='text/html'), (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'self'; connect-src 'self'; form-action 'none'; "
        "base-uri 'none'; frame-ancestors 'none'"))


def _with_item(answer, cid):
    """The page draws itself again from what the server says now."""
    response = current_app.make_response(answer)
    response.set_data(json.dumps({**response.get_json(), 'item': _item(cid)}))
    return response


@key_page_bp.route('/connector/<cid>/confirm', methods=['POST'])
def confirm(cid):
    body = request.get_json(silent=True)
    return _with_item(_routes._run(_custom.confirm, cid, body if isinstance(body, dict) else {}, _routes._http_override()), cid)


@key_page_bp.route('/connector/<cid>/write', methods=['POST'])
def write(cid):
    body = request.get_json(silent=True)
    allow = body.get('allow') if isinstance(body, dict) else None
    if not isinstance(allow, bool) or not _custom.is_active(_routes._tenant(), cid):
        return _refuse(400, 'invalid_body', 'That did not work. Reload this page.')

    def change(tenant):
        _proxy.set_connector_policy(tenant, cid, allow_write=allow, allow_destructive=allow)
        return {'ok': True}
    return _with_item(_routes._run(change), cid)


@key_page_bp.route('/connector/<cid>/share', methods=['POST'])
def share(cid):
    body = request.get_json(silent=True)
    return _with_item(_routes._run(_custom.set_share, cid, body if isinstance(body, dict) else {}), cid)

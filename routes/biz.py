"""routes/biz.py — the JamBot client backend API (/api/biz/v1) and the page SDK (/jb/v1/jb.js).

Every client page, dashboard or company app reads and writes business data through
this one API (Rule Book mikes-decisions/client-apps-use-the-common-backend). The
store is services/biz/store.py: one business.db per tenant, in the tenant's own db
dir. The tenant and the db dir come from the container env ONLY; no route takes a
tenant or a path, and a request that names a tenant is refused.

Auth (in addition to app.py require_auth):
  owner  Clerk session (__session cookie or Bearer)        by = clerk:<user id>
  agent  this tenant's X-Agent-Key (AGENT_API_KEY)          by = agent:<tenant>
         agent writes must carry source = {channel, ref, confidence, words}
  A presented but wrong X-Agent-Key is 403, never a fall-through.
  staff surface (host rulings H4 + R1, rules 1.4.0): a SEPARATE origin, BIZ_STAFF_ORIGIN
         (https://crt-staff-<tenant>.jam-bot.com), that serves only the platform staff pages, their API and
         jb.js. Signed in there with a Clerk JWT whose azp IS that origin -> httpOnly __Host-jb_staff cookie;
         every write there also carries the page's token (X-JB-Staff-Surface). Where the risk-transfer pack
         is on, crt_* and /crt/... are written only there (403 staff_surface_required elsewhere); contact,
         document and company stay writable anywhere, and each write is stamped with whether it came from
         the staff surface (the verdict counts only staff-surface person-writes).

GET    /api/biz/v1/health
GET    /api/biz/v1/hub/summary             the JamBot Hub overview: per-section counts + verdicts (read-only)
GET    /api/biz/v1/money/balances          per invoice: what is still owed, or "check" (read-only)
GET    /api/biz/v1/brand-kit               the business's Brand Kit from uploads/ (read-only, metered)
GET    /api/biz/v1/feed                    the client feed (routes/biz_feed.py): ?view=needs|recent|favorites|done|all
GET    /api/biz/v1/feed/<card>             one card;  POST /api/biz/v1/feed/<card>/actions  If-Match; owner only
GET    /api/biz/v1/schema                  merged registry (core + library adoptions + tenant overlay)
GET    /api/biz/v1/schema/<collection>
POST   /api/biz/v1/schema/custom           additive only; new fields filed as library candidates
POST   /api/biz/v1/schema/adopt            {collection, key} adopt a shared-library field
GET    /api/biz/v1/schema/proposals        this tenant's candidate field definitions
GET    /api/biz/v1/fields/library          the shared field library (definitions only)
GET    /api/biz/v1/<collection>            ?where=<json>&sort=-field&limit=&cursor=&include=a,b&archived=1
POST   /api/biz/v1/<collection>            {data, source, idem?}  the same idem again answers the first record
GET    /api/biz/v1/<collection>/<id>
PATCH  /api/biz/v1/<collection>/<id>       If-Match: <version>; {data, clear, source}
       lead (read-through, services/biz/leads.py): the four record routes above are served from the platform
       lead system for this container's tenant only, never stored here; PATCH edits status and notes only
POST   /api/biz/v1/lead/<id>/convert       {contact_id?, contact?, job?, lead_status?, source} -> contact + job here
GET    /api/biz/v1/<collection>/<id>/timeline
POST   /api/biz/v1/<collection>/<id>/archive | /unarchive
POST   /api/biz/v1/counters/<name>/next    {prefix, pad} (used on first call only)
GET    /api/biz/v1/events?since=<id>       change feed (poll)
GET    /api/biz/v1/export                  whole tenant as JSON (owner only)
POST   /api/biz/v1/files                   multipart "file" (+ "source" JSON, "name"): backend-private store
GET    /api/biz/v1/files/<id>              the bytes, as an attachment (a person's session only)
GET    /api/biz/v1/files/<id>/meta         {id, sha256, url: biz-file:<id>, content_type, size, name}
GET    /api/biz/v1/packs                   the packs this engine ships + the ones this business turned on
GET    /api/biz/v1/quoting/jobs            read-only quoting board, /jobs/<id>, /jobs/<id>/estimate.png
       (routes/biz_quoting.py; owner + own agent only; every other verb 405)
POST   /api/biz/v1/packs/<name>/enable     turn a pack on (additive, permanent; agent writes need a source)
       /api/biz/v1/<prefix>/...            a turned-on pack's own routes (contract: services/biz/packs)

Company system (phase 2, design section 9):
GET    /api/biz/v1/registry/pages          ?archived=1   the pages of this company system
POST   /api/biz/v1/registry/pages          {file, label, section, ...} -> 201 (+ first_of_system)
GET    /api/biz/v1/registry/pages/<id>
PATCH  /api/biz/v1/registry/pages/<id>     If-Match: <version>
POST   /api/biz/v1/registry/pages/<id>/archive | /unarchive
GET    /api/biz/v1/registry/shell          ?page=<id>   what the menu shell draws (sections, tabs, theme)
GET    /api/biz/v1/registry/resolve        ?collection=&id= | &job_number=   the deep link that opens a record
GET    /api/biz/v1/<collection>/aggregate  ?where=&sum=a,b&group_by=f&flagged=1   server-side count / sums
POST   /api/biz/v1/<collection>/<id>/confirm {fields:[..], note}   a person clears "needs check" flags (owner only)

Dev sandboxes (only where BIZ_SANDBOXES is set; see services/biz/sandbox.py):
GET    /api/biz/v1/dev/pages               the sandbox's page files
PUT    /api/biz/v1/dev/pages/<file>        {html} publish a page into the sandbox (sandbox key only)
GET    /api/biz/v1/dev/pages/<file>        the file + the shell tags the server would inject

Static, served from the image (public assets; the data behind them is gated):
GET    /jb/v1/jb.js  /jb/v1/shell.js  /jb/v1/shell.css  /jb/v1/feed.js  /jb/v1/social-approvals.js  /jb/v1/sdk.md
       (also /jb/v1/)
"""
from __future__ import annotations

import hashlib
import hmac
import html as _html
import json
import logging
import os
import re
import secrets
import stat as _stat
import threading
import time
from urllib.parse import urlparse
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, Response, current_app, g, jsonify, redirect, request, send_file

from services.biz import ask_history as _ask_history
from services.biz import autonomy as _autonomy
from services.biz import brand_kit as _brand_kit
from services.biz import brand_vision as _brand_vision
from services.biz import leads as _leads
from services.biz import sandbox as _sandbox
from services.biz import hub as _hub
from services.biz import rules as _rules
from services.biz import spam_checklist as _spam_checklist
from services.biz import spam_calls as _spam_calls
from services.biz import support_tickets as _support_tickets
from services.biz import tools_catalog as _tools_catalog
from services.biz.pages import FILE_RE, RECORD_PARAM, build_theme, check_file, page_for_record, shell_model
from services.biz.schema import SchemaError
from services.biz.store import FILE_ID_RE, FILE_MAX_BYTES, BizStore, resolve_location
from services.paths import JB_SDK_DIR
from services.safe_open import Anchored, UnsafePath, lstat_beneath, scandir_beneath

logger = logging.getLogger(__name__)

API = '/api/biz/v1'
MAX_BODY_BYTES = 1024 * 1024
_RETRY_OPEN_AFTER_S = 60

biz_bp = Blueprint('biz', __name__)
jb_sdk_bp = Blueprint('jb_sdk', __name__)
_open_lock = threading.Lock()


def _hosted() -> bool:
    return bool(current_app.config.get('CLERK_AUTH_ENABLED')) or \
        os.getenv('CANVAS_REQUIRE_AUTH', '').strip().lower() == 'true'


def _open_main():
    tenant, db_dir = resolve_location(hosted=_hosted())
    return BizStore(db_dir, tenant)


def _open_sandbox(name):
    tenant, db_dir = resolve_location(hosted=_hosted())
    return BizStore(Path(db_dir) / 'sandboxes' / name, _sandbox.tenant_id(tenant, name))


def get_store(sandbox: str | None = None) -> BizStore:
    """The tenant's store (or one dev sandbox's), opened once per app.

    A refusal is cached for a minute, then retried.
    """
    ext = current_app.extensions.setdefault('biz', {})
    slot = 'store' if sandbox is None else 'sandbox:' + sandbox
    store = ext.get(slot)
    if store is not None:
        return store
    with _open_lock:
        store = ext.get(slot)
        if store is not None:
            return store
        failed = ext.get('open_error:' + slot)
        if failed and time.monotonic() - failed[0] < _RETRY_OPEN_AFTER_S:
            raise failed[1]
        try:
            store = _open_main() if sandbox is None else _open_sandbox(sandbox)
        except SchemaError as exc:
            ext['open_error:' + slot] = (time.monotonic(), exc)
            logger.error('biz: store %s refused to open: %s (%s)', slot, exc.code, exc.message)
            raise
        ext.pop('open_error:' + slot, None)
        ext[slot] = store
        return store


def _canvas_dir() -> Path:
    import routes.canvas as canvas          # the same (patchable) dir the page server reads
    return Path(canvas.CANVAS_PAGES_DIR)


def _pages_dir(sandbox: str | None) -> Path:
    base = _canvas_dir()
    return base if sandbox is None else base / 'sandbox' / sandbox


def _page_rel(sandbox: str | None, name: str = '') -> str:
    """A page path RELATIVE to the canvas-pages mount (the anchor for every no-follow open below)."""
    parts = ([] if sandbox is None else ['sandbox', sandbox]) + ([name] if name else [])
    return '/'.join(parts)


def _page_is_file(sandbox: str | None, name: str) -> bool:
    """A regular file, never a symlink followed (the agent writes this tree: PR #597 safe_open)."""
    return Anchored(_canvas_dir(), _page_rel(sandbox, name)).is_file()


def _fail(status, code, message, **extra):
    return jsonify({'error': message, 'code': code, **extra}), status


@biz_bp.errorhandler(SchemaError)
def _schema_error(exc: SchemaError):
    return jsonify(exc.to_dict()), exc.status


# ── the platform staff surface: its OWN origin (host rulings H4 + R1, 2026-11-17) ──────────────
# A page the tenant's agent can write (canvas-pages) runs in the staff browser on the tenant origin, and OVU's
# canvas auth bridge hands that page the staff member's live Clerk JWT (gate-4 re-check #4, R1). So nothing a
# canvas-origin script holds may person-write where the risk-transfer verdict reads person-writes:
#   * The staff surface is a SEPARATE origin (BIZ_STAFF_ORIGIN, e.g. https://crt-staff-<tenant>.jam-bot.com).
#     On that Host this app serves ONLY the platform staff pages (from the image), their JSON API and
#     /jb/v1/jb.js -- never a canvas page, /openclaw-ui/, /uploads/ or anything the agent can influence.
#   * Signing in there: a Clerk session JWT whose `azp` (authorized party) IS the staff origin. Clerk sets
#     `azp` from the Origin header of the browser request to its Frontend API that minted the token, and
#     minting needs the httpOnly `__client` cookie on the FAPI domain; so neither a canvas page (its tokens
#     carry azp = the canvas origin) nor the agent (no `__client` cookie) can obtain one. A canvas-origin JWT
#     is refused, whatever headers come with it. The exchange sets `__Host-jb_staff`: httpOnly, Secure,
#     SameSite=Strict, host-only, signed with this tenant's persisted secret (never per-worker random).
#   * Every write on the staff origin also carries the per-render page token (X-JB-Staff-Surface), which no
#     same-site page can read (cross-origin) or send without a CORS preflight that this origin never grants.
#   * crt_* records and /crt/... actions are written ONLY from the staff origin (403 elsewhere). contact,
#     document and company stay writable from any staff page (other apps need them); each write records
#     server-side whether it came from the staff surface, and the verdict counts only staff-surface writes.
STAFF_SURFACE_HEADER = 'X-JB-Staff-Surface'
STAFF_SURFACE_TTL_S = 8 * 3600
STAFF_COOKIE = '__Host-jb_staff'
SURFACE_PACK = 'risk-transfer'
_SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS')
_STAFF_PAGE_PREFIX = API + '/crt/staff/'
_STAFF_OPEN_PATHS = (_STAFF_PAGE_PREFIX + 'signin', _STAFF_PAGE_PREFIX + 'session', _STAFF_PAGE_PREFIX + 'signout')
_STAFF_STATIC = ('/jb/v1/jb.js',)
_secret_lock = threading.Lock()
_secrets: dict = {}


# The functions below that take `so` also serve a second protected origin (routes/key_page.py): same sign-in,
# same cookie, same page token, each signed for its own origin and worth nothing on the other one. That origin
# passes `_mac`, its own signature with its own secret: it never uses the staff secret or the business store.
# `so` without `_mac` is an error, so that forgetting it cannot bring the staff secret there.

def staff_origin(setting: str = 'BIZ_STAFF_ORIGIN') -> str | None:
    """The configured staff origin ('https://crt-staff-<tenant>.jam-bot.com'), or None (no staff surface)."""
    raw = (os.getenv(setting) or '').strip().rstrip('/')
    if not raw:
        return None
    u = urlparse(raw)
    if u.scheme not in ('https', 'http') or not u.netloc or u.path or u.query:
        logger.error('biz: %s %r is not an origin; that surface is off', setting, raw[:80])
        return None
    return f'{u.scheme}://{u.netloc.lower()}'


def is_staff_host(so: str | None = None) -> bool:
    so = so or staff_origin()
    return bool(so) and (request.host or '').lower() == urlparse(so).netloc


def _surface_secret() -> bytes:
    """One secret per tenant, shared by every worker and kept across restarts: <tenant db dir>/staff-surface.key
    (mode 0600). The agent's container does not mount the db dir. Never per-process random (LOW ruling)."""
    _tenant, db_dir = resolve_location(hosted=_hosted())
    path = Path(db_dir) / 'staff-surface.key'
    key = str(path)
    with _secret_lock:
        got = _secrets.get(key)
        if got:
            return got
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            data = path.read_bytes()
        else:
            data = secrets.token_bytes(32)
            with os.fdopen(fd, 'wb') as fh:
                fh.write(data)
        if len(data) != 32:
            raise SchemaError(503, 'staff_surface_unavailable', 'The staff-surface key is unreadable; staff writes '
                                                                'are off until it is restored')
        _secrets[key] = data
        return data


def _staff_mac(*parts) -> str:
    return hmac.new(_surface_secret(), '|'.join(str(p) for p in parts).encode(), hashlib.sha256).hexdigest()


def _mac_for(so, _mac):
    if so is not None and _mac is None:
        raise TypeError('an origin other than the staff origin signs with its own secret: pass _mac')
    return _mac or _staff_mac


def mint_staff_surface(by: str, sandbox: str | None, so: str | None = None, ttl: int = STAFF_SURFACE_TTL_S,
                       _mac=None) -> str:
    _mac = _mac_for(so, _mac)
    exp = int(time.time()) + ttl
    rnd = secrets.token_hex(12)
    return f'v2.{exp}.{rnd}.{_mac("page", "v2", so or staff_origin(), by, sandbox or "", exp, rnd)}'


def staff_surface_token_ok(token, by, sandbox, so=None, _mac=None) -> bool:
    """Minted for THIS staff user, THIS sandbox and THIS staff origin, and unexpired."""
    _mac = _mac_for(so, _mac)
    try:
        v, exp, rnd, mac = str(token).split('.')
        exp = int(exp)
    except (ValueError, TypeError):
        return False
    if v != 'v2' or not re.fullmatch(r'[0-9a-f]{24}', rnd) or not re.fullmatch(r'[0-9a-f]{64}', mac):
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(mac, _mac('page', 'v2', so or staff_origin(), by, sandbox or '', exp, rnd))


def mint_staff_session(by: str, so: str | None = None, ttl: int = STAFF_SURFACE_TTL_S, _mac=None) -> str:
    _mac = _mac_for(so, _mac)
    exp = int(time.time()) + ttl
    rnd = secrets.token_hex(12)
    who = by.encode().hex()
    return f's2.{exp}.{rnd}.{who}.{_mac("session", "s2", so or staff_origin(), by, exp, rnd)}'


def staff_session_by(cookie, so=None, _mac=None) -> str | None:
    """Who the `__Host-jb_staff` cookie names, if this tenant's secret signed it for THIS origin and unexpired."""
    _mac = _mac_for(so, _mac)
    try:
        v, exp, rnd, who, mac = str(cookie or '').split('.')
        exp = int(exp)
        by = bytes.fromhex(who).decode()
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    if v != 's2' or not re.fullmatch(r'[0-9a-f]{24}', rnd) or not re.fullmatch(r'[0-9a-f]{64}', mac):
        return None
    if exp < time.time():
        return None
    if not hmac.compare_digest(mac, _mac('session', 's2', so or staff_origin(), by, exp, rnd)):
        return None
    return by if by.startswith(('clerk:', 'local:')) else None


def _site_refusal(so=None):
    """A write on the staff origin comes from the staff origin's own page: never another site's, never opaque."""
    site = request.headers.get('Sec-Fetch-Site')
    if site is not None and site != 'same-origin':
        return 'Staff changes come only from the staff origin\'s own pages (Sec-Fetch-Site)'
    origin = request.headers.get('Origin')
    if origin == 'null':
        return 'Staff changes come only from the staff origin\'s own pages (opaque origin)'
    if origin and origin.rstrip('/').lower() != (so or staff_origin()):
        return 'Staff changes come only from the staff origin\'s own pages (Origin)'
    return None


def _surface_guarded(store) -> bool:
    """A write to the risk-transfer pack's own records or actions (crt_*, /crt/...) in a business with that pack
    on. contact / document / company are NOT refused (review H1): their provenance is recorded instead."""
    rel = request.path[len(API):].lstrip('/')
    first = rel.split('/', 1)[0]
    if not (first == 'crt' or first.startswith('crt_')):
        return False
    try:
        return store.pack_enabled(SURFACE_PACK)
    except Exception:
        return True                     # cannot tell: refuse (fail closed)


def platform_page_names() -> set:
    """Page file names a pack ships in the image: the platform serves these, an agent never writes them."""
    from services.biz.schema import PACKS_DIR
    return {p.name for p in Path(PACKS_DIR).glob('*/pages/*.html')}


def _staff_headers(resp, csp):
    resp.headers['Content-Security-Policy'] = csp
    resp.headers['X-Frame-Options'] = 'DENY'
    resp.headers['Cross-Origin-Opener-Policy'] = 'same-origin'
    resp.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
    resp.headers['Referrer-Policy'] = 'no-referrer'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    g.staff_csp = True
    return resp


def staff_surface_page(pages_dir: Path, page: str):
    if not FILE_RE.match(page or '') or not (Path(pages_dir) / page).is_file():
        raise SchemaError(404, 'not_found', 'No such staff page')
    so = staff_origin()
    if not is_staff_host() or not getattr(g, 'biz_staff_session', False):
        # The tenant origin never serves a staff page (it is where agent-written pages run). A person's
        # navigation is sent to the staff origin, where they sign in; nothing is minted here.
        if so and request.method == 'GET':
            q = request.query_string.decode('latin-1')
            return redirect(so + request.path + (('?' + q) if q else ''), code=302)
        raise SchemaError(403, 'staff_origin_unconfigured',
                          'This business has no staff origin (BIZ_STAFF_ORIGIN); staff pages are off')
    if request.headers.get('Sec-Fetch-Mode') != 'navigate' or request.headers.get('Sec-Fetch-Dest') != 'document':
        raise SchemaError(403, 'staff_surface_navigation_only',
                          'Staff pages open only as a top-level page in the browser; they are never fetched, '
                          'framed or embedded by another page')
    token = mint_staff_surface(g.biz_by, g.biz_sandbox)
    nonce = secrets.token_urlsafe(18)
    html = (Path(pages_dir) / page).read_text(encoding='utf-8')
    html = re.sub(r'<script(?=[\s>])', f'<script nonce="{nonce}"', html)
    boot = json.dumps({'token': token, 'sandbox': g.biz_sandbox, 'base': f'{API}/crt/staff/'}).replace('</', '<\\/')
    at = html.find('<script')
    tag = f'<script nonce="{nonce}" id="jb-surface-boot">window.__JB_SURFACE__ = {boot};</script>\n'
    html = html[:at] + tag + html[at:] if at >= 0 else html + tag
    return _staff_headers(Response(html, mimetype='text/html'), (
        "default-src 'none'; "
        f"script-src 'nonce-{nonce}'; "
        "style-src 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"))


def _clerk_fapi() -> str | None:
    from services import auth
    dom = (getattr(auth, '_CLERK_FRONTEND_DOMAIN', '') or '').strip()
    return dom if re.fullmatch(r'[a-z0-9.-]+', dom or '') else None


def _safe_next(raw) -> str:
    raw = str(raw or '')
    path, _, query = raw.partition('?')
    if path.startswith(_STAFF_PAGE_PREFIX) and FILE_RE.match(path[len(_STAFF_PAGE_PREFIX):]) and \
            re.fullmatch(r'[A-Za-z0-9_.=&%-]*', query):
        return raw
    return _STAFF_PAGE_PREFIX + 'cca-crt-book.html'


def staff_signin_page(title='Staff sign-in', ask='Sign in to open the staff pages.', next_url=None, session=None):
    """GET <staff origin>/api/biz/v1/crt/staff/signin?next=<staff page>: Clerk sign-in ON the staff origin, then
    the session token Clerk mints here (azp = the staff origin) is exchanged for the httpOnly staff cookie."""
    nonce = secrets.token_urlsafe(18)
    fapi = _clerk_fapi()
    pk = (os.getenv('CLERK_PUBLISHABLE_KEY') or os.getenv('VITE_CLERK_PUBLISHABLE_KEY', '')).strip()
    boot = json.dumps({'next': next_url or _safe_next(request.args.get('next')), 'pk': pk, 'fapi': fapi, 'ask': ask,
                       'session': session or _STAFF_PAGE_PREFIX + 'session'}).replace('</', '<\\/')
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>body{{font:16px system-ui,sans-serif;margin:0;padding:24px;background:#f8fafc;color:#0f172a}}
main{{max-width:420px;margin:0 auto}}p{{line-height:1.5}}</style></head><body><main>
<h1>{title}</h1><p id="msg">Checking your sign-in&hellip;</p><div id="signin"></div></main>
<script nonce="{nonce}">
(function () {{
  var B = {boot};
  var msg = document.getElementById('msg');
  function say(t) {{ msg.textContent = t; }}
  function exchange(token) {{
    return fetch(B.session, {{method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {{'Content-Type': 'application/json', 'X-JB-Staff-Signin': '1'}},
      body: JSON.stringify({{token: token}})}}).then(function (r) {{
        if (!r.ok) return r.json().then(function (b) {{ throw new Error(b.error || ('sign-in refused (' + r.status + ')')); }});
        location.replace(B.next);
      }});
  }}
  if (!B.pk || !B.fapi) {{
    exchange('').catch(function (e) {{ say(e.message); }});
    return;
  }}
  var s = document.createElement('script');
  s.src = 'https://' + B.fapi + '/npm/@clerk/clerk-js@5/dist/clerk.browser.js';
  s.crossOrigin = 'anonymous';
  s.nonce = '{nonce}';
  s.setAttribute('data-clerk-publishable-key', B.pk);
  s.onload = function () {{
    window.Clerk.load().then(function () {{
      if (!window.Clerk.session) {{
        say(B.ask);
        window.Clerk.mountSignIn(document.getElementById('signin'), {{forceRedirectUrl: location.href}});
        return;
      }}
      return window.Clerk.session.getToken().then(exchange);
    }}).catch(function (e) {{ say('Sign-in failed: ' + e.message); }});
  }};
  s.onerror = function () {{ say('Could not load sign-in.'); }};
  document.head.appendChild(s);
}})();
</script></body></html>"""
    src = f'https://{fapi}' if fapi else ''
    return _staff_headers(Response(page, mimetype='text/html'), (
        "default-src 'none'; "
        f"script-src 'nonce-{nonce}' {src}; "
        f"connect-src 'self' {src}; frame-src " + (f"{src} https://challenges.cloudflare.com; " if src else "'none'; ") +
        f"img-src 'self' data: https://img.clerk.com {src}; style-src 'unsafe-inline'; font-src 'self' data:; "
        f"worker-src 'self' blob:; form-action 'self' {src}; base-uri 'none'; frame-ancestors 'none'"))


def staff_session_exchange(so=None, ttl=STAFF_SURFACE_TTL_S, _mac=None):
    """POST <staff origin>/api/biz/v1/crt/staff/session {token}: a Clerk session JWT minted FOR THE STAFF ORIGIN
    (azp == BIZ_STAFF_ORIGIN) becomes the httpOnly staff cookie. A JWT a canvas page got (azp = the tenant
    origin), a JWT without azp, or any request not from the staff origin's own page is refused (R1)."""
    _mac = _mac_for(so, _mac)
    so = so or staff_origin()
    if not so or not is_staff_host(so):
        return _fail(404, 'not_found', 'Not found')
    why = _site_refusal(so)
    if why or request.headers.get('X-JB-Staff-Signin') != '1':
        return _fail(403, 'staff_signin_refused', why or 'Sign in from the staff sign-in page')
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    if current_app.config.get('CLERK_AUTH_ENABLED'):
        from services import auth
        claims = auth.verify_clerk_claims(str(body.get('token') or '')) if body.get('token') else None
        if not claims or not claims.get('sub'):
            return _fail(401, 'auth_required', 'Sign in again')
        if claims.get('azp') != so:
            logger.warning('biz: staff sign-in refused: azp %r is not the staff origin', str(claims.get('azp'))[:80])
            return _fail(403, 'staff_origin_token_refused',
                         'This session token was not issued to the staff origin (azp); a token from another '
                         'page of this business never signs in to the staff pages (R1)')
        by = f'clerk:{claims["sub"]}'
    elif _hosted():
        return _fail(401, 'auth_required', 'Unauthorized')
    else:
        by = 'local:owner'                    # single-user local install: no Clerk, everything is the owner
    resp = jsonify({'ok': True, 'by': by})
    resp.status_code = 200
    resp.set_cookie(STAFF_COOKIE, mint_staff_session(by, so, ttl, _mac), max_age=ttl, path='/',
                    secure=True, httponly=True, samesite='Strict')
    return resp


def staff_signout():
    if not is_staff_host():
        return _fail(404, 'not_found', 'Not found')
    if _site_refusal():
        return _fail(403, 'staff_signin_refused', _site_refusal())
    return staff_signed_out()


def staff_signed_out():
    resp = jsonify({'ok': True})
    resp.delete_cookie(STAFF_COOKIE, path='/', secure=True, httponly=True, samesite='Strict')
    return resp


def staff_host_gate():
    """App-level before_request (registered first by app.create_app): on the staff origin, serve only the
    staff surface, authenticated only by the staff cookie. Elsewhere: nothing to do."""
    g.staff_host = False
    if not is_staff_host():
        return None
    g.staff_host = True
    path = request.path
    if request.method == 'OPTIONS':                       # no CORS preflight is ever granted here
        return _fail(403, 'not_on_staff_origin', 'Not served on the staff origin')
    if request.headers.get('X-Agent-Key') is not None:
        return _fail(403, 'staff_only', 'The staff origin serves people only; an agent key is never accepted')
    if path in _STAFF_STATIC and request.method in ('GET', 'HEAD'):
        g.staff_host_ok = True
        return None
    if path == _STAFF_PAGE_PREFIX + 'signin' and request.method == 'GET':
        return staff_signin_page()
    if path == _STAFF_PAGE_PREFIX + 'session' and request.method == 'POST':
        return staff_session_exchange()
    if path == _STAFF_PAGE_PREFIX + 'signout' and request.method == 'POST':
        return staff_signout()
    if not path.startswith(API + '/') or path.startswith(API + '/dev/'):
        return _fail(404, 'not_on_staff_origin', 'Only the platform staff pages are served on the staff origin')
    by = staff_session_by(request.cookies.get(STAFF_COOKIE))
    if not by:
        if request.method == 'GET' and path.startswith(_STAFF_PAGE_PREFIX):
            q = request.query_string.decode('latin-1')
            from urllib.parse import quote
            return redirect(_STAFF_PAGE_PREFIX + 'signin?next=' + quote(path + (('?' + q) if q else ''), safe=''),
                            code=302)
        return _fail(401, 'staff_session_required', 'Sign in on the staff pages again')
    g.staff_host_ok = True
    g.biz_staff_by = by
    return None


def staff_host_headers(resp):
    """App-level after_request, run LAST: whatever the staff origin returns is never framed, sniffed, shared
    cross-origin (no CORS grant), cached, or a carrier of COOP / Service-Worker-Allowed / foreign cookies."""
    if not getattr(g, 'staff_host', False):
        return resp
    for h in list(resp.headers.keys()):
        if h.lower().startswith('access-control-') or h.lower() in ('service-worker-allowed',):
            resp.headers.pop(h, None)
    cookies = [c for c in resp.headers.getlist('Set-Cookie') if c.startswith(STAFF_COOKIE + '=')]
    resp.headers.pop('Set-Cookie', None)
    for c in cookies:
        resp.headers.add('Set-Cookie', c)
    if not getattr(g, 'staff_csp', False):
        resp.headers['Content-Security-Policy'] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; " \
                                                  "form-action 'none'"
    resp.headers['X-Frame-Options'] = 'DENY'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Referrer-Policy'] = 'no-referrer'
    resp.headers['Cross-Origin-Opener-Policy'] = 'same-origin'
    resp.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp


@biz_bp.after_request
def _no_store(resp):
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['CDN-Cache-Control'] = 'no-store'
    return resp


@biz_bp.before_request
def _authenticate():
    # Quote capabilities are independent of every ambient login and sandbox header.
    # Resolve the fixed store here, as for the authenticated business endpoints.
    if request.endpoint in ('biz.visitor_quote', 'biz.submit_approval'):
        from routes.biz_quote_approval import limited
        token = request.headers.get('X-Quote-Token', '')
        if limited(token):
            return jsonify(message='Too many attempts. Please try again in a minute.'), 429, {'Retry-After': '60'}
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
            return jsonify(message='Use the private link supplied by the business.'), 403
        try:
            g.biz_store = get_store()
        except SchemaError:
            return jsonify(message='Quote service unavailable.'), 503
        return None
    if not request.path.startswith(API + '/') and request.path != API:
        return None
    ext_limit = None
    # The tenant is fixed by the container. A request that tries to name one is refused outright.
    if 'tenant' in request.args or request.headers.get('X-Tenant') or request.headers.get('X-Jambot-Tenant'):
        if request.path == API + '/brand-kit':
            _brand_kit.record_brand_kit_usage(
                tenant=_brand_kit.resolve_server_tenant(),
                caller='rejected_tenant_param',
                outcome='denied',
                rc=400,
                dur_ms=0,
                uploads_dir=current_app.config.get('BRAND_KIT_UPLOADS_DIR'),
                usage_log_path=current_app.config.get('BRAND_KIT_USAGE_LOG'),
            )
        else:
            # Generic API-segment metering strictly for extension-registered /api/biz/v1/<seg>
            # namespaces or explicit <SEG>_USAGE_LOG / <SEG>_UPLOADS_DIR config overrides.
            _rest = request.path[len(API) + 1:].split('/', 1)[0]
            _seg = re.sub(r'[^a-z0-9_]', '', _rest.lower().replace('-', '_'))
            if _seg:
                _u_log = current_app.config.get(f'{_seg.upper()}_USAGE_LOG')
                _u_dir = current_app.config.get(f'{_seg.upper()}_UPLOADS_DIR')
                from services import extensions as _extensions
                if _u_log or _u_dir or _extensions.is_ext_biz_namespace(_seg, current_app):
                    from services.biz import metering as _metering
                    _metering.record_api_usage(
                        api=_seg,
                        tool=f'{request.method} {request.path}',
                        tenant=_brand_kit.resolve_server_tenant(),
                        caller='rejected_tenant_param',
                        outcome='denied',
                        rc=400,
                        dur_ms=0,
                        uploads_dir=_u_dir or current_app.config.get('BRAND_KIT_UPLOADS_DIR'),
                        usage_log_path=_u_log or current_app.config.get('BRAND_KIT_USAGE_LOG'),
                    )
        return _fail(400, 'tenant_param_refused',
                     'The business backend serves only this container\'s tenant; it never takes a tenant parameter')
    is_upload = request.method == 'POST' and request.path == API + '/files'
    if is_upload:
        cap = FILE_MAX_BYTES + 64 * 1024
    else:
        from services import extensions as _extensions
        ext_limit = _extensions.match_body_limit(request.method, request.path)
        if ext_limit is not None:
            if request.content_length and request.content_length > ext_limit.max_bytes:
                return _fail(413, 'body_too_large', f'Request body is larger than {ext_limit.label}')
            cap = ext_limit.max_bytes
        else:
            cap = MAX_BODY_BYTES
    if request.content_length and request.content_length > cap:
        return _fail(413, 'body_too_large', 'Request body is larger than '
                     + ('the file store limit' if is_upload else '1 MB'))

    presented = request.headers.get('X-Agent-Key')
    expected = os.getenv('AGENT_API_KEY', '').strip()
    asked_sandbox = (request.headers.get('X-Biz-Sandbox') or '').strip() or None
    if asked_sandbox is None and request.method == 'GET' and request.path.startswith(API + '/crt/staff/'):
        asked_sandbox = (request.args.get('sandbox') or '').strip() or None   # a navigation sends no headers
    sandboxes = _sandbox.configured()
    g.biz_sandbox = None
    if presented is not None:
        sbx = _sandbox.for_key(presented)
        if expected and hmac.compare_digest(presented.encode(), expected.encode()):
            g.biz_role = 'agent'
            if asked_sandbox:
                return _fail(400, 'tenant_param_refused',
                             'This agent key serves its own business only; it never takes a sandbox')
        elif sbx:
            g.biz_role = 'agent'
            g.biz_sandbox = sbx
            if asked_sandbox and asked_sandbox != sbx:
                logger.warning('biz: sandbox key for %s asked for sandbox %s (refused)', sbx, asked_sandbox[:40])
                return _fail(403, 'sandbox_refused', 'This key belongs to one sandbox and cannot reach another')
        else:
            logger.warning('biz: wrong X-Agent-Key refused (path=%s)', request.path)
            return _fail(403, 'agent_key_invalid', 'This agent key is not valid for this business')
    elif getattr(g, 'biz_staff_by', None) and getattr(g, 'staff_host', False):
        g.biz_role = 'owner'          # the staff origin: authenticated only by its own httpOnly cookie (R1)
        g.biz_by = g.biz_staff_by
        g.biz_session = 'staff'       # a staff session is a person, never the business owner (PR #668 B2)
    elif getattr(g, 'staff_host', False):
        return _fail(401, 'staff_session_required', 'Sign in on the staff pages again')
    elif current_app.config.get('CLERK_AUTH_ENABLED'):
        uid = getattr(g, 'clerk_user_id', None)
        if not uid:
            from services import auth
            token = auth.get_token_from_request()
            uid = auth.verify_clerk_token(token) if token else None
            if not uid and token and auth.token_failure_reason(token) == auth.TOKEN_NOT_ALLOWED:
                # a real session of another business's user: forbidden here, not "sign in" (app.py does the same)
                return _fail(403, 'not_this_business',
                             'This session belongs to someone who is not a user of this business')
        if not uid:
            return _fail(401, 'auth_required', 'Unauthorized')
        g.biz_role = 'owner'
        g.biz_by = f'clerk:{uid}'
        g.biz_session = 'clerk'
        from services import auth as _auth
        # The platform operator's session may READ any business's feed; it never acts on a card
        # (routes/biz_feed.py: 403 admin_read_only, and each read is recorded as feed_admin_read).
        g.biz_admin = _auth.is_platform_admin(uid)
    else:
        if os.getenv('CANVAS_REQUIRE_AUTH', '').strip().lower() == 'true':
            return _fail(401, 'auth_required', 'Unauthorized')
        g.biz_role = 'owner'          # single-user local install (no Clerk configured)
        g.biz_by = 'local:owner'
        g.biz_session = 'local'

    if getattr(g, 'biz_admin', False) and request.method not in ('GET', 'HEAD', 'OPTIONS') \
            and '/feed' in request.path:
        # includes the generic /feed_state collection routes: an admin never writes a client's feed state
        return _fail(403, 'admin_read_only', 'An admin session may read a business feed, never act on it')

    if g.biz_role == 'owner' and asked_sandbox:
        # The dev server's own owner may open a sandbox to look at it (jb.js sends this header
        # on /pages/sandbox/<name>/ pages). Anywhere sandboxes are off, naming one is refused
        # exactly like naming a tenant.
        if asked_sandbox not in sandboxes:
            return _fail(400, 'tenant_param_refused',
                         'The business backend serves only this container\'s business; it never takes a sandbox')
        g.biz_sandbox = asked_sandbox

    try:
        store = get_store(g.biz_sandbox)
    except SchemaError as exc:
        return jsonify(exc.to_dict()), exc.status
    if g.biz_role == 'agent':
        g.biz_by = f'agent:{store.tenant}'
    g.biz_store = store
    g.biz_surface = False
    g.biz_staff_session = False
    if g.biz_role == 'owner':
        token = request.headers.get(STAFF_SURFACE_HEADER)
        on_staff = bool(getattr(g, 'staff_host', False) and getattr(g, 'biz_staff_by', None))
        if not on_staff:
            if token is not None:
                logger.warning('biz: staff-surface token presented off the staff origin (path=%s)', request.path)
                return _fail(403, 'staff_surface_invalid', 'Staff-page tokens are honoured only on the staff '
                                                           'origin (R1)')
        else:
            g.biz_staff_session = True
            why = _site_refusal() if request.method not in _SAFE_METHODS else None
            if token is not None and not staff_surface_token_ok(token, g.biz_by, g.biz_sandbox):
                why = 'This staff-page token is not valid for this session; reload the staff page'
            if why:
                logger.warning('biz: staff-surface write refused (path=%s): %s', request.path, why)
                return _fail(403, 'staff_surface_invalid', why)
            if request.method in _SAFE_METHODS or token is not None:
                g.biz_surface = True
            else:
                return _fail(403, 'staff_surface_required', 'A staff change carries its page token; reload the '
                                                            'staff page')
        if request.method not in _SAFE_METHODS and not g.biz_surface and _surface_guarded(store):
            return _fail(403, 'staff_surface_required',
                         'This business runs the risk-transfer pack: staff change its records only on the staff '
                         f'origin ({staff_origin() or "BIZ_STAFF_ORIGIN unset"}), never from a canvas page (R1)')
    store.maybe_daily_backup()
    if is_upload:
        if 'tenant' in request.form:
            return _fail(400, 'tenant_param_refused',
                         'The business backend serves only this container\'s tenant; never send a tenant')
    elif request.method in ('POST', 'PATCH', 'PUT'):
        if ext_limit is not None and ext_limit.raw_body:
            # Extension-declared raw/chunk upload; query/header tenant checks already ran above.
            return None
        body = request.get_json(silent=True)
        if request.content_length and body is None:
            return _fail(400, 'bad_json', 'Body must be JSON')
        if isinstance(body, dict) and 'tenant' in body:
            return _fail(400, 'tenant_param_refused',
                         'The business backend serves only this container\'s tenant; never send a tenant')
    return None


def _body() -> dict:
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _agent() -> bool:
    return g.biz_role == 'agent'


def _w() -> dict:
    return {'by': g.biz_by, 'agent': _agent()}


def _ws() -> dict:
    """_w() plus whether this record write came from the platform staff surface (stamped per field)."""
    return {**_w(), 'surface': bool(getattr(g, 'biz_surface', False))}


# ── health + schema + library ───────────────────────────────────────────────
@biz_bp.get(f'{API}/health')
def health():
    out = g.biz_store.health()
    with g.biz_store._read() as conn:
        out['zone'] = _rules.zone_report(conn, request.headers.get('X-Time-Zone'))
    if g.biz_sandbox:
        out['sandbox'] = g.biz_sandbox
    return jsonify(out)


@biz_bp.get(f'{API}/hub/summary')
def hub_summary():
    """The JamBot Hub's one-call overview: per section counts, last activity and a verdict.

    Tenant = this store's (env + meta.tenant); a dev sandbox key gets its sandbox, and its
    read-through sections say they are not shown. Contract: services/biz/hub.py docstring.
    """
    return jsonify(_hub.summary(g.biz_store, sandbox=g.biz_sandbox,
                                viewer_zone=request.headers.get('X-Time-Zone')))


@biz_bp.get(f'{API}/hub/home')
def hub_home():
    """Company-only projection. The separate SDK summary keeps its read-through contract."""
    data = _hub.summary(g.biz_store, sandbox=g.biz_sandbox, company_only=True,
                        viewer_zone=request.headers.get('X-Time-Zone'))
    if g.biz_role != 'owner' or getattr(g, 'biz_admin', False):
        data['sections']['course'].pop('next', None)
    return jsonify(data)


@biz_bp.get(f'{API}/money/balances')
def money_balances():
    """What is still owed on each invoice (services/biz/rules.py): the one rule every page reads."""
    return jsonify(_rules.balances_answer(g.biz_store, viewer_zone=request.headers.get('X-Time-Zone')))


@biz_bp.get(f'{API}/spam/checklist')
def spam_checklist():
    """Per-business, tenant-scoped spam-reduction checklist status (read-only, host 444).

    Tenant comes strictly from g.biz_store.tenant (server-side JAMBOT_TENANT; any tenant
    query/header param is already refused 400 by _authenticate). Reads ONLY this tenant's
    Anchored db/feed-inbound/spam-checklist.json slice.
    """
    status, payload, err = _spam_checklist.read_spam_checklist(g.biz_store)
    if status == 'missing':
        return _fail(404, 'spam_checklist_not_ready', err or 'Spam checklist not published yet')
    if status == 'refused':
        return _fail(403, 'spam_checklist_refused', err or 'Spam checklist refused')
    return jsonify(payload)


@biz_bp.get(f'{API}/spam/calls')
def spam_calls():
    """Per-business spam-CALL counts + newest calls flagged spam (read-only).

    Tenant comes strictly from g.biz_store.tenant; reads ONLY this tenant's Anchored
    db/feed-inbound/spam-calls.json slice (callers already reduced to the last 4 digits). 404 = this business has
    no call records at all (honest empty state in the hub).
    """
    status, payload, err = _spam_calls.read_spam_calls(g.biz_store)
    if status == 'missing':
        return _fail(404, 'spam_calls_not_ready', err or 'No call records published')
    if status == 'refused':
        return _fail(403, 'spam_calls_refused', err or 'Spam calls refused')
    return jsonify(payload)


def _has_tenant_param() -> bool:
    if any(k.lower() == 'tenant' for k in request.args.keys()):
        return True
    if request.form and any(k.lower() == 'tenant' for k in request.form.keys()):
        return True
    if request.data:
        body_json = request.get_json(silent=True)
        if isinstance(body_json, dict) and any(str(k).lower() == 'tenant' for k in body_json.keys()):
            return True
    return False


@biz_bp.get(f'{API}/ask/history')
def ask_history():
    """Read-only tenant-scoped Ask history (transcripts + hub_ask tasks, redacted & capped; Batch 2)."""
    if _has_tenant_param():
        return _fail(400, 'tenant_param_refused',
                     'The business backend serves only this container\'s tenant; it never takes a tenant parameter')
    try:
        limit = int(request.args.get('limit', _ask_history.DEFAULT_LIMIT))
    except ValueError:
        raise SchemaError(422, 'bad_request', 'limit must be an integer')
    from services.paths import TRANSCRIPTS_DIR as _DEFAULT_TX_DIR
    tx_dir = str(current_app.config.get('ASK_HISTORY_TRANSCRIPTS_DIR') or _DEFAULT_TX_DIR)
    return jsonify(_ask_history.build_ask_history(g.biz_store, tx_dir, limit=limit))


@biz_bp.get(f'{API}/support/tickets')
def support_tickets():
    """Read-only per-tenant support tickets slice (Batch 2, host 223).

    Reads ONLY this tenant's Anchored db/feed-inbound/support-tickets.json slice.
    Refuses caller tenant parameters, symlinks, and any cross-tenant slice.
    """
    if _has_tenant_param():
        return _fail(400, 'tenant_param_refused',
                     'The business backend serves only this container\'s tenant; it never takes a tenant parameter')
    status, payload, err = _support_tickets.read_support_tickets(g.biz_store)
    if status == 'missing':
        return _fail(404, 'support_tickets_not_ready', err or 'Support tickets not published yet')
    if status == 'refused':
        return _fail(403, 'support_tickets_refused', err or 'Support tickets slice refused')
    return jsonify(payload)


@biz_bp.get(f'{API}/autonomy')
def autonomy_status():
    """Read-only per-tenant autonomy & approval policy (soc_settings + ads_config + hard stops; Batch 2)."""
    if _has_tenant_param():
        return _fail(400, 'tenant_param_refused',
                     'The business backend serves only this container\'s tenant; it never takes a tenant parameter')
    return jsonify(_autonomy.build_autonomy_status(g.biz_store))


@biz_bp.get(f'{API}/brand/vision')
def brand_vision():
    """Read-only JamBot internal brand/vision/journey view (Step 1, host 494, test-dev only).

    Tenant comes strictly from g.biz_store.tenant (server-side JAMBOT_TENANT; any caller
    tenant query/header/form/JSON param is refused with 400). Reads ONLY this container's
    Anchored db/feed-inbound/brand-vision-internal.json slice and returns 403 unless BOTH
    store.tenant == 'test-dev' AND raw['tenant'] == 'test-dev'.
    """
    has_tenant_param = any(k.lower() == 'tenant' for k in request.args.keys())
    if not has_tenant_param and request.form:
        has_tenant_param = any(k.lower() == 'tenant' for k in request.form.keys())
    if not has_tenant_param and request.data:
        body_json = request.get_json(silent=True)
        if isinstance(body_json, dict):
            has_tenant_param = any(str(k).lower() == 'tenant' for k in body_json.keys())
    if has_tenant_param:
        return _fail(400, 'tenant_param_refused',
                     'The business backend serves only this container\'s tenant; it never takes a tenant parameter')

    status, payload, err = _brand_vision.read_internal_brand_vision(g.biz_store)
    if status == 'not_enabled':
        return _fail(403, 'brand_vision_not_enabled', err or 'Brand vision is not enabled for this business')
    if status == 'refused':
        return _fail(403, 'brand_vision_refused', err or 'Brand vision slice refused')
    if status == 'missing':
        return _fail(404, 'brand_vision_not_ready', err or 'Brand vision snapshot not exported yet')
    return jsonify(payload), 200


@biz_bp.get(f'{API}/brand-kit')
def brand_kit():
    """Read-only per-tenant Brand Kit from this container's uploads/ root.

    Tenant comes ONLY from server-side JAMBOT_TENANT; any tenant parameter in query,
    headers, form, or JSON body is refused with 400. All classification (logos,
    colors/palette, docs, other, completeness, empty state) runs server-side.
    Metered per tenant to .api-usage.jsonl (api-menu-catalog.md contract).
    """
    t0 = time.monotonic()
    uploads_dir = current_app.config.get('BRAND_KIT_UPLOADS_DIR')
    usage_log = current_app.config.get('BRAND_KIT_USAGE_LOG')
    caller = getattr(g, 'biz_role', None) or 'unknown'
    tenant = _brand_kit.resolve_server_tenant()

    # Defense in depth: also reject case-insensitive tenant in query/form/JSON body.
    has_tenant_param = any(k.lower() == 'tenant' for k in request.args.keys())
    if not has_tenant_param and request.form:
        has_tenant_param = any(k.lower() == 'tenant' for k in request.form.keys())
    if not has_tenant_param and request.data:
        body_json = request.get_json(silent=True)
        if isinstance(body_json, dict):
            has_tenant_param = any(str(k).lower() == 'tenant' for k in body_json.keys())
    if has_tenant_param:
        dur_ms = int((time.monotonic() - t0) * 1000)
        _brand_kit.record_brand_kit_usage(
            tenant=tenant, caller=caller, outcome='denied', rc=400, dur_ms=dur_ms,
            uploads_dir=uploads_dir, usage_log_path=usage_log,
        )
        return _fail(400, 'tenant_param_refused',
                     'The business backend serves only this container\'s tenant; it never takes a tenant parameter')

    if not tenant:
        dur_ms = int((time.monotonic() - t0) * 1000)
        _brand_kit.record_brand_kit_usage(
            tenant=None, caller=caller, outcome='error', rc=503, dur_ms=dur_ms,
            uploads_dir=uploads_dir, usage_log_path=usage_log,
        )
        return _fail(503, 'tenant_unconfigured',
                     'Server-side JAMBOT_TENANT is not configured for this container')

    payload = _brand_kit.build_brand_kit(
        tenant, uploads_dir=uploads_dir, store=getattr(g, 'biz_store', None)
    )
    dur_ms = int((time.monotonic() - t0) * 1000)
    _brand_kit.record_brand_kit_usage(
        tenant=tenant, caller=caller, outcome='ok', rc=200, dur_ms=dur_ms,
        uploads_dir=uploads_dir, usage_log_path=usage_log,
    )
    return jsonify(payload), 200


@biz_bp.get(f'{API}/schema')
def schema_all():
    reg = g.biz_store.registry
    return jsonify({'collections': reg.public(), 'library_version': reg.library.get('library_version')})


@biz_bp.get(f'{API}/schema/proposals')
def schema_proposals():
    return jsonify({'proposals': g.biz_store.proposals()})


@biz_bp.get(f'{API}/schema/<collection>')
def schema_one(collection):
    return jsonify(g.biz_store.registry.public(collection))


@biz_bp.post(f'{API}/schema/custom')
def schema_custom():
    body = _body()
    spec, proposals = g.biz_store.add_custom_schema(
        {k: v for k, v in body.items() if k != 'source'}, source=body.get('source'), **_w())
    return jsonify({'collection': spec, 'proposals': proposals}), 200


@biz_bp.post(f'{API}/schema/adopt')
def schema_adopt():
    body = _body()
    spec = g.biz_store.adopt_library_field(body.get('collection'), body.get('key'),
                                           source=body.get('source'), **_w())
    return jsonify({'collection': spec})


@biz_bp.get(f'{API}/fields/library')
def fields_library():
    lib = g.biz_store.registry.library
    trade = request.args.get('trade')
    fields = {k: v for k, v in lib['fields'].items() if not trade or v.get('trade') == trade}
    return jsonify({'library_version': lib.get('library_version'), 'sources': lib.get('sources'),
                    'fields': fields})


# ── change feed, counters, export ──────────────────────────────────────────
@biz_bp.get(f'{API}/events')
def events():
    return jsonify(g.biz_store.events(request.args.get('since', 0), request.args.get('limit', 200)))


@biz_bp.post(f'{API}/counters/<name>/next')
def counter_next(name):
    body = _body()
    return jsonify(g.biz_store.counter_next(name, prefix=body.get('prefix', ''), pad=body.get('pad', 0),
                                            by=g.biz_by))


@biz_bp.get(f'{API}/export')
def export():
    if _agent():
        return _fail(403, 'owner_only', 'Export is for the business owner only')
    return jsonify(g.biz_store.export())


@biz_bp.post(f'{API}/import')
def import_sources():
    """Migration importer (services/biz/importer.py). Owner only. A dry run unless ?dry_run=0.

    Body: {"sources": {"<path relative to the tenant root>": <parsed JSON>, ...}}. The tenant is this
    container's (env), never the request's; the body cannot name one (the gate refuses a "tenant" key).
    Legacy canvas stores (openvoiceui/canvas-pages/_data/<store>.json) go in with ONE mapping document
    (openclaw/workspace/.../import-mapping.json, services/biz/importer_canvas.py); a mapping that does not
    fit this business's schema is refused whole (409 mapping_invalid + "problems").
    """
    from services.biz import importer as _importer
    if _agent():
        return _fail(403, 'owner_only', 'Importing is for the business owner only')
    sources = _body().get('sources')
    if not isinstance(sources, dict) or not sources:
        return _fail(422, 'no_sources', '"sources" must be an object of {source path: data}')
    dry = request.args.get('dry_run', '1') != '0'
    try:
        rep = _importer.run(g.biz_store, sources, dry_run=dry, run_by=g.biz_by)
    except _importer.ImportRefused as exc:
        return _fail(409, exc.code, exc.message, **(exc.detail or {}))
    return jsonify(rep)


@biz_bp.post(f'{API}/import/spreadsheet', defaults={'apply': False})
@biz_bp.post(f'{API}/import/spreadsheet/apply', defaults={'apply': True})
def import_spreadsheet(apply):
    """Header proposal or dry run by default. Only the separate apply route writes."""
    from services.biz import importer, verified_owner
    if g.biz_sandbox or _site_refusal(request.host_url.rstrip('/').lower()):
        return _fail(403, 'import_refused', 'Use this business’s own origin and credentials')
    if not _agent():
        if (g.biz_session != 'clerk' or g.biz_staff_session or getattr(g, 'biz_admin', False)
                or verified_owner.verify_login_proof(g.biz_by, session=g.biz_session)[0] != 'yes'):
            return _fail(403, 'owner_only', 'Sign in as the verified business owner or use its agent key')
    try:
        return jsonify(importer.run_spreadsheet(g.biz_store, _body(), dry_run=not apply,
                                                run_by=g.biz_by, agent=_agent()))
    except importer.ImportRefused as exc:
        return _fail(422, exc.code, exc.message, **(exc.detail or {}))


# ── backend-private file store (design amendment 2026-11-17) ──────────────
@biz_bp.get(f'{API}/files')
def files_list():
    """Read-only tenant-scoped listing of stored files in this tenant's biz store (Batch 2B #12)."""
    try:
        limit = int(request.args.get('limit', 200))
        offset = int(request.args.get('offset', 0))
    except ValueError:
        raise SchemaError(422, 'bad_request', 'limit and offset must be integers')
    return jsonify(g.biz_store.list_files(limit=limit, offset=offset))


@biz_bp.get(f'{API}/media/uploads')
def media_uploads_list():
    """Read-only tenant-scoped listing of non-secret regular files in this tenant's uploads/ dir (Batch 2B #19)."""
    from datetime import datetime, timezone
    from pathlib import Path
    from urllib.parse import quote
    from services.biz import brand_kit as _bk

    uploads_root = current_app.config.get('BRAND_KIT_UPLOADS_DIR') or os.path.join(
        current_app.root_path, 'runtime', 'uploads'
    )
    root_path = Path(uploads_root)
    if not root_path.is_dir():
        return jsonify({'items': [], 'total': 0, 'empty': True,
                        'counts': {'image': 0, 'audio': 0, 'video': 0, 'doc': 0, 'other': 0}})

    root_real = os.path.realpath(str(root_path))
    img_exts = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.avif'}
    aud_exts = {'.mp3', '.wav', '.m4a', '.ogg', '.flac', '.aac'}
    vid_exts = {'.mp4', '.mov', '.webm', '.m4v'}
    doc_exts = {'.pdf', '.doc', '.docx', '.xls', '.xlsx', '.csv', '.txt', '.md', '.ppt', '.pptx'}

    items = []
    counts = {'image': 0, 'audio': 0, 'video': 0, 'doc': 0, 'other': 0}
    for dirpath, dirnames, filenames in os.walk(root_real, followlinks=False):
        rel_dir = os.path.relpath(dirpath, root_real)
        depth = 0 if rel_dir == '.' else len(Path(rel_dir).parts)
        if depth >= _bk.MAX_WALK_DEPTH:
            dirnames[:] = []
        else:
            dirnames[:] = [
                d for d in sorted(dirnames)
                if not d.startswith('.') and not os.path.islink(os.path.join(dirpath, d))
            ]
        for fn in sorted(filenames):
            if fn.startswith('.'):
                continue
            low = fn.lower()
            if low in _bk._BLOCKED_FILENAMES or _bk._SECRET_NAME_RE.search(low):
                continue
            full = os.path.join(dirpath, fn)
            if os.path.islink(full):
                continue
            ok, real = _bk._is_within_root(root_real, full)
            if not ok or not os.path.isfile(real):
                continue
            try:
                st = os.stat(real)
            except OSError:
                continue
            ext = os.path.splitext(low)[1]
            if ext in img_exts:
                kind = 'image'
            elif ext in aud_exts:
                kind = 'audio'
            elif ext in vid_exts:
                kind = 'video'
            elif ext in doc_exts:
                kind = 'doc'
            else:
                kind = 'other'
            rel_posix = Path(os.path.relpath(real, root_real)).as_posix()
            items.append({
                'name': fn,
                'rel_path': rel_posix,
                'url': '/uploads/' + '/'.join(quote(seg) for seg in rel_posix.split('/')),
                'kind': kind,
                'ext': ext.lstrip('.'),
                'size': int(st.st_size),
                'modified_at': datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            })
            counts[kind] += 1
            if len(items) >= _bk.MAX_FILES_SCANNED:
                break
        if len(items) >= _bk.MAX_FILES_SCANNED:
            break

    items.sort(key=lambda x: x['modified_at'], reverse=True)
    return jsonify({
        'items': items[:200],
        'total': len(items),
        'empty': len(items) == 0,
        'counts': counts,
    })


@biz_bp.post(f'{API}/files')
def file_upload():
    up = request.files.get('file')
    if up is None:
        raise SchemaError(422, 'file_empty', 'Send the file as multipart form field "file"')
    raw_source = request.form.get('source')
    source = None
    if raw_source:
        try:
            source = json.loads(raw_source)
        except ValueError:
            raise SchemaError(422, 'bad_source', '"source" must be JSON text')
    blob = up.read(FILE_MAX_BYTES + 1)
    meta = g.biz_store.put_file(blob, name=request.form.get('name') or up.filename, source=source, **_w())
    return jsonify(meta), 200 if meta['existed'] else 201


def _owner_file(fid):
    if _agent():
        raise SchemaError(403, 'owner_only', 'Stored files are opened by a person\'s session only')
    if not FILE_ID_RE.match(fid or ''):
        raise SchemaError(404, 'not_found', 'No such file')


@biz_bp.get(f'{API}/files/<fid>')
def file_get(fid):
    _owner_file(fid)
    meta, path = g.biz_store.file_open(fid)
    ext = {'application/pdf': '.pdf', 'image/png': '.png', 'image/jpeg': '.jpg'}.get(meta['content_type'], '')
    resp = send_file(path, mimetype=meta['content_type'], as_attachment=True,
                     download_name=fid[:16] + ext, max_age=0, conditional=False, etag=False)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return resp


@biz_bp.get(f'{API}/files/<fid>/meta')
def file_get_meta(fid):
    if not FILE_ID_RE.match(fid or ''):
        raise SchemaError(404, 'not_found', 'No such file')
    return jsonify(g.biz_store.file_meta(fid))


# ── packs (design section 6; contract in services/biz/packs/__init__.py) ──────
@biz_bp.get(f'{API}/packs')
def packs_list():
    reg = g.biz_store.registry
    return jsonify({'enabled': list(reg.enabled_packs), 'routes_loaded': list(PACK_ROUTES), 'available': [
        {'name': p['name'], 'prefix': p['prefix'], 'version': p['version'], 'label': p['label'],
         'description': p['description'], 'collections': sorted(p['collections']),
         'extends': sorted(p['extends'])} for p in reg.available_packs.values()]})


@biz_bp.post(f'{API}/packs/<name>/enable')
def packs_enable(name):
    return jsonify(g.biz_store.enable_pack(name, source=_body().get('source'), **_w()))


_OWNER_ID_RE = re.compile(r'^user_[A-Za-z0-9_]{3,80}\Z')


class PackContext:
    """What a pack's routes may use (and nothing else): the caller's store, role and body."""
    api = API
    SchemaError = SchemaError

    @staticmethod
    def store():
        return g.biz_store

    @staticmethod
    def is_agent() -> bool:
        return _agent()

    @staticmethod
    def by() -> str:
        return g.biz_by

    @staticmethod
    def body() -> dict:
        return _body()

    @staticmethod
    def is_platform_admin() -> bool:
        """The platform operator's session (read-only on a client's decisions: it never approves for the owner).
        Detected on the Clerk branch (g.biz_admin) AND on the staff origin, where g.biz_admin is never set: the
        platform admin signed in on the staff pages is still the platform admin (PR #668 B2)."""
        if _agent():
            return False
        if getattr(g, 'biz_admin', False):
            return True
        kind, uid = PackContext.person_session()
        if kind == 'staff' and uid:
            from services import auth as _auth
            return bool(_auth.is_platform_admin(uid))
        return False

    @staticmethod
    def person_session() -> tuple:
        """(kind, clerk user id) of the person calling: kind is 'clerk' (a Clerk sign-in on this business's own
        origin), 'staff' (the staff origin's cookie), 'local' (no Clerk configured) or None (an agent key). The id is
        the Clerk user id when the session names one, else None."""
        if _agent():
            return None, None
        kind = getattr(g, 'biz_session', None)
        by = getattr(g, 'biz_by', '') or ''
        uid = by[len('clerk:'):] if by.startswith('clerk:') else None
        return kind, (uid or None)

    @staticmethod
    def owner_user_id() -> str | None:
        """The ONE Clerk user id that is this business's owner: BIZ_OWNER_USER_ID in the container env (host-owned
        compose .env; its source is registry.json clerk_user_id). Read per call. None when unset or not a Clerk id:
        whatever needs the owner then refuses (fail closed). Never inferred from ALLOWED_USER_IDS / ADMIN_USER_IDS:
        those hold office helpers, sub-host operators and the platform admin too (PR #668 B1)."""
        raw = (os.getenv('BIZ_OWNER_USER_ID') or '').strip()
        if not raw:
            return None
        if not _OWNER_ID_RE.match(raw):
            logger.error('biz: BIZ_OWNER_USER_ID is not a Clerk user id; owner-only actions are refused')
            return None
        return raw

    @staticmethod
    def require_pack(name):
        if not g.biz_store.pack_enabled(name):
            raise SchemaError(404, 'pack_not_enabled', f'The {name} pack is not turned on for this business')

    @staticmethod
    def require_person(what='do this'):
        if _agent():
            raise SchemaError(403, 'staff_only', f'Only a person (staff session) may {what}; an agent key cannot')

    @staticmethod
    def surface() -> bool:
        """This request came from the platform staff surface (staff origin, cookie + page token)."""
        return bool(getattr(g, 'biz_surface', False)) and not _agent()

    @staticmethod
    def require_staff_surface():
        if _agent() or not getattr(g, 'biz_surface', False):
            raise SchemaError(403, 'staff_surface_required', 'Only the platform staff pages make this change '
                                                             '(host ruling H4)')

    @staticmethod
    def staff_surface_page(pages_dir, page):
        return staff_surface_page(pages_dir, page)

    @staticmethod
    def core_names():
        from services.biz.schema import CORE_DIR, _load_json_dir
        return _load_json_dir(CORE_DIR).keys()


# ── company system: page registry + shell model ───────────────────────────
@biz_bp.get(f'{API}/registry/pages')
def registry_list():
    pages = g.biz_store.pages_list(archived=request.args.get('archived') == '1')
    for p in pages:
        p['exists'] = _page_is_file(g.biz_sandbox, p['file'])
    return jsonify({'pages': pages, 'count': len(pages)})


@biz_bp.post(f'{API}/registry/pages')
def registry_register():
    body = _body()
    page = g.biz_store.page_register({k: v for k, v in body.items() if k != 'source'},
                                     source=body.get('source'), pages_dir=_pages_dir(g.biz_sandbox), **_w())
    page['url'] = _page_url(page['file'])
    return jsonify(page), 201


@biz_bp.get(f'{API}/registry/pages/<pid>')
def registry_get(pid):
    page = g.biz_store.page_get(pid)
    page['exists'] = _page_is_file(g.biz_sandbox, page['file'])
    return jsonify(page)


@biz_bp.patch(f'{API}/registry/pages/<pid>')
def registry_patch(pid):
    body = _body()
    return jsonify(g.biz_store.page_update(pid, {k: v for k, v in body.items() if k != 'source'},
                                           expected_version=_if_match(), source=body.get('source'), **_w()))


@biz_bp.post(f'{API}/registry/pages/<pid>/archive')
def registry_archive(pid):
    return jsonify(g.biz_store.page_set_archived(pid, True, source=_body().get('source'), **_w()))


@biz_bp.post(f'{API}/registry/pages/<pid>/unarchive')
def registry_unarchive(pid):
    return jsonify(g.biz_store.page_set_archived(pid, False, source=_body().get('source'), **_w()))


# ── unified tools & canvas pages catalog + owner-only safe mutations ────────
def _require_tools_owner():
    if _agent() or g.biz_role != 'owner':
        return _fail(
            403,
            'owner_only',
            'Only the signed-in business owner may change tool visibility, stars, or archive tools; '
            'an agent key cannot',
        )
    if getattr(g, 'biz_sandbox', None):
        return _fail(400, 'sandbox_refused', 'Tool catalog mutations are not allowed in a dev sandbox')
    return None


@biz_bp.get(f'{API}/tools/catalog')
def tools_catalog():
    """Live per-tenant Tools & Canvas Pages catalog (manifest + app_pages + live disk scan)."""
    import routes.canvas as canvas
    payload = _tools_catalog.build_catalog(
        g.biz_store,
        canvas_dir=Path(canvas.CANVAS_PAGES_DIR),
        manifest_path=Path(canvas.CANVAS_MANIFEST_PATH),
        sandbox=g.biz_sandbox,
    )
    return jsonify(payload)


@biz_bp.post(f'{API}/tools/<slug>/visibility')
def tools_set_visibility(slug):
    """Owner-only public/private toggle with lock guard and 30s cooldown (never X-Agent-Key)."""
    refused = _require_tools_owner()
    if refused is not None:
        return refused
    body = _body()
    extra = sorted(set(body) - {'is_public'})
    if extra:
        return _fail(400, 'unknown_fields', 'Only is_public is accepted', keys=extra)
    if 'is_public' not in body:
        return _fail(400, 'missing_field', 'is_public (boolean) is required', field='is_public')
    payload, status, headers = _tools_catalog.set_tool_visibility(
        g.biz_store, slug, body['is_public'], by=g.biz_by
    )
    resp = jsonify(payload)
    for k, v in headers.items():
        resp.headers[k] = v
    return resp, status


@biz_bp.post(f'{API}/tools/<slug>/star')
def tools_set_star(slug):
    """Owner-only star/pin toggle (never X-Agent-Key)."""
    refused = _require_tools_owner()
    if refused is not None:
        return refused
    body = _body()
    extra = sorted(set(body) - {'starred'})
    if extra:
        return _fail(400, 'unknown_fields', 'Only starred is accepted', keys=extra)
    if 'starred' not in body:
        return _fail(400, 'missing_field', 'starred (boolean) is required', field='starred')
    return jsonify(_tools_catalog.set_tool_star(g.biz_store, slug, body['starred'], by=g.biz_by))


@biz_bp.post(f'{API}/tools/<slug>/archive')
def tools_archive(slug):
    """Owner-only non-destructive archive (renames .html to .bak[.N] on disk; no hard delete, no in-app restore route, never X-Agent-Key)."""
    refused = _require_tools_owner()
    if refused is not None:
        return refused
    return jsonify(_tools_catalog.archive_tool(g.biz_store, slug, by=g.biz_by))


def _style_tokens(page_id=None) -> dict:
    """The page's own canvas style, else the tenant's active style (tokens only)."""
    try:
        from services import canvas_styles
        style_id = None
        if page_id and not g.biz_sandbox:
            from routes.canvas import load_canvas_manifest
            style_id = (load_canvas_manifest().get('pages', {}).get(page_id) or {}).get('style')
        style_id = style_id or canvas_styles.get_active_style_id()
        style = canvas_styles.get_style(style_id) if style_id else None
        return dict((style or {}).get('tokens') or {})
    except Exception:
        logger.debug('biz: no style tokens for the shell', exc_info=True)
        return {}


@biz_bp.get(f'{API}/registry/shell')
def registry_shell():
    store = g.biz_store
    page_id = request.args.get('page')
    if page_id is not None and not FILE_RE.match(page_id + '.html'):
        page_id = None
    sandbox = g.biz_sandbox
    brand = store.company_brand()
    model = shell_model(store.pages_list(), company=brand, theme=build_theme(_style_tokens(page_id), brand),
                        page_exists=lambda f: _page_is_file(sandbox, f))
    model['base'] = _page_url('')
    model['page'] = page_id
    if g.biz_sandbox:
        model['sandbox'] = g.biz_sandbox
    return jsonify(model)


@biz_bp.get(f'{API}/registry/resolve')
def registry_resolve():
    """Deep link for a record: /pages/<file>?record=<collection>:<id> on the page that opens it."""
    store = g.biz_store
    collection = request.args.get('collection') or ''
    store.registry.require(collection)
    rid = request.args.get('id')
    if not rid and request.args.get('job_number') and collection == 'job':
        hits = store.list('job', where={'job_number': request.args['job_number']}, limit=2)['records']
        if not hits:
            raise SchemaError(404, 'not_found', 'No job with that number')
        rid = hits[0]['id']
    if not rid:
        raise SchemaError(400, 'bad_query', 'Send id=<record id> (or job_number= for a job)')
    rec = (_leads.get_lead(store, rid, sandbox=g.biz_sandbox) if store.registry.require(collection).get('read_through')
           else store.get(collection, rid))
    page = page_for_record(store.pages_list(), collection)
    if page is None:
        raise SchemaError(404, 'no_page_for_collection',
                          f'No registered page lists "{collection}" in its collections yet', record_id=rec['id'])
    return jsonify({'url': f"{_page_url(page['file'])}?{RECORD_PARAM}={collection}:{rec['id']}",
                    'page_id': page['id'], 'collection': collection, 'record_id': rec['id']})


def _page_url(file_name: str) -> str:
    return '/pages/' + (f'sandbox/{g.biz_sandbox}/' if g.biz_sandbox else '') + file_name


# ── dev sandboxes: page publish (sandbox keys only) ──────────────────────────
def _sandbox_only():
    if not g.biz_sandbox:
        raise SchemaError(404, 'not_a_sandbox',
                          'Dev page publishing exists only for sandbox keys on the dev server. A business\'s own '
                          'agent writes pages the normal way (canvas pages) and registers them here.')
    if g.biz_role != 'agent':
        raise SchemaError(403, 'sandbox_key_required', 'Only the sandbox\'s own key publishes its dev pages')


@biz_bp.get(f'{API}/dev/pages')
def dev_pages_list():
    if not g.biz_sandbox:
        raise SchemaError(404, 'not_a_sandbox', 'This is not a dev sandbox')
    registered = {p['file'] for p in g.biz_store.pages_list()}
    try:                                    # no-follow listing (the agent writes this tree): regular files only
        entries = scandir_beneath(_canvas_dir(), _page_rel(g.biz_sandbox))
    except (OSError, UnsafePath):
        entries = []
    files = sorted(n for n, st in entries if n.endswith('.html') and _stat.S_ISREG(st.st_mode))
    return jsonify({'sandbox': g.biz_sandbox, 'pages': [
        {'file': f, 'url': _page_url(f), 'registered': f in registered} for f in files]})


@biz_bp.put(f'{API}/dev/pages/<file_name>')
def dev_page_put(file_name):
    _sandbox_only()
    check_file(file_name)
    if file_name in platform_page_names():
        raise SchemaError(409, 'platform_page_reserved',
                          'This page name belongs to a platform staff page, served from the image at '
                          f'{API}/crt/staff/<page>; publish your own view under another name (host ruling H4)',
                          file=file_name)
    body = _body()
    page_html = body.get('html')
    if not isinstance(page_html, str) or '<' not in page_html:
        raise SchemaError(422, 'validation_failed', 'html must be the page\'s full HTML text', field='html')
    g.biz_store.check_source(body.get('source'), agent=True)
    # PR #597 class (gate-4 re-check #7, D1): the sandbox's canvas folder is agent-writable, so every open here is
    # no-follow and beneath the canvas-pages mount (services/safe_open.py). A symlink (or anything not a regular file)
    # at the page's name is refused, never followed: the history copy can never carry another file's bytes
    # (staff-surface.key included) into the agent's folder, and the write never lands outside it.
    root = _canvas_dir()
    rel = _page_rel(g.biz_sandbox, file_name)
    try:
        st = lstat_beneath(root, rel)
        if st is not None and not _stat.S_ISREG(st.st_mode):
            raise SchemaError(409, 'page_not_a_regular_file', 'Something other than a plain page file sits at this '
                                                              'name (a link or a folder); remove it and publish again',
                              file=file_name)
        kept = None
        if st is not None:
            old = Anchored(root, rel).read_bytes()
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            kept = f'{file_name}.{stamp}'
            Anchored(root, _page_rel(g.biz_sandbox, f'.history/{kept}')).atomic_write_bytes(
                old, create_dirs=True)          # the previous version is kept, never removed
        Anchored(root, rel).atomic_write_text(page_html, create_dirs=True)
    except UnsafePath:
        raise SchemaError(409, 'page_not_a_regular_file', 'This page path crosses a link or a non-plain folder; '
                                                          'publishing refuses to follow it', file=file_name)
    return jsonify({'file': file_name, 'url': _page_url(file_name), 'bytes': len(page_html.encode('utf-8')),
                    'previous_kept_as': kept,
                    'next': 'Register it: POST /api/biz/v1/registry/pages {file, label, section, ...}'}), 200


@biz_bp.get(f'{API}/dev/pages/<file_name>')
def dev_page_get(file_name):
    if not g.biz_sandbox:
        raise SchemaError(404, 'not_a_sandbox', 'This is not a dev sandbox')
    check_file(file_name)
    path = Anchored(_canvas_dir(), _page_rel(g.biz_sandbox, file_name))     # no-follow (PR #597 class, D1)
    try:
        page_html = path.read_text(encoding='utf-8') if path.is_file() else None
    except (OSError, UnsafePath, UnicodeDecodeError):
        page_html = None
    if page_html is None:
        raise SchemaError(404, 'not_found', 'No such page in this sandbox')
    page = g.biz_store.page_for_serve(file_name)
    return jsonify({'file': file_name, 'url': _page_url(file_name), 'html': page_html,
                    'registered': page is not None,
                    'shell_injection': _shell_tags(page, g.biz_sandbox).decode('utf-8') if page else None})


# ── records ────────────────────────────────────────────────────────────────
def _where_arg():
    where = request.args.get('where')
    if not where:
        return None
    try:
        where = json.loads(where)
    except ValueError:
        raise SchemaError(400, 'bad_query', 'where must be JSON, e.g. {"status":"open"}')
    if not isinstance(where, dict):
        raise SchemaError(400, 'bad_query', 'where must be a JSON object')
    return where or None


@biz_bp.get(f'{API}/<collection>/aggregate')
def aggregate_records(collection):
    sums = [f.strip() for f in request.args.get('sum', '').split(',') if f.strip()]
    return jsonify(g.biz_store.aggregate(collection, where=_where_arg(), sum_fields=sums,
                                         group_by=request.args.get('group_by') or None,
                                         archived=request.args.get('archived') == '1',
                                         flagged=request.args.get('flagged') == '1'))


@biz_bp.post(f'{API}/<collection>/<rid>/confirm')
def confirm_record_flags(collection, rid):
    if _agent():
        return _fail(403, 'owner_only', 'A person confirms a flagged value; an agent cannot confirm its own reading')
    body = _body()
    return jsonify(g.biz_store.confirm_flags(collection, rid, body.get('fields'), by=g.biz_by, note=body.get('note')))


def _read_through(collection) -> bool:
    """True for a collection served from the platform (lead): its records go through services/biz/leads.py."""
    return bool(g.biz_store.registry.require(collection).get('read_through'))


@biz_bp.get(f'{API}/<collection>')
def list_records(collection):
    where = request.args.get('where')
    if where:
        try:
            where = json.loads(where)
        except ValueError:
            return _fail(400, 'bad_query', 'where must be JSON, e.g. {"status":"open"}')
        if not isinstance(where, dict):
            return _fail(400, 'bad_query', 'where must be a JSON object')
    if _read_through(collection):
        return jsonify(_leads.list_leads(g.biz_store, sandbox=g.biz_sandbox, where=where or None,
                                         sort=request.args.get('sort'), limit=request.args.get('limit', 50),
                                         cursor=request.args.get('cursor'),
                                         flagged=request.args.get('flagged') == '1'))
    include = [c.strip() for c in request.args.get('include', '').split(',') if c.strip()]
    return jsonify(g.biz_store.list(collection, where=where or None, sort=request.args.get('sort'),
                                    limit=request.args.get('limit', 50), cursor=request.args.get('cursor'),
                                    include=include, archived=request.args.get('archived') == '1',
                                    flagged=request.args.get('flagged') == '1'))


@biz_bp.post(f'{API}/<collection>')
def create_record(collection):
    body = _body()
    if _read_through(collection):
        rec = _leads.create_lead(g.biz_store, body.get('data'), source=body.get('source'), by=g.biz_by,
                                 agent=_agent(), sandbox=g.biz_sandbox, idem=body.get('idem'))
    else:
        rec = g.biz_store.create(collection, body.get('data'), source=body.get('source'), idem=body.get('idem'),
                                 confirm=[k for k in ('also_paid', 'also_cancelled') if body.get(k) is True], **_ws())
    return jsonify(rec), 200 if rec.get('replayed') else 201


@biz_bp.get(f'{API}/<collection>/<rid>')
def get_record(collection, rid):
    if _read_through(collection):
        return jsonify(_leads.get_lead(g.biz_store, rid, sandbox=g.biz_sandbox))
    return jsonify(g.biz_store.get(collection, rid))


def _if_match():
    raw = (request.headers.get('If-Match') or '').strip()
    if raw.startswith('W/'):
        raw = raw[2:]
    raw = raw.strip('"')
    try:
        return int(raw)
    except ValueError:
        return None


@biz_bp.patch(f'{API}/<collection>/<rid>')
def patch_record(collection, rid):
    body = _body()
    if _read_through(collection):
        return jsonify(_leads.update_lead(g.biz_store, rid, body.get('data'), expected_version=_if_match(),
                                          clear=body.get('clear'), source=body.get('source'), by=g.biz_by,
                                          agent=_agent(), sandbox=g.biz_sandbox))
    rec = g.biz_store.update(collection, rid, body.get('data'), expected_version=_if_match(),
                             clear=body.get('clear'), source=body.get('source'), **_ws())
    return jsonify(rec)


@biz_bp.post(f'{API}/lead/<rid>/convert')
def convert_lead(rid):
    """A lead becomes a contact + job in this business's own store; the lead is marked in the lead system.

    Body: {contact_id?, contact?: {fields}, job?: {fields}, lead_status?, source}. Idempotent: a second call
    returns the job the first made (200, already=true) and only finishes the upstream mark.
    """
    body = _body()
    status, out = _leads.convert_lead(g.biz_store, rid, body, source=body.get('source'), sandbox=g.biz_sandbox,
                                      **_ws())
    return jsonify(out), status


@biz_bp.post(f'{API}/lead/<rid>/not-spam')
def lead_not_spam(rid):
    """Spam folder "Not spam": move a lead the spam screen caught back to new (spam -> new only, idempotent, audited).

    Tenant is the caller's own (g.biz_store); no tenant param is accepted. A lead that is not spam is left alone.
    """
    body = _body()
    status, out = _leads.recover_from_spam(g.biz_store, rid, source=body.get('source'), sandbox=g.biz_sandbox, **_ws())
    return jsonify(out), status


@biz_bp.get(f'{API}/<collection>/<rid>/timeline')
def record_timeline(collection, rid):
    return jsonify({'events': g.biz_store.timeline(collection, rid)})


@biz_bp.post(f'{API}/<collection>/<rid>/archive')
def archive_record(collection, rid):
    return jsonify(g.biz_store.set_archived(collection, rid, True, source=_body().get('source'), **_ws()))


@biz_bp.post(f'{API}/<collection>/<rid>/unarchive')
def unarchive_record(collection, rid):
    return jsonify(g.biz_store.set_archived(collection, rid, False, source=_body().get('source'), **_ws()))


# ── the SDK, the menu shell and the SDK doc: fixed files, served from the image ──
_JB_ASSETS = {
    'jb.js': 'application/javascript',
    'shell.js': 'application/javascript',
    'feed.js': 'application/javascript',       # the card feed renderer (feed app phase 2 step 3)
    'social-approvals.js': 'application/javascript',   # the post feed: one component, the page and the Hub
    'social-now.js': 'application/javascript',         # time to post: what a person posts now, what goes out by itself
    'shell.css': 'text/css',
    'sdk.md': 'text/markdown; charset=utf-8',
}


@jb_sdk_bp.get('/jb/v1/<name>')
def jb_asset(name):
    mimetype = _JB_ASSETS.get(name)
    if mimetype is None:
        return jsonify({'error': 'Not found', 'code': 'not_found'}), 404
    resp = send_file(JB_SDK_DIR / 'v1' / name, mimetype=mimetype, max_age=0)
    resp.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return resp


@jb_sdk_bp.get('/jb/v1/')
def jb_index():
    return redirect('/jb/v1/sdk.md', code=302)


# ── serve-time shell injection (called by routes/canvas.py for every served page) ──
def _shell_tags(page: dict, sandbox: str | None) -> bytes:
    attrs = [('id', 'jb-shell-js'), ('src', '/jb/v1/shell.js'), ('data-page', page['id']),
             ('data-variant', page['shell'])]
    if page.get('legacy_nav'):
        attrs.append(('data-legacy-nav', page['legacy_nav']))
    if sandbox:
        attrs.append(('data-sandbox', sandbox))
    tag = '<script ' + ' '.join(f'{k}="{_html.escape(v, quote=True)}"' for k, v in attrs) + '></script>'
    # No <link> for shell.css: the canvas CSP has no 'self' in style-src; shell.js adds it inline.
    return ('<script id="jb-sdk-js" src="/jb/v1/jb.js"></script>' + tag).encode('utf-8')


def shell_injection(rel_path: str, content: bytes) -> bytes:
    """Tags that put the shared menu on a served canvas page, or b''.

    Only for pages registered in this business's company system with shell != off.
    Suppressed automatically for embedded/preview serves (?embed=1 or ?preview=1).
    Never creates a database (a business that has none has no registered pages), never
    raises (a broken registry must not take the page down), and leaves the page file
    on disk untouched: removing the registry row gives the page back exactly as it was.
    """
    try:
        from flask import has_request_context
        if has_request_context():
            if str(request.args.get('embed', '')).strip().lower() in ('1', 'true') or \
               str(request.args.get('preview', '')).strip().lower() in ('1', 'true'):
                return b''
        if b'/jb/v1/shell.js' in content:          # the page includes the shell itself
            return b''
        sandbox = None
        file_name = rel_path
        if '/' in rel_path:
            hit = _sandbox.split_page_path(rel_path)
            if not hit:
                return b''
            sandbox, file_name = hit
        if not FILE_RE.match(file_name):
            return b''
        ext = current_app.extensions.setdefault('biz', {})
        slot = 'store' if sandbox is None else 'sandbox:' + sandbox
        if ext.get(slot) is None:
            tenant, db_dir = resolve_location(hosted=_hosted())
            db_path = (Path(db_dir) if sandbox is None else Path(db_dir) / 'sandboxes' / sandbox) / 'business.db'
            if not db_path.is_file():
                return b''
        page = get_store(sandbox).page_for_serve(file_name)
        if not page or page['shell'] == 'off':
            return b''
        return _shell_tags(page, sandbox)
    except Exception:
        logger.warning('biz: shell injection skipped for %s', rel_path, exc_info=True)
        return b''


def active_company_sections() -> list[str]:
    """Return active company-system section slugs for THIS container's tenant only.

    Read-only helper for routes/conversation.py ([COMPANY_SYSTEM: ...] context tag).
    Never creates a database if absent, never reads another tenant's DB, and restricts
    output strictly to the fixed SECTION_IDS allowlist (zero PII / free text).
    """
    try:
        from flask import has_app_context
        from services.biz.pages import SECTION_IDS
        if not has_app_context():
            return []
        ext = current_app.extensions.setdefault('biz', {})
        if ext.get('store') is None:
            _tenant, db_dir = resolve_location(hosted=_hosted())
            if not (Path(db_dir) / 'business.db').is_file():
                return []
        pages = get_store(None).pages_list(archived=False)
        active = {p.get('section') for p in (pages or []) if isinstance(p, dict)}
        return [s for s in SECTION_IDS if s in active]
    except Exception:
        return []


def social_channels_slice(tenant: str):
    """Read-only helper for routes/hub_connectors.py: read THIS tenant's Anchored social-channels.json slice.

    Resolves the tenant's db_dir from current_app.config['BIZ_DB_DIR'] / resolve_location() without
    creating any database or writing anything, and enforces fail-closed O_NOFOLLOW + tenant matching.
    """
    from flask import has_app_context
    from services.postiz_proxy import load_social_channels_slice

    if not has_app_context():
        return 'missing', None, None
    raw_db_dir = (
        current_app.config.get('BIZ_DB_DIR')
        or os.getenv('BIZ_DB_DIR')
        or ''
    ).strip()
    if raw_db_dir:
        db_dir = raw_db_dir
    else:
        try:
            _t, resolved = resolve_location(hosted=_hosted())
            db_dir = str(resolved)
        except Exception:
            return 'missing', None, None
    return load_social_channels_slice(db_dir, tenant)


def social_channels_checked_at(tenant: str) -> str:
    """When the accounts in this tenant's slice were last read, or ''. `as_of` is only when the slice was written."""
    from services.safe_open import Anchored, UnsafePath

    try:
        db_dir = (current_app.config.get('BIZ_DB_DIR') or os.getenv('BIZ_DB_DIR') or '').strip() \
            or str(resolve_location(hosted=_hosted())[1])
        raw = json.loads(Anchored(db_dir, 'feed-inbound/social-channels.json').read_text(encoding='utf-8'))
        return str(raw.get('read_at') or '') if raw.get('tenant') == tenant else ''
    except (OSError, ValueError, AttributeError, UnsafePath, SchemaError):
        return ''


def social_connect_url(tenant: str):
    """Read-only helper for routes/hub_connectors.py: THIS tenant's first usable Postiz connect link (an absolute
    https platform OAuth URL from its own feed-inbound/social-connect.json), or None. Same db_dir resolution and
    fail-closed reading as social_channels_slice; never creates or writes anything."""
    from flask import has_app_context
    from services.postiz_connect import first_url

    if not has_app_context():
        return None
    raw_db_dir = (current_app.config.get('BIZ_DB_DIR') or os.getenv('BIZ_DB_DIR') or '').strip()
    if raw_db_dir:
        db_dir = raw_db_dir
    else:
        try:
            _t, resolved = resolve_location(hosted=_hosted())
            db_dir = str(resolved)
        except Exception:
            return None
    try:
        return first_url(db_dir, tenant)
    except Exception:
        return None


def _attach_ext_biz_blueprint(app, ext_name, registrars):
    """Attach dynamically loaded extension biz registrars with the same gate & headers as biz_bp."""
    ext_bp = Blueprint(f'biz_ext_{ext_name}', __name__)
    ext_bp.before_request(_authenticate)
    ext_bp.after_request(_no_store)
    ext_bp.errorhandler(SchemaError)(_schema_error)
    for fn in registrars:
        fn(ext_bp, API, PackContext)
    app.register_blueprint(ext_bp)


def register_ext_biz_routes() -> list[str]:
    """Bind OVU_EXT_DIR biz_registrars onto biz_bp before app.register_blueprint(biz_bp)."""
    from services import extensions as _extensions
    return _extensions.register_biz_registrars_on_blueprint(biz_bp, API, PackContext)


from services import extensions as _extensions_hook  # noqa: E402
_extensions_hook.set_biz_registrar_hook(_attach_ext_biz_blueprint)


# ── pack routes: added once at import, before the blueprint is registered ──
def _register_pack_routes():
    from services.biz import packs as _packs
    from services.biz.schema import PACKS_DIR
    try:
        return _packs.register_routes(biz_bp, API, PackContext, PACKS_DIR)
    except Exception:
        logger.exception('biz: pack routes not registered')
        return []


PACK_ROUTES = _register_pack_routes()


# ── the client feed (feed app phase 2): routes/biz_feed.py, on this blueprint so this gate runs first ──
from routes.biz_feed import register as _register_feed  # noqa: E402  (needs PackContext, defined above)
FEED_ROUTES = _register_feed(biz_bp, API, PackContext)

# ── the hub Ask box (jamhub-ops): POST /hub-ask, lane derived from this container's tenant ──
from routes.biz_hub_ask import register as _register_hub_ask  # noqa: E402
HUB_ASK_ROUTES = _register_hub_ask(biz_bp, API, PackContext)

# ── per-tenant quoting API (read-only job board, job detail, estimate image): /api/biz/v1/quoting/... ──
from routes.biz_quoting import register as _register_quoting  # noqa: E402
QUOTING_ROUTES = _register_quoting(biz_bp, API, PackContext)

from routes.biz_quote_approval import register as _register_quote_approval  # noqa: E402
_register_quote_approval(biz_bp, API)

# ── onboarding questions feed (pledge b8e86763, default-OFF test-dev text-only pilot): /api/biz/v1/questions/... ──
from routes.biz_questions import register as _register_questions  # noqa: E402
QUESTIONS_ROUTES = _register_questions(biz_bp, API, PackContext)

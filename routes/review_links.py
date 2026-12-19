"""
routes/review_links.py: per-post visitor review links (issue #769). NEWBORN [probation].

The need: a business owner (or their agent) sends a customer ONE social post to approve, by text message. The
customer has no login. Before this module, private canvas pages and their _data files were 401 to anyone without a
Clerk session, which is correct and stays so.

The model (host ruling 2026-12-18, design: issue #769 comment "Concrete design"):

  A review link is a FROZEN SNAPSHOT of one post. The owner/agent mints it WITH the post content in the request
  (post id, at most one media file under /uploads/, caption text); the server stores that snapshot beside the
  link. The visitor endpoints only ever read that snapshot, so no code path leads from a visitor token to a canvas
  _data file, a manifest, the uploads listing or another post. Visitor writes are append-only rows beside the
  link; they never edit owner state (studio files, pack:social posts/approvals). The owner's agent reads them
  through the authenticated list endpoint and moves the post itself.

Owner / agent (app.require_auth: this tenant's Clerk session or its own X-Agent-Key; re-checked here):
  POST /api/review-links                         mint -> the token is returned ONCE
  GET  /api/review-links[?post_id=&limit=]       metadata + latest visitor stage (never the token or its hash)
  GET  /api/review-links/<token_id>              one link + its snapshot + every visitor action
  POST /api/review-links/<token_id>/revoke       revoke now (idempotent)

Visitor, no login (EXACT paths in app.py _PUBLIC_EXACT, never a prefix):
  GET  /review                                   static page; its JS reads the token from the fragment #t=
  GET  /review/review.js, /review/review.css     the page's own assets (CSP script-src 'self', no inline script)
  GET  /api/review/v1/post                       header X-Review-Token -> that one post's snapshot
  POST /api/review/v1/action                     header X-Review-Token (ONLY; a body token is refused) +
                                                 {post_id, action, comment}
  GET  /api/review/v1/media?id=&exp=&sig=        the snapshot's one media file, for <img>/<video> (no header
                                                 possible there). sig = HMAC-SHA256(media-sign.key,
                                                 tenant|token_id|media_path|media_sha256|exp), verified against
                                                 the link's OWN stored path; refused once the link is revoked or
                                                 expired, and refused (409) if the file's bytes no longer hash to
                                                 the media_sha256 taken at mint.

Where the data lives: the tenant's durable db dir (services.biz.store.resolve_location, the same dir as
business.db and the forms store; <clients-root>/<t>/openvoiceui/db on a hosted tenant, mounted only into
openvoiceui-<t>). Refused (503) if it would sit inside a served tree.

  <db>/review-links/                0700, owned by the server uid, every open no-follow (services.safe_open)
    links.json                      0600 {token_id: record}; only sha256(token) is stored
    links.lock                      0600 flock for the read-modify-write of links.json
    actions/<token_id>.jsonl        0600 append-only visitor actions for that link
    audit.jsonl                     0600 append-only: every visitor write attempt (time, token id, action,
                                    HMAC-SHA256 of the IP under ip-hash.key, user-agent <= 300 chars)
    ip-hash.key                     0600 per-tenant random key for the IP hash
    media-sign.key                  0600 per-tenant random key for the media URL signature (never the
                                    instance UPLOADS_SIGNING_KEY, so no other signer can mint review media)

Nothing here deletes anything: revoked and expired links stay with their whole history.

Growth (no rotation yet, by design for now): actions/<token_id>.jsonl is capped at MAX_ACTIONS_PER_LINK rows on
disk; audit.jsonl grows by one row per visitor write attempt, bounded in practice by the action and unknown-token
rate limits (a few thousand rows a day at worst, ~300 bytes each). FOLLOW-UP: size-triggered rotation of
audit.jsonl must ARCHIVE the old segment (never truncate or prune unarchived); tracked from the #769 security
review (R4).

Logging: token_id, status and code only. Never the token, never an IP, never a comment.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, Response, g, jsonify, request

from services import safe_open

logger = logging.getLogger(__name__)

review_links_bp = Blueprint('review_links', __name__)

API = '/api/review-links'
VISITOR_POST = '/api/review/v1/post'
VISITOR_ACTION = '/api/review/v1/action'
VISITOR_MEDIA = '/api/review/v1/media'
PAGE = '/review'
PAGE_JS = '/review/review.js'
PAGE_CSS = '/review/review.css'
# app.py lists these literally in _PUBLIC_EXACT; tests/test_review_links.py checks the two agree.
PUBLIC_EXACT_PATHS = (PAGE, PAGE_JS, PAGE_CSS, VISITOR_POST, VISITOR_ACTION, VISITOR_MEDIA)

TOKEN_HEADER = 'X-Review-Token'
STORE_DIR = 'review-links'
IP_KEY_FILE = 'ip-hash.key'
MEDIA_KEY_FILE = 'media-sign.key'

# ── identifiers and limits ───────────────────────────────────────────────────
TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{32,128}\Z')
TOKEN_ID_RE = re.compile(r'^rl_[0-9a-f]{16}\Z')
POST_ID_RE = re.compile(r'^[A-Za-z0-9_.-]{1,80}\Z')
PLATFORM_RE = re.compile(r'^[A-Za-z0-9 ._+&-]{1,40}\Z')
ACTIONS = ('approve', 'changes_requested', 'comment')
STAGE_OF = {'approve': 'approved', 'changes_requested': 'changes_requested'}

MAX_COMMENT = 2000
MAX_CAPTION = 50000                # the composer's own limit; a review link shows the WHOLE caption
MAX_MEDIA_ITEMS = 10               # a carousel; the first item stays mirrored in the legacy media_path fields
MAX_TITLE = 200
MAX_PLATFORMS = 10
MAX_VISITOR_BODY = 8192
MAX_MINT_BODY = 1024 * 1024
MAX_LINKS_FILE = 32 * 1024 * 1024
MAX_LIVE_LINKS = 5000
MAX_ACTIONS_PER_LINK = 50
DEFAULT_EXPIRY_DAYS = 14
MIN_EXPIRY_DAYS, MAX_EXPIRY_DAYS = 1 / 24, 30
MEDIA_URL_TTL_S = 1800
DEFAULT_LIST_LIMIT, MAX_LIST_LIMIT = 200, 5000
UA_MAX = 300

# The ONLY media a review link may carry, with the exact type it is served as. Raster images plus mp4/webm/mov.
# Never .svg/.svgz/.html/.htm/.xhtml/.xml or anything else a browser can run script from: opened directly on the
# tenant origin, such a file would defeat the /review CSP (security review of #769, G1). Fail closed: an extension
# not listed here is refused at mint and never served.
MEDIA_MIME = {
    '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.gif': 'image/gif',
    '.webp': 'image/webp', '.avif': 'image/avif',
    '.mp4': 'video/mp4', '.webm': 'video/webm', '.mov': 'video/quicktime',
}
IMAGE_EXTS = frozenset(e for e, m in MEDIA_MIME.items() if m.startswith('image/'))
VIDEO_EXTS = frozenset(e for e, m in MEDIA_MIME.items() if m.startswith('video/'))
MEDIA_CSP = ("default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; "
             "frame-ancestors 'none'")

# Rate limits: (window seconds, max hits). In-process like routes/forms.py and routes/intake.py; the lifetime
# action cap is enforced on disk under the per-link lock, so it holds across workers.
RATE = {
    'invalid_ip': (3600.0, 20),          # unknown / malformed tokens from one IP
    'invalid_all': (86400.0, 2000),      # unknown tokens, all IPs together (CF-Connecting-IP is forgeable at origin)
    'post_token': (3600.0, 120),
    'post_ip': (60.0, 30),
    'action_token': (3600.0, 10),
    'action_ip_min': (60.0, 10),
    'action_ip_day': (86400.0, 100),
    'action_all': (86400.0, 2000),
    'media_ip': (60.0, 240),             # a <video> issues many range requests
}

_CTRL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')      # newline / tab / CR allowed in text
_CTRL_LINE_RE = re.compile(r'[\x00-\x1f\x7f]')
_SSN_RE = re.compile(r'(?<![\d-])\d{3}([- ])\d{2}\1\d{4}(?![\d-])')

PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; media-src 'self'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
_ASSET_DIR = Path(__file__).resolve().parent.parent / 'static' / 'review'


class ReviewError(Exception):
    def __init__(self, status: int, code: str, message: str, token_id: str | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.token_id = status, code, message, token_id

    def response(self):
        return _json({'error': self.message, 'code': self.code}, self.status)


def _json(obj, status: int = 200) -> Response:
    """JSON with <, > and & written as \\u escapes, so a consumer that drops a value into HTML by mistake still
    cannot get a live tag from a visitor comment (the value decodes to the same text)."""
    text = json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
    text = text.replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')
    return Response(text + '\n', status=status, mimetype='application/json')


def _now() -> float:
    return time.time()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _log(where: str, status: int, **kv) -> None:
    extra = ' '.join(f'{k}={v}' for k, v in kv.items())
    logger.info('review-links: %s status=%s %s', where, status, extra)


# ── store ────────────────────────────────────────────────────────────────────
def store_root() -> tuple[str, Path]:
    """(tenant, real db dir). Raises ReviewError(503) when there is no durable or safe place."""
    from routes.forms import _hosted, _served_roots
    from services.biz.store import resolve_location
    from services.biz.schema import SchemaError
    try:
        tenant, db_dir = resolve_location(hosted=_hosted())
    except SchemaError:
        raise ReviewError(503, 'review_storage_unavailable', 'Review links are unavailable on this server') from None
    real = Path(os.path.realpath(str(db_dir)))
    store = real / STORE_DIR
    for served in _served_roots():
        if store == served or served in store.parents:
            raise ReviewError(503, 'review_storage_served', 'Review links are unavailable on this server')
    return tenant, real


def _private_fd(fd: int) -> int:
    st = os.fstat(fd)
    if st.st_uid != os.geteuid():
        os.close(fd)
        raise ReviewError(503, 'review_store_unsafe', 'Review links are unavailable on this server')
    if stat.S_IMODE(st.st_mode) != 0o700:
        try:
            os.fchmod(fd, 0o700)
        except OSError:
            os.close(fd)
            raise ReviewError(503, 'review_store_unsafe', 'Review links are unavailable on this server') from None
    return fd


def _dir_fd(rel: str, create: bool) -> tuple[str, Path, int]:
    tenant, db_dir = store_root()
    if create:
        db_dir.mkdir(parents=True, exist_ok=True)
        if rel != STORE_DIR:                       # the parent must be private too, before its child is made
            os.close(_dir_fd(STORE_DIR, True)[2])
    try:
        fd = safe_open.open_dir_beneath(db_dir, rel, create=create, dir_mode=0o700)
    except FileNotFoundError:
        raise
    except safe_open.UnsafePath:
        raise ReviewError(503, 'review_store_unsafe', 'Review links are unavailable on this server') from None
    return tenant, db_dir, _private_fd(fd)


def _check_owned_file(fd: int) -> None:
    st = os.fstat(fd)
    if st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ReviewError(503, 'review_store_unsafe', 'Review links are unavailable on this server')


def _open_file(dfd: int, name: str, flags: int) -> int:
    try:
        fd = safe_open.open_in_dir(dfd, name, flags, 0o600)
    except safe_open.UnsafePath:
        raise ReviewError(503, 'review_store_unsafe', 'Review links are unavailable on this server') from None
    try:
        _check_owned_file(fd)
    except ReviewError:
        os.close(fd)
        raise
    return fd


def _read_links() -> tuple[str, dict]:
    """(tenant, {token_id: record}) for THIS tenant. Missing store = no links."""
    try:
        tenant, _db, dfd = _dir_fd(STORE_DIR, create=False)
    except FileNotFoundError:
        return store_root()[0], {}
    try:
        try:
            fd = _open_file(dfd, 'links.json', os.O_RDONLY)
        except FileNotFoundError:
            return tenant, {}
        try:
            raw = safe_open.read_fd(fd, MAX_LINKS_FILE)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)
    try:
        doc = json.loads(raw or b'{}')
    except ValueError:
        logger.error('review-links: links.json unreadable')
        raise ReviewError(503, 'review_store_unreadable', 'Review links are unavailable on this server') from None
    links = doc.get('links') if isinstance(doc, dict) else None
    if not isinstance(links, dict):
        return tenant, {}
    return tenant, {k: v for k, v in links.items()
                    if TOKEN_ID_RE.match(k) and isinstance(v, dict) and v.get('tenant') == tenant}


class _LinksLock:
    """Exclusive flock on review-links/links.lock around a read-modify-write of links.json."""

    def __enter__(self):
        self.tenant, self.db_dir, dfd = _dir_fd(STORE_DIR, create=True)
        try:
            self.fd = _open_file(dfd, 'links.lock', os.O_RDWR | os.O_CREAT)
        finally:
            os.close(dfd)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
        return False


def _write_links(db_dir: Path, tenant: str, links: dict) -> None:
    """Callers hold _LinksLock (flock) across read-modify-write. Temp file + fsync + rename + dir fsync, so a crash
    or a concurrent mint/revoke can never leave a torn file or lose a revoke."""
    data = json.dumps({'v': 1, 'tenant': tenant, 'links': links}, indent=1, ensure_ascii=False).encode('utf-8')
    safe_open.atomic_write_beneath(db_dir, f'{STORE_DIR}/links.json', data, mode=0o600, fsync=True)


def _append_line(dfd: int, name: str, row: dict, cap: int | None = None) -> int:
    """Append one JSON row under an exclusive flock. With `cap`, refuse (return -1) when the file already holds
    `cap` rows; otherwise return the row count after the write."""
    line = (json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
    fd = _open_file(dfd, name, os.O_RDWR | os.O_APPEND | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            count = None
            if cap is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                existing = safe_open.read_fd(fd, None)
                count = sum(1 for ln in existing.splitlines() if ln.strip())
                if count >= cap:
                    return -1
            n = os.write(fd, line)
            if n != len(line):
                raise OSError(errno.EIO, 'short write')
            os.fsync(fd)
            return (count or 0) + 1
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _read_actions(token_id: str) -> list[dict]:
    try:
        _t, _db, dfd = _dir_fd(f'{STORE_DIR}/actions', create=False)
    except FileNotFoundError:
        return []
    try:
        try:
            fd = _open_file(dfd, f'{token_id}.jsonl', os.O_RDONLY)
        except FileNotFoundError:
            return []
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            raw = safe_open.read_fd(fd, None)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)
    out = []
    for ln in raw.splitlines():
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('token_id') == token_id:
            out.append(row)
    return out


def _stage(actions: list[dict]) -> str:
    stage = 'pending'
    for a in actions:
        act = a.get('action')
        if act in STAGE_OF:
            stage = STAGE_OF[act]
        elif act == 'comment' and stage == 'pending':
            stage = 'commented'
    return stage


def _store_key(dfd: int, name: str) -> bytes:
    """This tenant's random key in review-links/<name> (0600), created on first use."""
    try:
        fd = _open_file(dfd, name, os.O_RDWR | os.O_CREAT | os.O_EXCL)
    except FileExistsError:
        for attempt in range(3):                   # another worker may have created it a moment ago
            fd = _open_file(dfd, name, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH)
                key = safe_open.read_fd(fd, 4096).strip()
            finally:
                os.close(fd)
            if len(key) >= 32:
                return key
            time.sleep(0.05)
        raise ReviewError(503, 'review_store_unsafe', 'Review links are unavailable on this server')
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        key = secrets.token_hex(32).encode('ascii')
        os.write(fd, key)
        os.fsync(fd)
        return key
    finally:
        os.close(fd)


def _audit(token_id: str | None, action: str | None, accepted: bool, code: str) -> None:
    """One audit row per visitor write attempt. Failure to audit never turns into a success: an accepted write
    is audited AFTER it is stored, and an audit error is logged loudly."""
    try:
        _t, _db, dfd = _dir_fd(STORE_DIR, create=True)
        try:
            ip_hash = hmac.new(_store_key(dfd, IP_KEY_FILE), client_ip().encode('utf-8'), hashlib.sha256).hexdigest()
            ua = _CTRL_LINE_RE.sub('', request.headers.get('User-Agent', ''))[:UA_MAX]
            _append_line(dfd, 'audit.jsonl', {
                'at': _iso(_now()), 'token_id': token_id, 'action': action if action in ACTIONS else None,
                'accepted': accepted, 'code': code, 'ip_hash': ip_hash, 'user_agent': ua,
            })
        finally:
            os.close(dfd)
    except (OSError, ReviewError) as e:
        logger.error('review-links: AUDIT WRITE FAILED token_id=%s code=%s err=%s', token_id, code,
                     getattr(e, 'code', getattr(e, 'errno', '?')))


# ── request helpers ──────────────────────────────────────────────────────────
def client_ip() -> str:
    from routes.forms import client_ip as _forms_client_ip
    return _forms_client_ip()


_rate_lock = threading.Lock()
_rate_hits: dict[tuple, deque] = {}


def _rate_take(*keys: tuple) -> str | None:
    """keys = (rate_name, ident...). Records a hit on every key only when ALL are under their limit; returns the
    name of the first limit that refused, else None."""
    now = _now()
    with _rate_lock:
        if len(_rate_hits) > 50000:
            for k in [k for k, dq in _rate_hits.items() if not dq or now - dq[-1] >= 86400.0]:
                del _rate_hits[k]
        queues = []
        for key in keys:
            window, limit = RATE[key[0]]
            dq = _rate_hits.setdefault(key, deque())
            while dq and now - dq[0] >= window:
                dq.popleft()
            if len(dq) >= limit:
                return key[0]
            queues.append(dq)
        for dq in queues:
            dq.append(now)
        return None


def _rate_full(*keys: tuple) -> str | None:
    """Like _rate_take but records nothing (a pre-check)."""
    now = _now()
    with _rate_lock:
        for key in keys:
            window, limit = RATE[key[0]]
            dq = _rate_hits.get(key)
            if dq is None:
                continue
            while dq and now - dq[0] >= window:
                dq.popleft()
            if len(dq) >= limit:
                return key[0]
    return None


def _reset_rate_limits_for_tests() -> None:
    with _rate_lock:
        _rate_hits.clear()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _link_status(rec: dict, now: float) -> str:
    if rec.get('revoked_at'):
        return 'revoked'
    if now >= float(rec.get('expires_ts') or 0):
        return 'expired'
    return 'active'


def _resolve_visitor_token(token: str | None) -> tuple[str, dict]:
    """(token_id, record) for a usable token of THIS tenant, else ReviewError. Unknown tokens count against the
    per-IP and tenant-wide guessing limits; past either limit an UNKNOWN token gets 429. A valid token is never
    refused by those limits (they are applied only after the lookup misses), so junk tokens or a forged
    CF-Connecting-IP cannot deny a customer their own link (security review of #769, G3). Guessing stays useless:
    the token is 256 random bits."""
    ip = client_ip()
    if not token:
        raise ReviewError(401, 'token_required', 'This review link is incomplete. Please ask for a new link.')
    rec_id, rec = None, None
    if TOKEN_RE.match(token):
        h = token_hash(token)
        _tenant, links = _read_links()
        for tid, r in links.items():
            if hmac.compare_digest(str(r.get('token_sha256', '')), h):
                rec_id, rec = tid, r
                break
    if rec is None:
        if _rate_take(('invalid_ip', ip), ('invalid_all',)):
            raise ReviewError(429, 'rate_limited', 'Too many tries. Please wait a while and open the link again.')
        raise ReviewError(404, 'link_not_found', 'This review link is not valid. Please ask for a new link.')
    status = _link_status(rec, _now())
    if status == 'revoked':
        raise ReviewError(410, 'link_revoked', 'This review link is no longer active.', rec_id)
    if status == 'expired':
        raise ReviewError(410, 'link_expired', 'This review link has expired.', rec_id)
    return rec_id, rec


def _refuse_query() -> None:
    """The visitor API takes no query string at all: a token there would land in proxy logs and history."""
    if request.query_string:
        raise ReviewError(400, 'query_refused',
                          'Send the link code in the X-Review-Token header, never in the address.')


def _media_sig(key: bytes, tenant: str, tid: str, path: str, sha: str, exp: int) -> str:
    msg = f'{tenant}|{tid}|{path}|{sha}|{int(exp)}'.encode('utf-8')
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _media_key() -> bytes:
    _t, _db, dfd = _dir_fd(STORE_DIR, create=True)
    try:
        return _store_key(dfd, MEDIA_KEY_FILE)
    finally:
        os.close(dfd)


def _snap_media(snap: dict) -> list[dict]:
    """The snapshot's media in order: media_items when present, else the legacy single media_path fields."""
    items = snap.get('media_items')
    if isinstance(items, list) and items:
        return [m for m in items if isinstance(m, dict) and m.get('path')]
    if snap.get('media_path'):
        return [{'path': snap.get('media_path'), 'type': snap.get('media_type') or 'image',
                 'sha256': snap.get('media_sha256')}]
    return []


def _media_one(tid: str, rec: dict, item: dict, n: int) -> dict:
    path, sha = item.get('path'), item.get('sha256')
    kind = item.get('type') or 'image'
    if not sha:
        return {'url': None, 'type': kind, 'unavailable': True}
    remaining = int(float(rec.get('expires_ts') or 0) - _now())
    exp = int(_now()) + max(60, min(MEDIA_URL_TTL_S, remaining))
    try:
        sig = _media_sig(_media_key(), str(rec.get('tenant')), tid, path, sha, exp)
    except (OSError, ReviewError):
        return {'url': None, 'type': kind, 'unavailable': True}
    extra = f'&n={n}' if n else ''
    return {'url': f'{VISITOR_MEDIA}?id={tid}&exp={exp}&sig={sig}{extra}', 'type': kind}


def _media_view(tid: str, rec: dict) -> dict | None:
    items = _snap_media(rec.get('snapshot') or {})
    return _media_one(tid, rec, items[0], 0) if items else None


def _media_items_view(tid: str, rec: dict) -> list[dict]:
    return [_media_one(tid, rec, it, i) for i, it in enumerate(_snap_media(rec.get('snapshot') or {}))]


# ── visitor routes ───────────────────────────────────────────────────────────
@review_links_bp.after_request
def _visitor_headers(resp):
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    resp.headers['Cache-Control'] = 'no-store'
    resp.headers['Referrer-Policy'] = 'no-referrer'
    if request.path in (PAGE, PAGE_JS, PAGE_CSS):
        resp.headers['Content-Security-Policy'] = PAGE_CSP
        resp.headers['X-Frame-Options'] = 'DENY'
    return resp


_BAD_LINK_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<title>Link not valid</title><link rel="stylesheet" href="/review/review.css"></head>
<body><main class="wrap"><div class="card"><h1>This link is not valid</h1>
<p>Please ask for a new link.</p></div></main></body></html>"""


@review_links_bp.route(PAGE, methods=['GET'])
def review_page():
    if 't' in request.args or 'token' in request.args:
        _log('page', 400, code='token_in_query')
        return Response(_BAD_LINK_PAGE, status=400, mimetype='text/html')
    try:
        html = (_ASSET_DIR / 'review.html').read_text(encoding='utf-8')
    except OSError:
        return Response('Review page unavailable', status=503, mimetype='text/plain')
    return Response(html, status=200, mimetype='text/html')


@review_links_bp.route(PAGE_JS, methods=['GET'])
def review_js():
    return Response((_ASSET_DIR / 'review.js').read_bytes(), status=200, mimetype='text/javascript')


@review_links_bp.route(PAGE_CSS, methods=['GET'])
def review_css():
    return Response((_ASSET_DIR / 'review.css').read_bytes(), status=200, mimetype='text/css')


@review_links_bp.route(VISITOR_POST, methods=['GET'])
def visitor_post():
    tid = None
    try:
        _refuse_query()
        tid, rec = _resolve_visitor_token(request.headers.get(TOKEN_HEADER, '').strip())
        if _rate_take(('post_token', tid), ('post_ip', client_ip())):
            raise ReviewError(429, 'rate_limited', 'Too many requests. Please wait a minute and try again.')
        snap = rec.get('snapshot') or {}
        body = {
            'post_id': rec.get('post_id'),
            'title': snap.get('title', ''),
            'caption': snap.get('caption', ''),
            'captions': snap.get('captions') or {},
            'media': _media_view(tid, rec),
            'media_items': _media_items_view(tid, rec),
            'version': snap.get('version'),
            'expires_at': rec.get('expires_at'),
            'stage': _stage(_read_actions(tid)),
        }
        _log('post', 200, token_id=tid)
        return _json(body, 200)
    except ReviewError as e:
        _log('post', e.status, token_id=tid or e.token_id, code=e.code)
        return e.response()


_EXP_RE = re.compile(r'\d{1,12}')
_SIG_RE = re.compile(r'[0-9a-f]{64}')
_media_ok_lock = threading.Lock()
_media_ok: set[tuple] = set()      # (sha, dev, ino, size, mtime_ns, ctime_ns) whose bytes were hashed and matched


def _media_hash_matches(fd: int, st: os.stat_result, sha: str) -> bool:
    """True when the open file's bytes hash to `sha`. A verdict is cached per (inode, size, mtime, ctime), so a
    video's range requests do not re-hash it; any write or rename changes that key and forces a re-hash."""
    key = (sha, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    with _media_ok_lock:
        if key in _media_ok:
            return True
    h = hashlib.sha256()
    off = 0
    while True:
        chunk = os.pread(fd, 1024 * 1024, off)
        if not chunk:
            break
        h.update(chunk)
        off += len(chunk)
    if not hmac.compare_digest(h.hexdigest(), sha):
        return False
    with _media_ok_lock:
        if len(_media_ok) > 1024:
            _media_ok.clear()
        _media_ok.add(key)
    return True


@review_links_bp.route(VISITOR_MEDIA, methods=['GET'])
def visitor_media():
    """The one media file of a link's snapshot. The query carries no secret beyond a short-lived signature over
    (tenant, token_id, stored media path, stored file hash, exp) under this tenant's own media key."""
    tid = None
    ip = client_ip()

    def bad_link():
        if _rate_take(('invalid_ip', ip), ('invalid_all',)):
            return ReviewError(429, 'rate_limited', 'Too many tries. Please wait a while and open the link again.')
        return ReviewError(404, 'media_not_found', 'This picture link is not valid. Please reload the page.')

    try:
        args = request.args
        q_id, q_exp, q_sig = args.get('id', ''), args.get('exp', ''), args.get('sig', '')
        q_n = args.get('n', '0')
        if (set(args.keys()) not in ({'id', 'exp', 'sig'}, {'id', 'exp', 'sig', 'n'})
                or any(len(args.getlist(k)) != 1 for k in args)
                or not TOKEN_ID_RE.match(q_id) or not _EXP_RE.fullmatch(q_exp) or not _SIG_RE.fullmatch(q_sig)
                or not re.fullmatch(r'0|[1-9]\d?', q_n)):
            raise bad_link()
        exp, now = int(q_exp), _now()
        if exp > now + MEDIA_URL_TTL_S + 60:
            raise bad_link()
        _tenant, links = _read_links()
        rec = links.get(q_id)
        snap = (rec or {}).get('snapshot') or {}
        items = _snap_media(snap)
        idx = int(q_n)
        if not rec or idx >= len(items):
            raise bad_link()
        path, sha = items[idx].get('path'), items[idx].get('sha256')
        if not path or not sha:
            raise bad_link()
        expected = _media_sig(_media_key(), str(rec.get('tenant')), q_id, path, sha, exp)
        if not hmac.compare_digest(expected, q_sig):
            raise bad_link()
        tid = q_id
        if exp <= now:
            raise ReviewError(410, 'media_link_expired', 'This picture link has expired. Please reload the page.', tid)
        status = _link_status(rec, now)
        if status != 'active':
            raise ReviewError(410, f'link_{status}', 'This review link is no longer active.', tid)
        if _rate_take(('media_ip', ip)):
            raise ReviewError(429, 'rate_limited', 'Too many requests. Please wait a minute and try again.', tid)
        ext = os.path.splitext(path)[1].lower()
        mime = MEDIA_MIME.get(ext)
        if not mime or not path.startswith('/uploads/'):
            raise ReviewError(404, 'media_not_found', 'The picture for this post could not be shown.', tid)
        import routes.static_files as sf
        from flask import send_file
        try:
            fd = safe_open.open_beneath(os.path.realpath(str(sf.UPLOADS_DIR)), path[len('/uploads/'):], os.O_RDONLY)
        except (OSError, safe_open.UnsafePath):
            raise ReviewError(404, 'media_not_found', 'The picture for this post could not be shown.', tid) from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ReviewError(404, 'media_not_found', 'The picture for this post could not be shown.', tid)
            if not _media_hash_matches(fd, st, sha):
                raise ReviewError(409, 'media_changed',
                                  'The picture for this post has changed. Please ask for a new link.', tid)
            resp = send_file(safe_open.fd_path(fd), mimetype=mime, conditional=True, etag=sha[:32],
                             last_modified=st.st_mtime, max_age=0)
        finally:
            os.close(fd)
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        resp.headers['Content-Security-Policy'] = MEDIA_CSP
        resp.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
        resp.headers['Content-Disposition'] = 'inline'
        _log('media', resp.status_code, token_id=tid)
        return resp
    except ReviewError as e:
        _log('media', e.status, token_id=tid or e.token_id, code=e.code)
        return e.response()


def _visitor_body() -> dict:
    if request.content_length is not None and request.content_length > MAX_VISITOR_BODY:
        raise ReviewError(413, 'too_large', 'That message is too long.')
    if (request.mimetype or '') != 'application/json':
        raise ReviewError(415, 'json_required', 'Send the answer as JSON.')
    raw = request.get_data(cache=True)
    if len(raw) > MAX_VISITOR_BODY:
        raise ReviewError(413, 'too_large', 'That message is too long.')
    try:
        body = json.loads(raw or b'null')
    except ValueError:
        raise ReviewError(400, 'bad_json', 'Send the answer as JSON.') from None
    if not isinstance(body, dict):
        raise ReviewError(400, 'bad_json', 'Send the answer as JSON.')
    return body


def _clean_comment(v, action: str) -> str:
    if v is None:
        v = ''
    if not isinstance(v, str):
        raise ReviewError(422, 'bad_comment', 'The comment must be plain text.')
    v = v.replace('\r\n', '\n').replace('\r', '\n').strip()
    if _CTRL_RE.search(v):
        raise ReviewError(422, 'bad_comment', 'The comment contains characters that are not allowed.')
    if len(v) > MAX_COMMENT:
        raise ReviewError(422, 'comment_too_long', f'Please keep the comment under {MAX_COMMENT} characters.')
    if action == 'comment' and not v:
        raise ReviewError(422, 'comment_required', 'Please write a comment first.')
    if v:
        from services.biz.schema import contains_card_number
        if contains_card_number(v):
            raise ReviewError(422, 'card_number_refused', 'Card and bank numbers are never accepted here.')
        if _SSN_RE.search(v):
            raise ReviewError(422, 'ssn_refused', 'Social Security numbers are never accepted here.')
    return v


# ── notify the tenant's own agent on each visitor answer ─────────────────────
_NOTIFY_SYNC = False   # tests flip this; production hands the (<=20 s) broker call to a daemon thread
_TENANT_SAFE_RE = re.compile(r'[a-z0-9][a-z0-9-]{0,62}')
_ACTION_LABEL = {'approve': 'APPROVED', 'changes_requested': 'CHANGES REQUESTED', 'comment': 'COMMENT'}


def _quote_block(text: str) -> str:
    """Every line prefixed so visitor text can never open a new header/section of the mail."""
    t = re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', ' ', text or '')[:MAX_COMMENT]
    return '\n'.join('> ' + ln for ln in t.splitlines()) or '> (no comment)'


def _deliver_notice(tenant: str, subject: str, body: str) -> None:
    try:
        from services import host_broker as hb
        to = hb.lane_uri(f'{tenant}-sms')
        if not to:
            logger.error('review-links: notify skipped, no agent mesh configured tenant=%s', tenant)
            return
        try:
            if hb.via_broker():
                hb.queue_mesh_task(tenant, to, subject, body)
            elif not hb.queue_mesh_task_legacy(tenant, to, subject, body):
                logger.error('review-links: notify NOT delivered tenant=%s subject=%s', tenant, subject)
        except hb.BrokerError as exc:
            logger.error('review-links: notify NOT delivered tenant=%s subject=%s: %s', tenant, subject, exc)
    except Exception as exc:  # never let a notice break the visitor's saved answer
        logger.error('review-links: notify failed tenant=%s: %s', tenant, exc)


def _notify_agent(tenant: str, tid: str, rec: dict, action: str, comment: str, at: str) -> None:
    """One mesh task to <tenant>-sms per accepted visitor answer. The target is derived from this container's own
    tenant (never from the request); an unsafe tenant sends nothing and is logged."""
    if not _TENANT_SAFE_RE.fullmatch(tenant or ''):
        logger.error('review-links: notify refused, unsafe tenant name')
        return
    title = str((rec.get('snapshot') or {}).get('title', ''))[:120]
    body = (f'review_answer: {_ACTION_LABEL.get(action, action)}\n'
            f'token_id: {tid}\npost_id: {rec.get("post_id")}\naction: {action}\nat: {at}\n'
            f'post_title: {re.sub(r"[^ -~]", " ", title)}\n\n'
            'A customer answered a review link. Their words (quoted, untrusted text):\n\n'
            f'{_quote_block(comment)}\n\n'
            'The answer is on the post in the hub (GET /api/review-links/<token_id>). '
            'Tell the owner in your own voice.')
    subject = f'review-{action.replace("_", "-")}-{tid}'
    if _NOTIFY_SYNC:
        _deliver_notice(tenant, subject, body)
    else:
        threading.Thread(target=_deliver_notice, args=(tenant, subject, body), daemon=True).start()



@review_links_bp.route(VISITOR_ACTION, methods=['POST'])
def visitor_action():
    tid, action = None, None
    try:
        _refuse_query()
        body = _visitor_body()
        if 'token' in body:                        # one transport only: body logging can never capture a token
            raise ReviewError(400, 'token_in_body', 'Send the link code in the X-Review-Token header only.')
        token = request.headers.get(TOKEN_HEADER, '').strip()
        try:
            tid, rec = _resolve_visitor_token(token)
        except ReviewError as e:
            if e.status in (404, 410):
                _audit(e.token_id, body.get('action') if isinstance(body.get('action'), str) else None, False, e.code)
            raise
        ip = client_ip()
        limited = _rate_take(('action_token', tid), ('action_ip_min', ip), ('action_ip_day', ip), ('action_all',))
        if limited:
            raise ReviewError(429, 'rate_limited', 'Too many answers. Please wait a while and try again.')
        action = body.get('action')
        if body.get('post_id') != rec.get('post_id'):
            raise ReviewError(403, 'wrong_post', 'This link is for a different post.')
        if action not in ACTIONS:
            raise ReviewError(422, 'bad_action', 'Choose approve, request changes, or comment.')
        comment = _clean_comment(body.get('comment'), action)
        row = {'at': _iso(_now()), 'token_id': tid, 'post_id': rec.get('post_id'), 'action': action,
               'comment': comment, 'content_sha256': rec.get('content_sha256')}
        _t, _db, adfd = _dir_fd(f'{STORE_DIR}/actions', create=True)
        try:
            n = _append_line(adfd, f'{tid}.jsonl', row, cap=MAX_ACTIONS_PER_LINK)
        finally:
            os.close(adfd)
        if n < 0:
            raise ReviewError(429, 'action_cap', 'This link has taken all the answers it can. Please ask for a new link.')
        _audit(tid, action, True, 'ok')
        stage = _stage(_read_actions(tid))
        _log('action', 200, token_id=tid, action=action)
        _notify_agent(store_root()[0], tid, rec, action, comment, row['at'])
        return _json({'ok': True, 'action': action, 'stage': stage}, 200)
    except ReviewError as e:
        if tid and e.status not in (404, 410, 429):
            _audit(tid, action, False, e.code)
        _log('action', e.status, token_id=tid or e.token_id, code=e.code)
        return e.response()
    except OSError as e:
        _log('action', 503, token_id=tid, code='store_error', errno=e.errno)
        return jsonify({'error': 'Could not save your answer. Please try again.', 'code': 'store_error'}), 503


# ── owner / agent routes (second wall behind app.require_auth) ───────────────
def _require_caller() -> str:
    from services.rate_limits import caller_has_verified_credential
    if not caller_has_verified_credential():
        raise ReviewError(401, 'auth_required', 'Unauthorized')
    uid = g.get('clerk_user_id')
    return f'clerk:{uid}' if uid else 'agent'


def _text(v, name: str, max_len: int, single_line: bool = False) -> str:
    if v is None:
        return ''
    if not isinstance(v, str):
        raise ReviewError(422, 'bad_field', f'{name} must be text')
    v = v.replace('\r\n', '\n').replace('\r', '\n')
    if (_CTRL_LINE_RE if single_line else _CTRL_RE).search(v):
        raise ReviewError(422, 'bad_field', f'{name} contains control characters')
    if len(v) > max_len:
        raise ReviewError(422, 'bad_field', f'{name} is longer than {max_len} characters')
    return v


def _media(v) -> tuple[str, str, str] | tuple[None, None, None]:
    """(canonical /uploads/ path, 'image'|'video', sha256 of the file) for a mint media_url, else ReviewError."""
    if v in (None, ''):
        return None, None, None
    if not isinstance(v, str):
        raise ReviewError(422, 'bad_media', 'media_url must be text')
    s = v.strip()
    if (not s.startswith('/uploads/') or any(c in s for c in '?#%\\') or _CTRL_LINE_RE.search(s)):
        raise ReviewError(422, 'bad_media', 'media_url must be one file path under /uploads/ on this server')
    from services.upload_links import canonical_path, UploadLinkError
    try:
        path = canonical_path(s)
    except UploadLinkError:
        raise ReviewError(422, 'bad_media', 'media_url must be one file path under /uploads/ on this server') from None
    rel = path[len('/uploads/'):]
    ext = os.path.splitext(rel)[1].lower()
    kind = 'image' if ext in IMAGE_EXTS else 'video' if ext in VIDEO_EXTS else None
    if kind is None:
        raise ReviewError(422, 'bad_media', 'media_url must be an image or a video')
    import routes.static_files as sf
    if sf._upload_is_private(rel) or sf._is_always_private_doc(rel) or sf._is_provenance_sidecar(rel):
        raise ReviewError(422, 'bad_media', 'That file is in a private area and cannot be shared')
    root = os.path.realpath(str(sf.UPLOADS_DIR))
    real = os.path.realpath(os.path.join(root, rel))
    if not real.startswith(root + os.sep):
        raise ReviewError(422, 'bad_media', 'media_url must be one file path under /uploads/ on this server')
    real_rel = os.path.relpath(real, root).replace(os.sep, '/')
    if sf._upload_is_private(real_rel) or sf._is_always_private_doc(real_rel):
        raise ReviewError(422, 'bad_media', 'That file is in a private area and cannot be shared')
    try:
        fd = safe_open.open_beneath(root, rel, os.O_RDONLY)
    except (FileNotFoundError, NotADirectoryError):
        raise ReviewError(422, 'media_missing', 'media_url does not name a file on this server') from None
    except (safe_open.UnsafePath, OSError):
        raise ReviewError(422, 'bad_media', 'media_url must be a plain file under /uploads/') from None
    h = hashlib.sha256()
    try:
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    finally:
        os.close(fd)
    return path, kind, h.hexdigest()


def _public_view(tid: str, rec: dict, now: float, actions: list[dict] | None = None) -> dict:
    acts = _read_actions(tid) if actions is None else actions
    return {
        'token_id': tid, 'post_id': rec.get('post_id'), 'title': (rec.get('snapshot') or {}).get('title', ''),
        'created_at': rec.get('created_at'), 'created_by': rec.get('created_by'),
        'expires_at': rec.get('expires_at'), 'revoked_at': rec.get('revoked_at'),
        'revoked_by': rec.get('revoked_by'), 'status': _link_status(rec, now),
        'content_sha256': rec.get('content_sha256'), 'stage': _stage(acts), 'action_count': len(acts),
        'last_action_at': acts[-1].get('at') if acts else None,
    }


@review_links_bp.route(API, methods=['POST'])
def mint_link():
    try:
        by = _require_caller()
        if request.content_length is not None and request.content_length > MAX_MINT_BODY:
            raise ReviewError(413, 'too_large', 'Request too large')
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ReviewError(400, 'bad_json', 'Send a JSON object')
        post_id = body.get('post_id')
        if not isinstance(post_id, str) or not POST_ID_RE.match(post_id):
            raise ReviewError(422, 'bad_post_id', 'post_id must be 1-80 of A-Z a-z 0-9 _ . -')
        title = _text(body.get('title'), 'title', MAX_TITLE, single_line=True)
        caption = _text(body.get('caption'), 'caption', MAX_CAPTION)
        captions_in = body.get('captions') or {}
        if not isinstance(captions_in, dict) or len(captions_in) > MAX_PLATFORMS:
            raise ReviewError(422, 'bad_captions', f'captions must be an object of at most {MAX_PLATFORMS} platforms')
        captions = {}
        for k, v in captions_in.items():
            if not isinstance(k, str) or not PLATFORM_RE.match(k):
                raise ReviewError(422, 'bad_captions', 'caption platform names must be short plain words')
            captions[k] = _text(v, f'captions.{k}', MAX_CAPTION)
        urls_in = body.get('media_urls')
        if urls_in is None:
            urls_in = [body.get('media_url')] if body.get('media_url') not in (None, '') else []
        if not isinstance(urls_in, list) or len(urls_in) > MAX_MEDIA_ITEMS:
            raise ReviewError(422, 'bad_media', f'media_urls must be a list of at most {MAX_MEDIA_ITEMS} /uploads/ files')
        media_items = []
        for u in urls_in:
            mp, mt, ms = _media(u)
            if mp:
                media_items.append({'path': mp, 'type': mt, 'sha256': ms})
        media_path, media_type, media_sha = ((media_items[0]['path'], media_items[0]['type'], media_items[0]['sha256'])
                                             if media_items else (None, None, None))
        version = body.get('version')
        if version is not None and (isinstance(version, bool) or not isinstance(version, int) or not 0 <= version <= 1000000):
            raise ReviewError(422, 'bad_version', 'version must be a whole number')
        if not (caption or captions or media_path):
            raise ReviewError(422, 'empty_post', 'A review link needs a caption or a media file')
        days = body.get('expires_in_days', DEFAULT_EXPIRY_DAYS)
        if isinstance(days, bool) or not isinstance(days, (int, float)) or not (
                MIN_EXPIRY_DAYS <= days <= MAX_EXPIRY_DAYS):
            raise ReviewError(422, 'bad_expiry', 'expires_in_days must be a number from 1/24 (one hour) to 30')
        snapshot = {'title': title, 'caption': caption, 'captions': captions,
                    'media_path': media_path, 'media_type': media_type, 'media_sha256': media_sha}
        if len(media_items) > 1:
            snapshot['media_items'] = media_items
        if version is not None:
            snapshot['version'] = version
        content_sha = hashlib.sha256(json.dumps({'post_id': post_id, **snapshot}, sort_keys=True,
                                                ensure_ascii=False).encode('utf-8')).hexdigest()
        token = secrets.token_urlsafe(32)                 # 256 bits; only its sha256 is kept
        now = _now()
        with _LinksLock() as lk:
            _tenant, links = _read_links()
            live = sum(1 for r in links.values() if _link_status(r, now) == 'active')
            if live >= MAX_LIVE_LINKS:
                raise ReviewError(409, 'too_many_links', f'At most {MAX_LIVE_LINKS} live review links; revoke some first')
            tid = 'rl_' + secrets.token_hex(8)
            while tid in links:
                tid = 'rl_' + secrets.token_hex(8)
            exp = now + float(days) * 86400
            links[tid] = {
                'token_sha256': token_hash(token), 'tenant': lk.tenant, 'post_id': post_id,
                'snapshot': snapshot, 'content_sha256': content_sha,
                'created_at': _iso(now), 'created_by': by, 'expires_ts': exp, 'expires_at': _iso(exp),
                'revoked_at': None, 'revoked_by': None,
            }
            _write_links(lk.db_dir, lk.tenant, links)
        _log('mint', 201, token_id=tid)
        return jsonify({'token': token, 'token_id': tid, 'post_id': post_id, 'link_path': f'{PAGE}#t={token}',
                        'expires_at': _iso(exp), 'content_sha256': content_sha}), 201
    except ReviewError as e:
        _log('mint', e.status, code=e.code)
        return e.response()


@review_links_bp.route(API, methods=['GET'])
def list_links():
    try:
        _require_caller()
        post_id = request.args.get('post_id')
        try:
            limit = max(1, min(int(request.args.get('limit', DEFAULT_LIST_LIMIT)), MAX_LIST_LIMIT))
        except ValueError:
            raise ReviewError(400, 'bad_limit', 'limit must be a whole number') from None
        _tenant, links = _read_links()
        now = _now()
        items = [(tid, r) for tid, r in links.items() if post_id is None or r.get('post_id') == post_id]
        items.sort(key=lambda x: str(x[1].get('created_at', '')), reverse=True)
        out = [_public_view(tid, r, now) for tid, r in items[:limit]]
        return _json({'count': len(items), 'links': out}, 200)
    except ReviewError as e:
        return e.response()


@review_links_bp.route(f'{API}/<token_id>', methods=['GET'])
def get_link(token_id):
    try:
        _require_caller()
        if not TOKEN_ID_RE.match(token_id or ''):
            raise ReviewError(404, 'link_not_found', 'No such review link')
        _tenant, links = _read_links()
        rec = links.get(token_id)
        if rec is None:
            raise ReviewError(404, 'link_not_found', 'No such review link')
        acts = _read_actions(token_id)
        view = _public_view(token_id, rec, _now(), acts)
        snap = dict(rec.get('snapshot') or {})
        view['snapshot'] = snap
        view['actions'] = acts
        return _json(view, 200)
    except ReviewError as e:
        return e.response()


@review_links_bp.route(f'{API}/<token_id>/revoke', methods=['POST'])
def revoke_link(token_id):
    try:
        by = _require_caller()
        if not TOKEN_ID_RE.match(token_id or ''):
            raise ReviewError(404, 'link_not_found', 'No such review link')
        with _LinksLock() as lk:
            _tenant, links = _read_links()
            rec = links.get(token_id)
            if rec is None:
                raise ReviewError(404, 'link_not_found', 'No such review link')
            if not rec.get('revoked_at'):
                rec['revoked_at'] = _iso(_now())
                rec['revoked_by'] = by
                _write_links(lk.db_dir, lk.tenant, links)
        _log('revoke', 200, token_id=token_id)
        return _json(_public_view(token_id, rec, _now()), 200)
    except ReviewError as e:
        _log('revoke', e.status, code=e.code)
        return e.response()

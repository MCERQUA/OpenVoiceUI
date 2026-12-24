"""
What an upload to ``POST /api/upload`` must carry, and what one without a credential may still do.

The path is public in app.py's gate so that a canvas page whose 60 s Clerk token has lapsed can
still send a phone photo. The handler (routes/static_files.py) therefore decides here, BEFORE the
body is read, so a refused upload never reaches the disk.

A CREDENTIAL is whatever starts a chunked upload (routes/static_files.py
_chunk_start_credential): a Clerk session, the agent key, or an upload grant. With no sign-in
configured every caller has one ('open').

Without one:
  * always: at most ANON_MAX_FILE_BYTES per file and ANON_DAILY_BYTES per install per UTC day,
    nothing when less than 1 GB of disk would stay free, and nothing unless Origin or Referer is this
    install's own address;
  * UPLOAD_POST_AUTH=log (default): what passes those limits is stored, and logged;
  * UPLOAD_POST_AUTH=enforce: refused.

The log is uploads/.upload-post-auth.jsonl (a dot file: never served or listed), one line per
upload that had no credential: time, mode, outcome, reason, limit, page, size. No file name and
no content.
"""

import errno
import fcntl
import json
import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from flask import jsonify, request

from services.paths import DB_PATH
from services.safe_open import Anchored

logger = logging.getLogger(__name__)

MB = 1024 * 1024

ANON_MAX_FILE_BYTES = 25 * MB
ANON_DAILY_BYTES = 100 * MB
ANON_FREE_FLOOR_BYTES = 1024 * MB    # an amount, not a share: a big disk has plenty free at 95 % full
# A signed-in upload keeps the normal size limit; this is only what must stay free after it lands.
OWNER_FREE_FLOOR_BYTES = 50 * MB
# Multipart boundaries and part headers on top of the file itself (checked before the body is read).
_BODY_SLACK = 64 * 1024

# Next to the database: kept across restarts and container recreates, and not in the agent's folders.
BUDGET_FILE = Path(DB_PATH).parent / 'anon-upload-budget.json'
LOG_NAME = '.upload-post-auth.jsonl'
_LOG_MAX_BYTES = 5 * MB

# The grant routes/canvas.py and /api/uploads/grant set for a signed-in viewer. The browser sends it
# by itself, so a page that only does fetch('/api/upload', ...) needs no change. HttpOnly: no script
# reads it. No Domain: this host only. Path: the upload routes only (not the /api/uploads listing).
GRANT_COOKIE = 'ovu_upload_grant'
GRANT_COOKIE_PATH = '/api/upload'

SIGN_IN_MESSAGE = 'Please sign in again, your file is still here'
NO_ROOM_MESSAGE = 'There is no room left on the server. Please tell your assistant. Your file is still here'
DISK_LOW_MESSAGE = 'There is no room for new files right now. Please try again later.'


def post_auth_mode() -> str:
    value = (os.getenv('UPLOAD_POST_AUTH') or 'log').strip().lower()
    if value in ('log', 'enforce'):
        return value
    logger.warning('[upload-auth] UPLOAD_POST_AUTH=%r is not "log" or "enforce"; using "log"', value)
    return 'log'


def _bare_host(netloc: str) -> str:
    host = (netloc or '').strip().lower()
    for port in (':443', ':80'):
        if host.endswith(port):
            return host[:-len(port)]
    return host


def _netloc(url: str) -> str:
    try:
        return _bare_host(urlsplit(url or '').netloc)
    except ValueError:
        return ''


def own_address() -> bool:
    """True when Origin or Referer names this install. A browser sends Origin on every POST; a
    script can forge either, which is why the size, day and disk limits do not depend on it."""
    own = {_bare_host(request.host), _netloc(os.getenv('OVU_PUBLIC_BASE_URL', ''))} - {''}
    return any(_netloc(request.headers.get(h, '')) in own for h in ('Origin', 'Referer'))


def _refusal(status: int, code: str, message: str):
    body = {'error': message, 'code': code}
    if code in ('auth_required', 'not_from_this_site'):
        body['accepted_credentials'] = [
            'Authorization: Bearer <Clerk session JWT>', '__session cookie (Clerk)',
            'X-Agent-Key: <AGENT_API_KEY>', 'X-Upload-Grant header or upload grant cookie',
        ]
    return jsonify(body), status


def no_room():
    return _refusal(507, 'no_room', NO_ROOM_MESSAGE)


def is_disk_full(exc: OSError) -> bool:
    return exc.errno in (errno.ENOSPC, errno.EDQUOT)


def _page_address() -> str:
    """The page that sent the upload, without query, fragment, user info or an uploaded file's name."""
    try:
        parts = urlsplit(request.headers.get('Referer', ''))
    except ValueError:
        return ''
    if not parts.netloc:
        return ''
    path = '/uploads/...' if parts.path.startswith('/uploads/') else parts.path
    page = f'{parts.scheme}://{parts.netloc.rsplit("@", 1)[-1]}{path}'
    return ''.join(c for c in page if c.isprintable())[:200]


def _why_no_credential() -> str:
    """For the log only, never a grant."""
    found = []
    if request.headers.get('X-Agent-Key') is not None:
        found.append('agent-key-wrong')
    if request.headers.get('X-Upload-Grant') or request.cookies.get(GRANT_COOKIE):
        found.append('grant-expired-or-invalid')
    from services.auth import get_token_from_request, token_failure_reason
    try:
        token = get_token_from_request()
        if token:
            found.append('session-' + token_failure_reason(token))
    except Exception:                                   # noqa: BLE001 -- a log line, not a decision
        found.append('session-invalid')
    return ','.join(found) or 'no-credential'


def record(uploads_dir: Path, outcome: str, reason: str, limit: str = '') -> None:
    """One line about an upload that had no credential. Never fails the request."""
    entry = {
        'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'mode': post_auth_mode(),
        'outcome': outcome,                             # 'let_through' | 'refused'
        'reason': reason,                               # why it had no credential
        'limit': limit,                                 # the hard limit it hit, if any
        'page': _page_address(),
        'size': request.content_length or 0,
    }
    logger.warning('[upload-auth] no credential: %s', json.dumps(entry))
    try:
        log = Anchored(uploads_dir, uploads_dir / LOG_NAME)     # uploads/ is agent-writable: no-follow
        if log.exists() and log.stat().st_size > _LOG_MAX_BYTES:
            log.rename(uploads_dir / (LOG_NAME + '.1'))
        log.append_text(json.dumps(entry) + '\n', mode=0o666)
    except OSError as exc:
        logger.warning('[upload-auth] could not write the log: %s', exc)


def _charge_anonymous_day(nbytes: int) -> bool:
    """Count `nbytes` against today's total for callers without a credential. False when it does
    not fit, or when the count cannot be kept (fail closed)."""
    today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    try:
        BUDGET_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(f'{BUDGET_FILE}.lock', 'a', encoding='utf-8') as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                state = json.loads(BUDGET_FILE.read_text(encoding='utf-8'))
                used = int(state['bytes']) if state['day'] == today else 0
                unreadable = False
            except FileNotFoundError:
                used, unreadable = 0, False
            except (ValueError, KeyError, TypeError):
                logger.warning('[upload-auth] %s is unreadable; no more anonymous uploads today', BUDGET_FILE.name)
                used, unreadable = ANON_DAILY_BYTES, True
            fits = not unreadable and used + nbytes <= ANON_DAILY_BYTES
            if fits or unreadable:
                tmp = Path(f'{BUDGET_FILE}.tmp')
                tmp.write_text(json.dumps({'day': today, 'bytes': used + nbytes if fits else used}),
                               encoding='utf-8')
                os.replace(tmp, BUDGET_FILE)
            return fits
    except OSError as exc:
        logger.warning('[upload-auth] cannot keep the daily count: %s', exc)
        return False


def admit(credential, uploads_dir: Path):
    """None to go on, else the refusal to return. Call before the request body is read."""
    size = request.content_length
    if credential:
        try:
            free = shutil.disk_usage(str(uploads_dir)).free
        except OSError:
            return None                                 # cannot tell: a signed-in upload is not lost over it
        if free - (size or 0) < OWNER_FREE_FLOOR_BYTES:
            logger.warning('upload: refused, only %d MB free on the uploads disk', free // MB)
            return no_room()
        return None

    if not own_address():
        record(uploads_dir, 'refused', 'not-from-this-site')
        return _refusal(401, 'not_from_this_site', SIGN_IN_MESSAGE)
    reason = _why_no_credential()
    if post_auth_mode() == 'enforce':
        record(uploads_dir, 'refused', reason)
        return _refusal(401, 'auth_required', SIGN_IN_MESSAGE)

    try:
        free = shutil.disk_usage(str(uploads_dir)).free
    except OSError:
        free = 0                                        # cannot tell: nothing is taken without a credential
    streamed = (request.environ.get('wsgi.input_terminated')
                or 'chunked' in request.headers.get('Transfer-Encoding', '').lower())
    if size is None and streamed:                       # a body whose size nobody has said
        limit, status, code = 'no-length', 411, 'anon_no_length'
    elif (size := size or 0) > ANON_MAX_FILE_BYTES + _BODY_SLACK:
        limit, status, code = 'file-too-large', 413, 'anon_too_large'
    elif free - size < ANON_FREE_FLOOR_BYTES:
        limit, status, code = 'disk-low', 507, 'anon_disk_low'
    elif not _charge_anonymous_day(size):
        limit, status, code = 'daily-limit', 429, 'anon_daily_limit'
    else:
        record(uploads_dir, 'let_through', reason)
        return None
    record(uploads_dir, 'refused', reason, limit)
    return _refusal(status, code, DISK_LOW_MESSAGE if limit == 'disk-low' else SIGN_IN_MESSAGE)


def too_large_without_credential(uploads_dir: Path, file_size: int):
    """The per-file limit again, on the file itself (admit() could only see the whole body)."""
    if file_size <= ANON_MAX_FILE_BYTES:
        return None
    record(uploads_dir, 'refused', _why_no_credential(), 'file-too-large')
    return _refusal(413, 'anon_too_large', SIGN_IN_MESSAGE)

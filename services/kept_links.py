"""services/kept_links.py — non-expiring, individually withdrawable /uploads/ links.

A kept link opens ONE picture, audio or video file below UPLOADS_DIR without a
session and without an end time:

    /uploads/<path>?keep=<code>

The list is one JSON file beneath the runtime data folder (never inside
/uploads/), written atomically under an flock. Only the sha256 of each code is
stored; codes are compared with hmac.compare_digest. Every failure is closed:
an unreadable or damaged list, a changed size or sha256, a symlink, a withdrawn
entry, another path or a private area all refuse the read. Log lines never hold
the code.

Standard library only.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from services.paths import RUNTIME_DIR
from services.safe_open import UnsafePath, open_beneath

logger = logging.getLogger(__name__)

# One list for the whole server, beneath the runtime data folder (never /uploads/).
STATE_PATH = RUNTIME_DIR / 'kept-links.json'

CODE_BYTES = 32                    # secrets.token_urlsafe(32) -> 43 chars (>= 24)
MAX_STATE_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 10_000
MAX_NOTE_LENGTH = 500
_HASH_CACHE_MAX = 1024

# Positive list: pictures, audio and video only. No documents, no active text/svg.
MEDIA_EXTS = frozenset({
    # pictures
    '.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.bmp', '.ico',
    '.tif', '.tiff', '.heic', '.heif',
    # audio
    '.mp3', '.wav', '.ogg', '.m4a', '.flac', '.aac', '.opus', '.oga', '.aiff', '.aif',
    # video
    '.mp4', '.webm', '.mov', '.m4v', '.ogv', '.mkv', '.avi', '.mpeg', '.mpg',
})

# Mirrors routes/static_files.py so direct callers also get the built-in areas.
_BUILTIN_PRIVATE_PREFIXES = ('field-dock/', 'sms/', 'voice-clips/')
_ALWAYS_PRIVATE_DOC_EXTS = frozenset({'.pdf', '.docx', '.xlsx', '.csv', '.zip'})

_HEX64 = re.compile(r'^[0-9a-f]{64}$')
_CTRL = re.compile(r'[\x00-\x1f\x7f]')
_REQUIRED_FIELDS = frozenset({
    'id', 'code_sha256', 'path', 'size', 'sha256', 'created', 'note', 'withdrawn',
})

# (dev, inode, mtime_ns, ctime_ns, size) -> sha256 hex of the file bytes.
_HASH_CACHE: dict[tuple[int, int, int, int, int], str] = {}


class KeptLinkError(ValueError):
    """A kept link could not be made, read, withdrawn or verified."""

    def __init__(self, status: str, detail: str = ''):
        super().__init__(detail or status)
        self.status = status


def _now_iso(now=None) -> str:
    if isinstance(now, str) and now:
        return now
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(float(now), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def canonical_rel(path) -> str:
    """Validate a kept-link path and return its exact uploads-relative form."""
    if not isinstance(path, str):
        raise KeptLinkError('invalid-path', 'path must be a string')
    s = path.strip()
    if not s or '\x00' in s or '\\' in s or _CTRL.search(s):
        raise KeptLinkError('invalid-path', 'invalid path')
    if s.startswith('/uploads/'):
        s = s[len('/uploads/'):]
    elif s.startswith('/'):
        raise KeptLinkError('invalid-path', 'path must be relative or under /uploads/')
    if not s or s.endswith('/') or len(s) > 4096:
        raise KeptLinkError('invalid-path', 'invalid path')
    parts = s.split('/')
    if any((not p) or p in ('.', '..') or p.startswith('.') for p in parts):
        raise KeptLinkError('invalid-path', 'invalid path')
    return '/'.join(parts)


def is_media_path(rel: str) -> bool:
    if not isinstance(rel, str) or not rel:
        return False
    return os.path.splitext(rel)[1].lower() in MEDIA_EXTS


def _builtin_private(rel: str) -> bool:
    low = str(rel).replace('\\', '/').strip('/').lower() + '/'
    if any(low.startswith(p) for p in _BUILTIN_PRIVATE_PREFIXES):
        return True
    return os.path.splitext(str(rel).replace('\\', '/').strip().rstrip('. '))[1].lower() in _ALWAYS_PRIVATE_DOC_EXTS


def _is_forbidden(rel: str, is_private=None) -> bool:
    if _builtin_private(rel):
        return True
    if is_private is not None:
        try:
            if is_private(rel):
                return True
        except Exception:  # noqa: BLE001 - doubt means refused
            return True
    return False


def _state_path(state_path=None) -> Path:
    return Path(state_path) if state_path is not None else Path(STATE_PATH)


@contextmanager
def _locked(p: Path, exclusive: bool):
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        lock_path = p.with_name(p.name + '.lock')
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        raise KeptLinkError('list-unreadable', 'kept-links lock unavailable') from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    except OSError as exc:
        raise KeptLinkError('list-unreadable', 'kept-links lock failed') from exc
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _validate_entries(data) -> list[dict]:
    if not isinstance(data, list) or len(data) > MAX_ENTRIES:
        raise KeptLinkError('list-damaged', 'kept-links list is not a list')
    seen_ids: set[str] = set()
    seen_codes: set[str] = set()
    out: list[dict] = []
    for item in data:
        if not isinstance(item, dict) or set(item.keys()) != _REQUIRED_FIELDS:
            raise KeptLinkError('list-damaged', 'kept-links entry has wrong fields')
        ident = item.get('id')
        code_hash = item.get('code_sha256')
        path = item.get('path')
        size = item.get('size')
        file_hash = item.get('sha256')
        created = item.get('created')
        note = item.get('note')
        withdrawn = item.get('withdrawn')
        if not isinstance(ident, str) or not ident or len(ident) > 128 or _CTRL.search(ident):
            raise KeptLinkError('list-damaged', 'kept-links entry id invalid')
        if not isinstance(code_hash, str) or not _HEX64.fullmatch(code_hash):
            raise KeptLinkError('list-damaged', 'kept-links entry code hash invalid')
        try:
            rel = canonical_rel(path)
        except KeptLinkError as exc:
            raise KeptLinkError('list-damaged', 'kept-links entry path invalid') from exc
        if rel != path or not is_media_path(rel):
            raise KeptLinkError('list-damaged', 'kept-links entry path invalid')
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise KeptLinkError('list-damaged', 'kept-links entry size invalid')
        if not isinstance(file_hash, str) or not _HEX64.fullmatch(file_hash):
            raise KeptLinkError('list-damaged', 'kept-links entry sha256 invalid')
        if not isinstance(created, str) or not created:
            raise KeptLinkError('list-damaged', 'kept-links entry created invalid')
        if not isinstance(note, str) or len(note) > MAX_NOTE_LENGTH:
            raise KeptLinkError('list-damaged', 'kept-links entry note invalid')
        if withdrawn is not None and (not isinstance(withdrawn, str) or not withdrawn):
            raise KeptLinkError('list-damaged', 'kept-links entry withdrawn invalid')
        if ident in seen_ids or code_hash in seen_codes:
            raise KeptLinkError('list-damaged', 'kept-links entry duplicate')
        seen_ids.add(ident)
        seen_codes.add(code_hash)
        out.append(item)
    return out


def _read_entries_locked(p: Path) -> list[dict]:
    try:
        fd = os.open(str(p), os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise KeptLinkError('list-unreadable', 'kept-links list unreadable') from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_STATE_BYTES:
            raise KeptLinkError('list-damaged', 'kept-links list is not a sane file')
        chunks = []
        total = 0
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                break
            total += len(b)
            if total > MAX_STATE_BYTES:
                raise KeptLinkError('list-damaged', 'kept-links list too large')
            chunks.append(b)
    except KeptLinkError:
        raise
    except OSError as exc:
        raise KeptLinkError('list-unreadable', 'kept-links list read failed') from exc
    finally:
        os.close(fd)
    try:
        data = json.loads(b''.join(chunks).decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise KeptLinkError('list-damaged', 'kept-links list is not JSON') from exc
    return _validate_entries(data)


def _write_entries_locked(p: Path, entries: list[dict]) -> None:
    try:
        data = (json.dumps(entries, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f'.{p.name}.{secrets.token_hex(8)}.tmp')
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        os.close(fd)
        os.replace(tmp, p)
        dfd = os.open(str(p.parent), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError as exc:
        raise KeptLinkError('list-unwritable', 'kept-links list write failed') from exc


def _sha256_fd(fd: int) -> str:
    os.lseek(fd, 0, os.SEEK_SET)
    h = hashlib.sha256()
    while True:
        b = os.read(fd, 1 << 20)
        if not b:
            break
        h.update(b)
    return h.hexdigest()


def _public_entry(entry: dict) -> dict:
    return {
        'id': entry['id'],
        'path': entry['path'],
        'created': entry['created'],
        'withdrawn': entry['withdrawn'],
    }


def list_links(state_path=None) -> list[dict]:
    """Return public entries (never the code or any hash). Raises KeptLinkError if damaged."""
    p = _state_path(state_path)
    with _locked(p, exclusive=False):
        entries = _read_entries_locked(p)
    return [_public_entry(e) for e in entries]


def make_link(path, note: str = '', uploads_dir=None, *, is_private=None,
              state_path=None, now=None) -> dict:
    """Mint one kept link for an existing media file. Returns public entry plus 'code'."""
    rel = canonical_rel(path)
    if not is_media_path(rel):
        raise KeptLinkError('not-media', 'only picture, audio and video files are allowed')
    if _is_forbidden(rel, is_private):
        raise KeptLinkError('private', 'private areas and documents are not allowed')
    if note is None:
        note = ''
    if not isinstance(note, str) or len(note) > MAX_NOTE_LENGTH or _CTRL.search(note.replace('\n', '').replace('\t', '')):
        raise KeptLinkError('invalid-note', 'note must be a short text string')
    if uploads_dir is None:
        from services.paths import UPLOADS_DIR
        uploads_dir = UPLOADS_DIR

    try:
        fd = open_beneath(uploads_dir, rel)
    except FileNotFoundError as exc:
        raise KeptLinkError('missing', 'File not found') from exc
    except (UnsafePath, OSError) as exc:
        raise KeptLinkError('unsafe-path', 'path is not a plain regular file') from exc
    try:
        st1 = os.fstat(fd)
        try:
            digest = _sha256_fd(fd)
        except OSError as exc:
            logger.warning('kept-links: hash failed for %s', rel)
            raise KeptLinkError('hash-failed', 'Could not read file') from exc
        st2 = os.fstat(fd)
        if (st1.st_dev, st1.st_ino, st1.st_mtime_ns, st1.st_ctime_ns, st1.st_size) != \
           (st2.st_dev, st2.st_ino, st2.st_mtime_ns, st2.st_ctime_ns, st2.st_size):
            raise KeptLinkError('changed-during-check', 'File changed while reading')
        size = st2.st_size
    finally:
        os.close(fd)

    p = _state_path(state_path)
    created = _now_iso(now)
    with _locked(p, exclusive=True):
        entries = _read_entries_locked(p)
        existing_ids = {e['id'] for e in entries}
        existing_codes = {e['code_sha256'] for e in entries}
        for _ in range(16):
            ident = secrets.token_urlsafe(16)
            if ident not in existing_ids:
                break
        else:
            raise KeptLinkError('unavailable', 'could not allocate id')
        for _ in range(16):
            code = secrets.token_urlsafe(CODE_BYTES)
            code_hash = hashlib.sha256(code.encode('utf-8')).hexdigest()
            if code_hash not in existing_codes:
                break
        else:
            raise KeptLinkError('unavailable', 'could not allocate code')
        entry = {
            'id': ident,
            'code_sha256': code_hash,
            'path': rel,
            'size': size,
            'sha256': digest,
            'created': created,
            'note': note,
            'withdrawn': None,
        }
        entries.append(entry)
        _write_entries_locked(p, entries)
    out = _public_entry(entry)
    out['code'] = code
    return out


def withdraw_link(ident, state_path=None, now=None) -> dict | None:
    """Mark one entry withdrawn. None when no such id. Raises KeptLinkError on damaged list."""
    if not isinstance(ident, str) or not ident.strip():
        raise KeptLinkError('invalid-id', 'id must be a non-empty string')
    p = _state_path(state_path)
    with _locked(p, exclusive=True):
        entries = _read_entries_locked(p)
        found = None
        for e in entries:
            if e['id'] == ident:
                found = e
                break
        if found is None:
            return None
        if found['withdrawn'] is None:
            found['withdrawn'] = _now_iso(now)
            _write_entries_locked(p, entries)
        return _public_entry(found)


def _cache_put(key, digest: str) -> None:
    if len(_HASH_CACHE) >= _HASH_CACHE_MAX:
        _HASH_CACHE.clear()
    _HASH_CACHE[key] = digest


def verify(code, path: str, uploads_dir, *, is_private=None, state_path=None) -> str:
    """Check a kept-link code for one request path. Returns 'ok' or a refusal status.

    Never raises and never puts the code in a log line.
    """
    try:
        if code is None:
            return 'absent'
        if not isinstance(code, str) or not code:
            return 'malformed'
        try:
            rel = canonical_rel(path)
        except KeptLinkError:
            return 'path-invalid'
        if rel != path:
            return 'path-invalid'   # the file served is the name as asked for: 'pic.jpg ' is not 'pic.jpg'
        if not is_media_path(rel):
            return 'not-media'
        if _is_forbidden(rel, is_private):
            return 'private'
        p = _state_path(state_path)
        try:
            with _locked(p, exclusive=False):
                entries = _read_entries_locked(p)
        except KeptLinkError as exc:
            logger.warning('kept-links: list refused (%s)', exc.status)
            return 'list-refused'
        presented = hashlib.sha256(code.encode('utf-8')).hexdigest()
        matches = []
        for e in entries:
            if hmac.compare_digest(e['code_sha256'], presented):
                matches.append(e)
        if not matches:
            return 'unknown'
        if len(matches) != 1:
            logger.warning('kept-links: list refused (duplicate code match)')
            return 'list-refused'
        entry = matches[0]
        if entry['withdrawn'] is not None:
            return 'withdrawn'
        if entry['path'] != rel:
            return 'path-mismatch'
        if _is_forbidden(entry['path'], is_private):
            return 'private'
        try:
            fd = open_beneath(uploads_dir, rel)
        except FileNotFoundError:
            return 'missing'
        except (UnsafePath, OSError):
            logger.warning('kept-links: refused non-plain path %s', rel)
            return 'unsafe-path'
        try:
            st1 = os.fstat(fd)
            if st1.st_size != entry['size']:
                return 'changed'
            key = (st1.st_dev, st1.st_ino, st1.st_mtime_ns, st1.st_ctime_ns, st1.st_size)
            got = _HASH_CACHE.get(key)
            if got is None:
                try:
                    got = _sha256_fd(fd)
                except OSError:
                    logger.warning('kept-links: hash failed for %s', rel)
                    return 'hash-failed'
                st2 = os.fstat(fd)
                key2 = (st2.st_dev, st2.st_ino, st2.st_mtime_ns, st2.st_ctime_ns, st2.st_size)
                if key2 != key or st2.st_size != entry['size']:
                    logger.warning('kept-links: file changed during hash for %s', rel)
                    return 'changed-during-check'
                _cache_put(key, got)
            else:
                st2 = os.fstat(fd)
                key2 = (st2.st_dev, st2.st_ino, st2.st_mtime_ns, st2.st_ctime_ns, st2.st_size)
                if key2 != key:
                    logger.warning('kept-links: file changed during check for %s', rel)
                    return 'changed-during-check'
            if not hmac.compare_digest(got, entry['sha256']):
                return 'changed'
            return 'ok'
        finally:
            os.close(fd)
    except Exception as exc:  # noqa: BLE001 - any doubt is a refusal
        logger.warning('kept-links: check failed (%s)', type(exc).__name__)
        return 'error'


def kept_query(code: str) -> str:
    return 'keep=' + quote(str(code), safe='')

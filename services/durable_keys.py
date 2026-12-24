"""Server signing keys that survive a container recreate, one set per instance.

Why: a key kept in PRIVATE_DIR (<runtime>/.server-private) lives on the container's
writable layer on a hosted install, where /app/runtime itself is not a volume, only
its subdirectories are. Every recreate (every image roll) minted a fresh
upload-grant.key, so every owner's /uploads/ media cookie and every page-embedded
upload grant stopped verifying at once and media 401'd until a re-mint.

Where: the instance's durable db dir (dirname of OVUI_DB_PATH), the same dir that
already holds usage.db, business.db, staff-surface.key and review-links/*.key. It is
mounted into the OpenVoiceUI container only: the agent's container mounts uploads/,
canvas-pages/, transcripts/ and the music dirs, never the db dir. Inside it the keys
sit in a 0700 subdirectory owned by the server's uid, each file 0600, so the
terminal's sandbox user (which shares the container) cannot read them either.

Every access is no-follow and fd-anchored (services/safe_open): the db dir is
group/other-writable on hosted installs, so a name-based open could be redirected by
a swapped-in directory between check and use. The one link that is followed is the db
dir itself (an operator may keep the data elsewhere). Nothing owned by another uid, or
readable by anyone else, is ever trusted: such a key file is renamed aside and a new
key is made; such a key folder is refused, and serving_key() then signs with a key held
in memory, so media keeps loading until the folder is moved away.

When OVUI_DB_PATH is unset (a host or single-container install, where /app/runtime is
itself persistent) the keys stay in PRIVATE_DIR exactly as before.

Upgrade: the first call after upgrade finds no durable key. If this same container
still holds the old PRIVATE_DIR key, it is adopted (no cookie is invalidated by the
code change itself); otherwise a new random key is created once. Every later call, in
any process, reads the same bytes.

How a key gets into place: it is written to a temporary file in the same folder,
fsynced, and only then given its name with os.link, which never overwrites (the first
one wins). A full disk or a killed process therefore leaves no half-written key under
that name. An empty or malformed file that is there anyway counts as "no key": under a
lock, and after reading it again, it is renamed aside (kept, never deleted) and a new
key is linked in. A well-formed key is never replaced.
"""

import errno
import fcntl
import logging
import os
import re
import secrets
import stat
import threading
from contextlib import contextmanager
from pathlib import Path

from services import safe_open

logger = logging.getLogger(__name__)

KEYS_SUBDIR = '.server-keys'
# Exactly what secrets.token_hex(32) writes, here and in every earlier version of the upload key. Anything else
# (empty, cut short, zero-filled after a power loss) is not a key and nothing is signed with it.
_KEY_RE = re.compile(rb'[0-9a-f]{64}')
_NO_HARD_LINKS = (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS)

_held = {}          # (db dir, key name) -> the key this process signs with
_warned = set()     # the same, once the fallback has been logged
_held_lock = threading.Lock()


class KeyUnavailable(RuntimeError):
    """The key store exists but is unsafe or unreadable; nothing is signed with a guess."""


def durable_root():
    """The durable db dir, or None when this install has none (keys then stay in PRIVATE_DIR)."""
    db = (os.getenv('OVUI_DB_PATH') or '').strip()
    if not db:
        return None
    return Path(os.path.dirname(db) or '.')


def key_dir() -> Path:
    """Where keys live for this instance (for tests and diagnostics; access goes through fds)."""
    root = durable_root()
    if root is None:
        from services.private_dir import private_dir
        return private_dir()
    return root / KEYS_SUBDIR


def _private_dir_fd() -> int:
    root = durable_root()
    if root is None:
        from services.private_dir import private_dir
        return os.open(str(private_dir()), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    root = Path(os.path.realpath(root))     # a linked db dir is fine; everything below it stays no-follow
    root.mkdir(parents=True, exist_ok=True)
    try:
        fd = safe_open.open_dir_beneath(root, KEYS_SUBDIR, create=True, dir_mode=0o700)
    except safe_open.UnsafePath as e:
        raise KeyUnavailable(f'key dir is not a plain directory: {e}') from None
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid():
            raise KeyUnavailable(f'key dir is owned by uid {st.st_uid}, not {os.geteuid()}')
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _well_formed(raw) -> bool:
    return raw is not None and _KEY_RE.fullmatch(raw) is not None


def _private(st) -> bool:
    return st.st_uid == os.geteuid() and not st.st_mode & 0o077


def _read_owned(dfd: int, name: str):
    """The key file's content, None when there is no file. b'' when there is one that is not a key: empty, or
    readable by others, or another user's (such a file is never read)."""
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        if stat.S_ISREG(st.st_mode) and not _private(st):
            return b''
        fd = safe_open.open_in_dir(dfd, name, os.O_RDONLY)
    except FileNotFoundError:
        return None
    except safe_open.UnsafePath as e:
        raise KeyUnavailable(f'{name}: {e}') from None
    try:
        if not _private(os.fstat(fd)):
            return b''
        return os.read(fd, 4096).strip()
    finally:
        os.close(fd)


def _legacy_bytes(legacy):
    """The old PRIVATE_DIR key if this container still has one (upgrade without recreate)."""
    if legacy is None:
        return None
    try:
        fd = os.open(str(legacy), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            return None
        raw = os.read(fd, 4096).strip()
        return raw if _well_formed(raw) else None
    finally:
        os.close(fd)


def _drop_temp(dfd: int, tmp: str) -> None:
    try:
        os.unlink(tmp, dir_fd=dfd)
    except OSError:
        pass                        # already renamed into place, or a leftover in the 0700 key folder


def _write_temp(dfd: int, name: str, data: bytes) -> str:
    """`data`, complete and on disk, under a temporary name next to `name`."""
    tmp = f'.{name}.tmp-{os.getpid()}-{secrets.token_hex(8)}'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
    try:
        try:
            os.fchmod(fd, 0o600)
            if not _private(os.fstat(fd)):  # else every new key would be moved aside again, without end
                raise KeyUnavailable('this storage does not keep a file private to the server')
            left = memoryview(data)
            while left:             # a filling disk can take only part of a write
                left = left[os.write(fd, left):]
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        _drop_temp(dfd, tmp)
        raise
    return tmp


@contextmanager
def _publish_lock(dfd: int, name: str):
    """One writer at a time per key, across processes and threads. The kernel drops it if the holder dies."""
    fd = os.open(f'.{name}.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                 0o600, dir_fd=dfd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _publish(dfd: int, name: str, legacy) -> None:
    """Put a complete key at `name`, unless a well-formed one is already there."""
    with _publish_lock(dfd, name):
        found = _read_owned(dfd, name)          # again: another process may have finished while we waited
        if _well_formed(found):
            return
        tmp = _write_temp(dfd, name, _legacy_bytes(legacy) or secrets.token_hex(32).encode('ascii'))
        try:
            if found is not None:
                aside = f'{name}.broken-{secrets.token_hex(4)}'
                os.rename(name, aside, src_dir_fd=dfd, dst_dir_fd=dfd)
                logger.warning('%s was not a usable key (empty, malformed, readable by others or another '
                               "user's): kept as %s, making a new one", name, aside)
            try:
                os.link(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
            except FileExistsError:
                pass                            # first one wins; the caller reads theirs
            except OSError as e:
                if e.errno not in _NO_HARD_LINKS:
                    raise
                # storage without hard links: we hold the lock and `name` is absent
                os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        finally:
            _drop_temp(dfd, tmp)
        try:
            os.fsync(dfd)
        except OSError as e:
            if e.errno not in (errno.EINVAL, errno.EBADF):
                raise


def durable_key(name: str, legacy=None) -> bytes:
    """This instance's key `name`, created once and identical in every process and across recreates."""
    if not name or '/' in name or name in ('.', '..'):
        raise ValueError(name)
    try:
        dfd = _private_dir_fd()
        try:
            raw = _read_owned(dfd, name)        # the normal path: no lock, nothing written
            if not _well_formed(raw):
                _publish(dfd, name, legacy)
                raw = _read_owned(dfd, name)
        finally:
            os.close(dfd)
    except OSError as e:                        # full disk, read-only folder, ...: the next call tries again
        raise KeyUnavailable(f'{name}: the key store cannot be used: {e}') from e
    if not _well_formed(raw):
        raise KeyUnavailable(f'{name} is unreadable')
    return raw


def serving_key(name: str, legacy=None) -> bytes:
    """durable_key(), but media never stops loading: while the store cannot be used safely, this process signs with
    the key it read last, or with a new one held in memory only. Nothing from a refused store is used."""
    slot = (str(durable_root()), name)
    try:
        key = durable_key(name, legacy)
    except KeyUnavailable as e:
        with _held_lock:
            if slot not in _warned:
                _warned.add(slot)
                logger.error('%s: the key store in %s cannot be used (%s). Signing with a key held in memory: media '
                             'links will not survive a restart until this is repaired.', name, slot[0], e)
            return _held.setdefault(slot, secrets.token_hex(32).encode('ascii'))
    with _held_lock:
        _held[slot] = key
    return key

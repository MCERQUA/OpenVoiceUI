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
a swapped-in directory between check and use. A subdirectory or key file that is not
owned by this uid, or is readable by anyone else, is refused, never trusted.

When OVUI_DB_PATH is unset (a host or single-container install, where /app/runtime is
itself persistent) the keys stay in PRIVATE_DIR exactly as before.

Upgrade: the first call after upgrade finds no durable key. If this same container
still holds the old PRIVATE_DIR key, it is adopted (no cookie is invalidated by the
code change itself); otherwise a new random key is created, once, with O_EXCL so
concurrent workers agree. Every later call, in any process, reads the same bytes.
"""

import errno
import os
import secrets
import stat
import time
from pathlib import Path

from services import safe_open

KEYS_SUBDIR = '.server-keys'
_MIN_KEY_BYTES = 32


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


def _read_owned(dfd: int, name: str):
    """Key bytes, b'' while another worker is still writing them, None when absent."""
    try:
        fd = safe_open.open_in_dir(dfd, name, os.O_RDONLY)
    except FileNotFoundError:
        return None
    except safe_open.UnsafePath as e:
        raise KeyUnavailable(f'{name}: {e}') from None
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise KeyUnavailable(f'{name} is not a 0600 file owned by this uid')
        return safe_open.read_fd(fd, 4096).strip()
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
        return raw if len(raw) >= _MIN_KEY_BYTES else None
    finally:
        os.close(fd)


def durable_key(name: str, legacy=None) -> bytes:
    """This instance's key `name`, created once and identical in every process and across recreates."""
    if not name or '/' in name or name in ('.', '..'):
        raise ValueError(name)
    dfd = _private_dir_fd()
    try:
        for _ in range(50):
            raw = _read_owned(dfd, name)
            if raw is not None and len(raw) >= _MIN_KEY_BYTES:
                return raw
            if raw is None:
                try:
                    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                 0o600, dir_fd=dfd)
                except FileExistsError:
                    continue
                with os.fdopen(fd, 'wb') as fh:
                    fh.write(_legacy_bytes(legacy) or secrets.token_hex(32).encode('ascii'))
                    fh.flush()
                    os.fsync(fh.fileno())
                try:
                    os.fsync(dfd)
                except OSError as e:
                    if e.errno not in (errno.EINVAL, errno.EBADF):
                        raise
                continue
            time.sleep(0.02)        # another worker is between create and write
    finally:
        os.close(dfd)
    raise KeyUnavailable(f'{name} is unreadable')

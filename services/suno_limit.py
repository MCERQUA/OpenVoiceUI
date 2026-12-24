"""Side duties of the song limit (routes/suno.py): the one-process check, the server's own song
count, the host alarm and the count of what the repeat rule would have refused.
"""

import fcntl
import hashlib
import json
import logging
import os
import re
import stat
import threading
from datetime import datetime, timedelta, timezone

from services import private_dir
from services.safe_open import Anchored

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# One server process. The limit's lock and reservations live in one process's memory.
# Every server process holds one lock file in the server-private folder for as long as it lives;
# the kernel drops the lock when the process dies, so nothing stale is left to clean up.
# ---------------------------------------------------------------------------
_SLOTS = 8
_slot_lock = threading.Lock()
_slot = {'pid': None, 'dir': None, 'index': None, 'fd': None}


def _open_lock(path: str) -> int:
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def _try_lock(fd: int) -> bool:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def server_processes() -> int:
    """How many live server processes (this one included). Raises when that cannot be told."""
    with _slot_lock:
        folder = str(private_dir.private_subdir('suno-limit'))
        gate = _open_lock(os.path.join(folder, 'gate'))
        try:
            fcntl.flock(gate, fcntl.LOCK_EX)
            if _slot['pid'] != os.getpid() or _slot['dir'] != folder:   # first call, or a forked worker
                _slot.update(pid=None, dir=None, index=None, fd=None)
                for i in range(_SLOTS):
                    fd = _open_lock(os.path.join(folder, f'process-{i}'))
                    if _try_lock(fd):
                        _slot.update(pid=os.getpid(), dir=folder, index=i, fd=fd)
                        break
                    os.close(fd)
                if _slot['fd'] is None:
                    return _SLOTS + 1
            count = 1
            for i in range(_SLOTS):
                if i == _slot['index']:
                    continue
                fd = _open_lock(os.path.join(folder, f'process-{i}'))
                try:
                    if not _try_lock(fd):
                        count += 1
                finally:
                    os.close(fd)      # closing drops a lock this probe just took
            return count
        finally:
            os.close(gate)


# ---------------------------------------------------------------------------
# The server's own song count. The song log sits in a folder the agent can write, so it can be
# emptied. This copy sits in a folder mounted from the host for this account only (COUNT_DIR), so
# that a container recreate keeps it; the limit uses the larger of the two. Without such a mount the
# limit cannot be checked. Used only with a switch on. The caller holds routes/suno.py's _guard_lock.
# ---------------------------------------------------------------------------
COUNT_FILE = 'songs.json'
COUNT_KEEP_S = 2 * 86400     # how old a song can be and still matter
COUNT_KEEP_ROWS = 2000       # above this, rows that no longer count are dropped; one that counts never is
COUNT_AHEAD_S = 300          # a log row dated further past the clock than this never enters the count
COUNT_TEXT_MAX = 128         # a longer string from the song log is kept as its hash
COUNT_DIR = '/app/suno-count'
MOUNTINFO = '/proc/self/mountinfo'
_unsaved: list = []      # rows that could not be written yet; still counted, written with the next save
_replaced: set = set()   # rows an unwritten row takes the place of: one order stays one row


class NotKept(OSError):
    """The count folder is not one that survives a container recreate."""


def count_dir() -> str:
    """The count folder, proven to be its own mount (not memory) and this server's. Raises NotKept."""
    folder = os.path.normpath(os.environ.get('SUNO_COUNT_DIR') or COUNT_DIR)
    try:
        kind = None
        with open(MOUNTINFO, encoding='utf-8', errors='replace') as f:
            for line in f:
                left, sep, right = line.partition(' - ')
                parts = left.split()
                if sep and len(parts) > 4 and parts[4].replace('\\040', ' ') == folder:
                    kind = right.split()[0]      # a later mount lies on top
        if kind in (None, 'tmpfs', 'ramfs'):
            raise NotKept(f'{folder} is not mounted from the host')
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            st = os.fstat(fd)
            if st.st_uid != os.geteuid():
                raise NotKept(f'{folder} is owned by uid {st.st_uid}, not {os.geteuid()}')
            if stat.S_IMODE(st.st_mode) != 0o700:
                os.fchmod(fd, 0o700)
        finally:
            os.close(fd)
    except NotKept:
        raise
    except OSError as exc:
        raise NotKept(f'{folder}: {type(exc).__name__}') from None
    return folder


def kept() -> bool:
    try:
        count_dir()
        return True
    except NotKept:
        return False


def _count_path() -> str:
    return os.path.join(count_dir(), COUNT_FILE)


def short(text: str) -> str:
    """A string as the count holds it. A long one becomes a hash of all of it, so two different ids
    stay two and one id stays one; shortening a second time changes nothing."""
    if len(text) <= COUNT_TEXT_MAX:
        return text
    return 'long-' + hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()


def _count_row(r: dict) -> dict:
    """tid = the song's id in the song log (task_id is the reservation). open = the order has no outcome
    yet. seen = the clock's time when this row was first found dated later than the clock.
    failed = the provider itself answered that the song was not made."""
    return {'ts': float(r['ts']), 'op': short(str(r['op'])), 'task_id': short(str(r['task_id'])),
            'rfp': short(str(r['rfp'])), 'tid': short(str(r.get('tid') or '')), 'open': bool(r.get('open')),
            'seen': float(r.get('seen') or 0), 'failed': bool(r.get('failed'))}


def _count_read(now: float) -> list:
    """No file = nothing counted yet. Raises OSError or ValueError when the file cannot be trusted."""
    try:
        fd = os.open(_count_path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        rows = []
    else:
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError('the song count is not a plain file')
            with os.fdopen(fd, 'rb', closefd=False) as f:
                data = f.read()
        finally:
            os.close(fd)
        try:
            rows = [_count_row(r) for r in json.loads(data)]
        except (ValueError, TypeError, KeyError, AttributeError):
            if now - st.st_mtime <= COUNT_KEEP_S:
                raise ValueError('the song count file is damaged')
            rows = []          # too old to hold a song that still counts
    rows = [r for r in rows if r['task_id'] not in _replaced]
    return _count_trim(now, list({r['task_id']: r for r in rows + _unsaved}.values()))


def _count_trim(now: float, rows: list) -> list:
    """Only a list that is too long is cut, and only rows too old to count go, oldest first. A row dated
    later than the clock is as old as the moment it was first seen. The song log can add rows here, so
    a cut by position would let it push out the songs the server counted itself."""
    over = len(rows) - COUNT_KEEP_ROWS
    if over <= 0:
        return rows
    age = {r['task_id']: now - (r['seen'] if r['ts'] > now and r['seen'] else r['ts']) for r in rows}
    old = sorted((t for t in age if age[t] > COUNT_KEEP_S), key=age.get, reverse=True)
    drop = set(old[:over])
    return [r for r in rows if r['task_id'] not in drop]


def _count_save(rows: list) -> None:
    path = _count_path()
    tmp = f'{path}.{os.getpid()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(rows, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _unsaved.clear()
    _replaced.clear()


def count_check(now: float, logged=()) -> list:
    """Asked before money is spent: the counted songs, after proving the count can be written.
    Songs the log holds and the count does not (made before a switch went on) are taken in, so that
    emptying the log later gives nothing back. A line torn by a crash has no id and is not taken in.
    Nor is a row dated more than COUNT_AHEAD_S past the clock: the log is agent-writable, and such a row
    would stay in the count until its date. (It still counts from the log while it is there.)
    Raises ValueError when there are more songs than the count can hold: nothing is left out in silence."""
    rows = _count_read(now)
    have = {r['task_id'] for r in rows} | {r['tid'] for r in rows if r['tid']}
    for r in logged:
        tid = short(r['task_id'])
        if (tid not in have and not r['task_id'].startswith('broken-')
                and now - COUNT_KEEP_S <= r['ts'] <= now + COUNT_AHEAD_S):
            have.add(tid)
            rows.append(_count_row(r))
    rows = _count_trim(now, rows)
    if len(rows) > COUNT_KEEP_ROWS:
        raise ValueError('more songs than the count can hold')
    for r in rows:
        if r['ts'] > now and not 0 < r['seen'] <= now:
            r['seen'] = now
    _count_save(rows)
    return rows


def count_time(ts: float, seen: float, now: float) -> float:
    """When a row counts. One dated later than the clock (the clock was set back, or it had jumped
    ahead) counts as made now for 24 h from when that was first seen, then on its own date only."""
    if ts <= now or not seen:
        return min(ts, now)
    return now if now - seen < 86400 else ts


def count_cut_off(now: float, live) -> int:
    """Orders that have no outcome and belong to no running request: the process died while the
    provider had them. They stay counted. Returns how many were found."""
    rows = _count_read(now)
    cut = [r for r in rows if r['open'] and r['task_id'] not in live]
    for r in cut:
        r.update(task_id='unclear-' + r['task_id'], open=False)
    if cut:
        _count_save(rows)
    return len(cut)


def count_add(now: float, row: dict, replaces: str = '') -> bool:
    """A song was ordered or bought. A row with the same task_id (or `replaces`) is replaced.
    Never raises; False = not written (kept in memory until it can be)."""
    row = _count_row(row)
    drop = {row['task_id'], short(replaces)}
    _unsaved[:] = [r for r in _unsaved if r['task_id'] not in drop]
    try:
        _count_save([r for r in _count_read(now) if r['task_id'] not in drop] + [row])
        return True
    except Exception as exc:
        _unsaved.append(row)
        if replaces and short(replaces) != row['task_id']:
            _replaced.add(short(replaces))
        logger.error(f'Suno limit: the song count could not be written: {type(exc).__name__}')
        return False


def count_failed(now: float, tid: str) -> bool:
    """The provider answered that this song was not made. Never raises. False: no counted row has this
    id yet, or the mark could not be written (the song stays counted)."""
    try:
        rows = _count_read(now)
        mine = [r for r in rows if short(tid) in (r['tid'], r['task_id'])]
        hit = [r for r in mine if not r['failed']]
        for r in hit:
            r['failed'] = True
        if hit:
            _count_save(rows)
        return bool(mine)
    except Exception as exc:
        logger.error(f'Suno limit: a failed song could not be marked in the count: {type(exc).__name__}')
        return False


def count_not_given_back(now: float, tids) -> list:
    """Of these song ids, those the count has not marked failed."""
    done = {i for r in _count_read(now) if r['failed'] for i in (r['tid'], r['task_id']) if i}
    return [t for t in tids if short(t) not in done]


def given_back(rows: list, cap: int) -> set:
    """Ids of the failed songs that leave the count: at most `cap` of them for each UTC day."""
    ids, per_day = set(), {}
    for r in sorted((r for r in rows if r['failed']), key=lambda r: r['ts']):
        day = int(r['ts'] // 86400)
        per_day[day] = per_day.get(day, 0) + 1
        if per_day[day] <= cap:
            ids.update(i for i in (r['task_id'], r['tid']) if i)
    return ids


def count_forget(now: float, task_id: str) -> None:
    """An order the provider certainly did not take. Never raises; not written = it stays counted."""
    _unsaved[:] = [r for r in _unsaved if r['task_id'] != task_id]
    try:
        rows = _count_read(now)
        _count_save([r for r in rows if r['task_id'] != task_id])
    except Exception as exc:
        logger.error(f'Suno limit: a refused order could not be taken out of the count: {type(exc).__name__}')


# ---------------------------------------------------------------------------
# Alarm to the host: one row per event type and UTC hour, never one per song. The host's
# scripts/suno-spend-guard.py scan reads these files and sends the message.
# ---------------------------------------------------------------------------
ALARM_KINDS = ('guard-fault', 'log-unreadable', 'log-unwritable', 'processes', 'count-unusable',
               'count-not-kept', 'answer-unclear', 'order-cut-off')
_alarm_lock = threading.Lock()
_alarm_logged: set = set()
_alarm_sent: set = set()


def _append(opener) -> bool:
    try:
        opener()
        return True
    except (OSError, ValueError):
        return False


def alarm(kind: str, tenant: str, now: float, music_dir) -> None:
    """Never raises. Written to two places so that one broken folder does not silence it."""
    try:
        hour = datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%dT%H')
        key = (kind, tenant, hour)
        with _alarm_lock:
            if key not in _alarm_logged:
                _alarm_logged.add(key)
                logger.error(f'Suno limit ALARM {kind} tenant={tenant} hour={hour}')
            if key in _alarm_sent:
                return
            data = '\n' + json.dumps({'type': kind, 'hour': hour, 'tenant': tenant}) + '\n'

            def beside_songs():
                with Anchored(music_dir, music_dir / 'suno-guard-alarm.jsonl').open('a') as f:
                    f.write(data)

            def shared():
                # This account's own folder, mounted from the host. The host names the account by the
                # folder, not by anything written here.
                folder = os.environ.get('SUNO_ALARM_DIR') or '/app/suno-alarms'
                name = re.sub(r'[^a-z0-9_-]', '_', tenant.lower()) or 'unknown'
                fd = os.open(os.path.join(folder, name + '.jsonl'),
                             os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
                with os.fdopen(fd, 'a') as f:
                    try:
                        os.fchmod(f.fileno(), 0o644)     # the host reads it, whatever the umask
                    except OSError:
                        pass
                    f.write(data)

            results = [_append(beside_songs), _append(shared)]
            if any(results):
                _alarm_sent.add(key)
    except Exception as exc:
        logger.error(f'Suno limit: alarm {kind} could not be raised: {type(exc).__name__}')


# ---------------------------------------------------------------------------
# Repeat rule, counting only: for two weeks from the first song, how many songs it would have
# refused. The file holds numbers and dates only. The request ids used to match stay in memory.
# ---------------------------------------------------------------------------
TALLY_DAYS = 14
TALLY_FILE = 'suno-repeat-tally.jsonl'
TALLY_MAX = 64 * 1024        # fourteen days of numbers are far smaller; the folder is agent-writable
_tally_lock = threading.Lock()
_taken: list = []       # [(epoch, request id)] of accepted songs, this process only


def tally_took(now: float, rid: str, window: float) -> None:
    with _tally_lock:
        _taken[:] = [(t, r) for t, r in _taken if 0 <= now - t <= window]
        _taken.append((now, rid))


def tally_look(now: float, rid: str, limit: int, window: float, music_dir) -> None:
    """Never raises; a count that cannot be kept changes nothing for the caller."""
    try:
        today = datetime.fromtimestamp(now, timezone.utc).date()
        log = Anchored(music_dir, music_dir / TALLY_FILE)
        with _tally_lock:
            would = sum(1 for t, r in _taken if r == rid and 0 <= now - t <= window) >= limit
            try:
                with log.open('rb') as f:
                    data = f.read(TALLY_MAX + 1)
                if len(data) > TALLY_MAX:
                    raise ValueError('the repeat count file is too long')
                tally = json.loads(data)
            except FileNotFoundError:
                tally = {'first_day': today.isoformat(),
                         'last_day': (today + timedelta(days=TALLY_DAYS - 1)).isoformat(),
                         'songs_looked_at': 0, 'would_refuse': 0, 'by_day': {}}
            if not tally['first_day'] <= today.isoformat() <= tally['last_day']:
                return
            day = tally['by_day'].setdefault(today.isoformat(), [0, 0])
            day[0] += 1
            day[1] += int(would)
            tally['songs_looked_at'] += 1
            tally['would_refuse'] += int(would)
            log.atomic_write_text(json.dumps(tally) + '\n')
    except Exception as exc:
        logger.debug(f'Suno limit: repeat count skipped: {type(exc).__name__}')

"""Song manager: own playlists, the "Other" pile, and delete / restore with nothing lost.

A song id is "<source>/<name on disk>", source = library | generated. Song files never
change folder. Delete renames the file to "*.deleted" and keeps its details; nothing is
ever removed, and no song is ever written over. All manager state is one JSON file
in a server-only folder (never inside a folder that is served).

The same recording is often in both folders under the same name. Such a pair (same
name, same size, same content) is ONE song: it is listed once and every action acts on
both copies. Files that only share a name stay two songs.

Both music folders are writable by the tenant agent, so every read and write is
no-follow (services/safe_open) and what is read back from the state file is checked.
"""
import contextlib
import copy
import ctypes
import datetime
import errno
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import threading
import time
import uuid
from urllib.parse import quote

from services.safe_open import Anchored, open_beneath, open_dir_beneath

logger = logging.getLogger(__name__)

STATE_FILE = 'song_manager.json'
BACKUP_FILE = 'song_manager.bak.json'  # the last good copy
HASH_FILE = 'song_manager_hashes.json'
SOURCES = ('library', 'generated')
AUDIO_EXTENSIONS = ('.mp3', '.wav', '.ogg', '.m4a', '.webm')
_DELETED_RE = re.compile(r'^(.+\.(?:mp3|wav|ogg|m4a|webm))(?:\.[0-9][0-9\-]*)?\.deleted$', re.I | re.S)
_META_FILES = {'library': 'music_metadata.json', 'generated': 'generated_metadata.json'}
_URL = {'library': '/music/', 'generated': '/generated_music/'}
_ARTIST = {'library': 'AI DJ', 'generated': 'Jam-Bot'}
_FIXED_NAMES = {'all songs', 'other', 'deleted'}
MAX_SONGS_PER_REQUEST = 5000
MAX_PLAYLISTS = 200
MAX_NAME = 60
MAX_TITLE = 200
HASH_SAVE_SECONDS = 3

_thread_lock = threading.RLock()
_held = set()    # roots whose file lock this process holds (guarded by _thread_lock)
_last_good = {}  # root -> last state read well, for readers if both files are damaged
_DAMAGED = 'The song lists could not be read, so nothing was changed.'

GONE = 'That song is not here any more.'
IS_DELETED = 'That song is deleted. Restore it first.'


NO_SAFE_RENAME = ('This storage cannot rename a file without risking another one, '
                  'so nothing was changed.')


class NoSafeRename(OSError):
    """Neither a hard link nor a no-replace rename works here."""

    def __init__(self):
        super().__init__(errno.EOPNOTSUPP, NO_SAFE_RENAME)


class OldNameLeft(OSError):
    """The new name is made; the old one could not be removed."""


def rename_no_replace(dir_fd, old, new):
    """Rename inside one folder; FileExistsError instead of ever replacing anything."""
    try:
        # link + unlink of the old name is a rename that cannot clobber
        os.link(old, new, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError:
        # no hard links (the volume, or another user's file): ask the kernel not to replace
        _rename_noreplace_syscall(dir_fd, old, new)
        return
    try:
        os.unlink(old, dir_fd=dir_fd)  # the file itself stays, under its new name
    except OSError as e:
        raise OldNameLeft(e.errno, e.strerror, old) from e


def _rename_noreplace_syscall(dir_fd, old, new):
    renameat2 = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
    if renameat2 is not None:
        if renameat2(dir_fd, os.fsencode(old), dir_fd, os.fsencode(new), 1) == 0:  # RENAME_NOREPLACE
            return
        code = ctypes.get_errno()
        if code not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            raise OSError(code, os.strerror(code), new)
    # never "look, then rename": another writer could take the name in between
    raise NoSafeRename()


def deleted_name(name, taken):
    """A name of its own for a deleted file: name.<time>-<n>.deleted."""
    stamp, number = int(time.time()), 1
    while taken(f'{name}.{stamp}-{number}.deleted'):
        number += 1
    return f'{name}.{stamp}-{number}.deleted'


def _copy_new(dir_fd, source, name):
    """Write `source` out again as `name`, which must not exist; synced and size-checked."""
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd), 'rb') as data:
        size = os.fstat(data.fileno()).st_size
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dir_fd)
        try:
            with os.fdopen(fd, 'wb') as out:
                shutil.copyfileobj(data, out)
                out.flush()
                os.fsync(out.fileno())
            if os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_size != size:
                raise OSError(errno.EIO, 'the copy is not complete', name)
        except BaseException:
            os.unlink(name, dir_fd=dir_fd)  # our own half-written copy; the source stays
            raise


def _write(out, data):
    out.write(data)


def _same_bytes(dir_fd, one, two):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(one, flags, dir_fd=dir_fd), 'rb') as a, \
            os.fdopen(os.open(two, flags, dir_fd=dir_fd), 'rb') as b:
        while True:
            x, y = a.read(1 << 20), b.read(1 << 20)
            if x != y:
                return False
            if not x:
                return True


def _keep_download(dir_fd, temp, stem, expected, folder):
    """A paid download that could not be saved: keep it only if complete, and once.

    True = leave `temp` where it is. False = it is a half file, or a second copy."""
    size = os.stat(temp, dir_fd=dir_fd, follow_symlinks=False).st_size
    if size != expected:
        logger.error('a download did not arrive whole (%s of %s bytes); not kept', size, expected)
        return False
    fcntl.flock(dir_fd, fcntl.LOCK_EX)  # two retries must not each drop the other's copy
    try:
        other = re.compile(rf'unsaved-download-{re.escape(stem)}-[0-9a-f]{{8}}\.part')
        for name in sorted(os.listdir(dir_fd)):
            if name != temp and other.fullmatch(name) \
                    and os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_size == size \
                    and _same_bytes(dir_fd, name, temp):   # same name and size can be another song
                logger.error('could not save a new song; it is already kept at %s',
                             os.path.join(folder, name))
                os.unlink(temp, dir_fd=dir_fd)  # our own second copy, gone before the lock is
                return False
    finally:
        fcntl.flock(dir_fd, fcntl.LOCK_UN)
    logger.error('could not save a new song; it is kept at %s', os.path.join(folder, temp))
    return True


def _claim(dir_fd, temp, name, reserved, copy_ok=False):
    """Give the finished file `temp` the name `name`, or name-2, name-3, ...; returns it.

    copy_ok: where no safe rename works, write a NEW file instead (the caller then
    lets `temp` go). Neither way ever replaces anything."""
    stem, ext = os.path.splitext(name)
    number, candidate = 1, name
    while True:
        if candidate not in reserved:
            try:
                try:
                    rename_no_replace(dir_fd, temp, candidate)
                except OldNameLeft as e:   # saved: another round would only add another name
                    logger.warning('saved as %s; the temporary name %s could not be removed: %s',
                                   candidate, temp, e)
                except FileExistsError:
                    raise
                except OSError:
                    if not copy_ok:
                        raise
                    _copy_new(dir_fd, temp, candidate)
                return candidate
            except FileExistsError:
                pass
        number += 1
        candidate = f'{stem}-{number}{ext}'


def _deleted_originals(dir_fd):
    """The names that deleted files of any kind (audio or video) in this folder had."""
    return {re.sub(r'\.[0-9][0-9\-]*$', '', name[:-len('.deleted')])
            for name in os.listdir(dir_fd) if name.lower().endswith('.deleted')}


class ManagerError(Exception):
    """A plain sentence for the person, with the HTTP status that goes with it."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


class Item:
    """One audio file on disk (live, or renamed to *.deleted)."""

    __slots__ = ('source', 'disk', 'name', 'size', 'mtime', 'id')

    def __init__(self, source, disk, name, st):
        self.source, self.disk, self.name = source, disk, name
        self.size, self.mtime = st.st_size, st.st_mtime_ns
        self.id = f'{source}/{disk}'


def _result(changed, skipped, undo, gone=()):
    return {'ok': True, 'changed': changed, 'skipped': skipped, 'undo': undo, 'gone': list(gone)}


def _strings(value):
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def title_from_filename(name):
    stem = os.path.splitext(name)[0]
    return re.sub(r'[\s_\-]+', ' ', stem).strip() or stem


class SongManager:
    def __init__(self, music_dir, generated_dir, state_dir):
        self.dirs = {'library': music_dir, 'generated': generated_dir}
        self.root = state_dir  # server-only: the state holds titles and lyrics of deleted songs

    # ── files ──────────────────────────────────────────────────────────────

    def _scan(self):
        """({id: Item} live, {id: Item} deleted). Plain files only; links are ignored."""
        live, dead = {}, {}
        for source in SOURCES:
            try:
                dfd = open_dir_beneath(self.dirs[source], None)
            except FileNotFoundError:
                continue
            try:
                with os.scandir(dfd) as entries:
                    for entry in entries:
                        try:
                            if not entry.is_file(follow_symlinks=False):
                                continue
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        name = entry.name
                        try:
                            name.encode('utf-8')
                        except UnicodeError:
                            continue  # cannot be named in JSON
                        if os.path.splitext(name)[1].lower() in AUDIO_EXTENSIONS:
                            item = Item(source, name, name, st)
                            live[item.id] = item
                        else:
                            match = _DELETED_RE.match(name)
                            if match:
                                item = Item(source, name, match.group(1), st)
                                dead[item.id] = item
            finally:
                os.close(dfd)
        return live, dead

    def _taken(self, source, name):
        """Is anything at all (file, link, folder) sitting at this name?"""
        dfd = open_dir_beneath(self.dirs[source], None)
        try:
            os.stat(name, dir_fd=dfd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False
        finally:
            os.close(dfd)

    def _rename(self, source, old, new):
        """Rename inside one music folder; raises FileExistsError instead of overwriting."""
        dfd = open_dir_beneath(self.dirs[source], None)
        try:
            if not stat.S_ISREG(os.stat(old, dir_fd=dfd, follow_symlinks=False).st_mode):
                raise OSError(errno.EINVAL, 'not a plain file')
            rename_no_replace(dfd, old, new)
        finally:
            os.close(dfd)

    # ── one song in two folders ────────────────────────────────────────────

    def _digest(self, item):
        fd = open_beneath(self.dirs[item.source], item.disk)
        with os.fdopen(fd, 'rb') as f:
            digest = hashlib.sha256()
            for chunk in iter(lambda: f.read(1 << 20), b''):
                digest.update(chunk)
        return digest.hexdigest()

    def _group(self, items):
        """{id: [copies]}; a matching library + generated pair shares one list, generated first.

        The content comparison is made once per pair and remembered in HASH_FILE."""
        songs = {item.id: [item] for item in items.values()}
        library = {}
        for item in items.values():
            if item.source == 'library':
                library.setdefault((item.name, item.size), []).append(item)
        if not library:
            return songs
        cache = self._read_hashes()
        unsaved, saved = False, time.monotonic()
        # saved every few seconds and at the end, so a request cut short does not start over
        try:
            for item in sorted(items.values(), key=lambda i: i.id):
                if item.source != 'generated':
                    continue
                candidates = library.get((item.name, item.size), [])
                for other in candidates:
                    key = f'{item.disk}/{other.disk}'
                    stamp = [item.size, item.mtime, other.mtime]
                    hit = cache.get(key)
                    if isinstance(hit, list) and len(hit) == 4 and hit[:3] == stamp:
                        same = hit[3] is True
                    else:
                        try:
                            same = self._digest(item) == self._digest(other)
                        except OSError:
                            continue
                        cache[key] = stamp + [same]
                        unsaved = True
                        if time.monotonic() - saved >= HASH_SAVE_SECONDS:
                            self._save_hashes(cache)
                            unsaved, saved = False, time.monotonic()
                    if same:
                        pair = [item, other]
                        songs[item.id] = songs[other.id] = pair
                        candidates.remove(other)
                        break
        finally:
            if unsaved:
                self._save_hashes(cache)
        return songs

    def _save_hashes(self, cache):
        try:
            os.makedirs(self.root, exist_ok=True)
            Anchored(self.root, HASH_FILE).atomic_write_text(json.dumps(cache), mode=None)
        except OSError as e:
            logger.warning('song hash cache not saved: %s', e)

    def _read_hashes(self):
        try:
            data = json.loads(Anchored(self.root, HASH_FILE).read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    # ── JSON state ─────────────────────────────────────────────────────────

    @staticmethod
    def _load(root, name):
        """('ok', dict) | ('missing', None) | ('damaged', None)."""
        try:
            data = json.loads(Anchored(root, name).read_text(encoding='utf-8'))
        except FileNotFoundError:
            return 'missing', None
        except (OSError, ValueError) as e:
            logger.error('cannot read %s: %s', name, e)
            return 'damaged', None
        return ('ok', data) if isinstance(data, dict) else ('damaged', None)

    def _load_state_file(self, name):
        status, data = self._load(self.root, name)
        if status == 'ok' and not (isinstance(data.get('playlists', []), list)
                                   and isinstance(data.get('deleted', {}), dict)):
            return 'damaged', None
        return status, data

    def _state(self):
        """The state file, else its last good copy. Damaged with no good copy is an
        error, never "empty": saving over it would lose what it holds."""
        status, raw = self._load_state_file(STATE_FILE)
        if status != 'ok':
            backup_status, backup = self._load_state_file(BACKUP_FILE)
            if backup_status == 'ok':
                raw = backup
            elif 'damaged' in (status, backup_status):
                raise ManagerError(_DAMAGED, 409)
            else:
                raw = {}
        state = {
            'version': 1,
            'playlists': [
                {'id': p['id'], 'name': p['name'], 'songs': _strings(p.get('songs'))}
                for p in raw.get('playlists', [])
                if isinstance(p, dict) and isinstance(p.get('id'), str) and isinstance(p.get('name'), str)
            ],
            'other': _strings(raw.get('other')),
            'deleted': {k: v for k, v in raw.get('deleted', {}).items() if isinstance(v, dict)},
        }
        _last_good[str(self.root)] = copy.deepcopy(state)
        return state

    def _save_state(self, state):
        text = json.dumps(state, indent=1)
        if self._load_state_file(STATE_FILE)[0] == 'damaged':
            # about to replace it from the good copy: keep what was there
            Anchored(self.root, f'{STATE_FILE}.damaged-{time.time_ns()}').atomic_write_bytes(
                Anchored(self.root, STATE_FILE).read_bytes())
        Anchored(self.root, STATE_FILE).atomic_write_text(text, mode=None)
        try:
            Anchored(self.root, BACKUP_FILE).atomic_write_text(text, mode=None)
        except OSError as e:
            logger.warning('song list backup not saved: %s', e)

    # ── song details (metadata files) ──────────────────────────────────────

    def update_metadata(self, meta_dir, meta_name, mutate, set_aside_damaged=False):
        """THE way to change a metadata file: lock, load, mutate(dict), save atomically.

        Every writer goes through here, so none can save over another's change.
        set_aside_damaged: for a writer that must not fail (a new song), keep a copy of
        an unreadable file and start again; otherwise an unreadable file is an error."""
        with self.locked():
            status, meta = self._load(meta_dir, meta_name)
            if status == 'damaged':
                if not set_aside_damaged:
                    raise ManagerError(_DAMAGED, 409)
                Anchored(meta_dir, f'{meta_name}.damaged-{time.time_ns()}').atomic_write_bytes(
                    Anchored(meta_dir, meta_name).read_bytes())
            meta = meta or {}
            before = json.dumps(meta, sort_keys=True)
            mutate(meta)
            if json.dumps(meta, sort_keys=True) != before:
                Anchored(meta_dir, meta_name).atomic_write_text(json.dumps(meta, indent=2), mode=None)

    def _edit_meta(self, source, mutate):
        self.update_metadata(self.dirs[source], _META_FILES[source], mutate)

    def _meta(self, source):
        status, meta = self._load(self.dirs[source], _META_FILES[source])
        if status == 'damaged':
            raise ManagerError(_DAMAGED, 409)
        return meta or {}

    # ── the lock, and finishing what a crash interrupted ───────────────────

    @contextlib.contextmanager
    def locked(self):
        """One writer at a time, across threads and across worker processes. Re-entrant."""
        with _thread_lock:
            key = str(self.root)
            if key in _held:
                yield
                return
            os.makedirs(self.root, exist_ok=True)
            fd = open_dir_beneath(self.root, None)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                _held.add(key)
                try:
                    self._settle()
                    yield
                finally:
                    _held.discard(key)
            finally:
                os.close(fd)

    def _recover(self):
        """For readers: if a delete or restore was cut short, finish it first."""
        if any(r.get('busy') for r in self._quiet_state()['deleted'].values()):
            try:
                with self.locked():
                    pass
            except OSError as e:
                logger.error('could not finish an interrupted change: %s', e)

    @staticmethod
    def _put_back(state, songs):
        """Return restored songs, [(song id, record)], to the lists their records say they were in.

        A recorded place counts in the list as it was just before that delete. So the last
        delete is taken back first, and the songs of one delete from the front to the back."""
        places = {}
        for song_id, record in songs:
            if record.get('other') is True and song_id not in state['other']:
                state['other'].append(song_id)
            for e in record.get('playlists') or []:
                if isinstance(e, list) and len(e) == 2 and isinstance(e[0], str) and isinstance(e[1], int):
                    places.setdefault(e[0], []).append((str(record.get('deleted_at', '')), max(e[1], 0), song_id))
        for p in state['playlists']:
            found = sorted(places.get(p['id'], []), key=lambda e: e[1])
            for _, index, song_id in sorted(found, key=lambda e: e[0], reverse=True):
                if song_id not in p['songs']:
                    p['songs'].insert(index, song_id)

    @staticmethod
    def _strip(state, ids):
        state['other'] = [i for i in state['other'] if i not in ids]
        for p in state['playlists']:
            p['songs'] = [i for i in p['songs'] if i not in ids]

    def _settle(self):
        """Records marked busy belong to a delete or restore that never finished.

        The files on disk say how far it got: a renamed-away file means deleted
        (details stay in the record); the file back under its name means live (put the
        details and lists back, then drop the record). Runs under the lock."""
        try:
            state = self._state()
            busy = [(k, r) for k, r in state['deleted'].items() if r.get('busy')]
            if not busy:
                return
            live, dead = self._scan()
            back = []
            for dead_id, record in busy:
                source, _, disk = dead_id.partition('/')
                match = _DELETED_RE.match(disk)
                if source not in SOURCES or not match:
                    continue
                name = match.group(1)
                live_id = f'{source}/{name}'
                dead_item, live_item = dead.get(dead_id), live.get(live_id)
                if dead_item and live_item and self._same_file(source, disk, name):
                    # stopped between the two halves of a rename: finish it
                    if record['busy'] == 'restore':
                        self._drop_name(source, disk)
                        dead_item = None
                    else:
                        self._drop_name(source, name)
                        live_item = None
                meta = record.get('meta')
                if dead_item:
                    if not live_item and isinstance(meta, dict):
                        self._edit_meta(source, lambda m: m.pop(name) if m.get(name) == meta else None)
                    self._strip(state, {live_id})
                    del record['busy']
                elif live_item and record.get('stamp') == [live_item.size, live_item.mtime]:
                    if isinstance(meta, dict):
                        self._edit_meta(source, lambda m: m.setdefault(name, meta))
                    back.append((live_id, record))
                    del state['deleted'][dead_id]
            self._put_back(state, back)
            self._save_state(state)
        except (OSError, ManagerError) as e:
            logger.error('could not finish an interrupted change: %s', e)

    def _same_file(self, source, one, two):
        dfd = open_dir_beneath(self.dirs[source], None)
        try:
            a = os.stat(one, dir_fd=dfd, follow_symlinks=False)
            b = os.stat(two, dir_fd=dfd, follow_symlinks=False)
            return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
        finally:
            os.close(dfd)

    def _drop_name(self, source, name):
        """Remove one of two names of the same file; the file itself stays."""
        dfd = open_dir_beneath(self.dirs[source], None)
        try:
            os.unlink(name, dir_fd=dfd)
        finally:
            os.close(dfd)

    # ── new downloads ──────────────────────────────────────────────────────

    def _reserved(self, folder, dir_fd):
        """Names that belong to a deleted song of this music folder."""
        names = _deleted_originals(dir_fd)
        source = next((s for s, d in self.dirs.items() if d == folder), None)
        for dead_id in self._quiet_state()['deleted']:
            owner, _, disk = dead_id.partition('/')
            match = _DELETED_RE.match(disk)
            if owner == source and match:
                names.add(match.group(1))
        return names

    def add_file(self, folder, rel, write, copy_ok=False, paid=False, expected=None):
        """Save a NEW file at folder/rel without ever writing over one.

        write(file) fills it. If the name is taken, or belongs to a deleted song, the
        next free name is used. Returns the name really used.
        paid: a download that cost money; it is copied where renaming is not possible,
        and if it cannot be saved at all it stays in the folder as unsaved-download-*."""
        parent, _, name = rel.rpartition('/')
        dfd = open_dir_beneath(folder, parent or None, create=bool(parent))
        temp = (f'unsaved-download-{os.path.splitext(name)[0][:60]}-{uuid.uuid4().hex[:8]}.part'
                if paid else f'.upload-{uuid.uuid4().hex}.part')
        keep = False
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
            with os.fdopen(fd, 'wb') as out:
                write(out)
            try:
                with self.locked():
                    return _claim(dfd, temp, name, self._reserved(folder if not parent else None, dfd),
                                  copy_ok=copy_ok or paid)
            except OSError:
                if paid:
                    stem = os.path.splitext(name)[0][:60]
                    keep = True    # if the look below fails too, this is the only copy
                    keep = _keep_download(dfd, temp, stem, expected, os.path.join(str(folder), parent))
                raise
        finally:
            if not keep:
                try:
                    os.unlink(temp, dir_fd=dfd)  # our own temporary file, if it was not used
                except FileNotFoundError:
                    pass
                except OSError as e:
                    logger.warning('temporary file %s not removed: %s', temp, e)
            os.close(dfd)

    def publish(self, content, slug, suno_id, task_id, meta_file, expected=None):
        """Save a downloaded song under a name nothing else has, and return the name.

        Never replaces a file, and never takes the name of a deleted song. Returns the
        existing name if this suno_id is already saved, None if the person deleted it."""
        folder = self.dirs['generated']
        temp = f'unsaved-download-{slug[:60]}-{uuid.uuid4().hex[:8]}.part'
        saved = keep = written = False
        try:
            with Anchored(folder, temp).open('wb') as out:
                _write(out, content)
            written = True
            with self.locked():
                if self.was_deleted(suno_id):
                    return None
                meta = self._load(meta_file.parent, meta_file.name)[1] or {}
                live = self._scan()[0]
                if suno_id:
                    for name, entry in meta.items():
                        if isinstance(entry, dict) and entry.get('suno_id') == suno_id \
                                and f'generated/{name}' in live:
                            return name
                dfd = open_dir_beneath(folder, None)
                try:
                    name = _claim(dfd, temp, f'{slug}.mp3', self._reserved(folder, dfd), copy_ok=True)
                    saved = True
                finally:
                    os.close(dfd)
                # hold the ids under this name at once, replacing anything stale there
                self.update_metadata(meta_file.parent, meta_file.name,
                                     lambda m: m.__setitem__(name, {'suno_id': suno_id, 'task_id': task_id}),
                                     set_aside_damaged=True)
                return name
        except OSError:
            if written and not saved:  # paid for: a whole download is never dropped
                keep = True    # if anything below fails too, this is the only copy
                dfd = open_dir_beneath(folder, None)
                try:
                    keep = _keep_download(dfd, temp, slug[:60], len(content) if expected is None
                                          else expected, str(folder))
                finally:
                    os.close(dfd)
            raise
        finally:
            if not keep and self._taken('generated', temp):
                try:
                    self._drop_name('generated', temp)  # our own unused temporary file
                except OSError as e:
                    logger.warning('temporary file %s not removed: %s', temp, e)

    def keep_for_deleted(self, filename, suno_id, entry):
        """Details that arrive after their song was deleted go to its record. True if so."""
        with self.locked():
            if not suno_id or self._taken('generated', filename):
                return False
            state = self._state()
            for record in state['deleted'].values():
                meta = record.get('meta')
                if isinstance(meta, dict) and meta.get('suno_id') == suno_id:
                    record['meta'] = {**entry, **{k: v for k, v in meta.items() if v not in ('', None, 0, [])}}
                    self._save_state(state)
                    return True
            return False

    # ── reading ────────────────────────────────────────────────────────────

    @staticmethod
    def _find_playlist(state, playlist_id):
        return next((p for p in state['playlists'] if p['id'] == playlist_id), None)

    @staticmethod
    def _members(songs, ids):
        """The songs behind a list of ids, in order, each once, vanished ones left out."""
        seen, out = set(), []
        for song_id in ids:
            song = songs.get(song_id)
            if song and song[0].id not in seen:
                seen.add(song[0].id)
                out.append(song)
        return out

    def _quiet_state(self):
        try:
            return self._state()
        except ManagerError:
            return copy.deepcopy(_last_good.get(str(self.root))) or {
                'version': 1, 'playlists': [], 'other': [], 'deleted': {}}

    def user_playlists(self):
        """[(id, name, [(source, filename)])] with only the songs that are on disk."""
        self._recover()
        state = self._quiet_state()
        if not state['playlists']:
            return []
        songs = self._group(self._scan()[0])
        other = {s[0].id for s in self._members(songs, state['other'])}
        return [(p['id'], p['name'],
                 [(s[0].source, s[0].name) for s in self._members(songs, p['songs'])
                  if s[0].id not in other])
                for p in state['playlists']]

    def playlist_items(self, playlist_id):
        """[(source, filename)] of an own playlist or "other"; None if there is no such list."""
        state = self._quiet_state()
        if playlist_id != 'other' and not self._find_playlist(state, playlist_id):
            return None
        if playlist_id == 'other':
            songs = self._group(self._scan()[0])
            return [(s[0].source, s[0].name) for s in self._members(songs, state['other'])]
        return next((items for pid, _, items in self.user_playlists() if pid == playlist_id), [])

    def playlist_exists(self, playlist_id):
        return playlist_id == 'other' or bool(self._find_playlist(self._quiet_state(), playlist_id))

    def was_deleted(self, suno_id):
        """Is the song with this Suno id one the person deleted (and has not restored)?"""
        return bool(suno_id) and any(
            isinstance(r.get('meta'), dict) and r['meta'].get('suno_id') == suno_id
            for r in self._quiet_state()['deleted'].values())

    def all_items(self):
        """[(source, filename)] of every song not in Other; a pair in both folders once."""
        self._recover()
        songs = self._group(self._scan()[0])
        other = {s[0].id for s in self._members(songs, self._quiet_state()['other'])}
        return [(s[0].source, s[0].name) for s in {s[0].id: s for s in songs.values()}.values()
                if s[0].id not in other]

    def hidden(self):
        """{(source, filename)} of every copy of every song that is in Other."""
        self._recover()
        other = self._quiet_state()['other']
        if not other:
            return set()
        songs = self._group(self._scan()[0])
        return {(i.source, i.name) for s in self._members(songs, other) for i in s}

    def view(self):
        self._recover()
        state = self._state()
        live_items, dead_items = self._scan()
        live, dead = self._group(live_items), self._group(dead_items)
        metas = {}
        for source in SOURCES:
            try:
                metas[source] = self._meta(source)
            except ManagerError:
                metas[source] = {}
        other = {s[0].id for s in self._members(live, state['other'])}
        member_of, lists = {}, []
        for p in state['playlists']:
            ids = [s[0].id for s in self._members(live, p['songs']) if s[0].id not in other]
            for song_id in ids:
                member_of.setdefault(song_id, []).append(p['id'])
            lists.append({'id': p['id'], 'name': p['name'], 'kind': 'user', 'count': len(ids), 'songs': ids})

        def describe(song, meta, place, record=None):
            item = song[0]
            meta = meta if isinstance(meta, dict) else {}
            art = meta.get('artwork') or meta.get('image_url')
            title = meta.get('title') or (title_from_filename(item.name) if place == 'deleted'
                                          else os.path.splitext(item.name)[0])
            out = {
                'id': item.id, 'source': item.source, 'filename': item.name,
                'title': title,
                'artist': meta.get('artist') or _ARTIST[item.source],
                'genre': meta.get('genre') or 'Unknown',
                'duration_seconds': meta.get('duration_seconds') or None,
                'created': meta.get('created_date')
                or datetime.date.fromtimestamp(item.mtime / 1e9).isoformat(),
                'url': _URL[item.source] + quote(item.disk),
                'artwork': art if isinstance(art, str) and art.startswith(('https://', '/')) else None,
                'playlists': member_of.get(item.id, []),
                'place': place,
            }
            if place == 'deleted':
                when = (record or {}).get('deleted_at')
                out['deleted_at'] = when if isinstance(when, str) else None
            return out

        out = []
        for song in {s[0].id: s for s in live.values()}.values():
            meta = next((metas[i.source][i.name] for i in song if i.name in metas[i.source]), {})
            out.append(describe(song, meta, 'other' if song[0].id in other else 'all'))
        out.sort(key=lambda s: (s['title'].lower() if isinstance(s['title'], str) else '', s['id']))
        gone = []
        for song in {s[0].id: s for s in dead.values()}.values():
            records = [state['deleted'].get(i.id) for i in song]
            record = next((r for r in records if r), None)
            meta = next((r['meta'] for r in records if r and isinstance(r.get('meta'), dict)), {})
            gone.append(describe(song, meta, 'deleted', record))
        gone.sort(key=lambda s: (s['deleted_at'] or '', s['id']), reverse=True)

        n_other = sum(s['place'] == 'other' for s in out)
        playlists = [{'id': 'all', 'name': 'All songs', 'kind': 'all', 'count': len(out) - n_other}]
        playlists += lists
        playlists += [{'id': 'other', 'name': 'Other', 'kind': 'other', 'count': n_other},
                      {'id': 'deleted', 'name': 'Deleted', 'kind': 'deleted', 'count': len(gone)}]
        result = {'playlists': playlists, 'songs': out + gone}
        if self._set_aside_recently():
            result['notice'] = ('A file with song names and words was damaged. A copy of it was kept, '
                                'but some songs may have lost their details.')
        return result

    def _set_aside_recently(self, days=7):
        since = time.time() - days * 86400
        for folder in {self.root, *self.dirs.values()}:
            try:
                if any('.damaged-' in p.name and p.lstat().st_mtime > since for p in folder.iterdir()):
                    return True
            except OSError:
                continue
        return False

    # ── song actions ───────────────────────────────────────────────────────

    @staticmethod
    def _ids(ids):
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            raise ManagerError('Pick at least one song.')
        if len(ids) > MAX_SONGS_PER_REQUEST:
            raise ManagerError('That is too many songs at once.')
        return list(dict.fromkeys(ids))

    def change(self, action, ids, to=None, source_list=None, title=None):
        ids = self._ids(ids)
        with self.locked():
            if action == 'delete':
                return self._delete(ids)
            if action == 'restore':
                return self._restore(ids)
            if action == 'rename':
                return self._rename_title(ids, title)
            return self._file(action, ids, to, source_list)

    def trash(self, source, filename):
        """Delete one song (the old DELETE endpoints). Returns (new disk name, gone) or (None, [])."""
        with self.locked():
            wanted = f'{source}/{filename}'
            if wanted not in self._scan()[0]:
                return None, []
            result = self._delete([wanted])
            for dead_id in result['undo'].get('restore', []):
                folder, disk = dead_id.split('/', 1)
                match = _DELETED_RE.match(disk)
                if folder == source and match and match.group(1) == filename:
                    return disk, result['gone']
            if any(s['reason'] == NO_SAFE_RENAME for s in result['skipped']):
                raise ManagerError(NO_SAFE_RENAME, 409)
            raise OSError(errno.EIO, 'could not archive the file')

    def _pick(self, songs, ids, dead, skipped):
        """The distinct songs named by ids; unknown ids go to skipped."""
        seen, out = set(), []
        for song_id in ids:
            song = songs.get(song_id)
            if not song:
                reason = IS_DELETED if any(
                    song_id in (i.id, f'{i.source}/{i.name}') for i in dead.values()) else GONE
                skipped.append({'id': song_id, 'reason': reason})
            elif song[0].id not in seen:
                seen.add(song[0].id)
                out.append((song_id, song))
        return out

    def _delete(self, ids):
        state = self._state()
        live_items, dead_items = self._scan()
        live = self._group(live_items)
        metas = {s: self._meta(s) for s in SOURCES}
        skipped, plan = [], []
        picked = self._pick(live, ids, dead_items, skipped)
        used = set(dead_items) | set(state['deleted'])
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='microseconds')
        for asked, song in picked:
            for item in song:
                disk = deleted_name(item.name, lambda d: f'{item.source}/{d}' in used
                                    or self._taken(item.source, d))
                dead_id = f'{item.source}/{disk}'
                used.add(dead_id)
                state['deleted'][dead_id] = {
                    'meta': metas[item.source].get(item.name),
                    'deleted_at': now,
                    'stamp': [item.size, item.mtime],
                    'other': item.id in state['other'],
                    'playlists': [[p['id'], p['songs'].index(item.id)]
                                  for p in state['playlists'] if item.id in p['songs']],
                    'busy': 'delete',
                }
                plan.append((asked, song, item, disk, dead_id))
        if not plan:
            return _result(0, skipped, {})
        # 1. details on disk, lists untouched; 2. rename; 3. details out; 4. lists out.
        # A stop anywhere in between is finished by _settle.
        self._save_state(state)
        done, failed = [], []
        for entry in plan:
            asked, _, item, disk, dead_id = entry
            try:
                self._rename(item.source, item.disk, disk)
                done.append(entry)
            except OSError as e:
                logger.error('could not archive %s: %s', item.id, e)
                del state['deleted'][dead_id]
                failed.append((asked, NO_SAFE_RENAME if isinstance(e, NoSafeRename)
                               else 'That song could not be deleted.'))
        skipped += [{'id': a, 'reason': why} for a, why in dict(failed).items()]
        for source in SOURCES:
            names = [i.name for _, _, i, _, _ in done if i.source == source]
            if names:
                self._edit_meta(source, lambda m: [m.pop(n, None) for n in names])
        self._strip(state, {item.id for _, _, item, _, _ in done})
        for *_, dead_id in done:
            del state['deleted'][dead_id]['busy']
        self._save_state(state)
        return _result(len({s[0].id for _, s, _, _, _ in done}), skipped,
                       {'restore': [e[4] for e in done]} if done else {},
                       [(i.source, i.name) for _, _, i, _, _ in done])

    def _restore(self, ids):
        state = self._state()
        live_items, dead_items = self._scan()
        dead = self._group(dead_items)
        skipped, wanted = [], []
        for song_id in ids:
            if song_id in dead:
                wanted.append((song_id, dead[song_id]))
                continue
            # a plain "source/name.mp3" means the newest deleted copy of that name
            versions = [i for i in dead_items.values() if f'{i.source}/{i.name}' == song_id]
            if versions:
                newest = max(versions, key=lambda i: (
                    str(state['deleted'].get(i.id, {}).get('deleted_at', '')), i.mtime))
                wanted.append((song_id, dead[newest.id]))
            else:
                reason = 'That song is not deleted.' if song_id in live_items else GONE
                skipped.append({'id': song_id, 'reason': reason})
        clash = 'Another song now has this name, so this one stays in Deleted.'
        for source in SOURCES:
            self._meta(source)  # refuse now, before anything moves, if details are unreadable
        seen, claimed, plan = set(), set(), []
        for asked, song in wanted:
            if song[0].id in seen:
                continue
            seen.add(song[0].id)
            names = {(i.source, i.name) for i in song}
            if names & claimed or any(self._taken(*n) for n in names):
                skipped.append({'id': asked, 'reason': clash})
                continue
            claimed |= names
            plan.append((asked, song))
        if not plan:
            return _result(0, skipped, {})
        items = [i for _, song in plan for i in song]
        records = {i.id: state['deleted'][i.id] for i in items if i.id in state['deleted']}
        for item in items:
            if item.id in records:
                records[item.id].update(busy='restore', stamp=[item.size, item.mtime])
        # 1. mark; 2. write the details; 3. rename; 4. only then drop the record.
        if records:
            self._save_state(state)
        kept = {i.id: records[i.id]['meta'] for i in items
                if i.id in records and isinstance(records[i.id].get('meta'), dict)}
        for source in SOURCES:
            entries = {i.name: kept[i.id] for i in items if i.source == source and i.id in kept}
            if entries:
                self._edit_meta(source, lambda m: m.update(entries))
        restored, returned, songs_done = [], [], 0
        for asked, song in plan:
            back = 0
            for n, item in enumerate(song):
                try:
                    self._rename(item.source, item.disk, item.name)
                except OSError as e:
                    logger.error('could not restore %s: %s', item.id, e)
                    skipped.append({'id': asked, 'reason': clash if isinstance(e, FileExistsError)
                                    else NO_SAFE_RENAME if isinstance(e, NoSafeRename)
                                    else 'That song could not be restored.'})
                    for left in song[n:]:  # still deleted: take the details back out
                        if left.id in kept:
                            meta, name = kept[left.id], left.name
                            self._edit_meta(left.source,
                                            lambda m: m.pop(name) if m.get(name) == meta else None)
                        records.get(left.id, {}).pop('busy', None)
                    break
                back += 1
                live_id = f'{item.source}/{item.name}'
                restored.append(live_id)
                if item.id in records:
                    returned.append((live_id, state['deleted'].pop(item.id)))
            songs_done += bool(back)
        if records:
            self._put_back(state, returned)
            self._save_state(state)
        return _result(songs_done, skipped, {'delete': restored} if restored else {})

    def _rename_title(self, ids, title):
        title = title.strip() if isinstance(title, str) else ''
        if not title or len(title) > MAX_TITLE:
            raise ManagerError(f'Type a name of up to {MAX_TITLE} letters.')
        if len(ids) != 1:
            raise ManagerError('Rename one song at a time.')
        live_items, dead_items = self._scan()
        skipped, undo = [], []
        for _, song in self._pick(self._group(live_items), ids, dead_items, skipped):
            for item in song:
                def mutate(meta, item=item):
                    entry = meta.get(item.name) if isinstance(meta.get(item.name), dict) else {}
                    undo.append([item.id, entry.get('title')])
                    meta[item.name] = {**entry, 'title': title}
                self._edit_meta(item.source, mutate)
        return _result(1 if undo else 0, skipped, {'titles': undo} if undo else {})

    def _file(self, action, ids, to, source_list):
        """Every action that only changes which lists a song is in."""
        state = self._state()
        user = {p['id'] for p in state['playlists']}

        def known(value, extra):
            if not isinstance(value, str) or (value not in user and value not in extra):
                raise ManagerError('That playlist is not here any more.', 404)
            return value

        if action not in ('move', 'remove') or not isinstance(source_list, str):
            source_list = None  # only move and remove have a "from"
        if action == 'add':
            known(to, ('other', 'all'))
        elif action == 'move':
            known(to, ('other', 'all'))
            known(source_list, ('other', 'all'))
        elif action == 'remove':
            if source_list == 'all':
                raise ManagerError('To take a song out of All songs, put it in Other or delete it.')
            known(source_list, ('other',))
        elif action == 'other':
            to = 'other'
        elif action == 'unother':
            source_list, to = 'other', None
        else:
            raise ManagerError('That is not something this can do.')

        live_items, dead_items = self._scan()
        live = self._group(live_items)
        lists = {p['id']: p['songs'] for p in state['playlists']}
        lists['other'] = state['other']
        have = {key: set(value) for key, value in lists.items()}
        positions = {key: {i: n for n, i in enumerate(value)} for key, value in lists.items()}
        drop, put = {}, {}  # list id -> set of ids to take out / ordered ids to add
        skipped, changed = [], 0
        for asked, song in self._pick(live, ids, dead_items, skipped):
            copies = [i.id for i in song]

            def holds(key):
                return any(c in have[key] for c in copies)

            if action in ('move', 'remove') and source_list in user and not holds(source_list):
                skipped.append({'id': asked, 'reason': 'That song is not in that playlist.'})
                continue
            leave, join = [], None
            if action == 'other' or to == 'other':
                leave, join = list(user), 'other'
            else:
                if to in user:
                    join = to
                    leave.append('other')
                elif to == 'all' and action == 'add':
                    leave.append('other')
                if source_list == 'other':
                    leave.append('other')
                elif source_list in user and source_list != to:
                    leave.append(source_list)
                elif source_list == 'all' and to == 'all':
                    leave.append('other')
            did = False
            for key in leave:
                for c in copies:
                    if c in have[key]:
                        drop.setdefault(key, set()).add(c)
                        did = True
            if join:
                for c in copies:
                    if c not in have[join]:
                        put.setdefault(join, []).append(c)
                        did = True
            changed += did
        if not changed:
            return _result(0, skipped, {})
        undo = {
            'drop': [[key, i] for key, added in put.items() for i in added],
            'put': [[key, i, positions[key][i]] for key, gone in drop.items() for i in gone],
        }
        for key, value in lists.items():
            value[:] = [i for i in value if i not in drop.get(key, ())] + put.get(key, [])
        self._save_state(state)
        gone = [tuple(i.split('/', 1)) for i in put.get('other', [])]
        return _result(changed, skipped, undo, gone)

    # ── undo ───────────────────────────────────────────────────────────────

    def undo(self, undo):
        """Reverse one change. `undo` comes back from the browser, so every part is checked."""
        bad = ManagerError('That can no longer be undone.')
        if not isinstance(undo, dict) or not undo:
            raise bad
        with self.locked():
            if 'restore' in undo:
                return self._restore(self._ids(undo['restore']))
            if 'delete' in undo:
                return self._delete(self._ids(undo['delete']))
            state = self._state()
            live = self._group(self._scan()[0])
            touched, skipped = set(), []
            if 'titles' in undo:
                for entry in undo['titles'] if isinstance(undo['titles'], list) else []:
                    if not (isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], str)
                            and entry[0] in live and (entry[1] is None or isinstance(entry[1], str))):
                        continue
                    source, name = entry[0].split('/', 1)

                    def mutate(meta, name=name, old=entry[1], song=live[entry[0]][0].id):
                        record = meta.get(name)
                        if not isinstance(record, dict):
                            return
                        if old is None:
                            record.pop('title', None)
                        else:
                            record['title'] = old[:MAX_TITLE]
                        touched.add(song)
                    self._edit_meta(source, mutate)
            elif 'playlist' in undo:
                p = undo['playlist']
                if not (isinstance(p, dict) and isinstance(p.get('id'), str)
                        and re.fullmatch(r'pl_[0-9a-f]{1,32}', p['id'])):
                    raise bad
                name = self._new_name(state, p.get('name'))
                if self._find_playlist(state, p['id']) or len(state['playlists']) >= MAX_PLAYLISTS:
                    raise bad
                songs = [i for i in dict.fromkeys(_strings(p.get('songs'))) if i in live]
                index = p.get('index') if isinstance(p.get('index'), int) else len(state['playlists'])
                state['playlists'].insert(max(index, 0), {'id': p['id'], 'name': name, 'songs': songs})
                touched = {live[i][0].id for i in songs}
                self._save_state(state)
            elif 'order' in undo:
                p = undo['order']
                if not isinstance(p, dict):
                    raise bad
                target = self._find_playlist(state, p.get('id'))
                if not target:
                    raise bad
                self._apply_order(target, _strings(p.get('songs')), live)
                touched = {live[i][0].id for i in target['songs'] if i in live}
                self._save_state(state)
            elif 'drop' in undo or 'put' in undo:
                lists = {p['id']: p['songs'] for p in state['playlists']}
                lists['other'] = state['other']
                drop, put = {}, {}
                for entry in undo.get('drop') if isinstance(undo.get('drop'), list) else []:
                    if isinstance(entry, list) and len(entry) == 2 and _strings(entry) == entry \
                            and entry[0] in lists:
                        drop.setdefault(entry[0], set()).add(entry[1])
                        if entry[1] in live:
                            touched.add(live[entry[1]][0].id)
                for entry in undo.get('put') if isinstance(undo.get('put'), list) else []:
                    if isinstance(entry, list) and len(entry) == 3 and _strings(entry[:2]) == entry[:2] \
                            and isinstance(entry[2], int) and entry[0] in lists and entry[1] in live:
                        put.setdefault(entry[0], []).append((entry[2], entry[1]))
                        touched.add(live[entry[1]][0].id)
                for key, value in lists.items():
                    value[:] = [i for i in value if i not in drop.get(key, ())]
                    present = set(value)
                    for index, song_id in sorted(put.get(key, [])):
                        if song_id not in present:
                            value.insert(max(index, 0), song_id)
                            present.add(song_id)
                self._save_state(state)
            else:
                raise bad
            return _result(len(touched), skipped, {})

    # ── playlists ──────────────────────────────────────────────────────────

    def _new_name(self, state, name, own_id=None):
        name = ' '.join(name.split()) if isinstance(name, str) else ''
        if not name or len(name) > MAX_NAME:
            raise ManagerError(f'Give the playlist a name of up to {MAX_NAME} letters.')
        if name.casefold() in _FIXED_NAMES or any(
                p['name'].casefold() == name.casefold() and p['id'] != own_id for p in state['playlists']):
            raise ManagerError('There is already a playlist with that name.', 409)
        return name

    def _need(self, state, playlist_id):
        playlist = self._find_playlist(state, playlist_id)
        if not playlist:
            raise ManagerError('That playlist is not here any more.', 404)
        return playlist

    def create_playlist(self, name):
        with self.locked():
            state = self._state()
            if len(state['playlists']) >= MAX_PLAYLISTS:
                raise ManagerError('That is the most playlists you can have.', 409)
            playlist = {'id': f'pl_{uuid.uuid4().hex[:10]}', 'name': self._new_name(state, name), 'songs': []}
            state['playlists'].append(playlist)
            self._save_state(state)
        return {'id': playlist['id'], 'name': playlist['name'], 'kind': 'user', 'count': 0, 'songs': []}

    def rename_playlist(self, playlist_id, name):
        with self.locked():
            state = self._state()
            playlist = self._need(state, playlist_id)
            playlist['name'] = self._new_name(state, name, playlist_id)
            self._save_state(state)
            songs = self._members(self._group(self._scan()[0]), playlist['songs'])
        return {'id': playlist_id, 'name': playlist['name'], 'kind': 'user',
                'count': len(songs), 'songs': [s[0].id for s in songs]}

    def delete_playlist(self, playlist_id):
        with self.locked():
            state = self._state()
            playlist = self._need(state, playlist_id)
            index = state['playlists'].index(playlist)
            state['playlists'].remove(playlist)
            self._save_state(state)
            count = len(self._members(self._group(self._scan()[0]), playlist['songs']))
        return _result(count, [], {'playlist': {**playlist, 'index': index}})

    @staticmethod
    def _apply_order(playlist, wanted, live):
        """Listed members first, in the order given; the rest keep their relative order."""
        have = set(playlist['songs'])
        first = []
        for song_id in wanted:
            song = live.get(song_id)
            copies = [i.id for i in song] if song else [song_id]
            first += [c for c in copies if c in have and c not in first]
        placed = set(first)
        playlist['songs'] = first + [i for i in playlist['songs'] if i not in placed]

    def reorder(self, playlist_id, ids):
        ids = self._ids(ids)
        with self.locked():
            state = self._state()
            playlist = self._need(state, playlist_id)
            live = self._group(self._scan()[0])
            before = list(playlist['songs'])
            have = set(before)
            skipped = [{'id': i, 'reason': 'That song is not in that playlist.'} for i in ids
                       if not any(c.id in have for c in live.get(i, []))]
            self._apply_order(playlist, ids, live)
            self._save_state(state)
        return _result(len(ids) - len(skipped), skipped,
                       {'order': {'id': playlist_id, 'songs': before}})

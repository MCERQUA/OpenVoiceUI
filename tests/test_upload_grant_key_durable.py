"""
The upload-grant signing key survives a container recreate.

Measured on a hosted tenant: <runtime>/.server-private/upload-grant.key was newer than the container's create time.
/app/runtime is the container's writable layer there (only its subdirectories are volumes), so every recreate (every
image roll) minted a new key and every owner's /uploads/ media cookie, /pages/ asset cookie and page-embedded upload
grant stopped verifying at once: media 401'd until a re-mint.

The key now lives in the durable db dir (dirname of OVUI_DB_PATH), under a 0700 subdir, 0600, owned by the server's
uid. A "recreate" here is a NEW process with the SAME db dir and a FRESH private dir (the writable layer is gone).
"""
import errno
import fcntl
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

_KEY = ("import sys; from services.durable_keys import durable_key; "
        "sys.stdout.write(durable_key('upload-grant.key').decode())")
_MINT = ("import sys; import routes.static_files as sf; sys.stdout.write(sf.mint_upload_grant())")
_VERIFY = ("import sys; import routes.static_files as sf; "
           "sys.stdout.write('OK' if sf._upload_grant_ok(sys.argv[1]) else 'BAD')")


def _run(code, *, db_dir=None, private_dir, tenant='tenant-a', args=()):
    env = {k: v for k, v in os.environ.items() if k not in ('OVUI_DB_PATH', 'OVU_PRIVATE_DIR', 'JAMBOT_TENANT')}
    env['OVU_PRIVATE_DIR'] = str(private_dir)
    env['JAMBOT_TENANT'] = tenant
    if db_dir is not None:
        env['OVUI_DB_PATH'] = str(Path(db_dir) / 'usage.db')
    out = subprocess.run([sys.executable, '-c', code, *args], cwd=str(REPO), env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout


@pytest.fixture()
def dk(tmp_path, monkeypatch):
    import services.durable_keys as dk
    db = tmp_path / 'db'
    db.mkdir()
    monkeypatch.setenv('OVUI_DB_PATH', str(db / 'usage.db'))
    return dk, db


# ── stability across a recreate ─────────────────────────────────────────────────────────────────────────────────

def test_key_is_stable_across_a_simulated_recreate(tmp_path):
    db = tmp_path / 'db'
    db.mkdir()
    first = _run(_KEY, db_dir=db, private_dir=tmp_path / 'layer-1')
    second = _run(_KEY, db_dir=db, private_dir=tmp_path / 'layer-2')   # new process, writable layer wiped
    assert len(first) >= 32
    assert first == second


def test_negative_control_without_a_durable_dir_the_key_dies_with_the_layer(tmp_path):
    """The bug this fixes, reproduced: no durable dir + a fresh writable layer = a new key. If this ever passes
    the equality instead, the stability test above is no longer measuring anything."""
    first = _run(_KEY, private_dir=tmp_path / 'layer-1')
    second = _run(_KEY, private_dir=tmp_path / 'layer-2')
    assert first != second


def test_a_grant_minted_before_the_recreate_verifies_after_it(tmp_path):
    db = tmp_path / 'db'
    db.mkdir()
    grant = _run(_MINT, db_dir=db, private_dir=tmp_path / 'layer-1')
    assert grant.startswith('g1.')
    assert _run(_VERIFY, db_dir=db, private_dir=tmp_path / 'layer-2', args=(grant,)) == 'OK'
    # and a different tenant's instance never accepts it
    other = tmp_path / 'db-b'
    other.mkdir()
    assert _run(_VERIFY, db_dir=other, private_dir=tmp_path / 'layer-3', tenant='tenant-b',
                args=(grant,)) == 'BAD'


def test_same_process_repeat_calls_return_the_same_key(dk):
    mod, _db = dk
    assert mod.durable_key('upload-grant.key') == mod.durable_key('upload-grant.key')


# ── per-tenant: never a shared key ──────────────────────────────────────────────────────────────────────────────

def test_different_tenants_get_different_keys(tmp_path):
    a, b = tmp_path / 'a' / 'db', tmp_path / 'b' / 'db'
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    ka = _run(_KEY, db_dir=a, private_dir=tmp_path / 'pa', tenant='tenant-a')
    kb = _run(_KEY, db_dir=b, private_dir=tmp_path / 'pb', tenant='tenant-b')
    assert ka != kb


# ── location and permissions ────────────────────────────────────────────────────────────────────────────────────

def test_key_lives_in_a_private_subdir_of_the_db_dir(dk):
    mod, db = dk
    mod.durable_key('upload-grant.key')
    kdir = db / '.server-keys'
    kfile = kdir / 'upload-grant.key'
    assert mod.key_dir() == kdir
    assert stat.S_IMODE(os.lstat(kdir).st_mode) == 0o700
    assert stat.S_IMODE(os.lstat(kfile).st_mode) == 0o600
    assert os.lstat(kfile).st_uid == os.geteuid()


def test_key_path_is_outside_every_agent_readable_tree(tmp_path, monkeypatch):
    """The agent's container mounts these OpenVoiceUI dirs (the dual-mount pattern), never the db dir."""
    import services.durable_keys as mod
    import services.paths as paths
    monkeypatch.setenv('OVUI_DB_PATH', str(paths.RUNTIME_DIR / 'db' / 'usage.db'))   # the hosted layout
    kdir = mod.key_dir().resolve()
    shared = [paths.UPLOADS_DIR, paths.CANVAS_PAGES_DIR, paths.TRANSCRIPTS_DIR, paths.MUSIC_DIR,
              paths.GENERATED_MUSIC_DIR, paths.CAPTURES_DIR, paths.WORKSPACE_DIR, paths.CODE_WORKSPACE_DIR]
    for d in shared:
        d = Path(d).resolve()
        assert kdir != d and d not in kdir.parents, f'{kdir} is inside agent-readable {d}'
    # the repo's own compose: nothing the agent's container mounts may contain the key dir
    compose = (REPO / 'docker-compose.yml').read_text()
    agent_block = compose.split('\n  openclaw:\n', 1)[1].split('\n  supertonic:\n', 1)[0]
    targets = [ln.split(':')[1] for ln in agent_block.splitlines()
               if ln.strip().startswith('- ') and ln.count(':') >= 1 and '/app/runtime' in ln]
    assert targets, 'compose parse found no agent mounts; this check would be vacuous'
    in_container = '/app/runtime/' + str(kdir.relative_to(paths.RUNTIME_DIR.resolve()))
    for t in targets:
        assert not in_container.startswith(t.rstrip('/') + '/') and in_container != t, t


def test_chunk_key_uses_the_durable_store(tmp_path, monkeypatch):
    import routes.static_files as sf
    db = tmp_path / 'db'
    db.mkdir()
    monkeypatch.setenv('OVUI_DB_PATH', str(db / 'usage.db'))
    key = sf._chunk_key()
    assert (db / '.server-keys' / 'upload-grant.key').read_bytes().strip() == key


# ── upgrade: adopt the old key once if this container still has it ──────────────────────────────────────────────

def test_upgrade_in_place_adopts_the_legacy_key(dk, tmp_path):
    mod, db = dk
    legacy_dir = tmp_path / 'priv'
    legacy_dir.mkdir(mode=0o700)
    legacy = legacy_dir / 'upload-grant.key'
    legacy.write_bytes(b'a' * 64)
    os.chmod(legacy, 0o600)
    assert mod.durable_key('upload-grant.key', legacy=legacy) == b'a' * 64
    legacy.write_bytes(b'b' * 64)                      # later boots read the durable copy, not the legacy file
    assert mod.durable_key('upload-grant.key', legacy=legacy) == b'a' * 64


def test_a_world_readable_legacy_key_is_not_adopted(dk, tmp_path):
    mod, _db = dk
    legacy = tmp_path / 'upload-grant.key'
    legacy.write_bytes(b'a' * 64)
    os.chmod(legacy, 0o644)
    assert mod.durable_key('upload-grant.key', legacy=legacy) != b'a' * 64


# ── an untrusted party with write access to the db dir cannot plant or redirect the key ─────────────────────────

def test_symlinked_key_dir_is_refused(dk, tmp_path):
    mod, db = dk
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir(mode=0o700)
    (elsewhere / 'upload-grant.key').write_bytes(b'p' * 64)
    os.chmod(elsewhere / 'upload-grant.key', 0o600)
    (db / '.server-keys').symlink_to(elsewhere)
    with pytest.raises(mod.KeyUnavailable):
        mod.durable_key('upload-grant.key')


def test_symlinked_key_file_is_refused(dk, tmp_path):
    mod, db = dk
    kdir = db / '.server-keys'
    kdir.mkdir(mode=0o700)
    planted = tmp_path / 'planted'
    planted.write_bytes(b'p' * 64)
    (kdir / 'upload-grant.key').symlink_to(planted)
    with pytest.raises(mod.KeyUnavailable):
        mod.durable_key('upload-grant.key')


def test_a_group_readable_key_file_is_moved_aside_and_replaced(dk):
    mod, db = dk
    kdir = db / '.server-keys'
    kdir.mkdir(mode=0o700)
    (kdir / 'upload-grant.key').write_bytes(b'e' * 64)
    os.chmod(kdir / 'upload-grant.key', 0o640)
    key = mod.durable_key('upload-grant.key')
    assert key != b'e' * 64 and (kdir / 'upload-grant.key').read_bytes() == key
    assert stat.S_IMODE(os.lstat(kdir / 'upload-grant.key').st_mode) == 0o600
    aside = [p for p in kdir.iterdir() if p.name.startswith('upload-grant.key.broken-')]
    assert len(aside) == 1 and aside[0].read_bytes() == b'e' * 64


def test_loose_key_dir_mode_is_tightened(dk):
    mod, db = dk
    kdir = db / '.server-keys'
    kdir.mkdir()
    os.chmod(kdir, 0o777)
    mod.durable_key('upload-grant.key')
    assert stat.S_IMODE(os.lstat(kdir).st_mode) == 0o700


def test_concurrent_first_boot_workers_agree(tmp_path):
    db = tmp_path / 'db'
    db.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ('OVUI_DB_PATH', 'OVU_PRIVATE_DIR')}
    env['OVUI_DB_PATH'] = str(db / 'usage.db')
    procs = []
    for i in range(6):
        e = dict(env, OVU_PRIVATE_DIR=str(tmp_path / f'p{i}'))
        procs.append(subprocess.Popen([sys.executable, '-c', _KEY], cwd=str(REPO), env=e,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    keys = set()
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err[-2000:]
        keys.add(out)
    assert len(keys) == 1


# ── a full disk, a killed process, two writers, a broken file from before, a folder that cannot be written ───────

def _is_key(raw) -> bool:
    return len(raw) == 64 and set(raw) <= set(b'0123456789abcdef')


def _names(db):
    return sorted(p.name for p in (db / '.server-keys').iterdir())


def _temps(db):
    return [n for n in _names(db) if '.tmp-' in n]


def _plant(db, content: bytes):
    kdir = db / '.server-keys'
    kdir.mkdir(mode=0o700, exist_ok=True)
    f = kdir / 'upload-grant.key'
    f.write_bytes(content)
    os.chmod(f, 0o600)
    return f


def _fail(code):
    def boom(*_a, **_k):
        raise OSError(code, os.strerror(code))
    return boom


def test_disk_full_part_way_through_the_write_leaves_no_key(dk, monkeypatch):
    mod, db = dk
    real_write = os.write

    def filling(fd, data):
        if filling.calls:
            raise OSError(errno.ENOSPC, 'No space left on device')
        filling.calls += 1
        return real_write(fd, bytes(data[:10]))         # the disk takes ten bytes, then is full
    filling.calls = 0
    with monkeypatch.context() as m:
        m.setattr(os, 'write', filling)
        with pytest.raises(mod.KeyUnavailable):
            mod.durable_key('upload-grant.key')
    assert not (db / '.server-keys' / 'upload-grant.key').exists() and not _temps(db)
    assert _is_key(mod.durable_key('upload-grant.key'))  # space is back: the next call makes the key


@pytest.mark.parametrize('step', ['fsync', 'link'])
def test_disk_full_at_a_later_step_leaves_no_key(dk, monkeypatch, step):
    mod, db = dk
    with monkeypatch.context() as m:
        m.setattr(os, step, _fail(errno.ENOSPC))
        with pytest.raises(mod.KeyUnavailable):
            mod.durable_key('upload-grant.key')
    assert not (db / '.server-keys' / 'upload-grant.key').exists() and not _temps(db)
    assert _is_key(mod.durable_key('upload-grant.key'))


_DIE = '''
import os, sys
from services.durable_keys import durable_key
step = sys.argv[1]
def die(*a, **k):
    os._exit(9)                 # like SIGKILL: no finally block, no cleanup
setattr(os, step, die)
durable_key('upload-grant.key')
'''


def _killed_at(step, db, private_dir):
    env = dict(os.environ, OVUI_DB_PATH=str(db / 'usage.db'), OVU_PRIVATE_DIR=str(private_dir))
    out = subprocess.run([sys.executable, '-c', _DIE, step], cwd=str(REPO), env=env, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 9, f'the process was not killed at {step}: {out.returncode} {out.stderr[-500:]}'


# write = temp file empty; fsync = written, not yet safe; link = safe, not yet named; unlink = named, temp left
@pytest.mark.parametrize('step', ['write', 'fsync', 'link', 'unlink'])
def test_killed_between_the_steps_never_leaves_a_broken_key(dk, tmp_path, step):
    mod, db = dk
    _killed_at(step, db, tmp_path / 'priv')
    f = db / '.server-keys' / 'upload-grant.key'
    published = f.read_bytes() if f.exists() else None
    assert published is None or _is_key(published)
    assert (published is None) == (step != 'unlink')
    key = mod.durable_key('upload-grant.key')           # the lock of the dead process is gone too
    assert _is_key(key) and f.read_bytes() == key
    assert published in (None, key)


def test_killed_while_replacing_a_broken_file_recovers(dk, tmp_path):
    mod, db = dk
    _plant(db, b'')
    _killed_at('link', db, tmp_path / 'priv')           # broken file already moved aside, new key not yet named
    assert _is_key(mod.durable_key('upload-grant.key'))


@pytest.mark.parametrize('junk', [b'', b'\n', b'abc123', b'\0' * 64, b'z' * 64, b'a' * 63, b'a' * 9000],
                         ids=['empty', 'newline', 'cut-short', 'zero-filled', 'not-hex', 'one-short', 'huge'])
def test_an_empty_or_malformed_file_from_before_is_replaced_and_kept_aside(dk, junk):
    mod, db = dk
    f = _plant(db, junk)
    key = mod.durable_key('upload-grant.key')
    assert _is_key(key) and f.read_bytes() == key and mod.durable_key('upload-grant.key') == key
    aside = [n for n in _names(db) if n.startswith('upload-grant.key.broken-')]
    assert len(aside) == 1 and (db / '.server-keys' / aside[0]).read_bytes() == junk


def test_an_empty_key_in_the_private_dir_is_repaired_without_a_durable_dir(tmp_path):
    """No OVUI_DB_PATH: the key stays where the old code kept it, and the old code could leave it empty."""
    priv = tmp_path / 'priv'
    priv.mkdir(mode=0o700)
    old = priv / 'upload-grant.key'
    old.write_bytes(b'')
    os.chmod(old, 0o600)
    key = _run(_KEY, private_dir=priv)
    assert len(key) == 64 and old.read_bytes().decode() == key


def test_an_empty_legacy_key_is_not_adopted(dk, tmp_path):
    mod, _db = dk
    legacy = tmp_path / 'upload-grant.key'
    legacy.write_bytes(b'')
    os.chmod(legacy, 0o600)
    assert _is_key(mod.durable_key('upload-grant.key', legacy=legacy))


def test_a_good_key_that_appears_while_we_wait_for_the_lock_is_not_replaced(dk, monkeypatch):
    mod, db = dk
    f = _plant(db, b'')                                 # we saw a broken file...
    real_flock = fcntl.flock

    def other_process_repairs_first(fd, op):
        real_flock(fd, op)
        _plant(db, b'c' * 64)                           # ...but it is good by the time the lock is ours
    monkeypatch.setattr(fcntl, 'flock', other_process_repairs_first)
    assert mod.durable_key('upload-grant.key') == b'c' * 64 and f.read_bytes() == b'c' * 64
    assert not [n for n in _names(db) if '.broken-' in n]


def test_the_first_key_linked_in_wins(dk, monkeypatch):
    """A writer that gets there between our check and our link: its key stays, we use it."""
    mod, db = dk
    real_link = os.link

    def someone_is_faster(src, dst, **kw):
        _plant(db, b'd' * 64)
        return real_link(src, dst, **kw)
    monkeypatch.setattr(os, 'link', someone_is_faster)
    assert mod.durable_key('upload-grant.key') == b'd' * 64
    assert (db / '.server-keys' / 'upload-grant.key').read_bytes() == b'd' * 64 and not _temps(db)


_GATED = '''
import os, sys, time
from services.durable_keys import durable_key
open(sys.argv[1] + '.ready', 'w').close()
while not os.path.exists(sys.argv[2]):
    time.sleep(0.005)
sys.stdout.write(durable_key('upload-grant.key').decode())
'''


@pytest.mark.parametrize('before', [None, b''], ids=['no-file', 'empty-file'])
def test_two_processes_at_the_same_moment_get_one_key(dk, tmp_path, before):
    _mod, db = dk
    if before is not None:
        _plant(db, before)
    go = tmp_path / 'go'
    env = dict(os.environ, OVUI_DB_PATH=str(db / 'usage.db'), OVU_PRIVATE_DIR=str(tmp_path / 'priv'))
    procs = [subprocess.Popen([sys.executable, '-c', _GATED, str(tmp_path / f'w{i}'), str(go)], cwd=str(REPO),
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for i in range(2)]
    deadline = time.monotonic() + 90
    while len(list(tmp_path.glob('w*.ready'))) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    go.touch()
    keys = []
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err[-2000:]
        keys.append(out)
    assert keys[0] == keys[1] == (db / '.server-keys' / 'upload-grant.key').read_text()


def test_a_folder_that_cannot_be_written_still_serves_an_existing_key(dk, monkeypatch):
    mod, _db = dk
    key = mod.durable_key('upload-grant.key')
    real_open = os.open

    def read_only(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            raise OSError(errno.EROFS, 'Read-only file system')
        return real_open(path, flags, *a, **k)
    monkeypatch.setattr(os, 'open', read_only)
    assert mod.durable_key('upload-grant.key') == key


def test_a_read_only_filesystem_without_a_key_is_refused(dk, monkeypatch):
    mod, db = dk
    (db / '.server-keys').mkdir(mode=0o700)
    real_open = os.open

    def read_only(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            raise OSError(errno.EROFS, 'Read-only file system')
        return real_open(path, flags, *a, **k)
    with monkeypatch.context() as m:
        m.setattr(os, 'open', read_only)
        with pytest.raises(mod.KeyUnavailable):
            mod.durable_key('upload-grant.key')
    assert not (db / '.server-keys' / 'upload-grant.key').exists()


@pytest.mark.skipif(os.geteuid() == 0, reason='root writes into any folder')
def test_a_db_dir_that_cannot_be_written_is_refused(dk):
    mod, db = dk
    os.chmod(db, 0o500)
    try:
        with pytest.raises(mod.KeyUnavailable):
            mod.durable_key('upload-grant.key')
    finally:
        os.chmod(db, 0o700)


def test_storage_without_hard_links_still_gets_a_key(dk, monkeypatch):
    mod, db = dk
    monkeypatch.setattr(os, 'link', _fail(errno.EPERM))
    key = mod.durable_key('upload-grant.key')
    assert _is_key(key) and mod.durable_key('upload-grant.key') == key and not _temps(db)


# ── a linked db folder, another user's key or key folder, and media that keeps loading ───────────────────────────

def _foreign(monkeypatch, path):
    """The file or folder at `path` reports another owner (a test cannot chown without root)."""
    ino = os.lstat(path).st_ino

    def owned_by_someone_else(real):
        def look(*a, **k):
            st = real(*a, **k)
            if st.st_ino != ino:
                return st
            values = list(st)
            values[stat.ST_UID] = os.geteuid() + 1
            return os.stat_result(values)
        return look
    monkeypatch.setattr(os, 'stat', owned_by_someone_else(os.stat))
    monkeypatch.setattr(os, 'fstat', owned_by_someone_else(os.fstat))


def test_a_db_folder_that_is_a_link_is_followed(tmp_path, monkeypatch):
    import services.durable_keys as mod
    real = tmp_path / 'elsewhere' / 'db'
    real.mkdir(parents=True)
    (tmp_path / 'db').symlink_to(real)
    monkeypatch.setenv('OVUI_DB_PATH', str(tmp_path / 'db' / 'usage.db'))
    key = mod.durable_key('upload-grant.key')
    assert (real / '.server-keys' / 'upload-grant.key').read_bytes() == key
    assert mod.durable_key('upload-grant.key') == key


def test_another_users_key_file_is_moved_aside_without_being_read(dk, monkeypatch):
    mod, db = dk
    f = _plant(db, b'f' * 64)
    os.chmod(f, 0o000)                      # as with another user's 0600 file: opening it would fail
    _foreign(monkeypatch, f)
    key = mod.durable_key('upload-grant.key')
    assert key != b'f' * 64 and f.read_bytes() == key
    aside = [p for p in (db / '.server-keys').iterdir() if p.name.startswith('upload-grant.key.broken-')]
    assert len(aside) == 1
    os.chmod(aside[0], 0o600)
    assert aside[0].read_bytes() == b'f' * 64


def test_another_users_key_folder_is_refused(dk, monkeypatch):
    """Someone with write access to the db folder made .server-keys first and put a key of their own in it."""
    mod, db = dk
    _plant(db, b'a' * 64)
    _foreign(monkeypatch, db / '.server-keys')
    with pytest.raises(mod.KeyUnavailable):
        mod.durable_key('upload-grant.key')


def test_media_keeps_loading_with_a_key_in_memory_when_the_folder_is_someone_elses(dk, monkeypatch, caplog):
    mod, db = dk
    f = _plant(db, b'a' * 64)
    _foreign(monkeypatch, db / '.server-keys')
    with caplog.at_level('ERROR', logger='services.durable_keys'):
        first = mod.serving_key('upload-grant.key')
        second = mod.serving_key('upload-grant.key')
    assert _is_key(first) and first == second and first != b'a' * 64 and f.read_bytes() == b'a' * 64
    assert len([r for r in caplog.records if 'held in memory' in r.getMessage()]) == 1


def test_a_store_that_goes_bad_later_keeps_the_key_already_in_use(dk, monkeypatch):
    mod, db = dk
    key = mod.serving_key('upload-grant.key')
    assert (db / '.server-keys' / 'upload-grant.key').read_bytes() == key
    _foreign(monkeypatch, db / '.server-keys')
    assert mod.serving_key('upload-grant.key') == key


def test_storage_that_cannot_keep_a_file_private_moves_nothing_aside(dk, monkeypatch):
    mod, db = dk
    real_fchmod = os.fchmod
    _plant(db, b'')
    monkeypatch.setattr(os, 'fchmod', lambda fd, mode: real_fchmod(fd, 0o644 if mode == 0o600 else mode))
    with pytest.raises(mod.KeyUnavailable):
        mod.durable_key('upload-grant.key')
    assert _names(db) == ['.upload-grant.key.lock', 'upload-grant.key']


def test_chunk_key_still_answers_when_the_key_folder_is_someone_elses(dk, monkeypatch):
    import routes.static_files as sf
    _mod, db = dk
    _plant(db, b'a' * 64)
    _foreign(monkeypatch, db / '.server-keys')
    key = sf._chunk_key()
    assert _is_key(key) and key != b'a' * 64 and sf._chunk_key() == key

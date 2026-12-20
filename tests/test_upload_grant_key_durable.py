"""
The upload-grant signing key survives a container recreate.

Measured on a hosted tenant: <runtime>/.server-private/upload-grant.key was newer than the container's create time.
/app/runtime is the container's writable layer there (only its subdirectories are volumes), so every recreate (every
image roll) minted a new key and every owner's /uploads/ media cookie, /pages/ asset cookie and page-embedded upload
grant stopped verifying at once: media 401'd until a re-mint.

The key now lives in the durable db dir (dirname of OVUI_DB_PATH), under a 0700 subdir, 0600, owned by the server's
uid. A "recreate" here is a NEW process with the SAME db dir and a FRESH private dir (the writable layer is gone).
"""
import os
import stat
import subprocess
import sys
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


def test_group_readable_key_file_is_refused(dk):
    mod, db = dk
    kdir = db / '.server-keys'
    kdir.mkdir(mode=0o700)
    (kdir / 'upload-grant.key').write_bytes(b'p' * 64)
    os.chmod(kdir / 'upload-grant.key', 0o640)
    with pytest.raises(mod.KeyUnavailable):
        mod.durable_key('upload-grant.key')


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

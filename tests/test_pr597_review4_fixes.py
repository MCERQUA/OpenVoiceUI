"""Review 4 of PR #597: R4-B1 (writers re-moded existing files) fixed at class
level, with the legitimate behaviour kept. (R4-B2, the wan-video-studio plugin, was removed
with the plugin on 2026-12-04.)

The reviewer's probes (tests/test_zz_review4_*.py, byte-identical) assert the attacks
fail; these pin the semantics the fix relies on and cover the plugin's fallback path
(an OVU image without services/safe_open, which the probe does not reach).
"""
import importlib.machinery
import importlib.util
import json
import os
import stat
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parent.parent


def _mode(p):
    return stat.S_IMODE(os.lstat(p).st_mode)


# ── R4-B1: safe_open writers keep an existing file's mode ───────────────────────────


def test_write_beneath_sets_mode_only_on_a_file_it_creates(tmp_path):
    from services.safe_open import Anchored
    a = Anchored(tmp_path, 'new.json')
    a.write_text('{}', mode=0o600)
    assert _mode(tmp_path / 'new.json') == 0o600, 'a created file gets exactly `mode`'
    os.chmod(tmp_path / 'new.json', 0o666)
    a.write_text('{"x": 1}')                       # default mode=0o644: must NOT apply
    assert _mode(tmp_path / 'new.json') == 0o666
    assert (tmp_path / 'new.json').read_text() == '{"x": 1}', 'existing file truncated + rewritten'
    a.write_bytes(b'1')
    assert (tmp_path / 'new.json').read_bytes() == b'1'


def test_write_beneath_still_refuses_a_symlink_at_the_name(tmp_path):
    from services.safe_open import Anchored, UnsafePath
    victim = tmp_path / 'victim'
    victim.write_text('ORIGINAL')
    os.chmod(victim, 0o600)
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'f.json').symlink_to(victim)
    with pytest.raises(UnsafePath):
        Anchored(root, 'f.json').write_text('PWNED')
    assert victim.read_text() == 'ORIGINAL' and _mode(victim) == 0o600


def test_beneath_file_keeps_an_existing_mode(tmp_path):
    from services.safe_open import BeneathFile, open_dir_beneath
    dfd = open_dir_beneath(tmp_path, None)
    try:
        BeneathFile(dfd, 'a.wav', mode=0o640).write_bytes(b'one')
        assert _mode(tmp_path / 'a.wav') == 0o640
        os.chmod(tmp_path / 'a.wav', 0o666)
        BeneathFile(dfd, 'a.wav').write_bytes(b'two')
        assert _mode(tmp_path / 'a.wav') == 0o666 and (tmp_path / 'a.wav').read_bytes() == b'two'
    finally:
        os.close(dfd)


def test_atomic_write_mode_none_keeps_the_replaced_files_bits(tmp_path):
    from services.safe_open import Anchored
    a = Anchored(tmp_path, 's.json')
    a.atomic_write_text('{}', mode=None)
    assert _mode(tmp_path / 's.json') == 0o644, 'no existing file: 0644'
    os.chmod(tmp_path / 's.json', 0o666 | stat.S_ISUID)
    a.atomic_write_text('{"a": 1}', mode=None)
    assert _mode(tmp_path / 's.json') == 0o666, 'permission bits kept, setuid/setgid/sticky dropped'
    a.atomic_write_text('{"a": 2}')                # explicit/default mode is still exact
    assert _mode(tmp_path / 's.json') == 0o644
    assert json.loads((tmp_path / 's.json').read_text()) == {'a': 2}


def test_atomic_write_mode_none_ignores_a_planted_symlinks_target(tmp_path):
    from services.safe_open import Anchored
    victim = tmp_path / 'victim'
    victim.write_text('ORIGINAL')
    os.chmod(victim, 0o600)
    root = tmp_path / 'root'
    root.mkdir()
    (root / 's.json').symlink_to(victim)
    Anchored(root, 's.json').atomic_write_text('{}', mode=None)
    assert not (root / 's.json').is_symlink() and _mode(root / 's.json') == 0o644
    assert victim.read_text() == 'ORIGINAL' and _mode(victim) == 0o600


def test_version_restore_keeps_a_0644_page_0644(tmp_path, monkeypatch):
    """The other direction of R4-B1: a restore keeps whatever mode the page has."""
    import services.canvas_versioning as cv
    monkeypatch.setattr(cv, 'CANVAS_PAGES_DIR', tmp_path)
    page = tmp_path / 'p.html'
    page.write_text('<html>v2</html>')
    os.chmod(page, 0o644)
    (tmp_path / '.versions').mkdir()
    (tmp_path / '.versions' / 'p.1700000000.html').write_bytes(b'<html>v1</html>')
    assert cv.restore_version('p', 1700000000)
    assert page.read_bytes() == b'<html>v1</html>' and _mode(page) == 0o644


# R4-B2 (the tenant-mounted wan-video-studio plugin) was REMOVED with the plugin itself
# (Wan Video dropped from the platform 2026-12-04). The scanner negative control on the
# vulnerable byte copy stays in tests/test_agent_writable_io_guard.py.

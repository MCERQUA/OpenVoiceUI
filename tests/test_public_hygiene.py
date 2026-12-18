"""The public-repo hygiene guard (tools/check_public_hygiene.py): the tree passes, and every
check FIRES on a known-bad fixture (negative controls). Bad strings are assembled at runtime so
this file itself stays clean under the guard."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'tools' / 'check_public_hygiene.py'

_spec = importlib.util.spec_from_file_location('check_public_hygiene', SCRIPT)
hyg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hyg)


def _scan(tmp_path, text, markers=frozenset(), allow=frozenset(), name='f.txt'):
    p = tmp_path / name
    p.write_text(text, encoding='utf-8')
    return hyg.scan([str(p)], set(markers), set(allow))


def test_tracked_tree_is_clean():
    r = subprocess.run([sys.executable, str(SCRIPT)], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-1000:]


@pytest.mark.parametrize('bad,kind', [
    ('/home' + '/mike/x', 'home-dir path'),
    ('MIKE' + '-AI/scripts/x.py', 'private repo name'),
    ('/mnt' + '/clients/t/vault', 'host clients path'),
    ('/mnt' + '/system/base/keys.env', 'host platform path'),
    ('/mnt' + '/agent-mesh/agents', 'host mesh path'),
    ('send to image-lane@' + 'mesh now', 'agent-mesh URI'),
    ("URL = 'http://" + '.'.join(('100', '72', '9', '9')) + ":61215'", 'CGNAT/Tailscale host address'),
    ('peer ' + '.'.join(('100', '127', '255', '1')), 'CGNAT/Tailscale host address'),
])
def test_each_literal_check_fires(tmp_path, bad, kind):
    found = _scan(tmp_path, f'ok line\nx = "{bad}"\n')
    assert [(n, k) for _, n, k in found] == [(2, kind)], found


@pytest.mark.parametrize('ok', [
    'blocked = ["100.64.0.0/10", "10.0.0.0/8"]',      # the CGNAT network literal is allowed
    '.'.join(('100', '63', '1', '1')),                   # just below 100.64.0.0/10
    '.'.join(('100', '128', '1', '1')),                  # just above it
    'host = "localhost"; lane = "<tenant>-sms@<mesh-domain>"',
    'path = "<clients-root>/<tenant>/vault"',
])
def test_neutral_text_passes(tmp_path, ok):
    assert _scan(tmp_path, ok + '\n') == []


def test_hashed_marker_fires_on_token_part_window_and_path(tmp_path):
    secret = 'zq' + 'xbiz'                                   # stands in for a private name
    pair = 'qq' + 'zfirst ' + 'qq' + 'zsecond'
    markers = {hyg.marker(secret), hyg.marker(pair)}
    assert _scan(tmp_path, f'tenant = "{secret}"\n', markers)                  # whole token
    assert _scan(tmp_path, f'url = "https://dev-{secret}.example.com"\n', markers)  # part of a hostname
    assert _scan(tmp_path, f'name = "{pair.title()} LLC"\n', markers)          # 2-word window, any case
    assert _scan(tmp_path, 'clean\n', markers, name=f'{secret}_fixture.json')  # file path
    assert _scan(tmp_path, 'nothing private here\n', markers) == []


def test_allow_entry_is_scoped_to_one_file(tmp_path):
    word = 'zq' + 'voice'
    m = {hyg.marker(word)}
    p = tmp_path / 'voices.json'
    p.write_text(f'"{word}": "M"\n', encoding='utf-8')
    assert hyg.scan([str(p)], m, {(str(p), hyg.marker(word))}) == []
    assert hyg.scan([str(p)], m, {('other.json', hyg.marker(word))})


def test_marker_file_has_only_hashes():
    lines = [l for l in hyg.MARKERS.read_text().splitlines() if l.strip() and not l.startswith('#')]
    assert lines and all(len(l) == 64 and set(l) <= set('0123456789abcdef') for l in lines)


def _repo_with_messages(tmp_path, *msgs):
    """Throwaway git repo; returns (dir, base_sha) so the range base..HEAD holds one commit per msg."""
    env = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.com',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.com', 'PATH': '/usr/bin:/bin'}
    def git(*a):
        return subprocess.run(['git', '-C', str(tmp_path), *a], capture_output=True, text=True,
                              check=True, env=env).stdout.strip()
    git('init', '-q')
    git('commit', '-q', '--allow-empty', '-m', 'base')
    base = git('rev-parse', 'HEAD')
    for m in msgs:
        git('commit', '-q', '--allow-empty', '-m', m)
    return base


def _commits(tmp_path, base):
    # the script scans ROOT's repo; point it at the throwaway repo
    old = hyg.ROOT
    hyg.ROOT = tmp_path
    try:
        return hyg.scan_commits(f'{base}..HEAD', set(), set())
    finally:
        hyg.ROOT = old


def test_commit_message_with_mesh_address_fails(tmp_path):
    base = _repo_with_messages(tmp_path, 'fix: route to made-up-lane@' + 'mesh\n\nbody line')
    found, n = _commits(tmp_path, base)
    assert n == 1 and [k for _, _, k in found] == ['agent-mesh URI'], found


def test_clean_commit_message_passes(tmp_path):
    base = _repo_with_messages(tmp_path, 'fix: neutral change\n\nroutes to <lane>@<mesh-domain>')
    found, n = _commits(tmp_path, base)
    assert n == 1 and found == []


def test_pr_body_message_file_fires(tmp_path):
    p = tmp_path / 'pr.txt'
    p.write_text('title\n\nsee /home' + '/mike/x\n', encoding='utf-8')
    found, _ = hyg.scan_message_file(str(p), set(), set())
    assert [k for _, _, k in found] == ['home-dir path']

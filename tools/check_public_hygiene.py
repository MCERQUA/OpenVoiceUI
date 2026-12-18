#!/usr/bin/env python3
"""Public-repo hygiene guard: fail when deployment-private material lands in this repo.

OpenVoiceUI is public. One operator deployment (the hosted multi-tenant service) is
developed from the same tree, and its private details have leaked in before: host paths,
a private-network GPU address, agent-mesh addresses, and the names of the businesses it
serves. This guard fails the build on any of them.

Two kinds of check:

1. Literal patterns (host layout, CGNAT / Tailscale host addresses, agent-mesh URIs).
   The patterns are assembled from fragments so this file never matches itself.

2. Hashed name markers (.github/hygiene/markers.sha256). The names a deployment must never
   publish cannot be listed here in clear text, so each is stored as
       sha256(SALT + token)
   and every token of every scanned file is hashed and looked up. A token is a run of
   [a-z0-9] joined by '.', '-' or '_' (so a whole domain or slug is one token); its
   '.', '-', '_' parts and every 2- and 3-word window of plain words are checked too.
   Limit, stated: a hash stops casual reading and search indexing of the list; someone who
   already suspects a name can confirm it by hashing it. Keep the list to names, never notes.

   .github/hygiene/allow.txt permits one marker in one file ("<path> <hash>" per line), for
   a token that is ALSO an ordinary word in that file (e.g. a stock TTS voice name).

Usage:
  python3 tools/check_public_hygiene.py              # scan every tracked text file
  python3 tools/check_public_hygiene.py PATH...      # scan these files only (fixtures)
  python3 tools/check_public_hygiene.py --hash TOKEN # print the marker line for TOKEN
  python3 tools/check_public_hygiene.py --commits A..B   # scan commit MESSAGES in a range
  python3 tools/check_public_hygiene.py --message-file F # scan a PR title+body text file
Exit 0 = clean, 1 = findings (printed as path:line: kind), 2 = usage / setup error.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKERS = ROOT / '.github' / 'hygiene' / 'markers.sha256'
ALLOW = ROOT / '.github' / 'hygiene' / 'allow.txt'
SALT = 'ovu-public-hygiene-v1:'
MAX_BYTES = 5_000_000

# Fragments, never whole strings: this file must not match its own patterns.
_M = '/mnt' + '/'
LITERALS = [
    ('home-dir path', re.compile(re.escape('/home' + '/mike') + r'\b')),
    ('private repo name', re.compile(re.escape('MIKE' + '-AI'))),
    ('host clients path', re.compile(re.escape(_M + 'clients') + r'\b')),
    ('host platform path', re.compile(re.escape(_M + 'system') + r'\b')),
    ('host mesh path', re.compile(re.escape(_M + 'agent' + '-mesh') + r'\b')),
    ('agent-mesh URI', re.compile(r'[\w.<>-]@' + 'me' + r'sh\b')),
]
# 100.64.0.0/10 (CGNAT; Tailscale hands out addresses from it). The network literal
# '100.64.0.0/10' itself is allowed: SSRF blocklists name it.
_CGNAT = re.compile(r'(?<![\d.])100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.(\d{1,3})\.(\d{1,3})(?![\d.])(/\d+)?')

_TOKEN = re.compile(r'[a-z0-9]+(?:[._-][a-z0-9]+)*')
_WORD = re.compile(r'[a-z0-9]+')


def marker(token: str) -> str:
    return hashlib.sha256((SALT + token.lower()).encode('utf-8')).hexdigest()


def load_markers() -> set[str]:
    if not MARKERS.is_file():
        raise SystemExit(f'hygiene: marker file missing: {MARKERS}')
    out = set()
    for line in MARKERS.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line and not line.startswith('#'):
            if not re.fullmatch(r'[0-9a-f]{64}', line):
                raise SystemExit(f'hygiene: bad marker line in {MARKERS.name}: {line[:20]}...')
            out.add(line)
    return out


def load_allow() -> set[tuple[str, str]]:
    out = set()
    if ALLOW.is_file():
        for line in ALLOW.read_text(encoding='utf-8').splitlines():
            parts = line.split()
            if len(parts) == 2 and not line.startswith('#'):
                out.add((parts[0], parts[1]))
    return out


def candidates(line: str):
    low = line.lower()
    for m in _TOKEN.finditer(low):
        tok = m.group(0)
        yield tok
        if any(c in tok for c in '.-_'):
            yield from re.split(r'[._-]', tok)
    words = _WORD.findall(low)
    for n in (2, 3):
        for i in range(len(words) - n + 1):
            yield ' '.join(words[i:i + n])


def tracked_files() -> list[str]:
    out = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-z'], capture_output=True, check=True)
    return [p for p in out.stdout.decode('utf-8', 'replace').split('\0') if p]


def read_text(path: Path):
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b'\0' in raw:
        return None
    return raw.decode('utf-8', 'replace')


def scan_text(rel, text, markers, allow):
    """Scan one blob of text (file content or a commit message); label findings with `rel`."""
    findings = []
    for n, line in enumerate(text.splitlines(), 1):
        for kind, rx in LITERALS:
            if rx.search(line):
                findings.append((rel, n, kind))
        for m in _CGNAT.finditer(line):
            if m.group(0) == '100.64.0.0/10':
                continue
            findings.append((rel, n, 'CGNAT/Tailscale host address'))
        seen = set()
        for c in candidates(line):
            h = marker(c)
            if h in markers and h not in seen and (rel, h) not in allow:
                seen.add(h)
                findings.append((rel, n, f'private name marker ({h[:12]})'))
    return findings


def scan_commits(rev_range, markers, allow):
    """Scan the full message of every commit in `rev_range` (history is public too)."""
    out = subprocess.run(['git', '-C', str(ROOT), 'log', '--format=%H%x01%B%x02', rev_range],
                         capture_output=True, check=True).stdout.decode('utf-8', 'replace')
    findings, n = [], 0
    for rec in out.split('\x02'):
        rec = rec.strip('\n')
        if not rec:
            continue
        sha, _, msg = rec.partition('\x01')
        n += 1
        findings.extend(scan_text(f'commit:{sha[:10]}', msg, markers, allow))
    return findings, n


def scan_message_file(path, markers, allow):
    """Scan a free-text file (e.g. a PR title+body, which becomes the squash-commit message)."""
    text = Path(path).read_text(encoding='utf-8', errors='replace')
    return scan_text(f'message:{Path(path).name}', text, markers, allow), 1


def report(findings, what):
    for rel, n, kind in findings:
        print(f'{rel}:{n}: {kind}')
    if findings:
        print(f'\nhygiene: FAIL, {len(findings)} finding(s) in {what}. '
              'Replace deployment-private details with neutral examples (acme, example.com, <tenant>).',
              file=sys.stderr)
        return 1
    return 0


def scan(rel_paths, markers, allow, base=ROOT):
    findings = []
    skip = {str(MARKERS.relative_to(ROOT)), str(ALLOW.relative_to(ROOT))}
    for rel in rel_paths:
        if rel in skip:
            continue
        p = Path(rel) if os.path.isabs(rel) else base / rel
        # the path itself can carry a name
        for c in set(candidates(rel)):
            h = marker(c)
            if h in markers and (rel, h) not in allow:
                findings.append((rel, 0, f'private name marker in path ({h[:12]})'))
        text = read_text(p)
        if text is None:
            continue
        findings.extend(scan_text(rel, text, markers, allow))
    return findings


def main(argv):
    if argv[:1] == ['--hash']:
        if len(argv) != 2:
            print('usage: --hash TOKEN', file=sys.stderr)
            return 2
        print(marker(argv[1]))
        return 0
    markers, allow = load_markers(), load_allow()
    if argv[:1] in (['--commits'], ['--message-file']):
        if len(argv) != 2:
            print('usage: --commits REV_RANGE | --message-file FILE', file=sys.stderr)
            return 2
        fn = scan_commits if argv[0] == '--commits' else scan_message_file
        try:
            findings, n = fn(argv[1], markers, allow)
        except (subprocess.CalledProcessError, OSError) as e:
            print(f'hygiene: cannot read {argv[1]}: {e}', file=sys.stderr)
            return 2
        if report(findings, 'commit/PR messages'):
            return 1
        print(f'hygiene: PASS ({n} message(s), {len(markers)} markers)')
        return 0
    paths = argv if argv else tracked_files()
    findings = scan(paths, markers, allow, base=Path.cwd() if argv else ROOT)
    for rel, n, kind in findings:
        print(f'{rel}:{n}: {kind}')
    if findings:
        print(f'\nhygiene: FAIL, {len(findings)} finding(s) in {len({f[0] for f in findings})} file(s). '
              'Replace deployment-private details with config/env and neutral examples '
              '(acme, example.com, <tenant>).', file=sys.stderr)
        return 1
    print(f'hygiene: PASS ({len(paths)} files, {len(markers)} markers)')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

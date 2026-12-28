"""The ready-made pages of default-pages/, placed into canvas-pages at app start.

A missing page is placed. An installed page is replaced by a new one only when both hold:

- the shipped page carries an ``<!-- openvoiceui-version: X -->`` stamp and the installed stamp differs;
- the installed copy is a version the app has shipped (``default-pages/.shipped.json``, written by
  ``tools/write_shipped_pages.py``).

A copy that carries its own changes (the owner's agent arranged a desktop, improved a tool) stays. It is
logged and listed for the platform admin, and can be merged with the new version by hand.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from services.safe_open import Anchored   # no-follow I/O: canvas-pages is agent-writable

logger = logging.getLogger(__name__)

SHIPPED_LIST = '.shipped.json'

# An account belongs to its owner: a page is there because they, or somebody in the account, wanted it. So:
# - a new installation starts with the ready-made tools, without the pages in ON_REQUEST;
# - an installation that is in use never gets another page from an update, only new versions of what it has.
# The EXTRA_PAGES setting names pages an installation did ask for (EXTRA_PAGES=dj-booth,beat-game).
ON_REQUEST = frozenset({'beat-game.html', 'dance-stage.html', 'dj-booth.html', 'sing-along.html'})
ALWAYS = frozenset({'desktop.html'})       # the app cannot be used without it


def may_place(name: str, in_use: bool) -> bool:
    """May this page, which the installation does not have, be put there?"""
    asked = {p.strip().removesuffix('.html') for p in os.environ.get('EXTRA_PAGES', '').split(',')}
    return name in ALWAYS or name.removesuffix('.html') in asked or not (in_use or name in ON_REQUEST)
VERSION_RE = re.compile(r'<!--\s*openvoiceui-version:\s*(\S+)\s*-->')

# A desktop shortcut a hosting setup may place under the Business Hub one. An update keeps it.
_SHORTCUT = re.compile(rb"\{id:'hub-takeoffs',name:'Takeoffs',icon:'estimate-builder',action:'openExternal',"
                       rb"url:'/hub/#/takeoffs'\},")
_SHORTCUT_PLACE = re.compile(rb"^[ \t]*\{id:'business-hub',[^\n]*\n", re.M)

# What a hosting setup may add to or change in an installed page without making it an own page:
# the version stamp, the page-icon meta tag, the shortcut above and the frame padding style (the one
# background colour it sets; any other rule written into that block is an own change).
_HOST_ADDITIONS = (
    re.compile(rb'<!--\s*openvoiceui-version:\s*\S+\s*-->'),
    re.compile(rb'<meta\s+name=["\']page-icon["\'][^<>]*>'),
    _SHORTCUT,
    re.compile(rb'<style id="frame-fix-20261207">\s*html\s*\{\s*background:\s*#[0-9a-fA-F]{3,8};?\s*\}\s*'
               rb'(?:/\*(?:(?!\*/).)*\*/)?\s*</style>', re.S),
)


def normalize(data: bytes) -> bytes:
    """Page content as compared: without the host additions and without white space at line ends.

    A line that held nothing but an addition goes with it."""
    for pattern in _HOST_ADDITIONS:
        parts, pos = [], 0
        for match in pattern.finditer(data):
            start, end = match.span()
            line_start = data.rfind(b'\n', 0, start) + 1
            line_end = data.find(b'\n', end)
            line_end = len(data) if line_end < 0 else line_end + 1
            if line_start >= pos and not data[line_start:start].strip() and not data[end:line_end].strip():
                start, end = line_start, line_end
            parts.append(data[pos:start])
            pos = end
        data = b''.join(parts) + data[pos:]
    return b'\n'.join(line.rstrip() for line in data.split(b'\n')).rstrip(b'\n')


def content_hash(data: bytes) -> str:
    return hashlib.sha256(normalize(data)).hexdigest()


def keep_shortcut(installed: bytes, new: bytes) -> bytes:
    """``new`` with the hosting shortcut the installed page had."""
    had, place = _SHORTCUT.search(installed), _SHORTCUT_PLACE.search(new)
    if not had or not place or _SHORTCUT.search(new):
        return new
    return new[:place.end()] + b'  ' + had.group(0) + b'\n' + new[place.end():]


def extract_version(path: Anchored, max_lines: int = 5) -> str | None:
    """The version stamp in the first lines of a page, or None."""
    try:
        with path.open('r', encoding='utf-8', errors='replace') as f:
            for _, line in zip(range(max_lines), f):
                m = VERSION_RE.search(line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return None


def load_shipped(source_dir: Path) -> dict[str, set[str]]:
    """page name -> hashes of every version shipped. Empty when the list cannot be read."""
    try:
        pages = json.loads(Anchored(source_dir, SHIPPED_LIST).read_text())['pages']
        return {name: set(hashes) for name, hashes in pages.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning('Cannot read the list of shipped pages (%s): installed pages are left as they are', exc)
        return {}


def read_kept(state_path: Path) -> dict[str, dict]:
    """page name -> {installed, shipped, since} for the pages held back at the last start."""
    try:
        pages = json.loads(Path(state_path).read_text(encoding='utf-8'))['pages']
        return {name: entry for name, entry in pages.items() if isinstance(entry, dict)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _write_kept(state_path: Path, kept: dict[str, dict]) -> None:
    state_path = Path(state_path)
    try:
        if not kept and not state_path.exists():
            return
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_name(state_path.name + '.tmp')
        tmp.write_text(json.dumps({'pages': kept}, indent=1, sort_keys=True), encoding='utf-8')
        os.replace(tmp, state_path)
    except OSError as exc:
        logger.warning('Could not record the pages that were kept (non-fatal): %s', exc)


def seed_default_pages(source_dir: Path, dest_dir: Path, state_path: Path) -> None:
    """Place and update the ready-made pages. A page that fails is skipped, never a crash."""
    source_dir, dest_dir = Path(source_dir), Path(dest_dir)
    if not source_dir.is_dir():
        return
    dest_dir.mkdir(parents=True, exist_ok=True)
    shipped = load_shipped(source_dir)
    before = read_kept(state_path)
    kept: dict[str, dict] = {}
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    in_use = any(p.suffix == '.html' for p in dest_dir.iterdir())
    for src in sorted(source_dir.iterdir()):
        if src.name.startswith('.') or not src.is_file():
            continue
        # A single page the app may not write (another owner, read-only) must not stop the boot.
        try:
            dest, shipped_page = Anchored(dest_dir, src.name), Anchored(source_dir, src.name)
            if not dest.exists():
                if not may_place(src.name, in_use):
                    continue
                dest.atomic_write_bytes(shipped_page.read_bytes())   # a full disk leaves no page, not an empty one
                logger.info('Seeded default page: %s', src.name)
                continue
            src_ver = extract_version(shipped_page)
            if src_ver is None:
                continue
            dest_ver = extract_version(dest)
            if dest_ver == src_ver:
                continue
            installed = dest.read_bytes()
            # an empty page holds nothing of anyone's (a write that ran out of disk): it is placed again
            if installed.strip() and content_hash(installed) not in shipped.get(src.name, ()):
                kept[src.name] = {'installed': dest_ver, 'shipped': src_ver,
                                  'since': before.get(src.name, {}).get('since') or now}
                logger.info('Kept installed page %s: it carries its own changes (installed version %s, shipped %s)',
                            src.name, dest_ver, src_ver)
                continue
            from services.canvas_versioning import overwrite_keeping_old
            if overwrite_keeping_old(dest, src.name, keep_shortcut(installed, shipped_page.read_bytes()),
                                     expected=installed):
                logger.info('Re-seeded default page %s (version %s -> %s)', src.name, dest_ver, src_ver)
            else:
                logger.warning('Kept installed page %s: it changed during the update, or no version of it '
                               'could be saved', src.name)
        except OSError as exc:
            logger.warning('Skipped seeding default page %s (non-fatal): %s', src.name, exc)
            if src.name in before:
                kept[src.name] = before[src.name]
    _write_kept(state_path, kept)

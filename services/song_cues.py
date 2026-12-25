"""Song cue sheets for the reacting avatar: where they live and how one is asked for.

The sheets (schema v1, tools/song-cues/) are built off-box: the analysis needs torch,
demucs and beat_this, which this image does not carry. So a new song only leaves a
request record here; `make_cues.py --missing` on the analysis box fills it. Nothing
here ever fakes a sheet, and nothing here may slow or block song delivery.
"""
import json
import logging
import os
import re
import stat
import time

from services.paths import CANVAS_PAGES_DIR
from services.safe_open import Anchored

logger = logging.getLogger(__name__)

CUES_DIR = CANVAS_PAGES_DIR / '_data' / 'song-cues'
REQUESTS_DIR = CUES_DIR / 'requests'
_URL = '/api/canvas/data/song-cues/'


def slugify(filename: str) -> str:
    """Must match tools/song-cues/cuelib.slugify (tests hold the two together)."""
    stem = re.sub(r'\.[^./]+$', '', filename)
    return re.sub(r'[^a-zA-Z0-9\-_]', '_', stem)[:80]


# A sheet belongs to one exact audio file: file names get reused (delete only renames to *.deleted), so a
# sheet counts only when its src_bytes equals the size of the file now on disk. Each sheet is opened once
# and then only stat'ed until it changes: {path: (mtime_ns, size, inode, src_bytes)}.
_SEEN: dict = {}
_MAX_SHEET = 64 * 1024


def _src_bytes(path):
    """src_bytes of one sheet, or None (no sheet, unreadable, not a regular file, or no field)."""
    try:
        st = path.lstat()  # agent-writable folder: never open a link or a FIFO
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_SHEET:
            return None
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        hit = _SEEN.get(str(path))
        if hit and hit[:3] == key:
            return hit[3]
        value = json.loads(Anchored(CANVAS_PAGES_DIR, path).read_bytes(max_bytes=_MAX_SHEET)).get('src_bytes')
        _SEEN[str(path)] = key + (value,)
        return value
    except Exception:  # noqa: BLE001 -- a bad sheet is no sheet
        return None


def existing() -> dict:
    """{sheet file name: src_bytes} for the sheets on disk (once per track list)."""
    try:
        return {p.name: _src_bytes(p) for p in CUES_DIR.glob('cues-*.json')}
    except OSError:
        return {}


def fields(filename: str, size: int, have: dict) -> dict:
    name = f'cues-{slugify(filename)}.json'
    ok = size is not None and have.get(name) == size
    return {'has_cues': ok, 'cues_url': _URL + name if ok else None}


def _is_quick(path) -> bool:
    """A sheet of services/quick_cues.py stands in until the full one comes."""
    try:
        return json.loads(Anchored(CANVAS_PAGES_DIR, path).read_bytes(max_bytes=_MAX_SHEET)).get('made_by') == 'quick'
    except Exception:  # noqa: BLE001
        return False


def request(filename: str, audio_path) -> bool:
    """Record that a song needs a sheet. Fails quiet; the record holds the slug only."""
    try:
        slug = slugify(filename)
        if not slug:
            return False
        try:
            size = os.stat(audio_path).st_size
        except OSError:
            size = None
        sheet = CUES_DIR / f'cues-{slug}.json'
        if size is not None and _src_bytes(sheet) == size and not _is_quick(sheet):
            return False
        Anchored(CANVAS_PAGES_DIR, REQUESTS_DIR / f'{slug}.json').atomic_write_text(
            json.dumps({'v': 1, 'slug': slug, 'requested_at': int(time.time())}), create_dirs=True)
        return True
    except Exception as exc:  # noqa: BLE001 -- never touch song delivery
        logger.warning('song cue request failed: %s', exc)
        return False

"""Song cue sheets for the reacting avatar: where they live and how one is asked for.

The sheets (schema v1, tools/song-cues/) are built off-box: the analysis needs torch,
demucs and beat_this, which this image does not carry. So a new song only leaves a
request record here; `make_cues.py --missing` on the analysis box fills it. Nothing
here ever fakes a sheet, and nothing here may slow or block song delivery.
"""
import json
import logging
import re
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


def existing() -> set:
    """File names of the sheets on disk (one listing per track list, not one stat per track)."""
    try:
        return {p.name for p in CUES_DIR.glob('cues-*.json')}
    except OSError:
        return set()


def fields(filename: str, have: set) -> dict:
    name = f'cues-{slugify(filename)}.json'
    return {'has_cues': name in have, 'cues_url': _URL + name if name in have else None}


def request(filename: str) -> bool:
    """Record that a new song needs a sheet. Fails quiet; the record holds the slug only."""
    try:
        slug = slugify(filename)
        if not slug or (CUES_DIR / f'cues-{slug}.json').exists():
            return False
        Anchored(CANVAS_PAGES_DIR, REQUESTS_DIR / f'{slug}.json').atomic_write_text(
            json.dumps({'v': 1, 'slug': slug, 'requested_at': int(time.time())}), create_dirs=True)
        return True
    except Exception as exc:  # noqa: BLE001 -- never touch song delivery
        logger.warning('song cue request failed: %s', exc)
        return False

"""Each person's light / dark choice for the signed-in pages of this install.

One small JSON file per person in the durable db directory, so the choice follows the person to any
browser and needs no browser storage. The person is always the signed-in one, never a request field.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path

from flask import current_app

from services.biz.store import resolve_location

logger = logging.getLogger(__name__)

THEMES = ('system', 'light', 'dark')


def person_for(kind: str | None, uid: str | None) -> str | None:
    """The person behind a sign-in result, or None (an agent key is not a person)."""
    if kind == 'clerk' and uid:
        return f'clerk:{uid}'
    return 'local:owner' if kind == 'local' else None


def _path(person: str) -> Path:
    hosted = bool(current_app.config.get('CLERK_AUTH_ENABLED')) or \
        os.getenv('CANVAS_REQUIRE_AUTH', '').strip().lower() == 'true'
    _tenant, db_dir = resolve_location(hosted=hosted)
    return db_dir / 'appearance' / (hashlib.sha256(person.encode()).hexdigest() + '.json')


def read_theme(person: str | None) -> tuple[str, bool]:
    """(theme, saved). Nothing saved, a broken file or no storage all read as ('system', False)."""
    if person:
        try:
            with open(_path(person), 'rb') as fh:
                theme = json.loads(fh.read(200)).get('theme')
            if theme in THEMES:
                return theme, True
        except FileNotFoundError:
            pass
        except Exception as exc:                   # noqa: BLE001 -- a page never fails over its colours
            logger.warning('appearance: saved choice unreadable (%s)', type(exc).__name__)
    return 'system', False


def save_theme(person: str, theme: str) -> None:
    """Write atomically: a reader sees the old choice or the new one, never half a file."""
    if theme not in THEMES:
        raise ValueError('unknown theme')
    path = _path(person)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.new-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump({'theme': theme}, fh)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

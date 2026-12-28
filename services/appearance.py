"""Each person's light / dark choice and push-to-talk hotkey for the signed-in pages of this install.

One small JSON file per person in the durable db directory, so the choices follow the person to any
browser and need no browser storage. The person is always the signed-in one, never a request field.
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
HOTKEY_TYPES = ('key', 'mouse')
_HOTKEY_FIELDS = frozenset({'type', 'code', 'label'})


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


def valid_hotkey(value) -> bool:
    """Whether value is one push-to-talk hotkey the browser can use."""
    if not isinstance(value, dict) or set(value) != _HOTKEY_FIELDS:
        return False
    kind, code, label = value['type'], value['code'], value['label']
    if kind not in HOTKEY_TYPES:
        return False
    if not isinstance(label, str) or not (1 <= len(label) <= 64):
        return False
    if kind == 'key':
        return isinstance(code, str) and 1 <= len(code) <= 64
    return isinstance(code, int) and not isinstance(code, bool) and 0 <= code <= 16


def _read_doc(person: str | None) -> dict:
    """The person's saved file as a dict, or {} when missing, broken or no storage."""
    if not person:
        return {}
    try:
        with open(_path(person), 'rb') as fh:
            doc = json.loads(fh.read(4096))
        return doc if isinstance(doc, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:                       # noqa: BLE001 -- a page never fails over its settings
        logger.warning('appearance: saved choice unreadable (%s)', type(exc).__name__)
        return {}


def _write_doc(person: str, doc: dict) -> None:
    """Write atomically: a reader sees the old file or the new one, never half a file."""
    path = _path(person)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.new-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(doc, fh)
        os.chmod(tmp, 0o644)   # mkstemp makes 0600, and then a backup run by another account skips the file
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _clean_doc(doc: dict) -> dict:
    out: dict = {}
    theme = doc.get('theme')
    if theme in THEMES:
        out['theme'] = theme
    hotkey = doc.get('hotkey')
    if valid_hotkey(hotkey):
        out['hotkey'] = {'type': hotkey['type'], 'code': hotkey['code'], 'label': hotkey['label']}
    return out


def read_theme(person: str | None) -> tuple[str, bool]:
    """(theme, saved). Nothing saved, a broken file or no storage all read as ('system', False)."""
    theme = _read_doc(person).get('theme')
    if theme in THEMES:
        return theme, True
    return 'system', False


def _ordered_doc(doc: dict) -> dict:
    """Theme first, then hotkey, so read_theme and read_hotkey both see small files the same way."""
    out: dict = {}
    if 'theme' in doc:
        out['theme'] = doc['theme']
    if 'hotkey' in doc:
        out['hotkey'] = doc['hotkey']
    return out


def save_theme(person: str, theme: str) -> None:
    """Write atomically, keeping the person's hotkey if one is saved."""
    if theme not in THEMES:
        raise ValueError('unknown theme')
    doc = _clean_doc(_read_doc(person))
    doc['theme'] = theme
    _write_doc(person, _ordered_doc(doc))


def read_hotkey(person: str | None) -> tuple[dict | None, bool]:
    """(hotkey, saved). Nothing saved, a broken file or no storage all read as (None, False)."""
    hotkey = _read_doc(person).get('hotkey')
    if valid_hotkey(hotkey):
        return {'type': hotkey['type'], 'code': hotkey['code'], 'label': hotkey['label']}, True
    return None, False


def save_hotkey(person: str, hotkey: dict | None) -> None:
    """Write atomically, keeping the person's theme if one is saved. None clears the hotkey."""
    if hotkey is not None and not valid_hotkey(hotkey):
        raise ValueError('unknown hotkey')
    doc = _clean_doc(_read_doc(person))
    if hotkey is None:
        doc.pop('hotkey', None)
    else:
        doc['hotkey'] = {'type': hotkey['type'], 'code': hotkey['code'], 'label': hotkey['label']}
    # Clearing the last saved choice still writes a valid empty file over any old content.
    _write_doc(person, _ordered_doc(doc))

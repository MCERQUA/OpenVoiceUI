"""The list of apps behind "Search apps" in the connectors menu, and what an account wished for.

config/app-directory.json is a list of apps with one honest state each. It is data about vendors only.
An app is never "connected" because it is in the list: that comes from the connectors themselves.

A `ready` entry also holds how to connect (checked by hand). `draft()` turns it into the same draft an
agent would save, so everything after that (card, key field, test, recipe) is the existing way of
services.custom_connectors. The key is typed only there.

vault/connector-wishes.json, in the account's own folder, for whoever runs the installation to collect:
    {"version": 1, "wishes": [{"app": "jobber", "date": "2026-12-24", "kind": "wish"}]}
kind "wish": the owner pressed "Tell me when it is ready". kind "worked": a connector to this listed app
passed its test and the owner had ticked that how it connects may be offered to others. Nothing else is
written: no key, no host, no account, no person. An app that is not in the list is not noted here (its
recipe, services.connector_recipes, is what tells about it).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Optional

from services import connector_recipes as _recipes
from services import mcp_connectors_proxy as _proxy

logger = logging.getLogger(__name__)

DIRECTORY_PATH = Path(__file__).resolve().parent.parent / 'config' / 'app-directory.json'
WISHES_FILENAME = 'connector-wishes.json'
_LOCK_FILENAME = 'connector-wishes.lock'
KINDS = ('wish', 'worked')


@lru_cache(maxsize=1)
def load() -> dict:
    return json.loads(DIRECTORY_PATH.read_text(encoding='utf-8'))


def get(app_id: str) -> Optional[dict]:
    return next((a for a in load()['apps'] if a['id'] == app_id), None)


def draft(app: dict) -> tuple[dict, dict]:
    """(the draft, what the card shows about where it came from) of a `ready` entry."""
    connect = app['connect']
    body = {
        'kind': 'key', 'name': app['name'], 'summary': app['does'], 'host': connect['host'], 'host_kind': 'shared',
        'auth': connect['auth'], 'headers': connect['headers'], 'test': connect['test'], 'actions': connect['actions'],
        'key_help': ' '.join(f'{n}. {step}' for n, step in enumerate(app['steps'], 1)), 'docs_url': app['link'],
        'why': f'You picked {app["name"]} from the app list.',
    }
    listed = {'app': app['id'], 'checked': app['read'], 'steps': app['steps'], 'note': app.get('note', '')}
    return body, listed


def app_for(definition: dict) -> Optional[dict]:
    """The listed app a connector is for: by the vendor's domain, and by name where a vendor has several."""
    squash = lambda s: re.sub(r'[^a-z0-9]', '', str(s).lower())  # noqa: E731
    domain = _recipes.vendor_domain(str(definition.get('host', '')))
    found = [a for a in load()['apps'] if domain in a['sites']]
    if len(found) > 1:
        found = [a for a in found if squash(a['name']) == squash(definition.get('name', ''))]
    return found[0] if len(found) == 1 else None


def refused_codes(definition: dict) -> list:
    """Status codes, beyond 401 and 403, by which a `ready` app says the key is wrong. Only for its own
    test call: the same host, path and way of sending the key as the hand-checked entry."""
    try:
        app = app_for(definition)
        connect = app.get('connect') if app and app['state'] == 'ready' else None
        if connect and (connect['host'], connect['test']['path'], connect['auth']['type']) == (
                definition['host'], definition['test']['path'], definition['auth']['type']):
            return connect.get('refused', [])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.error('app_directory: list not read (%s)', exc.__class__.__name__)
    return []


# ---------------------------------------------------------------------------
# Wishes
# ---------------------------------------------------------------------------

def _path(tenant: str) -> Path:
    from services import vault as _vault
    return _vault._vault_dir(_proxy._validate_tenant(tenant)) / WISHES_FILENAME


def wishes(tenant: str) -> list:
    """[] when there is none yet. A file that cannot be read raises, so it is never written over."""
    try:
        text = _path(tenant).read_text(encoding='utf-8')
    except FileNotFoundError:
        return []
    found = json.loads(text)['wishes']
    if not isinstance(found, list) or not all(isinstance(w, dict) and w.get('kind') in KINDS for w in found):
        raise ValueError('unexpected shape')
    return found


def _change(tenant: str, app_id: str, kind: str, keep: bool) -> None:
    from services import vault as _vault
    path = _path(tenant)
    _vault.ensure_vault(tenant)
    with _proxy._file_lock(path.with_name(_LOCK_FILENAME)):
        found = wishes(tenant)
        have = any(w['app'] == app_id and w['kind'] == kind for w in found)
        if have == keep:
            return          # the first date stays
        if keep:
            found.append({'app': app_id, 'date': datetime.now(timezone.utc).strftime('%Y-%m-%d'), 'kind': kind})
        else:
            found = [w for w in found if (w['app'], w['kind']) != (app_id, kind)]
        _proxy._atomic_write_json(path, {'version': 1, 'wishes': found})     # 0600: the collector runs as this user


def add_wish(tenant: str, app_id: str) -> None:
    _change(tenant, app_id, 'wish', True)


def note_worked(tenant: str, definition: dict, yes: bool = True) -> None:
    """Never fails the owner's action: the note is for the platform, not for them."""
    try:
        app = app_for(definition)
        if app:
            _change(tenant, app['id'], 'worked', yes)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.error('app_directory: wish file not written (%s)', exc.__class__.__name__)

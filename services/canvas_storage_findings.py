"""Advisory browser-storage findings for canvas pages written OUTSIDE the API.

POST /api/canvas/pages and PUT /api/workspace/file refuse a page that keeps state in
localStorage / sessionStorage / IndexedDB (services/canvas_storage_guard.py). The
agent's usual way of making a page is a plain file write to workspace/canvas-pages/
(the same host dir is bind-mounted into openclaw and OVU), and plugin pages are
copied straight to disk at startup - neither passes the API guard.

This module is the NEWBORN check for those paths. It is ADVISORY: it never blocks,
modifies or reverts a page. When the canvas version watcher sees a page saved (new or
changed) - or a plugin page is copied in - the page is scanned and a finding is kept on
the server, where:
  * the agent sees it ONCE as a [SYSTEM: [probation] ...] note on its next real turn
    (routes/conversation.py, same one-shot pattern as the Suno failure note);
  * GET /api/canvas/storage-findings and GET /api/canvas/lint/<page> show it any time;
  * a WARNING log line names the page, the source and the first offending line.
A later clean save of the same page marks the finding resolved.

State is a JSON file next to usage.db (the VPS is the database), read-modify-write
under an flock so more than one worker process cannot lose an update.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import time
from contextlib import contextmanager
from urllib.parse import quote

from services.paths import DB_PATH
from services.safe_open import Anchored

logger = logging.getLogger(__name__)

FINDINGS_FILENAME = 'canvas-storage-findings.json'
_LOCK_FILENAME = '.canvas-storage-findings.lock'
LABEL = '[probation]'
_MAX_NOTICE_PAGES = 3
_HTML_SUFFIXES = ('.html', '.htm')

# Next to usage.db: a persistent, server-private volume in JamBot (/app/runtime/db), not the
# container layer and not a dir the agent can write (canvas-pages/, uploads/). Overridable in tests.
STATE_DIR = DB_PATH.parent


def _now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


@contextmanager
def _locked():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(STATE_DIR / _LOCK_FILENAME), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _load() -> dict:
    p = Anchored(STATE_DIR, STATE_DIR / FINDINGS_FILENAME)
    try:
        if not p.exists():
            return {'pages': {}}
        data = json.loads(p.read_text(encoding='utf-8', errors='replace', max_bytes=4 * 1024 * 1024))
        if isinstance(data, dict) and isinstance(data.get('pages'), dict):
            return data
    except Exception as exc:
        logger.warning('canvas-storage findings unreadable (%s); starting a fresh record', exc)
    return {'pages': {}}


def _save(data: dict) -> None:
    Anchored(STATE_DIR, STATE_DIR / FINDINGS_FILENAME).atomic_write_text(
        json.dumps(data, indent=1, sort_keys=True))


def is_page(filename: str) -> bool:
    return (not filename.startswith('.')) and filename.lower().endswith(_HTML_SUFFIXES)


def record_scan(filename: str, content, *, source: str = 'file-write',
                notify_agent: bool = True) -> dict | None:
    """Scan one saved canvas page and update its finding. Never raises, never touches the page.

    Returns the open finding (dict) when the page has browser-storage calls, else None.
    """
    try:
        if not is_page(filename):
            return None
        if isinstance(content, bytes):
            content = content.decode('utf-8', errors='replace')
        from services.canvas_storage_guard import find_browser_storage
        found = find_browser_storage(content or '')
        sha = hashlib.sha256((content or '').encode('utf-8', errors='replace')).hexdigest()[:16]
        with _locked():
            data = _load()
            pages = data['pages']
            prev = pages.get(filename)
            if not found:
                if prev and prev.get('status') == 'open':
                    prev.update(status='resolved', resolved_at=_now_iso(), resolved_sha=sha)
                    _save(data)
                    logger.info('%s canvas-storage: %s saved clean - finding resolved', LABEL, filename)
                return None
            if prev and prev.get('status') == 'open' and prev.get('sha') == sha:
                return prev                      # same content seen again (another worker / rescan)
            first = found[0]
            entry = {
                'page': filename,
                'status': 'open',
                'label': LABEL,
                'source': source,
                'sha': sha,
                'count': len(found),
                'apis': sorted({f['api'] for f in found}),
                'first_line': first['line'],
                'first_snippet': first['snippet'][:160],
                'detected_at': _now_iso(),
                'notify_agent': bool(notify_agent),
                'agent_notified_at': None,
            }
            pages[filename] = entry
            _save(data)
        logger.warning('%s canvas-storage: %s (source=%s) keeps state in browser storage: '
                       '%d use(s), line %d: %s', LABEL, filename, source, len(found),
                       first['line'], first['snippet'][:120])
        return entry
    except Exception as exc:
        logger.warning('canvas-storage scan failed for %s: %s', filename, exc)
        return None


def _has_record() -> bool:
    """Cheap stat so a conversation turn with nothing recorded takes no lock and creates no file."""
    try:
        return Anchored(STATE_DIR, STATE_DIR / FINDINGS_FILENAME).exists()
    except Exception:
        return False


def open_findings() -> list[dict]:
    if not _has_record():
        return []
    try:
        with _locked():
            data = _load()
    except Exception as exc:
        logger.warning('canvas-storage findings read failed: %s', exc)
        return []
    return sorted((e for e in data['pages'].values() if e.get('status') == 'open'),
                  key=lambda e: e.get('detected_at') or '', reverse=True)


def finding_for(filename: str) -> dict | None:
    for e in open_findings():
        if e.get('page') == filename:
            return e
    return None


def _no_brackets(text) -> str:
    return str(text).replace('[', '(').replace(']', ')')


def consume_agent_notice() -> str:
    """The one-shot [SYSTEM] note for the agent's next real turn ('' when nothing is new).

    Each open finding is delivered once (agent_notified_at is stamped); a page saved again
    with the same problem in new content gets a new finding and a new note.
    """
    if not _has_record():
        return ''
    try:
        with _locked():
            data = _load()
            todo = [e for e in data['pages'].values()
                    if e.get('status') == 'open' and e.get('notify_agent', True)
                    and not e.get('agent_notified_at')]
            if not todo:
                return ''
            todo.sort(key=lambda e: e.get('detected_at') or '', reverse=True)
            stamp = _now_iso()
            for e in todo:
                e['agent_notified_at'] = stamp
            _save(data)
    except Exception as exc:
        logger.warning('canvas-storage agent notice failed: %s', exc)
        return ''
    # Page names and code go into our [ ... ] tag, and the gateway cuts the message at such brackets.
    shown = [{**e, 'page': _no_brackets(e['page']), 'first_snippet': _no_brackets(e['first_snippet'])}
             for e in todo[:_MAX_NOTICE_PAGES]]
    parts = [f"{e['page']} ({e['count']} use(s) of {'/'.join(e['apis'])}, line {e['first_line']}: "
             f"{e['first_snippet'][:80]})" for e in shown]
    more = f' and {len(todo) - len(shown)} more' if len(todo) > len(shown) else ''
    first_id = quote(todo[0]['page'].rsplit('.', 1)[0], safe='')      # the real name, written for an address
    return (
        f'[SYSTEM: {LABEL} canvas check (advisory - nothing was blocked or changed): canvas page(s) '
        f'written straight to disk keep state in browser storage: {"; ".join(parts)}{more}. '
        'Browser storage is lost on another device or browser and you can never see it. '
        'When you next work on that page, move its state to the server: on load GET '
        '/api/canvas/data/<page>-state.json ({} when new), on change POST the JSON back to the same URL; '
        'if it already has saved browser data, POST that old value to the server once on init, then '
        f'server only. Details: curl -s http://localhost:5001/api/canvas/lint/{first_id} . '
        'Do not bring this up unless the user is working on that page.]\n\n'
    )

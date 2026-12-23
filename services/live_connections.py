"""Connections this account already has, as read-only rows in the connectors list.

A row says "connected" only when a read-only check said so, and carries the time of that check. The list is
answered at once from the last answer; a check older than FRESH_S is started on a thread of its own.

All of it is memory of this process. The app is one threaded process per account, so there is one copy;
with several worker processes each would check and remember for itself, and two loads could differ.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

PREFIX = 'live_'
FRESH_S = 600
CHECK_LIMIT_S = 60
# A check someone else ran (collector, host job) older than this says nothing about today.
SOURCE_MAX_AGE = timedelta(hours=48)

# Run on our own sign-in. What they are comes from routes/hub_connectors.py.
MANAGED = {
    'google_ads': {'name': 'Google Ads', 'category': 'Social & Marketing', 'icon': 'google',
                   'description': 'Your Google Ads campaigns and numbers.'},
    'ga4_gsc': {'name': 'Website traffic and Google Search', 'category': 'Analytics & Search', 'icon': 'googleanalytics',
                'description': 'Your website visitors and how you show up in Google Search.'},
    'social': {'name': 'Social accounts', 'category': 'Social & Marketing', 'icon': '',
               'description': 'Your social pages for posting.'},
}
# Own sign-ins (credential ids) that are the same service as one of these rows.
SAME_SERVICE = {'ga4_gsc': ('google_analytics', 'google_search_console'), 'social': ('facebook', 'instagram')}

_ID_RE = re.compile(r'[a-z0-9_]{1,40}')
_lock = threading.Lock()
_plugins: dict = {}   # id -> (what the row says, check)
_records: dict = {}   # (tenant, id) -> what is known about it
_clock = time.monotonic


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _parse(value):
    try:
        when = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return when if when.tzinfo else None


def register_plugin(plugin_id: str, meta, modules) -> bool:
    """A plugin that says it is a connection (plugin.json `connection`, plus connection_state() in a route
    module). Anything wrong with it is logged and ignored: it never stops the start."""
    try:
        check = next((f for f in (getattr(m, 'connection_state', None) for m in modules) if callable(f)), None)
        cid, name = meta.get('id'), meta.get('name')
        if (check is None or not isinstance(cid, str) or not _ID_RE.fullmatch(cid) or cid in MANAGED
                or cid in _plugins or not isinstance(name, str) or not name.strip()):
            logger.warning('[Plugin:%s] connection ignored: needs a new id, a name and connection_state()', plugin_id)
            return False

        def text(key, limit):
            value = meta.get(key)
            return value.strip()[:limit] if isinstance(value, str) else ''

        _plugins[cid] = ({'name': text('name', 80), 'category': text('category', 60) or 'Connections',
                          'description': text('description', 300), 'icon': text('icon', 40),
                          'managed_by': 'JamBot' if meta.get('managed_by') == 'JamBot' else ''},
                         _plugin_check(check))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning('[Plugin:%s] connection ignored: %s', plugin_id, type(exc).__name__)
        return False


def _plugin_check(connection_state):
    def check():
        answer = connection_state()
        if answer is not True and answer is not False:
            raise ValueError('connection_state() must answer True or False')
        return answer, _iso(_utcnow())
    return check


def _managed_check(cid: str, tenant: str):
    """(True / False, time) or (None, time): the source names a connection but has no recent check of it."""
    def check():
        from routes.hub_connectors import _connector_state
        state = _connector_state(cid, tenant, None)
        if state.get('status') == 'not_connected':
            return False, _iso(_utcnow())
        if state.get('status') != 'connected' or state.get('connected') is not True:
            raise RuntimeError('no answer')
        when = _parse(state.get('checked_at'))
        if when is None or when > _utcnow() + timedelta(minutes=5):
            return None, ''
        return (True if _utcnow() - when <= SOURCE_MAX_AGE else None), _iso(when)
    return check


def is_live_id(value) -> bool:
    """Is this the id of one of these rows? They are read only: no switch, no disconnect, no policy."""
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return False
    cid = value[len(PREFIX):]
    return cid in MANAGED or cid in _plugins


def _run(app, record: dict, check) -> None:
    answer, at, returned = None, '', False
    try:
        with app.app_context():
            answer, at = check()
        returned = True
    except Exception as exc:  # noqa: BLE001 -- the text may name an account: log the kind only
        logger.warning('live connection check failed: %s', type(exc).__name__)
    with _lock:
        if _clock() - record['started'] > CHECK_LIMIT_S:
            answer, at, returned = None, '', False    # too late counts as failed
        record.update(started=None, tried=_clock(), answer=answer)
        if at:
            record['at'] = at
        if returned:
            record['seen'] = answer is not False      # there is a connection to speak of


def _look(app, key, check) -> dict:
    """What is known now; starts a check when that is old. Never waits for one."""
    with _lock:
        record = _records.setdefault(key, {'started': None, 'tried': None, 'answer': None, 'at': '', 'seen': False})
        if record['started'] is None and (record['tried'] is None or _clock() - record['tried'] >= FRESH_S):
            record['started'] = _clock()
            record['thread'] = threading.Thread(target=_run, args=(app, record, check), daemon=True,
                                                name=f'live-connection-{key[1]}')
            record['thread'].start()
        overdue = record['started'] is not None and _clock() - record['started'] > CHECK_LIMIT_S
        if overdue:
            state = 'unknown'
        elif record['tried'] is None:
            state = 'checking'
        else:
            state = {True: 'connected', False: ''}.get(record['answer'], 'unknown')   # '' = not listed
        return {'state': state, 'checked_at': record['at'], 'seen': record['seen']}


def add_rows(rows: list, app, tenant) -> None:
    """Add this account's rows to the connectors list. `tenant` is the server's own, never the caller's;
    without one, only the account's own plugins are asked."""
    sources = [(cid, meta, check, False) for cid, (meta, check) in _plugins.items()]
    if tenant:
        sources += [(cid, {**meta, 'managed_by': 'JamBot'}, _managed_check(cid, tenant), True)
                    for cid, meta in MANAGED.items()]
    for cid, meta, check, managed in sources:
        known = _look(app, (tenant or '', cid), check)
        state = known['state']
        # A JamBot-run row exists only once a check of it has succeeded: most accounts have none, and a source
        # that never says when it looked would read "could not check" forever.
        if not state or (managed and not (known['seen'] and known['checked_at'])):
            continue
        same = SAME_SERVICE.get(cid, (cid,))
        own = [r for r in rows if r['id'] in same or str(r.get('name', '')).lower() == meta['name'].lower()]
        if any(r['connected'] for r in own):
            continue                                  # their own sign-in wins
        if own and managed and state != 'connected':
            continue                                  # keep the offer to sign in
        rows[:] = [r for r in rows if r not in own]
        connected = state == 'connected'
        rows.append({
            'id': PREFIX + cid, 'name': meta['name'], 'description': meta['description'],
            'unlocks': meta['description'], 'icon': meta['icon'], 'group': 'Connections',
            'category': meta['category'], 'provider': '',
            'live': {'state': state, 'checked_at': known['checked_at'], 'managed_by': meta['managed_by']},
            'connected': connected, 'enabled': connected, 'platform_configured': True,
            'account': '', 'account_detail': None, 'connected_at': '', 'scopes': [], 'docs_url': '', 'fills': '',
        })

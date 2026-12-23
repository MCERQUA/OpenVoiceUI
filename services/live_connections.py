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
SHOWN_S = 3600          # an older answer is not called "connected" any more: the row says "checking" until the new one is in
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

_ID_RE = re.compile(r'[a-z0-9_]{1,40}')
_lock = threading.Lock()
_plugins: dict = {}   # id -> (what the row says, check, plugin)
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
                         _plugin_check(check), plugin_id)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning('[Plugin:%s] connection ignored: %s', plugin_id, type(exc).__name__)
        return False


def forget_plugin(plugin_id: str) -> None:
    """An uninstalled plugin has no connection to show."""
    for cid in [cid for cid, entry in _plugins.items() if entry[2] == plugin_id]:
        _plugins.pop(cid, None)


def _plugin_check(connection_state):
    def check():
        answer = connection_state()
        if answer is not True and answer is not False:
            raise ValueError('connection_state() must answer True or False')
        return answer, _iso(_utcnow()), True
    return check


def _managed_check(cid: str, tenant: str):
    """(answer, time, is there something to show). Answer None: the source names a connection, but has no recent
    check of it. It is shown when a check was made or failed; a source that never says when it looked stays away."""
    def check():
        from routes.hub_connectors import _connector_state
        state = _connector_state(cid, tenant, None)
        if state.get('status') == 'not_connected':
            return False, _iso(_utcnow()), False
        if state.get('status') != 'connected' or state.get('connected') is not True:
            raise RuntimeError('no answer')
        when = _parse(state.get('checked_at'))
        if when is None or when > _utcnow() + timedelta(minutes=5):
            return None, '', state.get('check_failed') is True
        return (True if _utcnow() - when <= SOURCE_MAX_AGE else None), _iso(when), True
    return check


def is_live_id(value) -> bool:
    """Is this the id of one of these rows? They are read only: no switch, no disconnect, no policy."""
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return False
    cid = value[len(PREFIX):]
    return cid in MANAGED or cid in _plugins


def _run(app, record: dict, check) -> None:
    answer, at, show, returned = None, '', False, False
    try:
        with app.app_context():
            answer, at, show = check()
        returned = True
    except Exception as exc:  # noqa: BLE001 -- the text may name an account: log the kind only
        logger.warning('live connection check failed: %s', type(exc).__name__)
    with _lock:
        if _clock() - record['started'] > CHECK_LIMIT_S:
            answer, at, returned = None, '', False    # too late counts as failed
        record.update(started=None, tried=_clock(), answer=answer)
        if at or answer is False:
            record['at'] = '' if answer is False else at      # when it last worked
        if returned:
            record['seen'] = show or (answer is None and record['seen'])      # once proven, it does not vanish unsaid


def _look(app, key, check, fresh=FRESH_S) -> dict:
    """What is known now; starts a check when that is old. Never waits for one."""
    with _lock:
        record = _records.setdefault(key, {'started': None, 'tried': None, 'answer': None, 'at': '', 'seen': False})
        if record['started'] is None and (record['tried'] is None or _clock() - record['tried'] >= fresh):
            record['started'] = _clock()
            record['thread'] = threading.Thread(target=_run, args=(app, record, check), daemon=True,
                                                name=f'live-connection-{key[1]}')
            try:
                record['thread'].start()
            except RuntimeError as exc:               # no thread to be had: could not check, try again later
                logger.warning('live connection check not started: %s', type(exc).__name__)
                record.update(started=None, tried=_clock(), answer=None)
        overdue = record['started'] is not None and _clock() - record['started'] > CHECK_LIMIT_S
        if overdue:
            state = 'unknown'
        elif record['tried'] is None or (record['answer'] is True and _clock() - record['tried'] > SHOWN_S):
            state = 'checking'
        else:
            state = {True: 'connected', False: ''}.get(record['answer'], 'unknown')   # '' = not listed
        return {'state': state, 'checked_at': record['at'], 'seen': record['seen']}


def _sources(tenant) -> list:
    sources = [(cid, meta, check, False) for cid, (meta, check, _) in list(_plugins.items())]
    if tenant:
        sources += [(cid, {**meta, 'managed_by': 'JamBot'}, _managed_check(cid, tenant), True)
                    for cid, meta in MANAGED.items()]
    return sources


def set_up(app, tenant) -> list:
    """Ids of the services a check has found connected on this account, for the agent. One that has not been checked
    yet is not named; its check starts here and is never waited for, so the next turn knows. It stays named while a
    later check gets no answer, and goes when a check says it is not connected."""
    return sorted(cid for cid, _, check, _ in _sources(tenant)
                  if _look(app, (tenant or '', cid), check, SHOWN_S)['checked_at'])


def add_rows(rows: list, app, tenant) -> bool:
    """Add this account's rows to the connectors list; True = an answer is on its way, look again soon.
    `tenant` is the server's own, never the caller's; without one, only the account's own plugins are asked."""
    checking = False
    for cid, meta, check, managed in _sources(tenant):
        known = _look(app, (tenant or '', cid), check)
        state = known['state']
        checking = checking or state == 'checking'
        # Most accounts have no JamBot-run connection: such a row waits until there is something to show.
        if not state or (managed and not known['seen']):
            continue
        # The offer to sign in to the same service. Connectors the owner made are theirs and never touched.
        own = [r for r in rows if not r.get('custom')
               and (r['id'] == cid or str(r.get('name', '')).lower() == meta['name'].lower())]
        if any(r['connected'] for r in own):
            continue                                  # their own sign-in wins
        connected = state == 'connected'
        if own and managed and not connected:
            continue
        if connected:                                 # only a proven connection takes the place of the offer
            rows[:] = [r for r in rows if r not in own]
        rows.append({
            'id': PREFIX + cid, 'name': meta['name'], 'description': meta['description'],
            'unlocks': meta['description'], 'icon': meta['icon'], 'group': 'Connections',
            'category': meta['category'], 'provider': '',
            'live': {'state': state, 'checked_at': known['checked_at'], 'managed_by': meta['managed_by']},
            'connected': connected, 'enabled': connected, 'platform_configured': True,
            'account': '', 'account_detail': None, 'connected_at': '', 'scopes': [], 'docs_url': '', 'fills': '',
        })
    return checking

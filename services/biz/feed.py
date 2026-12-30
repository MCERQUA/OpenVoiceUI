"""services/biz/feed.py — the client feed: GET /api/biz/v1/feed (feed app phase 2, steps 1-2).

One card feed per business, for its owner: what happened in their system, and what waits for them.
It is a PROJECTION, not a store. Cards are rebuilt on every request from records that already exist;
the only thing the feed keeps is what the owner did to a card (the `feed_state` core collection: saved,
folders, read, done, approved). Contract: the card model of the feed app design section 2 (the same
one Mike's host-side feed uses), so one renderer can draw both.

Sources ("adapters"). Each returns {status, reason, cards}; status is one of
    live | empty | unreachable | refused | not_connected | sandbox
and a source that could not be read says so. It never shows up as "nothing happened".

    records   local: this business's own activity log (business.db). One card per record that was
              created or changed (the newest ACTIVITY_LIMIT activity rows). Values an agent wrote that
              wait for a person's check (source.flags) make the card "needs you".
    course    read-through: the Brand Launch Course state from the platform service (:6350), asked for
              THIS store's tenant only (X-Tenant = store.tenant, never anything from the request). The
              answer must name the same tenant or the whole source is refused (a misbound platform answer
              never becomes a card: TENANT CHECK 1). Items waiting for the owner (awaiting_client) are
              approval cards; Approve = the platform's existing POST /api/course/confirm, sent with the
              owner's own session and this store's tenant.
    canvas    local: this container's own canvas manifest (the pages the agent made for this business).
    deliverables  local: what this business's own agent posted to the owner (`feed_post`, written only
              through POST /api/biz/v1/feed/posts: services/biz/feed_posts.py). A post that answers a card
              (reply_to) and an owner's comment are updates on that card, never cards of their own.
    promises  host snapshot, this tenant only: <db dir>/feed-inbound/promises.json, written by the host
              (operator-repo scripts/feed/client-feed-inbound.py) from the promise registry rows whose OWN tenant
              field is this business. Read-only cards (follow-ups set, sent, not confirmed, cancelled).
    social    host snapshot, this tenant only: <db dir>/feed-inbound/social.json, the social posts being
              prepared for this business (the social-post job store). Read-only. The platform's pending-posts
              route is never read: it returns every tenant's posts (platformOnly), and its tables are not in
              the platform database (measured 2026-12-02: GET /api/social/pending -> 500).
              A snapshot is checked like a platform answer (TENANT CHECK 1): it must name this business,
              or nothing from it is shown. A missing snapshot is `not_connected`, an unreadable one
              `unreachable`, an old one (the host sync stopped) `unreachable` with its cards and its age.

Isolation (jail cell). The tenant is the store's (JAMBOT_TENANT, verified against meta.tenant when the
store opened). No route takes a tenant (routes/biz.py refuses one). An action names a card id, and the
card must be in THIS business's projection or the action is 404 and nothing is written or sent
(TENANT CHECK 2). Platform-sourced card refs carry the tenant (`<tenant>/<item>`), so the same course
item never has the same card id in two businesses.

State is on the server only: nothing in the browser stores any of it (no browser storage of any kind).
An action needs If-Match: <state_version> (0 for a card never acted on): a stale one is
409, never last-write-wins. A repeated idempotency key replays the stored answer and writes nothing.
There is no DELETE: "done" hides a card from the main views and keeps it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

FEED_VERSION = 1
RECENT_HOURS = 48
ACTIVITY_LIMIT = 500
FLAGGED_LIMIT = 1000
MAX_LIMIT = 200
VIEWS = ('needs', 'recent', 'favorites', 'done', 'all')
SYSTEM_COLLECTIONS = ('feed_state', 'feed_post', 'owner_fact', '__probe__')
SOURCES = ('records', 'course', 'canvas', 'social', 'promises', 'deliverables')
LOG_VERBS = ('favorite', 'unfavorite', 'read', 'archive', 'unarchive', 'folder')
LATER_VERBS = {
    'edit': 'Edit is not an owner action on this feed: comment, and your assistant posts the change',
    'withdraw': 'Withdraw is not an owner action on this feed: your assistant withdraws its own posts',
}
COMMENT_MAX = 2000
INBOUND_DIR = 'feed-inbound'
INBOUND_SCHEMA = 'feed-inbound/1'
INBOUND_STALE_H = 3          # the host writes each snapshot every 20 min; 3 h old = the sync stopped
INBOUND_MAX_BYTES = 2 * 1024 * 1024
INBOUND_MAX_ITEMS = 300
CARD_ID_RE = re.compile(r'^c-[0-9a-f]{10}\Z')
IDEM_RE = re.compile(r'^[A-Za-z0-9_.:-]{8,80}\Z')
FOLDER_RE = re.compile(r'^[^\x00-\x1f]{1,40}\Z')
MAX_FOLDERS = 20
PLATFORM_TIMEOUT_S = 3.0
LOGO_HEIGHT_DEFAULT = 44      # px; the owner feed's business-logo header
LOGO_HEIGHT_MIN, LOGO_HEIGHT_MAX = 24, 160

_CHANNEL_WORDS = {'sms': 'from a text', 'voice': 'from a call', 'email': 'from an email',
                  'photo': 'from a photo', 'web': 'from the web', 'manual': 'by hand', 'import': 'from an import'}
_TYPE_WORDS = {'created': 'added', 'updated': 'changed', 'archived': 'put away', 'unarchived': 'brought back',
               'flags_confirmed': 'checked'}
_COURSE_STATUS = {'awaiting_client': 'open', 'awaiting_verify': 'delivered', 'done': 'confirmed',
                  'in_progress': 'in_progress', 'queued': 'open', 'locked': 'info', 'not_applicable': 'closed'}

_locks_guard = threading.Lock()
_locks: dict = {}


class FeedError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra

    def to_dict(self):
        return {'error': self.message, 'code': self.code, **self.extra}


def card_id(stype: str, ref: str) -> str:
    """The card id contract (design section 2): stable across rebuilds, same formula as Mike's feed."""
    return 'c-' + hashlib.sha1((stype + ref).encode()).hexdigest()[:10]


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _parse(v):
    if not v or not isinstance(v, str):
        return None
    try:
        dt = datetime.fromisoformat(v.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    if not 1970 <= dt.year <= 2100:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _who(by: str | None) -> str:
    by = by or ''
    if by.startswith(('clerk:', 'local:')):
        return 'you'
    if by.startswith('agent:'):
        return 'your assistant'
    return 'the system'


def _short(text, n=90):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= n else text[:n - 1].rstrip() + '…'


def _source(status, reason, cards=None, **extra):
    return {'status': status, 'reason': reason, 'cards': cards or [], **extra}


def _card(*, stype, ref, kind, title, body, author, at, status='info', needs_you=False, url=None,
          approvable=False, flags=None, updates=None):
    return {
        'id': card_id(stype, ref), 'kind': kind, 'title': _short(title), 'body': body, 'author': author,
        'owner': None, 'tenant': None, 'at': at, 'source': {'type': stype, 'ref': ref, 'url': url},
        'ledger_id': None, 'status': status, 'needs_you': bool(needs_you), 'flags': list(flags or []),
        'updates': list(updates or []), 'thread': {'root': None, 'members': [], 'edges': [], 'final': None},
        'media': [], '_approvable': bool(approvable),
    }


# ── adapter: records (this business's own activity log) ───────────────────────────────────────
def records_source(store, now) -> dict:
    """One card per record in the newest ACTIVITY_LIMIT activity rows, PLUS every record whose values an agent
    flagged for a person's check, read from the records themselves (never from the window: a flagged record
    must not drop out of needs-you because 500 newer edits happened elsewhere). A full window is `truncated`."""
    reg = store.registry
    marks = ','.join('?' * len(SYSTEM_COLLECTIONS))
    with store._read() as conn:
        acts = conn.execute(
            f'SELECT id, at, collection, record_id, type, by, channel FROM activity '
            f'WHERE tenant = ? AND collection IS NOT NULL AND record_id IS NOT NULL '
            f'AND collection NOT IN ({marks}) ORDER BY id DESC LIMIT ?',
            (store.tenant, *SYSTEM_COLLECTIONS, ACTIVITY_LIMIT)).fetchall()
        truncated = len(acts) >= ACTIVITY_LIMIT
        flagged_rows = conn.execute(
            f"SELECT id, collection FROM records WHERE tenant = ? AND archived_at IS NULL "
            f"AND collection NOT IN ({marks}) "
            f"AND json_array_length(COALESCE(source, '{{}}'), '$.flags') > 0 ORDER BY updated_at DESC LIMIT ?",
            (store.tenant, *SYSTEM_COLLECTIONS, FLAGGED_LIMIT + 1)).fetchall()
        flagged_total = len(flagged_rows)
        flagged_capped = flagged_total > FLAGGED_LIMIT
        if flagged_capped:
            truncated = True
            flagged_rows = flagged_rows[:FLAGGED_LIMIT]
            flagged_total = conn.execute(
                f"SELECT COUNT(*) FROM records WHERE tenant = ? AND archived_at IS NULL "
                f"AND collection NOT IN ({marks}) "
                f"AND json_array_length(COALESCE(source, '{{}}'), '$.flags') > 0",
                (store.tenant, *SYSTEM_COLLECTIONS)).fetchone()[0]
        in_window = {a['record_id'] for a in acts}
        missing = [r['id'] for r in flagged_rows if r['id'] not in in_window]
        extra = []
        for i in range(0, len(missing), 400):
            chunk = missing[i:i + 400]
            extra += conn.execute(
                f'SELECT id, at, collection, record_id, type, by, channel FROM activity '
                f'WHERE tenant = ? AND record_id IN ({",".join("?" * len(chunk))}) ORDER BY id DESC',
                (store.tenant, *chunk)).fetchall()
        ids = sorted(in_window | set(missing))
        recs = {}
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            for r in conn.execute(f'SELECT id, collection, data, source, archived_at FROM records '
                                  f'WHERE tenant = ? AND id IN ({",".join("?" * len(chunk))})',
                                  (store.tenant, *chunk)).fetchall():
                recs[r['id']] = r
    if not acts and not missing:
        return _source('empty', 'Nothing has been recorded in this business yet', truncated=False,
                       needs_total=0, needs_not_shown=0)
    by_record: dict = {}
    for a in sorted(list(acts) + list(extra), key=lambda a: a['id']):     # oldest first
        by_record.setdefault((a['collection'], a['record_id']), []).append(a)
    for rid in missing:                       # flagged, but no activity row at all: still a card
        r = next(x for x in flagged_rows if x['id'] == rid)
        by_record.setdefault((r['collection'], rid), [])
    cards = []
    for (coll, rid), rows in by_record.items():
        rec = recs.get(rid)
        spec = reg.get(coll) or {}
        if rec is None or spec.get('system'):
            continue
        data = json.loads(rec['data'] or '{}')
        secrets = set(reg.secret_fields(coll))
        tf = spec.get('title_field')
        name = data.get(tf) if tf and tf not in secrets else None
        label = spec.get('label') or coll
        first = rows[0] if rows else None
        verb = _TYPE_WORDS.get(first['type'], first['type']) if first else 'waits for your check'
        how = _CHANNEL_WORDS.get((first['channel'] if first else '') or '', '')
        title = f'{label} {verb}' + (f': {name}' if name else '')
        body = (f'{label} {verb} by {_who(first["by"])}' if first else f'{label} {verb}') + \
            (f' {how}' if how else '') + '.'
        src = json.loads(rec['source']) if rec['source'] else {}
        flagged = [f for f in (src.get('flags') or []) if isinstance(f, str)]
        updates = [{'id': f'a{r["id"]}', 'at': r['at'], 'by': _who(r['by']),
                    'kind': 'update', 'text': f'{label} {_TYPE_WORDS.get(r["type"], r["type"])} by {_who(r["by"])}',
                    'full': True} for r in rows[1:]]
        cards.append(_card(stype='record', ref=f'{coll}/{rid}', kind='notice', title=title, body=body,
                           author=_who(first['by']) if first else 'your assistant', at=first['at'] if first else None,
                           status='info', needs_you=bool(flagged) and not rec['archived_at'],
                           flags=(['needs-check'] if flagged else []) + (['archived'] if rec['archived_at'] else []),
                           updates=updates))
    shown_needs = sum(1 for c in cards if c['needs_you'])
    not_shown = max(0, flagged_total - shown_needs) if flagged_capped else 0
    reason = f'{len(cards)} record{"s" if len(cards) != 1 else ""} with recent activity'
    if len(acts) >= ACTIVITY_LIMIT:
        reason += f'; showing the newest {ACTIVITY_LIMIT} changes (older changes are not in the feed'
        reason += ')' if flagged_capped else '; every value waiting for your check still is)'
    if flagged_capped:
        reason += (f'; {flagged_total} records have values waiting for your check; that list was cut at '
                   f'{FLAGGED_LIMIT}, so {not_shown} of them {"is" if not_shown == 1 else "are"} not shown here')
    return _source('live', reason, cards, truncated=truncated, needs_total=flagged_total,
                   needs_not_shown=not_shown)


# ── adapter: course (platform read-through, this tenant only) ────────────────────────────────
def _platform_base():
    from services.biz import hub
    return hub.platform_base()


def _platform(method, base, path, tenant, *, body=None, token=None):
    headers = {'X-Tenant': tenant, 'User-Agent': 'jambot-biz-feed/1', 'Accept': 'application/json'}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=PLATFORM_TIMEOUT_S) as r:      # noqa: S310 (fixed base)
            return r.status, json.loads(r.read(4 * 1024 * 1024) or b'null')
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read(64 * 1024) or b'null')
        except ValueError:
            payload = None
        return e.code, payload
    except (urllib.error.URLError, OSError, ValueError):
        return None, None


def _confirmed_course_text(status):
    return 'Done.' if status == 'done' else 'You confirmed this step. It is waiting for verification.'


def course_source(store, now, *, sandbox=None) -> dict:
    if sandbox:
        return _source('sandbox', 'Not shown in a dev sandbox: the course belongs to the dev server\'s real business')
    base = _platform_base()
    if not base:
        return _source('unreachable', 'The course is not connected to this server')
    tenant = store.tenant                                   # never from the request
    from services.biz import hub
    st, body = hub._cached(('feed-course', base, tenant),
                           lambda: _platform('GET', base, f'/api/course/state?tenant={tenant}', tenant))
    if st == 404:
        return _source('empty', 'This business has no course set up')
    if st in (401, 403):
        return _source('refused', f'The course service refused this server ({st})')
    if st != 200 or not isinstance(body, dict):
        return _source('unreachable', 'The course service could not be reached from this server')
    # TENANT CHECK 1: the answer must be about THIS business. A platform that answered for another
    # business (a misbound caller, a proxy that dropped X-Tenant) never becomes a card here.
    if body.get('tenant') != tenant:
        logger.error('biz feed: course answer named tenant %r, this store is %r: refused',
                     str(body.get('tenant'))[:40], tenant)
        return _source('refused', 'The course service answered for a different business; nothing from it is shown')
    cards = []
    groups = [m.get('items') or [] for m in body.get('modules') or [] if isinstance(m, dict)]
    groups += [s.get('items') or [] for s in body.get('sprints') or [] if isinstance(s, dict)]
    from services.biz import questions as _questions
    suppressed_course = _questions.covered_course_items(store)
    recent = now - timedelta(hours=RECENT_HOURS)
    for items in groups:
        for it in items:
            if not isinstance(it, dict) or not isinstance(it.get('id'), str):
                continue
            if it['id'] in suppressed_course:
                continue
            state = it.get('state') if isinstance(it.get('state'), dict) else {}
            status = state.get('status')
            at = state.get('updated_at') or None
            waiting = status == 'awaiting_client'
            done_recently = status in ('done', 'awaiting_verify') and (_parse(at) or recent) > recent
            if not (waiting or done_recently):
                continue
            title = it.get('client_title') or it.get('title') or it['id']
            why = _short(it.get('why') or '', 400)
            if waiting:
                body_text = (why + ' ' if why else '') + 'Tap Approve once you have done this.'
            else:
                body_text = _confirmed_course_text(status)
            cards.append(_card(stype='course', ref=f'{tenant}/{it["id"]}',
                               kind='approval' if waiting else 'notice', title=title, body=body_text,
                               author='your Brand Launch Course', at=at,
                               status=_COURSE_STATUS.get(status, 'info'), needs_you=waiting, approvable=waiting,
                               url='/pages/brand-course.html'))
            cards[-1]['_item'] = it['id']
    return _source('live', f'{sum(1 for c in cards if c["needs_you"])} course step(s) wait for you', cards)


def course_confirm(store, item_id: str, token: str | None) -> dict:
    """Approve = the platform's existing POST /api/course/confirm, for THIS store's tenant, as the owner."""
    base = _platform_base()
    if not base:
        raise FeedError(503, 'course_unreachable', 'The course is not connected to this server')
    if not token:
        raise FeedError(503, 'approve_unavailable', 'Approving a course step needs a signed-in session')
    tenant = store.tenant
    st, body = _platform('POST', base, f'/api/course/confirm?tenant={tenant}', tenant,
                         body={'item_id': item_id}, token=token)
    from services.biz import hub
    with hub._cache_lock:
        hub._cache.pop(('feed-course', base, tenant), None)
    if st == 409:
        raise FeedError(409, 'not_confirmable', 'The course says this step cannot be confirmed now',
                        status_now=(body or {}).get('status') if isinstance(body, dict) else None)
    if st in (401, 403):
        raise FeedError(502, 'course_refused', f'The course service refused the approval ({st})')
    if (st != 200 or not isinstance(body, dict) or body.get('ok') is not True or body.get('error')
            or body.get('item_id') != item_id or body.get('tenant', tenant) != tenant
            or body.get('status') not in ('done', 'awaiting_verify')
            or body.get('to', body['status']) != body['status']
            or body.get('from', 'awaiting_client') not in ('awaiting_client', 'queued')):
        raise FeedError(502, 'course_unreachable', 'The course service did not confirm the approval')
    if body.get('changed') is False and body['status'] == 'done':
        raise FeedError(409, 'already_confirmed', 'This step was already completed. Refresh to see its status.')
    if body.get('changed') is not True:
        raise FeedError(502, 'course_unreachable', 'The course service did not confirm the approval')
    return {'system': 'course', 'item_id': item_id, 'status': body['status'], 'changed': True}


# ── adapter: canvas (this container's own manifest) ──────────────────────────────────────────
def canvas_source(now, *, sandbox=None) -> dict:
    if sandbox:
        return _source('sandbox', 'Not shown in a dev sandbox: the pages belong to the dev server\'s real business')
    import routes.canvas as canvas
    path = canvas.CANVAS_MANIFEST_PATH
    if not path.exists():
        return _source('empty', 'No pages have been made yet')
    try:
        manifest = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return _source('unreachable', 'The page list could not be read')
    pages = manifest.get('pages') if isinstance(manifest, dict) else None
    if isinstance(pages, dict):
        pages = list(pages.values())
    if not isinstance(pages, list):
        return _source('unreachable', 'The page list is not in the expected shape')
    cards = []
    for p in pages:
        if not isinstance(p, dict) or not isinstance(p.get('id'), str):
            continue
        fname = p.get('filename') if isinstance(p.get('filename'), str) else None
        made, changed = p.get('created'), p.get('modified')
        at = changed or made
        if not isinstance(at, str):
            at = None
        title = p.get('display_name') or p['id']
        verb = 'Page updated' if changed and changed != made else 'Page made'
        cards.append(_card(stype='canvas', ref=p['id'], kind='canvas_page', title=f'{verb}: {title}',
                           body=_short(p.get('description') or '', 400) or f'{verb}.', author='your assistant',
                           at=at, url=f'/pages/{fname}' if fname and '/' not in fname else None))
    if not cards:
        return _source('empty', 'No pages have been made yet')
    return _source('live', f'{len(cards)} page{"s" if len(cards) != 1 else ""}', cards)


def _not_connected(name) -> dict:
    why = {
        'social': 'Posts being prepared for you are not connected on this server yet',
        'promises': 'Follow-ups your assistant promised are not connected on this server yet',
        'deliverables': 'Things your assistant delivers to you are not connected yet',
    }[name]
    return _source('not_connected', why)


# ── adapter: deliverables (what this business's own agent posted: feed_post) ─────────────────
def _post_rows(store) -> list:
    with store._read() as conn:
        rows = conn.execute("SELECT id, data, created_at, created_by, version FROM records "
                            "WHERE tenant = ? AND collection = 'feed_post' AND archived_at IS NULL "
                            "ORDER BY created_at, id", (store.tenant,)).fetchall()
    out = []
    for r in rows:
        try:
            d = json.loads(r['data'] or '{}')
        except ValueError:
            continue
        out.append({'id': r['id'], 'data': d, 'at': r['created_at'], 'by': r['created_by']})
    return out


def post_card_id(post_id: str) -> str:
    return card_id('deliverable', post_id)


_POST_STATUS = {'deliverable': 'delivered', 'notice': 'info', 'media': 'delivered', 'approval': 'open'}


def _reply_update(pid, at, mine, text):
    return {'id': 'p' + pid[:12], 'at': at, 'by': 'you' if mine else 'your assistant',
            'kind': 'update', 'text': text, 'full': True}


def deliverables_source(store, now) -> dict:
    """One card per agent post that is not a reply; replies and owner comments become updates on the card
    they answer (returned under `replies`, attached once every source is projected)."""
    posts = _post_rows(store)
    if not posts:
        return _source('empty', 'Your assistant has not posted anything to your feed yet', replies={})
    cards, replies = [], {}
    by_id = {p['id']: p for p in posts}
    superseded = {p['data'].get('supersedes') for p in posts
                  if p['data'].get('supersedes') and p['data'].get('status') != 'withdrawn'}
    for p in posts:
        d = p['data']
        if d.get('kind') == 'comment' or d.get('reply_to'):
            target = d.get('reply_to')
            if not (isinstance(target, str) and CARD_ID_RE.match(target)):
                continue
            mine = d.get('author_role') == 'owner'
            text = d.get('body') or d.get('title') or ''
            if d.get('status') == 'withdrawn':
                text = '(withdrawn) ' + text
            replies.setdefault(target, []).append({
                **_reply_update(p['id'], p['at'], mine, text), '_comment': mine, '_post': p['id']})
            continue
        withdrawn = d.get('status') == 'withdrawn' or p['id'] in superseded
        kind = d.get('kind') if d.get('kind') in _POST_STATUS else 'notice'
        approvable = kind == 'approval' and not withdrawn
        flags = []
        if p['id'] in superseded:
            flags.append('superseded')
        if isinstance(d.get('claim_check'), dict):
            flags.append('second-reader-checked')
        body = d.get('body') or ''
        if withdrawn and d.get('withdraw_reason'):
            body = (body + '\n\n' if body else '') + 'Withdrawn: ' + str(d['withdraw_reason'])
        c = _card(stype='deliverable', ref=p['id'], kind=kind, title=d.get('title') or kind, body=body,
                  author='your assistant', at=p['at'], status='withdrawn' if withdrawn else _POST_STATUS[kind],
                  needs_you=approvable, url=d.get('url'), approvable=approvable, flags=flags)
        c['media'] = [m for m in (d.get('media') or []) if isinstance(m, dict)]
        c['_post'] = p['id']
        c['_withdrawn'] = withdrawn
        if d.get('supersedes') in by_id:
            c['updates'].append({'id': f's{p["id"][:12]}', 'at': p['at'], 'by': 'your assistant', 'kind': 'update',
                                 'text': 'This replaces an earlier post: ' + _short(
                                     by_id[d['supersedes']]['data'].get('title') or '', 80), 'full': True})
        cards.append(c)
    n = len(cards)
    return _source('live', f'{n} post{"s" if n != 1 else ""} from your assistant', cards, replies=replies)


# ── adapters: host snapshots (promises, social), this business only ───────────────────────────
def _inbound(store, name, now):
    """(status, reason, payload) for <db dir>/feed-inbound/<name>.json. TENANT CHECK 1 on the snapshot."""
    path = store.db_dir / INBOUND_DIR / f'{name}.json'
    try:
        st = path.lstat()
    except FileNotFoundError:
        return 'not_connected', None, None
    except OSError:
        return 'unreachable', 'could not be read on this server', None
    import stat as _stat
    if not _stat.S_ISREG(st.st_mode) or st.st_size > INBOUND_MAX_BYTES:
        logger.error('biz feed: %s snapshot is not a regular file under the size cap: refused', name)
        return 'refused', 'the list on this server is not in the expected shape; nothing from it is shown', None
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 'unreachable', 'could not be read on this server', None
    if not isinstance(payload, dict) or payload.get('schema') != INBOUND_SCHEMA or payload.get('source') != name \
            or not isinstance(payload.get('items'), list):
        return 'refused', 'the list on this server is not in the expected shape; nothing from it is shown', None
    if payload.get('tenant') != store.tenant:
        logger.error('biz feed: %s snapshot named tenant %r, this store is %r: refused', name,
                     str(payload.get('tenant'))[:40], store.tenant)
        return 'refused', 'the list on this server was made for a different business; nothing from it is shown', None
    gen = _parse(payload.get('generated_at'))
    if gen is None:
        return 'refused', 'the list on this server has no time stamp; nothing from it is shown', None
    age_h = (now - gen).total_seconds() / 3600
    if age_h > INBOUND_STALE_H:
        return 'stale', f'last updated {int(age_h)} hours ago, so it may be out of date', payload
    return 'live', None, payload


def _inbound_source(store, name, now, build, *, sandbox=None) -> dict:
    if sandbox:
        return _source('sandbox', 'Not shown in a dev sandbox: it belongs to the dev server\'s real business')
    status, why, payload = _inbound(store, name, now)
    if status == 'not_connected':
        return _not_connected(name)
    if payload is None:
        return _source(status, f'{_INBOUND_LABEL[name]}: {why}')
    cards = []
    for it in payload['items'][:INBOUND_MAX_ITEMS]:
        if isinstance(it, dict):
            c = build(store.tenant, it)
            if c is not None:
                cards.append(c)
    truncated = len(payload['items']) > INBOUND_MAX_ITEMS
    if status == 'stale':
        return _source('unreachable', f'{_INBOUND_LABEL[name]}: {why}', cards, truncated=truncated)
    if not cards:
        return _source('empty', payload.get('empty_reason') if isinstance(payload.get('empty_reason'), str)
                       else _INBOUND_EMPTY[name], truncated=False)
    reason = f'{len(cards)} {_INBOUND_LABEL[name].lower()}'
    if truncated:
        reason += f'; showing the first {INBOUND_MAX_ITEMS}'
    return _source('live', reason, cards, truncated=truncated)


_INBOUND_LABEL = {'promises': 'Follow-ups', 'social': 'Social posts being prepared'}
_INBOUND_EMPTY = {'promises': 'No follow-ups are set or were sent in the last week',
                  'social': 'No social post is being prepared for you right now'}
_ITEM_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}\Z')
_PROMISE_PHASE = {
    'upcoming': ('open', 'Follow-up set', 'Your assistant will send this {when}:'),
    'sent': ('confirmed', 'Follow-up sent', 'Sent {when}:'),
    'not_confirmed': ('in_progress', 'Follow-up not confirmed yet', 'This was due {when} and is not confirmed as sent yet:'),
    'cancelled': ('withdrawn', 'Follow-up cancelled', 'Cancelled. It was set for {when}:'),
}


def _promise_card(tenant, it):
    pid, phase = it.get('id'), it.get('phase')
    if not (isinstance(pid, str) and _ITEM_ID_RE.match(pid)) or phase not in _PROMISE_PHASE:
        return None
    status, head, lead = _PROMISE_PHASE[phase]
    what = _short(it.get('what') or '', 400)
    when = it.get('when_local') if isinstance(it.get('when_local'), str) else (it.get('due_utc') or '')
    at = it.get('due_utc') if isinstance(it.get('due_utc'), str) else None
    return _card(stype='promise', ref=f'{tenant}/{pid}', kind='notice', title=f'{head}: {what}' if what else head,
                 body=(lead.format(when=_short(when, 60)) + (' "' + what + '"' if what else '')), author='your assistant',
                 at=at, status=status)


def _social_card(tenant, it):
    jid = it.get('job_id')
    if not (isinstance(jid, str) and _ITEM_ID_RE.match(jid)):
        return None
    occasion = _short(it.get('occasion') or 'a post', 80)
    ready = [a for a in (it.get('assets') or []) if isinstance(a, dict) and a.get('reviewed') is True
             and isinstance(a.get('url'), str) and a['url'].startswith('/uploads/') and '..' not in a['url']
             and a.get('type') in ('image', 'video')]
    body = ('A picture is ready for you to look at.' if ready else
            'Your assistant is having the picture made. It will show here once it has been checked.')
    c = _card(stype='social', ref=f'{tenant}/{jid}', kind='media' if ready else 'notice',
              title=f'Social post being prepared: {occasion}', body=body, author='your assistant',
              at=it.get('opened_at') if isinstance(it.get('opened_at'), str) else None, status='in_progress')
    c['media'] = [{'type': a['type'], 'url': a['url']} for a in ready[:6]]
    return c


def promises_source(store, now, *, sandbox=None) -> dict:
    return _inbound_source(store, 'promises', now, _promise_card, sandbox=sandbox)


def social_source(store, now, *, sandbox=None) -> dict:
    return _inbound_source(store, 'social', now, _social_card, sandbox=sandbox)


def questions_source(store, now, *, sandbox=None) -> dict:
    """Read-only JamDash cards for open onboarding questions (design §6, text-only pilot).
    Emits zero cards while the feed is default-OFF / .off / non-pilot tenant / sandbox."""
    if sandbox:
        return _source('sandbox', 'Not shown in a dev sandbox: onboarding questions belong to the real business')
    from services.biz import questions as _questions
    why_off = _questions.off_reason(store)
    if why_off is not None:
        return _source('empty', f'Onboarding questions feed is off ({why_off})')
    data = _questions.next_questions(store, n=10, channel='sms', now=now)
    cards = []
    at_iso = _iso(now)
    for q in data['questions']:
        body_parts = [q['ask']]
        if q.get('why'):
            body_parts.append(q['why'])
        body_parts.append('Reply by text to answer (tap-to-answer disabled during text-only pilot).')
        cards.append(_card(
            stype='question',
            ref=f"{store.tenant}/{q['qid']}",
            kind='question',
            title=q['ask'],
            body=' '.join(body_parts),
            author='your assistant',
            at=at_iso,
            status='open',
            needs_you=True,
            approvable=False,
        ))
    if not cards:
        return _source('empty', 'No open onboarding questions right now')
    return _source('live', f'{len(cards)} onboarding question(s) open (text-only pilot)', cards)


# ── owner state (feed_state) ──────────────────────────────────────────────────────────────────
def _state_rows(store) -> dict:
    with store._read() as conn:
        rows = conn.execute("SELECT id, version, data FROM records WHERE tenant = ? AND collection = 'feed_state' "
                            "AND archived_at IS NULL", (store.tenant,)).fetchall()
    out = {}
    for r in rows:
        d = json.loads(r['data'] or '{}')
        cid = d.get('card_id')
        if isinstance(cid, str) and CARD_ID_RE.match(cid):
            prev = out.get(cid)
            if prev is None or r['version'] > prev['version']:
                out[cid] = {'rid': r['id'], 'version': r['version'], 'data': d}
    return out


def _mine(state) -> dict:
    d = (state or {}).get('data') or {}
    return {'favorite': bool(d.get('favorite')), 'folders': list(d.get('folders') or []),
            'read_at': d.get('read_at'), 'archived_at': d.get('done_at'), 'approved_at': d.get('approved_at')}


# ── the projection ───────────────────────────────────────────────────────────────────────────
def project(store, *, sandbox=None, now=None, company_only=False) -> dict:
    now = now or datetime.now(timezone.utc)
    if company_only:
        # Only these three sources produce actionable cards. No platform or
        # filesystem reads while opening Home. Actions still recheck live state.
        from services.biz.home import plan_source, require_owner
        with store._read() as conn:
            require_owner(conn, store.tenant)
        srcs = {'records': records_source(store, now), 'course': plan_source(store, now, sandbox=sandbox),
                'deliverables': deliverables_source(store, now)}
    else:
        srcs = {'records': records_source(store, now), 'course': course_source(store, now, sandbox=sandbox),
                'canvas': canvas_source(now, sandbox=sandbox), 'social': social_source(store, now, sandbox=sandbox),
                'promises': promises_source(store, now, sandbox=sandbox), 'deliverables': deliverables_source(store, now)}
        from services.biz import questions as _questions
        if not sandbox and _questions.is_enabled(store):
            srcs['questions'] = questions_source(store, now, sandbox=sandbox)
    replies = srcs['deliverables'].pop('replies', {}) or {}
    states = _state_rows(store)
    cards = {}
    for name, source in srcs.items():
        for c in source['cards']:
            if c['id'] in cards:                    # one card per source row; a collision is logged, never merged
                logger.warning('biz feed: card id collision %s (%s)', c['id'], name)
                continue
            st = states.get(c['id'])
            c['mine'] = _mine(st)
            c['state_version'] = st['version'] if st else 0
            if c['mine']['approved_at']:
                c['needs_you'] = False
                c['_approvable'] = False
            for u in replies.get(c['id'], []):
                c['updates'].append({k: v for k, v in u.items() if not k.startswith('_')})
            c['_comments'] = [u for u in replies.get(c['id'], []) if u['_comment']]
            c['verbs'] = (['approve'] if c['_approvable'] else []) + ['comment', 'favorite', 'read', 'archive', 'folder']
            c['last_activity'] = max([c['at'] or ''] + [u['at'] or '' for u in c['updates']])
            c['update_count'] = len(c['updates'])
            cards[c['id']] = c
    return {'cards': cards, 'now': now,
            'sources': {n: {k: v for k, v in s.items() if k != 'cards'} | {'cards': len(s['cards'])}
                        for n, s in srcs.items()}}


def public_card(c: dict) -> dict:
    return {k: v for k, v in c.items() if not k.startswith('_')}


def header(store) -> dict:
    """The feed's business-logo header, from THIS business's own company record (brand.logo, the same field the
    app shell uses: only its own /uploads/ or /pages/ files). No logo -> logo is None and the page draws no header.
    The height is one server-side setting, company brand.feed_logo_height (px), default 44, clamped 24-160."""
    try:
        raw = store.company_brand()
        with store._read() as conn:
            row = conn.execute("SELECT data FROM records WHERE collection = 'company' AND archived_at IS NULL "
                               'ORDER BY created_at LIMIT 1').fetchone()
        brand = (json.loads(row['data']) if row else {}).get('brand')
        h = brand.get('feed_logo_height') if isinstance(brand, dict) else None
    except Exception:
        logger.exception('biz feed: company record unreadable; no logo header')
        return {'logo': None, 'name': None, 'logo_height': LOGO_HEIGHT_DEFAULT}
    if isinstance(h, bool) or not isinstance(h, (int, float)) or h != h:
        h = LOGO_HEIGHT_DEFAULT
    h = max(LOGO_HEIGHT_MIN, min(int(h), LOGO_HEIGHT_MAX))
    return {'logo': raw.get('logo'), 'name': raw.get('name'), 'logo_height': h}


def view(store, *, view_name='needs', limit=50, cursor=None, sandbox=None, now=None, company_only=False) -> dict:
    if company_only and view_name != 'needs':
        raise FeedError(400, 'bad_view', 'The Home preview supports only the needs view')
    if view_name not in VIEWS:
        raise FeedError(400, 'bad_view', 'view must be one of: ' + ', '.join(VIEWS))
    try:
        limit = max(1, min(int(limit), MAX_LIMIT))
        offset = max(0, int(cursor or 0))
    except (TypeError, ValueError):
        raise FeedError(400, 'bad_query', 'limit and cursor are whole numbers')
    p = project(store, sandbox=sandbox, now=now, company_only=company_only)
    cutoff = _iso(p['now'] - timedelta(hours=RECENT_HOURS))
    allc = list(p['cards'].values())

    def keep(c):
        done = bool(c['mine']['archived_at'])
        if view_name == 'needs':
            return c['needs_you'] and not done
        if view_name == 'recent':
            return not done and (c['last_activity'] or '') >= cutoff
        if view_name == 'favorites':
            return c['mine']['favorite']
        if view_name == 'done':
            return done
        return True

    chosen = sorted((c for c in allc if keep(c)), key=lambda c: (c['last_activity'] or '', c['id']), reverse=True)
    page = chosen[offset:offset + limit]
    nxt = offset + limit if offset + limit < len(chosen) else None
    from services.biz import BIZ_API
    return {
        'feed': FEED_VERSION, 'api': BIZ_API, 'tenant': store.tenant, 'sandbox': sandbox,
        'generated_at': _iso(p['now']), 'view': view_name, 'cards': [public_card(c) for c in page],
        'next_cursor': nxt, 'total': len(chosen), 'header': header(store),
        'counts': {'needs': sum(1 for c in allc if c['needs_you'] and not c['mine']['archived_at'])
                   + sum(s.get('needs_not_shown', 0) for s in p['sources'].values()),
                   'needs_not_shown': sum(s.get('needs_not_shown', 0) for s in p['sources'].values()),
                   'all': len(allc), 'done': sum(1 for c in allc if c['mine']['archived_at']),
                   'favorites': sum(1 for c in allc if c['mine']['favorite'])},
        'sources': p['sources'],
    }


def get_card(store, cid, *, sandbox=None) -> dict:
    if not isinstance(cid, str) or not CARD_ID_RE.match(cid):
        raise FeedError(404, 'not_found', 'No such card')
    c = project(store, sandbox=sandbox)['cards'].get(cid)
    if c is None:
        raise FeedError(404, 'not_found', 'No such card in this business')
    return public_card(c)


# ── actions ──────────────────────────────────────────────────────────────────────────────────
def _lock_for(store):
    key = str(store.path)
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def act(store, cid, body, *, if_match, by, agent, token=None, sandbox=None) -> dict:
    """One owner action on one card. Returns {card, state_version, receipt, replayed}."""
    if agent:
        raise FeedError(403, 'owner_only', 'Feed actions are the owner\'s; an agent key cannot act on a card')
    if not isinstance(body, dict):
        raise FeedError(400, 'bad_json', 'Body must be a JSON object')
    verb = body.get('verb')
    if verb in LATER_VERBS:
        raise FeedError(501, 'verb_not_built', LATER_VERBS[verb])
    if verb not in LOG_VERBS and verb not in ('approve', 'comment'):
        raise FeedError(422, 'bad_verb', 'verb must be one of: ' + ', '.join(LOG_VERBS + ('approve', 'comment')))
    text = None
    if verb == 'comment':
        text = body.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > COMMENT_MAX:
            raise FeedError(422, 'bad_text', f'A comment is "text": 1-{COMMENT_MAX} characters')
        text = text.strip()
    idem = body.get('idem')
    if not isinstance(idem, str) or not IDEM_RE.match(idem):
        raise FeedError(422, 'idem_required', 'Send an idempotency key "idem" (8-80 letters, digits, _.:-)')
    folders = None
    if verb == 'folder':
        folders = body.get('folders')
        if not isinstance(folders, list) or len(folders) > MAX_FOLDERS or \
                not all(isinstance(f, str) and FOLDER_RE.match(f) for f in folders):
            raise FeedError(422, 'bad_folders', f'"folders" is a list of up to {MAX_FOLDERS} names, 1-40 characters')
        folders = sorted(set(folders))
    if not isinstance(cid, str) or not CARD_ID_RE.match(cid):
        raise FeedError(404, 'not_found', 'No such card')
    with _lock_for(store):
        p = project(store, sandbox=sandbox)
        # TENANT CHECK 2: the card must be in THIS business's projection. A card id from anywhere else
        # (another business, a guess) is 404 here: nothing is written and nothing is sent to the platform.
        card = p['cards'].get(cid)
        if card is None:
            raise FeedError(404, 'not_found', 'No such card in this business')
        cur = _state_rows(store).get(cid)
        version = cur['version'] if cur else 0
        idem_h = hashlib.sha256(idem.encode()).hexdigest()   # stored hashed: a raw key may look like a card number
        if cur and cur['data'].get('last_idem') == idem_h:
            return {'card': public_card(card), 'state_version': version,
                    'receipt': cur['data'].get('approve_receipt') if verb == 'approve' else {'state': 'saved'},
                    'replayed': True}
        if verb == 'comment':
            from services.biz import feed_posts
            prior = feed_posts.comment_by_idem(store, idem_h)
            if prior is not None:           # the comment was written but its state row was not: replay it
                return {'card': public_card(card), 'state_version': version,
                        'receipt': {'system': 'feed', 'comment_id': prior['id']}, 'replayed': True}
        if if_match is None:
            raise FeedError(428, 'if_match_required', 'Send If-Match: <state_version> (0 for a card never acted on)')
        if if_match != version:
            raise FeedError(409, 'version_conflict', 'This card changed since you loaded it. Reload to see it.',
                            state_version=version, mine=card['mine'])
        from services.biz.store import utcnow
        now = utcnow()
        patch, clear = {'last_verb': verb, 'last_idem': idem_h}, []
        receipt = {'state': 'saved'}
        if verb == 'favorite':
            patch['favorite'] = True
        elif verb == 'unfavorite':
            patch['favorite'] = False
        elif verb == 'read':
            patch['read_at'] = now
        elif verb == 'archive':
            patch['done_at'] = now
        elif verb == 'unarchive':
            clear.append('done_at')
        elif verb == 'folder':
            if folders:
                patch['folders'] = folders
            else:
                clear.append('folders')
        elif verb == 'comment':
            # The owner's words go to this business's own agent: a feed_post (author_role owner, reply_to this
            # card) the agent reads at GET /feed/responses. Nothing leaves this business.
            from services.biz import feed_posts
            post = feed_posts.owner_comment(store, cid, text, by=by, idem_h=idem_h)
            receipt = {'system': 'feed', 'comment_id': post['id'], 'at': now}
        elif verb == 'approve':
            if not card.get('_approvable') or card['source']['type'] not in ('course', 'deliverable'):
                raise FeedError(409, 'not_approvable', 'This card has nothing to approve')
            if card['source']['type'] == 'deliverable':
                # An approval the agent asked for: the owner's yes is kept here, on the server, and the agent
                # reads it at GET /feed/responses. No platform call.
                receipt = {'system': 'feed', 'post_id': card['_post'], 'decision': 'approved'}
                store.note_activity(collection='feed_post', record_id=card['_post'], type_='feed_post_approved',
                                    by=by, diff={'card_id': cid})
            else:
                try:
                    receipt = course_confirm(store, card['_item'], token)
                except FeedError as exc:
                    store.note_activity(collection='feed_state', record_id=cur['rid'] if cur else None,
                                        type_='feed_action_failed', by=by,
                                        diff={'card_id': cid, 'verb': verb, 'code': exc.code})
                    raise
            receipt['at'] = now
            patch['approved_at'] = now
            patch['approve_receipt'] = receipt
        if cur is None:
            data = {'card_id': cid, 'source_type': card['source']['type'],
                    'source_ref_sha256': hashlib.sha256(card['source']['ref'].encode()).hexdigest(), **patch}
            rec = store.create('feed_state', data, by=by, agent=agent)      # staff_only: a 2nd wall
        else:
            clear = [k for k in clear if k in cur['data']]
            rec = store.update('feed_state', cur['rid'], patch, expected_version=version, by=by, agent=agent,
                               clear=clear or None)
    # An action can remove its own card from the feed. Return the authorized snapshot with
    # the committed changes, without another read that can fail or show a different version.
    if verb in ('approve', 'comment'):
        out = public_card(card)
        out.update(mine=_mine(rec), state_version=rec['version'])
        if verb == 'comment':
            update = _reply_update(post['id'], post['created_at'], True, post['data']['body'])
            updates = [*card['updates'], update]
            out.update(updates=updates, update_count=len(updates),
                       last_activity=max(card['last_activity'], update['at']))
        else:
            out.update(needs_you=False, verbs=[v for v in card['verbs'] if v != 'approve'])
            if receipt['system'] == 'course':
                status = receipt['status']
                out.update(kind='notice', status=_COURSE_STATUS[status], at=now,
                           last_activity=max(card['last_activity'], now), body=_confirmed_course_text(status))
    else:
        out = get_card(store, cid, sandbox=sandbox)
    return {'card': out, 'state_version': rec['version'], 'receipt': receipt, 'replayed': False}

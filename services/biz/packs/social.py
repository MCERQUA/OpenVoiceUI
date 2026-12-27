"""pack:social hooks + routes: ONE social post approval feed per business (2026-12-07, the platform host). NEWBORN [probation].

Design: operator-repo docs/jambot/social-post-approval-system-overview.md (sections 3-5, 3a settings, 9 publisher).
The first tenant pilot (custom collection c_post_review + post-approvals.html verdict()) is what this generalizes.

Records (this business's own business.db; every soc_* collection is route_owned, so the generic record routes
refuse writes with 409 and only the routes below write them):
  soc_post      one per post; `state` moves only through the state machine here (STATES / transitions below)
  soc_version   immutable (append_only) content of each version; content_hash is computed HERE, never sent
  soc_request   change requests (change_text, change_image, regenerate_image, replace_image, reschedule, other)
  soc_comment   thread per post (append_only)
  soc_settings  ONE per business; safe defaults (SETTINGS_DEFAULT) while Mike's three answers are pending

Who is who (no route takes a tenant; the tenant is the container's):
  agent     this business's X-Agent-Key (writes need source, as everywhere on the backend)
  owner     a Clerk login in the OWNER set: BIZ_OWNER_CLERK_IDS when the container has it, else ALLOWED_USER_IDS
            minus the platform admins (PLATFORM_ADMIN_USER_IDS) and the sub-host operators (PUSH_NON_OWNER_USER_IDS)
            -- the same exclusion server.py uses for push "seen". Measured 2026-12-07 on one tenant: the derived set
            equals registry clerk_user_id + owner_app_clerk_ids exactly. Empty set = nobody can approve (fail closed).
  delegate  a login named in settings.delegates, ONLY while settings.approval_authority = owner_or_delegate AND the
            platform switch SOC_DELEGATION_ALLOWED=1 is set in the container (Mike has not ruled on delegation)
  team      any other signed-in person of this business (e.g. the platform admin): drafts, edits, notes,
            schedules, the final "send to Postiz" click; never approves

THE APPROVAL VERDICT (approval_verdict) is re-derived from the timeline every time it matters (publish-bundle,
release, the dry-run record), never read from `state` alone. A post is OWNER-APPROVED only when:
  1. its state is approved / in_postiz / published;
  2. an soc_approved activity row exists for the CURRENT version, written by an approver (owner set, narrowed by
     settings.approvers) or a delegate while delegation is on, after the last row that reset approval
     (new version, changes requested, rejected, withdrawn, restored, unapproved, sent);
  3. that approver is not the login that created the post (pilot rule), and a delegate also did not make the version;
     EXCEPT an owner approving the owner's own post where the platform admin set owner_may_approve_own (host ruling
     2026-12-07: on for the operator's own brand only, client businesses stay off); such an approval is
     marked self_approved in the post's approvals and in its activity row;
  4. the content_hash recorded in that row equals the hash recomputed NOW from the stored version;
  5. with approvers_rule = all, every approver has such a row.
Anything else is NOT-APPROVED (with the reason). The host publisher (operator-repo scripts/social/soc-publisher.py)
re-derives the same verdict from the timeline with the REGISTRY's owner ids: two readers, two sources of owners.

Postiz: this engine never sends anything to Postiz. publisher_mode is off by default; dry_run lets the host publisher
fetch the publish bundle and log the exact payload it WOULD send (an soc_publish_dry_run row on the post). Where the
platform switch SOC_POSTIZ_DRAFT_TENANTS (container env) names this business, the host publisher may push a REAL Postiz
DRAFT of an owner-approved post (a person schedules it in Postiz) and records it here (approved -> in_postiz).
publisher_mode = live means: an owner-approved post WITH a day and time is put into Postiz as a scheduled post and goes
out by itself. It takes a second platform switch, SOC_POSTIZ_SCHEDULE_TENANTS; unset = refused (409 live_not_available).
A scheduled post is taken out again with /posts/<id>/unschedule: that is a REQUEST, the post counts as out only when the
host publisher took it out of Postiz and read that back (mode recalled).

Without Postiz (or on a platform that is not connected): GET /due lists the approved posts whose time has come, with the
exact words per platform and the pictures; a person posts them and says so with /posts/<id>/posted (soc_post.by_hand).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from services.biz.schema import SchemaError
from services.paths import UPLOADS_DIR
from services.postiz_proxy import (
    PostizProxy,
    Refused as PostizRefused,
    Upstream as PostizUpstream,
    load_owner_map,
    load_social_channels_slice,
)
from services.postiz_calendar import (
    channel_platform_index,
    enabled_platforms,
    load_social_calendar_slice,
    shape_items,
)
from services.postiz_connect import connect_block, fresh_link
from services.safe_open import Anchored, UnsafePath
from services.biz.packs import social_series as ser

log = logging.getLogger(__name__)

PACK = 'social'
POST, VERSION, REQUEST, COMMENT, SETTINGS = 'soc_post', 'soc_version', 'soc_request', 'soc_comment', 'soc_settings'
SERIES = 'soc_series'
COLLECTIONS = (POST, VERSION, REQUEST, COMMENT, SETTINGS, SERIES)
SERIES_BY = 'system:series'            # who writes an occurrence: the repeat itself, never a person
SERIES_RNG = random.SystemRandom()      # the server's own dice; tests replace it with a seeded one
REPEAT_WARN_AFTER = 3                   # same words this many times in a row = say so

PLATFORMS = ('facebook', 'instagram', 'google_business', 'youtube', 'tiktok', 'linkedin', 'x')
PER_PLATFORM_KEYS = ('hook', 'copy', 'comment_question', 'contact_line', 'hashtags', 'first_comment', 'alt_text',
                     'ig_collab', 'gbp_cta', 'raw_text')
PRE_PUBLISH = ('draft', 'awaiting_approval', 'changes_requested', 'revised', 'approved')
SENT_LIKE = ('in_postiz', 'published', 'failed', 'drift')      # went to Postiz (or out) at least once
MIN_LEAD_MIN = 15          # a post closer than this to its time is not handed to the scheduler any more
LATE_MIN = 45              # a scheduled post this long past its time without word from Postiz is "not confirmed"
SOON_MIN = 10              # taking a post out this close to its time may be too late; the answer says so
EDITABLE = ('draft', 'awaiting_approval', 'changes_requested', 'revised', 'approved')
APPROVED_LIKE = ('approved', 'in_postiz', 'published')
CLOSED = ('rejected', 'withdrawn', 'expired')
RESET_TYPES = ('soc_version_added', 'soc_changes_requested', 'soc_image_request', 'soc_rejected', 'soc_withdrawn',
               'soc_restored', 'soc_unapproved', 'soc_sent')
VIEWS = ('needs_me', 'waiting', 'changes', 'approved', 'scheduled', 'published', 'drafts', 'problems', 'closed', 'all')
VIEW_ALIASES = {'needs_you': 'needs_me'}
SETTINGS_DEFAULT = {'approval_authority': 'owner_only', 'delegates': [], 'approvers': [], 'approvers_rule': 'any',
                    'after_approve': 'postiz_draft', 'meta_visibility': 'dev_mode',
                    'platforms_enabled': ['facebook'], 'publisher_mode': 'off',   # real default = allowed_platforms()
                    'undo_window_min': 10, 'pause_all': False, 'owner_may_approve_own': False,
                    'overview_simple': False}   # per-business: simple Social Overview (no dials/cadence/donut)
ADMIN_ONLY_SETTINGS = ('owner_may_approve_own',)
CAPTION_LIMITS = {'facebook': 63206, 'instagram': 2200, 'google_business': 1500, 'youtube': 5000, 'tiktok': 2200,
                  'linkedin': 3000, 'x': 280}
MAX_MEDIA = 10
CLERK_LOGIN_RE = re.compile(r'^clerk:user_[A-Za-z0-9_]{3,64}$')
UPLOAD_PATH_RE = re.compile(r'^/uploads/[A-Za-z0-9._\-/]{1,300}$')
BIZ_FILE_RE = re.compile(r'^biz-file:([0-9a-f]{64})$')


def _err(status, code, message, **extra):
    return SchemaError(status, code, message, **extra)


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _dt(raw):
    if not raw:
        return None
    try:
        d = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ── identity ────────────────────────────────────────────────────────────────────────────────────
def _ids(raw):
    return {x.strip() for x in (raw or '').split(',') if x.strip()}


def owner_logins() -> tuple[set, str]:
    """(owner logins as 'clerk:<id>', where the set came from). Read per call: the container env is the truth."""
    explicit = _ids(os.getenv('BIZ_OWNER_CLERK_IDS'))
    if explicit:
        return {'clerk:' + i for i in explicit}, 'env:BIZ_OWNER_CLERK_IDS'
    allowed = _ids(os.getenv('ALLOWED_USER_IDS'))
    operators = _ids(os.getenv('PLATFORM_ADMIN_USER_IDS')) | _ids(os.getenv('PUSH_NON_OWNER_USER_IDS'))
    try:
        from services.auth import is_platform_admin
    except Exception:                                   # pragma: no cover
        def is_platform_admin(_u):
            return True                                 # cannot tell who operates: nobody counts as owner
    out = {'clerk:' + u for u in allowed - operators if not is_platform_admin(u)}
    out.add('local:owner')                              # single-user local install only (no Clerk); never hosted
    return out, 'derived:ALLOWED-minus-operators'


def delegation_switch() -> bool:
    return os.getenv('SOC_DELEGATION_ALLOWED', '').strip() == '1'


def draft_push_allowed(store) -> bool:
    """Platform switch (container env, never a setting an owner or agent can flip): SOC_POSTIZ_DRAFT_TENANTS names
    the businesses whose host publisher may push REAL Postiz drafts (a person schedules them in Postiz; nothing is
    scheduled or published from here). Needs publisher_mode = dry_run as well. Unset = no draft push anywhere."""
    names = {x.strip() for x in os.getenv('SOC_POSTIZ_DRAFT_TENANTS', '').split(',') if x.strip()}
    return bool(getattr(store, 'tenant', None)) and store.tenant in names


def schedule_push_allowed(store) -> bool:
    """Platform switch (container env, never a setting an owner or agent can flip): SOC_POSTIZ_SCHEDULE_TENANTS names
    the businesses whose approved posts may go out by themselves on their day. Unset = nowhere."""
    names = {x.strip() for x in os.getenv('SOC_POSTIZ_SCHEDULE_TENANTS', '').split(',') if x.strip()}
    return bool(getattr(store, 'tenant', None)) and store.tenant in names


def approvers(settings) -> set:
    owners, _ = owner_logins()
    narrowed = {a for a in (settings.get('approvers') or []) if a in owners}
    return narrowed or owners


def may_self_approve(settings, by) -> bool:
    """An OWNER approving a post that owner made: only where the platform admin set owner_may_approve_own (host
    ruling 2026-12-07: on for the operator's own brand only; client businesses stay off). Never a
    delegate."""
    return bool(settings.get('owner_may_approve_own')) and by in approvers(settings)


def delegates(settings) -> set:
    if settings.get('approval_authority') != 'owner_or_delegate' or not delegation_switch():
        return set()
    return set(settings.get('delegates') or [])


def _is_admin():
    try:
        from flask import g
        return bool(getattr(g, 'biz_admin', False))
    except Exception:                                   # pragma: no cover
        return False


def role_of(by, agent, settings) -> str:
    if agent:
        return 'agent'
    if by in approvers(settings):
        return 'owner'
    if by in delegates(settings):
        return 'delegate'
    return 'team'


# ── settings ────────────────────────────────────────────────────────────────────────────────────
def _settings_rec(store, *, conn=None):
    recs = store.list(SETTINGS, limit=2, conn=conn)['records']
    return recs[0] if recs else None


def allowed_platforms() -> list:
    """The ONE list of platforms this service lets a post name (Facebook only for now). Same source as the
    Postiz calendar filter: widen it in services/postiz_calendar.DEFAULT_PLATFORMS or env SOC_CALENDAR_PLATFORMS."""
    return [p for p in PLATFORMS if p in enabled_platforms()] or ['facebook']


def settings_of(store, *, conn=None) -> dict:
    rec = _settings_rec(store, conn=conn)
    out = dict(SETTINGS_DEFAULT)
    if rec:
        out.update({k: v for k, v in rec['data'].items() if k in SETTINGS_DEFAULT})
    allowed = allowed_platforms()
    # a business that never chose gets the whole allowed list; one that chose keeps only what is still allowed
    chosen = (rec['data'].get('platforms_enabled') if rec else None) or list(allowed)
    out['platforms_enabled'] = [p for p in chosen if p in allowed] or list(allowed)
    out['allowed_platforms'] = list(allowed)
    out['_id'] = rec['id'] if rec else None
    out['_version'] = rec['version'] if rec else 0
    out['_draft_push'] = draft_push_allowed(store)
    out['_schedule_push'] = schedule_push_allowed(store)
    return out


# ── content ─────────────────────────────────────────────────────────────────────────────────────
def content_of(v: dict) -> dict:
    return {'caption': v.get('caption') or '', 'hashtags': list(v.get('hashtags') or []), 'link': v.get('link') or '',
            'media': [{k: m.get(k) for k in ('file', 'url', 'kind', 'alt', 'cover', 'ai_real', 'ai_source', 'ai_by')
                       if m.get(k) not in (None, '')}
                      for m in (v.get('media') or [])],
            'per_platform': v.get('per_platform') or {}, 'platforms': sorted(v.get('platforms') or []),
            'utm': v.get('utm') or {}}


def content_hash(v: dict) -> str:
    blob = json.dumps(content_of(v), sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()


# One shared caption can carry every platform's words under headings ("FACEBOOK:" ... "INSTAGRAM:" ...).
# Same rule as captionFor / splitCaption in jb/v1/social-approvals.js: what the owner read is what goes out.
_HEADINGS = {**{w: 'google_business' for w in ('google business profile', 'google business', 'google my business',
                                               'gbp', 'google')},
             'facebook': 'facebook', 'fb': 'facebook', 'instagram': 'instagram', 'ig': 'instagram',
             'youtube': 'youtube', 'tiktok': 'tiktok', 'linkedin': 'linkedin', 'twitter': 'x', 'x': 'x'}
_HEADING_RE = re.compile(r'^[ \t]*([A-Za-z][A-Za-z ]{1,22}?)[ \t]*:[ \t]*$', re.M)


def split_caption(text) -> dict:
    text = str(text or '')
    hits = [(m, _HEADINGS[m.group(1).strip().lower()]) for m in _HEADING_RE.finditer(text)
            if m.group(1).strip().lower() in _HEADINGS]
    if len(hits) < 2:
        return {}
    out = {}
    for i, (m, key) in enumerate(hits):
        body = text[m.end():hits[i + 1][0].start() if i + 1 < len(hits) else None].strip()
        if body:
            out.setdefault(key, body)
    return out if len(out) >= 2 else {}


def words_for(v: dict, platform: str) -> str:
    """The exact words one platform carries: its own text, else its part of the shared caption, else the shared
    caption; then the hashtags the card shows under it, except those already in the text."""
    cap = (v.get('per_platform') or {}).get(platform) or {}
    text = cap.get('raw_text') or '\n\n'.join(x for x in (cap.get('hook'), cap.get('copy'), cap.get('comment_question'),
                                                          cap.get('contact_line')) if x) \
        or split_caption(v.get('caption')).get(platform) or v.get('caption') or ''
    tags = cap.get('hashtags') if cap.get('hashtags') is not None else (v.get('hashtags') or [])
    have = {w.lower().rstrip('.,;:!?)') for w in re.findall(r'#\S+', text)}
    tags = ['#' + str(t).lstrip('#') for t in tags if str(t).strip('# ')]
    more = ' '.join(t for t in dict.fromkeys(tags) if t.lower() not in have)
    return text + ('\n\n' if text and more else '') + more


def _check_platforms(platforms, settings):
    if not isinstance(platforms, list) or not platforms or not all(isinstance(p, str) for p in platforms):
        raise _err(422, 'bad_platforms', 'Pick at least one platform for this post')
    unknown = sorted(set(platforms) - set(PLATFORMS))
    if unknown:
        raise _err(422, 'bad_platforms', 'Unknown platform: ' + ', '.join(unknown), allowed=list(PLATFORMS))
    barred = sorted(set(platforms) - set(allowed_platforms()))
    if barred:
        raise _err(422, 'platform_not_allowed', 'Posts go to Facebook only for now; not: ' + ', '.join(barred),
                   allowed=allowed_platforms())
    off = sorted(set(platforms) - set(settings.get('platforms_enabled') or PLATFORMS))
    if off:
        raise _err(422, 'platform_not_enabled', 'This business does not post on: ' + ', '.join(off),
                   enabled=settings.get('platforms_enabled'))
    return sorted(set(platforms), key=PLATFORMS.index)


def _check_per_platform(pp):
    if pp in (None, {}):
        return {}
    if not isinstance(pp, dict):
        raise _err(422, 'bad_per_platform', 'per_platform must be an object of platform captions')
    out = {}
    for p, cap in pp.items():
        if p not in PLATFORMS:
            raise _err(422, 'bad_per_platform', f'Unknown platform in per_platform: {str(p)[:30]}')
        if not isinstance(cap, dict):
            raise _err(422, 'bad_per_platform', f'per_platform.{p} must be an object')
        extra = sorted(set(cap) - set(PER_PLATFORM_KEYS))
        if extra:
            raise _err(422, 'bad_per_platform', f'Unknown keys in per_platform.{p}', keys=extra)
        clean = {}
        for k, val in cap.items():
            if val is None:
                continue
            if k == 'hashtags':
                if not isinstance(val, list) or not all(isinstance(h, str) and len(h) <= 140 for h in val) \
                        or len(val) > 60:
                    raise _err(422, 'bad_per_platform', f'per_platform.{p}.hashtags must be a list of tags')
                clean[k] = val
            elif isinstance(val, str) and len(val) <= 10000:
                clean[k] = val
            else:
                raise _err(422, 'bad_per_platform', f'per_platform.{p}.{k} must be text')
        out[p] = clean
    return out


def _check_media_item(store, m, *, conn=None):
    if not isinstance(m, dict):
        raise _err(422, 'bad_media', 'Each picture or video is an object')
    out = {}
    f, url = m.get('file'), m.get('url')
    if bool(f) == bool(url):
        raise _err(422, 'bad_media', 'Each picture or video has either a stored file (biz-file:<id>) or a /uploads '
                                     'link on this site, not both and not neither')
    if f:
        mm = BIZ_FILE_RE.fullmatch(str(f))
        if not mm or not store.file_verified(mm.group(1), conn=conn):
            raise _err(422, 'media_not_stored', 'That picture is not in this business\'s file store; upload it '
                                                'first (POST /api/biz/v1/files)')
        out['file'] = f
    else:
        u = str(url)
        if u.startswith(('http://', 'https://')):
            p = urlparse(u)
            if (p.hostname or '').lower() != f'{store.tenant}.jam-bot.com' or p.query or p.fragment:
                raise _err(422, 'media_not_this_site', 'A picture link must be on this business\'s own site')
            u = p.path
        if not UPLOAD_PATH_RE.fullmatch(u) or '..' in u or '//' in u:
            raise _err(422, 'media_not_this_site', 'A picture link must be a /uploads/... file on this site')
        out['url'] = u
    kind = m.get('kind') or 'image'
    if kind not in ('image', 'video'):
        raise _err(422, 'bad_media', 'kind is image or video')
    out['kind'] = kind
    if m.get('alt') is not None:
        if not isinstance(m['alt'], str) or len(m['alt']) > 1000:
            raise _err(422, 'bad_media', 'alt text is up to 1000 characters')
        out['alt'] = m['alt']
    if m.get('cover') is not None:
        out['cover'] = bool(m['cover'])
    if m.get('provenance') is not None:
        out['provenance'] = str(m['provenance'])[:500]
    # The maker's answer about this picture: words only. Only the exact words "yes" and "no" count;
    # every other value is no answer at all (never "no"). Missing is allowed while it is a draft.
    ai_real, ai_source, ai_by = m.get('ai_real'), m.get('ai_source'), m.get('ai_by')
    if ai_real is not None and ai_real not in ('yes', 'no'):
        raise _err(422, 'bad_media', 'ai_real is the word "yes" or "no" (the maker\'s answer)')
    for label, val in (('ai_source', ai_source), ('ai_by', ai_by)):
        if val is not None and (not isinstance(val, str) or not val.strip() or len(val) > 80):
            raise _err(422, 'bad_media', f'{label} is text of 1 to 80 characters')
    if ai_real is not None and (not ai_source or not ai_by):
        raise _err(422, 'bad_media', 'When ai_real is answered, ai_source and ai_by are answered too')
    if ai_real is None and (ai_source or ai_by):
        raise _err(422, 'bad_media', 'ai_source and ai_by need an ai_real answer first')
    if ai_real is not None:
        out['ai_real'] = ai_real
        out['ai_source'] = ai_source
        out['ai_by'] = ai_by
    return out


def _check_media(store, media, *, conn=None):
    if media in (None, []):
        return []
    if not isinstance(media, list) or len(media) > MAX_MEDIA:
        raise _err(422, 'bad_media', f'media is a list of up to {MAX_MEDIA} pictures or videos')
    return [_check_media_item(store, m, conn=conn) for m in media]


def _check_hashtags(h):
    if h in (None, []):
        return []
    if not isinstance(h, list) or len(h) > 60 or not all(isinstance(x, str) and len(x) <= 140 for x in h):
        raise _err(422, 'bad_hashtags', 'hashtags is a list of tags')
    return h


# ── reading posts ───────────────────────────────────────────────────────────────────────────────
def _all(store, collection, where=None):
    cursor = None
    while True:
        page = store.list(collection, where=where, limit=500, cursor=cursor, sort='created_at')
        yield from page['records']
        cursor = page['next_cursor']
        if not cursor:
            return


def _post(store, pid, *, conn=None):
    return store.get(POST, pid) if conn is None else store.get_on(conn, POST, pid)


def _version(store, post, *, conn=None):
    vid = post['data'].get('current_version_id')
    if not vid:
        raise _err(500, 'version_missing', 'This post has no current version')
    version = store.get(VERSION, vid) if conn is None else store.get_on(conn, VERSION, vid)
    v = version['data']
    n = post['data'].get('current_version')
    # A pointer alone is insufficient. JSON booleans and floats can compare equal to integer 1.
    if v.get('post') != post['id'] or type(n) is not int or type(v.get('n')) is not int or v['n'] != n:
        raise _err(500, 'version_missing', 'This post has no matching current version')
    return version


def _writable_post(store, conn, pid):
    # Even actions that do not need the content must refuse an incomplete post before writing.
    post = store.get_on(conn, POST, pid)
    _version(store, post, conn=conn)
    return post


def effective_state(post, now=None):
    s = post['data'].get('state')
    pb = _dt(post['data'].get('post_by'))
    if s in PRE_PUBLISH and pb and (now or _now()) > pb:
        return 'expired'
    return s


def approval_verdict(store, post, settings=None, version=None, events=None, *, conn=None,
                     states=APPROVED_LIKE) -> dict:
    """The server-side verdict (module docstring). Never trusts `state` alone.
    states: which states may count (a post that failed in Postiz keeps the approval the owner gave its words).
    events: the post's timeline when the caller already read it (inside a write transaction: store.timeline_on)."""
    settings = settings or settings_of(store, conn=conn)
    version = version or _version(store, post, conn=conn)
    state = effective_state(post)
    n = post['data'].get('current_version')
    appr, dele = approvers(settings), delegates(settings)
    if state not in states:
        return {'verdict': 'NOT-APPROVED', 'reason': f'state is {state}', 'approved_by': []}
    if events is None:
        pid = post['id']
        events = store.timeline(POST, pid) if conn is None else store.timeline_on(conn, POST, pid)
    counted = {}
    for ev in events:
        t, d = ev['type'], ev.get('diff') or {}
        if t in RESET_TYPES:
            if t == 'soc_unapproved':
                counted.pop(ev['by'], None)
            else:
                counted = {}
        elif t == 'soc_approved':
            by = ev['by'] or ''
            if by == post.get('created_by') and not may_self_approve(settings, by):
                continue
            if by in appr:
                counted[by] = d
            elif by in dele and by != version.get('created_by'):
                counted[by] = d
    now_hash = content_hash(version['data'])
    if version['data'].get('content_hash') != now_hash:
        return {'verdict': 'NOT-APPROVED', 'reason': 'the stored version no longer matches its fingerprint',
                'approved_by': []}
    good = {by: d for by, d in counted.items() if d.get('version') == n and d.get('content_hash') == now_hash}
    if not good:
        return {'verdict': 'NOT-APPROVED', 'approved_by': [],
                'reason': 'no approval by an owner login covers the current version' if not counted else
                          'the approval covered other content than the current version'}
    if settings.get('approvers_rule') == 'all':
        missing = sorted(a for a in appr if a not in good and a != 'local:owner')
        if missing:
            return {'verdict': 'NOT-APPROVED', 'reason': f'{len(missing)} more approver(s) needed',
                    'approved_by': sorted(good)}
    return {'verdict': 'OWNER-APPROVED', 'reason': 'approved by ' + ', '.join(sorted(good)),
            'approved_by': sorted(good), 'version': n, 'content_hash': now_hash}


def _last_type_after(events, types, after_types):
    """True when a row of `types` exists after the last row of `after_types`."""
    last_after = max((i for i, e in enumerate(events) if e['type'] in after_types), default=-1)
    return any(e['type'] in types for e in events[last_after + 1:])


def _approved_at(post):
    ats = [_dt(a.get('at')) for a in (post['data'].get('approvals') or []) if a.get('version') ==
           post['data'].get('current_version')]
    ats = [a for a in ats if a]
    return max(ats) if ats else None


def view_of(post, by, role, settings):
    s = effective_state(post)
    if s == 'awaiting_approval':
        mine = any(a.get('by') == by and a.get('version') == post['data'].get('current_version')
                   for a in (post['data'].get('approvals') or []))
        if role in ('owner', 'delegate') and not mine and (by != post.get('created_by')
                                                           or may_self_approve(settings, by)):
            return 'needs_me'
        return 'waiting'
    return {'draft': 'drafts', 'changes_requested': 'changes', 'revised': 'changes', 'approved': 'approved',
            'in_postiz': 'scheduled', 'published': 'published', 'failed': 'problems', 'drift': 'problems'}.get(
        s, 'closed')


def is_scheduled(post) -> bool:
    """In Postiz as a scheduled post: it goes out by itself. Also when a person put it back to draft there: Postiz may
    post it all the same, so it counts as out only when the host publisher took it out (mode recalled)."""
    pz = post['data'].get('postiz') if isinstance(post['data'].get('postiz'), dict) else {}
    return post['data'].get('state') == 'in_postiz' and pz.get('mode') == 'scheduled'


def shown_state(post):
    """The state a person reads. 'scheduled' only when it really goes out by itself; a Postiz draft stays in_postiz."""
    return 'scheduled' if is_scheduled(post) else effective_state(post)


def goes_by_itself(settings) -> bool:
    """Approved + dated is scheduled for this business: the setting AND the platform switch."""
    return (settings.get('publisher_mode') == 'live' and bool(settings.get('_schedule_push'))
            and settings.get('after_approve') != 'postiz_draft')


def next_step(post, settings):
    s = effective_state(post)
    if is_scheduled(post):
        if (post['data'].get('postiz') or {}).get('recall'):
            return 'Being taken out of the schedule.'
        return 'Goes out by itself on its day. Take it out of the schedule to change it.'
    if s != 'approved':
        return None
    if post['data'].get('by_hand'):
        return 'Approved. Partly posted by hand; the rest is still to do.'
    if settings.get('pause_all'):
        return 'Approved. Every push is on hold (pause all is on).'
    if settings.get('publisher_mode') == 'off':
        return 'Approved. Nothing goes out by itself here: post it yourself when its time comes.'
    if goes_by_itself(settings):
        if settings.get('after_approve') == 'final_click' and not post['data'].get('released_at'):
            return 'Approved. Waiting for the team\'s final "Send to Postiz" tap.'
        when = _dt(post['data'].get('scheduled_at'))
        if not when:
            return 'Approved. Give it a day and a time and it goes out by itself.'
        if when <= _now():
            return 'Approved, but its time has passed. Pick a new time, or post it yourself.'
        return (f'Approved. After the {settings.get("undo_window_min")}-minute undo window it is scheduled and goes '
                'out by itself on its day.')
    if settings.get('after_approve') == 'final_click' and not post['data'].get('released_at'):
        return 'Approved. Waiting for the team\'s final "Send to Postiz" tap.'
    extra = (' Scheduling straight from approval is not switched on yet, so it goes in as a draft.'
             if settings.get('after_approve') == 'postiz_schedule' else '')
    mode = (' (practice run: nothing is sent)' if settings.get('publisher_mode') == 'dry_run'
            and not settings.get('_draft_push') else '')
    return (f'Approved. After the {settings.get("undo_window_min")}-minute undo window it goes to Postiz as a '
            f'draft; a person schedules it there.{extra}{mode}')


def _media_key(m):
    """The picture itself (its stored file or its address), not its place in the list."""
    return str((m or {}).get('file') or (m or {}).get('url') or '')


def with_ai_answers(post, media):
    """The pictures with the AI answers that were filled in later (post field ai_answers) laid over them.

    An answer in the version itself always wins. The stored version and its content_hash stay as they are, so an
    approval keeps counting: the owner approved this picture and these words, and both are the same."""
    late = (post or {}).get('data', {}).get('ai_answers')
    late = late if isinstance(late, dict) else {}
    out = []
    for m in media or []:
        mm = dict(m)
        a = late.get(_media_key(m))
        if mm.get('ai_real') not in ('yes', 'no') and isinstance(a, dict) and a.get('ai_real') in ('yes', 'no'):
            mm.update({k: a.get(k) for k in ('ai_real', 'ai_source', 'ai_by')})
        out.append(mm)
    return out


def _media_out(media):
    out = []
    for m in media or []:
        mm = dict(m)
        f = BIZ_FILE_RE.fullmatch(str(m.get('file') or ''))
        mm['src'] = f'/api/biz/v1/files/{f.group(1)}' if f else m.get('url')
        out.append(mm)
    return out


# ── Postiz back-sync (2026-12-19): what Postiz and the platform say AFTER the push, shown on the card ──────────
POSTIZ_STATES = ('QUEUE', 'PUBLISHED', 'ERROR', 'DRAFT')
PZ_ID_RE = re.compile(r'^[A-Za-z0-9_-]{6,64}$')
METRIC_KEYS = ('reach', 'impressions', 'likes', 'comments', 'shares', 'clicks')
LIVE_URL_HOSTS = frozenset({'www.facebook.com', 'facebook.com', 'm.facebook.com', 'www.instagram.com',
                            'instagram.com', 'business.google.com', 'www.google.com', 'maps.google.com', 'g.page',
                            'www.youtube.com', 'youtube.com', 'youtu.be'})


def _live_url_ok(url) -> bool:
    if not isinstance(url, str) or not url.startswith('https://') or len(url) > 500:
        return False
    from urllib.parse import urlparse
    try:
        return (urlparse(url).hostname or '') in LIVE_URL_HOSTS
    except ValueError:
        return False


def postiz_ids_of(pz) -> list:
    """Every Postiz post id the publisher recorded on this post (list, dict values, or a single id)."""
    pz = pz if isinstance(pz, dict) else {}
    ids = []
    for v in (pz.get('postiz_post_ids') or []) if isinstance(pz.get('postiz_post_ids'), list) else []:
        ids.append(v)
    if isinstance(pz.get('post_ids'), dict):
        ids.extend(pz['post_ids'].values())
    ids.append(pz.get('postiz_post_id'))
    out = []
    for i in ids:
        if isinstance(i, str) and PZ_ID_RE.match(i) and i not in out:
            out.append(i)
    return out


def postiz_card_fields(pz) -> dict:
    """Top-level card fields derived from the back-synced postiz record (no extra schema fields needed)."""
    pz = pz if isinstance(pz, dict) else {}
    sync = pz.get('sync') if isinstance(pz.get('sync'), dict) else {}
    urls = [u for u in (sync.get('release_urls') or {}).values() if _live_url_ok(u)]
    verified = sync.get('verified') if isinstance(sync.get('verified'), dict) else {}
    metrics = sync.get('metrics_total') if isinstance(sync.get('metrics_total'), dict) else None
    return {
        'published_at': sync.get('published_at'),
        'live_url': urls[0] if urls else None,
        'live_urls': urls,
        'live_verified': bool(urls) and all(bool((verified.get(k) or {}).get('verified'))
                                            for k in (sync.get('release_urls') or {})),
        'metrics': metrics,
        'postiz_error': sync.get('error'),
        'postiz_synced_at': sync.get('synced_at'),
    }


def by_hand_fields(d) -> dict:
    """A post a person put on the page: when it went out, without claiming we saw it there."""
    marks = d.get('by_hand') if isinstance(d.get('by_hand'), dict) else {}
    sync = ((d.get('postiz') or {}).get('sync') or {}) if isinstance(d.get('postiz'), dict) else {}
    ats = sorted(m.get('at') for m in marks.values() if m.get('at'))
    return {'by_hand': marks, **({'published_at': ats[0]} if ats and not sync.get('published_at') else {})}


# ── per platform: goes by itself, is a person's to post, is done, or did not go out ──────────────────────────────
def platform_status(post) -> dict:
    """{platform: {status, at?, by?, why?}}; status:
      hand      a person posts it (no scheduler, or this platform is not connected there)
      auto      scheduled in Postiz, goes out by itself        unconfirmed  its time passed, Postiz said nothing yet
      draft     only a draft in Postiz: nobody scheduled it    recalling    being taken out of the schedule
      posted    a person said it is posted                     published    Postiz says it went out
      failed    Postiz could not post it (why = its reason)"""
    d = post['data']
    pz = d.get('postiz') if isinstance(d.get('postiz'), dict) else {}
    ids = postiz_ids_of(pz)
    by_plat = pz.get('post_ids') if isinstance(pz.get('post_ids'), dict) else {}
    sync = pz.get('sync') if isinstance(pz.get('sync'), dict) else {}
    states = sync.get('states') or {}
    when, out = _dt(d.get('scheduled_at')), {}
    if d.get('state') == 'published' and not ids and not d.get('by_hand'):
        return {p: {'status': 'published', 'at': None} for p in d.get('platforms') or []}     # out before we kept track
    for p in d.get('platforms') or []:
        mark = (d.get('by_hand') or {}).get(p)
        if mark:
            out[p] = {'status': 'posted', 'at': mark.get('at'), 'by': mark.get('by')}
            continue
        # a record without a per-platform map (the first drafts) covers every platform of the post
        pid = by_plat.get(p) if by_plat else (ids[0] if ids else None)
        if not pid:
            out[p] = {'status': 'hand'}
            continue
        ps = states.get(pid)
        if ps == 'PUBLISHED' or (not ps and d.get('state') == 'published'):
            out[p] = {'status': 'published', 'at': sync.get('published_at')}
        elif ps == 'ERROR':
            out[p] = {'status': 'failed', 'why': (sync.get('errors') or {}).get(pid) or sync.get('error')}
        elif pz.get('mode') == 'scheduled' and pz.get('recall'):
            out[p] = {'status': 'recalling'}
        elif pz.get('mode') != 'scheduled':
            out[p] = {'status': 'draft'}
        elif when and _now() - when > timedelta(minutes=LATE_MIN):
            out[p] = {'status': 'unconfirmed'}
        else:
            out[p] = {'status': 'auto'}
    return out


HAND_OK = ('hand', 'draft', 'failed')          # a person may post these; the others are done or on their way


def plain_reason(why) -> str:
    """Postiz's own error in words an owner can act on. Unknown text is said to be unknown, never guessed."""
    t = str(why or '').lower()
    if any(k in t for k in ('token', 'expired', 'refresh', 'session', 'reconnect', 'oauth', 'unauthorized', '401')):
        return 'The connection to the page has ended. Connect the page again under Accounts.'
    if any(k in t for k in ('permission', 'not allowed', 'forbidden', '403', 'blocked')):
        return 'The platform did not allow the post. The page connection is missing a permission.'
    if any(k in t for k in ('image', 'picture', 'photo', 'video', 'media', 'aspect', 'file size', 'format')):
        return 'The platform did not accept the picture or video.'
    if any(k in t for k in ('too long', 'characters', 'length')):
        return 'The words are too long for this platform.'
    if any(k in t for k in ('rate', 'limit', 'too many', '429')):
        return 'The platform is taking no more posts right now. Try again later.'
    if 'duplicate' in t:
        return 'The platform says the same post is already there.'
    return 'The platform did not say why in a way we can read. The team can see the exact message.'


def card(store, post, by, role, settings, *, version=None):
    version = version or _version(store, post)
    v = version['data']
    d = post['data']
    you_can_approve = role in ('owner', 'delegate') and effective_state(post) == 'awaiting_approval' \
        and (by != post.get('created_by') or may_self_approve(settings, by))
    return {
        'id': post['id'], 'record_version': post['version'], 'title': d.get('title'),
        'state': d.get('state'), 'effective_state': shown_state(post), 'view': view_of(post, by, role, settings),
        'current_version': d.get('current_version'),
        'content': {'caption': v.get('caption') or '', 'hashtags': v.get('hashtags') or [], 'link': v.get('link'),
                    'utm': v.get('utm'), 'media': _media_out(with_ai_answers(post, v.get('media'))),
                    'per_platform': v.get('per_platform')
                    or {}, 'platforms': v.get('platforms') or d.get('platforms') or [],
                    'made_how': v.get('made_how'), 'made_by': version.get('created_by'),
                    'content_hash': v.get('content_hash')},
        'scheduled_at': d.get('scheduled_at'), 'tz': d.get('tz'), 'post_by': d.get('post_by'),
        'approve_by': d.get('approve_by'), 'occasion': d.get('occasion'), 'labels': d.get('labels') or [],
        'note': d.get('note'), 'approvals': d.get('approvals') or [], 'released_at': d.get('released_at'),
        'postiz': d.get('postiz'), **postiz_card_fields(d.get('postiz')), **by_hand_fields(d),
        'series': d.get('series'), 'series_n': d.get('series_n'),
        'created_by': post.get('created_by'), 'created_at': post.get('created_at'),
        'updated_at': post.get('updated_at'), 'next_step': next_step(post, settings),
        'you': {'role': role, 'can_approve': you_can_approve,
                'can_edit': effective_state(post) in EDITABLE},
    }


def _list_card(store, post, by, role, settings):
    """Keep incomplete posts visible without relaxing version checks on actions or publishing."""
    d = post['data']
    try:
        version = _version(store, post)
    except SchemaError as exc:
        if (exc.status, exc.code) not in ((500, 'version_missing'), (404, 'not_found')):
            raise
    else:
        return card(store, post, by, role, settings, version=version)

    # Project a read-only problem card. Never guess from sibling versions or change the stored post.
    problem = {**d, 'state': 'failed', 'current_version': None, 'approvals': []}
    item = card(store, {**post, 'data': problem}, by, role, settings, version={'data': {}})
    item.update(state=d.get('state'), read_only=True,
                next_step='The current version is missing. Ask the team to restore it.')
    return item


# ── checks (advisory, never blockers while NEWBORN) ─────────────────────────────────────────────
def checks(version, settings):
    v = version['data']
    out = []
    plats = v.get('platforms') or []
    for p in plats:
        cap = (v.get('per_platform') or {}).get(p) or {}
        text = cap.get('raw_text') or '\n\n'.join(x for x in (cap.get('hook'), cap.get('copy'),
                                                             cap.get('comment_question'), cap.get('contact_line'))
                                                 if x) or v.get('caption') or ''
        tags = cap.get('hashtags') if cap.get('hashtags') is not None else (v.get('hashtags') or [])
        lim = CAPTION_LIMITS.get(p)
        if not text.strip():
            out.append({'platform': p, 'check': 'caption', 'level': 'warn', 'says': 'No words for this platform yet'})
        elif lim and len(text) > lim:
            out.append({'platform': p, 'check': 'caption_length', 'level': 'warn',
                        'says': f'The words are {len(text)} characters; {p.replace("_", " ")} allows {lim}'})
        if p == 'instagram' and len(tags) > 30:
            out.append({'platform': p, 'check': 'hashtags', 'level': 'warn', 'says': 'Instagram allows 30 hashtags'})
        elif p == 'instagram' and len(tags) > 8:
            out.append({'platform': p, 'check': 'hashtags', 'level': 'info', 'says': '3 to 8 hashtags read best'})
    if not v.get('media'):
        out.append({'platform': None, 'check': 'picture', 'level': 'warn',
                    'says': 'No picture or video: posts always carry a branded picture'})
    for i, m in enumerate(v.get('media') or [], start=1):
        if (m or {}).get('ai_real') not in ('yes', 'no'):
            out.append({'platform': None, 'check': 'ai_question', 'level': 'warn',
                        'says': f'Picture {i}: AI question not answered'})
    return {'checks': out, 'advisory': True, 'version': v.get('n')}


# ── hooks contract ──────────────────────────────────────────────────────────────────────────────
def check_write(store, op, collection, data, current, *, by, agent, via_pack):
    """Belt to route_owned's braces: no soc_* write happens except through this pack's own routes."""
    if collection in COLLECTIONS and not via_pack:
        raise _err(409, 'use_soc_route', f'{collection} records are written only through /api/biz/v1/soc')


def _load_feed_inbound_social(store) -> list[dict]:
    """Read-only posts from this tenant's db/feed-inbound/social.json (no-follow, refuses tenant mismatch)."""
    try:
        raw = json.loads(Anchored(store.db_dir, 'feed-inbound/social.json').read_text(encoding='utf-8'))
    except (OSError, UnsafePath, ValueError):
        return []
    if not isinstance(raw, dict) or raw.get('tenant') != store.tenant:
        return []
    items = raw.get('items')
    if not isinstance(items, list):
        return []
    out = []
    for idx, it in enumerate(items[:200]):
        if not isinstance(it, dict):
            continue
        state = str(it.get('state') or it.get('status') or 'draft').lower()
        view = 'needs_me' if state == 'awaiting_approval' else (
            'approved' if state == 'approved' else (
                'scheduled' if state in ('scheduled', 'in_postiz') else (
                    'published' if state == 'published' else 'drafts')))
        plats = [p for p in (it.get('platforms') or []) if isinstance(p, str) and p.strip()]
        caption = str(it.get('caption') or it.get('text') or it.get('body') or '')[:4000]
        title = str(it.get('title') or '').strip() or (caption[:64] if caption else f'Social post {idx + 1}')
        media = []
        for m in (it.get('media') or []):
            if isinstance(m, dict) and isinstance(m.get('url'), str) and UPLOAD_PATH_RE.fullmatch(m['url']):
                item = {'url': m['url'], 'kind': m.get('kind') or 'image', 'alt': str(m.get('alt') or '')[:300]}
                for k in ('ai_real', 'ai_source', 'ai_by'):      # pass the maker's answer on, never fill one in
                    if isinstance(m.get(k), str) and m[k]:
                        item[k] = m[k]
                media.append(item)
        if not media and isinstance(it.get('image_url'), str) and UPLOAD_PATH_RE.fullmatch(it['image_url']):
            media.append({'url': it['image_url'], 'kind': 'image', 'alt': title[:200]})
        out.append({
            'id': f"feed:{it.get('id') or idx + 1}",
            'title': title,
            'state': state,
            'view': view,
            'platforms': plats or ['facebook'],
            'caption': caption,
            'media': media,
            'scheduled_at': it.get('scheduled_at'),
            'published_at': it.get('published_at'),
            'updated_at': it.get('updated_at') or it.get('created_at') or raw.get('generated_at') or '',
            'created_at': it.get('created_at') or raw.get('generated_at') or '',
            'source_kind': 'feed_inbound',
            'read_only': True,
        })
    return out


def _load_uploads_social_manifest(store, uploads_dir: Path | str | None = None) -> list[dict]:
    """Read-only made social images from this tenant's uploads/ image-gen manifest (no-follow)."""
    base = Path(uploads_dir) if uploads_dir is not None else UPLOADS_DIR
    candidates = (
        'image-gen/manifest.json',
        'social/manifest.json',
        'social-images/manifest.json',
    )
    out = []
    seen_urls: set[str] = set()
    for rel in candidates:
        try:
            raw = json.loads(Anchored(base, rel).read_text(encoding='utf-8'))
        except (OSError, UnsafePath, ValueError):
            continue
        if isinstance(raw, dict) and raw.get('tenant') and raw.get('tenant') != store.tenant:
            continue
        entries = raw.get('items') if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        if not isinstance(entries, list):
            continue
        for idx, it in enumerate(entries[:200]):
            if not isinstance(it, dict):
                continue
            raw_url = str(it.get('url') or it.get('path') or '').strip()
            if not raw_url:
                continue
            if not raw_url.startswith('/uploads/'):
                raw_url = '/uploads/' + raw_url.lstrip('/')
            if not UPLOAD_PATH_RE.fullmatch(raw_url) or '..' in raw_url or '//' in raw_url:
                continue
            if raw_url in seen_urls:
                continue
            seen_urls.add(raw_url)
            title = str(it.get('title') or it.get('prompt') or it.get('name') or '').strip()[:120] or f'Generated image {idx + 1}'
            caption = str(it.get('caption') or it.get('prompt') or '')[:1000]
            plats = [p for p in (it.get('platforms') or []) if isinstance(p, str) and p.strip()]
            media_item = {'url': raw_url, 'kind': 'image', 'alt': title[:200]}
            for k in ('ai_real', 'ai_source', 'ai_by'):      # pass the maker's answer on, never fill one in
                if isinstance(it.get(k), str) and it[k]:
                    media_item[k] = it[k]
            out.append({
                'id': f"img:{it.get('id') or idx + 1}",
                'title': title,
                'state': 'draft',
                'view': 'drafts',
                'platforms': plats or ['facebook', 'instagram'],
                'caption': caption,
                'media': [media_item],
                'scheduled_at': None,
                'published_at': None,
                'updated_at': str(it.get('created_at') or it.get('at') or ''),
                'created_at': str(it.get('created_at') or it.get('at') or ''),
                'source_kind': 'uploads_manifest',
                'read_only': True,
            })
    return out


def load_social_channels_slice_for_dir(db_dir, tenant: str) -> tuple[str, list[dict], str | None]:
    return load_social_channels_slice(db_dir, tenant)


def _load_social_channels_slice(store) -> tuple[str, list[dict], str | None]:
    return load_social_channels_slice(store.db_dir, store.tenant)


def _read_social_integrations(tenant: str, st: dict, *, map_path: str | None = None,
                              channel_id: str | None = None, store=None) -> dict:
    """Real fail-closed social integrations reader backed by POSTIZ_OWNER_MAP + PostizProxy
    or, when POSTIZ_OWNER_MAP is absent in a tenant container, the tenant's own Anchored
    db/feed-inbound/social-channels.json slice.

    Tenant identity comes ONLY from server-side store.tenant. Foreign channel IDs are refused.
    """
    base_meta = {
        'meta_visibility': st['meta_visibility'],
        'publisher_mode': st['publisher_mode'],
    }
    try:
        owner_map = load_owner_map(map_path)
    except PostizRefused as exc:
        if map_path is None and store is not None:
            slice_status, slice_channels, slice_err = _load_social_channels_slice(store)
            if slice_status == 'ok':
                if channel_id:
                    matched = [c for c in slice_channels if c['id'] == channel_id]
                    if not matched:
                        raise _err(403, 'channel_not_owned', 'Social channel is not owned by this business')
                    slice_channels = matched
                if not slice_channels:
                    return {
                        'state': 'not_connected',
                        'status': 'not_connected',
                        'connected': False,
                        'source': 'feed_inbound_slice',
                        'channels': [],
                        'accounts': [],
                        'says': 'No social accounts linked yet.',
                        **base_meta,
                    }
                return {
                    'state': 'connected',
                    'status': 'connected',
                    'connected': True,
                    'source': 'feed_inbound_slice',
                    'channels': slice_channels,
                    'accounts': slice_channels,
                    'says': f'{len(slice_channels)} social account{"s" if len(slice_channels) != 1 else ""} connected.',
                    **base_meta,
                }
            if slice_status == 'refused':
                if channel_id:
                    raise _err(403, 'channel_not_owned', 'Social channel is not owned by this business')
                return {
                    'state': 'not_connected',
                    'status': 'not_connected',
                    'connected': False,
                    'owner_map_status': 'refused',
                    'slice_status': 'refused',
                    'channels': [],
                    'accounts': [],
                    'says': 'No social accounts linked yet.',
                    'error': slice_err,
                    **base_meta,
                }
        if channel_id:
            raise _err(403, 'channel_not_owned', 'Social channel is not owned by this business')
        return {
            'state': 'not_connected',
            'status': 'not_connected',
            'connected': False,
            'owner_map_status': 'refused',
            'channels': [],
            'accounts': [],
            'says': 'No social accounts linked yet.',
            'error': str(exc),
            **base_meta,
        }

    chans = owner_map.get(tenant) or frozenset()
    if channel_id:
        if channel_id not in chans:
            raise _err(403, 'channel_not_owned', 'Social channel is not owned by this business')
        chans = frozenset([channel_id])

    if not chans:
        return {
            'state': 'not_connected',
            'status': 'not_connected',
            'connected': False,
            'channels': [],
            'accounts': [],
            'says': 'No social accounts linked yet.',
            **base_meta,
        }

    postiz_url = (os.getenv('POSTIZ_API_URL') or '').strip()
    postiz_key = (os.getenv('POSTIZ_API_KEY') or '').strip()
    if postiz_url and postiz_key:
        proxy = PostizProxy(postiz_url, postiz_key, owner_map_path=map_path)
        try:
            live_rows = proxy.list_channels(tenant)
        except PostizRefused as exc:
            return {
                'state': 'not_connected',
                'status': 'not_connected',
                'connected': False,
                'owner_map_status': 'refused',
                'channels': [],
                'accounts': [],
                'says': 'No social accounts linked yet.',
                'error': str(exc),
                **base_meta,
            }
        except PostizUpstream as exc:
            return {
                'state': 'unknown',
                'status': 'unknown',
                'connected': False,
                'channels': [],
                'accounts': [],
                'says': 'Social connection status could not be checked right now.',
                'error': str(exc),
                **base_meta,
            }
        channels = []
        for r in live_rows:
            if not isinstance(r, dict) or r.get('id') not in chans:
                continue
            channels.append({
                'id': str(r.get('id')),
                'name': str(r.get('name') or r.get('profile') or r.get('id')),
                'platform': str(r.get('providerIdentifier') or r.get('platform') or r.get('type') or 'social'),
                'handle': str(r.get('profile') or r.get('handle') or ''),
                'status': 'disconnected' if r.get('disabled') else 'connected',
            })
        if not channels:
            return {
                'state': 'not_connected',
                'status': 'not_connected',
                'connected': False,
                'channels': [],
                'accounts': [],
                'says': 'No social accounts linked yet.',
                **base_meta,
            }
        return {
            'state': 'connected',
            'status': 'connected',
            'connected': True,
            'channels': channels,
            'accounts': channels,
            'says': f'{len(channels)} social account{"s" if len(channels) != 1 else ""} connected.',
            **base_meta,
        }

    # Tenant container has no Postiz API key (Hard Stop): owner map alone proves this tenant's own channels.
    channels = [
        {'id': cid, 'name': cid, 'platform': 'social', 'handle': '', 'status': 'connected'}
        for cid in sorted(chans)
    ]
    return {
        'state': 'connected',
        'status': 'connected',
        'connected': True,
        'channels': channels,
        'accounts': channels,
        'says': f'{len(channels)} social account{"s" if len(channels) != 1 else ""} connected.',
        **base_meta,
    }


def _postiz_items(store, f, t, own=None, recalled=()):
    """Postiz-side calendar items for [f, t] from the host-published slice. Fail-closed, never raises.

    own: {Postiz post id: our post id}, so an item that is one of our own posts carries post_id and is drawn once.
    recalled: Postiz ids taken out of the schedule here; their leftover drafts there are not shown.

    Every item must sit on a channel in THIS tenant's own channel slice; the platform filter is
    enabled_platforms() (Facebook only for now).
    """
    plats = list(enabled_platforms())
    base = {'platforms': plats, 'items': [], 'days': {}}
    st_ch, channels, _err_ch = _load_social_channels_slice(store)
    if st_ch != 'ok' or not channels:
        return {**base, 'state': 'not_connected', 'says': 'No social accounts linked yet.'}
    status, payload, err = load_social_calendar_slice(store.db_dir, store.tenant)
    if status == 'missing':
        return {**base, 'state': 'not_synced', 'says': 'The Postiz calendar has not synced yet.'}
    if status != 'ok':
        return {**base, 'state': 'unknown', 'says': 'The Postiz calendar could not be read right now.', 'error': err}
    allowed = {c['id'] for c in channels}
    items = [it for it in shape_items(payload['items'], allowed, plats, f, t) if it['id'] not in recalled]
    for it in items:
        if (own or {}).get(it['id']):
            it['post_id'] = own[it['id']]
    days = {}
    for it in items:
        days.setdefault(it['publish_at'][:10], []).append(it)
    return {**base, 'state': 'connected', 'says': f'{len(items)} item{"s" if len(items) != 1 else ""} from Postiz.',
            'as_of': payload['as_of'], 'items': items, 'days': days}


# ── routes ──────────────────────────────────────────────────────────────────────────────────────
def register_routes(bp, api, ctx):
    from flask import current_app, jsonify, request, send_file

    base = f'{api}/soc'

    def route(rule, methods, name, *, atomic=False):
        def deco(fn):
            def view(**kw):
                ctx.require_pack(PACK)
                if atomic:
                    # Buffer input before locking. Read permissions, post and version under the same
                    # lock as the writes, then build the response before committing. Exceptions roll
                    # the whole action back. Bulk approval and series take their own per-step locks.
                    request.get_data(cache=True)
                    with ctx.store()._tx() as conn:
                        return fn(conn=conn, **kw)
                return fn(**kw)
            view.__name__ = 'soc_' + name
            bp.add_url_rule(base + rule, endpoint='soc_' + name, view_func=view, methods=methods)
            return fn
        return deco

    def who(conn=None):
        store = ctx.store()
        st = settings_of(store, conn=conn)
        by, agent = ctx.by(), ctx.is_agent()
        return store, st, by, agent, role_of(by, agent, st)

    def src(body, agent):
        s = body.get('source')
        return s if s is not None or not agent else None    # the store refuses an agent write without one (422)

    def need(role, allowed, what):
        if role not in allowed:
            if role == 'agent':
                raise _err(403, 'agent_not_allowed', f'The agent key cannot {what}; a person does that')
            if 'owner' in allowed and role == 'team':
                raise _err(403, 'owner_only', f'Only the business owner can {what}')
            raise _err(403, 'not_allowed', f'You cannot {what} on this post')

    def same_version(post, body):
        v = body.get('version')
        if v is None:
            raise _err(428, 'version_required', 'Say which version you are acting on (version)')
        if type(v) is not int or v != post['data'].get('current_version'):
            raise _err(409, 'stale_version', 'This post changed since you opened it. Reload to see the new version.',
                       current_version=post['data'].get('current_version'))

    def move(store, post, patch, *, by, agent, source, event, diff, conn, clear=None):
        """A post change and its event. conn = inside the caller's write transaction (both commit or neither)."""
        rec = store.update(POST, post['id'], patch, expected_version=post['version'], by=by, source=source,
                           agent=agent, via_pack=True, route=True, clear=clear, conn=conn)
        store.note_activity(collection=POST, record_id=post['id'], type_=event, by=by, source=source, diff=diff,
                            conn=conn)
        return rec

    def out(store, post, by, role, st, status=200, *, conn, **extra):
        ver = _version(store, post, conn=conn)
        return jsonify({**card(store, post, by, role, st, version=ver), **extra}), status

    def new_version(store, post, st, changes, *, by, agent, source, made_how, conn):
        cur = _version(store, post, conn=conn)
        v = dict(cur['data'])
        for k in ('caption', 'hashtags', 'link', 'utm', 'media', 'per_platform', 'platforms'):
            if k in changes:
                v[k] = changes[k]
        v.update({'n': post['data']['current_version'] + 1, 'parent': post['data']['current_version'],
                  'made_how': made_how, 'diff_summary': changes.get('diff_summary') or
                  ('changed: ' + ', '.join(sorted(k for k in changes if k != 'diff_summary')))})
        v.pop('content_hash', None)
        h = content_hash(v)
        if h == cur['data'].get('content_hash'):
            return None
        v['content_hash'] = h
        return store.create(VERSION, {k: val for k, val in v.items() if val not in (None, '')}, by=by,
                            source=source, agent=agent, via_pack=True, route=True, conn=conn)

    def after_edit_state(state):
        return 'draft' if state == 'draft' else 'awaiting_approval'

    # ── reads ──
    @route('/posts', ['GET'], 'list')
    def list_posts():
        store, st, by, agent, role = who()
        view = VIEW_ALIASES.get(request.args.get('view') or 'all', request.args.get('view') or 'all')
        if view not in VIEWS:
            raise _err(400, 'bad_view', 'view is one of ' + ', '.join(VIEWS))
        counts = {v: 0 for v in VIEWS}
        cards = []
        seen_ids = set()
        for p in _all(store, POST):
            c = _list_card(store, p, by, role, st)
            seen_ids.add(c['id'])
            counts[c['view']] += 1
            counts['all'] += 1
            if view == 'all' or c['view'] == view:
                cards.append(c)
        uploads_dir = current_app.config.get('SOCIAL_UPLOADS_DIR') or current_app.config.get('BRAND_KIT_UPLOADS_DIR')
        for ext_card in (_load_feed_inbound_social(store) + _load_uploads_social_manifest(store, uploads_dir)):
            if ext_card['id'] in seen_ids:
                continue
            seen_ids.add(ext_card['id'])
            vkey = ext_card['view'] if ext_card['view'] in counts else 'drafts'
            counts[vkey] += 1
            counts['all'] += 1
            if view == 'all' or vkey == view:
                cards.append(ext_card)
        cards.sort(key=lambda c: (c.get('scheduled_at') or '9999', c['updated_at'] or ''))
        return jsonify({'view': view, 'posts': cards, 'counts': counts, 'you': {'role': role, 'by': by},
                        'settings': {k: st[k] for k in ('platforms_enabled', 'allowed_platforms', 'after_approve', 'meta_visibility',
                                                        'publisher_mode', 'pause_all', 'approvers_rule')}})

    @route('/posts/<pid>', ['GET'], 'get')
    def get_post(pid):
        store, st, by, agent, role = who()
        p = _post(store, pid)
        reqs = [dict(r['data'], id=r['id'], by=r['created_by'], at=r['created_at']) for r in
                _all(store, REQUEST, where={'post': pid})]
        coms = [dict(r['data'], id=r['id'], by=r['created_by'], at=r['created_at']) for r in
                _all(store, COMMENT, where={'post': pid})]
        return jsonify({**card(store, p, by, role, st), 'requests': reqs, 'comments': coms,
                        'verdict': approval_verdict(store, p, st)})

    @route('/posts/<pid>/timeline', ['GET'], 'timeline')
    def timeline(pid):
        store = ctx.store()
        return jsonify({'events': store.timeline(POST, pid)})

    @route('/posts/<pid>/versions', ['GET'], 'versions')
    def versions(pid):
        store = ctx.store()
        p = _post(store, pid)
        vs = sorted(_all(store, VERSION, where={'post': pid}), key=lambda r: r['data'].get('n') or 0)
        return jsonify({'versions': [dict(r['data'], id=r['id'],
                                          media=_media_out(with_ai_answers(p, r['data'].get('media'))
                                                           if r['id'] == p['data'].get('current_version_id')
                                                           else r['data'].get('media')),
                                          made_by=r['created_by'], at=r['created_at']) for r in vs]})

    @route('/checks/<pid>', ['GET'], 'checks')
    def post_checks(pid):
        store = ctx.store()
        p = _post(store, pid)
        ver = _version(store, p)
        return jsonify(checks({**ver, 'data': {**ver['data'], 'media': with_ai_answers(p, ver['data'].get('media'))}},
                              settings_of(store)))

    # ── create + send ──
    @route('/posts', ['POST'], 'create', atomic=True)
    def create(*, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('agent', 'team', 'owner', 'delegate'), 'add posts')
        b = ctx.body()
        title = b.get('title')
        if not isinstance(title, str) or not title.strip():
            raise _err(422, 'title_required', 'Give the post a short title')
        plats = _check_platforms(b.get('platforms') or list(st['platforms_enabled']), st)
        v = {'n': 1, 'caption': b.get('caption') or '', 'hashtags': _check_hashtags(b.get('hashtags')),
             'link': b.get('link') or '', 'utm': b.get('utm') if isinstance(b.get('utm'), dict) else None,
             'media': _check_media(store, b.get('media'), conn=conn),
             'per_platform': _check_per_platform(b.get('per_platform')),
             'platforms': plats, 'made_how': 'agent' if agent else (b.get('made_how') if b.get('made_how') in
                                                                    ('upload', 'import') else 'upload')}
        v['content_hash'] = content_hash(v)
        for k in ('scheduled_at', 'post_by', 'approve_by'):
            if b.get(k) is not None and _dt(b[k]) is None:
                raise _err(422, 'bad_datetime', f'{k} must be an ISO date-time')
        if b.get('scheduled_at') and b.get('post_by') and _dt(b['scheduled_at']) > _dt(b['post_by']):
            raise _err(422, 'after_post_by', 'The scheduled time is after the must-go-out-by time')
        source = src(b, agent)
        # validate the version before anything is written (the ref is checked on insert)
        store.registry.validate(VERSION, {**{k: x for k, x in v.items() if x not in (None, '')},
                                          'post': '00000000-0000-0000-0000-000000000000'}, partial=False)
        pdata = {'title': title.strip()[:300], 'state': 'draft', 'current_version': 1, 'platforms': plats}
        for k in ('scheduled_at', 'tz', 'post_by', 'approve_by', 'occasion', 'labels', 'note', 'legacy_id'):
            if b.get(k) not in (None, '', []):
                pdata[k] = b[k]
        post = store.create(POST, pdata, by=by, source=source, agent=agent, via_pack=True, route=True, conn=conn)
        ver = store.create(VERSION, {**{k: x for k, x in v.items() if x not in (None, '')}, 'post': post['id']},
                           by=by, source=source, agent=agent, via_pack=True, route=True, conn=conn)
        post = store.update(POST, post['id'], {'current_version_id': ver['id']}, expected_version=post['version'],
                            by=by, source=source, agent=agent, via_pack=True, route=True, conn=conn)
        store.note_activity(collection=POST, record_id=post['id'], type_='soc_created', by=by, source=source,
                            diff={'version': 1, 'content_hash': v['content_hash'], 'title': pdata['title']}, conn=conn)
        if b.get('send') is True:
            post = move(store, post, {'state': 'awaiting_approval'}, by=by, agent=agent, source=source,
                        event='soc_sent', diff={'version': 1, 'from': 'draft'}, conn=conn)
        return out(store, post, by, role, st, 201, conn=conn)

    @route('/posts/<pid>/send', ['POST'], 'send', atomic=True)
    def send(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('agent', 'team', 'owner', 'delegate'), 'send posts for approval')
        p, b = _writable_post(store, conn, pid), ctx.body()
        s = effective_state(p)
        if s not in ('draft', 'revised', 'changes_requested'):
            raise _err(409, 'bad_state', f'Only a draft or a revised post is sent for approval (this one is {s})')
        p = move(store, p, {'state': 'awaiting_approval'}, by=by, agent=agent, source=src(b, agent), event='soc_sent',
                 diff={'version': p['data']['current_version'], 'from': s}, clear=['approvals'] if
                 p['data'].get('approvals') else None, conn=conn)
        return out(store, p, by, role, st, conn=conn)

    # ── owner decisions ──
    def do_approve(store, st, p, by, role, b, *, conn):
        need(role, ('owner', 'delegate'), 'approve a post')
        same_version(p, b)
        s = effective_state(p)
        if s == 'expired':
            raise _err(409, 'post_by_passed', 'The must-go-out-by time has passed; this post can no longer go out')
        if s != 'awaiting_approval':
            raise _err(409, 'bad_state', f'This post is not waiting for approval (it is {s})')
        self_approved = by == p.get('created_by')
        if self_approved and not may_self_approve(st, by):
            raise _err(403, 'approver_is_creator', 'The person who made a post does not approve it')
        ver = _version(store, p, conn=conn)
        if role == 'delegate' and by == ver.get('created_by'):
            raise _err(403, 'approver_is_creator', 'A delegate does not approve a version they made')
        n, h = p['data']['current_version'], ver['data']['content_hash']
        appr = [a for a in (p['data'].get('approvals') or []) if a.get('version') == n and a.get('by') != by]
        entry = {'by': by, 'at': _iso(_now()), 'version': n, 'role': role}   # the hash lives in the activity row
        owners = sorted(approvers(st))
        if role == 'delegate':
            entry['on_behalf_of'] = owners
        if self_approved:
            entry['self_approved'] = True                 # shown on the card: "approved by the owner, who made it"
        appr.append(entry)
        complete = st['approvers_rule'] != 'all' or all(o in {a['by'] for a in appr}
                                                        for o in owners if o != 'local:owner')
        p = store.update(POST, p['id'], {'approvals': appr, **({'state': 'approved'} if complete else {})},
                         expected_version=p['version'], by=by, agent=False, via_pack=True, route=True, conn=conn)
        store.note_activity(collection=POST, record_id=p['id'], type_='soc_approved', by=by,
                            diff={'version': n, 'content_hash': h, 'role': role, 'complete': complete,
                                  'rule': st['approvers_rule'], 'self_approved': self_approved,
                                  **({'on_behalf_of': owners} if role == 'delegate' else {})}, conn=conn)
        return p

    @route('/posts/<pid>/approve', ['POST'], 'approve', atomic=True)
    def approve(pid, *, conn):
        store, st, by, agent, role = who(conn)
        p = do_approve(store, st, _post(store, pid, conn=conn), by, role, ctx.body(), conn=conn)
        return out(store, p, by, role, st, conn=conn)

    @route('/posts/approve-bulk', ['POST'], 'approve_bulk')
    def approve_bulk():
        store, st, by, agent, role = who()
        need(role, ('owner', 'delegate'), 'approve posts')
        items = ctx.body().get('items')
        if not isinstance(items, list) or not items or len(items) > 50:
            raise _err(422, 'bad_items', 'items is a list of {id, version} (up to 50)')
        if not all(isinstance(it, dict) for it in items):
            raise _err(400, 'bad_items', 'Each item must be an object like {id, version}')
        results = []
        for it in items:
            try:
                # Each item can succeed or fail independently. Recheck authority after taking the lock.
                with store._tx() as conn:
                    store, st, by, agent, role = who(conn)
                    p = _post(store, str(it.get('id')), conn=conn)
                    p = do_approve(store, st, p, by, role, it, conn=conn)
                results.append({'id': p['id'], 'ok': True, 'state': p['data']['state']})
            except SchemaError as exc:
                results.append({'id': (it or {}).get('id'), 'ok': False, 'code': exc.code, 'error': exc.message})
        return jsonify({'results': results, 'approved': sum(r['ok'] for r in results)})

    @route('/posts/<pid>/unapprove', ['POST'], 'unapprove', atomic=True)
    def unapprove(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate'), 'take back an approval')
        p = _writable_post(store, conn, pid)
        mine = [a for a in (p['data'].get('approvals') or []) if a.get('by') == by
                and a.get('version') == p['data']['current_version']]
        if not mine or effective_state(p) not in ('approved', 'awaiting_approval'):
            raise _err(409, 'nothing_to_undo', 'You have not approved this version')
        at = _dt(mine[-1].get('at'))
        if at and _now() - at > timedelta(minutes=int(st['undo_window_min'])):
            raise _err(409, 'undo_window_passed', 'The undo window has passed; ask for changes instead')
        rest = [a for a in p['data']['approvals'] if a not in mine]
        p = move(store, p, {'state': 'awaiting_approval', 'approvals': rest} if rest else
                 {'state': 'awaiting_approval'}, by=by, agent=False, source=None, event='soc_unapproved',
                 diff={'version': p['data']['current_version']}, clear=None if rest else ['approvals'], conn=conn)
        return out(store, p, by, role, st, conn=conn)

    @route('/posts/<pid>/reject', ['POST'], 'reject', atomic=True)
    def reject(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate'), 'turn a post down')
        p, b = _writable_post(store, conn, pid), ctx.body()
        same_version(p, b)
        reason = b.get('reason')
        if not isinstance(reason, str) or not reason.strip():
            raise _err(422, 'reason_required', 'Say why, so the next post is better')
        s = effective_state(p)
        if s not in ('awaiting_approval', 'approved', 'changes_requested', 'revised'):
            raise _err(409, 'bad_state', f'This post cannot be turned down now (it is {s})')
        store.create(COMMENT, {'post': p['id'], 'on_version': p['data']['current_version'], 'text': reason[:4000],
                               'kind': 'reject_reason'}, by=by, agent=False, via_pack=True, route=True, conn=conn)
        p = move(store, p, {'state': 'rejected'}, by=by, agent=False, source=None, event='soc_rejected',
                 diff={'version': p['data']['current_version'], 'from': s, 'reason': reason[:4000]},
                 clear=['approvals'] if p['data'].get('approvals') else None, conn=conn)
        return out(store, p, by, role, st, conn=conn)

    # ── change requests ──
    def file_request(store, st, p, by, agent, role, b, kind, event, extra=None, *, conn):
        """conn: inside the caller's write transaction (the request, the move and the caller's own writes commit
        together, or none of them)."""
        same_version(p, b)
        notes = b.get('notes')
        if not isinstance(notes, str) or not notes.strip():
            raise _err(422, 'notes_required', 'Say what should change')
        source = src(b, agent)
        if agent and not ((source or {}).get('words')):
            raise _err(422, 'words_required', 'A change the agent files for someone carries their own words '
                                              '(source.words, verbatim)')
        s = effective_state(p)
        if s not in ('draft', 'awaiting_approval', 'approved', 'changes_requested', 'revised'):
            raise _err(409, 'bad_state', f'Changes cannot be asked on this post now (it is {s})')
        req = store.create(REQUEST, {'post': p['id'], 'on_version': p['data']['current_version'], 'kind': kind,
                                     'notes': notes[:8000], 'state': 'open', **(extra or {})},
                           by=by, source=source, agent=agent, via_pack=True, route=True, conn=conn)
        p = move(store, p, {'state': 'changes_requested'}, by=by, agent=agent, source=source, event=event, conn=conn,
                 diff={'version': p['data']['current_version'], 'from': s, 'request': req['id'], 'kind': kind,
                       'notes': notes[:8000], **({'words': source.get('words')} if source and source.get('words')
                                                  else {})},
                 clear=['approvals'] if p['data'].get('approvals') else None)
        return p, req

    @route('/posts/<pid>/request-changes', ['POST'], 'request_changes', atomic=True)
    def request_changes(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'ask for changes')
        b = ctx.body()
        kind = b.get('kind') or 'change_text'
        if kind not in ('change_text', 'change_image', 'replace_image', 'reschedule', 'other', 'regenerate_image'):
            raise _err(422, 'bad_kind', 'kind is change_text, change_image, replace_image, regenerate_image, '
                                        'reschedule or other')
        p = _writable_post(store, conn, pid)
        p, req = file_request(store, st, p, by, agent, role, b, kind, 'soc_changes_requested', conn=conn)
        return out(store, p, by, role, st, request_id=req['id'], conn=conn)

    @route('/posts/<pid>/image-request', ['POST'], 'image_request', atomic=True)
    def image_request(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'ask for a new picture')
        b = ctx.body()
        mode = b.get('mode') or 'regenerate'
        if mode not in ('regenerate', 'edit'):
            raise _err(422, 'bad_mode', 'mode is regenerate (a new picture) or edit (change this picture)')
        refs = b.get('reference_files') or []
        if not isinstance(refs, list) or len(refs) > 5:
            raise _err(422, 'bad_reference', 'reference_files is a list of up to 5 stored pictures')
        for r in refs:
            mm = BIZ_FILE_RE.fullmatch(str(r))
            if not mm or not store.file_verified(mm.group(1), conn=conn):
                raise _err(422, 'media_not_stored', 'A reference picture is not in this business\'s file store')
        kind = 'regenerate_image' if mode == 'regenerate' else 'change_image'
        p = _writable_post(store, conn, pid)
        p, req = file_request(store, st, p, by, agent, role, b, kind, 'soc_image_request',
                              extra={'mode': mode, **({'reference_files': refs} if refs else {})}, conn=conn)
        return out(store, p, by, role, st, request_id=req['id'], conn=conn)

    # ── edits (each makes a new immutable version) ──
    def apply_edit(store, st, p, by, agent, role, b, changes, made_how, *, conn):
        same_version(p, b)
        s = effective_state(p)
        if s not in EDITABLE:
            raise _err(409, 'bad_state', f'This post cannot be edited now (it is {s})')
        source = src(b, agent)
        ver = new_version(store, p, st, changes, by=by, agent=agent, source=source, made_how=made_how, conn=conn)
        if ver is None:
            return p, False
        resolves = b.get('resolves') or []
        if not isinstance(resolves, list):
            raise _err(422, 'bad_resolves', 'resolves is a list of request ids')
        done = []
        for rid in resolves:
            r = store.get_on(conn, REQUEST, str(rid))
            if r['data'].get('post') != p['id']:
                raise _err(404, 'not_found', 'No such request on this post')
            if r['data'].get('state') in ('open', 'in_work'):
                store.update(REQUEST, r['id'], {'state': 'done', 'result_version': ver['data']['n']},
                             expected_version=r['version'], by=by, source=source, agent=agent, via_pack=True,
                             route=True, conn=conn)
                done.append(r['id'])
        to = after_edit_state(s)
        patch = {'current_version': ver['data']['n'], 'current_version_id': ver['id'], 'state': to}
        if 'platforms' in changes:
            patch['platforms'] = changes['platforms']
        p = move(store, p, patch, by=by, agent=agent, source=source, event='soc_version_added',
                 diff={'version': ver['data']['n'], 'parent': ver['data']['parent'], 'from': s, 'to': to,
                       'made_how': made_how, 'content_hash': ver['data']['content_hash'], 'resolves': done,
                       'changed': sorted(k for k in changes if k != 'diff_summary')},
                 clear=['approvals'] if p['data'].get('approvals') else None, conn=conn)
        return p, True

    @route('/posts/<pid>/edit', ['POST'], 'edit', atomic=True)
    def edit(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'edit posts')
        p, b = _post(store, pid, conn=conn), ctx.body()
        changes = {}
        if 'caption' in b:
            if not isinstance(b['caption'], str) or len(b['caption']) > 50000:
                raise _err(422, 'bad_caption', 'caption is text')
            changes['caption'] = b['caption']
        if 'hashtags' in b:
            changes['hashtags'] = _check_hashtags(b['hashtags'])
        if 'link' in b:
            if b['link'] and (not isinstance(b['link'], str) or not b['link'].startswith(('https://', 'http://'))):
                raise _err(422, 'bad_link', 'link is an http(s) address')
            changes['link'] = b['link'] or ''
        if 'utm' in b:
            changes['utm'] = b['utm'] if isinstance(b['utm'], dict) else None
        if 'per_platform' in b:
            changes['per_platform'] = _check_per_platform(b['per_platform'])
        if 'platforms' in b:
            changes['platforms'] = _check_platforms(b['platforms'], st)
        if b.get('diff_summary'):
            changes['diff_summary'] = str(b['diff_summary'])[:500]
        if not [k for k in changes if k != 'diff_summary']:
            raise _err(422, 'nothing_to_change', 'Send caption, hashtags, link, per_platform or platforms')
        if b.get('approve') is True and role not in ('owner', 'delegate'):
            raise _err(403, 'owner_only', 'Only the business owner can approve a post')
        p, changed = apply_edit(store, st, p, by, agent, role, b, changes, 'agent' if agent else 'edit', conn=conn)
        if b.get('approve') is True and changed:
            p = do_approve(store, st, p, by, role, {'version': p['data']['current_version']}, conn=conn)
        return out(store, p, by, role, st, unchanged=not changed, conn=conn)

    @route('/posts/<pid>/media', ['POST'], 'media', atomic=True)
    def media(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'change pictures')
        p, b = _post(store, pid, conn=conn), ctx.body()
        cur = list(_version(store, p, conn=conn)['data'].get('media') or [])
        if 'remove_index' in b and b.get('remove_index') is None:
            raise _err(400, 'bad_index', 'remove_index must be a picture position (a whole number), not null')
        idx = b.get('replace_index', b.get('remove_index'))
        if idx is not None and (not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < len(cur)):
            raise _err(422, 'bad_index', 'No picture at that position')
        if 'remove_index' in b and b.get('file') is None and b.get('url') is None:
            cur.pop(idx)
        else:
            item = _check_media_item(store, {k: b.get(k) for k in ('file', 'url', 'kind', 'alt', 'cover',
                                                                    'provenance', 'ai_real', 'ai_source', 'ai_by')},
                                     conn=conn)
            if idx is None:
                if len(cur) >= MAX_MEDIA:
                    raise _err(422, 'bad_media', f'A post carries up to {MAX_MEDIA} pictures or videos')
                cur.append(item)
            else:
                cur[idx] = item
        made_how = b.get('made_how') if b.get('made_how') in ('regenerate', 'upload', 'agent') else \
            ('agent' if agent else 'upload')
        p, changed = apply_edit(store, st, p, by, agent, role, b, {'media': cur}, made_how, conn=conn)
        return out(store, p, by, role, st, unchanged=not changed, conn=conn)

    @route('/posts/<pid>/ai-answers', ['POST'], 'ai_answers', atomic=True)
    def ai_answers(pid, *, conn):
        """Fill in the AI answer of pictures that have none, WITHOUT a new version: the approval stays.
        Body: version, answers: [{index (from 0), ai_real, ai_source, ai_by}]. It only fills a gap. Another answer for
        a picture that has one is refused; that is a change of the post (edit), and the owner approves again."""
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'answer the AI question')
        p, b = _post(store, pid, conn=conn), ctx.body()
        same_version(p, b)
        if effective_state(p) not in EDITABLE:
            raise _err(409, 'not_open', 'This post is closed or already with the publisher; '
                                        'its AI answers cannot be filled in here')
        ver = _version(store, p, conn=conn)
        media, answers = with_ai_answers(p, ver['data'].get('media')), b.get('answers')
        if not isinstance(answers, list) or not 1 <= len(answers) <= MAX_MEDIA:
            raise _err(422, 'bad_answers', f'answers is a list of 1 to {MAX_MEDIA} answers')
        late, new = dict(p['data'].get('ai_answers') or {}), []
        for a in answers:
            idx = a.get('index') if isinstance(a, dict) else None
            if type(idx) is not int or not 0 <= idx < len(media):
                raise _err(422, 'bad_index', 'No picture at that position')
            words = {k: a.get(k) for k in ('ai_real', 'ai_source', 'ai_by')}
            if words['ai_real'] not in ('yes', 'no'):
                raise _err(422, 'bad_answers', 'ai_real is the word "yes" or "no"')
            for k in ('ai_source', 'ai_by'):
                if not isinstance(words[k], str) or not 1 <= len(words[k].strip()) <= 80 or len(words[k]) > 80:
                    raise _err(422, 'bad_answers', f'{k} is text of 1 to 80 characters')
            m, key = media[idx], _media_key(media[idx])
            if m.get('ai_real') in ('yes', 'no'):
                if m['ai_real'] != words['ai_real']:
                    raise _err(409, 'already_answered', f'Picture {idx + 1} has another answer already. '
                                                        'Change the picture in the post; the owner approves it again')
                continue
            late[key] = words
            media = with_ai_answers({'data': {'ai_answers': late}}, media)
            new.append({'picture': idx + 1, **words})
        if new:
            p = move(store, p, {'ai_answers': late}, by=by, agent=agent, source=src(b, agent),
                     event='soc_ai_answered', diff={'version': p['data']['current_version'], 'answers': new}, conn=conn)
        return out(store, p, by, role, st, unchanged=not new, conn=conn)

    # ── schedule, comment, withdraw/restore, final click ──
    @route('/posts/<pid>/schedule', ['POST'], 'schedule', atomic=True)
    def schedule(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'change the schedule')
        p, b = _writable_post(store, conn, pid), ctx.body()
        if b.get('clear') is True:
            # Take the date (and its must-go-out-by date) off the post: it is a post with no date, back in its stored
            # state. Works on a lapsed post too: this is how a "date passed" flag is cleared.
            s = effective_state(p)
            if s not in PRE_PUBLISH and not (s == 'expired' and p['data'].get('state') in PRE_PUBLISH):
                raise _err(409, 'bad_state', f'The date cannot be cleared now (it is {s})')
            source = src(b, agent)
            p = move(store, p, {}, by=by, agent=agent, source=source, event='soc_date_cleared',
                     diff={'from': p['data'].get('scheduled_at'), 'post_by_from': p['data'].get('post_by')},
                     clear=['scheduled_at', 'post_by'], conn=conn)
            return out(store, p, by, role, st, conn=conn)
        when = _dt(b.get('scheduled_at'))
        if when is None:
            raise _err(422, 'bad_datetime', 'scheduled_at must be an ISO date-time')
        s = effective_state(p)
        # A post whose must-go-out-by date passed is 'expired' only because of that date; its stored state is still
        # pre-publish, so a new date brings it back (post_by moves to the new time).
        lapsed = s == 'expired' and p['data'].get('state') in PRE_PUBLISH
        if s not in PRE_PUBLISH and not lapsed:
            raise _err(409, 'bad_state', f'The schedule cannot change now (it is {s})')
        pb = _dt(p['data'].get('post_by'))
        if lapsed and when <= _now():
            raise _err(422, 'date_in_past', 'Pick a day that has not passed yet')
        source = src(b, agent)
        patch = {'scheduled_at': _iso(when)}
        if pb and when > pb:
            if not lapsed:
                raise _err(422, 'after_post_by', 'That time is after the must-go-out-by time')
            patch['post_by'] = _iso(when)
        if isinstance(b.get('tz'), str) and b['tz'].strip():
            patch['tz'] = b['tz'].strip()[:64]
        note = b.get('note')
        if isinstance(note, str) and note.strip():
            store.create(COMMENT, {'post': p['id'], 'on_version': p['data']['current_version'], 'text': note[:4000],
                                   'kind': 'schedule_note'}, by=by, source=source, agent=agent, via_pack=True,
                         route=True, conn=conn)
        p = move(store, p, patch, by=by, agent=agent, source=source, event='soc_rescheduled',
                 diff={'from': p['data'].get('scheduled_at'), 'to': patch['scheduled_at'], 'tz': patch.get('tz'),
                       **({'note': note[:4000]} if isinstance(note, str) and note.strip() else {})}, conn=conn)
        return out(store, p, by, role, st, conn=conn)

    @route('/posts/<pid>/comment', ['POST'], 'comment', atomic=True)
    def comment(pid, *, conn):
        store, st, by, agent, role = who(conn)
        p, b = _writable_post(store, conn, pid), ctx.body()
        text = b.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise _err(422, 'text_required', 'Write the comment (up to 4000 characters)')
        reply_to = b.get('reply_to')
        if reply_to:
            r = store.get_on(conn, COMMENT, str(reply_to))
            if r['data'].get('post') != p['id']:
                raise _err(404, 'not_found', 'No such comment on this post')
        source = src(b, agent)
        c = store.create(COMMENT, {'post': p['id'], 'on_version': p['data']['current_version'], 'text': text,
                                   'kind': 'comment', **({'reply_to': reply_to} if reply_to else {})},
                         by=by, source=source, agent=agent, via_pack=True, route=True, conn=conn)
        store.note_activity(collection=POST, record_id=p['id'], type_='soc_comment_added', by=by, source=source,
                            conn=conn, diff={'comment': c['id'], 'text': text, 'version': p['data']['current_version']})
        return jsonify({'comment': dict(c['data'], id=c['id'], by=by, at=c['created_at'])}), 201

    @route('/posts/<pid>/withdraw', ['POST'], 'withdraw', atomic=True)
    def withdraw(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'withdraw a post')
        p, b = _writable_post(store, conn, pid), ctx.body()
        s = p['data'].get('state')
        if s not in PRE_PUBLISH:
            raise _err(409, 'bad_state', f'This post cannot be withdrawn now (it is {s})')
        p = move(store, p, {'state': 'withdrawn', 'withdrawn_from': s}, by=by, agent=agent, source=src(b, agent),
                 event='soc_withdrawn', diff={'from': s, 'reason': str(b.get('reason') or '')[:2000]},
                 clear=['approvals'] if p['data'].get('approvals') else None, conn=conn)
        return out(store, p, by, role, st, conn=conn)

    @route('/posts/<pid>/restore', ['POST'], 'restore', atomic=True)
    def restore(pid, *, conn):
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'put a post back')
        p, b = _writable_post(store, conn, pid), ctx.body()
        s = p['data'].get('state')
        if s not in ('withdrawn', 'rejected'):
            raise _err(409, 'bad_state', 'Only a withdrawn or turned-down post is put back')
        p = move(store, p, {'state': 'draft'}, by=by, agent=agent, source=src(b, agent), event='soc_restored',
                 diff={'from': s}, conn=conn)
        return out(store, p, by, role, st, conn=conn)

    @route('/posts/<pid>/reuse', ['POST'], 'reuse', atomic=True)
    def reuse(pid, *, conn):
        """Reuse / repost / remix: copy ANY post (whatever its state) into a NEW draft in this same business.
        Body must carry `version` (the version the person was looking at); a newer one is refused, nothing is copied.
        mode=reuse  -> a draft with the same words, pictures and platforms, no date.
        mode=repost -> the same, with a new future date (scheduled_at, tz) already on it.
        mode=remix  -> the same, plus an open request on the new draft asking the business's own agent to rework the words
                       (the agent answers through its inbox, exactly like a change request; nothing is generated here).
        The original is never touched. Everything is read from and written to this business's own store."""
        store, st, by, agent, role = who(conn)
        need(role, ('agent', 'team', 'owner', 'delegate'), 'reuse a post')
        src_post, b = _post(store, pid, conn=conn), ctx.body()
        same_version(src_post, b)          # the owner acts on the version they SAW: missing = 428, changed since = 409
        mode = b.get('mode') or 'reuse'
        if mode not in ('reuse', 'repost', 'remix'):
            raise _err(422, 'bad_mode', 'mode is reuse, repost or remix')
        when = None
        if mode == 'repost':
            when = _dt(b.get('scheduled_at'))
            if when is None:
                raise _err(422, 'bad_datetime', 'scheduled_at must be an ISO date-time')
            if when <= _now():
                raise _err(422, 'date_in_past', 'Pick a day that has not passed yet')
        notes = b.get('notes')
        if notes is not None and not isinstance(notes, str):
            raise _err(422, 'bad_notes', 'notes is text')
        source = src(b, agent)
        if mode == 'remix' and agent and not ((source or {}).get('words')):
            raise _err(422, 'words_required', 'A remix the agent files for someone carries their own words (source.words)')
        cur = _version(store, src_post, conn=conn)['data']
        v = {'n': 1, 'caption': cur.get('caption') or '', 'hashtags': cur.get('hashtags') or [],
             'link': cur.get('link') or '', 'utm': cur.get('utm'), 'media': with_ai_answers(src_post, cur.get('media')),
             'per_platform': cur.get('per_platform') or {}, 'platforms': cur.get('platforms') or
             src_post['data'].get('platforms') or list(st['platforms_enabled']),
             'made_how': 'agent' if agent else 'upload'}
        v['content_hash'] = content_hash(v)
        clean = {k: x for k, x in v.items() if x not in (None, '', [], {})}
        clean['n'] = 1
        store.registry.validate(VERSION, {**clean, 'post': '00000000-0000-0000-0000-000000000000'}, partial=False)
        title = str(src_post['data'].get('title') or 'Post').strip()
        pdata = {'title': ('Copy of ' + title if not title.startswith('Copy of ') else title)[:300], 'state': 'draft',
                 'current_version': 1, 'platforms': v['platforms'], 'reused_from': src_post['id']}
        for k in ('occasion', 'labels'):
            if src_post['data'].get(k) not in (None, '', []):
                pdata[k] = src_post['data'][k]
        if when:
            pdata['scheduled_at'] = _iso(when)
            if isinstance(b.get('tz'), str) and b['tz'].strip():
                pdata['tz'] = b['tz'].strip()[:64]
        post = store.create(POST, pdata, by=by, source=source, agent=agent, via_pack=True, route=True, conn=conn)
        ver = store.create(VERSION, {**clean, 'post': post['id']}, by=by, source=source, agent=agent, via_pack=True,
                           route=True, conn=conn)
        post = store.update(POST, post['id'], {'current_version_id': ver['id']}, expected_version=post['version'],
                            by=by, source=source, agent=agent, via_pack=True, route=True, conn=conn)
        store.note_activity(collection=POST, record_id=post['id'], type_='soc_created', by=by, source=source,
                            diff={'version': 1, 'content_hash': v['content_hash'], 'title': pdata['title'],
                                  'reused_from': src_post['id'], 'mode': mode}, conn=conn)
        extra = {}
        if mode == 'remix':
            ask = (notes or '').strip() or 'Rework this post into a fresh version in our voice. Keep the facts true.'
            post, req = file_request(store, st, post, by, agent, role,
                                     {'version': 1, 'notes': 'Remix of an earlier post. ' + ask, 'source': source},
                                     'change_text', 'soc_changes_requested', conn=conn)
            extra['request_id'] = req['id']
        return out(store, post, by, role, st, 201, reused_from=src_post['id'], mode=mode, conn=conn, **extra)

    @route('/posts/<pid>/release', ['POST'], 'release', atomic=True)
    def release(pid, *, conn):
        """The final click (after_approve = final_click): a PERSON sends an approved post on to the publisher."""
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team'), 'send a post to Postiz')
        p = _post(store, pid, conn=conn)
        if st['after_approve'] != 'final_click':
            raise _err(409, 'not_needed', 'This business sends approved posts on without a final click')
        v = approval_verdict(store, p, st, conn=conn)
        if effective_state(p) != 'approved' or v['verdict'] != 'OWNER-APPROVED':
            raise _err(409, 'not_owner_approved', 'Only a post the owner approved is sent on', reason=v['reason'])
        p = move(store, p, {'released_at': _iso(_now())}, by=by, agent=False, source=None, event='soc_released',
                 diff={'version': p['data']['current_version'], 'content_hash': v['content_hash']}, conn=conn)
        return out(store, p, by, role, st, conn=conn)

    # ── posting by hand, and taking a scheduled post out again ──
    @route('/due', ['GET'], 'due')
    def due():
        """What a person has to do about approved posts, and what goes out by itself.
        to_post: approved by the owner and not (all) out: `now` = its time has come, else later / no date. Each has the
                 exact words per platform and the pictures. coming: scheduled, goes out by itself (can be taken out)."""
        store, st, by, agent, role = who()
        to_post, coming, now = [], [], _now()
        for p in _all(store, POST):
            d, s = p['data'], effective_state(p)
            if s != 'approved' and s not in SENT_LIKE:
                continue
            plats = platform_status(p)
            when = _dt(d.get('scheduled_at'))
            hand = [x for x, i in plats.items() if i['status'] in HAND_OK]
            moving = [x for x, i in plats.items() if i['status'] in ('auto', 'unconfirmed', 'recalling')]
            if not hand and not moving:
                continue
            try:
                ver = _version(store, p)
            except SchemaError:
                continue                                    # an incomplete post is under Problems, not here
            pz = d.get('postiz') if isinstance(d.get('postiz'), dict) else {}
            base_card = {'id': p['id'], 'title': d.get('title'), 'version': d.get('current_version'),
                         'state': shown_state(p), 'scheduled_at': d.get('scheduled_at'), 'tz': d.get('tz'),
                         'media': _media_out(with_ai_answers(p, ver['data'].get('media'))),
                         'platforms': [{'platform': x, 'words': words_for(ver['data'], x) if x in hand else None,
                                        'status': i['status'], 'at': i.get('at'),
                                        'reason': plain_reason(i.get('why')) if i['status'] == 'failed' else None}
                                       for x, i in plats.items()]}
            if moving:
                ask = pz.get('recall') if isinstance(pz.get('recall'), dict) else None
                coming.append({**base_card, 'recall': {k: ask.get(k) for k in ('then', 'scheduled_at', 'at')} if ask
                               else None})
            if not hand or approval_verdict(store, p, st, version=ver,
                                            states=APPROVED_LIKE + ('failed', 'drift'))['verdict'] != 'OWNER-APPROVED':
                continue
            failed = any(plats[x]['status'] == 'failed' for x in hand)
            # approved, dated, still ahead, and this business schedules by itself: the publisher takes it
            if s == 'approved' and not d.get('by_hand') and goes_by_itself(st) and not st['pause_all'] \
                    and when and when > now:
                coming.append({**base_card, 'waiting': True, 'recall': None})
                continue
            to_post.append({**base_card, 'when': 'now' if failed or (when and when <= now) else
                            'later' if when else 'no_date', 'failed': failed})
        rank = {'now': 0, 'later': 1, 'no_date': 2}
        to_post.sort(key=lambda c: (rank[c['when']], c['scheduled_at'] or '9999'))
        coming.sort(key=lambda c: c['scheduled_at'] or '9999')
        return jsonify({'now': _iso(now), 'to_post': to_post, 'coming': coming, 'by_itself': goes_by_itself(st),
                        'counts': {**{k: sum(c['when'] == k for c in to_post) for k in rank}, 'coming': len(coming)},
                        'you': {'role': role}})

    @route('/posts/<pid>/posted', ['POST'], 'posted', atomic=True)
    def posted(pid, *, conn):
        """"I posted it": a person put this approved post on one platform by hand. {version, platform, undo?}.
        When every platform is out the post is published; undo puts it back."""
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'mark a post as posted')
        p, b = _writable_post(store, conn, pid), ctx.body()
        same_version(p, b)
        d, s, plat = p['data'], effective_state(p), b.get('platform')
        source = src(b, agent)
        if agent and not (source or {}).get('words'):
            raise _err(422, 'words_required', 'The agent marks a post for someone with their own words (source.words)')
        if plat not in (d.get('platforms') or []):
            raise _err(422, 'bad_platforms', 'This post is not for that platform', allowed=d.get('platforms') or [])
        marks = dict(d.get('by_hand') or {})
        if b.get('undo') is True:
            if plat not in marks:
                raise _err(409, 'nothing_to_undo', 'That platform is not marked as posted by hand')
            was = marks.pop(plat)
            to = was.get('from') or 'approved' if s == 'published' else s
            p = move(store, p, {'state': to, **({'by_hand': marks} if marks else {})}, by=by, agent=agent,
                     source=source, event='soc_posted_undone', conn=conn, clear=None if marks else ['by_hand'],
                     diff={'platform': plat, 'version': d['current_version'], 'from': s, 'to': to})
            return out(store, p, by, role, st, conn=conn)
        status = platform_status(p)[plat]['status']
        if status in ('posted', 'published'):
            raise _err(409, 'already_posted', 'This one is already marked as posted')
        if status not in HAND_OK:
            raise _err(409, 'goes_by_itself', 'This one goes out by itself. Take it out of the schedule first, or it '
                                              'is posted twice')
        v = approval_verdict(store, p, st, conn=conn, states=APPROVED_LIKE + ('failed', 'drift'))
        if v['verdict'] != 'OWNER-APPROVED':
            raise _err(409, 'not_owner_approved', 'Only a post the owner approved is posted', reason=v['reason'])
        marks[plat] = {'at': _iso(_now()), 'by': by, 'version': d['current_version'], 'from': s}
        left = [x for x, i in platform_status({'data': {**d, 'by_hand': marks}}).items()
                if i['status'] not in ('posted', 'published')]
        to = s if left else 'published'
        p = move(store, p, {'by_hand': marks, 'state': to}, by=by, agent=agent, source=source,
                 event='soc_posted_by_hand', conn=conn,
                 diff={'platform': plat, 'version': d['current_version'], 'content_hash': v['content_hash'],
                       'from': s, 'to': to, 'left': left})
        return out(store, p, by, role, st, left=left, conn=conn)

    @route('/posts/<pid>/unschedule', ['POST'], 'unschedule', atomic=True)
    def unschedule(pid, *, conn):
        """Ask to take a scheduled post out: {version, then: approved | withdrawn, scheduled_at?, tz?}. The host
        publisher does it and reads it back; until then the post says "Being taken out of the schedule"."""
        store, st, by, agent, role = who(conn)
        need(role, ('owner', 'delegate', 'team', 'agent'), 'take a post out of the schedule')
        p, b = _writable_post(store, conn, pid), ctx.body()
        same_version(p, b)
        pz = p['data'].get('postiz') if isinstance(p['data'].get('postiz'), dict) else {}
        if pz.get('mode') != 'scheduled' or p['data'].get('state') not in ('in_postiz', 'drift'):
            raise _err(409, 'not_scheduled', 'This post is not in the schedule')
        if any(i['status'] == 'published' for i in platform_status(p).values()):
            raise _err(409, 'already_posted', 'Part of this post is already out')
        then, when = b.get('then') or 'approved', None
        if then not in ('approved', 'withdrawn'):
            raise _err(422, 'bad_then', 'then is approved (keep it) or withdrawn (do not post it)')
        if b.get('scheduled_at') is not None:
            when = _dt(b['scheduled_at'])
            if when is None:
                raise _err(422, 'bad_datetime', 'scheduled_at must be an ISO date-time')
            if when <= _now():
                raise _err(422, 'date_in_past', 'Pick a day that has not passed yet')
        ask = {'then': then, 'at': _iso(_now()), 'by': by, **({'scheduled_at': _iso(when)} if when else {}),
               **({'tz': b['tz'].strip()[:64]} if when and isinstance(b.get('tz'), str) and b['tz'].strip() else {})}
        goes = _dt(p['data'].get('scheduled_at'))
        soon = bool(goes and goes - _now() < timedelta(minutes=SOON_MIN))
        p = move(store, p, {'postiz': {**pz, 'recall': ask}}, by=by, agent=agent, source=src(b, agent),
                 event='soc_recall_asked', diff={**ask, 'scheduled_for': p['data'].get('scheduled_at')}, conn=conn)
        says = ('Its time is only minutes away, so it may still go out. Look at the page.' if soon else
                'It is being taken out of the schedule. That takes a few minutes; this page says when it is out.')
        return out(store, p, by, role, st, may_be_too_late=soon, says=says, conn=conn)

    # ── repeating posts (series): one approved post, once per week / month / range, on a day the server picks ──
    def _d(raw):
        try:
            return date.fromisoformat(str(raw)) if raw else None
        except ValueError:
            return None

    def occurrences(store, s):
        return sorted(_all(store, POST, where={'series': s['id']}), key=lambda p: p['data'].get('series_n') or 0)

    # ONE WRITE TRANSACTION PER STEP. Every step that opens, fills, approves, withdraws or moves a repeat's post runs
    # inside store._tx() (BEGIN IMMEDIATE: this business's db write lock, held across every worker) and first re-reads
    # the series and its posts ON THAT CONNECTION. A turn's identity is (series, window): `series_window` on the post is
    # the window's first day. So a second tick, a pause or an edit that arrives meanwhile waits for the lock and then
    # sees the finished result (it adopts that post, or withdraws it); a failure anywhere rolls the WHOLE step back:
    # never a post without its version, an approval without its soc_approved event, or a pointer without its post.
    def _occurrences_on(store, conn, sid):
        rows = conn.execute("SELECT * FROM records WHERE collection = ? AND archived_at IS NULL "
                            "AND json_extract(data, '$.series') = ?", (POST, sid)).fetchall()
        return sorted((store._row_to_record(r) for r in rows), key=lambda p: p['data'].get('series_n') or 0)

    def _of_window(p, first, pb):
        """Is post p this window's turn? (A turn made before series_window existed is matched by its post_by.)"""
        w = p['data'].get('series_window')
        return w == first.isoformat() if w else p['data'].get('post_by') == pb

    def _occurrence_content(td):
        v = {k: td.get(k) for k in ('caption', 'hashtags', 'link', 'utm', 'media', 'per_platform', 'platforms')}
        v.update({'n': 1, 'made_how': 'upload'})
        v['content_hash'] = content_hash(v)
        return {k: x for k, x in v.items() if x not in (None, '', [], {})}

    def _ensure_version_on(store, conn, s, post, tmpl, new=False):
        """The post's current version, made from the repeat's words when it has none (a write an older engine lost):
        a turn is never left without the version every reader of the posts list needs. Returns (post, version)."""
        vid = post['data'].get('current_version_id')
        if vid:
            try:
                return post, store.get_on(conn, VERSION, vid)
            except SchemaError:
                pass
        clean = _occurrence_content(tmpl['data'])
        ver = store.create(VERSION, {**clean, 'post': post['id']}, by=SERIES_BY, agent=False, via_pack=True, route=True,
                           conn=conn)
        post = store.update(POST, post['id'], {'current_version_id': ver['id']}, expected_version=post['version'],
                            by=SERIES_BY, agent=False, via_pack=True, route=True, conn=conn)
        store.note_activity(collection=POST, record_id=post['id'], type_='soc_created', by=SERIES_BY, conn=conn,
                            diff={'version': 1, 'content_hash': clean['content_hash'], 'title': s['data']['title'],
                                  'series': s['id'], 'n': post['data'].get('series_n'),
                                  **({} if new else {'repaired': True})})
        return post, ver

    def _finish_on(store, conn, st, s, post, tmpl, new=False, approve=True):
        """Finish this window's post on the open transaction: its version, then the owner's one approval of the repeat
        applied together with its event, or not at all. Identical words only; anything changed goes through Approvals."""
        d = s['data']
        post, ver = _ensure_version_on(store, conn, s, post, tmpl, new=new)
        if post['data'].get('state') not in PRE_PUBLISH or effective_state(post) == 'expired':
            return post                                    # out, closed, withdrawn or past its day: nothing to finish
        appr = post['data'].get('approvals') or []
        # only the repeat itself has touched this turn so far? (any event by a person = it is theirs, never automatic)
        untouched = all(ev['by'] == SERIES_BY for ev in store.timeline_on(conn, POST, post['id']))
        if post['data'].get('state') == 'approved' and appr and all(a.get('via_series') == s['id'] for a in appr):
            if not untouched:
                return post                                # its soc_approved event is there: the verdict decides
            # marked approved by THIS repeat, but the event that makes an approval count never landed: back to
            # waiting, and applied again below (approval + event together, or not at all)
            post = store.update(POST, post['id'], {'state': 'awaiting_approval'}, clear=['approvals'],
                                expected_version=post['version'], by=SERIES_BY, agent=False, via_pack=True, route=True,
                                conn=conn)
        elif post['data'].get('state') != 'awaiting_approval' or appr or not untouched:
            return post                                    # a person moved it on, approved it or acted on it: theirs
        if not approve:
            return post                                    # the caller is sending it back for changes: no approval
        h, n = ver['data'].get('content_hash'), post['data'].get('current_version')
        same = (d.get('approved_hash') and d['approved_hash'] == h == tmpl['data'].get('content_hash')
                and ver['data'].get('n') == n)
        if same and d.get('approved_by') and st['approvers_rule'] != 'all' and d['approved_by'] in (approvers(st) | delegates(st)):
            role_ = d.get('approved_role') or 'owner'
            behalf = {'on_behalf_of': d['on_behalf_of']} if role_ == 'delegate' and d.get('on_behalf_of') else {}
            entry = {'by': d['approved_by'], 'at': _iso(_now()), 'version': n, 'role': role_, 'via_series': s['id'], **behalf}
            post = store.update(POST, post['id'], {'approvals': [entry], 'state': 'approved'},
                                expected_version=post['version'], by=SERIES_BY, agent=False, via_pack=True, route=True,
                                conn=conn)
            store.note_activity(collection=POST, record_id=post['id'], type_='soc_approved', by=d['approved_by'], conn=conn,
                                diff={'version': n, 'content_hash': h, 'role': role_, 'complete': True,
                                      'rule': st['approvers_rule'], 'self_approved': False, 'via_series': s['id'], **behalf})
        return post

    def _occurrence_on(store, conn, st, s, first, last, when, approve=True):
        """This window's ONE post, decided under the write lock: adopt the one already there (whichever worker or
        attempt made it), else make it at `when` (None = no day left: none is made); then finish it. -> post or None.
        approve=False: never apply the repeat's approval (the caller files a change on it in the same transaction)."""
        tmpl = store.get_on(conn, VERSION, s['data']['template_version'])
        pb = _post_by(s, last)
        occ = _occurrences_on(store, conn, s['id'])
        live = [o for o in occ if _of_window(o, first, pb) and o['data'].get('state') != 'withdrawn']
        if live:
            return _finish_on(store, conn, st, s, live[-1], tmpl, approve=approve)
        if when is None:
            return None
        d, td = s['data'], tmpl['data']
        pdata = {'title': d['title'], 'state': 'awaiting_approval', 'current_version': 1,
                 'platforms': td.get('platforms') or [], 'scheduled_at': _iso(when), 'tz': d.get('tz') or 'UTC',
                 'post_by': pb, 'series': s['id'], 'series_window': first.isoformat(), 'series_n': len(occ) + 1}
        try:                                            # late answers ride on the turn's own field, never its version
            late = store.get_on(conn, POST, d['source_post'])['data'].get('ai_answers') if d.get('source_post') else None
        except SchemaError:
            late = None
        if isinstance(late, dict) and late:
            pdata['ai_answers'] = late
        post = store.create(POST, pdata, by=SERIES_BY, agent=False, via_pack=True, route=True, conn=conn)
        return _finish_on(store, conn, st, s, post, tmpl, new=True, approve=approve)

    def _pointed_on(store, conn, s, first, last):
        """The series' pointed-at post, ONLY when it is this window's turn (a pointer left from an earlier window,
        before the tick rolled over, is never moved or remixed into this one). -> post or None."""
        d = s['data']
        if not d.get('next_post') or d.get('win_start') != first.isoformat():
            return None
        try:
            p = store.get_on(conn, POST, d['next_post'])
        except SchemaError:
            return None
        return p if _of_window(p, first, _post_by(s, last)) else None

    def _repair_on(store, conn, s):
        """Give every turn of this repeat its version (whatever state it or the repeat is in)."""
        tmpl = None
        for p in _occurrences_on(store, conn, s['id']):
            if p['data'].get('current_version_id') and conn.execute(
                    'SELECT 1 FROM records WHERE id = ? AND collection = ?',
                    (p['data']['current_version_id'], VERSION)).fetchone():
                continue
            tmpl = tmpl or store.get_on(conn, VERSION, s['data']['template_version'])
            _ensure_version_on(store, conn, s, p, tmpl)

    def _series_zone_today(s, now):
        z = ser.zone(s['data'].get('tz')) or timezone.utc
        return now.astimezone(z).date()

    def _pick(s, first, last, today, rng, now=None):
        d = s['data']
        return ser.pick_moment(d['cadence'], first, last, today, pick=d.get('pick') or 'random', day=d.get('day'),
                               time_from=d.get('time_from'), time_to=d.get('time_to'), tz=d.get('tz'), rng=rng,
                               ends_on=_d(d.get('ends_on')), now=now or _now())

    def _window_now(s, now):
        """The window a pick may land in: the one holding today, or the FIRST one when the repeat has not started yet.
        Never before the first day, never after the last."""
        d = s['data']
        today = _series_zone_today(s, now)
        starts = _d(d.get('starts_on')) or today
        anchor = max(today, starts)
        first, last = ser.window_for(d['cadence'], starts, d.get('window_days'), anchor)
        ends = _d(d.get('ends_on'))
        if ends and anchor > ends:
            raise _err(409, 'repeat_over', 'This repeat has reached its last day')
        return first, last, anchor, starts, ends

    def _post_by(s, last):
        z = ser.zone(s['data'].get('tz')) or timezone.utc
        return _iso(datetime.combine(last, datetime.max.time().replace(microsecond=0), tzinfo=z).astimezone(timezone.utc))

    def _point_on(store, conn, s, first, last, post, by=SERIES_BY, **extra):
        """The series points at this window and its post (same transaction as the post)."""
        return store.update(SERIES, s['id'], {'win_start': first.isoformat(), 'win_end': last.isoformat(),
                                              'skip_next': False, 'win_skipped': False, 'next_post': post['id'],
                                              'next_at': post['data'].get('scheduled_at'), **extra},
                            expected_version=s['version'], by=by, agent=False, via_pack=True, route=True, conn=conn)

    def _open(store, st, sid, now, rng):
        """Open the window that holds today, once: pick its day NOW (server side), make or adopt its post, point at it,
        all in ONE transaction. A paused or ended repeat only gets its turns repaired. -> (series, opened by this call)."""
        with store._tx() as conn:
            s = store.get_on(conn, SERIES, sid)            # fresh, under the write lock: never a stale snapshot
            d = s['data']
            _repair_on(store, conn, s)
            if d.get('state') != 'active':
                return s, False
            today = _series_zone_today(s, now)
            starts = _d(d.get('starts_on')) or today
            ends = _d(d.get('ends_on'))
            if ends and today > ends:
                _withdraw_on(store, conn, s, 'the repeat reached its last day')
                s = store.update(SERIES, s['id'], {'state': 'ended'}, expected_version=s['version'], by=SERIES_BY,
                                 via_pack=True, route=True, clear=['win_start', 'win_end', 'next_at', 'next_post'],
                                 conn=conn)
                return s, False
            if today < starts:
                return s, False
            first, last = ser.window_for(d['cadence'], starts, d.get('window_days'), today)
            if d.get('win_start') == first.isoformat() and (d.get('next_post') or d.get('win_skipped')):
                if d.get('next_post'):                     # held: finish its post if an older attempt left it short
                    try:
                        p = store.get_on(conn, POST, d['next_post'])
                    except SchemaError:
                        p = None
                    if p is not None:
                        _finish_on(store, conn, st, s, p, store.get_on(conn, VERSION, d['template_version']))
                return s, False
            when = None if d.get('skip_next') else _pick(s, first, last, today, rng, now)
            post = None if d.get('skip_next') else _occurrence_on(store, conn, st, s, first, last, when)
            if post is None:                               # skipped, or no day left in it: the window is passed over
                s = store.update(SERIES, s['id'], {'win_start': first.isoformat(), 'win_end': last.isoformat(),
                                                   'skip_next': False, 'win_skipped': True},
                                 expected_version=s['version'], by=SERIES_BY, via_pack=True, route=True,
                                 clear=['next_at', 'next_post'], conn=conn)
                return s, True
            return _point_on(store, conn, s, first, last, post), True

    def open_window(store, st, s, now, rng):
        return _open(store, st, s['id'], now, rng)[0]

    def series_tick(store, st, now=None, rng=None):
        """Open every due window. Safe to repeat, from any number of workers at once. Called ONLY by the deliberate
        POST /series/tick (reads never write). Returns (windows opened, [errors]); one series failing never stops the
        others, and a failed one has written nothing (it is retried whole on the next tick)."""
        n, errors = 0, []
        for s in list(_all(store, SERIES)):
            try:
                n += _open(store, st, s['id'], now or _now(), rng or SERIES_RNG)[1]
            except Exception as exc:
                log.exception('series tick failed for %s', s['id'])
                errors.append({'series': s['id'], 'error': getattr(exc, 'message', None) or 'could not open this window; it is retried on the next tick'})
        return n, errors

    def series_card(store, s):
        d, occ = s['data'], occurrences(store, s)
        posted = [o for o in occ if effective_state(o) == 'published']
        streak = 0
        for o in reversed(posted):
            if _version(store, o)['data'].get('content_hash') != d.get('approved_hash'):
                break
            streak += 1
        warn = (f'This repeat has gone out {streak} times in a row with the same words. Remix the next one, or pause it.'
                if d.get('approved_hash') and streak >= REPEAT_WARN_AFTER else None)
        tv = store.get(VERSION, d['template_version'])['data']
        nxt = None
        if d.get('next_post'):
            try:
                np_ = store.get(POST, d['next_post'])
                nxt = {'post': np_['id'], 'state': effective_state(np_), 'scheduled_at': np_['data'].get('scheduled_at')}
            except SchemaError:
                nxt = None
        sv, cur_sv, source = tv.get('n'), None, None   # the version the card SHOWS (what the repeat was made from)
        try:                                            # ... and whether the source post has moved on since
            if d.get('source_post'):
                source = store.get(POST, d['source_post'])
                cur_sv = source['data'].get('current_version')
        except SchemaError:
            pass
        return {'id': s['id'], 'record_version': s['version'], 'source_version': sv, 'source_current': cur_sv,
                'source_changed': bool(sv and cur_sv and sv != cur_sv), 'title': d.get('title'), 'state': d.get('state'),
                'cadence': d.get('cadence'), 'window_days': d.get('window_days'), 'pick': d.get('pick') or 'random',
                'day': d.get('day'), 'time_from': d.get('time_from'), 'time_to': d.get('time_to'), 'tz': d.get('tz'),
                'starts_on': d.get('starts_on'), 'ends_on': d.get('ends_on'), 'approved': bool(d.get('approved_hash')),
                'approved_by': d.get('approved_by'), 'window': {'start': d.get('win_start'), 'end': d.get('win_end')},
                'next_at': d.get('next_at') if d.get('state') == 'active' else None, 'next': nxt,
                'skip_next': bool(d.get('skip_next')), 'rerolls': d.get('rerolls') or 0,
                'last_posted': [{'post': o['id'], 'at': o['data'].get('scheduled_at')} for o in posted[-3:]][::-1],
                'posted_count': len(posted), 'turns': len(occ), 'same_in_a_row': streak, 'warning': warn,
                'platforms': tv.get('platforms') or [], 'source_post': d.get('source_post'),
                'caption': (tv.get('caption') or '')[:400], 'created_by': s.get('created_by'),
                'preview': {'caption': tv.get('caption') or '', 'hashtags': tv.get('hashtags') or [], 'link': tv.get('link'),
                            'per_platform': tv.get('per_platform') or {}, 'media': _media_out(with_ai_answers(source, tv.get('media'))),
                            'platforms': tv.get('platforms') or [], 'content_hash': tv.get('content_hash'),
                            'template_version': d.get('template_version')}}

    def _series_fields(b, cur=None):
        """Validated cadence settings from a request body (partial for an update); plain-words 422s."""
        out = {}
        c = dict(cur or {})
        for k in ('cadence', 'pick', 'time_from', 'time_to', 'tz', 'starts_on', 'ends_on', 'window_days', 'day'):
            if k in b:
                out[k] = b[k]
        c.update(out)
        if 'cadence' in c or not cur:
            msg = ser.clamp_check(c.get('cadence'), c.get('window_days'))
            if msg:
                raise _err(422, 'bad_cadence', msg)
        if c.get('pick', 'random') not in ser.PICKS:
            raise _err(422, 'bad_pick', 'pick is random or fixed')
        if c.get('pick') == 'fixed':
            msg = ser.day_check(c.get('cadence'), c.get('window_days'), c.get('day'))
            if msg:
                raise _err(422, 'bad_day', msg)
        elif c.get('day') is not None and (not isinstance(c['day'], int) or isinstance(c['day'], bool)):
            raise _err(422, 'bad_day', 'the day is a whole number')
        for k in ('time_from', 'time_to'):
            if c.get(k) and ser.parse_hhmm(c[k]) is None:
                raise _err(422, 'bad_time', f'{k} is a time like 09:30')
        if c.get('tz') and ser.zone(c['tz']) is None:
            raise _err(422, 'bad_tz', 'That time zone is not known')
        for k in ('starts_on', 'ends_on'):
            if c.get(k) and _d(c[k]) is None:
                raise _err(422, 'bad_date', f'{k} is a day like 2027-01-31')
        if c.get('starts_on') and c.get('ends_on') and _d(c['ends_on']) < _d(c['starts_on']):
            raise _err(422, 'ends_before_start', 'The last day is before the first day')
        for k in list(out):
            if out[k] in (None, ''):
                del out[k]
        return out, {k for k in ('ends_on', 'time_to', 'day', 'window_days') if k in b and b[k] in (None, '')}

    def _series_for(store, sid):
        return store.get(SERIES, sid)

    def _series_out(store, s, status=200, **extra):
        return jsonify({**series_card(store, s), **extra}), status

    def _withdraw_on(store, conn, s, why, after=None):
        """Take EVERY not-yet-posted turn of this repeat out of the queue (kept, never deleted), on the caller's open
        transaction: on pause, turn off, expiry, an edit, or (with `after`, a date) only those planned for a day later
        than that date. Each turn keeps (or first gets back) its version, so the posts list always reads."""
        _repair_on(store, conn, s)
        z = ser.zone(s['data'].get('tz')) or timezone.utc
        for p in _occurrences_on(store, conn, s['id']):
            if p['data'].get('state') not in PRE_PUBLISH:
                continue
            when = _dt(p['data'].get('scheduled_at'))
            if after is not None and (not when or when.astimezone(z).date() <= after):
                continue
            move(store, p, {'state': 'withdrawn', 'withdrawn_from': p['data']['state']}, by=SERIES_BY, agent=False,
                 source=None, event='soc_withdrawn', diff={'from': p['data']['state'], 'reason': why},
                 clear=['approvals'] if p['data'].get('approvals') else None, conn=conn)

    _WINDOW_FIELDS = ['win_start', 'win_end', 'next_at', 'next_post']

    @route('/series', ['GET'], 'series_list')
    def series_list():
        store, st, by, agent, role = who()
        sort = request.args.get('sort') or 'next'
        if sort not in ('next', 'status', 'platform'):
            raise _err(400, 'bad_sort', 'sort is next, status or platform')
        cards = [series_card(store, s) for s in _all(store, SERIES)]
        counts = {k: sum(c['state'] == k for c in cards) for k in ('active', 'paused', 'ended')}
        counts['too_repetitive'] = sum(bool(c['warning']) for c in cards)
        if request.args.get('state'):
            cards = [c for c in cards if c['state'] == request.args['state']]
        if request.args.get('platform'):
            cards = [c for c in cards if request.args['platform'] in c['platforms']]
        order = {'active': 0, 'paused': 1, 'ended': 2}
        nxt = lambda c: (c['next_at'] is None, c['next_at'] or '')
        key = {'next': lambda c: (order[c['state']] == 2, nxt(c)),
               'status': lambda c: (order[c['state']], nxt(c)),
               'platform': lambda c: ((c['platforms'] or ['~'])[0], nxt(c))}[sort]
        cards.sort(key=key)
        return jsonify({'series': cards, 'counts': counts, 'sort': sort, 'you': {'role': role, 'by': by}})

    @route('/series/tick', ['POST'], 'series_tick')
    def series_tick_route():
        store, st, by, agent, role = who()
        opened, errors = series_tick(store, st)
        return jsonify({'opened': opened, 'errors': errors, 'partial': bool(errors)})

    @route('/series/<sid>', ['GET'], 'series_get')
    def series_get(sid):
        store, st, by, agent, role = who()
        return _series_out(store, _series_for(store, sid))

    @route('/series', ['POST'], 'series_create')
    def series_create():
        store, st, by, agent, role = who()
        need(role, ('owner', 'delegate', 'team'), 'make a post repeat')
        b = ctx.body()
        src_post = _post(store, str(b.get('post_id') or ''))
        same_version(src_post, b)                         # the repeat copies the version the person was looking at
        fields, _ = _series_fields(b)
        tz = fields.get('tz') or 'UTC'
        today = _now().astimezone(ser.zone(tz) or timezone.utc).date()
        ver = _version(store, src_post)
        if b.get('approve') is True:                      # refuse BEFORE anything is written: no stray active series
            need(role, ('owner', 'delegate'), 'approve a repeat')
            if not may_self_approve(st, by):
                raise _err(403, 'approver_is_creator', 'The person who set up a repeat does not approve it')
            if b.get('content_hash') != ver['data'].get('content_hash'):
                raise _err(428, 'hash_required', 'Approve exactly what you saw: send its content_hash')
        data = {'title': str(b.get('title') or src_post['data'].get('title') or 'Repeating post')[:300],
                'state': 'active', 'cadence': fields['cadence'], 'pick': fields.get('pick', 'random'), 'tz': tz,
                'time_from': fields.get('time_from', '09:00'), 'time_to': fields.get('time_to', fields.get('time_from', '09:00')),
                'starts_on': fields.get('starts_on') or today.isoformat(), 'source_post': src_post['id'],
                'template_version': ver['id']}
        for k in ('window_days', 'day', 'ends_on'):
            if k in fields:
                data[k] = fields[k]
        if data['cadence'] == 'range' and 'window_days' not in data:
            raise _err(422, 'bad_cadence', 'a range needs its number of days (window_days)')
        with store._tx() as conn:                         # the repeat, its event and its approval: together or none
            s = store.create(SERIES, data, by=by, agent=False, via_pack=True, route=True, conn=conn)
            store.note_activity(collection=SERIES, record_id=s['id'], type_='soc_series_created', by=by, conn=conn,
                                diff={'cadence': data['cadence'], 'from_post': src_post['id']})
            if b.get('approve') is True:
                s = do_series_approve(store, st, s, by, role, b, conn=conn)
        return _series_out(store, s, 201)

    def do_series_approve(store, st, s, by, role, b, conn=None):
        """The owner's one approval of the repeat. Recorded together with its soc_series_approved event, or not at all."""
        need(role, ('owner', 'delegate'), 'approve a repeat')
        if by == s.get('created_by') and not may_self_approve(st, by):
            raise _err(403, 'approver_is_creator', 'The person who set up a repeat does not approve it')
        h = store.get(VERSION, s['data']['template_version'])['data'].get('content_hash')
        if b.get('content_hash') is None:
            raise _err(428, 'hash_required', 'Approve exactly what you saw: send its content_hash')
        if b['content_hash'] != h:
            raise _err(409, 'stale_content', 'This repeat is not what you were shown. Reload to see it.')
        owners = sorted(approvers(st))
        patch = {'approved_hash': h, 'approved_by': by, 'approved_at': _iso(_now()), 'approved_role': role}
        if role == 'delegate':
            patch['on_behalf_of'] = owners
        with (store._tx() if conn is None else nullcontext(conn)) as conn:
            s = store.update(SERIES, s['id'], patch, expected_version=s['version'], by=by, agent=False, via_pack=True,
                             route=True, conn=conn)
            store.note_activity(collection=SERIES, record_id=s['id'], type_='soc_series_approved', by=by, conn=conn,
                                diff={'content_hash': h, 'role': role, **({'on_behalf_of': owners} if role == 'delegate' else {})})
        return s

    @route('/series/<sid>/approve', ['POST'], 'series_approve')
    def series_approve(sid):
        store, st, by, agent, role = who()
        s = do_series_approve(store, st, _series_for(store, sid), by, role, ctx.body())
        return _series_out(store, s)

    @route('/series/<sid>/update', ['POST'], 'series_update')
    def series_update(sid):
        store, st, by, agent, role = who()
        need(role, ('owner', 'delegate', 'team'), 'change a repeat')
        b = ctx.body()
        reopen = False
        with store._tx() as conn:                         # the change, its event and the withdrawals: together or none
            s = store.get_on(conn, SERIES, _series_for(store, sid)['id'])
            fields, clears = _series_fields(b, s['data'])
            if not fields and not clears:
                raise _err(422, 'nothing_to_change', 'Send the cadence, window, day, times, time zone or last day')
            new = {**fields}
            if 'title' in b and isinstance(b['title'], str) and b['title'].strip():
                new['title'] = b['title'].strip()[:300]
            s = store.update(SERIES, s['id'], new, expected_version=s['version'], by=by, agent=False, via_pack=True,
                             route=True, clear=sorted(clears) or None, conn=conn)
            store.note_activity(collection=SERIES, record_id=s['id'], type_='soc_series_changed', by=by, conn=conn,
                                diff={'changed': sorted(set(new) | clears)})
            if any(k in b for k in ('cadence', 'window_days', 'pick', 'day', 'time_from', 'time_to', 'tz', 'starts_on')) \
                    and s['data'].get('state') == 'active':
                _withdraw_on(store, conn, s, 'the repeat was changed')
                s = store.update(SERIES, s['id'], {}, expected_version=s['version'], by=SERIES_BY, via_pack=True,
                                 route=True, clear=_WINDOW_FIELDS, conn=conn)
                reopen = True                              # forget the window: it is opened again under the new rules
            elif 'ends_on' in b and s['data'].get('ends_on'):
                # a shorter run: nothing planned for after the new last day stays queued (or approved)
                _withdraw_on(store, conn, s, 'after the repeat\'s new last day', after=_d(s['data']['ends_on']))
                np_ = s['data'].get('next_post')
                if np_ and store.get_on(conn, POST, np_)['data'].get('state') == 'withdrawn':
                    s = store.update(SERIES, s['id'], {}, expected_version=s['version'], by=by, agent=False, via_pack=True,
                                     route=True, clear=['next_at', 'next_post'], conn=conn)
        if reopen:
            s = open_window(store, st, s, _now(), SERIES_RNG)
        return _series_out(store, s)

    def set_state(store, st, s, to, by):
        if to not in ('active', 'paused', 'ended'):
            raise _err(422, 'bad_state', 'state is active, paused or ended')
        # ONE transaction, read fresh under the write lock: a tick that is opening this repeat's window right now
        # finishes first and its post is then withdrawn here; one that comes after sees the new state and opens nothing.
        with store._tx() as conn:
            s = store.get_on(conn, SERIES, s['id'])
            cur = s['data'].get('state')
            if cur != to:
                s = store.update(SERIES, s['id'], {'state': to}, expected_version=s['version'], by=by, agent=False,
                                 via_pack=True, route=True, conn=conn)
                store.note_activity(collection=SERIES, record_id=s['id'], type_='soc_series_state', by=by, conn=conn,
                                    diff={'from': cur, 'to': to})
            if to != 'active':
                # reconcile EVERY time, even when the state already matches: a retry finishes whatever is left
                _withdraw_on(store, conn, s, 'the repeat was ' + ('paused' if to == 'paused' else 'turned off'))
                if any(s['data'].get(k) for k in _WINDOW_FIELDS):
                    s = store.update(SERIES, s['id'], {}, expected_version=s['version'], by=by, agent=False,
                                     via_pack=True, route=True, clear=_WINDOW_FIELDS, conn=conn)
        if to == 'active' and cur != to:
            s = open_window(store, st, s, _now(), SERIES_RNG)
        return s

    @route('/series/<sid>/state', ['POST'], 'series_state')
    def series_state(sid):
        store, st, by, agent, role = who()
        need(role, ('owner', 'delegate', 'team'), 'pause or turn off a repeat')
        s = set_state(store, st, _series_for(store, sid), ctx.body().get('state'), by)
        return _series_out(store, s)

    @route('/series/bulk', ['POST'], 'series_bulk')
    def series_bulk():
        store, st, by, agent, role = who()
        need(role, ('owner', 'delegate', 'team'), 'pause or turn off repeats')
        b = ctx.body()
        ids, action = b.get('ids'), b.get('action')
        if not isinstance(ids, list) or not ids or len(ids) > 50 or not all(isinstance(i, str) for i in ids):
            raise _err(422, 'bad_items', 'ids is a list of series ids (up to 50)')
        to = {'pause': 'paused', 'resume': 'active', 'off': 'ended'}.get(action)
        if not to:
            raise _err(422, 'bad_action', 'action is pause, resume or off')
        results = []
        for i in ids:
            try:
                s = set_state(store, st, _series_for(store, i), to, by)
                results.append({'id': i, 'ok': True, 'state': s['data']['state']})
            except SchemaError as exc:
                results.append({'id': i, 'ok': False, 'code': exc.code, 'error': exc.message})
        return jsonify({'results': results, 'changed': sum(r['ok'] for r in results)})

    @route('/series/<sid>/skip-next', ['POST'], 'series_skip')
    def series_skip(sid):
        store, st, by, agent, role = who()
        need(role, ('owner', 'delegate', 'team'), 'skip a repeat')
        sid = _series_for(store, sid)['id']
        with store._tx() as conn:
            s = store.get_on(conn, SERIES, sid)
            if s['data'].get('state') != 'active':
                raise _err(409, 'bad_state', 'Only a running repeat can skip its next post')
            _withdraw_on(store, conn, s, 'skipped')
            s = store.update(SERIES, s['id'], {'skip_next': True}, expected_version=s['version'], by=by, agent=False,
                             via_pack=True, route=True, clear=['next_at', 'next_post'], conn=conn)
            store.note_activity(collection=SERIES, record_id=s['id'], type_='soc_series_skipped', by=by, conn=conn,
                                diff={'window': s['data'].get('win_start')})
        return _series_out(store, s)

    @route('/series/<sid>/reroll', ['POST'], 'series_reroll')
    def series_reroll(sid):
        """Switch up the dates: pick a new random day inside this window (or a day by hand) for the queued post."""
        store, st, by, agent, role = who()
        need(role, ('owner', 'delegate', 'team'), 'change a repeat\'s date')
        sid, b = _series_for(store, sid)['id'], ctx.body()
        with store._tx() as conn:                         # the post's new day and the series pointer: together or none
            s = store.get_on(conn, SERIES, sid)
            d = s['data']
            if d.get('state') != 'active':
                raise _err(409, 'bad_state', 'Only a running repeat has a next date')
            now = _now()
            first, last, today, starts, _ends = _window_now(s, now)
            if b.get('scheduled_at') is not None:
                when = _dt(b['scheduled_at'])
                if when is None:
                    raise _err(422, 'bad_datetime', 'scheduled_at must be an ISO date-time')
                if when <= now:
                    raise _err(422, 'date_in_past', 'Pick a day that has not passed yet')
                ends = _d(d.get('ends_on'))
                z = ser.zone(d.get('tz')) or timezone.utc
                if ends and when.astimezone(z).date() > ends:
                    raise _err(422, 'after_end', 'That day is after the last day of the repeat')
                if when.astimezone(z).date() < starts:
                    raise _err(422, 'before_start', f'This repeat starts on {starts.isoformat()}. Pick a day on or after it')
                if not first <= when.astimezone(z).date() <= last:     # one post per window: a hand-picked day stays inside it
                    raise _err(422, 'outside_window', f'Pick a day between {first.isoformat()} and {last.isoformat()}, this repeat\'s current window')
            else:
                when = _pick(s, first, last, today, SERIES_RNG, now)
                if when is None:
                    raise _err(409, 'no_day_left', 'There is no day left in this window')
            # this window's ONE post: the pointed one if it IS this window's, else the one already there, else new
            p = _pointed_on(store, conn, s, first, last) or _occurrence_on(store, conn, st, s, first, last, when)
            if p['data'].get('state') not in PRE_PUBLISH:
                raise _err(409, 'already_out', 'This window\'s post is already out')
            post = p
            if p['data'].get('scheduled_at') != _iso(when) or p['data'].get('post_by') != _post_by(s, last):
                post = move(store, p, {'scheduled_at': _iso(when), 'post_by': _post_by(s, last)}, by=by, agent=False,
                            source=None, event='soc_rescheduled', conn=conn,
                            diff={'from': p['data'].get('scheduled_at'), 'to': _iso(when), 'via': 'series_reroll'})
            s = _point_on(store, conn, s, first, last, post, by=by, next_at=_iso(when),
                          rerolls=(d.get('rerolls') or 0) + 1)
            store.note_activity(collection=SERIES, record_id=s['id'], type_='soc_series_rerolled', by=by, conn=conn,
                                diff={'to': _iso(when), 'by_hand': b.get('scheduled_at') is not None})
        return _series_out(store, s)

    @route('/series/<sid>/remix-next', ['POST'], 'series_remix')
    def series_remix(sid):
        """Ask the business's own agent to rework the NEXT post of this repeat; the reworked version goes back through
        Approvals (the repeat's approval covers identical words only)."""
        store, st, by, agent, role = who()
        need(role, ('owner', 'delegate', 'team'), 'remix a repeat')
        sid, b = _series_for(store, sid)['id'], ctx.body()
        ask = (b.get('notes') or '').strip() if isinstance(b.get('notes'), str) else ''
        ask = ask or 'This repeating post has gone out with the same words. Rework it into a fresh version in our voice. Keep the facts true.'
        # ONE transaction: this window's post (the pointed one if it is this window's, else adopted or made WITHOUT the
        # repeat's approval), the series pointer, the change request and the move: together or none of them
        with store._tx() as conn:
            s = store.get_on(conn, SERIES, sid)
            d = s['data']
            if d.get('state') != 'active':
                raise _err(409, 'bad_state', 'Only a running repeat can be remixed')
            now = _now()
            first, last, today, _st, _en = _window_now(s, now)
            post = _pointed_on(store, conn, s, first, last)
            if post is None:
                post = _occurrence_on(store, conn, st, s, first, last, _pick(s, first, last, today, SERIES_RNG, now),
                                      approve=False)
                if post is None:
                    raise _err(409, 'no_day_left', 'There is no day left in this window')
                s = _point_on(store, conn, s, first, last, post, by=by)
            post, req = file_request(store, st, post, by, False, role,
                                     {'version': post['data']['current_version'], 'notes': 'Remix of a repeating post. ' + ask},
                                     'change_text', 'soc_changes_requested', conn=conn)
        return _series_out(store, s, request_id=req['id'], post=post['id'])

    # ── the agent's inbox, calendar, integrations ──
    @route('/responses', ['GET'], 'responses')
    def responses():
        store, st, by, agent, role = who()
        try:
            since = int(request.args.get('since') or 0)
        except ValueError:
            raise _err(400, 'bad_query', 'since is an activity id (a number)')
        ev = store.events(since=since, limit=1000)
        owners = owner_logins()[0]
        items = []
        for e in ev['events']:
            if not (e['type'] or '').startswith('soc_') or e['collection'] != POST or e['by'] == by:
                continue
            d = e.get('diff') or {}
            items.append({'id': e['id'], 'at': e['at'], 'type': e['type'], 'post': e['record_id'],
                          'by': e['by'], 'by_role': 'agent' if (e['by'] or '').startswith('agent:') else
                          ('owner' if e['by'] in owners else 'team'), 'channel': e.get('channel'),
                          **{k: d[k] for k in ('version', 'kind', 'notes', 'text', 'words', 'reason', 'request',
                                               'comment', 'from', 'to', 'note') if k in d}})
        return jsonify({'responses': items, 'last_id': ev['last_id']})

    @route('/calendar', ['GET'], 'calendar')
    def calendar():
        store, st, by, agent, role = who()
        try:
            f = date.fromisoformat(request.args.get('from') or _now().date().isoformat())
            t = date.fromisoformat(request.args.get('to') or (f + timedelta(days=31)).isoformat())
        except ValueError:
            raise _err(400, 'bad_query', 'from and to are dates (YYYY-MM-DD)')
        if t < f or (t - f).days > 400:
            raise _err(400, 'bad_query', 'to is after from, at most 400 days apart')
        days, own, recalled = {}, {}, set()
        for p in _all(store, POST):
            pz = p['data'].get('postiz') if isinstance(p['data'].get('postiz'), dict) else {}
            own.update({i: p['id'] for i in postiz_ids_of(pz)})
            recalled.update(i for i in pz.get('recalled_ids') or [] if isinstance(i, str))
            when = _dt(p['data'].get('scheduled_at'))
            s = shown_state(p)
            if not when or not f <= when.date() <= t or (s in ('withdrawn', 'rejected')
                                                          and request.args.get('all') != '1'):
                continue
            days.setdefault(when.date().isoformat(), []).append(
                {'id': p['id'], 'title': p['data'].get('title'), 'state': s, 'scheduled_at': p['data']['scheduled_at'],
                 'tz': p['data'].get('tz'), 'platforms': p['data'].get('platforms') or [],
                 'view': view_of(p, by, role, st)})
        return jsonify({'from': f.isoformat(), 'to': t.isoformat(), 'days': days,
                        'postiz_items': _postiz_items(store, f, t, own, recalled - set(own))})

    @route('/integrations', ['GET'], 'integrations')
    def integrations():
        store, st, by, agent, role = who()
        map_path = current_app.config.get('POSTIZ_OWNER_MAP') or os.getenv('POSTIZ_OWNER_MAP') or None
        channel_id = (request.args.get('channel_id') or '').strip() or None
        body = _read_social_integrations(store.tenant, st, map_path=map_path, channel_id=channel_id, store=store)
        want = (request.args.get('platform') or '').strip().lower()
        if want:
            # Platform filter (e.g. ?platform=facebook). The channels slice may only say 'social';
            # the host-read calendar slice knows the real provider per channel.
            known = {}
            cs, cp, _e = load_social_calendar_slice(store.db_dir, store.tenant)
            if cs == 'ok':
                known = channel_platform_index(cp)

            def plat(c):
                p = str(c.get('platform') or '').lower()
                return known.get(c.get('id')) if p in ('', 'social') and known.get(c.get('id')) else p
            chans = [{**c, 'platform': plat(c)} for c in body.get('channels') or []]
            chans = [c for c in chans if c['platform'] == want]
            body = {**body, 'channels': chans, 'accounts': chans, 'platform': want,
                    'connected': bool(chans) and body.get('connected', False),
                    'state': body.get('state') if chans else 'not_connected',
                    'status': body.get('status') if chans else 'not_connected'}
            if not chans:
                body['says'] = f'No {want} account linked yet.'
        body = {**body, 'connect': connect_block(store.db_dir, store.tenant)}
        return jsonify(body)

    @route('/integrations/connect/<platform>', ['GET'], 'integrations_connect')
    def integrations_connect(platform):
        """Open this business's own "connect your page" link (minted host-side for ITS Postiz workspace only).

        A person is sent straight to the platform login (302). The agent key gets the link as JSON so it can text it
        to the owner. The link works once and for about an hour; the host re-mints it every 15 minutes."""
        store, st, by, agent, role = who()
        plat = (platform or '').strip().lower()
        if not re.fullmatch(r'[a-z]{2,20}', plat):
            raise _err(404, 'not_found', 'Unknown platform')
        url, why = fresh_link(store.db_dir, store.tenant, plat)
        if not url:
            says = {'not_provisioned': 'Connecting a page from here is not set up for this business yet.',
                    'expired': 'The connect link is being refreshed. Try again in a few minutes.',
                    'unknown_platform': f'{plat} cannot be connected from here yet.'}.get(
                why, 'Connect links could not be read right now.')
            raise _err(409 if why in ('not_provisioned', 'expired') else 404, 'connect_' + why, says)
        if agent or request.args.get('format') == 'json':
            return jsonify({'platform': plat, 'url': url, 'single_use': True})
        from flask import redirect
        resp = redirect(url, code=302)
        resp.headers['Cache-Control'] = 'no-store'
        resp.headers['Referrer-Policy'] = 'no-referrer'
        return resp

    # ── settings ──
    @route('/settings', ['GET'], 'settings_get')
    def settings_get(*, conn=None):
        store, st, by, agent, role = who(conn)
        owners, how = owner_logins()
        return jsonify({**{k: st[k] for k in SETTINGS_DEFAULT}, 'allowed_platforms': st['allowed_platforms'],
                        'record_version': st['_version'],
                        'delegation_switch': delegation_switch(), 'owner_source': how,
                        'draft_push': bool(st.get('_draft_push')), 'schedule_push': bool(st.get('_schedule_push')),
                        'approver_count': len([o for o in approvers(st) if o != 'local:owner']),
                        'you': {'role': role}})

    @route('/settings', ['PUT'], 'settings_put', atomic=True)
    def settings_put(*, conn):
        store, st, by, agent, role = who(conn)
        if agent:
            raise _err(403, 'agent_not_allowed', 'Only the owner changes these settings; the agent key cannot')
        if by not in owner_logins()[0] and not _is_admin():
            raise _err(403, 'owner_only', 'Only the business owner changes these settings')
        b = ctx.body()
        patch = {k: b[k] for k in SETTINGS_DEFAULT if k in b}
        if not patch:
            raise _err(422, 'nothing_to_change', 'Send at least one setting')
        if any(k in patch for k in ADMIN_ONLY_SETTINGS) and not _is_admin():
            raise _err(403, 'admin_only', 'Only the platform admin changes who may approve their own posts')
        if 'owner_may_approve_own' in patch and not isinstance(patch['owner_may_approve_own'], bool):
            raise _err(422, 'bad_setting', 'owner_may_approve_own is true or false')
        if 'overview_simple' in patch and not isinstance(patch['overview_simple'], bool):
            raise _err(422, 'bad_setting', 'overview_simple is true or false')
        if patch.get('publisher_mode') == 'live' and not st['_schedule_push']:
            raise _err(409, 'live_not_available', 'Posts going out by themselves is not switched on for this business')
        if {**st, **patch}['publisher_mode'] == 'live' and {**st, **patch}['after_approve'] == 'postiz_draft':
            raise _err(422, 'settings_conflict', 'Going out by itself needs after_approve postiz_schedule or final_click')
        if patch.get('approval_authority') == 'owner_or_delegate' and not delegation_switch():
            raise _err(409, 'delegation_not_allowed', 'Approving on the owner\'s behalf is not allowed on this '
                                                      'platform yet')
        owners = owner_logins()[0]
        for k in ('delegates', 'approvers'):
            if k in patch:
                if not isinstance(patch[k], list) or not all(isinstance(x, str) and CLERK_LOGIN_RE.fullmatch(x)
                                                             for x in patch[k]):
                    raise _err(422, 'bad_login', f'{k} is a list of logins (clerk:user_...)')
        if 'approvers' in patch and any(a not in owners for a in patch['approvers']):
            raise _err(422, 'approver_not_owner', 'Approvers are chosen from the business owner logins only')
        if 'platforms_enabled' in patch:
            pe = patch['platforms_enabled']
            if not isinstance(pe, list) or not pe or any(p not in allowed_platforms() for p in pe):
                raise _err(422, 'bad_platforms', 'platforms_enabled is a list of platforms',
                           allowed=allowed_platforms())
        if st['_id'] is None:
            rec = store.create(SETTINGS, {**{k: v for k, v in SETTINGS_DEFAULT.items() if v not in ([],)},
                                         'platforms_enabled': allowed_platforms(), **patch},
                               by=by, agent=False, via_pack=True, route=True, conn=conn)
        else:
            ver = b.get('record_version')
            if ver is None:
                raise _err(428, 'version_required', 'Send record_version (the settings version you read)')
            rec = store.update(SETTINGS, st['_id'], patch, expected_version=ver, by=by, agent=False, via_pack=True,
                               route=True, conn=conn)
        store.note_activity(collection=SETTINGS, record_id=rec['id'], type_='soc_settings_changed', by=by,
                            diff={'set': patch}, conn=conn)
        return settings_get(conn=conn)

    # ── the publisher's door (agent key only; verdict re-derived NOW) ──
    def publishable(store, st, p, *, conn=None, lead=MIN_LEAD_MIN):
        if st['publisher_mode'] == 'off':
            raise _err(409, 'publisher_off', 'The Postiz publisher is off for this business')
        if st['pause_all']:
            raise _err(409, 'paused', 'Every push is on hold for this business (pause all)')
        if st['publisher_mode'] == 'live' and not st['_schedule_push']:
            raise _err(409, 'live_not_available', 'Posts going out by themselves is not switched on for this business')
        if p['data'].get('by_hand'):
            raise _err(409, 'partly_posted', 'A person already posted part of this by hand; the rest is theirs too')
        v = approval_verdict(store, p, st, conn=conn)
        if v['verdict'] != 'OWNER-APPROVED' or effective_state(p) != 'approved':
            raise _err(403, 'not_owner_approved', 'This post is not approved by the owner', reason=v['reason'])
        at = _approved_at(p)
        if at and _now() - at < timedelta(minutes=int(st['undo_window_min'])):
            raise _err(409, 'undo_window', 'The owner can still take this approval back; try after the undo window',
                       until=_iso(at + timedelta(minutes=int(st['undo_window_min']))))
        if st['after_approve'] == 'final_click':
            pid = p['id']
            events = store.timeline(POST, pid) if conn is None else store.timeline_on(conn, POST, pid)
            if not _last_type_after(events, ('soc_released',), RESET_TYPES + ('soc_approved',)):
                raise _err(409, 'waiting_final_click', 'Waiting for the team\'s final "Send to Postiz" tap')
        if goes_by_itself(st):
            when = _dt(p['data'].get('scheduled_at'))
            if not when:
                raise _err(409, 'no_date', 'This post has no day and time yet')
            if when - _now() < timedelta(minutes=lead):
                raise _err(409, 'date_too_near', 'Its time has passed or is too near; a person posts it or moves it')
        return v

    @route('/posts/<pid>/publish-bundle', ['GET'], 'publish_bundle')
    def publish_bundle(pid):
        store, st, by, agent, role = who()
        if not agent:
            raise _err(403, 'publisher_only', 'Only the publisher (this business\'s agent key) reads the bundle')
        p = _post(store, pid)
        v = publishable(store, st, p)
        ver = _version(store, p)
        media, plats = [], ver['data'].get('platforms') or []
        for i, mm in enumerate(with_ai_answers(p, ver['data'].get('media'))):
            f = BIZ_FILE_RE.fullmatch(str(mm.get('file') or ''))
            if f:
                meta = store.file_meta(f.group(1))
                mm.update({'sha256': meta.get('sha256') or f.group(1), 'size': meta.get('size'),
                           'content_type': meta.get('content_type'),
                           'fetch': f'{base}/posts/{pid}/publish-bundle/media/{i}'})
            media.append(mm)
        return jsonify({'post': pid, 'record_version': p['version'], 'version': p['data']['current_version'],
                        'content_hash': ver['data']['content_hash'], 'title': p['data'].get('title'),
                        'caption': ver['data'].get('caption') or '', 'hashtags': ver['data'].get('hashtags') or [],
                        'link': ver['data'].get('link'), 'utm': ver['data'].get('utm'),
                        'per_platform': ver['data'].get('per_platform') or {},
                        'platforms': plats, 'words': {x: words_for(ver['data'], x) for x in plats}, 'media': media,
                        'scheduled_at': p['data'].get('scheduled_at'), 'tz': p['data'].get('tz'),
                        'after_approve': st['after_approve'], 'publisher_mode': st['publisher_mode'],
                        'tenant': store.tenant, 'postiz_type': 'schedule' if goes_by_itself(st) else 'draft',
                        'meta_visibility': st['meta_visibility'], 'verdict': v})

    @route('/posts/<pid>/publish-bundle/media/<idx>', ['GET'], 'publish_media')
    def publish_media(pid, idx):
        store, st, by, agent, role = who()
        if not re.fullmatch(r'[0-9]{1,2}', idx or ''):
            raise _err(404, 'not_found', 'No picture at that position')
        idx = int(idx)
        if not agent:
            raise _err(403, 'publisher_only', 'Only the publisher reads the bundle')
        p = _post(store, pid)
        publishable(store, st, p)
        items = _version(store, p)['data'].get('media') or []
        if not 0 <= idx < len(items):
            raise _err(404, 'not_found', 'No picture at that position')
        f = BIZ_FILE_RE.fullmatch(str(items[idx].get('file') or ''))
        if not f:
            raise _err(404, 'not_stored', 'That picture is a site link, not a stored file')
        meta, path = store.file_open(f.group(1))
        return send_file(path, mimetype=meta['content_type'], as_attachment=True, download_name=f.group(1)[:16],
                         max_age=0, conditional=False, etag=False)

    def record_scheduled(store, st, p, b, by, *, conn):
        v = publishable(store, st, p, conn=conn, lead=0)      # it is already in the schedule: the lead was checked before
        if b.get('content_hash') != v['content_hash']:
            raise _err(409, 'content_changed', 'The post changed after the bundle was read; read it again')
        when = _dt(p['data'].get('scheduled_at'))
        if _dt(b.get('scheduled_at')) != when:
            raise _err(409, 'date_changed', 'The day or time changed after the bundle was read; read it again')
        pz = b.get('postiz') if isinstance(b.get('postiz'), dict) else {}
        ids, org, plats = pz.get('post_ids'), pz.get('org_id'), p['data'].get('platforms') or []
        ok_id = re.compile(r'[A-Za-z0-9-]{8,64}').fullmatch
        if (not isinstance(ids, dict) or not ids or any(k not in plats for k in ids)
                or not all(isinstance(i, str) and ok_id(i) for i in ids.values()) or len(set(ids.values())) != len(ids)
                or not isinstance(org, str) or not ok_id(org)):
            raise _err(422, 'bad_postiz_record', 'postiz needs org_id and post_ids {platform: its Postiz post id}')
        old = p['data'].get('postiz') if isinstance(p['data'].get('postiz'), dict) else {}
        rec_pz = {'org_id': org, 'postiz_post_ids': list(ids.values()), 'post_ids': ids, 'mode': 'scheduled',
                  'scheduled_for': _iso(when), 'pushed_at': _iso(_now()), 'content_hash': v['content_hash'],
                  'version': p['data']['current_version'],
                  **({'recalled_ids': old['recalled_ids']} if old.get('recalled_ids') else {})}
        move(store, p, {'state': 'in_postiz', 'postiz': rec_pz}, by=by, agent=True, source=src(b, True),
             event='soc_postiz_scheduled', diff={'from': 'approved', 'to': 'in_postiz', **rec_pz}, conn=conn)
        return jsonify({'recorded': 'scheduled', 'post': p['id'], 'state': 'in_postiz', 'postiz': rec_pz})

    def record_recalled(store, st, p, b, by, role, *, conn):
        pz = p['data'].get('postiz') if isinstance(p['data'].get('postiz'), dict) else {}
        if pz.get('mode') != 'scheduled' or p['data'].get('state') not in ('in_postiz', 'drift'):
            raise _err(409, 'not_scheduled', 'This post is not in the schedule')
        ids = b.get('postiz_post_ids')
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or set(ids) != set(postiz_ids_of(pz)):
            raise _err(409, 'ids_differ', 'Every Postiz post of this post must be out before it counts as out')
        ask = pz.get('recall') if isinstance(pz.get('recall'), dict) else {}
        to = 'withdrawn' if ask.get('then') == 'withdrawn' else 'approved'
        gone = [*(pz.get('recalled_ids') or []), *ids][-200:]
        patch = {'state': to, 'postiz': {'org_id': pz.get('org_id'), 'mode': 'recalled', 'recalled_ids': gone,
                                         'recalled_at': _iso(_now())}}
        if to == 'withdrawn':
            patch['withdrawn_from'] = 'approved'
        elif _dt(ask.get('scheduled_at')):
            patch['scheduled_at'] = ask['scheduled_at']
            pb = _dt(p['data'].get('post_by'))
            if pb and _dt(ask['scheduled_at']) > pb:
                patch['post_by'] = ask['scheduled_at']
            if ask.get('tz'):
                patch['tz'] = ask['tz']
        source, was = src(b, True), p['data'].get('state')
        p = move(store, p, patch, by=by, agent=True, source=source, event='soc_postiz_recalled', conn=conn,
                 diff={'from': was, 'to': to, 'postiz_post_ids': ids, 'asked_by': ask.get('by'),
                       'why': str(b.get('why') or '')[:300] or None, 'scheduled_at': patch.get('scheduled_at')},
                 clear=['approvals'] if to == 'withdrawn' and p['data'].get('approvals') else None)
        if to == 'withdrawn':                    # the row that also ends the approval (RESET_TYPES)
            store.note_activity(collection=POST, record_id=p['id'], type_='soc_withdrawn', by=by, source=source,
                                diff={'from': was, 'asked_by': ask.get('by')}, conn=conn)
        return jsonify({'recorded': 'recalled', 'post': p['id'], 'state': to,
                        'scheduled_at': p['data'].get('scheduled_at')})

    @route('/posts/<pid>/postiz', ['POST'], 'postiz', atomic=True)
    def postiz(pid, *, conn):
        """What the publisher did. A DRY RUN (the payload it would have sent) is recorded everywhere the publisher is
        on. A REAL Postiz DRAFT (mode draft) is recorded only where the platform switch SOC_POSTIZ_DRAFT_TENANTS names
        this business and publisher_mode is dry_run: the post moves approved -> in_postiz with its Postiz ids, so the
        publisher never pushes it twice. A SCHEDULED Postiz post (mode scheduled) is recorded only where
        SOC_POSTIZ_SCHEDULE_TENANTS names it and publisher_mode is live. mode recalled: the publisher took the post out
        of the schedule and read that back; it is approved again (or withdrawn, as asked), with the new date."""
        store, st, by, agent, role = who(conn)
        if not agent:
            raise _err(403, 'publisher_only', 'Only the publisher records what was sent to Postiz')
        p, b = _post(store, pid, conn=conn), ctx.body()
        mode = b.get('mode')
        if mode not in ('dry_run', 'draft', 'scheduled', 'recalled', 'published', 'failed'):
            raise _err(422, 'bad_mode', 'mode is dry_run, draft, scheduled, recalled, published or failed')
        if mode == 'recalled':
            return record_recalled(store, st, p, b, by, role, conn=conn)
        if mode == 'scheduled' and goes_by_itself(st):
            return record_scheduled(store, st, p, b, by, conn=conn)
        if mode == 'draft' and st['publisher_mode'] == 'dry_run' and st.get('_draft_push'):
            v = publishable(store, st, p, conn=conn)
            if b.get('content_hash') != v['content_hash']:
                raise _err(409, 'content_changed', 'The post changed after the bundle was read; read it again')
            pz = b.get('postiz') if isinstance(b.get('postiz'), dict) else {}
            ids, org = pz.get('postiz_post_ids'), pz.get('org_id')
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 10
                    or not all(isinstance(i, str) and re.fullmatch(r'[A-Za-z0-9-]{8,64}', i) for i in ids)
                    or not isinstance(org, str) or not re.fullmatch(r'[A-Za-z0-9-]{8,64}', org)):
                raise _err(422, 'bad_postiz_record', 'postiz needs org_id and 1-10 postiz_post_ids (plain ids)')
            per = pz.get('post_ids') if isinstance(pz.get('post_ids'), dict) else {}
            per = {k: i for k, i in per.items() if k in (p['data'].get('platforms') or []) and i in ids}
            rec_pz = {'org_id': org, 'postiz_post_ids': ids, 'mode': 'draft', 'pushed_at': _iso(_now()),
                      'content_hash': v['content_hash'], 'version': p['data']['current_version'],
                      **({'post_ids': per} if per else {})}
            source = src(b, agent)
            move(store, p, {'state': 'in_postiz', 'postiz': rec_pz}, by=by, agent=True, source=source,
                 event='soc_postiz_draft', diff={'from': 'approved', 'to': 'in_postiz', **rec_pz}, conn=conn)
            return jsonify({'recorded': 'draft', 'post': pid, 'state': 'in_postiz', 'postiz': rec_pz})
        if mode != 'dry_run':
            raise _err(409, 'live_not_enabled', 'Only a practice run is recorded: live posting is not switched on')
        v = publishable(store, st, p, conn=conn)
        if b.get('content_hash') != v['content_hash']:
            raise _err(409, 'content_changed', 'The post changed after the bundle was read; read it again')
        plan = b.get('plan') if isinstance(b.get('plan'), dict) else {}
        if len(json.dumps(plan)) > 20000:
            raise _err(413, 'plan_too_large', 'The plan is larger than 20 KB')
        source = src(b, agent)
        store.note_activity(collection=POST, record_id=p['id'], type_='soc_publish_dry_run', by=by, source=source,
                            conn=conn, diff={'version': p['data']['current_version'],
                                             'content_hash': v['content_hash'], 'after_approve': st['after_approve'],
                                             'postiz_type': 'draft', 'plan': plan})
        return jsonify({'recorded': 'dry_run', 'post': pid, 'version': p['data']['current_version']})

    @route('/posts/<pid>/postiz-sync', ['POST'], 'postiz_sync', atomic=True)
    def postiz_sync(pid, *, conn):
        """Back-sync (host job, agent key only): what Postiz and the platform now say about a post already pushed.

        Body: {source, postiz_post_id, postiz_state: QUEUE|PUBLISHED|ERROR|DRAFT, release_url?, publish_date?,
        error?, platform_check?: {verified, is_published, checked_at}, metrics?: {reach, impressions, likes,
        comments, shares, clicks}, metrics_as_of?, drift?}. Only a Postiz post id the publisher recorded on THIS
        post is accepted. Moves in_postiz/approved -> published (Postiz PUBLISHED with a live link) or failed (ERROR),
        in_postiz -> drift (the text was edited inside Postiz). Never touches a post that was not pushed. Writes
        nothing when nothing changed. "Published" stays a Postiz claim until platform_check.verified is true
        (live_verified on the card)."""
        store, st, by, agent, role = who(conn)
        if not agent:
            raise _err(403, 'publisher_only', 'Only the publisher records what Postiz says')
        p, b = _writable_post(store, conn, pid), ctx.body()
        pz_id = b.get('postiz_post_id')
        if not isinstance(pz_id, str) or not PZ_ID_RE.match(pz_id):
            raise _err(422, 'bad_postiz_post_id', 'postiz_post_id is a plain Postiz post id')
        pz = dict(p['data'].get('postiz') or {})
        known = postiz_ids_of(pz)
        if not known:
            raise _err(409, 'not_pushed', 'This post has not been sent to Postiz')
        if pz_id not in known:
            raise _err(403, 'foreign_postiz_post', 'That Postiz post does not belong to this post')
        pstate = str(b.get('postiz_state') or '').upper()
        if pstate not in POSTIZ_STATES:
            raise _err(422, 'bad_postiz_state', 'postiz_state is QUEUE, PUBLISHED, ERROR or DRAFT')
        url = b.get('release_url') or None
        if url is not None and not _live_url_ok(url):
            raise _err(422, 'bad_release_url', 'release_url must be an https link on the platform')
        metrics = None
        if b.get('metrics') is not None:
            if not isinstance(b['metrics'], dict):
                raise _err(422, 'bad_metrics', 'metrics is an object of counts')
            metrics = {}
            for k in METRIC_KEYS:
                v = b['metrics'].get(k)
                if v is None:
                    continue
                if not isinstance(v, int) or isinstance(v, bool) or v < 0 or v > 10**12:
                    raise _err(422, 'bad_metrics', f'{k} is a whole number of 0 or more')
                metrics[k] = v
        check = b.get('platform_check') if isinstance(b.get('platform_check'), dict) else None
        err = str(b.get('error') or '')[:500] or None
        s = effective_state(p)
        if s not in ('approved', 'in_postiz', 'published', 'failed', 'drift'):
            raise _err(409, 'not_pushed_state', 'Only a post that went to Postiz is synced', state=s)

        sync = dict(pz.get('sync') or {})
        states = dict(sync.get('states') or {})
        urls = dict(sync.get('release_urls') or {})
        verified = dict(sync.get('verified') or {})
        per_metrics = dict(sync.get('metrics') or {})
        states[pz_id] = pstate
        if url:
            urls[pz_id] = url
        if check is not None:
            verified[pz_id] = {'verified': bool(check.get('verified')), 'is_published': check.get('is_published'),
                               'checked_at': str(check.get('checked_at') or '')[:40] or None}
        if metrics is not None:
            per_metrics[pz_id] = {**metrics, 'as_of': str(b.get('metrics_as_of') or '')[:40] or None}
        total = {}
        for m in per_metrics.values():
            for k in METRIC_KEYS:
                if isinstance(m.get(k), int):
                    total[k] = total.get(k, 0) + m[k]
        errors = {k: x for k, x in (sync.get('errors') or {}).items() if k != pz_id}
        if pstate == 'ERROR':
            errors[pz_id] = err or 'no reason given'
        new_sync = {**sync, 'states': states, 'release_urls': urls, 'verified': verified, 'metrics': per_metrics,
                    'metrics_total': total or None, 'error': next(iter(errors.values()), None), 'errors': errors}
        if pstate == 'PUBLISHED' and not sync.get('published_at'):
            pd = _dt(b.get('publish_date'))
            new_sync['published_at'] = _iso(pd) if pd else _iso(_now())

        new_state = s
        event = 'soc_postiz_synced'
        if pstate == 'PUBLISHED' and url and s in ('approved', 'in_postiz', 'failed', 'drift'):
            new_state, event = 'published', 'soc_postiz_published'
        elif pstate == 'ERROR' and s in ('approved', 'in_postiz'):
            new_state, event = 'failed', 'soc_postiz_failed'
        elif pstate in ('QUEUE', 'DRAFT') and b.get('drift') is True and s == 'in_postiz':
            new_state, event = 'drift', 'soc_postiz_drift'
        elif pstate in ('QUEUE', 'DRAFT') and s in ('approved', 'failed'):
            new_state = 'in_postiz'

        def strip(x):
            return {k: v for k, v in (x or {}).items() if k != 'synced_at'}
        if new_state == s and strip(new_sync) == strip(sync):
            return jsonify({'changed': False, 'post': pid, 'state': s})
        new_sync['synced_at'] = _iso(_now())
        source = src(b, agent)
        rec = move(store, p, {'postiz': {**pz, 'sync': new_sync}, 'state': new_state}, by=by, agent=agent,
                   source=source, event=event,
                   diff={'postiz_post_id': pz_id, 'postiz_state': pstate, 'from': s, 'to': new_state,
                         'release_url': url, 'metrics': metrics, 'verified': (check or {}).get('verified')}, conn=conn)
        return out(store, rec, by, role, st, changed=True, conn=conn)

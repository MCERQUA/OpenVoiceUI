"""Tenant-side reader for the host-published Postiz calendar slice (read-only).

The Postiz API key never enters a tenant container (see services/postiz_proxy.py). A host-side
publisher reads that tenant's OWN Postiz organization and writes
``<db>/feed-inbound/social-calendar.json`` (schema ``feed-inbound/1``). This module reads that file
fail-closed, exactly like ``load_social_channels_slice``:

* symlink / unreadable / invalid JSON / wrong schema / tenant mismatch / stale = refused;
* every item is dropped unless its channel belongs to THIS tenant's channel slice;
* platform filter (Facebook only for now; extend ``DEFAULT_PLATFORMS`` or env ``SOC_CALENDAR_PLATFORMS``);
* nothing is cached in the browser; the server file is the source of truth.
"""
from __future__ import annotations

import html
import json
import os
import re
import time
from datetime import datetime, timezone

from services.postiz_proxy import _parse_iso_utc

SLICE_REL = 'feed-inbound/social-calendar.json'
DEFAULT_PLATFORMS = ('facebook',)
DEFAULT_MAX_AGE_S = 6 * 3600
MAX_ITEMS = 2000
PREVIEW_CHARS = 280
STATE_MAP = {'PUBLISHED': 'published', 'QUEUE': 'scheduled', 'DRAFT': 'draft', 'ERROR': 'failed'}
_TAG_RE = re.compile(r'<[^>]+>')


def enabled_platforms():
    raw = (os.getenv('SOC_CALENDAR_PLATFORMS') or '').strip()
    if not raw:
        return DEFAULT_PLATFORMS
    out = tuple(p.strip().lower() for p in raw.split(',') if p.strip())
    return out or DEFAULT_PLATFORMS


def _preview(content):
    text = html.unescape(_TAG_RE.sub(' ', str(content or '')))
    text = ' '.join(text.split())
    return text[:PREVIEW_CHARS]


def load_social_calendar_slice(db_dir, tenant, *, max_age_s=None, now_ts=None):
    """Return (status, payload, error). status: ok | missing | refused.

    payload = {'as_of', 'items': [raw-normalized dicts], 'channels': [...]} (only when ok).
    """
    from services.safe_open import Anchored, UnsafePath

    try:
        anc = Anchored(db_dir, SLICE_REL)
        raw_text = anc.read_text(encoding='utf-8')
        mtime = os.lstat(anc.path).st_mtime
    except FileNotFoundError:
        return 'missing', None, None
    except (UnsafePath, OSError) as exc:
        return 'refused', None, f'social calendar slice refused: {exc}'

    if max_age_s is None:
        raw_age = os.getenv('POSTIZ_CALENDAR_MAX_AGE_S')
        try:
            max_age_s = float(raw_age) if raw_age and raw_age.strip() else float(DEFAULT_MAX_AGE_S)
        except ValueError:
            return 'refused', None, 'invalid POSTIZ_CALENDAR_MAX_AGE_S'
    now = time.time() if now_ts is None else float(now_ts)
    if max_age_s > 0 and now - mtime > max_age_s:
        return 'refused', None, 'social calendar slice stale (mtime exceeded max age)'

    try:
        raw = json.loads(raw_text)
    except ValueError:
        return 'refused', None, 'social calendar slice is not valid JSON'
    if not isinstance(raw, dict):
        return 'refused', None, 'social calendar slice must be a JSON object'
    if raw.get('schema') != 'feed-inbound/1':
        return 'refused', None, 'unsupported social calendar slice schema'
    if raw.get('tenant') != tenant:
        return 'refused', None, 'social calendar slice tenant mismatch'
    as_of = _parse_iso_utc(raw.get('as_of'))
    if as_of is None:
        return 'refused', None, 'social calendar slice missing valid as_of'
    if max_age_s > 0 and now - as_of.timestamp() > max_age_s:
        return 'refused', None, 'social calendar slice stale (as_of exceeded max age)'
    items = raw.get('items')
    if not isinstance(items, list):
        return 'refused', None, 'social calendar slice items must be a list'
    return 'ok', {'as_of': raw.get('as_of'), 'items': items[:MAX_ITEMS],
                  'channels': raw.get('channels') if isinstance(raw.get('channels'), list) else []}, None


def shape_items(raw_items, allowed_channel_ids, platforms, f, t):
    """Normalize + filter. Drops anything not on an allowed channel, platform or date window.

    ``f``/``t`` are datetime.date (inclusive). Returns items sorted by publish_at.
    """
    out = []
    plats = {p.lower() for p in platforms}
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        cid = it.get('channel_id')
        if not isinstance(cid, str) or cid not in allowed_channel_ids:
            continue
        platform = str(it.get('platform') or '').strip().lower()
        if platform not in plats:
            continue
        when = _parse_iso_utc(it.get('publish_at'))
        if when is None or not f <= when.date() <= t:
            continue
        state = STATE_MAP.get(str(it.get('state') or '').upper(), str(it.get('state') or 'unknown').lower())
        out.append({
            'id': str(it.get('id') or ''),
            'group': str(it.get('group') or ''),
            'channel_id': cid,
            'platform': platform,
            'state': state,
            'publish_at': when.isoformat(timespec='seconds').replace('+00:00', 'Z'),
            'preview': _preview(it.get('preview') if 'preview' in it else it.get('content')),
            'url': str(it.get('url') or '')[:500] if str(it.get('url') or '').startswith('https://') else '',
        })
    out.sort(key=lambda x: x['publish_at'])
    return out


def channel_platform_index(payload):
    """{channel_id: platform} from the calendar slice's own channels list (host read it from Postiz)."""
    idx = {}
    for c in (payload or {}).get('channels') or []:
        if isinstance(c, dict) and isinstance(c.get('id'), str):
            idx[c['id']] = str(c.get('platform') or '').strip().lower()
    return idx

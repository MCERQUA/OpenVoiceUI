"""Tenant-side reader for the host-published Postiz CONNECT-LINK slice (read-only).

A host-side job mints, for THIS business only, one "connect your page" link per platform against the business's own
Postiz workspace and writes ``<db>/feed-inbound/social-connect.json`` (schema ``feed-inbound/1``). The workspace key
never enters a tenant container; only the finished platform OAuth URL does. A link is single-use and valid for about
an hour; the host re-mints it every 15 minutes.

This module reads the slice fail-closed, like ``load_social_calendar_slice``:

* symlink / unreadable / invalid JSON / wrong schema / tenant mismatch = refused;
* a link survives only if it is an https URL on that platform's own OAuth host and has not expired;
* nothing is cached in the browser; the server file is the source of truth.
"""
from __future__ import annotations

import json
import time
from urllib.parse import urlparse

from services.postiz_proxy import _parse_iso_utc

SLICE_REL = 'feed-inbound/social-connect.json'
# A link must leave at least this long on its clock to be offered (the client still has to log in and pick a page).
MIN_REMAINING_S = 5 * 60
OAUTH_HOSTS = {
    'facebook': {'www.facebook.com', 'facebook.com'},
    'instagram': {'www.facebook.com', 'facebook.com'},
    'gmb': {'accounts.google.com'},
    'youtube': {'accounts.google.com'},
}
LABELS = {'facebook': 'Facebook Page', 'instagram': 'Instagram', 'gmb': 'Google Business Profile',
          'youtube': 'YouTube'}


def _link_ok(platform, url):
    if platform not in OAUTH_HOSTS or not isinstance(url, str) or len(url) > 2000:
        return False
    try:
        u = urlparse(url)
    except ValueError:
        return False
    return u.scheme == 'https' and u.hostname in OAUTH_HOSTS[platform] and 'state=' in (u.query or '')


def load_connect_links(db_dir, tenant, *, now_ts=None):
    """Return (status, links, error).

    status: ok | missing | refused. ``links`` = [{platform, label, url, expires_at}] of links still usable now
    (may be empty when every link has run out: the host job is late).
    """
    from services.safe_open import Anchored, UnsafePath

    try:
        anc = Anchored(db_dir, SLICE_REL)
        raw_text = anc.read_text(encoding='utf-8')
    except FileNotFoundError:
        return 'missing', [], None
    except (UnsafePath, OSError) as exc:
        return 'refused', [], f'social connect slice refused: {exc}'
    try:
        raw = json.loads(raw_text)
    except ValueError:
        return 'refused', [], 'social connect slice is not valid JSON'
    if not isinstance(raw, dict) or raw.get('schema') != 'feed-inbound/1':
        return 'refused', [], 'unsupported social connect slice schema'
    if raw.get('tenant') != tenant:
        return 'refused', [], 'social connect slice tenant mismatch'
    links_raw = raw.get('links')
    if not isinstance(links_raw, list):
        return 'refused', [], 'social connect slice links must be a list'
    now = time.time() if now_ts is None else float(now_ts)
    out = []
    for it in links_raw[:20]:
        if not isinstance(it, dict):
            continue
        p = str(it.get('platform') or '').strip().lower()
        url = it.get('url')
        exp = _parse_iso_utc(it.get('expires_at'))
        if not _link_ok(p, url) or exp is None or exp.timestamp() - now < MIN_REMAINING_S:
            continue
        out.append({'platform': p, 'label': LABELS.get(p, p), 'url': url,
                    'expires_at': exp.isoformat(timespec='seconds').replace('+00:00', 'Z')})
    return 'ok', out, None


def connect_block(db_dir, tenant, *, base_path='/api/biz/v1/soc/integrations/connect'):
    """The ``connect`` block for GET /soc/integrations. Links point at OUR redirect route (fresh at click time)."""
    status, links, err = load_connect_links(db_dir, tenant)
    if status == 'missing':
        return {'state': 'not_provisioned', 'links': [],
                'says': 'Connecting a page from here is not set up for this business yet.'}
    if status != 'ok':
        return {'state': 'unknown', 'links': [], 'says': 'Connect links could not be read right now.', 'error': err}
    if not links:
        return {'state': 'expired', 'links': [], 'says': 'The connect link is being refreshed. Try again in a few minutes.'}
    return {'state': 'ready', 'single_use': True,
            'says': 'Each link opens the platform login so you can pick the page to connect. It works once.',
            'links': [{'platform': l['platform'], 'label': l['label'], 'href': f"{base_path}/{l['platform']}",
                       'expires_at': l['expires_at']} for l in links]}


def fresh_link(db_dir, tenant, platform):
    """(url | None, reason) for the redirect route."""
    status, links, err = load_connect_links(db_dir, tenant)
    if status == 'missing':
        return None, 'not_provisioned'
    if status != 'ok':
        return None, 'unknown'
    for l in links:
        if l['platform'] == platform:
            return l['url'], 'ok'
    return None, 'expired' if platform in OAUTH_HOSTS else 'unknown_platform'


def first_url(db_dir, tenant):
    """The first usable platform OAuth URL (absolute https) for the Hub connector card, or None."""
    status, links, _ = load_connect_links(db_dir, tenant)
    return links[0]['url'] if status == 'ok' and links else None


__all__ = ['load_connect_links', 'connect_block', 'fresh_link', 'first_url', 'SLICE_REL']

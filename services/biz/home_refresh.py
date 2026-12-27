"""The writer half of the company Home (services/biz/home.py).

GET /api/biz/v1/hub/home never calls the platform service while a page loads: it reads the
last good envelope saved at meta key ``hub.snapshot.v1.<section>`` and shows "Waiting for the
first verified update" until one exists. This module is the separate refresh that writes those
envelopes. It reads the platform service for THIS store's own tenant (the same reads that
/hub/summary makes), projects each answer into exactly the payload home.snapshot() accepts,
and re-reads the envelope through home.snapshot() inside the same write transaction. Only an
envelope that verifies is committed. A section whose source cannot be read, or whose answer
does not verify, keeps its previous envelope; the Home dates it and marks it out of date once
it is older than home.STALE_AFTER.

No raw lead row, name, phone number or secret is written: counts, domain names, dates, the
two plan steps the Home preview shows, and the ads guard fields hub._ads_guard() already
filters. The tenant always comes from the store (JAMBOT_TENANT, verified against meta.tenant).

server.py starts a background pass every BIZ_HOME_REFRESH_S seconds (default 1800, 300-3000, "off"
disables), the first 20-300 s after start and each later one +-10%, so a fleet rolled together spreads out.
Run one pass by hand inside a tenant container, from the app directory:

    python3 -m services.biz.home_refresh

stdout is one JSON object: section -> outcome. Exit 0 = every section with a source was
written; 1 = at least one was kept as it was; 2 = refused (no store, no platform, wrong company).
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import sys
from datetime import datetime, timezone
from urllib.parse import quote

from services.biz import hub, home

logger = logging.getLogger(__name__)

# crm has no source in this backend yet; its card keeps saying it is waiting.
# home.STALE_AFTER is one hour: even a +10% late pass at the cap lands inside it.
MAX_INTERVAL_S = 3000
SOURCES = ('leads', 'seo', 'site', 'ads', 'course')
_LEADS = ('total', 'new', 'contacted', 'quoted', 'won', 'lost', 'spam')
_SITE = ('sites', 'workspace_sites', 'domains', 'published_domains', 'with_ai', 'with_topical_map')
_ADS_COUNTS = ('campaigns', 'campaigns_enabled', 'spend', 'clicks', 'impressions', 'conversions_google',
               'window_from', 'window_to', 'last_run_status')
_GUARD = ('limits', 'spend_watch', 'budget_guard')
_MODULE_RE = re.compile(r'm[0-9]{1,3}')
_TEXT_MAX = 240           # same cap home._plan puts on recent events


class Skip(Exception):
    """This section is not written this pass; the previous envelope (if any) stays."""


def _clock(value):
    """A source timestamp in the one format an envelope accepts, or None."""
    dt = hub._parse_ts(value) if value else None
    return dt.astimezone(timezone.utc).strftime(home.CLOCK) if dt else None


def _measured(sec):
    if sec.get('source') != 'platform' or sec.get('state') not in ('live', 'empty'):
        raise Skip(sec.get('reason') or 'the source could not be read')
    return sec


def _text(value, limit=_TEXT_MAX):
    """Owner-facing free text from the course: capped like the recent events; non-text passes through
    unchanged so home.snapshot() still refuses it."""
    return value[:limit] if isinstance(value, str) else value


def _domain_list(values):
    return sorted({d for d in values or [] if isinstance(d, str) and hub._DOMAIN_LIKE_RE.fullmatch(d)})


def leads_payload(sec):
    counts = _measured(sec)['counts']
    if set(counts) != set(_LEADS):
        raise Skip('the lead system answered without every count')
    return {'counts': {k: counts[k] for k in _LEADS}, 'last_activity': _clock(sec.get('last_activity'))}


def seo_payload(sec):
    _measured(sec)
    domains = _domain_list(sec.get('domains'))
    counts = dict(sec['counts'], domains=len(domains))
    if set(counts) != {'projects', 'reports', 'domains'}:
        raise Skip('the SEO service answered without every count')
    return {'counts': counts, 'domains': domains, 'last_activity': _clock(sec.get('last_activity'))}


def site_payload(sec):
    _measured(sec)
    domains = _domain_list(sec.get('domains'))
    published = [d for d in _domain_list(sec.get('published_domains')) if d in domains]
    counts = dict(sec['counts'], domains=len(domains), published_domains=len(published))
    if set(counts) != set(_SITE):
        raise Skip('the website catalog answered without every count')
    return {'counts': counts, 'domains': domains, 'published_domains': published}


def ads_payload(sec, meta):
    if _measured(sec)['state'] == 'empty':
        return {'counts': {}, 'guard': None, 'run_at': None, 'last_activity': None}
    if not isinstance(meta, dict) or meta.get('tenant') is None:
        raise Skip('the ads store did not answer for this business')
    run = meta.get('last_run') if isinstance(meta.get('last_run'), dict) else {}
    guard = {k: meta[k] for k in _GUARD if isinstance(meta.get(k), dict)}
    return {'counts': {k: v for k, v in sec['counts'].items() if k in _ADS_COUNTS},
            'guard': guard or None,
            'run_at': _clock(run.get('finished_at') or run.get('started_at')),
            'last_activity': _clock(sec.get('last_activity'))}


def course_payload(status, body, tenant):
    # the course service's own words for "no course yet"; any other 404 (a missing route) is a failed read
    if status == 404 and isinstance(body, dict) and body.get('error') == 'not seeded':
        return {'counts': {}, 'next': None}
    if status != 200 or not isinstance(body, dict):
        raise Skip('the course service could not be read')
    try:
        # On the raw answer, before projection drops any field: a marker naming another
        # business anywhere in it refuses the whole plan (home._check_nested_owner on read).
        home._check_nested_owner(body, tenant)
    except ValueError:
        raise Skip('the course service answered for a different business') from None
    progress = body.get('progress') if isinstance(body.get('progress'), dict) else {}
    raw = progress.get('modules') if isinstance(progress.get('modules'), dict) else {}
    modules = {}
    for key, row in raw.items():
        if not (isinstance(key, str) and _MODULE_RE.fullmatch(key) and isinstance(row, dict)):
            raise Skip('the course answered a module this Home cannot read')
        modules[key] = {'awaiting_client': row.get('awaiting_client'), 'pct': row.get('pct'),
                        'recurring': row.get('recurring')}
    if not modules:
        raise Skip('this business has no course set up')
    waiting = sum(m['awaiting_client'] for m in modules.values() if type(m['awaiting_client']) is int)
    actions = []
    for a in body.get('client_actions') or []:
        if not isinstance(a, dict) or not isinstance(a.get('module'), dict):
            continue
        actions.append({'id': a.get('id'), 'title': _text(a.get('title')), 'why': _text(a.get('why')) or '',
                        'module': {'id': a['module'].get('id'), 'title': _text(a['module'].get('title'))},
                        'updated_at': a.get('updated_at') or ''})
    return {'counts': {'awaiting_client': waiting},
            'next': {'progress': {'modules': modules, 'overall_pct': progress.get('overall_pct')},
                     'client_actions': actions[:min(waiting, 2)], 'recent_events': []}}   # read_payloads fills it


_TPL_RE = re.compile(r'\{\{\s*([A-Z_]+)\s*\}\}')


_OURS = {}                # (platform, tenant, step, finished at) -> did our agent mark it done; settled once
_PROOF_ASKS = 40          # at most this many step logs are read in one pass
_PROOF_MEMORY = 4000


def done_by_us(status, body, tenant, item):
    """Was this step finished through us? Only the step log can say, and only its NEWEST change into "done" (the log is
    newest first): our agent marked it then. An older mark of ours that was taken back and then found done by a check is
    not ours, and an entry that names no source is unknown. An answer that cannot be read is Skip, never a yes or a no."""
    if status != 200 or not isinstance(body, dict) or body.get('tenant') != tenant \
            or not isinstance(body.get('events'), list):
        raise Skip('the step history could not be read')
    newest = next((e for e in body['events'] if isinstance(e, dict) and e.get('item') == item
                   and e.get('to') == 'done' and e.get('from') != 'done'), None)
    return bool(newest) and newest.get('source') == 'agent'


def finished_work(status, body, tenant, ours):
    """The work JamBot finished for this business, by name, newest first. The course's event log is not that: it holds
    unlocks, waits and notes between machines, and its finished events have no names. Steps the owner does alone are
    left out, and so is anything whose name or day cannot be read, or that ``ours(item, at)`` cannot claim."""
    if status != 200 or not isinstance(body, dict):
        raise Skip('the course steps could not be read')
    try:
        home._check_nested_owner(body, tenant)
    except ValueError:
        raise Skip('the course service answered for a different business') from None
    if body.get('tenant') != tenant:
        raise Skip('the course service answered for a different business')
    values = body.get('tpl_vars') if isinstance(body.get('tpl_vars'), dict) else {}
    done = []
    for group in [*(body.get('modules') or []), *(body.get('sprints') or [])]:
        for it in (group.get('items') or []) if isinstance(group, dict) else []:
            if not isinstance(it, dict) or it.get('owner') == 'client':
                continue
            state = it.get('state') if isinstance(it.get('state'), dict) else {}
            at, name = state.get('updated_at'), it.get('client_title') or it.get('title')
            when = hub._parse_ts(at) if isinstance(at, str) else None
            if state.get('status') != 'done' or not when or not isinstance(name, str):
                continue
            name = _TPL_RE.sub(lambda m: str(values.get(m.group(1)) or m.group(0)), name).strip()
            if not name or '{{' in name:
                continue
            done.append((when, {'title': name[:_TEXT_MAX], 'item': str(it.get('id') or '')[:_TEXT_MAX],
                                'to': 'done', 'type': 'finished', 'at': at[:_TEXT_MAX]}))
    done.sort(key=lambda pair: pair[0], reverse=True)
    proven = []
    for _, event in done[:_PROOF_ASKS]:
        if len(proven) == 20:
            break
        if ours(event['item'], event['at']):
            proven.append(event)
    return proven


def read_payloads(base, tenant, now):
    """section -> payload, or section -> Skip. Platform reads only; nothing is written here."""
    from services.biz import feed
    out = {}

    def attempt(name, fn):
        try:
            out[name] = fn()
        except Skip as exc:
            out[name] = exc
        except (hub.Unreachable, KeyError, TypeError, ValueError, AttributeError) as exc:
            out[name] = Skip(getattr(exc, 'why', None) or f'the {name} answer could not be read')

    attempt('leads', lambda: leads_payload(hub._leads(base, tenant, now)))
    try:
        seo, site = hub._seo_and_site(base, tenant, now)
    except (KeyError, TypeError, ValueError, AttributeError):
        seo = site = {'source': 'platform', 'state': 'unreachable', 'reason': 'the SEO answer could not be read'}
    attempt('seo', lambda: seo_payload(seo))
    attempt('site', lambda: site_payload(site))

    def ads():
        # one meta read: _ads judges it (and refuses another business's answer); the guard and run time
        # come from the same answer
        meta = hub._get(base, '/api/ads/v1/meta', tenant)
        sec = hub._ads(base, tenant, now, meta=meta)
        if isinstance(meta, dict) and meta.get('tenant') != tenant:
            raise Skip('the ads store answered for another business (refused)')
        return ads_payload(sec, meta)

    attempt('ads', ads)
    def ours(item, at):
        key = (base, tenant, item, at)
        if key not in _OURS:
            answer = feed._platform(
                'GET', base, f'/api/course/item-history?tenant={tenant}&id={quote(item, safe="")}', tenant)
            verdict = done_by_us(*answer, tenant, item)
            if len(_OURS) >= _PROOF_MEMORY:
                _OURS.clear()
            _OURS[key] = verdict
        return _OURS[key]

    def course():
        payload = course_payload(*feed._platform('GET', base, f'/api/course/next?tenant={tenant}', tenant), tenant)
        if payload['next'] is None:
            return payload
        # the finished list is its own read: if it fails, the waiting count and the plan cards still go on
        try:
            payload['next']['recent_events'] = finished_work(
                *feed._platform('GET', base, f'/api/course/state?tenant={tenant}', tenant), tenant, ours)
        except (Skip, hub.Unreachable, KeyError, TypeError, ValueError, AttributeError) as exc:
            logger.warning('biz home refresh: finished steps kept as they were (%s)', type(exc).__name__)
            payload['next']['recent_events'] = None          # write() keeps the last list
        return payload

    attempt('course', course)
    return out


def _last_finished(conn, tenant):
    """The finished list already saved for this business, or [] when there is none that can be read."""
    row = conn.execute('SELECT value FROM meta WHERE key=?', ('hub.snapshot.v1.course',)).fetchone()
    try:
        data = json.loads(row[0]) if row else None
        if not data or data.get('tenant') != tenant:
            return []
        return [e for e in data['payload']['next']['recent_events'] if e.get('type') == 'finished']
    except (ValueError, TypeError, KeyError, AttributeError):
        return []


def write(store, payloads, now):
    """Commit each payload whose envelope verifies through home.snapshot(); report every section."""
    stamp = now.astimezone(timezone.utc).strftime(home.CLOCK)
    at = datetime.strptime(stamp, home.CLOCK).replace(tzinfo=timezone.utc)
    report = {}
    for name in SOURCES:
        payload = payloads.get(name)
        if isinstance(payload, Skip) or payload is None:
            report[name] = 'kept: ' + (str(payload) if payload else 'not read')
            continue
        try:
            with store._tx() as conn:
                home.require_owner(conn, store.tenant)
                if name == 'course' and payload['next'] and payload['next']['recent_events'] is None:
                    payload = dict(payload, next=dict(payload['next'], recent_events=_last_finished(conn, store.tenant)))
                envelope = json.dumps({'tenant': store.tenant, 'section': name, 'as_of': stamp, 'payload': payload},
                                      separators=(',', ':'), sort_keys=True)
                conn.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)',
                             ('hub.snapshot.v1.' + name, envelope))
                seen = home.snapshot(conn, store.tenant, name, at)
                if seen.get('source') != 'snapshot' or seen.get('state') not in ('live', 'empty'):
                    raise Skip(seen.get('reason') or 'the update did not verify')
        except Skip as exc:
            report[name] = 'kept: ' + str(exc)
            continue
        report[name] = 'written'
    report['crm'] = 'kept: no CRM source in this backend'
    return report


def refresh(store, *, now=None, base=None):
    now = now or datetime.now(timezone.utc)
    base = base or hub.platform_base()
    if not base:
        raise Skip('the platform service is not connected to this server')
    with store._read() as conn:
        home.require_owner(conn, store.tenant)
    return write(store, read_payloads(base, store.tenant, now), now)


def run_once():
    """One pass against this container's own store. Returns (exit code, JSON-able result)."""
    from services.biz.schema import SchemaError
    from services.biz.store import BizStore, resolve_location
    hosted = os.getenv('CANVAS_REQUIRE_AUTH', '').strip().lower() == 'true' or bool(os.getenv('CLERK_PUBLISHABLE_KEY'))
    try:
        tenant, db_dir = resolve_location(hosted=hosted)
        store = BizStore(db_dir, tenant)
    except SchemaError as exc:
        return 2, {'refused': str(exc)}
    try:
        report = refresh(store)
    except (Skip, SchemaError) as exc:
        return 2, {'tenant': tenant, 'refused': str(exc)}
    finally:
        store.close()
    code = 0 if all(v == 'written' for k, v in report.items() if k != 'crm') else 1
    return code, {'tenant': tenant, 'sections': report}


def interval_s():
    """Seconds between background passes; 0 = off. BIZ_HOME_REFRESH_S, default 1800, clamped to 300-3000 (half-hourly,
    so one missed pass still leaves the figure inside home.STALE_AFTER)."""
    raw = os.getenv('BIZ_HOME_REFRESH_S', '1800').strip().lower()
    if raw in ('', 'off', 'none', '0', 'false'):
        return 0
    try:
        return min(MAX_INTERVAL_S, max(300, int(raw)))
    except ValueError:
        return 1800


def start_background(first_after_s=None):
    """Refresh in a daemon thread for the life of the server process (server.py __main__ only, never
    on a request). Each pass opens and closes its own store connection; a failed pass is logged and
    the next one runs on schedule."""
    import logging
    import threading
    import time
    every = interval_s()
    log = logging.getLogger(__name__)
    if not every:
        log.info('biz home refresh: off (BIZ_HOME_REFRESH_S)')
        return None

    def loop():
        # spread a fleet that restarts together: first pass 20-300 s in, every later sleep +-10%
        time.sleep(random.uniform(20, 300) if first_after_s is None else first_after_s)
        while True:
            try:
                code, result = run_once()
                (log.info if code == 0 else log.warning)('biz home refresh: %s', json.dumps(result, sort_keys=True))
            except Exception:
                log.exception('biz home refresh: pass failed')
            time.sleep(every * random.uniform(0.9, 1.1))

    t = threading.Thread(target=loop, name='biz-home-refresh', daemon=True)
    t.start()
    return t


def main(argv=None):
    code, result = run_once()
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

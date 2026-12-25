"""services/biz/hub.py — the JamBot Hub summary: GET /api/biz/v1/hub/summary.

One call gives the Hub (JamDash) a tile per section of the business: counts, the last time
anything happened there, and a verdict the tile can colour without doing arithmetic:

    verdict  ok | warn | bad | unknown        reason  one plain sentence for the owner
    state    live | empty | unreachable | not_built | sandbox

Two kinds of section:
  * local: read from this tenant's own business.db (the jail cell): customers, jobs, money,
    team, inventory. Counts are computed by the server over every record (never a page of rows).
  * read-through: leads, SEO and ads live in the platform service (:6350, the same one JamDash's
    fixture keys point at). The container calls it on its own bridge gateway; that service binds
    the caller to its tenant by source address and refuses any other tenant (403). We send the
    store's own tenant, never anything from the request. If it cannot be reached, the section is
    verdict unknown with a plain reason: never a guessed or cached-forever number.

ads (added 2026-11-30): the platform ads store (/api/ads/v1, filled only by the host's read-only collector for the
tenants in the host's ads registry). state empty = no ad account feeds this business (never zeros); the 30-day sums
come from the collector's own last window and are left out (not guessed) when the store answers only part of it.
When this business turned on pack:ads, `work` carries counts of its owner requests / updates / go-live steps.

Nothing here returns a row: counts, sums of money, timestamps and verdicts only. The tenant
is the store's (meta.tenant, verified against JAMBOT_TENANT when the store opened). A dev
sandbox holds fake data, so its read-through sections say so instead of showing the dev
tenant's real leads.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from services.biz import rules

HUB_VERSION = 1
SECTIONS = ('customers', 'jobs', 'money', 'team', 'inventory', 'leads', 'seo', 'site', 'ads')
LABELS = {
    'customers': 'Customers', 'jobs': 'Jobs', 'money': 'Estimates, invoices and payments',
    'team': 'Team', 'inventory': 'Inventory', 'leads': 'Leads', 'seo': 'Get found (SEO)',
    'site': 'Website', 'ads': 'Advertising', 'crm': 'CRM', 'course': 'Your plan',
    'social': 'Social posts', 'support': 'Support',
}
_RANK = {'unknown': 0, 'ok': 1, 'warn': 2, 'bad': 3}

JOB_OPEN = ('lead', 'quoted', 'scheduled', 'in_progress', 'on_hold')
JOB_DONE = ('completed', 'invoiced', 'paid')
SEO_STALE_DAYS = 45
ADS_STALE_DAYS = 2            # the collector runs daily; older than this = warn
ADS_READ_LIMIT = 5000         # /api/ads/v1 MAX_READ_LIMIT
OVERDUE_BAD_DAYS = 30

PLATFORM_PORT = 6350
PLATFORM_TIMEOUT_S = 3.0
PLATFORM_CACHE_S = 30.0
_cache_lock = threading.Lock()
_cache: dict = {}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _parse_ts(v):
    if not v or not isinstance(v, str):
        return None
    s = v.strip().replace('Z', '+00:00')
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.strptime(v[:10], '%Y-%m-%d')
        except ValueError:
            return None
    if not 1970 <= dt.year <= 2100:          # 0001 or 9999 is a broken field, and overflows on conversion
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _newest(*vals):
    best = None
    for v in vals:
        dt = _parse_ts(v)
        if dt and (best is None or dt > best[0]):
            best = (dt, v)
    return _iso(best[0]) if best else None


def section(name, *, verdict, reason, state, source, counts=None, last_activity=None, **extra):
    out = {'label': LABELS[name], 'verdict': verdict, 'reason': reason, 'state': state, 'source': source,
           'counts': counts or {}, 'last_activity': last_activity}
    out.update(extra)
    return out


# ── local sections (business.db) ─────────────────────────────────────────────
def _q(conn, sql, params=()):
    return conn.execute(sql, params).fetchone()


def _live(conn, collection):
    r = _q(conn, 'SELECT COUNT(*), MAX(updated_at) FROM records WHERE collection = ? AND archived_at IS NULL',
           (collection,))
    return r[0] or 0, r[1]


def _flagged(conn, collections):
    marks = ','.join('?' * len(collections))
    return _q(conn, f"SELECT COUNT(*) FROM records WHERE collection IN ({marks}) AND archived_at IS NULL "
                    f"AND json_array_length(COALESCE(source, '{{}}'), '$.flags') > 0", tuple(collections))[0]


def _count_where(conn, collection, clause, params=()):
    return _q(conn, f'SELECT COUNT(*) FROM records WHERE collection = ? AND archived_at IS NULL AND ({clause})',
              (collection, *params))[0]


def _sum_where(conn, collection, field, clause='1', params=()):
    return round(_q(conn, f"SELECT TOTAL(json_extract(data, '$.{field}')) FROM records WHERE collection = ? "
                          f"AND archived_at IS NULL AND ({clause})", (collection, *params))[0] or 0.0, 2)


def _in(field, values):
    return f"json_extract(data, '$.{field}') IN ({','.join('?' * len(values))})", tuple(values)


def _needs_check(n):
    return f'; {n} value{"s" if n != 1 else ""} an agent wrote wait for you to confirm' if n else ''


def _customers(conn, now):
    n, last = _live(conn, 'contact')
    flagged = _flagged(conn, ['contact'])
    counts = {'customers': n, 'needs_check': flagged}
    if not n:
        return section('customers', verdict='unknown', state='empty', source='business',
                       reason='No customers recorded yet', counts=counts)
    v = 'warn' if flagged else 'ok'
    return section('customers', verdict=v, state='live', source='business', counts=counts, last_activity=last,
                   reason=f'{n} customer{"s" if n != 1 else ""} on file' + _needs_check(flagged))


def _jobs(conn, now):
    n, last = _live(conn, 'job')
    c_open, p_open = _in('status', JOB_OPEN)
    c_done, p_done = _in('status', JOB_DONE)
    counts = {
        'jobs': n,
        'open': _count_where(conn, 'job', c_open, p_open),
        'scheduled': _count_where(conn, 'job', "json_extract(data, '$.status') = 'scheduled'"),
        'in_progress': _count_where(conn, 'job', "json_extract(data, '$.status') = 'in_progress'"),
        'done': _count_where(conn, 'job', c_done, p_done),
        'late': sum(1 for _, d in rules.records(conn, 'job')
                    if d.get('status') == 'scheduled' and rules.has_passed(d.get('scheduled_at'), now)),
        'needs_check': _flagged(conn, ['job']),
    }
    if not n:
        return section('jobs', verdict='unknown', state='empty', source='business', reason='No jobs recorded yet',
                       counts=counts)
    if counts['late']:
        v, why = 'warn', f'{counts["late"]} scheduled job{"s are" if counts["late"] != 1 else " is"} past its date'
    else:
        v, why = 'ok', f'{counts["open"]} open, {counts["done"]} done'
    if counts['needs_check'] and v == 'ok':
        v = 'warn'
    return section('jobs', verdict=v, state='live', source='business', counts=counts, last_activity=last,
                   reason=why + _needs_check(counts['needs_check']))


def _money(conn, now):
    """now: aware, in the business's own zone (services/biz/rules.py holds the rules)."""
    today = now.date()
    n_est, last_est = _live(conn, 'estimate')
    n_inv, last_inv = _live(conn, 'invoice')
    n_pay, last_pay = _live(conn, 'payment')
    open_quotes, expired_quotes = [], []
    for _, d in rules.records(conn, 'estimate'):
        if rules.status_of(d) in rules.EST_OPEN:
            (expired_quotes if rules.estimate_expired(d, today, now.tzinfo) else open_quotes).append(d)
    balances = rules.invoice_balances(conn, now)
    since = now - timedelta(days=30)
    recent = []
    for _, d in rules.records(conn, 'payment'):
        day = rules.day_of(d.get('paid_at'), now.tzinfo)
        if day and day >= since.date():
            recent.append(rules.read_amount(d, 'payment')[0])     # None = written but not readable, or missing
    quoted = [[rules.read_amount(d, 'estimate') for d in group] for group in (open_quotes, expired_quotes)]
    open_value, expired_value = [None if any(bad for _, bad in group)
                                 else round(sum(v or 0.0 for v, _ in group), 2) for group in quoted]
    unreadable = sum(1 for v in recent if v is None) + sum(1 for group in quoted for _, bad in group if bad)
    counts = {
        'estimates': n_est,
        'estimates_open': len(open_quotes),
        'estimates_open_value': open_value,
        'estimates_expired': len(expired_quotes),
        'estimates_expired_value': expired_value,
        'invoices': n_inv,
        **rules.invoice_totals(balances),
        'payments': n_pay,
        'payments_30d': len(recent),
        'payments_30d_value': None if None in recent else round(sum(recent), 2),
        **({'amounts_review': unreadable} if unreadable else {}),
        'needs_check': _flagged(conn, ['estimate', 'invoice', 'payment']),
    }
    last = _newest(last_est, last_inv, last_pay)
    if not (n_est or n_inv or n_pay):
        return section('money', verdict='unknown', state='empty', source='business',
                       reason='No estimates, invoices or payments recorded yet', counts=counts)
    bad_cut = (today - timedelta(days=OVERDUE_BAD_DAYS)).isoformat()
    very_late = sum(1 for b in balances.values() if b['unpaid'] and b['due_on'] and b['due_on'] < bad_cut)
    od = counts['invoices_overdue']
    if very_late:
        v, why = 'bad', (f'{very_late} invoice{"s are" if very_late != 1 else " is"} more than '
                         f'{OVERDUE_BAD_DAYS} days past due')
    elif od:
        v, why = 'warn', f'{od} invoice{"s are" if od != 1 else " is"} past due'
    else:
        v, why = 'ok', (f'{counts["estimates_open"]} open estimate{"s" if counts["estimates_open"] != 1 else ""}, '
                        f'{counts["invoices_unpaid"]} unpaid invoice{"s" if counts["invoices_unpaid"] != 1 else ""}')
    if counts['needs_check'] and v == 'ok':
        v = 'warn'
    why += _needs_check(counts['needs_check'])
    review = counts['invoices_review']
    if unreadable:
        v = 'bad' if v == 'bad' else 'warn'
        why = f'Check {unreadable} amount{"s" if unreadable != 1 else ""} that cannot be read'
    if review:
        v = 'bad' if v == 'bad' else 'warn'
        why = f'Check the balance on {review} invoice{"s" if review != 1 else ""}'
    return section('money', verdict=v, state='live', source='business', counts=counts, last_activity=last,
                   reason=why)


def _team(conn, now):
    n, last = _live(conn, 'person')
    # unknown is never counted as measured: only active === true is active; a missing/null field is `active_unknown`
    active = _count_where(conn, 'person', "json_extract(data, '$.active') = 1")
    unknown = _count_where(conn, 'person', "json_extract(data, '$.active') IS NULL")
    counts = {'people': n, 'active': active, 'active_unknown': unknown}
    if not n:
        return section('team', verdict='unknown', state='empty', source='business',
                       reason='No team members recorded yet', counts=counts)
    return section('team', verdict='ok', state='live', source='business', counts=counts, last_activity=last,
                   reason=f'{active} active team member{"s" if active != 1 else ""}'
                          + (f', {unknown} not set' if unknown else ''))


def _inventory(conn, now):
    n_prod, last_prod = _live(conn, 'product')
    n_mv, last_mv = _live(conn, 'stock_move')
    # unknown is never counted as measured: only active === true is active; a missing/null field is `products_unknown`
    active = _count_where(conn, 'product', "json_extract(data, '$.active') = 1")
    unknown = _count_where(conn, 'product', "json_extract(data, '$.active') IS NULL")
    since30 = (now - timedelta(days=30)).date().isoformat()
    counts = {'products': n_prod, 'products_active': active, 'products_unknown': unknown, 'stock_moves': n_mv,
              'stock_moves_30d': _count_where(conn, 'stock_move', "COALESCE(json_extract(data, '$.date'), "
                                                                  "substr(created_at, 1, 10)) >= ?", (since30,))}
    if not (n_prod or n_mv):
        return section('inventory', verdict='unknown', state='empty', source='business',
                       reason='No products or stock moves recorded yet', counts=counts)
    return section('inventory', verdict='ok', state='live', source='business', counts=counts,
                   last_activity=_newest(last_prod, last_mv),
                   reason=f'{active} active product{"s" if active != 1 else ""}'
                          + (f', {unknown} not set' if unknown else '') + f', {counts["stock_moves_30d"]} stock '
                          f'move{"s" if counts["stock_moves_30d"] != 1 else ""} in 30 days '
                          '(low-stock is not computed yet)')


def _ads_work(store):
    """pack:ads counts (owner requests, updates, go-live steps) when this business turned the pack on; else None."""
    try:
        if not store.pack_enabled('ads'):
            return None
        from services.biz.packs import ads as _ads_pack
        b = _ads_pack.board(store)
    except Exception:          # never let the optional pack break the summary; say it could not be counted
        return {'unknown': True}
    L = b['lists']
    return {'settings': b['config']['exists'], 'owner_requests_open': L['owner_requests']['open'],
            'owner_requests': L['owner_requests']['total'], 'updates_open': L['ads_update']['open'],
            'go_live_done': L['ads_go_live_step']['done'], 'go_live_steps': L['ads_go_live_step']['total'],
            'tests': L['ads_experiment']['total']}


LOCAL = (('customers', _customers), ('jobs', _jobs), ('money', _money), ('team', _team), ('inventory', _inventory))


# ── read-through sections (the platform service) ─────────────────────────────
def platform_base():
    """Where the platform service answers for this container, or None when it is switched off.

    BIZ_PLATFORM_API_URL overrides (tests, a non-docker install); 'off' disables. Otherwise the
    container's own default-route gateway (read at call time, never a fixed bridge address).
    """
    raw = os.getenv('BIZ_PLATFORM_API_URL', '').strip()
    if raw.lower() in ('off', 'none', '0'):
        return None
    if raw:
        return raw.rstrip('/')
    from services.host_broker import default_gateway
    gw = default_gateway()
    return f'http://{gw}:{PLATFORM_PORT}' if gw else None


class Unreachable(Exception):
    def __init__(self, why):
        super().__init__(why)
        self.why = why


def _get(base, path, tenant):
    req = urllib.request.Request(base + path, headers={'X-Tenant': tenant, 'User-Agent': 'jambot-biz-hub/1',
                                                       'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=PLATFORM_TIMEOUT_S) as r:      # noqa: S310 (fixed base)
            body = r.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise Unreachable(f'the platform service refused this server ({e.code})')
        raise Unreachable(f'the platform service answered {e.code}')
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, 'reason', e)
        raise Unreachable('the platform service could not be reached from this server'
                          + (' (timed out)' if 'timed out' in str(reason) else ''))
    try:
        return json.loads(body)
    except ValueError:
        raise Unreachable('the platform service answered something that is not JSON')


def _cached(key, fn):
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < PLATFORM_CACHE_S:
            return hit[1]
    val = fn()
    with _cache_lock:
        _cache[key] = (now, val)
    return val


def clear_cache():
    with _cache_lock:
        _cache.clear()


def _unknown(name, why, state='unreachable'):
    return section(name, verdict='unknown', state=state, source='platform', reason=why)


def _leads(base, tenant, now):
    try:
        st = _get(base, '/api/leads/stats?exclude_test=true', tenant)
        newest = _get(base, '/api/leads?exclude_test=true&limit=1', tenant)
    except Unreachable as e:
        return _unknown('leads', f'Leads unknown: {e.why}')
    s = st.get('stats') if isinstance(st, dict) else None
    if not isinstance(s, dict) or not isinstance(s.get('total'), int):
        return _unknown('leads', 'Leads unknown: the lead system answered without a count')
    counts = {k: s.get(k) for k in ('total', 'new_count', 'contacted', 'quoted', 'won', 'lost', 'spam')
              if isinstance(s.get(k), int)}
    counts['new'] = counts.pop('new_count', 0)
    rows = newest.get('leads') if isinstance(newest, dict) else None
    last = _newest(*[(rows[0] or {}).get(k) for k in ('created_at', 'received_at', 'updated_at')]) \
        if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
    real = counts['total'] - counts.get('spam', 0)
    if not real:
        return section('leads', verdict='unknown', state='empty', source='platform', counts=counts,
                       last_activity=last, reason='The lead system has no leads for this business yet')
    if counts['new']:
        return section('leads', verdict='warn', state='live', source='platform', counts=counts, last_activity=last,
                       reason=f'{counts["new"]} new lead{"s" if counts["new"] != 1 else ""} not contacted yet')
    return section('leads', verdict='ok', state='live', source='platform', counts=counts, last_activity=last,
                   reason=f'{real} lead{"s" if real != 1 else ""}, none waiting')


_DOMAIN_LIKE_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$')


def _site_section(base, tenant, seo_domains):
    """Per-tenant Website section from :6350/api/websites/available + SEO domains.

    Always honest (zero fake green):
      * Published domain(s) in catalog -> state=live, verdict=ok (explicitly notes uptime is not polled)
      * Static site dir(s) in workspace only, no published domain -> state=live, verdict=warn
      * Domain on file via SEO only, no website catalog folder -> state=live, verdict=warn
      * Nothing configured -> state=empty, verdict=unknown
      * Platform endpoint absent/404 -> honest fallback (not_built when SEO domains exist, else empty)
      * Cross-tenant answer -> refused (state=unreachable, verdict=unknown)
    """
    try:
        avail = _get(base, '/api/websites/available', tenant)
    except Unreachable:
        if seo_domains:
            return section('site', verdict='unknown', state='not_built', source='platform',
                           counts={'domains': len(seo_domains)}, domains=seo_domains,
                           reason='Website on file; whether it is up is not measured by this backend yet')
        return section('site', verdict='unknown', state='empty', source='platform', counts={'domains': 0},
                       domains=[], reason='No website configured yet')

    if not isinstance(avail, dict) or not isinstance(avail.get('websites'), list):
        return _unknown('site', 'Website unknown: the website catalog answered without a site list')
    if avail.get('tenant') and avail.get('tenant') != tenant:
        return _unknown('site', 'Website unknown: the website catalog answered for another business (refused)')

    raw_sites = [w for w in avail['websites'] if isinstance(w, dict)]
    workspace_sites = []
    published_domains = set()
    with_ai = 0
    with_topical_map = 0
    for w in raw_sites:
        folder = str(w.get('folder') or w.get('domain') or w.get('name') or '').strip()
        dom = str(w.get('domain') or '').strip().lower()
        if not folder and not dom:
            continue
        if w.get('hasAI') is True:
            with_ai += 1
        if w.get('hasTopicalMap') is True:
            with_topical_map += 1
        if dom and _DOMAIN_LIKE_RE.match(dom):
            published_domains.add(dom)
        elif folder and _DOMAIN_LIKE_RE.match(folder.lower()):
            published_domains.add(folder.lower())
        if w.get('source') == 'workspace' or (not w.get('external') and not dom):
            workspace_sites.append(folder)

    pub_sorted = sorted(published_domains)
    all_domains = sorted(set(seo_domains) | published_domains)
    counts = {
        'sites': len(raw_sites),
        'workspace_sites': len(workspace_sites),
        'domains': len(all_domains),
        'published_domains': len(pub_sorted),
        'with_ai': with_ai,
        'with_topical_map': with_topical_map,
    }

    if pub_sorted:
        primary = pub_sorted[0]
        extra_ws = (f', {len(workspace_sites)} static site dir{"s" if len(workspace_sites) != 1 else ""}'
                    if workspace_sites else '')
        return section(
            'site', verdict='ok', state='live', source='platform', counts=counts,
            domains=all_domains, published_domains=pub_sorted, primary_url=f'https://{primary}',
            reason=f'{len(pub_sorted)} published domain{"s" if len(pub_sorted) != 1 else ""} configured '
                   f'({primary}){extra_ws}; live uptime is not polled here',
        )
    if workspace_sites:
        return section(
            'site', verdict='warn', state='live', source='platform', counts=counts,
            domains=all_domains, published_domains=pub_sorted, primary_url=None,
            reason=f'{len(workspace_sites)} static site dir{"s" if len(workspace_sites) != 1 else ""} in workspace; '
                   'no published domain configured yet',
        )
    if all_domains:
        return section(
            'site', verdict='warn', state='live', source='platform', counts=counts,
            domains=all_domains, published_domains=pub_sorted, primary_url=f'https://{all_domains[0]}',
            reason=f'Domain on file via SEO ({all_domains[0]}); no site folder in website catalog yet',
        )
    return section(
        'site', verdict='unknown', state='empty', source='platform', counts=counts,
        domains=[], published_domains=[], primary_url=None, reason='No website configured yet',
    )


def _seo_and_site(base, tenant, now):
    try:
        proj = _get(base, '/api/seo/projects', tenant)
        rep = _get(base, '/api/seo/reports', tenant)
    except Unreachable as e:
        return (_unknown('seo', f'SEO unknown: {e.why}'),
                _unknown('site', f'Website unknown: {e.why}'))
    if not (isinstance(proj, dict) and isinstance(proj.get('projects'), list)
            and isinstance(rep, dict) and isinstance(rep.get('reports'), list)):
        # an answer without its lists is not a measured "no SEO yet"
        return (_unknown('seo', 'SEO unknown: the SEO service answered without its project and report lists'),
                _site_section(base, tenant, []))
    projects = [p for p in (proj.get('projects') if isinstance(proj, dict) else None) or [] if isinstance(p, dict)]
    reports = [r for r in (rep.get('reports') if isinstance(rep, dict) else None) or [] if isinstance(r, dict)]
    domains = sorted({str(x.get('domain')).strip().lower() for x in projects + reports
                      if isinstance(x.get('domain'), str) and x.get('domain').strip()})
    last = _newest(*[r.get('generatedAt') for r in reports])
    counts = {'projects': len(projects), 'reports': len(reports), 'domains': len(domains)}
    if not projects and not reports:
        seo = section('seo', verdict='unknown', state='empty', source='platform', counts=counts,
                      reason='No SEO project set up yet')
    elif not reports:
        seo = section('seo', verdict='warn', state='live', source='platform', counts=counts,
                      reason='An SEO project exists but no report has been made yet')
    else:
        age = (now - _parse_ts(last)).days if last else None
        if age is not None and age > SEO_STALE_DAYS:
            seo = section('seo', verdict='warn', state='live', source='platform', counts=counts, last_activity=last,
                          reason=f'Newest SEO report is {age} days old')
        else:
            seo = section('seo', verdict='ok', state='live', source='platform', counts=counts, last_activity=last,
                          reason=f'{len(reports)} SEO report{"s" if len(reports) != 1 else ""}, newest '
                                 f'{age if age is not None else "?"} days old')
    seo['domains'] = domains          # the Home refresh (services/biz/home_refresh.py) snapshots this list
    site = _site_section(base, tenant, domains)
    return seo, site


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v not in (float('inf'), float('-inf')) else None


def _ads(base, tenant, now, *, meta=None):
    """The ads section from the platform ads store. Every number is the store's; none is guessed.

    meta = an /api/ads/v1/meta answer the caller already read (the Home refresh), else read here."""
    if meta is None:
        try:
            meta = _get(base, '/api/ads/v1/meta', tenant)
        except Unreachable as e:
            return _unknown('ads', f'Advertising unknown: {e.why}')
    if not isinstance(meta, dict) or not isinstance(meta.get('tables'), list):
        return _unknown('ads', 'Advertising unknown: the ads store answered without its tables')
    if meta.get('tenant') != tenant:
        # the store must answer for THIS business; anything else is refused, never shown (jail cell)
        return _unknown('ads', 'Advertising unknown: the ads store answered for another business (refused)')
    tables = {t.get('table'): t for t in meta['tables'] if isinstance(t, dict)}
    rows_now = sum(int(t.get('rows_current') or 0) for t in tables.values() if isinstance(t.get('rows_current'), int))
    run = meta.get('last_run') if isinstance(meta.get('last_run'), dict) else None
    if not rows_now and not run:
        return section('ads', verdict='unknown', state='empty', source='platform', counts={},
                       reason='No ad account is connected to this business yet')
    camp = tables.get('campaigns') or {}
    counts = {'campaigns': camp.get('rows_current') if isinstance(camp.get('rows_current'), int) else None,
              'last_run_status': run.get('status') if run else None,
              'window_from': run.get('window_from') if run else None,
              'window_to': run.get('window_to') if run else None}
    last = _newest(*[t.get('newest_as_of') for t in tables.values()], (run or {}).get('finished_at'))
    try:
        cs = _get(base, f'/api/ads/v1/tables/campaigns?limit={ADS_READ_LIMIT}', tenant)
        if cs.get('tenant') != tenant:
            raise Unreachable('the ads store answered for another business (refused)')
        crow = [r for r in (cs.get('rows') or []) if isinstance(r, dict)]
        if isinstance(cs.get('total'), int) and cs['total'] == len(crow):
            counts['campaigns_enabled'] = sum(1 for r in crow if r.get('status') == 'ENABLED')
        wf, wt = counts['window_from'], counts['window_to']
        if wf and wt:
            d = _get(base, f'/api/ads/v1/tables/campaign_by_date?from={wf}&to={wt}&limit={ADS_READ_LIMIT}', tenant)
            if d.get('tenant') != tenant:
                raise Unreachable('the ads store answered for another business (refused)')
            drow = [r for r in (d.get('rows') or []) if isinstance(r, dict)]
            if isinstance(d.get('total'), int) and d['total'] == len(drow):      # the whole window, or no sums at all
                def total(k):
                    vals = [_num(r.get(k)) for r in drow]
                    return None if any(v is None for v in vals) and vals else sum(v for v in vals if v is not None)
                cost = total('cost_micros')
                counts.update({'spend': round(cost / 1_000_000, 2) if cost is not None else None,
                               'clicks': total('clicks'), 'impressions': total('impressions'),
                               'conversions_google': (round(total('conversions'), 2)
                                                      if total('conversions') is not None else None)})
    except Unreachable as e:
        return _unknown('ads', f'Advertising unknown: {e.why}')
    except (AttributeError, TypeError, ValueError):
        return _unknown('ads', 'Advertising unknown: the ads store answered something unexpected')
    fin = _parse_ts((run or {}).get('finished_at') or (run or {}).get('started_at'))
    age = (now - fin).days if fin else None
    status = counts['last_run_status']
    if status == 'failed':
        v, why = 'bad', 'The last ads data pull failed'
    elif status == 'running' and age is not None and age >= 1:
        v, why = 'warn', 'The last ads data pull never finished'
    elif age is None:
        v, why = 'warn', 'Ad numbers are on file but when they were last read is not known'
    elif age > ADS_STALE_DAYS:
        v, why = 'warn', f'Ad numbers are {age} days old'
    elif status == 'partial':
        v, why = 'warn', 'The last ads data pull was only partly read'
    else:
        v = 'ok'
        if counts.get('spend') is not None:
            why = (f'{counts["spend"]:,.2f} spent (account currency), {counts["clicks"]} clicks in the last pull\'s window '
                   f'({counts["window_from"]} to {counts["window_to"]}); conversions are Google-counted, not booked jobs')
        else:
            why = 'Ad account read today; spend for the window is not available'
    return section('ads', verdict=v, state='live', source='platform', counts=counts, last_activity=last, reason=why,
                   guard=_ads_guard(meta))


_GUARD_MONEY = ('daily_budget_ceiling_micros', 'max_cpc_micros', 'monthly_cap_micros', 'weekly_cap_per_campaign_micros')
_WEEKDAYS = ('MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN')
# the host BUDGET GUARD (operator-repo scripts/ads/ads-budget-guard.py, 2026-12-07, NEWBORN): it ACTS spend-reducing only
# (lowers daily budgets to pace, pauses at the cap). Its states, as the store passes them in /meta budget_guard:
_BG_STATES = ('no_cap', 'ok', 'over_pace_lowered', 'campaigns_paused', 'cap_reached_paused', 'all_paused', 'killed',
              'cannot_tell', 'action_failed', 'action_unverified')
_BG_INTS = ('mtd_cost_micros', 'today_cost_micros', 'monthly_cap_micros', 'weekly_cap_per_campaign_micros',
            'remaining_micros', 'expected_by_now_micros', 'projected_month_micros', 'scheduled_days_left',
            'scheduled_days_in_month', 'enabled_campaigns', 'enabled_daily_budgets_micros')
_GUARD_NUMBERS = ('month', 'through', 'days_elapsed', 'days_in_month', 'mtd_cost_micros', 'projected_month_micros',
                  'enabled_campaigns', 'enabled_daily_budgets_micros', 'monthly_limit_micros', 'monthly_limit_source',
                  'account_timezone')


def _ads_guard(meta):
    """The money rails for the Hub's ceiling + spend tiles (2026-12-07): the per-account limits (Mike's numbers, from
    the platform ads registry) and the host spend watcher's last verdict, exactly as the store gives them for THIS
    business (the caller already refused an answer for another one). None when the store predates them. Advisory
    [probation]: a tile shows it, nothing here gates anything."""
    lim, sw, bg = meta.get('limits'), meta.get('spend_watch'), meta.get('budget_guard')
    if not isinstance(lim, dict) and not isinstance(sw, dict) and not isinstance(bg, dict):
        return None
    out = {'limits': None, 'spend_watch': None, 'budget_guard': _budget_guard(bg)}
    if isinstance(lim, dict):
        vals = {k: (lim.get(k) if isinstance(lim.get(k), int) and not isinstance(lim.get(k), bool) else None)
                for k in _GUARD_MONEY}
        sd = lim.get('schedule_days')
        out['limits'] = {**vals, 'set': any(v is not None for v in vals.values()),
                         'schedule_days': ([d for d in sd if d in _WEEKDAYS][:7] if isinstance(sd, list) else None),
                         'off_switch': lim.get('off_switch') if lim.get('off_switch') in ('dry_run', 'live') else None,
                         'error': bool(lim.get('error'))}
    if isinstance(sw, dict) and sw.get('verdict') in ('PASS', 'FIRE', 'CANNOT-TELL'):
        nums = sw.get('numbers') if isinstance(sw.get('numbers'), dict) else {}
        out['spend_watch'] = {
            'verdict': sw['verdict'], 'ts': sw.get('ts'), 'why': str(sw.get('why') or '')[:600],
            'findings': [{'code': str(f.get('code'))[:40], 'level': f.get('level') if f.get('level') in ('stop', 'warn')
                          else 'warn', 'text': str(f.get('text') or '')[:400]}
                         for f in (sw.get('findings') or [])[:10] if isinstance(f, dict)],
            'numbers': {k: nums.get(k) for k in _GUARD_NUMBERS if k in nums},
            'probation': True}
    return out


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _budget_guard(bg):
    """The budget guard card for THIS business: state, cap, month-to-date vs cap (pace bar numbers), last action and
    whether the kill switch is on. None when the guard has not run for this business. Only known fields pass; a
    missing cap is state 'no_cap' with cap_set False (the card shows it loudly)."""
    if not isinstance(bg, dict) or bg.get('state') not in _BG_STATES:
        return None
    nums = bg.get('numbers') if isinstance(bg.get('numbers'), dict) else {}
    caps = bg.get('caps') if isinstance(bg.get('caps'), dict) else {}
    la = bg.get('last_action') if isinstance(bg.get('last_action'), dict) else None
    out = {
        'state': bg['state'], 'ts': str(bg.get('ts') or '')[:30] or None, 'headline': str(bg.get('headline') or '')[:300],
        'cap_set': bg.get('cap_set') is True,
        'caps': {'monthly_cap_micros': _int(caps.get('monthly_cap_micros')),
                 'weekly_cap_per_campaign_micros': _int(caps.get('weekly_cap_per_campaign_micros')),
                 'daily_ceiling_micros': _int(caps.get('daily_ceiling_micros')),
                 'schedule_days': ([d for d in caps['schedule_days'] if d in _WEEKDAYS][:7]
                                   if isinstance(caps.get('schedule_days'), list) else None)},
        'numbers': {**{k: _int(nums.get(k)) for k in _BG_INTS if k in nums},
                    **{k: str(nums[k])[:10] for k in ('month', 'today', 'week_start') if nums.get(k)},
                    **({'pct_of_cap': nums['pct_of_cap']} if isinstance(nums.get('pct_of_cap'), (int, float))
                       and not isinstance(nums.get('pct_of_cap'), bool) else {}),
                    'week': [{'campaign_id': str(c.get('campaign_id'))[:24], 'name': str(c.get('name') or '')[:120],
                              'status': str(c.get('status') or '')[:20], 'wtd_cost_micros': _int(c.get('wtd_cost_micros'))}
                             for c in (nums.get('week') or [])[:20] if isinstance(c, dict)]},
        'last_action': None,
        'kill_switch_on': bool((bg.get('kill_switch') or {}).get('active')) if isinstance(bg.get('kill_switch'), dict)
        else False,
        'findings': [{'code': str(f.get('code'))[:40], 'level': f.get('level') if f.get('level') in ('stop', 'warn')
                      else 'warn', 'text': str(f.get('text') or '')[:400]}
                     for f in (bg.get('findings') or [])[:10] if isinstance(f, dict)],
        'probation': True}
    if la:
        out['last_action'] = {
            'kind': la.get('kind') if la.get('kind') in ('lower_budgets', 'pause_all', 'pause_campaigns') else None,
            'at': str(la.get('at') or '')[:30] or None, 'reason': str(la.get('reason') or '')[:400],
            'applied': la.get('applied') is True, 'verified': la.get('verified') is True,
            'ops': [{'label': str(o.get('label') or '')[:120], 'op': o.get('op') if o.get('op') in
                     ('campaign_budget_decrease', 'campaign_pause') else None,
                     'from': o.get('from') if isinstance(o.get('from'), (int, str)) else None,
                     'to': o.get('to') if isinstance(o.get('to'), (int, str)) else None}
                    for o in (la.get('ops') or [])[:20] if isinstance(o, dict)]}
    return out


def read_through(tenant, now, *, sandbox=None):
    if sandbox:
        why = 'Not shown in a dev sandbox: sandbox data is fake and the real {} belong to the dev server'
        return {'leads': _unknown('leads', why.format('leads'), 'sandbox'),
                'seo': _unknown('seo', why.format('SEO reports'), 'sandbox'),
                'site': _unknown('site', why.format('site records'), 'sandbox'),
                'ads': _unknown('ads', why.format('ad numbers'), 'sandbox')}
    base = platform_base()
    if not base:
        why = 'the platform service is not connected to this server'
        return {'leads': _unknown('leads', f'Leads unknown: {why}'), 'seo': _unknown('seo', f'SEO unknown: {why}'),
                'site': _unknown('site', f'Website unknown: {why}'),
                'ads': _unknown('ads', f'Advertising unknown: {why}')}

    def run():
        with ThreadPoolExecutor(max_workers=3) as ex:
            f_leads = ex.submit(_leads, base, tenant, now)
            f_seo = ex.submit(_seo_and_site, base, tenant, now)
            f_ads = ex.submit(_ads, base, tenant, now)
            seo, site = f_seo.result()
            return {'leads': f_leads.result(), 'seo': seo, 'site': site, 'ads': f_ads.result()}

    return _cached((base, tenant), run)


# ── the summary ──────────────────────────────────────────────────────────────
def summary(store, *, sandbox=None, now=None, company_only=False, viewer_zone=None) -> dict:
    now = now or datetime.now(timezone.utc)
    sections = {}
    with store._read() as conn:
        if company_only:
            from services.biz import home
            home.require_owner(conn, store.tenant)
        local_now = now.astimezone(rules.zone_for(conn, viewer_zone))     # "today" is the business's day
        for name, fn in LOCAL:
            sections[name] = fn(conn, local_now)
        if company_only:
            home.populate(conn, store, sections, now, sandbox=sandbox)
    if not company_only:
        sections.update(read_through(store.tenant, now, sandbox=sandbox))
    work = _ads_work(store)
    if work is not None:
        sections['ads'] = dict(sections['ads'], work=work)
    judged = [(n, s) for n, s in sections.items() if s['verdict'] != 'unknown']
    if judged:
        worst = max(judged, key=lambda ns: _RANK[ns[1]['verdict']])
        overall = {'verdict': worst[1]['verdict'],
                   'reason': ('Everything measured looks fine' if worst[1]['verdict'] == 'ok'
                              else f'{worst[1]["label"]}: {worst[1]["reason"]}')}
    else:
        overall = {'verdict': 'unknown', 'reason': 'Nothing measured yet'}
    order = list(SECTIONS) + [n for n in sections if n not in SECTIONS]
    overall['unknown_sections'] = [n for n in order if sections[n]['verdict'] == 'unknown']
    if company_only and overall['verdict'] == 'ok' and overall['unknown_sections']:
        overall['reason'] = 'Some parts of your business are still waiting for an update'
    from services.biz import BIZ_API, BIZ_ENGINE_VERSION
    return {
        'hub': HUB_VERSION, 'api': BIZ_API, 'engine': BIZ_ENGINE_VERSION,
        'tenant': store.tenant, 'sandbox': sandbox, 'generated_at': _iso(now),
        'mode': 'read-only' if store.read_only else 'read-write',
        'overall': overall, 'order': order, 'sections': {n: sections[n] for n in order},
    }

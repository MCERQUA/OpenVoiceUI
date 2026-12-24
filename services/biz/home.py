"""Home projections over one authenticated company database.

The writer stores last-good aggregates at fixed, versioned meta keys. No HTTP
fallback, raw lead rows, secret material, or browser-provided owner is used.
Business records carry a last-change time. Snapshots carry a source sync time.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from services.biz import hub

SNAPSHOTS = ('leads', 'seo', 'site', 'ads', 'crm', 'course')
# Two missed half-hour updates. Keep the figure visible and date it.
STALE_AFTER = timedelta(hours=1)
CLOCK = '%Y-%m-%dT%H:%M:%SZ'


def _require(condition):
    if not condition:
        raise ValueError('Invalid company snapshot')


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        _require(key not in obj)
        obj[key] = value
    return obj


def require_owner(conn, tenant):
    """Fail closed on a mismatched restore before computing company totals."""
    row = conn.execute("SELECT value FROM meta WHERE key='tenant'").fetchone()
    if (not tenant or not row or row[0] != tenant or conn.execute(
            "SELECT 1 FROM records WHERE tenant IS NOT ? LIMIT 1", (tenant,)).fetchone()):
        from services.biz.schema import SchemaError
        raise SchemaError(503, 'biz_tenant_mismatch', 'Company data could not be verified')


def _check_nested_owner(payload, tenant):
    pending = [payload]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            _require(item.get('tenant', tenant) == tenant and item.get('owner_tenant', tenant) == tenant)
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


def _stamp(s):
    _require(isinstance(s, str))
    dt = datetime.strptime(s, CLOCK).replace(tzinfo=timezone.utc)
    _require(dt.strftime(CLOCK) == s)
    return dt


def _counts(payload, *keys):
    counts = payload['counts']
    _require(isinstance(counts, dict) and counts.keys() == set(keys))
    _require(all(type(n) is int and 0 <= n <= 2**53 - 1 for n in counts.values()))
    return counts


def _domains(payload, name, size):
    rows = payload[name]
    _require(isinstance(rows, list) and len(rows) == size)
    _require(all(isinstance(d, str) and len(d) <= 253 and hub._DOMAIN_LIKE_RE.fullmatch(d) for d in rows))
    _require(len(set(rows)) == size)
    return rows


def _section(name, reason, counts, verdict='ok', **extra):
    return hub.section(name, state='live', verdict=verdict, reason=reason, counts=counts,
                       source='snapshot', **extra)


def _plan(payload):
    if payload['next'] is None:          # the course answered that this business has none yet
        _require(payload['counts'] == {})
        return hub.section('course', state='empty', verdict='unknown', reason='No course is set up for this business',
                           counts={}, source='snapshot')
    counts = _counts(payload, 'awaiting_client')
    plan = payload['next']
    _require(isinstance(plan, dict) and set(plan) == {'progress', 'client_actions', 'recent_events'})
    progress = plan['progress']
    _require(isinstance(progress, dict) and set(progress) == {'modules', 'overall_pct'})
    modules = progress['modules']
    _require(isinstance(modules, dict) and modules)
    seen = set()
    for name, row in modules.items():
        _require(re.fullmatch(r'm[0-9]{1,3}', name) and set(row) == {'awaiting_client', 'pct', 'recurring'})
        _require(type(row['awaiting_client']) is int and row['awaiting_client'] >= 0)
        _require(type(row['recurring']) is bool)
    for value in [progress['overall_pct'], *(m['pct'] for m in modules.values())]:
        _require(value is None or (type(value) in (int, float) and 0 <= value <= 100))
    waiting = counts['awaiting_client']
    _require(sum(m['awaiting_client'] for m in modules.values()) == waiting)
    actions = plan['client_actions']
    _require(isinstance(actions, list) and len(actions) == min(waiting, 2))
    remaining = {key: row['awaiting_client'] for key, row in modules.items()}
    for item in actions:
        _require(isinstance(item, dict) and set(item) == {'id', 'title', 'why', 'module', 'updated_at'})
        _require(all(isinstance(item[k], str) for k in ('id', 'title', 'why', 'updated_at')))
        _require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,99}', item['id']) and item['id'] not in seen)
        seen.add(item['id'])
        module = item['module']
        _require(isinstance(module, dict) and set(module) == {'id', 'title'} and module['id'] in modules)
        _require(isinstance(module['title'], str) and item['title'].strip())
        _require(remaining[module['id']] > 0)
        remaining[module['id']] -= 1
    events = plan['recent_events']
    _require(isinstance(events, list) and len(events) <= 20)
    for row in events:
        _require(isinstance(row, dict) and set(row) <= {'title', 'item', 'to', 'type', 'at'})
        _require(all(isinstance(v, str) and len(v) <= 240 for v in row.values()))
    return _section('course', f'{waiting} steps waiting for you' if waiting else 'No plan steps waiting',
                    counts, 'warn' if waiting else 'ok', next=plan)


def _from_payload(name, payload, now):
    if name == 'course':
        return _plan(payload)
    if name == 'crm':
        c = _counts(payload, 'contacts', 'open_deals')
        return _section(name, f'{c["contacts"]} contacts, {c["open_deals"]} open opportunities', c)
    last = payload.get('last_activity')
    if last is not None:
        _require(_stamp(last) <= now)
    if name == 'leads':
        c = _counts(payload, 'total', 'new', 'contacted', 'quoted', 'won', 'lost', 'spam')
        _require(sum(v for k, v in c.items() if k != 'total') <= c['total'])
        n = c['new']
        reason = f'{n} new lead{"s" if n != 1 else ""} awaiting contact' if n else 'No new leads waiting'
        return _section(name, reason, c, 'warn' if n else 'ok', last_activity=last)
    if name == 'seo':
        c = _counts(payload, 'projects', 'reports', 'domains')
        domains = _domains(payload, 'domains', c['domains'])
        n = c['reports']
        age = (now - _stamp(last)).days if last else None
        if not n:
            why = 'No reports available yet'
        elif age is None:
            why = 'Report date unavailable'
        else:
            why = 'Report updated today' if age == 0 else f'Latest report {age} day{"s" if age != 1 else ""} ago'
        warn = bool(n and (age is None or age > hub.SEO_STALE_DAYS) or (c['projects'] and not n))
        return _section(name, why, c, 'warn' if warn else 'ok', last_activity=last, domains=domains)
    if name == 'site':
        c = _counts(payload, 'sites', 'workspace_sites', 'domains', 'published_domains', 'with_ai', 'with_topical_map')
        domains = _domains(payload, 'domains', c['domains'])
        published = _domains(payload, 'published_domains', c['published_domains'])
        _require(set(published) <= set(domains))
        why = (f'{len(published)} published domain{"s" if len(published) != 1 else ""} on file'
               if published else 'No published domain on file')
        return _section(name, why, c, 'ok' if published else 'warn', domains=domains,
                        primary_url=f'https://{published[0]}' if published else None)
    _require(name == 'ads')
    c = payload['counts']
    _require(isinstance(c, dict))
    if not c:
        return hub.section(name, state='empty', verdict='unknown', reason='No advertising activity on file',
                           source='snapshot')
    numbers = {'campaigns', 'campaigns_enabled', 'spend', 'clicks', 'impressions', 'conversions_google'}
    _require(set(c) <= numbers | {'window_from', 'window_to', 'last_run_status'})
    for k in numbers:
        _require(c.get(k) is None or hub._num(c[k]) is not None)
    for k in ('window_from', 'window_to'):
        if c.get(k) is not None:
            datetime.strptime(c[k], '%Y-%m-%d')
    run = payload['run_at']
    status = c['last_run_status']
    _require(status in ('ok', 'running', 'partial', 'failed', 'success', 'completed', None))
    if run is not None:
        _require(_stamp(run) <= now)
    age = (now - _stamp(run)).days if run else None
    if status == 'failed':
        verdict, why = 'bad', 'Last advertising update failed'
    elif age is None or age > hub.ADS_STALE_DAYS or status not in ('ok', 'success', 'completed'):
        verdict, why = 'warn', 'Advertising data needs a fresh update'
    else:
        verdict, why = 'ok', 'Advertising activity recorded'
    return _section(name, why, c, verdict, last_activity=last, guard=hub._ads_guard(payload.get('guard') or {}))


def snapshot(conn, tenant, name, now, *, sandbox=None):
    """Read exactly one envelope. A malformed source cannot suppress adjacent cards."""
    def unavailable(reason, state):
        return hub.section(name, state=state, verdict='unknown', reason=reason, source='snapshot',
                           as_of=None, stale=False)

    if sandbox:
        return unavailable('Company data stays outside this sandbox', 'sandbox')
    row = conn.execute('SELECT value FROM meta WHERE key=?', ('hub.snapshot.v1.' + name,)).fetchone()
    if not row:
        return unavailable('Waiting for the first verified update', 'not_built')
    try:
        data = json.loads(row[0], object_pairs_hook=_unique)
        _require(isinstance(data, dict) and set(data) == {'tenant', 'section', 'as_of', 'payload'})
        _require(data['tenant'] == tenant and data['section'] == name)
        fields = {
            'crm': {'counts'}, 'course': {'counts', 'next'},
            'leads': {'counts', 'last_activity'}, 'seo': {'counts', 'domains', 'last_activity'},
            'site': {'counts', 'domains', 'published_domains'},
            'ads': {'counts', 'guard', 'run_at', 'last_activity'},
        }
        _require(isinstance(data['payload'], dict) and set(data['payload']) == fields[name])
        _check_nested_owner(data['payload'], tenant)
        at = _stamp(data['as_of'])
        _require(at <= now)
        value = _from_payload(name, data['payload'], now)
        stale = now - at > STALE_AFTER
        value.update(as_of=data['as_of'], stale=stale)
        if stale and value['verdict'] == 'ok':
            value['verdict'] = 'warn'
        return value
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError, RecursionError):
        return unavailable('The saved update could not be verified', 'unreachable')


def _by_state(conn, name, collection, field, waiting, label):
    total, last = hub._live(conn, collection)
    where, args = hub._in(field, waiting)
    pending = hub._count_where(conn, collection, where, args)
    counts = {'posts': total, 'awaiting_approval': pending}
    if name == 'support':
        closed = hub._count_where(conn, collection, "json_extract(data, '$.status') IN ('closed','resolved','done')")
        urgent = hub._count_where(conn, collection, f"({where}) AND json_extract(data,'$.priority') IN "
                                  "('urgent','critical','high')", args)
        counts = {'total': total, 'open': pending, 'closed': closed, 'urgent': urgent}
    why = f'{pending} {label}'
    verdict = 'warn' if pending else 'ok'
    if name == 'support' and counts['closed'] + pending != total:
        why = f'{pending} open, other tickets need a status check'
        verdict = 'warn'
    return hub.section(name, state='live' if total else 'empty', verdict=verdict if total else 'unknown',
                       source='business', counts=counts, last_activity=last, reason=why if total else 'No records yet')


def _money_review(conn, section):
    # There is no authoritative balance field in a partial invoice. A recorded
    # payment linked to a still-open invoice also makes its face value unsafe.
    review = conn.execute("""
        SELECT COUNT(*) FROM records AS i
        WHERE i.collection='invoice' AND i.archived_at IS NULL AND (
            COALESCE(json_extract(i.data, '$.status'), '') NOT IN ('draft','sent','overdue','paid','void')
            OR (json_extract(i.data, '$.status') IN ('sent','overdue') AND (
                COALESCE(json_type(i.data, '$.amount'), '') NOT IN ('integer','real')
                OR json_extract(i.data, '$.amount') < 0
                OR (i.tenant, i.id) IN (
                    SELECT p.tenant, json_extract(p.data, '$.invoice_id')
                    FROM records AS p WHERE p.collection='payment' AND p.archived_at IS NULL
                )
            )))
    """).fetchone()[0]
    section['counts']['invoices_review'] = review
    if review:
        section['counts'].update(invoices_unpaid_value=None, invoices_overdue_value=None)
        section.update(verdict='bad' if section['verdict'] == 'bad' else 'warn',
                       reason=f'Check the balance on {review} invoice{"s" if review != 1 else ""}')


# Counts the menu needs: a page backed by one of these stands in front only when it holds something.
_MENU_COUNTS = (('money', 'cost_entries', 'cost_entry'), ('money', 'tax_filings', 'tax_filing'),
                ('jobs', 'events', 'event'), ('team', 'messages', 'team_message'),
                ('team', 'time_entries', 'time_entry'))


def _support_from_slice(store, records):
    """Home counts the same requests the Support page lists. With nothing published, the business's own ticket
    records stand; a list that is there but cannot be trusted is unknown, never zero."""
    from services.biz import support_tickets
    status, payload, _ = support_tickets.read_support_tickets(store)
    if status == 'missing':
        return records
    if status != 'ok':
        return hub.section('support', state='unreachable', verdict='unknown', source='business',
                           reason='Support requests could not be read')
    counts = dict(payload['counts'])
    total, waiting = counts['total'], counts['open']
    return hub.section('support', state='live' if total else 'empty', source='business', counts=counts,
                       verdict='unknown' if not total else 'warn' if waiting else 'ok',
                       reason=f'{waiting} open requests' if total else 'No records yet',
                       last_activity=_clock_or_none(payload.get('as_of')))


def _clock_or_none(value):
    dt = hub._parse_ts(value) if value else None
    return dt.astimezone(timezone.utc).strftime(CLOCK) if dt else None


def populate(conn, store, sections, now, *, sandbox=None):
    customers = sections['customers']
    suppliers = hub._count_where(conn, 'contact', "json_extract(data, '$.type') IN ('vendor','supplier')")
    if suppliers:
        count = customers['counts']['customers'] - suppliers
        customers['counts'].update(customers=count, suppliers=suppliers)
        customers['reason'] = f'{count} customer records, excluding {suppliers} supplier or vendor records'
    _money_review(conn, sections['money'])
    for name, field, collection in _MENU_COUNTS:
        sections[name]['counts'][field] = hub._live(conn, collection)[0]
    sections['social'] = _by_state(conn, 'social', 'soc_post', 'state', ('awaiting_approval',), 'awaiting approval')
    sections['support'] = _by_state(conn, 'support', 'c_support_ticket', 'status',
                                    ('open', 'in_progress', 'pending', 'waiting'), 'open tickets')
    sections['support'] = _support_from_slice(store, sections['support'])
    for s in sections.values():
        s.update(as_of=s['last_activity'], stale=False)
    for name in SNAPSHOTS:
        sections[name] = snapshot(conn, store.tenant, name, now, sandbox=sandbox)


def plan_source(store, now, *, sandbox=None):
    """Reuse the feed's card IDs and action route. The source sends two preview rows at most."""
    from services.biz import feed
    with store._read() as conn:
        plan = snapshot(conn, store.tenant, 'course', now, sandbox=sandbox)
    if plan['state'] == 'empty':
        return feed._source('empty', plan['reason'], as_of=plan['as_of'], stale=plan['stale'])
    if not plan.get('next'):
        return feed._source('sandbox' if sandbox else 'unreachable', plan['reason'])
    cards = []
    for action in plan['next']['client_actions']:
        card = feed._card(stype='course', ref=f'{store.tenant}/{action["id"]}', kind='approval',
                          title=action['title'], body=action['why'], author='Your plan',
                          at=action['updated_at'] or None, status='open', needs_you=True, approvable=True,
                          url='/pages/brand-course.html')
        card['_item'] = action['id']
        cards.append(card)
    hidden = plan['counts']['awaiting_client'] - len(cards)
    return feed._source('live', plan['reason'], cards, as_of=plan['as_of'], stale=plan['stale'],
                        truncated=bool(hidden), needs_not_shown=hidden)

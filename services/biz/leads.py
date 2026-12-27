"""services/biz/leads.py — the core `lead` collection, read through to the platform lead system.

Design 4.3 + host ruling 2026-12-03 (client-backend design, end of section 15): leads live in the
platform lead system (:6350 /api/leads, Postgres, a `tenant` column) and are READ THROUGH, never copied.
Nothing in this module writes a lead into business.db: not a record, not an activity row with lead
content. The only local writes are the ones a person or agent asked for on convert: a `contact` and a
`job` in this business's own store, each carrying `lead_ref = "platform-leads:<id>"`.

Operations (all through routes/biz.py, never through BizStore.create/update, so no importer, pack or
internal caller can create a platform lead by accident):
  list     GET  /api/biz/v1/lead            where: status, lead_source (equality); limit <= 500; cursor = offset
  get      GET  /api/biz/v1/lead/<id>
  create   POST /api/biz/v1/lead            {data, source}; lead_source required (e.g. "permit")
  patch    PATCH /api/biz/v1/lead/<id>      If-Match: <version>; status and notes only (all the platform edits)
  convert  POST /api/biz/v1/lead/<id>/convert   creates contact + job here, then notes the lead upstream

Tenant scoping, three walls:
  1. identity: the tenant is JAMBOT_TENANT from the container env and must equal the store's
     meta.tenant (a dev sandbox, whose store tenant is <tenant>-sbx-<name>, is refused: its data is fake).
     No route takes a tenant; routes/biz.py refuses a request that names one.
  2. platform: the lead service binds the calling container (by source address) to its tenant and
     answers 403 for any other; every query it runs is WHERE tenant = <bound tenant>.
  3. answer check: every row that comes back must carry tenant == ours. One foreign row refuses the
     whole answer (list) or reads as not found (get); a PATCH or convert first reads the lead through
     this check, so it is never sent for a lead that is not this business's.

Upstream trouble (down, timeout, refusal, 5xx, not JSON) is a 503 with a plain code, never a crash and
never an empty list that reads like "no leads".
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request

from services.biz.schema import SchemaError
from services.biz.store import TENANT_RE, utcnow

logger = logging.getLogger(__name__)

COLLECTION = 'lead'
REF_PREFIX = 'platform-leads:'
LEAD_ID_RE = re.compile(r'^[1-9][0-9]{0,17}\Z')
LEAD_SOURCE_RE = re.compile(r'^[a-z0-9][a-z0-9 _-]{0,39}\Z')   # no dots: a domain is web-form intake's, never typed here
READ_TIMEOUT_S = 5.0
WRITE_TIMEOUT_S = 10.0
MAX_LIMIT = 500
MAX_BODY = 4 * 1024 * 1024
FORM_TYPE = 'biz-api'

# lead field <-> platform column
TO_PLATFORM = {'lead_source': 'source_site', 'service': 'service_type', 'name': 'name', 'phone': 'phone',
               'email': 'email', 'description': 'message', 'address': 'address', 'notes': 'notes',
               'status': 'status'}
CREATE_FIELDS = set(TO_PLATFORM)
PATCH_FIELDS = {'status', 'notes'}                    # the platform's PATCH /api/leads/:id edits these two only
# 'proposal' is the platform's documented quote step (lead-tracker skill); legacy rows say 'quoted'
STATUS_TO_PLATFORM = {'quoted': 'proposal'}
STATUS_FROM_PLATFORM = {'proposal': 'quoted'}


def _err(status, code, message, **extra):
    return SchemaError(status, code, message, **extra)


# ── who we are and where the lead system is ──────────────────────────────────
def tenant_for(store, *, sandbox=None) -> str:
    """The tenant leads are read for: the container env's, and only when the store is that tenant's own."""
    if sandbox:
        raise _err(409, 'read_through_not_in_sandbox',
                   'Leads are not served in a dev sandbox: sandbox data is fake and the real leads belong '
                   'to the dev server')
    env_tenant = (os.environ.get('JAMBOT_TENANT') or '').strip()
    if not env_tenant or not TENANT_RE.match(env_tenant):
        raise _err(503, 'biz_tenant_unset', 'Leads unavailable: this server has no business set (JAMBOT_TENANT)')
    if store.tenant != env_tenant:
        if store.tenant.startswith(env_tenant + '-sbx-'):
            raise _err(409, 'read_through_not_in_sandbox', 'Leads are not served in a dev sandbox')
        logger.warning('biz leads: store tenant %s != container tenant %s (refused)', store.tenant, env_tenant)
        raise _err(403, 'tenant_mismatch', 'This store does not belong to this server\'s business')
    return env_tenant


def _base() -> str:
    from services.biz.hub import platform_base
    base = platform_base()
    if not base:
        raise _err(503, 'lead_system_not_connected', 'Leads unavailable: the platform lead system is not '
                                                     'connected to this server')
    return base


def _call(method, path, tenant, body=None, *, timeout=READ_TIMEOUT_S):
    """(status, json) from the lead system. 404 comes back as (404, ...); every other failure raises 503."""
    data = json.dumps(body).encode('utf-8') if body is not None else None
    headers = {'X-Tenant': tenant, 'User-Agent': 'jambot-biz-leads/1', 'Accept': 'application/json'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(_base() + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:        # noqa: S310 (fixed base, never a request's)
            status, raw = r.status, r.read(MAX_BODY)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 404, None
        if e.code in (401, 403):
            logger.warning('biz leads: lead system refused %s %s (%s)', method, path.split('?')[0], e.code)
            raise _err(503, 'lead_system_refused', f'The lead system refused this server ({e.code})')
        if e.code == 400:
            raise _err(422, 'lead_system_rejected', 'The lead system did not accept this change')
        raise _err(503, 'lead_system_error', f'The lead system answered {e.code}; try again')
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = str(getattr(e, 'reason', e))
        raise _err(503, 'lead_system_unreachable', 'The lead system could not be reached from this server'
                   + (' (timed out)' if 'timed out' in reason else ''))
    try:
        return status, json.loads(raw)
    except ValueError:
        raise _err(503, 'lead_system_bad_answer', 'The lead system answered something that is not JSON')


# ── row -> record ────────────────────────────────────────────────────────────
def _ms(v):
    from services.biz.hub import _parse_ts
    dt = _parse_ts(v)
    return int(dt.timestamp() * 1000) if dt else 0


def _iso(v):
    from services.biz.hub import _parse_ts
    dt = _parse_ts(v)
    return dt.isoformat(timespec='milliseconds').replace('+00:00', 'Z') if dt else None


def _ours(row, tenant) -> bool:
    return isinstance(row, dict) and row.get('tenant') == tenant and LEAD_ID_RE.match(str(row.get('id', '')))


def _converted(store, ids):
    """{lead id: {job_id, job_number, contact_id}} from THIS business's own jobs (lead_ref), never upstream."""
    refs = [REF_PREFIX + i for i in ids]
    if not refs:
        return {}
    out = {}
    with store._read() as conn:
        rows = conn.execute(
            f"SELECT id, json_extract(data, '$.lead_ref') AS ref, json_extract(data, '$.job_number') AS num, "
            f"json_extract(data, '$.contact_id') AS cid FROM records WHERE collection = 'job' "
            f"AND json_extract(data, '$.lead_ref') IN ({','.join('?' * len(refs))}) ORDER BY created_at",
            refs).fetchall()
    for r in rows:
        out.setdefault(r['ref'][len(REF_PREFIX):], {'job_id': r['id'], 'job_number': r['num'], 'contact_id': r['cid']})
    return out


def to_record(row, conv=None) -> dict:
    status = row.get('status')
    data = {
        'received_at': _iso(row.get('created_at')),
        'lead_source': row.get('source_site'),
        'service': row.get('service_type'),
        'name': row.get('name'),
        'phone': row.get('phone'),
        'email': row.get('email'),
        'description': row.get('message'),
        'address': row.get('address'),
        'notes': row.get('notes'),
        'status': STATUS_FROM_PLATFORM.get(status, status),
        'job_number': (conv or {}).get('job_number'),
    }
    if status == 'spam':     # the Spam folder shows what was caught and why; no other lead gets these extras
        ef = row.get('extra_fields') if isinstance(row.get('extra_fields'), dict) else {}
        screen = ef.get('_spam_screen') if isinstance(ef.get('_spam_screen'), dict) else {}
        data['form_type'] = row.get('form_type')
        data['spam_reason'] = (str(screen.get('pattern'))[:80] if screen.get('pattern') else None)
    updated = row.get('updated_at') or row.get('created_at')
    return {
        'id': str(row['id']), 'collection': COLLECTION, 'version': _ms(updated),
        'created_at': _iso(row.get('created_at')), 'created_by': None,
        'updated_at': _iso(updated), 'updated_by': None, 'archived_at': None, 'source': None,
        'data': {k: v for k, v in data.items() if v not in (None, '')},
        'read_through': 'platform-leads', 'lead_ref': REF_PREFIX + str(row['id']),
        'converted': conv or None,
    }


# ── list / get ───────────────────────────────────────────────────────────────
def _where_params(where):
    params = {}
    for field, cond in (where or {}).items():
        if isinstance(cond, dict):
            if set(cond) != {'$eq'}:
                raise _err(400, 'bad_query', 'Leads filter by equality only, e.g. {"status":"new"}', field=str(field)[:60])
            cond = cond['$eq']
        if not isinstance(cond, str) or not cond or len(cond) > 100:
            raise _err(400, 'bad_query', 'A lead filter value is text', field=str(field)[:60])
        if field == 'status':
            params['status'] = STATUS_TO_PLATFORM.get(cond, cond)
        elif field == 'lead_source':
            params['source_site'] = cond
        else:
            raise _err(400, 'bad_query', 'Leads filter on status and lead_source only', field=str(field)[:60])
    return params


def list_leads(store, *, sandbox=None, where=None, sort=None, limit=50, cursor=None, flagged=False) -> dict:
    tenant = tenant_for(store, sandbox=sandbox)
    if sort and sort not in ('-received_at', '-created_at'):
        raise _err(400, 'bad_query', 'Leads come newest first (sort=-received_at) only')
    try:
        limit = max(1, min(int(limit or 50), MAX_LIMIT))
        offset = max(0, int(cursor or 0))
    except (TypeError, ValueError):
        raise _err(400, 'bad_query', 'limit and cursor must be numbers')
    params = _where_params(where)
    if flagged:     # no lead carries agent "needs check" flags: the queue is empty, not unknown
        return {'records': [], 'next_cursor': None, 'read_through': 'platform-leads'}
    from urllib.parse import urlencode
    # without our own test leads, by the platform's one rule: this list and the count beside it are then of the same leads
    q = urlencode({**params, 'exclude_test': 'true', 'limit': limit, 'offset': offset})
    status, body = _call('GET', f'/api/leads?{q}', tenant)
    rows = body.get('leads') if status == 200 and isinstance(body, dict) else None
    if not isinstance(rows, list):
        raise _err(503, 'lead_system_bad_answer', 'The lead system answered without a lead list')
    if not all(_ours(r, tenant) for r in rows):
        logger.error('biz leads: lead system answered with a row that is not %s\'s (whole answer refused)', tenant)
        raise _err(503, 'lead_system_wrong_business', 'The lead system answered for another business; refused')
    pag = body.get('pagination') if isinstance(body.get('pagination'), dict) else {}
    more = pag.get('has_more') if isinstance(pag.get('has_more'), bool) else len(rows) >= limit
    conv = _converted(store, [str(r['id']) for r in rows])
    return {'records': [to_record(r, conv.get(str(r['id']))) for r in rows],
            'next_cursor': str(offset + len(rows)) if more and rows else None,
            'total': pag.get('total') if isinstance(pag.get('total'), int) else None,
            'read_through': 'platform-leads'}


def _fetch(store, tenant, rid) -> dict:
    if not isinstance(rid, str) or not LEAD_ID_RE.match(rid):
        raise _err(404, 'not_found', 'No such lead')
    status, row = _call('GET', f'/api/leads/{rid}', tenant)
    if status == 404:
        raise _err(404, 'not_found', 'No such lead')
    if not isinstance(row, dict):
        raise _err(503, 'lead_system_bad_answer', 'The lead system answered without a lead')
    if not _ours(row, tenant) or str(row.get('id')) != rid:
        logger.error('biz leads: lead system answered lead %s for another business (refused)', rid)
        raise _err(404, 'not_found', 'No such lead')
    return row


def get_lead(store, rid, *, sandbox=None) -> dict:
    tenant = tenant_for(store, sandbox=sandbox)
    row = _fetch(store, tenant, rid)
    return to_record(row, _converted(store, [rid]).get(rid))


# ── writes ───────────────────────────────────────────────────────────────────
def _status_ok(store, value):
    values = ((store.registry.get(COLLECTION) or {}).get('fields') or {}).get('status', {}).get('values') or []
    if value not in values:
        raise _err(422, 'validation_failed', 'Record does not match the schema',
                   fields=[{'field': 'status', 'problem': f'must be one of {", ".join(values)}'}])


def create_lead(store, data, *, by, source=None, agent=False, sandbox=None, idem=None) -> dict:
    tenant = tenant_for(store, sandbox=sandbox)
    store._writable()
    source = store.check_source(source, agent=agent)
    if not isinstance(data, dict):
        raise _err(422, 'bad_data', '"data" must be an object')
    ro = sorted(k for k in data if k not in CREATE_FIELDS and isinstance(k, str))
    if ro:
        raise _err(422, 'lead_field_read_only', 'These lead fields are set by the lead system, not on create',
                   fields=ro[:20])
    clean, _refs = store.registry.validate(COLLECTION, data, partial=False, engine_too_old=store.engine_too_old)
    clean = {k: v for k, v in clean.items() if v not in (None, '')}
    src = clean.get('lead_source')
    if not isinstance(src, str) or not LEAD_SOURCE_RE.match(src.strip().lower()):
        raise _err(422, 'validation_failed', 'Record does not match the schema', fields=[{
            'field': 'lead_source', 'problem': 'required: where the lead came from in a few lower-case words '
                                               '(e.g. "permit", "phone call"); web-site leads arrive on their own'}])
    clean['lead_source'] = src.strip().lower()
    if not any(clean.get(k) for k in ('name', 'phone', 'email', 'address', 'description')):
        raise _err(422, 'validation_failed', 'Record does not match the schema',
                   fields=[{'field': 'name', 'problem': 'a lead needs a name, phone, email, address or request'}])
    if 'status' in clean:
        _status_ok(store, clean['status'])
    slot = None if idem is None else store.idem_slot(COLLECTION, idem, clean)
    if slot:
        seen = _claim_idem(store, slot)
        if seen:
            return dict(get_lead(store, seen, sandbox=sandbox), replayed=True)
    body = {TO_PLATFORM[k]: v for k, v in clean.items()}
    if 'status' in body:
        body['status'] = STATUS_TO_PLATFORM.get(body['status'], body['status'])
    body['form_type'] = FORM_TYPE
    body['raw_data'] = {'via': FORM_TYPE, 'by': by, 'at': utcnow(),
                        'source': {k: source.get(k) for k in ('channel', 'ref') if source and source.get(k)}}
    try:
        status, row = _call('POST', '/api/leads', tenant, body, timeout=WRITE_TIMEOUT_S)
    except SchemaError as exc:
        if slot and exc.code in ('lead_system_rejected', 'lead_system_refused'):
            _release_idem(store, slot)            # a clear "no": nothing was saved, the same key may try again
        raise
    if status not in (200, 201) or not _ours(row, tenant):
        logger.error('biz leads: create answered without this business\'s lead (status %s)', status)
        raise _err(503, 'lead_system_bad_answer', 'The lead system did not confirm the new lead; check the lead '
                                                  'list before sending it again')
    record = to_record(row)
    if slot:
        with store._tx() as conn:
            conn.execute('UPDATE meta SET value = ? WHERE key = ?', (json.dumps([record['id'], slot[1]]), slot[0]))
    return record


def _release_idem(store, slot):
    with store._tx() as conn:
        conn.execute('UPDATE meta SET value = ? WHERE key = ?', ('[]', slot[0]))


def _claim_idem(store, slot):
    """Take this create's idempotency key before the lead system is asked. Returns the lead id a first call made.

    A key whose first call never came back stays taken: the lead may exist, so it is never sent twice."""
    with store._tx() as conn:
        row = conn.execute('SELECT value FROM meta WHERE key = ?', (slot[0],)).fetchone()
        seen = json.loads(row[0]) if row else None
        if seen is None or seen == []:
            conn.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', (slot[0], json.dumps([None, slot[1]])))
            return None
    first, fingerprint = seen
    if fingerprint != slot[1]:
        raise store.idem_reused(first)
    if not first:
        raise _err(409, 'maybe_saved', 'This lead may already be saved. Check the lead list before you add it again.')
    return first


def update_lead(store, rid, patch, *, expected_version, by, source=None, agent=False, clear=None,
                sandbox=None) -> dict:
    tenant = tenant_for(store, sandbox=sandbox)
    store._writable()
    source = store.check_source(source, agent=agent)
    if clear:
        raise _err(422, 'lead_field_read_only', 'Lead fields are not cleared here; set status or notes instead')
    if not isinstance(patch, dict):
        raise _err(422, 'bad_data', '"data" must be an object')
    ro = sorted(k for k in patch if k not in PATCH_FIELDS and isinstance(k, str))
    if ro:
        raise _err(422, 'lead_field_read_only', 'The lead system edits status and notes only', fields=ro[:20])
    clean, _refs = store.registry.validate(COLLECTION, patch, partial=True, engine_too_old=store.engine_too_old)
    if not isinstance(expected_version, int):
        raise _err(428, 'if_match_required', 'Send If-Match: <version> (the version you read)')
    row = _fetch(store, tenant, rid)
    current = to_record(row, _converted(store, [rid]).get(rid))
    if current['version'] != expected_version:
        raise _err(409, 'version_conflict', 'Someone else saved this lead first. Reload to see their changes.',
                   current=current)
    body, preserved = {}, []
    for k, v in clean.items():
        old = current['data'].get(k)
        if v in (None, '') and old not in (None, ''):
            preserved.append(k)          # never blank a populated field by accident
            continue
        if v is not None and v != old:
            body[k] = v
    if 'status' in body:
        _status_ok(store, body['status'])
        body['status'] = STATUS_TO_PLATFORM.get(body['status'], body['status'])
    if not body:
        return dict(current, unchanged=True, preserved=preserved)
    status, new = _call('PATCH', f'/api/leads/{rid}', tenant, body, timeout=WRITE_TIMEOUT_S)
    if status == 404:
        raise _err(404, 'not_found', 'No such lead')
    if not _ours(new, tenant):
        raise _err(503, 'lead_system_bad_answer', 'The lead system did not confirm the change; reload the lead')
    rec = to_record(new, current['converted'])
    if preserved:
        rec['preserved'] = preserved
    return rec


def recover_from_spam(store, rid, *, by, source=None, agent=False, surface=False, sandbox=None) -> tuple[int, dict]:
    """Spam folder "Not spam": a lead the spam screen caught goes back to status 'new'. (status, result).

    Only spam -> new: a lead whose status is not spam is never touched (answers 200, recovered=False, already=True), so a
    second tap, or a lead somebody already moved, is a quiet no-op (idempotent). The tenant is the container's own
    (three walls above); the lead is read through the answer check first. One audit row (who, when, which lead id, no
    lead content) goes in this business's activity log only when the status really changed.
    """
    tenant = tenant_for(store, sandbox=sandbox)
    store._writable()
    source = store.check_source(source, agent=agent)
    row = _fetch(store, tenant, rid)
    if row.get('status') != 'spam':
        return 200, {'recovered': False, 'already': True, 'record': to_record(row)}
    status, new = _call('PATCH', f'/api/leads/{rid}', tenant, {'status': 'new'}, timeout=WRITE_TIMEOUT_S)
    if status == 404:
        raise _err(404, 'not_found', 'No such lead')
    if not _ours(new, tenant) or new.get('status') != 'new':
        raise _err(503, 'lead_system_bad_answer', 'The lead system did not confirm the change; reload the Spam folder')
    store.note_activity(collection='lead', record_id=rid, type_='lead_recovered_from_spam', by=by, source=source,
                        diff={'status': {'from': 'spam', 'to': 'new'}})
    return 200, {'recovered': True, 'already': False, 'record': to_record(new)}


# ── convert: lead -> contact + job in this business's own store ──────────────
def _marker(job):
    num = job['data'].get('job_number')
    return f'Converted to job {num + " " if num else ""}in the business record (job {job["id"]}).'


def _job_for(conn, ref):
    """The job a lead became, archived or not (the same rule as _converted(): an archived job still is that lead's)."""
    return conn.execute("SELECT * FROM records WHERE collection = 'job' AND json_extract(data, '$.lead_ref') = ? "
                        "ORDER BY created_at LIMIT 1", (ref,)).fetchone()


def convert_lead(store, rid, body, *, by, source=None, agent=False, surface=False, sandbox=None):
    """(status, result). Idempotent: a second call finds the job made by the first and only finishes the mark."""
    tenant = tenant_for(store, sandbox=sandbox)
    store._writable()
    source = store.check_source(source, agent=agent)
    body = body if isinstance(body, dict) else {}
    extra = sorted(k for k in body if k not in ('contact', 'contact_id', 'job', 'lead_status', 'source'))
    if extra:
        raise _err(422, 'bad_request', 'convert takes contact, contact_id, job and lead_status', fields=extra[:20])
    c_over = body.get('contact') or {}
    j_over = body.get('job') or {}
    if not isinstance(c_over, dict) or not isinstance(j_over, dict):
        raise _err(422, 'bad_request', '"contact" and "job" are objects of fields')
    lead_status = body.get('lead_status')
    if lead_status is not None:
        _status_ok(store, lead_status)
    row = _fetch(store, tenant, rid)
    lead = to_record(row)['data']
    job, contact, already = _convert_local(store, rid, REF_PREFIX + rid, lead, body.get('contact_id'), c_over,
                                           j_over, by=by, source=source, agent=agent, surface=surface)
    return _mark(store, tenant, rid, row, job, contact, already, lead_status)


def _convert_local(store, rid, ref, lead, contact_id, c_over, j_over, *, by, source, agent, surface):
    """Find-or-make the lead's contact + job in ONE write transaction (BEGIN IMMEDIATE).

    The write lock is the database's, so it holds across gunicorn workers and threads alike: two converts of the
    same lead at once make one job, the second finds it under the lock. The records go in through BizStore.create
    (conn=the open transaction), so every create check, the provenance and the 'created' activity are the usual
    ones; both payloads are validated before the lock, and nothing is written unless contact AND job both go in.
    """
    kw = {'by': by, 'source': source, 'agent': agent, 'surface': surface}
    existing = c_data = j_data = None
    with store._read() as conn:
        found = _job_for(conn, ref)
    if found is None:
        existing = store.get('contact', contact_id) if contact_id is not None else None   # 404: not this business's
        if existing is None:
            c_data = {k: v for k, v in {'name': lead.get('name'), 'phone': lead.get('phone'),
                                        'email': lead.get('email'), 'address': lead.get('address'),
                                        'lead_source': lead.get('lead_source')}.items() if v}
            c_data.update(c_over)
            c_data['lead_ref'] = ref
            store.registry.validate('contact', c_data, partial=False, engine_too_old=store.engine_too_old)
        title = (lead.get('service') or lead.get('description') or f'Lead {rid}').strip().splitlines()[0][:120]
        j_data = {k: v for k, v in {'title': title, 'address': lead.get('address'),
                                    'service_type': lead.get('service'), 'status': 'lead',
                                    'notes': lead.get('description')}.items() if v}
        j_data.update({k: v for k, v in j_over.items() if k != 'contact_id'})
        j_data['lead_ref'] = ref
        store.registry.validate('job', dict(j_data, contact_id=None), partial=False,
                                engine_too_old=store.engine_too_old)
    with store._tx() as conn:
        row = _job_for(conn, ref)                       # re-checked under the write lock: another worker may have won
        if row is not None:
            job, made = store._row_to_record(row), False
        else:
            cid = existing['id'] if existing is not None else store.create('contact', c_data, conn=conn, **kw)['id']
            j_data['contact_id'] = cid
            if not j_data.get('job_number') and conn.execute(
                    "SELECT 1 FROM counters WHERE name = 'job_number'").fetchone() is not None:
                # this business numbers its jobs with the shared counter: the converted job takes the next number.
                # A business that never started the counter keeps its own scheme; the job is left unnumbered.
                j_data['job_number'] = store.counter_next_in(conn, 'job_number', by=by)['formatted']
            job = store.create('job', j_data, conn=conn, **kw)
            store._activity(conn, collection='job', record_id=job['id'], type_='lead_converted', by=by,
                            source=source, diff={'lead_ref': ref, 'contact_id': cid})
            made = True
    cid = job['data'].get('contact_id')
    contact = store.get('contact', cid) if cid else None
    return job, contact, not made


def _mark(store, tenant, rid, row, job, contact, already, lead_status):
    # mark the lead upstream (notes keep what was there; status only when asked)
    marker = _marker(job)
    notes = row.get('notes') or ''
    patch = {}
    if job['id'] not in notes:
        patch['notes'] = (notes.rstrip() + '\n' if notes.strip() else '') + marker
    if lead_status is not None and STATUS_FROM_PLATFORM.get(row.get('status'), row.get('status')) != lead_status:
        patch['status'] = STATUS_TO_PLATFORM.get(lead_status, lead_status)
    new = row
    if patch:
        try:
            st, new = _call('PATCH', f'/api/leads/{rid}', tenant, patch, timeout=WRITE_TIMEOUT_S)
            if st == 404 or not _ours(new, tenant):
                raise _err(503, 'lead_system_bad_answer', 'The lead system did not confirm the mark')
        except SchemaError as exc:
            logger.warning('biz leads: convert of %s saved locally, upstream mark failed (%s)', rid, exc.code)
            return 503, {'error': 'The contact and job were saved here, but marking the lead in the lead system '
                                  'failed. Send the same convert again: it finishes the mark and creates nothing twice.',
                         'code': 'lead_mark_failed', 'upstream': exc.code, 'contact': contact, 'job': job,
                         'lead_marked': False, 'already': already}
    conv = {'job_id': job['id'], 'job_number': job['data'].get('job_number'),
            'contact_id': (contact or {}).get('id')}
    return (200 if already else 201), {'lead': to_record(new, conv), 'contact': contact, 'job': job,
                                       'lead_marked': True, 'already': already}


__all__ = ['list_leads', 'get_lead', 'create_lead', 'update_lead', 'convert_lead', 'tenant_for', 'to_record',
           'REF_PREFIX']

"""A one-use capability over an issued estimate. No pricing or payment."""
import base64
import hashlib
import io
import json
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from services.biz import importer, quoting_view as view, rules

_CHANGED = 'This quote has changed or been replaced. Please request the latest quote.'
_MISSING = 'This quote link is unavailable. Please ask the business for a new link.'
_TABLE = """CREATE TABLE IF NOT EXISTS quote_approval_links (
    link_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
    estimate_id TEXT NOT NULL, content_hash TEXT NOT NULL, snapshot TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL, issued_by TEXT NOT NULL, created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL, revoked_at INTEGER, decision TEXT, signature TEXT, signed_at TEXT
)"""


class Refused(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def now():
    return int(time.time())


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _money(amount):
    value = Decimal(str(amount))
    if value != value.quantize(Decimal('0.01')):
        raise Refused(409, 'The issued amount is not in whole cents.')
    return format(value, '.2f')


def _engine(store, record, *, issued_link):
    """Cross-check even before the next import. Only process the linked source job."""
    root = view.resolve_workspace()
    doc, _ = view._read_json(root, view.JOBS_REL, view.MAX_JOBS_BYTES)
    if not isinstance(doc, dict) or not isinstance(doc.get('jobs'), list):
        raise Refused(409, _CHANGED)
    ref = record['source']['ref']
    label = record['data']['version_label']
    prefix = importer.REF_PREFIX + importer.SRC_JOBS + '#estimate:'
    jobs = [j for j in doc['jobs'] if isinstance(j, dict) and isinstance(j.get('id'), str)
            and importer.norm_key(prefix + j['id'].strip() + ':' + label) == ref]
    if len(jobs) != 1:
        raise Refused(409, _CHANGED)
    try:
        job = jobs[0]
        if (job.get('status') in ('cancelled', 'canceled', 'declined')
                or any(isinstance(e, dict) and e.get('type') == 'declined'
                       and e.get('quote') in (None, '', label) for e in job.get('activity', []))):
            raise Refused(409, _CHANGED)
        plan = importer.build_plan({importer.SRC_JOBS: {**doc, 'jobs': jobs}})
        match = plan.quotes.get(ref)
        # A logged delivery advances the engine status without editing the issued document.
        allowed = ('issued', 'sent') if issued_link else ('issued',)
        if (plan.jobs_tenant != store.tenant or not match or match['status'] not in allowed
                or any(int(q['version_label'][1:]) > int(label[1:]) for q in plan.quotes.values())
                or any(record['data'].get(k) != v for k, v in match.items()
                       if k not in ('job_id', 'contact_id', 'status', 'sent_at'))):
            raise Refused(409, _CHANGED)
        quote = next(q for q in job['quotes'] if q['no'] == label)
        if quote.get('status') in ('cancelled', 'canceled', 'declined'):
            raise Refused(409, _CHANGED)
        return quote
    except (importer.ImportRefused, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise Refused(409, _CHANGED) from None


def _current(store, conn, rid, *, issued_link=False):
    record = store.get_on(conn, 'estimate', rid)
    data = record['data']
    source = record['source'] or {}
    if (record['archived_at'] or record['version'] != 1 or record['created_by'] != importer.BY
            or source.get('channel') != 'import' or not source.get('ref')
            or data.get('status') != 'issued' or data.get('frozen') is not True):
        raise Refused(409, _CHANGED)
    job = store.get_on(conn, 'job', data['job_id'])
    if job['archived_at'] or job['data'].get('status') in ('cancelled', 'canceled', 'declined'):
        raise Refused(409, _CHANGED)
    for row in conn.execute("""SELECT data FROM records WHERE collection='estimate'
            AND id<>? AND json_extract(data,'$.job_id')=?""", (rid, data['job_id'])):
        other = json.loads(row[0])
        label = other.get('version_label') or ''
        if other.get('status') not in (None, 'draft') and (
                not re.fullmatch(r'Q[1-9][0-9]{0,15}', label)
                or int(label[1:]) >= int(data['version_label'][1:])):
            raise Refused(409, _CHANGED)
    lines = conn.execute("""SELECT version, archived_at, data FROM records WHERE collection='line_item'
            AND json_extract(data,'$.parent_collection')='estimate' AND json_extract(data,'$.parent_id')=?
            ORDER BY json_extract(data,'$.order')""", (rid,)).fetchall()
    if len(lines) != len(data['lines']):
        raise Refused(409, _CHANGED)
    for (version, archived, raw), line in zip(lines, data['lines']):
        item = json.loads(raw)
        if version != 1 or archived or any(item.get(k) != line[v] for k, v in
                (('amount', 'amount'), ('rate', 'rate'), ('qty', 'quantity'), ('unit', 'unit'))):
            raise Refused(409, _CHANGED)
    return data, _engine(store, record, issued_link=issued_link)


def _source_fields(quote):
    # The importer's content hash does not cover these. Preserve absence separately
    # so removal cannot silently fall back to a matching company or rate-card default.
    fields = {k: quote[k] for k in ('terms', 'currency', 'valid_until') if k in quote}
    if any(not isinstance(value, str) for value in fields.values()):
        raise Refused(409, _CHANGED)
    return fields


def _currency(fields):
    if 'currency' in fields:
        return fields['currency']
    card, _ = view._read_json(view.resolve_workspace(), view.RATECARD_REL, view.MAX_SMALL_BYTES)
    return card.get('currency') if isinstance(card, dict) else None


def _snapshot(data, quote):
    root = view.resolve_workspace()
    company, _ = view._read_json(root, view.COMPANY_REL, view.MAX_SMALL_BYTES)
    fields = _source_fields(quote)
    company = company if isinstance(company, dict) else {}
    business = company.get('company')
    name = business.get('name') if isinstance(business, dict) else None
    currency = _currency(fields)
    if not isinstance(name, str) or not name.strip() or not re.fullmatch('[A-Z]{3}', str(currency)):
        raise Refused(409, 'The business name and quote currency are required.')
    image = view._load_logo(root, company)
    logo = None
    if image:
        image.thumbnail((480, 240))
        out = io.BytesIO()
        clean = image.convert('RGBA')
        clean.info.clear()
        clean.save(out, format='PNG')
        logo = 'data:image/png;base64,' + base64.b64encode(out.getvalue()).decode()
    items = [dict(name=line['name'], unit=line['unit'], quantity=str(line['quantity']),
                  unit_price=str(line['rate']), total=_money(line['amount'])) for line in data['lines']]
    items.extend(dict(name=a['label'], total=_money(a['amount'])) for a in data['pricing_inputs']['adders'])
    validity, _ = view.validity(quote, company)
    return dict(business_name=name, logo=logo, currency=currency, number=data['version_label'],
                title=data['title'], items=items, subtotal=_money(data['subtotal']), total=_money(data['total']),
                valid_until=validity, terms=fields.get('terms'), _source_fields=fields,
                content_hash=data['content_hash'])


def issue(store, rid, actor, ttl):
    if type(ttl) is not int or not 1 <= ttl <= 30 * 86400:
        raise Refused(400, 'Choose an expiry from 1 second to 30 days.')
    store._writable()
    with store._tx() as conn:
        data, quote = _current(store, conn, rid)
        snap = _snapshot(data, quote)
        stamp = now()
        expires = stamp + ttl
        if snap['valid_until']:
            try:
                end = date.fromisoformat(snap['valid_until']) + timedelta(days=1)
                zone = rules.zone(rules.zone_report(conn)['business']) or timezone(timedelta(hours=-12))
                expires = min(expires, int(datetime.combine(end, datetime.min.time(), zone).timestamp()))
            except (OverflowError, ValueError):
                raise Refused(409, 'The quote validity date is invalid.') from None
        if expires <= stamp:
            raise Refused(410, 'This quote has expired.')
        token, lid = secrets.token_urlsafe(32), secrets.token_hex(16)
        frozen = json.dumps(snap, sort_keys=True, allow_nan=False)
        conn.execute(_TABLE)
        conn.execute("""INSERT INTO quote_approval_links
            (link_id,tenant,digest,estimate_id,content_hash,snapshot,snapshot_sha256,issued_by,created_at,expires_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (lid, store.tenant, _hash(token), rid, data['content_hash'], frozen, _hash(frozen), actor, stamp, expires))
    return dict(link_id=lid, url='/quote-approval#' + token, expires_at=expires, content_hash=data['content_hash'])


def _lookup(conn, tenant, *, lid=None, token=None):
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quote_approval_links'").fetchone():
        column, value = ('link_id', lid) if lid is not None else ('digest', _hash(token))
        row = conn.execute(f'SELECT * FROM quote_approval_links WHERE tenant=? AND {column}=?',
                           (tenant, value)).fetchone()
        if row:
            return row
    raise Refused(404, _MISSING)


def manage(store, lid, revoke=False):
    if revoke:
        store._writable()
    with (store._tx() if revoke else store._read()) as conn:
        row = _lookup(conn, store.tenant, lid=lid)
        if revoke and not row['revoked_at']:
            conn.execute('UPDATE quote_approval_links SET revoked_at=? WHERE link_id=?', (now(), lid))
            row = _lookup(conn, store.tenant, lid=lid)
        return {k: row[k] for k in ('link_id', 'estimate_id', 'content_hash', 'snapshot_sha256',
                                    'expires_at', 'revoked_at', 'decision', 'signature', 'signed_at')}


def visit(store, token, body=None, *, notify=None):
    """BEGIN IMMEDIATE serializes the receipt and estimate transition across workers and sibling links."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        raise Refused(404, _MISSING)
    if body is not None:
        store._writable()
        signature = body.get('signature')
        if (set(body) != {'decision', 'signature', 'content_hash'} or body['decision'] not in ('approve', 'decline')
                or not isinstance(signature, str) or not 1 <= len(signature.strip()) <= 120
                or '<' in signature or '>' in signature
                or not signature.isprintable() or not any(c.isalpha() for c in signature)):
            raise Refused(400, 'Choose approve or decline and type your name.')
    with (store._tx() if body is not None else store._read()) as conn:
        row = _lookup(conn, store.tenant, token=token)
        cutoff = row['expires_at'] + (90 * 86400 if row['decision'] else 0)
        if row['revoked_at'] or now() >= cutoff:
            raise Refused(410, 'This link has expired or been revoked. Please request a new link.')
        if _hash(row['snapshot']) != row['snapshot_sha256']:
            raise Refused(409, _CHANGED)
        snap = json.loads(row['snapshot'])
        fields = snap.pop('_source_fields', None)
        if row['decision']:
            if body is not None:
                raise Refused(409, 'This quote has already been answered.')
            receipt = {key: row[key] for key in ('decision', 'signature', 'signed_at')}
            return {'quote': snap, 'receipt': receipt}
        rid = row['estimate_id']
        data, quote = _current(store, conn, rid, issued_link=True)
        if (data['content_hash'] != row['content_hash'] or fields != _source_fields(quote)
                or _currency(fields) != snap['currency']):
            raise Refused(409, _CHANGED)
        if body is None:
            return {'quote': snap}
        if body['content_hash'] != row['content_hash']:
            raise Refused(409, _CHANGED)
        signed = datetime.fromtimestamp(now(), timezone.utc).isoformat()
        accepted = body['decision'] == 'approve'
        patch = {'status': 'accepted', 'accepted_at': signed} if accepted else {'status': 'declined'}
        store.update('estimate', rid, patch, expected_version=1, by='quote-visitor', conn=conn)
        conn.execute('UPDATE quote_approval_links SET decision=?,signature=?,signed_at=? WHERE link_id=?',
                     (body['decision'], signature.strip(), signed, row['link_id']))
    receipt = dict(decision=body['decision'], signature=signature.strip(), signed_at=signed)
    if notify:
        notify(store.tenant, row['link_id'], rid, snap['number'], receipt)
    return dict(heading='Quote approved' if accepted else 'Quote declined', receipt=receipt,
                message='Your response has been recorded.')

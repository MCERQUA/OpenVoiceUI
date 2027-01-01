"""Business-data importer: a tenant's existing ad-hoc business files -> its own business.db.

Design: client-backend design section 10 (migration) and the `POST /import?dry_run=1` endpoint.

Rules this module keeps (they are the point of it):
  * One tenant only. The store is opened for one tenant (env / meta.tenant wall in BizStore);
    a caller that names a tenant (the host CLI does) must match it, or the run is refused.
  * Writes go through BizStore.create / adopt_library_field / counter_next only, so every validation,
    tenant trigger, card-number refusal and activity row applies exactly as for any write. The one
    narrowing: a canvas row's own source id is not read as a card number (importer_canvas, card rule).
  * Additive and idempotent. Each imported record gets an import key
    (`import:<source path>#<item>`) stored as the `ref` of its append-only `created`
    activity row. A key that already has a created row is never written again, even if
    the record was later edited or archived, so a re-run adds 0 rows.
  * Never invents data. Only fields present in the source are mapped; anything the
    adapter cannot place is reported under `unmapped`, never guessed.
  * Never touches the source files (they arrive as parsed JSON; nothing is written back).
  * dry_run=True runs the exact same apply path against a temporary copy of the db and
    overlay, then reports what it would add. SQLite copies committed state, including WAL
    frames. Preview writes and schema migrations happen only on the temporary database.

Sources are keyed by their path relative to the tenant root (<clients-root>/<tenant>/):
  openclaw/workspace/business/jobs.json              -> contact, job, estimate, line_item, cost_entry, document, invoice
  openclaw/workspace/field/field-data.json           -> person (roster)
  openvoiceui/canvas-pages/_data/field-dock/inventory.json   -> product (+ stock_move counts)
  openvoiceui/canvas-pages/_data/field-dock/extractions.json -> document (extracted fields)
  openvoiceui/canvas-pages/_data/<store>.json  -> wherever the run's mapping document puts it
  openclaw/workspace/.../import-mapping.json   -> that mapping (services/biz/importer_canvas.py)
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import threading
from contextlib import closing, contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from services.biz import importer_canvas as _canvas

IMPORTER_VERSION = '1.3.0'
REF_PREFIX = 'import:'
BY = 'import:biz-importer'
MAX_KEY = 500                   # activity.ref / source.ref limit: every stored key fits, never truncated
TOTAL_TOLERANCE = 0.05          # dollars: sub-lines must sum to the confirmed total within this

SRC_JOBS = 'openclaw/workspace/business/jobs.json'
SRC_FIELD = 'openclaw/workspace/field/field-data.json'
SRC_INVENTORY = 'openvoiceui/canvas-pages/_data/field-dock/inventory.json'
SRC_EXTRACTIONS = 'openvoiceui/canvas-pages/_data/field-dock/extractions.json'
KNOWN_SOURCES = (SRC_JOBS, SRC_FIELD, SRC_INVENTORY, SRC_EXTRACTIONS)


class ImportRefused(Exception):
    def __init__(self, code, message, detail=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


def norm_key(key: str) -> str:
    """The stored form of an import key: the key itself, or a stable hashed form if it is too long.

    source.ref holds at most MAX_KEY characters. A longer key (e.g. a very long image path) is
    replaced by `<import:source>#<item type>:sha256:<hex of the full key>`, so the same item always
    maps to the same stored key and a re-run finds it. Never truncated (a truncated key is not stable).
    """
    if len(key) <= MAX_KEY:
        return key
    digest = hashlib.sha256(key.encode('utf-8')).hexdigest()
    head, _, tail = key.partition('#')
    short = f'{head}#{tail.split(":", 1)[0][:40]}:sha256:{digest}'
    return short if len(short) <= MAX_KEY else f'{REF_PREFIX}sha256:{digest}'


class Ref:
    """A reference to another import item, resolved to its record id at write time."""
    __slots__ = ('key',)

    def __init__(self, key):
        self.key = norm_key(key)


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _text(v):
    return v.strip() if isinstance(v, str) and v.strip() else None


def _digits(v):
    return re.sub(r'\D', '', v) if isinstance(v, str) else ''


def _slug(v):
    return re.sub(r'[^a-z0-9]+', '-', (v or '').lower()).strip('-')[:80]


def _clip(v, n):
    return v if v is None or len(v) <= n else v[:n - 1] + '…'


class Plan:
    def __init__(self):
        self.items = []          # (key, collection, data, words)
        self.unmapped = []       # {source, what, count, why}
        self.source_rows = {}    # source -> rows seen
        self.checks = []
        self.canvas = None       # the canvas-data adapter's per-store report (importer_canvas)
        self.canvas_key_entry = {}
        # key -> {location: {source id value, ...}}: the values that ARE the source row's own id, which the
        # card-number check leaves out (importer_canvas._id_locations; schema._without_identifiers)
        self.id_values = {}
        self.jobs_tenant = None
        self.quotes = {}
        self.quoted_jobs = set()
        self.required_links = set()

    def add(self, key, collection, data, words=None, id_values=None):
        self.items.append((norm_key(key), collection, {k: v for k, v in data.items() if v is not None}, words))
        if id_values:
            self.id_values[norm_key(key)] = id_values

    def gap(self, source, what, count, why):
        if count:
            self.unmapped.append({'source': source, 'what': what, 'count': count, 'why': why})


# ── adapter: workspace/business/jobs.json ────────────────────────────────────
_FUEL = re.compile(r'^(diesel(_\d+)?|gas|fuel|fuel_gas_plus_diesel)$')
_LABOR = re.compile(r'^(labor_cost|labor_written_dollars|manpower)$')
_MATERIAL = re.compile(r'^(material|cc_material|oc_material|batt_material\w*|cellulose_bags|wall_plugs|plugs|staples|'
                       r'plastic|r\d+_bags|bags|oc_clicks|cc_clicks)$')
_OTHER = re.compile(r'^(dump_fee|dump|leg_\w+)$')
# Keys that describe the cost sheet rather than being a cost line. Read, never imported as money.
_COST_META = re.compile(r'^(known_subtotal_excl_labor|written_total|sublines\w*|labor_hours|labor_rate|lump_sum_cost|'
                        r'receipts|\w*_note|sub_read|pending_additional|misc_struck_out)$')
_JOB_STATUS = {'lead', 'quoted', 'scheduled', 'in_progress', 'completed', 'invoiced', 'paid', 'cancelled', 'on_hold'}


def _cost_kind(key):
    for kind, rx in (('fuel', _FUEL), ('labor', _LABOR), ('material', _MATERIAL), ('other', _OTHER)):
        if rx.match(key):
            return kind
    return None


def _cost_line(key, val):
    """(amount, qty, unit, extra-words) for one cost-sheet key, or None if it carries no dollar amount."""
    if _num(val) is not None:
        return float(val), None, None, None
    if isinstance(val, dict):
        for k in ('cost', 'cost_read', 'cost_at_face'):
            if _num(val.get(k)) is not None:
                qty = _num(val.get('qty')) if _num(val.get('qty')) is not None else _num(val.get('hours'))
                unit = 'hours' if _num(val.get('hours')) is not None and _num(val.get('qty')) is None else None
                extra = {kk: vv for kk, vv in val.items() if kk not in (k, 'qty', 'hours')}
                return float(val[k]), qty, unit, (f'{k}; ' + json.dumps(extra, ensure_ascii=False)) if extra or k != 'cost' else None
    return None


def _confirmed_total(job, costs):
    pf = job.get('profit_final') if isinstance(job.get('profit_final'), dict) else {}
    for label, v in (('profit_final.total_costs', pf.get('total_costs')), ('costs.written_total', costs.get('written_total')),
                     ('costs.lump_sum_cost', costs.get('lump_sum_cost'))):
        if _num(v) is not None:
            return float(v), label
    return None, None


def _jobs_owner(doc: dict) -> str | None:
    """An owner-marked jobs file is required for the quote engine's nested records.

    The command's expected tenant checks the destination only. Conflicting
    declarations anywhere in the input are refused before applying any row.
    """
    owner = doc.get('tenant', doc.get('owner_tenant'))
    pending = [doc]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for field in ('tenant', 'owner_tenant'):
                if field in value and (not isinstance(owner, str) or not owner or value[field] != owner):
                    raise ImportRefused('tenant_mismatch', 'The jobs file has conflicting business ownership')
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    if not owner and any(isinstance(j, dict) and isinstance(j.get('customer'), dict) for j in doc['jobs']):
        raise ImportRefused('source_owner_required', 'A quoting jobs file must identify its business')
    return owner


def _quote_time(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            return stamp if stamp.tzinfo else None
        except ValueError:
            pass
    return None


def _frozen_quote(q: dict) -> bool:
    """Check the producer's issued text and totals without pricing, rounding or editing any line."""
    def number(v):
        return type(v) in (int, float) and abs(v) < 2**53 and math.isfinite(v)

    body, digest = q.get('body'), q.get('hash')
    if not _text(body) or not _quote_time(q.get('issued_at')):
        return False
    # The issuing engine records the first 12 hex characters of the body digest.
    actual = hashlib.sha256(body.encode()).hexdigest()
    if digest not in (actual[:12], actual):
        return False
    lines, adders = q.get('lines'), q.get('adders', [])
    if not isinstance(lines, list) or not lines or not isinstance(adders, list):
        return False
    if not all(isinstance(r, dict) and _text(r.get('name')) and _text(r.get('unit'))
               and number(r.get('quantity')) and number(r.get('rate')) and number(r.get('amount'))
               for r in lines):
        return False
    if not all(isinstance(a, dict) and _text(a.get('label')) and number(a.get('amount')) for a in adders):
        return False
    if not number(q.get('total')) or not number(q.get('subtotal')):
        return False
    subtotal = sum(Decimal(str(r['amount'])) for r in lines)
    extras = sum(Decimal(str(a['amount'])) for a in adders)
    if subtotal != Decimal(str(q['subtotal'])) or subtotal + extras != Decimal(str(q['total'])):
        return False
    if 'adders_total' in q and (not number(q['adders_total']) or extras != Decimal(str(q['adders_total']))):
        return False
    # Check the ordered amounts and the TOTAL in the issued text. A matching
    # body digest alone would leave the separate JSON numbers unverified.
    printed = re.findall(r'^[^\r\n]*?[ \t]+\$([0-9,.-]+)[ \t]*$', body, re.M)
    total = re.findall(r'^[ \t]*TOTAL[ \t]+\$([0-9,.-]+)[ \t]*$', body, re.M)
    expected = [f"{r['amount']:,.2f}" for r in lines + adders]
    return total == [f"{q['total']:,.2f}"] and printed == expected + total


def _plan_quotes(src: str, job: dict, plan: Plan, base: str, jkey: str, ckey: str, customer: str) -> None:
    quotes = job.get('quotes')
    if quotes is None or quotes == []:
        return
    jid = job['id'].strip()
    def gap(why):
        plan.gap(src, f'{jid} quotes', len(quotes) if isinstance(quotes, list) else 1, why)

    if not plan.jobs_tenant:
        return gap('The jobs file has no business identifier for its frozen quotes')
    if not isinstance(quotes, list) or any(not isinstance(q, dict) or not _frozen_quote(q) for q in quotes):
        return gap('Incomplete or inconsistent issued quote. No estimates or lines imported for this job')
    labels = [q.get('no') for q in quotes]
    if not all(isinstance(label, str) and re.fullmatch(r'Q[1-9][0-9]*', label) for label in labels):
        return gap('Missing or invalid quote number')
    if len(set(labels)) != len(labels):
        raise ImportRefused('quote_identity_conflict', 'A job repeats a quote version')
    if quotes[-1].get('superseded_by') or any(q.get('superseded_by') != labels[i + 1]
                                             for i, q in enumerate(quotes[:-1])):
        return gap('Quote history does not identify one current version')
    if jkey in plan.quoted_jobs:
        raise ImportRefused('quote_identity_conflict', 'Duplicate quoted job in one import')
    plan.quoted_jobs.add(jkey)
    activity = job.get('activity', [])
    if not isinstance(activity, list):
        plan.gap(src, f'{jid} activity', 1, 'Invalid activity list. No send date was inferred')
        activity = []
    for q in quotes:
        no = q['no']
        key = norm_key(f'{base}estimate:{jid}:{no}')
        stage = 'superseded' if q.get('superseded_by') else 'issued'
        sent_at = None
        for event in activity:
            if isinstance(event, dict) and event.get('type') == 'sent' and event.get('quote') == no:
                sent = _quote_time(event.get('at'))
                if sent and sent >= _quote_time(q['issued_at']):
                    sent_at = event['at']
                    if stage == 'issued':
                        stage = 'sent'
        lines = [{k: line[k] for k in ('name', 'unit', 'quantity', 'rate', 'amount', 'product') if k in line}
                 for line in q['lines']]
        estimate = {'title': _clip(f'{jid} - {customer}', 1000), 'job_id': Ref(jkey), 'contact_id': Ref(ckey),
                    'version_label': no, 'content_hash': q['hash'], 'frozen': True, 'status': stage,
                    'sent_at': sent_at, 'rate_card_version': _text(q.get('ratecard_version')),
                    'subtotal': q['subtotal'], 'total': q['total'], 'lines': lines,
                    'pricing_inputs': {'issued_at': q['issued_at'],
                                       'adders': [{'label': a['label'], 'amount': a['amount']}
                                                  for a in q.get('adders', [])]}}
        plan.quotes[key] = estimate
        plan.required_links.add(key)
        plan.add(key, 'estimate', estimate, words=f'frozen {no} on {jid}')
        for i, line in enumerate(lines, 1):
            line_key = norm_key(f'{base}estimate-line:{jid}:{no}:{i}')
            plan.required_links.add(line_key)
            plan.add(line_key, 'line_item', {
                'parent_collection': 'estimate', 'parent_id': Ref(key), 'order': i,
                'description': _clip(line['name'], 1000), 'qty': line['quantity'], 'unit': line['unit'],
                'rate': line['rate'], 'amount': line['amount']}, words=f'line {i} of {no} on {jid}')


def adapt_jobs(src, doc, plan: Plan):
    jobs = doc.get('jobs') if isinstance(doc, dict) else None
    if not isinstance(jobs, list):
        plan.gap(src, 'whole file', 1, 'no "jobs" list in this file (shape not recognised)')
        return
    plan.jobs_tenant = _jobs_owner(doc)
    plan.source_rows[src] = len(jobs)
    unknown_cost_keys = {}
    for job in jobs:
        jid = _text(job.get('id')) if isinstance(job, dict) else None
        raw = job.get('customer') if isinstance(job, dict) else None
        contact = raw if isinstance(raw, dict) else {}
        customer = _text(contact.get('name')) or _text(raw)
        if not jid or not customer:
            plan.gap(src, 'job row without id or customer', 1, 'a job needs an id and a customer name to be placed')
            continue
        base = f'{REF_PREFIX}{src}#'
        phone = _text(contact.get('phone')) or _text(job.get('customer_phone'))
        address = _text(job.get('address')) or _text(contact.get('address'))
        ckey = base + 'contact:' + (_digits(phone) or _slug(customer))
        cnotes = [n for n in (_text(job.get('customer_name_note')),
                              ('Customer type as recorded: ' + job['customer_type']) if _text(job.get('customer_type')) else None) if n]
        plan.add(ckey, 'contact', {'name': _clip(customer, 1000), 'phone': phone if phone and len(phone) <= 40 else None,
                                   'address': _clip(address, 1000), 'email': _text(contact.get('email')),
                                   'city': _text(contact.get('city')),
                                   'notes': '\n'.join(cnotes) or None},
                 words=f'customer on {jid}')

        costs = job.get('costs') if isinstance(job.get('costs'), dict) else {}
        status = _text(job.get('status'))
        status = status if status in _JOB_STATUS else None
        if job.get('status') and not status:
            plan.gap(src, f'{jid} status', 1, f'status {job.get("status")!r} is not a job status; left unset')
        st = _text(job.get('service_type'))
        notes = []
        if _text(job.get('purpose')):
            notes.append('Purpose: ' + job['purpose'])
        if isinstance(job.get('notes'), list):
            notes += [str(n) for n in job['notes'] if n]
        elif _text(job.get('notes')):
            notes.append(job['notes'])
        if _text(job.get('revenue_billed_note')):
            notes.append('Revenue note: ' + job['revenue_billed_note'])
        for k in sorted(costs):
            if k == 'receipts' and isinstance(costs[k], list):
                notes += ['Receipt: ' + str(r) for r in costs[k]]
            elif k.endswith('_note') or k == 'sub_read':
                notes.append(f'Cost sheet ({k}): {costs[k]}')
            elif k == 'pending_additional' and isinstance(costs[k], dict):
                notes.append('Pending additional spend (not imported as a cost): ' + json.dumps(costs[k], ensure_ascii=False))
            elif k == 'misc_struck_out':
                notes.append(f'Struck out on the sheet (not imported as a cost): {costs[k]}')
        if _text(job.get('source')):
            notes.append('Recorded from: ' + job['source'])
        notes.append(f'Imported from {src} ({jid}).')
        inv = job.get('invoice')
        if contact and inv is not None and not (_text(inv) or type(inv) is int):
            if inv != '':
                plan.gap(src, f'{jid} invoice', 1, 'No explicit invoice number')
            inv = None
        jkey = base + 'job:' + jid
        worked = job.get('worked_dates') if isinstance(job.get('worked_dates'), list) else None
        plan.add(jkey, 'job', {
            'title': _clip(customer + (' - ' + st if st else ''), 1000),
            'contact_id': Ref(ckey),
            'address': _clip(address or _text(job.get('location')), 1000),
            'service_type': _clip(st, 1000),
            'status': status,
            'completed_at': job.get('completed_date') if isinstance(job.get('completed_date'), str) else None,
            'worked_dates': [d for d in worked if isinstance(d, str)] if worked else None,
            'work_order_no': str(job['work_order']) if job.get('work_order') not in (None, '') else None,
            'invoice_no': str(inv) if inv not in (None, '') else None,
            'gen_contract_price': _num(job.get('revenue_billed')),
            'notes': _clip('\n'.join(notes), 50000),
        }, words=f'job {jid}')

        if contact:
            plan.required_links.add(norm_key(jkey))
        _plan_quotes(src, job, plan, base, jkey, ckey, customer)

        # costs: itemised lines only when they reconcile with the confirmed total, else one roll-up line
        lines = []
        for k, v in costs.items():
            if v is None or _COST_META.match(k):
                continue
            kind = _cost_kind(k)
            line = _cost_line(k, v)
            if kind is None:
                if line is not None:
                    unknown_cost_keys[k] = unknown_cost_keys.get(k, 0) + 1
                continue
            if line is None or line[0] == 0:
                continue
            lines.append((k, kind) + line)
        total, total_from = _confirmed_total(job, costs)
        line_sum = round(sum(l[2] for l in lines), 2)
        if lines and (total is None or abs(line_sum - total) <= TOTAL_TOLERANCE):
            for k, kind, amount, qty, unit, extra in lines:
                plan.add(f'{base}cost:{jid}:{k}', 'cost_entry', {
                    'job_id': Ref(jkey), 'kind': kind, 'description': k.replace('_', ' '),
                    'amount': round(amount, 2), 'qty': qty, 'unit': unit,
                    'notes': f'From the {jid} cost sheet' + (f' ({extra})' if extra else '')}, words=f'cost {k} on {jid}')
        elif total is not None:
            why = ('lump sum, no itemised lines' if not lines else
                   f'itemised lines as read sum to {line_sum}, which does not match the confirmed {total}')
            plan.add(f'{base}cost:{jid}:total', 'cost_entry', {
                'job_id': Ref(jkey), 'kind': 'other', 'description': 'job cost total',
                'amount': round(total, 2),
                'notes': _clip(f'Confirmed total from {total_from} on {jid}; {why}.'
                               + (' Lines as read: ' + json.dumps({l[0]: l[2] for l in lines}) if lines else ''), 50000)},
                words=f'cost total on {jid}')
        else:
            plan.gap(src, f'{jid} costs', 1, 'no dollar total and no itemised cost lines')

        photo = _text(job.get('photo_url')) or _text(job.get('photo'))
        if photo:
            plan.add(f'{base}photo:{jid}', 'document', {
                'file_url': _clip(photo, 1000), 'kind': 'photo', 'title': _clip(f'{jid} photo - {customer}', 1000),
                'job_id': Ref(jkey), 'contact_id': Ref(ckey)}, words=f'photo on {jid}')

        if inv not in (None, ''):
            plan.add(f'{base}invoice:{jid}', 'invoice', {
                'number': _clip(str(inv), 1000), 'job_id': Ref(jkey), 'contact_id': Ref(ckey),
                'amount': _num(job.get('revenue_billed')),
                'notes': f'Invoice number and billed amount as recorded on {jid}; '
                         'the issue date and payment status were not recorded, so they are left unset.'},
                words=f'invoice on {jid}')

    for k, n in sorted(unknown_cost_keys.items()):
        plan.gap(src, f'cost key {k!r}', n, 'a dollar amount under a key the importer does not know how to classify')
    rt = doc.get('running_totals')
    if isinstance(rt, dict):
        plan.checks.append({'source': src, 'kind': 'running_totals', 'recorded': {
            k: rt.get(k) for k in ('jobs', 'revenue', 'net_profit', 'net_margin_pct') if k in rt}})


# ── adapter: workspace/field/field-data.json ─────────────────────────────────
def adapt_field(src, doc, plan: Plan):
    if not isinstance(doc, dict):
        plan.gap(src, 'whole file', 1, 'not an object (shape not recognised)')
        return
    roster = doc.get('roster') if isinstance(doc.get('roster'), list) else []
    plan.source_rows[src] = len(roster)
    for p in roster:
        name = _text(p.get('name')) if isinstance(p, dict) else None
        if not name:
            plan.gap(src, 'roster row without a name', 1, 'a person needs a name')
            continue
        phone = _text(p.get('phone'))
        plan.add(f'{REF_PREFIX}{src}#person:' + (_digits(phone) or _slug(name)), 'person', {
            'name': _clip(name, 1000), 'phone': phone if phone and len(phone) <= 40 else None,
            'role': _clip(_text(p.get('role')), 1000)}, words=f'roster {name}')
    for key, why in (('material', 'job/material log rows; several repeat jobs already in business/jobs.json, so they '
                                  'need a dedupe decision before they become jobs'),
                     ('submissions', 'raw SMS submissions; their photos are already covered by field-dock extractions'),
                     ('inventory_log', 'mirror of the inventory page log (handled from the inventory source)')):
        if isinstance(doc.get(key), list):
            plan.gap(src, key, len(doc[key]), why)


# ── adapter: canvas-pages/_data/field-dock/inventory.json ────────────────────
def adapt_inventory(src, doc, plan: Plan):
    items = doc.get('items') if isinstance(doc, dict) else None
    if not isinstance(items, list):
        plan.gap(src, 'whole file', 1, 'no "items" list (shape not recognised)')
        return
    log = doc.get('log') if isinstance(doc.get('log'), list) else []
    voided = {r.get('voids') for r in log if isinstance(r, dict) and r.get('action') == 'void'}
    real = [r for r in log if isinstance(r, dict) and r.get('action') != 'void' and r.get('id') not in voided]
    plan.source_rows[src] = len(items)
    for it in items:
        name = _text(it.get('name')) if isinstance(it, dict) else None
        touched = [r for r in real if r.get('item') == name]
        if not name or not touched:
            # an item nobody has counted (or whose only count was voided) is page seed/demo data,
            # not the business's stock: never imported as fact
            plan.gap(src, f'item {name or "?"}', 1, 'no real (non-voided) count in the log; page seed values '
                                                   'are not business data, the owner has to give a count')
            continue
        pkey = f'{REF_PREFIX}{src}#product:{it.get("id", _slug(name))}'
        plan.add(pkey, 'product', {'name': _clip(name, 1000), 'category': _clip(_text(it.get('cat')), 1000),
                                   'unit': _clip(_text(it.get('unit')), 1000), 'unit_cost': _num(it.get('cost'))},
                 words=f'inventory item {name}')
        for r in touched:
            if r.get('action') == 'count' and _num(r.get('qty')) is not None:
                plan.add(f'{REF_PREFIX}{src}#stock:{r.get("id")}', 'stock_move', {
                    'product_id': Ref(pkey), 'type': 'count', 'qty': r['qty'], 'counted': r['qty'],
                    'date': r['ts'][:10] if isinstance(r.get('ts'), str) and len(r['ts']) >= 10 else None,
                    'reason': _clip(f'count by {r.get("who") or "unknown"}', 1000)}, words=f'stock count {r.get("id")}')
            else:
                plan.gap(src, f'log action {r.get("action")!r}', 1, 'only counts are imported as stock moves')


# ── adapter: canvas-pages/_data/field-dock/extractions.json ──────────────────
_DOC_KIND = {'work order': 'work_order', 'receipt': 'receipt', 'invoice': 'other', 'photo': 'photo', 'plan': 'plan',
             'contract': 'contract'}


def adapt_extractions(src, doc, plan: Plan):
    images = doc.get('images') if isinstance(doc, dict) else None
    if isinstance(images, dict):
        images = list(images.values())
    if not isinstance(images, list):
        plan.gap(src, 'whole file', 1, 'no "images" collection (shape not recognised)')
        return
    plan.source_rows[src] = len(images)
    for im in images:
        url = _text(im.get('image')) if isinstance(im, dict) else None
        if not url:
            plan.gap(src, 'extraction without an image path', 1, 'a document needs its file')
            continue
        dt = (_text(im.get('doc_type')) or '').lower()
        notes = [n for n in (('Job (as labelled on the field dock): ' + im['job']) if _text(im.get('job')) else None,
                             ('Summary: ' + im['summary']) if _text(im.get('summary')) else None,
                             ('Legibility: ' + im['legibility']) if _text(im.get('legibility')) else None,
                             f'Extracted by {im.get("extracted_by")} at {im.get("extracted_at")}'
                             if im.get('extracted_by') else None,
                             f'Imported from {src}.') if n]
        # readers = who read the page (text); the second reader's per-field verdict rides on each extracted field
        readers = []
        if _text(im.get('extracted_by')):
            readers.append(_clip(f'A: {im["extracted_by"]} at {im.get("extracted_at")}', 1000))
        b = im.get('second_reader') if isinstance(im.get('second_reader'), dict) else None
        if b and b.get('model'):
            readers.append(_clip(f'B: {b.get("model")} ({b.get("status")}) at {b.get("at")}', 1000))
        comp = im.get('comparison') if isinstance(im.get('comparison'), dict) else {}
        verdicts = comp.get('fields') if isinstance(comp.get('fields'), dict) else {}
        extracted = None
        if isinstance(im.get('fields'), list):
            extracted = []
            for i, f in enumerate(im['fields']):
                if isinstance(f, dict):
                    f = dict(f)
                    if str(i) in verdicts:
                        f['second_reader'] = verdicts[str(i)]
                    extracted.append(f)
        if isinstance(comp.get('counts'), dict):
            notes.insert(0, 'Second-reader comparison: ' + json.dumps(comp['counts'], ensure_ascii=False))
        for k in ('conflicts_with_filed_data', 'missing', 'calculations'):
            if isinstance(im.get(k), list) and im[k]:
                notes.insert(-1, f'{k.replace("_", " ").capitalize()}: ' + json.dumps(im[k], ensure_ascii=False))
        plan.add(f'{REF_PREFIX}{src}#doc:{url}', 'document', {
            'file_url': _clip(url, 1000), 'kind': _DOC_KIND.get(dt, 'other'),
            'title': _clip(_text(im.get('title')) or url.rsplit('/', 1)[-1], 1000),
            'extracted': extracted,
            'line_items': [f for f in im['line_items'] if isinstance(f, dict)] if isinstance(im.get('line_items'), list) else None,
            'transcription': _clip(_text(im.get('transcription')), 50000),
            'readers': readers or None,
            'notes': _clip('\n'.join(notes), 50000)}, words=f'field-dock extraction {url.rsplit("/", 1)[-1]}')
    if doc.get('failed'):
        plan.gap(src, 'failed extractions', len(doc['failed']) if isinstance(doc['failed'], (list, dict)) else 1,
                 'the extraction pass failed on these images; nothing to import')


ADAPTERS = {SRC_JOBS: adapt_jobs, SRC_FIELD: adapt_field, SRC_INVENTORY: adapt_inventory,
            SRC_EXTRACTIONS: adapt_extractions}


def find_mapping(sources: dict):
    """(source key, mapping) of the run's canvas-data mapping, (None, None) if there is none."""
    keys = [k for k in sources if _canvas.is_mapping_source(k)]
    if len(keys) > 1:
        raise ImportRefused('mapping_ambiguous', 'more than one import-mapping.json in one run: send exactly one')
    return (keys[0], sources[keys[0]]) if keys else (None, None)


def check_mapping(sources: dict, registry):
    """Validate the run's mapping against this business's live schema; refuse the whole run if it is wrong."""
    src, mapping = find_mapping(sources)
    if src is None:
        return None
    problems = _canvas.validate_mapping(mapping, registry)
    if problems:
        raise ImportRefused('mapping_invalid', f'the import mapping has {len(problems)} problem(s); nothing was '
                                               'imported. ' + '; '.join(f'{p["where"]}: {p["problem"]}'
                                                                         for p in problems[:5]),
                            detail={'problems': problems[:200]})
    return src, mapping


def build_plan(sources: dict, *, canvas=None, registry=None) -> Plan:
    """canvas = check_mapping()'s (mapping source, mapping), validated against `registry`."""
    plan = Plan()
    for name in sources:
        if _canvas.is_mapping_source(name) or (_canvas.is_canvas_source(name) and canvas is not None):
            continue
        if _canvas.is_canvas_source(name):
            plan.gap(name, 'whole file', 1, 'a canvas _data store needs an import mapping in the same run')
        elif name not in ADAPTERS:
            plan.gap(name, 'whole file', 1, 'no importer adapter for this source')
    # fixed order: contacts/jobs before things that point at them. Explicit by-name calls (no table
    # dispatch) so the agent-writable-IO guard can trace every callee.
    if SRC_JOBS in sources:
        adapt_jobs(SRC_JOBS, sources[SRC_JOBS], plan)
    if SRC_FIELD in sources:
        adapt_field(SRC_FIELD, sources[SRC_FIELD], plan)
    if SRC_INVENTORY in sources:
        adapt_inventory(SRC_INVENTORY, sources[SRC_INVENTORY], plan)
    if SRC_EXTRACTIONS in sources:
        adapt_extractions(SRC_EXTRACTIONS, sources[SRC_EXTRACTIONS], plan)
    if canvas is not None:
        _canvas.plan_canvas(sources, canvas[0], canvas[1], registry, plan)
    return plan


# ── apply ────────────────────────────────────────────────────────────────────
def existing_keys(store) -> dict:
    """import key -> (collection, record id), from append-only `created` activity rows.

    Only rows written by the importer itself count (channel 'import'). The tenant's agent can put any
    text in source.ref, but it can never write channel 'import' (AGENT_CHANNELS excludes it), so a
    forged `import:` ref cannot make the importer skip, or link to, a record it did not create.
    """
    with store._read() as conn:
        rows = conn.execute("SELECT ref, collection, record_id FROM activity WHERE type = 'created' "
                            "AND channel = 'import' AND ref LIKE ?", (REF_PREFIX + '%',)).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def _resolve(data, ids, dropped):
    out = {}
    for k, v in data.items():
        if isinstance(v, Ref):
            if v.key in ids:
                out[k] = ids[v.key]
            else:
                dropped.append(k)
        else:
            out[k] = v
    return out


def apply_plan(store, plan: Plan, *, run_by: str | None = None, outcomes: dict | None = None) -> dict:
    from services.biz.schema import SchemaError
    if plan.jobs_tenant is not None and plan.jobs_tenant != store.tenant:
        raise ImportRefused('tenant_mismatch', 'The jobs file belongs to a different business')
    have = existing_keys(store)
    ids = {k: rid for k, (_c, rid) in have.items()}
    if plan.quotes:
        # Imports are additive. Never silently amend a frozen version or add
        # a second open estimate when an earlier revision is still current.
        with store._read() as conn:
            for key, q in plan.quotes.items():
                job_id = ids.get(q['job_id'].key)
                if key in ids:
                    old = conn.execute("SELECT data FROM records WHERE collection='estimate' AND id=?",
                                       (ids[key],)).fetchone()
                    previous = json.loads(old[0]) if old else {}
                    if any(previous.get(k) != q[k] for k in ('content_hash', 'total', 'subtotal', 'lines')):
                        raise ImportRefused('quote_identity_conflict', 'A frozen quote changed under the same version')
                elif job_id and q['status'] in ('issued', 'sent') and conn.execute(
                    "SELECT 1 FROM records WHERE collection='estimate' AND archived_at IS NULL "
                    "AND json_extract(data,'$.job_id')=? AND json_extract(data,'$.status') IN ('issued','sent')",
                    (job_id,)).fetchone():
                    raise ImportRefused('quote_revision_conflict', 'A previous estimate is still open on this job')
    per = {}
    rejects = []
    if any(c == 'job' and 'gen_contract_price' in d for _k, c, d, _w in plan.items):
        job_spec = store.registry.get('job') or {}
        if 'gen_contract_price' not in (job_spec.get('fields') or {}):
            store.adopt_library_field('job', 'gen_contract_price', by=BY,
                                      source={'channel': 'import', 'ref': REF_PREFIX + 'adopt:job.gen_contract_price'})
    for key, coll, data, words in plan.items:
        row = per.setdefault(coll, {'planned': 0, 'created': 0, 'already_imported': 0, 'merged_in_run': 0,
                                    'rejected': 0})
        row['planned'] += 1
        if key in have and have[key][0] == coll:
            row['already_imported'] += 1
            if outcomes is not None:
                outcomes[key] = 'already_imported'
            continue
        if key in ids:
            # the same item planned again in this run (a repeat customer, a shared phone, a repeated id):
            # it already exists, so this copy is merged into it, never created twice
            row['merged_in_run'] += 1
            if outcomes is not None:
                outcomes.setdefault(key, 'merged_in_run')
            continue
        dropped = []
        clean = _resolve(data, ids, dropped)
        if dropped and key in plan.required_links:
            row['rejected'] += 1
            if outcomes is not None:
                outcomes[key] = 'rejected'
            rejects.append({'key': key, 'collection': coll, 'code': 'quote_parent_missing', 'fields': dropped})
            continue
        try:
            rec = store.create(coll, clean, by=BY, identifiers=plan.id_values.get(key),
                               source={'channel': 'import', 'ref': key,
                                       'words': _clip(f'importer {IMPORTER_VERSION}'
                                                      + (f' run by {run_by}' if run_by else '')
                                                      + f': {words or key}', 4000)})
        except SchemaError as exc:
            row['rejected'] += 1
            if outcomes is not None:
                outcomes[key] = 'rejected'
            rejects.append({'key': key, 'collection': coll, 'code': exc.code,
                            'fields': [f.get('field') for f in exc.extra.get('fields', [])][:10],
                            'dropped_refs': dropped})
            continue
        ids[key] = rec['id']
        row['created'] += 1
        if outcomes is not None:
            outcomes[key] = 'created'
        if dropped:
            rejects.append({'key': key, 'collection': coll, 'code': 'ref_dropped', 'fields': dropped,
                            'note': 'created without these links: the record they point at was not imported'})
    return {'collections': per, 'rejects': rejects}


def recompute_checks(store, plan: Plan) -> list:
    """Running totals recomputed from the imported records (never imported), compared to the recorded ones."""
    out = []
    for chk in plan.checks:
        if chk['kind'] != 'running_totals':
            continue
        prefix = f'{REF_PREFIX}{chk["source"]}#job:'
        with store._read() as conn:
            jobs = conn.execute("SELECT r.id, r.data FROM records r JOIN activity a ON a.record_id = r.id "
                                "AND a.type = 'created' AND a.channel = 'import' AND r.collection = 'job' "
                                "WHERE a.ref LIKE ? AND r.archived_at IS NULL",
                                (prefix + '%',)).fetchall()
            job_ids = [j[0] for j in jobs]
            revenue = round(sum(json.loads(j[1]).get('gen_contract_price') or 0 for j in jobs), 2)
            cost = 0.0
            if job_ids:
                marks = ','.join('?' * len(job_ids))
                cost = conn.execute(f"SELECT TOTAL(json_extract(data, '$.amount')) FROM records WHERE "
                                    f"collection = 'cost_entry' AND archived_at IS NULL AND "
                                    f"json_extract(data, '$.job_id') IN ({marks})", job_ids).fetchone()[0] or 0.0
        net = round(revenue - cost, 2)
        rec = chk['recorded']
        out.append({'source': chk['source'], 'recorded': rec,
                    'recomputed': {'jobs': len(jobs), 'revenue': revenue, 'cost': round(cost, 2), 'net_profit': net,
                                   'net_margin_pct': round(100 * net / revenue, 1) if revenue else None},
                    'delta': {'jobs': len(jobs) - rec['jobs'] if _num(rec.get('jobs')) is not None else None,
                              'revenue': round(revenue - rec['revenue'], 2) if _num(rec.get('revenue')) is not None else None,
                              'net_profit': round(net - rec['net_profit'], 2) if _num(rec.get('net_profit')) is not None else None}})
    return out


_RUN_LOCKS = {}
_RUN_LOCKS_GUARD = threading.Lock()


def _run_lock(store):
    """One live import at a time per database file in this process (two concurrent runs could both miss a key)."""
    with _RUN_LOCKS_GUARD:
        return _RUN_LOCKS.setdefault(str(Path(store.path).resolve()), threading.Lock())


DB_FILES = ('business.db', 'business.db-wal')
SNAPSHOT_TRIES = 8


def _stat_sig(path: Path):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _copy_offline_files(db_dir, dest):
    """Standalone CLI only, in a process with no live database handles.

    Preserve the byte-for-byte offline preview contract, including the shared-memory
    index. Never use a raw file copy in an app worker that may own SQLite locks.
    """
    for _ in range(SNAPSHOT_TRIES):
        before = {n: _stat_sig(db_dir / n) for n in DB_FILES}
        for n in DB_FILES:
            if before[n] is not None:
                with open(db_dir / n, 'rb') as src, open(dest / n, 'wb') as out:
                    shutil.copyfileobj(src, out)
            elif (dest / n).exists():
                os.replace(dest / n, dest / (n + '.stale'))
        if {n: _stat_sig(db_dir / n) for n in DB_FILES} == before:
            break
    else:
        raise ImportRefused('snapshot_unstable', 'the business database kept changing while it was copied for '
                                                 'the dry run; try again')
    return before['business.db'] is not None


@contextmanager
def _snapshot_errors():
    """Report invalid inputs through the importer, including errors from backup itself."""
    try:
        yield
    except sqlite3.DatabaseError as exc:
        if getattr(exc, 'sqlite_errorcode', None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise ImportRefused('snapshot_unstable', 'Database busy during preview. Try again.') from exc
        raise ImportRefused('snapshot_unreadable', 'the dry-run copy of the business database did not verify') from exc


def snapshot_db(db_dir: Path, dest: Path, tenant: str) -> dict:
    """Back up the committed SQLite database and copy the custom schema into a dedicated preview directory.

    A raw file close can release the entire process's POSIX locks, including those held by the
    store's connection pool. Let SQLite own all live database handles. A read-only source may
    update the WAL index, but cannot migrate the database or checkpoint on close.
    """
    db_dir, dest = Path(db_dir), Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    live = db_dir / 'business.db'
    if (db_dir.resolve() == dest.resolve() or (dest / 'schema').is_symlink()
            or (dest / 'business.db').is_symlink()
            or (live.exists() and (dest / 'business.db').exists() and live.samefile(dest / 'business.db'))):
        raise ImportRefused('snapshot_unreadable', 'preview needs a separate destination')
    if not live.exists():
        if (dest / 'business.db').exists():
            raise ImportRefused('snapshot_unreadable', 'preview needs an empty destination for a new database')
        return _verify_snapshot(db_dir, dest, tenant, False)

    # Connection.backup retries SQLITE_BUSY/LOCKED indefinitely without a progress callback.
    retries = 0

    def progress(status, remaining, total):
        nonlocal retries
        if status == sqlite3.SQLITE_OK:
            retries = 0
        elif status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            retries += 1
            if retries >= SNAPSHOT_TRIES:
                raise ImportRefused('snapshot_unstable', 'Database busy during preview. Try again.')

    uri = live.resolve().as_uri() + '?mode=ro'
    with _snapshot_errors(), closing(sqlite3.connect(uri, uri=True, timeout=0.25 * SNAPSHOT_TRIES)) as source:
        with closing(sqlite3.connect(dest / 'business.db')) as target:
            # Pin the source view between steps so concurrent commits cannot restart
            # the backup indefinitely. Bounded steps expose successful progress.
            source.execute('BEGIN')
            source.execute('SELECT count(*) FROM sqlite_schema').fetchone()
            source.backup(target, pages=128, progress=progress)
    return _verify_snapshot(db_dir, dest, tenant, True)


def _verify_snapshot(db_dir, dest, tenant, exists):
    overlay = db_dir / 'schema' / 'custom'
    copied = dest / 'schema' / 'custom'
    if copied.exists():
        # A merge would leave stale collections active on a second preview.
        previous = Path(tempfile.mkdtemp(prefix='.previous-schema-', dir=dest))
        copied.rename(previous / 'custom')
    if overlay.is_dir():
        shutil.copytree(overlay, copied)
    if not exists:
        return {'existed': False}
    with _snapshot_errors(), closing(sqlite3.connect(str(dest / 'business.db'))) as conn:
        integrity = conn.execute('PRAGMA integrity_check').fetchone()[0]
        row = conn.execute("SELECT value FROM meta WHERE key = 'tenant'").fetchone()
    if integrity != 'ok':
        raise ImportRefused('snapshot_unreadable', 'the dry-run copy of the business database did not verify')
    if row is None or row[0] != tenant:
        raise ImportRefused('tenant_mismatch', 'this business database belongs to another tenant; refused')
    return {'existed': True}


def _apply_and_report(target, plan, report, *, run_by):
    outcomes = {}
    report.update(apply_plan(target, plan, run_by=run_by, outcomes=outcomes))
    report['checks'] = recompute_checks(target, plan)
    if plan.canvas is not None:
        _canvas.seed_counters(target, plan, by=BY)
        _canvas.store_report(plan, outcomes, report['rejects'])
        report['canvas_data'] = plan.canvas
    report['counts_after'] = target.collection_counts()


def _new_report(tenant, plan, dry_run):
    return {'importer': IMPORTER_VERSION, 'tenant': tenant, 'dry_run': bool(dry_run),
            'source_rows': plan.source_rows, 'unmapped': plan.unmapped}


@contextmanager
def _dry_store(db_dir, tenant, *, offline=False):
    from services.biz.store import BizStore
    with tempfile.TemporaryDirectory(prefix='biz-import-dry-') as tmp:
        if offline:
            exists = _copy_offline_files(db_dir, Path(tmp))
            _verify_snapshot(db_dir, Path(tmp), tenant, exists)
        else:
            snapshot_db(db_dir, Path(tmp), tenant)
        copy = BizStore(Path(tmp), tenant)
        try:
            yield copy
        finally:
            copy.close()


def run_spreadsheet(store, body, *, dry_run=True, run_by=BY, agent=False):
    """One mapped CSV per request. A proposal never applies, even on the dedicated apply endpoint."""
    from services.biz import importer_sheet
    sheet = importer_sheet.parse(body, dry_run=dry_run)
    if 'proposed_mapping' in sheet:
        return sheet
    if dry_run:
        with _dry_store(store.db_dir, store.tenant) as copy:
            return importer_sheet.load(copy, sheet, dry_run=True, by=run_by, agent=agent)
    with _run_lock(store):
        return importer_sheet.load(store, sheet, dry_run=False, by=run_by, agent=agent)


def run_dry_at(db_dir: Path, tenant: str, sources: dict, *, run_by: str | None = None) -> dict:
    """Standalone CLI preview only. The calling process must not hold any live store handles."""
    return _preview(Path(db_dir), tenant, sources, run_by=run_by, offline=True)


def _preview(db_dir, tenant, sources, *, run_by, offline=False):
    if not isinstance(sources, dict) or not sources:
        raise ImportRefused('no_sources', 'nothing to import')
    with _dry_store(db_dir, tenant, offline=offline) as copy:
        canvas = check_mapping(sources, copy.registry)
        plan = build_plan(sources, canvas=canvas, registry=copy.registry)
        report = _new_report(tenant, plan, True)
        report['counts_before'] = copy.collection_counts()
        _apply_and_report(copy, plan, report, run_by=run_by)
    return report


def run(store, sources: dict, *, dry_run: bool = True, expect_tenant: str | None = None,
        run_by: str | None = None) -> dict:
    """Import `sources` ({relative source path: parsed JSON}) into this tenant's store.

    dry_run: use the identical apply path on a temporary SQLite backup.
    expect_tenant: the tenant the caller believes it is importing for; a mismatch is refused.
    """
    if expect_tenant is not None and expect_tenant != store.tenant:
        raise ImportRefused('tenant_mismatch', f'import is for tenant {expect_tenant!r} but this business database '
                                               f'belongs to {store.tenant!r}; refused')
    if not isinstance(sources, dict) or not sources:
        raise ImportRefused('no_sources', 'nothing to import')
    if dry_run:
        return _preview(store.db_dir, store.tenant, sources, run_by=run_by)
    canvas = check_mapping(sources, store.registry)
    plan = build_plan(sources, canvas=canvas, registry=store.registry)
    report = _new_report(store.tenant, plan, False)
    with _run_lock(store):
        report['counts_before'] = store.collection_counts()
        _apply_and_report(store, plan, report, run_by=run_by)
    return report


def main(argv=None):
    """In-container entry: `python3 -m services.biz.importer [--apply] [--expect-tenant T] < bundle.json`.

    The bundle is {"sources": {path: json}}. The store is this container's own (env), never a path.
    """
    import argparse
    import sys
    from services.biz.schema import SchemaError
    from services.biz.store import BizStore, resolve_location
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true', help='write to the live db (default: dry run)')
    ap.add_argument('--expect-tenant', required=True)
    ap.add_argument('--backup-to', help='file name inside the db dir for a verified pre-import backup')
    a = ap.parse_args(argv)
    bundle = json.load(sys.stdin)
    try:
        tenant, db_dir = resolve_location(hosted=True)
    except SchemaError as exc:
        print(json.dumps({'refused': exc.code, 'message': exc.message}))
        return 3
    if not a.apply:
        # Never construct a live BizStore for a preview. Migrations belong on the copy.
        try:
            if a.expect_tenant != tenant:
                raise ImportRefused('tenant_mismatch', f'import is for tenant {a.expect_tenant!r} but this '
                                                       f'container is {tenant!r}; refused')
            print(json.dumps(run_dry_at(db_dir, tenant, bundle.get('sources') or {}), default=str))
            return 0
        except ImportRefused as exc:
            print(json.dumps({'refused': exc.code, 'message': exc.message, **(exc.detail or {})}))
            return 3
        except SchemaError as exc:
            print(json.dumps({'refused': exc.code, 'message': exc.message}))
            return 3
    try:
        store = BizStore(db_dir, tenant)
    except SchemaError as exc:
        print(json.dumps({'refused': exc.code, 'message': exc.message}))
        return 3
    try:
        if a.backup_to:
            if '/' in a.backup_to or not a.backup_to.startswith('business.db.bak-pre-import-'):
                print(json.dumps({'refused': 'bad_backup_name'}))
                return 2
            b = store.backup_to(store.db_dir / a.backup_to)
            if not b.get('verified'):
                print(json.dumps({'refused': 'backup_not_verified', 'backup': b}))
                return 4
        rep = run(store, bundle.get('sources') or {}, dry_run=False, expect_tenant=a.expect_tenant)
        print(json.dumps(rep, default=str))
        return 0
    except ImportRefused as exc:
        print(json.dumps({'refused': exc.code, 'message': exc.message, **(exc.detail or {})}))
        return 3
    finally:
        store.close()


if __name__ == '__main__':
    raise SystemExit(main())

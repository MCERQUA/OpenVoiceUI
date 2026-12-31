"""CSV adapter for the business importer. No filesystem paths, caller-selected IDs or schema changes."""
import csv
import hashlib
import io
import json
import re
from collections import defaultdict

from services.biz.importer import ImportRefused
from services.biz.schema import SchemaError, contains_card_number

_FIELDS = {
    'contact': 'name phone email address city state zip company_name lead_source notes'.split(),
    'job': 'title job_number phone email address service_type status scheduled_at completed_at notes'.split(),
    'product': 'name sku category size unit unit_cost supplier notes'.split(),
}
_REQUIRED = {'contact': ('name',), 'job': ('title', 'job_number'), 'product': ('name', 'sku')}
_ALIASES = {'name': ('customer name', 'contact name', 'full name'), 'phone': ('mobile', 'phone number'),
            'email': ('email address', 'e mail'), 'title': ('job title', 'task'),
            'job_number': ('job no', 'job #'), 'sku': ('item code', 'product code')}


def _label(s):
    return re.sub(r'[_\s-]+', ' ', s.strip().casefold())


def _missing(collection, mapping):
    needed = [k for k in _REQUIRED[collection] if k not in mapping]
    if collection == 'contact' and not {'phone', 'email'}.intersection(mapping):
        needed.append('phone or email')
    return needed


def parse(body, *, dry_run):
    if not isinstance(body, dict) or set(body) - {'source', 'collection', 'csv', 'mapping'}:
        raise ImportRefused('invalid_sheet', 'Send only source, collection, csv and optional mapping. '
                             'Export workbooks as UTF-8 CSV.')
    coll, source, text = (body.get(k) for k in ('collection', 'source', 'csv'))
    if not isinstance(coll, str) or coll not in _FIELDS:
        raise ImportRefused('unsupported_collection', 'Choose contact, job or product.')
    if (not isinstance(source, str) or not re.fullmatch(r'[^/\\\x00-\x1f]{1,160}\.csv', source, re.I)
            or contains_card_number(source)):
        raise ImportRefused('invalid_source', 'Supply a CSV filename without a path.')
    if not isinstance(text, str) or '\x00' in text or len(text) > 1048576:
        raise ImportRefused('invalid_csv', 'Send UTF-8 CSV text up to 1 MiB.')
    try:
        if len((source + text).encode('utf-8')) > 1048576:
            raise ImportRefused('sheet_too_large', 'CSV exceeds 1 MiB.')
        reader = csv.reader(io.StringIO(text.removeprefix('\ufeff'), newline=''), strict=True)
        headers = next(reader, [])
        labels = [_label(h) for h in headers]
        if (not headers or len(headers) > 100 or sum(map(len, headers)) > 1024 or '' in labels
                or len(set(labels)) != len(labels) or contains_card_number(headers)):
            raise ImportRefused('invalid_header', 'Use 1–100 unique nonblank column names, up to 1024 characters total.')
        rows = []
        for row in reader:
            if len(rows) >= 5000 or len(row) > 100:
                raise ImportRefused('sheet_too_large', 'Split the export into files of up to 5000 rows and 100 columns.')
            rows.append(row)
    except (csv.Error, UnicodeError) as exc:
        raise ImportRefused('invalid_csv', 'Malformed or oversized CSV field. Check encoding and quotes.') from exc

    if 'mapping' not in body:
        if not dry_run:
            raise ImportRefused('mapping_required', 'Confirm the column mapping before applying.')
        proposed = {}
        for field in _FIELDS[coll]:
            aliases = ('item', 'product name') if coll == 'product' and field == 'name' else _ALIASES.get(field, ())
            matches = [h for h, label in zip(headers, labels) if label in (_label(field), *aliases)]
            if len(matches) == 1:
                proposed[field] = matches[0]
        return dict(collection=coll, source=source, headers=headers, fields=_FIELDS[coll], total=len(rows),
                    dry_run=True, proposed_mapping=proposed, missing=_missing(coll, proposed))
    mapping = body['mapping']
    if (not isinstance(mapping, dict) or set(mapping) - set(_FIELDS[coll])
            or any(not isinstance(v, str) for v in mapping.values()) or len(set(mapping.values())) != len(mapping)):
        raise ImportRefused('mapping_invalid', 'Map each supported field to a different header.')
    if set(mapping.values()) - set(headers):
        raise ImportRefused('unknown_column', 'Mapped column absent from the export.',
                            {'fields': [k for k, v in mapping.items() if v not in headers]})
    missing = _missing(coll, mapping)
    if missing:
        raise ImportRefused('missing_columns', 'Map required columns: ' + ', '.join(missing), {'missing': missing})
    return dict(source=source, collection=coll, mapping=mapping, headers=headers, rows=rows)


def _phone(value):
    if not re.fullmatch(r'\+?[0-9(). -]+', value):
        return ''
    digits = re.sub(r'\D', '', value)
    if not 7 <= len(digits) <= 15:
        return ''
    return digits[1:] if len(digits) == 11 and digits.startswith('1') else digits


def _keys(coll, data):
    fields = {'contact': ('phone', 'email'), 'job': ('job_number',), 'product': ('sku',)}[coll]
    for field in fields:
        if not isinstance(data.get(field), str):
            continue
        value = data[field].strip()
        if field == 'phone':
            value = _phone(value)
        elif field == 'email':
            value = value.casefold()
        if value:
            yield field, value


class _Skip(Exception):
    """A bad row must not cause an arbitrary match or conceal the reason."""


def _match(index, coll, data):
    found, reason = None, None
    for key in _keys(coll, data):
        matches = index.get(key)
        if matches:
            if len(matches) > 1:
                raise _Skip('ambiguous_identity')
            rid = next(iter(matches))
            if found is not None and rid != found:
                raise _Skip('identity_conflict')
            if found is None:
                found, reason = rid, key[0]
    return found, reason


def _data(sheet, raw, index):
    coll = sheet['collection']
    data = {k: raw[h].strip() for k, h in sheet['mapping'].items() if raw[h].strip()}
    if any(k not in data for k in _REQUIRED[coll]):
        raise _Skip('missing_required_value')
    if 'phone' in data and not _phone(data['phone']):
        raise _Skip('invalid_phone')
    if 'email' in data and not re.fullmatch(r'[^@\s]+@[^@\s]+', data['email']):
        raise _Skip('invalid_email')
    if {'phone', 'email'}.intersection(sheet['mapping']) and not {'phone', 'email'}.intersection(data):
        raise _Skip('missing_identity')
    if coll == 'job' and ('phone' in data or 'email' in data):
        contact, _ = _match(index, 'contact', data)
        if not contact:
            raise _Skip('contact_not_found')
        data.pop('phone', None)
        data.pop('email', None)
        data['contact_id'] = contact
    if 'unit_cost' in data:
        if not re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,4})?', data['unit_cost']):
            raise _Skip('invalid_unit_cost')
        data['unit_cost'] = float(data['unit_cost'])
    return data


def _record_row(store, conn, sheet, row, n, index, seen, by, agent):
    coll, source = sheet['collection'], sheet['source']
    if len(row) != len(sheet['headers']):
        raise _Skip('column_count')
    if contains_card_number(row):
        raise _Skip('card_number_refused')
    raw = dict(zip(sheet['headers'], row))
    event = dict(source=source, row_number=n, row=raw, mapping=sheet['mapping'])
    ref = 'sheet:' + hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()
    if ref in seen:
        return 'matched', 'already_imported'

    data = _data(sheet, raw, index)
    rid, reason = _match(index, coll, data)
    outcome = 'matched'
    if rid and coll == 'job' and 'contact_id' in data:
        linked = store.get_on(conn, coll, rid)['data'].get('contact_id')
        if linked and linked != data['contact_id']:
            raise _Skip('identity_conflict')
    if not rid:
        # Agent input stays subject to the normal channel, field and pack restrictions.
        provenance = dict(channel='web' if agent else 'import', ref=ref, words=f'{source} row {n}')
        try:
            rec = store.create(coll, data, by=by, agent=agent, source=provenance, conn=conn)
        except SchemaError as exc:
            if exc.status in (413, 422):
                raise _Skip(exc.code) from exc
            raise
        rid = rec['id']
        for key in _keys(coll, rec['data']):
            index[key].add(rid)
        outcome, reason = 'new', 'created'
    store.note_activity(collection=coll, record_id=rid, type_='spreadsheet_import', by=by,
                        source={'channel': 'import', 'ref': ref}, diff=event, conn=conn)
    seen.add(ref)
    return outcome, reason


def load(store, sheet, *, dry_run, by, agent):
    coll, source = sheet['collection'], sheet['source']
    report = dict(collection=coll, source=source, dry_run=dry_run, total=len(sheet['rows']),
                  new=0, matched=0, skipped=0, rows=[])
    # BEGIN IMMEDIATE covers matching, creates AND matched-row provenance across workers.
    with store._tx() as conn:
        index = defaultdict(set)
        for kind in (('contact', 'job') if coll == 'job' else (coll,)):
            for rid, blob in conn.execute('SELECT id,data FROM records WHERE collection=? AND archived_at IS NULL',
                                          (kind,)):
                for key in _keys(kind, json.loads(blob)):
                    index[key].add(rid)
        seen = {r[0] for r in conn.execute("SELECT ref FROM activity WHERE collection=? AND type='spreadsheet_import'",
                                           (coll,))}
        for n, row in enumerate(sheet['rows'], 2):
            try:
                outcome, reason = _record_row(store, conn, sheet, row, n, index, seen, by, agent)
            except _Skip as exc:
                outcome, reason = 'skipped', str(exc)
            report[outcome] += 1
            report['rows'].append(dict(row=n, outcome=outcome, reason=reason))
    return report

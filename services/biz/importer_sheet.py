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
    if collection == 'contact':
        if 'company_name' in mapping and 'name' in needed:
            needed.remove('name')
        if not {'phone', 'email', 'address'}.intersection(mapping):
            needed.append('phone, email or address')
    return needed


def parse(body, *, dry_run):
    if not isinstance(body, dict) or set(body) - {'source', 'collection', 'csv', 'mapping', 'same_phone_other_name'}:
        raise ImportRefused('invalid_sheet', 'Send source, collection, csv, optional mapping and contact conflict policy. '
                             'Export workbooks as UTF-8 CSV.')
    coll, source, text = (body.get(k) for k in ('collection', 'source', 'csv'))
    if not isinstance(coll, str) or coll not in _FIELDS:
        raise ImportRefused('unsupported_collection', 'Choose contact, job or product.')
    policy = body.get('same_phone_other_name', 'skip')
    if policy not in ('skip', 'create') or ('same_phone_other_name' in body and coll != 'contact'):
        raise ImportRefused('invalid_sheet', 'For contacts, same_phone_other_name must be skip or create.')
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
            if coll == 'contact' and field == 'phone':
                aliases = (*aliases, 'mobile phone', 'work phone', 'home phone', 'cell phone', 'phone 1', 'phone 2')
            if coll == 'contact' and field == 'company_name':
                aliases = ('company',)
            matches = [h for h, label in zip(headers, labels) if label in (_label(field), *aliases)]
            if coll == 'contact' and field == 'name' and not matches:
                parts = [headers[labels.index(f)] for f in ('first name', 'last name') if f in labels]
                if parts:
                    proposed[field] = parts
            elif coll == 'contact' and field == 'phone' and len(matches) > 1:
                proposed[field] = matches
            elif len(matches) == 1:
                proposed[field] = matches[0]
        used = {h for value in proposed.values() for h in (value if isinstance(value, list) else [value])}
        return dict(unmapped_columns=[h for h in headers if h not in used],
                    collection=coll, source=source, headers=headers, fields=_FIELDS[coll], total=len(rows),
                    dry_run=True, proposed_mapping=proposed, missing=_missing(coll, proposed))
    mapping = body['mapping']
    if not isinstance(mapping, dict) or set(mapping) - set(_FIELDS[coll]):
        raise ImportRefused('mapping_invalid', 'Use only supported fields.')
    columns = {}
    used = set()
    for field, value in mapping.items():
        if isinstance(value, str):
            value = [value]
        elif coll != 'contact' or field not in ('name', 'phone') or not isinstance(value, list):
            raise ImportRefused('mapping_invalid', 'Only contact name and phone accept header lists.')
        if (not value or any(not isinstance(h, str) for h in value)
                or len(set(value)) != len(value) or used.intersection(value)):
            raise ImportRefused('mapping_invalid', 'Map each header once and use nonempty header lists.')
        columns[field] = value
        used.update(value)
    unknown = used.difference(headers)
    if unknown:
        raise ImportRefused('unknown_column', 'Mapped column absent from the export.',
                            {'fields': [k for k, v in columns.items() if unknown.intersection(v)]})
    missing = _missing(coll, mapping)
    if missing:
        raise ImportRefused('missing_columns', 'Map required columns: ' + ', '.join(missing), {'missing': missing})
    return dict(source=source, collection=coll, mapping=mapping, columns=columns, headers=headers, rows=rows,
                unmapped_columns=[h for h in headers if h not in used], same_phone_other_name=policy)


def _phone(value):
    if not re.fullmatch(r'\+?[0-9(). -]+', value):
        return ''
    digits = re.sub(r'\D', '', value)
    if not 7 <= len(digits) <= 15:
        return ''
    return digits[1:] if len(digits) == 11 and digits.startswith('1') else digits


def _keys(coll, data):
    if coll == 'contact':
        phone = _phone(data.get('phone') or '')
        email = (data.get('email') or '').strip().casefold()
        name = (data.get('name') or '').strip().casefold()
        address = (data.get('address') or '').strip().casefold()
        if phone:
            yield 'phone', phone
            if name:
                yield 'phone_name', (phone, name)
        if email:
            yield 'email', email
        if name and address:
            yield 'name_address', (name, address)
    else:
        field = 'job_number' if coll == 'job' else 'sku'
        value = data.get(field)
        if isinstance(value, str) and value.strip():
            yield field, value.strip()


class _Skip(Exception):
    """A bad row must not cause an arbitrary match or conceal the reason."""


def _unique(matches: set) -> str | None:
    if len(matches) > 1:
        raise _Skip('ambiguous_identity')
    return next(iter(matches), None)


def _match(index, coll, data):
    keys = dict(_keys(coll, data))
    if coll != 'contact':
        field, value = next(iter(keys.items()))
        return _unique(index.get((field, value), set())), field

    def find(field: str) -> set:
        return index.get((field, keys.get(field)), set())

    phones, emails = find('phone'), find('email')
    if phones:
        if emails:
            candidates = phones.intersection(emails)
            if not candidates:
                raise _Skip('identity_conflict')
            return _unique(candidates), 'phone'
        # Jobs do not supply customer names. Never pick a household member for them.
        if 'phone_name' not in keys:
            return _unique(phones), 'phone'
        same_name = find('phone_name')
        if not same_name:
            return None, 'same_phone_other_name'
        return _unique(same_name), 'phone'
    if 'phone' in keys or 'email' in keys:
        return _unique(emails), 'email'
    return _unique(find('name_address')), 'name_address'


def _contact_data(sheet: dict, raw: dict, data: dict) -> list[str]:
    """Preserve unusable contact channels without putting them in a sendable field."""
    if 'name' not in data and data.get('company_name'):
        data['name'] = data['company_name']
    notes = [data['notes']] if 'notes' in data else []
    warnings = []
    for h in sheet['columns'].get('phone', []):
        value = raw[h].strip()
        if not value:
            continue
        if 'phone' not in data and len(value) <= 40 and _phone(value):
            data['phone'] = value
        else:
            notes.append(f'{h}: {raw[h]}')
    if 'phone' not in data and any(raw[h].strip() for h in sheet['columns'].get('phone', [])):
        warnings.append('imported_without_phone')
    email = data.get('email')
    if email and (len(email) > 320 or not re.fullmatch(r'[^@\s]+@[^@\s]+', email)):
        h = sheet['mapping']['email']
        notes.append(f'{h}: {raw[h]}')
        del data['email']
        warnings.append('imported_without_email')
    if notes:
        data['notes'] = '\n'.join(notes)
    if not warnings and not {'phone', 'email', 'address'}.intersection(data):
        raise _Skip('missing_identity')
    return warnings


def _data(sheet, raw, index):
    coll = sheet['collection']
    data = {}
    for field, columns in sheet['columns'].items():
        if coll == 'contact' and field == 'phone':
            continue
        value = ' '.join(raw[h].strip() for h in columns if raw[h].strip())
        if value:
            data[field] = value
    warnings = _contact_data(sheet, raw, data) if coll == 'contact' else []
    if any(k not in data for k in _REQUIRED[coll]):
        raise _Skip('missing_required_value')
    if coll == 'job':
        if 'phone' in data and not _phone(data['phone']):
            raise _Skip('invalid_phone')
        if 'email' in data and not re.fullmatch(r'[^@\s]+@[^@\s]+', data['email']):
            raise _Skip('invalid_email')
        if {'phone', 'email'}.intersection(sheet['mapping']) and not {'phone', 'email'}.intersection(data):
            raise _Skip('missing_identity')
        if 'phone' in data or 'email' in data:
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
    return data, warnings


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
        return 'matched', 'already_imported', []

    data, warnings = _data(sheet, raw, index)
    rid, reason = _match(index, coll, data)
    household = reason == 'same_phone_other_name'
    if household and sheet['same_phone_other_name'] == 'skip':
        return 'skipped', reason, warnings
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
        outcome = 'new'
        if not household:
            reason = warnings[0] if warnings else 'created'
    store.note_activity(collection=coll, record_id=rid, type_='spreadsheet_import', by=by,
                        source={'channel': 'import', 'ref': ref}, diff=event, conn=conn)
    seen.add(ref)
    return outcome, reason, warnings


def load(store, sheet, *, dry_run, by, agent):
    coll, source = sheet['collection'], sheet['source']
    report = dict(collection=coll, source=source, dry_run=dry_run, total=len(sheet['rows']),
                  unmapped_columns=sheet['unmapped_columns'], new=0, matched=0, skipped=0, rows=[])
    if coll == 'contact':
        report['same_phone_other_name'] = 0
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
                outcome, reason, warnings = _record_row(store, conn, sheet, row, n, index, seen, by, agent)
            except _Skip as exc:
                outcome, reason, warnings = 'skipped', str(exc), []
            report[outcome] += 1
            if reason == 'same_phone_other_name':
                report['same_phone_other_name'] += 1
            result = dict(row=n, outcome=outcome, reason=reason)
            if warnings:
                result['warnings'] = warnings
            report['rows'].append(result)
    label = {'contact': 'customer', 'job': 'job', 'product': 'product'}[coll]
    if report['total'] != 1:
        label += 's'
    need = 'needs' if report['skipped'] == 1 else 'need'
    report['summary'] = (f"{report['total']} {label} in the file: {report['new']} new, "
                         f"{report['matched']} already here, {report['skipped']} {need} a look.")
    return report

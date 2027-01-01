"""One synthetic business per test. No uploads, live databases or external services."""
import json
import sqlite3
import subprocess
import sys

import pytest

from services.biz import importer
from services.biz.store import BizStore

BASE = '/api/biz/v1/import/spreadsheet'
AUTH = {'X-Agent-Key': 'synthetic-agent'}
CONTACTS = {'collection': 'contact', 'source': 'contacts.csv',
            'csv': '\ufeffCustomer Name,Mobile,Email,Memo\r\n'
                   '"Example, One",+1 (555) 010-0001,one@example.invalid,"  unlisted, note  "\r\n'
                   '" example, ONE ",5550100001,,\r\n'
                   'Other,,ONE@EXAMPLE.INVALID,\r\n'
                   'Bad,,,,extra\r\nMissing,,,\r\n'}
MAP = {'name': 'Customer Name', 'phone': 'Mobile', 'email': 'Email'}
JOBS = dict(source='jobs.csv', collection='job', csv='Task,Number,Mobile\nInstall,J01,5550100001\n'
            'Visit,J02,5550100009\n', mapping=dict(title='Task', job_number='Number', phone='Mobile'))
PRODUCTS = dict(source='catalog.csv', collection='product', csv='Item,SKU,Unit Cost\nHose,001,9.95\n'
                'Hose,001,8\nBad,002,unknown\n', mapping=dict(name='Item', sku='SKU', unit_cost='Unit Cost'))


@pytest.fixture()
def store(tmp_path):
    s = BizStore(tmp_path / 'clients' / 'test-dev' / 'db', 'test-dev')
    yield s
    s.close()


def run(store, body, dry_run=True):
    return importer.run_spreadsheet(store, body, dry_run=dry_run, run_by='agent:test-dev', agent=True)


def counts(store):
    with store._read() as conn:
        return tuple(conn.execute('SELECT count(*) FROM ' + t).fetchone()[0] for t in ('records', 'activity'))


@pytest.mark.parametrize('preview', ['control', 'snapshot', 'spreadsheet', 'legacy'])
def test_preview_preserves_wal_across_processes(store, tmp_path, preview):
    """A raw close on the live file can release the app's locks even with its pool open."""
    def outside(program):
        return subprocess.check_output([sys.executable, '-c', program, str(store.db_dir), store.tenant],
                                       text=True, timeout=30).strip()

    def add(name):
        store.create('contact', {'name': name}, by='app')

    add('Before')
    wal = store.db_dir / 'business.db-wal'
    inode = wal.stat().st_ino
    if preview == 'snapshot':
        importer.snapshot_db(store.db_dir, tmp_path / 'copy', store.tenant)
    elif preview == 'spreadsheet':
        run(store, dict(CONTACTS, mapping=MAP))
    elif preview == 'legacy':
        importer.run(store, {importer.SRC_JOBS: {'jobs': []}}, dry_run=True)
    outside("""
import sys
from pathlib import Path
from services.biz.store import BizStore
other = BizStore(Path(sys.argv[1]), sys.argv[2])
other.create('contact', {'name': 'Other'}, by='worker')
other.close()
""")
    add('After')
    same = wal.exists() and wal.stat().st_ino == inode
    names = json.loads(outside("""
import json, sqlite3, sys
from pathlib import Path
db = (Path(sys.argv[1]) / 'business.db').as_uri()
conn = sqlite3.connect(db + '?mode=ro', uri=True)
rows = conn.execute("SELECT data FROM records WHERE collection='contact'")
print(json.dumps(sorted(json.loads(row[0])['name'] for row in rows)))
conn.close()
"""))
    assert (same, names) == (True, ['After', 'Before', 'Other'])


def test_snapshot_busy_database_has_bounded_retries(tmp_path, monkeypatch):
    conn = sqlite3.connect(tmp_path / 'business.db')
    try:
        conn.execute('BEGIN EXCLUSIVE')
        monkeypatch.setattr(importer, 'SNAPSHOT_TRIES', 1)
        with pytest.raises(importer.ImportRefused) as error:
            importer.snapshot_db(tmp_path, tmp_path / 'copy', 'fixture-a')
        assert error.value.code == 'snapshot_unstable'
    finally:
        conn.close()


def test_snapshot_busy_budget_resets_only_after_progress(store, tmp_path, monkeypatch):
    connect = sqlite3.connect

    class Intermittent(sqlite3.Connection):
        def backup(self, target, *, progress, pages=-1):
            # A one-shot backup never reports a successful intermediate page.
            for remaining in (4, 3, 2):
                progress(sqlite3.SQLITE_BUSY, remaining, 5)
                progress(sqlite3.SQLITE_LOCKED, remaining, 5)
                progress(sqlite3.SQLITE_OK, remaining - 1, 5)
            assert pages > 0
            super().backup(target, pages=pages, progress=progress)

    monkeypatch.setattr(importer, 'SNAPSHOT_TRIES', 3)
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: connect(*a, factory=Intermittent, **kw))
    assert importer.snapshot_db(store.db_dir, tmp_path / 'copy', store.tenant) == {'existed': True}


def test_snapshot_rejects_live_destination_and_schema_alias(store, tmp_path):
    for dest in (store.db_dir, tmp_path / 'alias'):
        if dest != store.db_dir:
            dest.mkdir()
            (dest / 'schema').symlink_to(store.db_dir / 'schema', target_is_directory=True)
        with pytest.raises(importer.ImportRefused) as error:
            importer.snapshot_db(store.db_dir, dest, store.tenant)
        assert error.value.code == 'snapshot_unreadable'


def test_snapshot_reusing_destination_replaces_stale_overlay(store, tmp_path):
    dest = tmp_path / 'copy'
    custom = store.db_dir / 'schema' / 'custom'
    custom.mkdir(parents=True, exist_ok=True)
    (custom / 'current.json').write_text('{}')
    importer.snapshot_db(store.db_dir, dest, store.tenant)
    copied = dest / 'schema' / 'custom'
    (copied / 'stale.json').write_text('{}')
    (custom / 'current.json').write_text('{"n":2}')
    assert importer.snapshot_db(store.db_dir, dest, store.tenant) == {'existed': True}
    assert not (copied / 'stale.json').exists()
    assert (copied / 'current.json').read_text() == '{"n":2}'
    custom.rename(custom.with_name('old'))
    importer.snapshot_db(store.db_dir, dest, store.tenant)
    assert not copied.exists()


@pytest.mark.parametrize('offline', [False, True])
@pytest.mark.parametrize('content', [b'', b'not a database' * 100, None], ids=['empty', 'garbage', 'no-meta'])
def test_unreadable_snapshot_is_refused(tmp_path, offline, content):
    path = tmp_path / 'business.db'
    if content is None:
        conn = sqlite3.connect(path)
        conn.execute('CREATE TABLE unrelated (n)')
        conn.close()
    else:
        path.write_bytes(content)
    with pytest.raises(importer.ImportRefused) as error:
        if offline:
            importer.run_dry_at(tmp_path, 'fixture-a', {importer.SRC_JOBS: {'jobs': []}})
        else:
            importer.snapshot_db(tmp_path, tmp_path / 'copy', 'fixture-a')
    assert error.value.code == 'snapshot_unreadable'


def test_unmapped_headers_keep_source_order_and_exclude_mapped_lists(store):
    body = dict(CONTACTS, csv='Zoo,First Name,Last Name,Mobile,Work Phone,Alpha\n'
                             'z,Ada,Example,5550100003,5550100004,a\n')
    proposal = run(store, body)
    body['mapping'] = proposal['proposed_mapping']
    assert proposal['unmapped_columns'] == ['Zoo', 'Alpha']
    assert run(store, body)['unmapped_columns'] == ['Zoo', 'Alpha']
    assert run(store, JOBS)['unmapped_columns'] == []


def test_proposal_never_writes_then_preview_then_replay(store):
    before = counts(store)
    proposal = importer.run_spreadsheet(store, CONTACTS)
    assert proposal['proposed_mapping'] == MAP
    assert proposal['missing'] == [] and proposal['headers'][-1] == 'Memo'
    body = dict(CONTACTS, mapping=MAP)
    preview = importer.run_spreadsheet(store, body)
    assert preview['unmapped_columns'] == ['Memo']
    assert preview['dry_run'] and counts(store) == before
    assert [preview[k] for k in ('total', 'new', 'matched', 'skipped')] == [5, 1, 2, 2]
    assert [r['reason'] for r in preview['rows'][1:]] == ['phone', 'email', 'column_count', 'missing_identity']
    applied = run(store, body, False)
    assert applied['new'] == 1 and not applied['dry_run']
    first_counts = counts(store)
    with store._read() as conn:
        events = conn.execute("SELECT record_id, diff FROM activity WHERE type='spreadsheet_import'").fetchall()
    assert len(events) == 3 and len({r[0] for r in events}) == 1
    raw = json.loads(events[0][1])
    assert raw['source'] == 'contacts.csv' and raw['row']['Memo'] == '  unlisted, note  '
    assert raw['row']['Customer Name'] == 'Example, One'
    again = run(store, body, False)
    assert (again['new'], again['matched'], counts(store)) == (0, 3, first_counts)


def test_related_jobs_products_and_non_destructive_matching(store):
    run(store, dict(CONTACTS, mapping=MAP), False)
    jobs = run(store, JOBS, False)
    assert jobs['new'] == jobs['skipped'] == 1
    assert jobs['rows'][1]['reason'] == 'contact_not_found'
    products = run(store, PRODUCTS, False)
    assert (products['new'], products['matched'], products['skipped']) == (1, 1, 1)
    with store._read() as conn:
        rows = {c: (i, json.loads(d)) for c, i, d in conn.execute('SELECT collection,id,data FROM records')}
    assert rows['job'][1]['contact_id'] == rows['contact'][0]
    assert rows['product'][1]['sku'] == '001' and rows['product'][1]['unit_cost'] == 9.95
    before = counts(store)
    for sheet in (JOBS, PRODUCTS):
        assert run(store, sheet, False)['new'] == 0
    assert counts(store) == before
    assert run(store, dict(JOBS, source='copy.csv'), False)['matched'] == 1


def test_ambiguity_conflicts_and_private_raw_cells(store):
    for n in (1, 2, 3):
        store.create('contact', {'name': 'Ambiguous' if n > 1 else 'First', 'phone': '555010000' + str(min(n, 2)),
                                 'email': f'{n}@example.invalid'}, by='fixture')
    before = counts(store)
    body = dict(CONTACTS, mapping=MAP, csv='Customer Name,Mobile,Email,Memo\n'
                'Conflict,5550100001,2@example.invalid,\nAmbiguous,5550100002,,\n'
                'Private,5550100008,,4111 1111 1111 1111\n')
    report = run(store, body, False)
    assert [r['reason'] for r in report['rows']] == ['identity_conflict', 'ambiguous_identity',
                                                     'card_number_refused']
    assert counts(store) == before


@pytest.mark.parametrize('change,code', [
    ({}, 'mapping_required'), ({'mapping': {'name': 'Customer Name'}}, 'missing_columns'),
    ({'mapping': {'name': 'Wrong', 'phone': 'Mobile'}}, 'unknown_column'),
    ({'mapping': {'name': 'Mobile', 'phone': 'Mobile'}}, 'mapping_invalid'),
    ({'mapping': dict(MAP, tenant_id='Memo')}, 'mapping_invalid'),
    ({'csv': 'Name, name\nx,x'}, 'invalid_header'),
    ({'csv': 'Name,Phone\n"open'}, 'invalid_csv'),
    ({'csv': 'a,b\n' * 5002}, 'sheet_too_large'),
    ({'collection': 'invoice'}, 'unsupported_collection'),
    ({'source': '../jobs.csv'}, 'invalid_source'),
])
def test_refusals_write_nothing(store, change, code):
    before = counts(store)
    with pytest.raises(importer.ImportRefused) as err:
        run(store, dict(CONTACTS, **change), False)
    assert err.value.code == code
    assert counts(store) == before


@pytest.fixture()
def client(store, monkeypatch):
    from flask import Flask
    from routes import biz
    app = Flask(__name__)
    app.config.update(TESTING=True, CLERK_AUTH_ENABLED=True)
    app.register_blueprint(biz.biz_bp)
    monkeypatch.setenv('AGENT_API_KEY', AUTH['X-Agent-Key'])
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    monkeypatch.setattr(biz, 'get_store', lambda sandbox: store)
    return app.test_client()


def test_route_separate_apply_tenant_gate_and_verified_owner(client, store, monkeypatch):
    before = counts(store)
    from services import auth
    from services.biz import verified_owner
    body = dict(CONTACTS, mapping=MAP)
    apply = BASE + '/apply'
    assert client.post(apply, json=body).status_code == 401
    assert client.post(apply, json=body, headers={'X-Agent-Key': 'foreign'}).status_code == 403
    assert client.post(apply, json=body, headers={**AUTH, 'Origin': 'https://other.example'}).status_code == 403
    from routes import biz
    with monkeypatch.context() as ctx:
        ctx.setattr(biz._sandbox, 'for_key', lambda key: 'demo')
        assert client.post(apply, json=body, headers={'X-Agent-Key': 'sandbox'}).status_code == 403
    assert client.post(apply, json=dict(body, tenant='other'), headers=AUTH).status_code == 400
    assert client.post(apply, json=dict(body, by='owner'), headers=AUTH).status_code == 422
    assert client.post(apply, json=CONTACTS, headers=AUTH).status_code == 422
    assert client.post(BASE, json=CONTACTS, headers=AUTH).get_json()['proposed_mapping'] == MAP
    assert client.post(BASE + '?dry_run=0', json=body, headers=AUTH).get_json()['dry_run']
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'fixture')
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda _: 'fixture-owner')
    monkeypatch.setattr(auth, 'is_platform_admin', lambda _: False)
    monkeypatch.setattr(verified_owner, 'verify_login_proof', lambda *a, **kw: ('no', '', None))
    assert client.post(apply, json=body).status_code == 403
    monkeypatch.setattr(verified_owner, 'verify_login_proof', lambda *a, **kw: ('yes', 'ok', None))
    assert client.post(BASE, json=body).get_json()['dry_run']
    monkeypatch.setattr(auth, 'is_platform_admin', lambda _: True)
    assert client.post(apply, json=body).status_code == 403
    assert counts(store) == before
    assert client.post(apply, json=body, headers=AUTH).get_json()['new'] == 1


def test_ambiguous_proposals_and_missing_columns_are_actionable(store):
    proposal = run(store, dict(CONTACTS, csv='Customer Name,Email,E-mail\nOne,, '))
    assert proposal['proposed_mapping'] == {'name': 'Customer Name'}
    assert proposal['missing'] == ['phone, email or address']
    with pytest.raises(importer.ImportRefused) as err:
        run(store, dict(JOBS, mapping={'title': 'Task'}))
    assert err.value.detail == {'missing': ['job_number']}


def test_job_reference_never_reassigned_or_silently_dropped(store):
    first = store.create('contact', {'name': 'First', 'phone': '5550100001'}, by='fixture')
    store.create('contact', {'name': 'Second', 'phone': '5550100002'}, by='fixture')
    store.create('job', {'title': 'Original', 'job_number': 'J01', 'contact_id': first['id']}, by='fixture')
    before = counts(store)
    report = run(store, dict(JOBS, csv='Task,Number,Mobile\nOther,J01,5550100002\nEmpty,J02,\n'), False)
    assert [r['reason'] for r in report['rows']] == ['identity_conflict', 'missing_identity']
    assert counts(store) == before


def test_provenance_failure_rolls_back_record(store, monkeypatch):
    from services.biz.schema import SchemaError
    before = counts(store)

    def fail(**kwargs):
        raise SchemaError(409, 'synthetic_failure', 'Provenance unavailable')

    monkeypatch.setattr(store, 'note_activity', fail)
    with pytest.raises(SchemaError, match='Provenance unavailable'):
        run(store, PRODUCTS, False)
    assert counts(store) == before


def contact_rows(store):
    with store._read() as conn:
        return [json.loads(row[0]) for row in conn.execute(
            "SELECT data FROM records WHERE collection='contact' ORDER BY rowid")]


def test_split_names_company_and_first_valid_phone_are_reviewable(client, store):
    body = dict(CONTACTS, csv='Last Name,First Name,Company,Phone,Mobile,Work Phone,Notes\n'
                              ' Sample , Lee ,Example,5550100001 ext 2,5550100002,5550100003,Call later\n'
                              ', ,Office,5550100004,,,\n')
    proposed = client.post(BASE, json=body, headers=AUTH).get_json()
    mapping = dict(name=['First Name', 'Last Name'], company_name='Company',
                   phone=['Phone', 'Mobile', 'Work Phone'], notes='Notes')
    assert proposed['proposed_mapping'] == mapping and not proposed['missing']
    body['mapping'] = mapping
    preview = client.post(BASE, json=body, headers=AUTH).get_json()
    assert preview['new'] == 2 and not contact_rows(store)
    result = client.post(BASE + '/apply', json=body, headers=AUTH).get_json()
    assert result == dict(preview, dry_run=False)
    first, second = contact_rows(store)
    assert first['name'] == 'Lee Sample' and first['phone'] == '5550100002'
    assert first['notes'] == 'Call later\nPhone: 5550100001 ext 2\nWork Phone: 5550100003'
    assert second['name'] == second['company_name'] == 'Office'
    with store._read() as conn:
        events = conn.execute("SELECT diff FROM activity WHERE type='spreadsheet_import'").fetchall()
    assert json.loads(events[0][0])['mapping'] == mapping
    assert run(store, body, False)['matched'] == 2


def test_address_only_contacts_match_trimmed_casefolded_name_and_address(store):
    store.create('contact', {'name': 'Pat', 'address': ' 10 Way ', 'phone': '5550100001'}, by='fixture')
    body = dict(CONTACTS, mapping=dict(name='Name', address='Address'),
                csv='Name,Address\n PAT ,10 way\nSam,10 WAY\n sam , 10 Way \nSam,11 Way\nLee,\n')
    result = run(store, body, False)
    assert [r['reason'] for r in result['rows']] == [
        'name_address', 'created', 'name_address', 'created', 'missing_identity']
    assert result['summary'] == '5 customers in the file: 2 new, 2 already here, 1 needs a look.'
    assert len(contact_rows(store)) == 3
    assert run(store, dict(body, source='again.csv'), False)['new'] == 0


def test_contact_bad_channels_are_preserved_in_notes(store):
    body = dict(CONTACTS, mapping=MAP, csv='Customer Name,Mobile,Email,Memo\n'
                'A,(512) 555-0100 ext 2,,\nB,,bad-email,\nC,5550100003,in@ valid,\n'
                'D,invalid,valid@example.invalid,\nE,abc,abc,\n')
    result = run(store, body, False)
    assert result['new'] == 5
    assert [r['reason'] for r in result['rows'][:4]] == [
        'imported_without_phone', 'imported_without_email', 'imported_without_email', 'imported_without_phone']
    assert result['rows'][4]['warnings'] == ['imported_without_phone', 'imported_without_email']
    a, b, c, d, e = contact_rows(store)
    assert 'phone' not in a and '(512) 555-0100 ext 2' in a['notes']
    assert 'email' not in b and 'bad-email' in b['notes']
    assert c['phone'] == '5550100003' and 'in@ valid' in c['notes']
    assert d['email'] == 'valid@example.invalid' and 'invalid' in d['notes']
    assert e['notes'] == 'Mobile: abc\nEmail: abc'
    assert run(store, body, False)['matched'] == 5


def test_household_conflict_requires_explicit_choice_and_replays_safely(store):
    body = dict(CONTACTS, mapping=MAP, csv='Customer Name,Mobile,Email,Memo\n'
                'First,5550100001,a@example.invalid,\nSecond,5550100001,b@example.invalid,\n'
                'Third,5550100001,,\nRenamed,5550100001,A@EXAMPLE.INVALID,\n')
    report = run(store, body, False)
    assert (report['new'], report['matched'], report['same_phone_other_name']) == (1, 1, 2)
    assert report['summary'] == '4 customers in the file: 1 new, 1 already here, 2 need a look.'
    assert [r['reason'] for r in report['rows']] == [
        'created', 'same_phone_other_name', 'same_phone_other_name', 'phone']
    assert len(contact_rows(store)) == 1
    create = dict(body, same_phone_other_name='create')
    assert run(store, create)['new'] == 2 and len(contact_rows(store)) == 1
    added = run(store, create, False)
    assert added['new'] == added['same_phone_other_name'] == 2
    assert [r['name'] for r in contact_rows(store)] == ['First', 'Second', 'Third']
    assert run(store, create, False)['matched'] == 4
    assert run(store, dict(create, source='another.csv'), False)['matched'] == 4
    assert len(contact_rows(store)) == 3
    # A job with no name or email cannot safely pick one of three household members.
    assert run(store, JOBS)['rows'][0]['reason'] == 'ambiguous_identity'


@pytest.mark.parametrize('changes,code', [
    ({'mapping': dict(MAP, phone=[])}, 'mapping_invalid'),
    ({'mapping': dict(MAP, name=['Mobile', 'Customer Name'])}, 'mapping_invalid'),
    ({'mapping': dict(MAP, phone=['Mobile', 'Mobile'])}, 'mapping_invalid'),
    ({'mapping': dict(MAP, name=['Customer Name', 'Absent'])}, 'unknown_column'),
    ({'mapping': dict(MAP, phone=[None])}, 'mapping_invalid'),
    ({'mapping': dict(MAP, email=['Email'])}, 'mapping_invalid'),
    ({'same_phone_other_name': True}, 'invalid_sheet'),
    ({'same_phone_other_name': []}, 'invalid_sheet'),
    ({'same_phone_other_name': 'join'}, 'invalid_sheet'),
    (dict(PRODUCTS, mapping=dict(name=['Item'], sku='SKU')), 'mapping_invalid'),
    (dict(JOBS, mapping=dict(title='Task', job_number='Number', phone=['Mobile'])), 'mapping_invalid'),
])
def test_invalid_lists_and_household_policy_are_refused(store, changes, code):
    before = counts(store)
    with pytest.raises(importer.ImportRefused) as err:
        run(store, {**CONTACTS, 'mapping': MAP, **changes}, False)
    assert err.value.code == code
    assert counts(store) == before


def test_company_alone_and_address_collision(store):
    body = dict(CONTACTS, csv='Company,Address\nFactory, 1 Way \n')
    proposed = run(store, body)
    assert proposed['missing'] == []
    body['mapping'] = proposed['proposed_mapping']
    assert run(store, body, False)['new'] == 1
    assert contact_rows(store)[0]['name'] == 'Factory'
    store.create('contact', {'name': 'factory', 'address': '1 way'}, by='fixture')
    before = counts(store)
    report = run(store, dict(body, source='fresh.csv'), False)
    assert report['rows'][0]['reason'] == 'ambiguous_identity'
    assert counts(store) == before


def test_job_bad_channels_are_still_refused(store):
    body = dict(JOBS, csv='Task,Number,Mobile,Email\nInstall,1,invalid,\nVisit,2,,invalid\n',
                mapping=dict(JOBS['mapping'], email='Email'))
    assert [r['reason'] for r in run(store, body)['rows']] == ['invalid_phone', 'invalid_email']


def test_customer_count_summary_for_export(store):
    rows = [f'Person {i},555010{i:04d}\n' for i in range(398)]
    body = dict(CONTACTS, mapping={'name': 'Name', 'phone': 'Phone'},
                csv='Name,Phone\n' + ''.join(rows + rows[:9] + ['Other,5550100000\n'] * 5))
    result = run(store, body)
    assert result['summary'] == '412 customers in the file: 398 new, 9 already here, 5 need a look.'
    assert result['same_phone_other_name'] == 5
    assert not contact_rows(store)

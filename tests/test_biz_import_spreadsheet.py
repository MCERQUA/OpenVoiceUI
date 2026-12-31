"""One synthetic business per test. No uploads, live databases or external services."""
import json

import pytest

from services.biz import importer
from services.biz.store import BizStore

BASE = '/api/biz/v1/import/spreadsheet'
AUTH = {'X-Agent-Key': 'synthetic-agent'}
CONTACTS = {'collection': 'contact', 'source': 'contacts.csv',
            'csv': '\ufeffCustomer Name,Mobile,Email,Memo\r\n'
                   '"Example, One",+1 (555) 010-0001,one@example.invalid,"  unlisted, note  "\r\n'
                   'Duplicate,5550100001,,\r\n'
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


def test_proposal_never_writes_then_preview_then_replay(store):
    before = counts(store)
    proposal = importer.run_spreadsheet(store, CONTACTS)
    assert proposal['proposed_mapping'] == MAP
    assert proposal['missing'] == [] and proposal['headers'][-1] == 'Memo'
    body = dict(CONTACTS, mapping=MAP)
    preview = importer.run_spreadsheet(store, body)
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
        store.create('contact', {'name': str(n), 'phone': '555010000' + str(min(n, 2)),
                                 'email': f'{n}@example.invalid'}, by='fixture')
    before = counts(store)
    body = dict(CONTACTS, mapping=MAP, csv='Customer Name,Mobile,Email,Memo\n'
                'Conflict,5550100001,2@example.invalid,\nAmbiguous,5550100002,,\n'
                'Private,5550100008,,4111 1111 1111 1111\nBad,abc,,\n')
    report = run(store, body, False)
    assert [r['reason'] for r in report['rows']] == ['identity_conflict', 'ambiguous_identity',
                                                     'card_number_refused', 'invalid_phone']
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
    proposal = run(store, dict(CONTACTS, csv='Customer Name,Mobile,Phone\nOne,5550100001,5550100002'))
    assert proposal['proposed_mapping'] == {'name': 'Customer Name'}
    assert proposal['missing'] == ['phone or email']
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

"""The owner-only business import accepts frozen quotes without billing or re-pricing."""
import copy
import hashlib
import json

import pytest

from services.biz import importer
from services.biz.store import BizStore


@pytest.fixture
def store(tmp_path):
    db = BizStore(tmp_path / 'fixture-a' / 'db', 'fixture-a')
    yield db
    db.close()


def snapshot(no='Q1', amount=1250.25):
    body = f'Estimate\n  Insulation     ${amount:,.2f}\n  TOTAL          ${amount:,.2f}\n'
    return {'no': no, 'issued_at': '2026-12-18T09:00:00Z',
            'body': body, 'hash': hashlib.sha256(body.encode()).hexdigest()[:12],
            'subtotal': amount, 'total': amount, 'ratecard_version': 'rates-a',
            'superseded_by': None, 'supersedes': [], 'adders': [], 'adders_total': 0,
            'lines': [{'name': 'Insulation', 'product': 'sample', 'quantity': 101.25,
                       'unit': 'sq ft', 'rate': 12.35, 'amount': amount, 'audit': []}]}


def bundle():
    customer = {'name': 'Synthetic Person', 'phone': '555-0102', 'address': 'Fixture Street'}
    job = {'id': 'job-1', 'customer': customer, 'quotes': [snapshot()],
           'activity': [{'type': 'sent', 'quote': 'Q1', 'at': '2026-12-18T10:00:00Z'}]}
    return {importer.SRC_JOBS: {'tenant': 'fixture-a', 'jobs': [job]}}


def rows(store, collection):
    with store._read() as conn:
        return [(r[0], json.loads(r[1])) for r in conn.execute(
            'SELECT id,data FROM records WHERE collection=? AND archived_at IS NULL', (collection,))]


def write(store, src):
    return importer.run(store, src, dry_run=False, expect_tenant='fixture-a')


def test_object_customer_and_frozen_send_survive_dry_run_then_replay(store):
    src = bundle()
    original = copy.deepcopy(src)
    dry = importer.run(store, src)
    assert not rows(store, 'estimate')
    report = write(store, src)
    assert src == original
    assert dry['collections'] == report['collections']
    assert not report['rejects']
    assert {c: n['created'] for c, n in report['collections'].items()} == {
        'contact': 1, 'job': 1, 'estimate': 1, 'line_item': 1}
    (cid, contact), = rows(store, 'contact')
    (jid, job), = rows(store, 'job')
    (eid, estimate), = rows(store, 'estimate')
    (_, line), = rows(store, 'line_item')
    assert contact['name'] == 'Synthetic Person' and contact['phone'] == '555-0102'
    assert job['contact_id'] == cid and estimate['contact_id'] == cid and estimate['job_id'] == jid
    assert estimate['frozen'] is True and estimate['version_label'] == 'Q1'
    assert estimate['content_hash'] == snapshot()['hash']
    assert estimate['status'] == 'sent' and estimate['sent_at'] == '2026-12-18T10:00:00Z'
    assert estimate['total'] == estimate['subtotal'] == 1250.25
    assert line['parent_collection'] == 'estimate' and line['parent_id'] == eid
    assert line['unit'] == 'sq ft' and line['qty'] == 101.25 and line['amount'] == 1250.25
    assert 'body' not in estimate and 'tax' not in estimate
    assert sum(n['created'] for n in write(store, src)['collections'].values()) == 0
    assert not rows(store, 'invoice') and not rows(store, 'payment')


@pytest.mark.parametrize('target', ['document', 'job', 'customer', 'quote', 'line'])
def test_contradictory_owner_rejected_before_any_import(store, target):
    src = bundle()
    doc = src[importer.SRC_JOBS]
    job = doc['jobs'][0]
    q = job['quotes'][0]
    {'document': doc, 'job': job, 'customer': job['customer'], 'quote': q, 'line': q['lines'][0]}[target]['tenant'] = 'fixture-b'
    with pytest.raises(importer.ImportRefused) as exc:
        write(store, src)
    assert exc.value.code == 'tenant_mismatch'
    assert not rows(store, 'contact') and not rows(store, 'estimate')


def test_tenant_argument_alone_cannot_attest_new_customer_format(store):
    src = bundle()
    src[importer.SRC_JOBS].pop('tenant')
    with pytest.raises(importer.ImportRefused):
        write(store, src)
    assert not rows(store, 'contact')


def test_plain_string_records_still_import_without_claiming_unowned_quotes(store):
    src = bundle()
    src[importer.SRC_JOBS].pop('tenant')
    src[importer.SRC_JOBS]['jobs'][0]['customer'] = 'Legacy'
    report = write(store, src)
    assert len(rows(store, 'job')) == 1 and not rows(store, 'estimate')
    assert any('quote' in gap['what'] for gap in report['unmapped'])


def test_issued_zero_is_not_unverified_and_an_unrelated_send_is_not_a_send(store):
    src = bundle()
    job = src[importer.SRC_JOBS]['jobs'][0]
    job.update(customer='Legacy', quotes=[snapshot('Q2', amount=0)])
    write(store, src)
    (_, est), = rows(store, 'estimate')
    assert est['status'] == 'issued' and 'sent_at' not in est and est['total'] == 0


@pytest.mark.parametrize('changes', [
    {'hash': 'a'*12}, {'body': ''}, {'issued_at': 'not-a-date'}, {'no': ''},
    {'total': 1250.24}, {'total': None}, {'total': True}, {'total': float('inf')},
    {'lines': [{'name': 'One', 'amount': 0}]}, {'lines': [None]}, {'lines': []},
])
def test_invalid_frozen_source_is_reported_without_orphan_prices(store, changes):
    src = bundle()
    src[importer.SRC_JOBS]['jobs'][0]['quotes'][0].update(changes)
    report = write(store, src)
    assert len(rows(store, 'job')) == 1
    assert not rows(store, 'estimate') and not rows(store, 'line_item')
    assert any('quote' in gap['what'] for gap in report['unmapped'])


def test_fresh_version_history_only_one_is_current(store):
    src = bundle()
    q1, q2 = snapshot(), snapshot('Q2', amount=87.5)
    q1['superseded_by'], q2['supersedes'] = 'Q2', ['Q1']
    src[importer.SRC_JOBS]['jobs'][0]['quotes'] = [q1, q2]
    write(store, src)
    states = {e['version_label']: e['status'] for _, e in rows(store, 'estimate')}
    assert states == {'Q1': 'superseded', 'Q2': 'issued'}


def test_incremental_import_wont_create_two_current_prices(store):
    src = bundle()
    write(store, src)
    q1 = src[importer.SRC_JOBS]['jobs'][0]['quotes'][0]
    q1['superseded_by'] = 'Q2'
    src[importer.SRC_JOBS]['jobs'][0]['quotes'].append(snapshot('Q2', amount=87.5))
    with pytest.raises(importer.ImportRefused):
        write(store, src)
    assert len(rows(store, 'estimate')) == 1 and len(rows(store, 'line_item')) == 1


def test_conflicting_frozen_version_is_not_silently_merged(store):
    src = bundle()
    write(store, src)
    src[importer.SRC_JOBS]['jobs'][0]['quotes'] = [snapshot('Q1', amount=10)]
    with pytest.raises(importer.ImportRefused):
        write(store, src)
    assert len(rows(store, 'estimate')) == 1


def test_rejected_parent_does_not_leave_estimate_or_line_item(store):
    src = bundle()
    src[importer.SRC_JOBS]['jobs'][0]['customer']['name'] = 'Card 4111 1111 1111 1111'
    assert write(store, src)['rejects']
    assert not rows(store, 'estimate') and not rows(store, 'line_item')


def test_adders_are_copied_without_repricing(store):
    src = bundle()
    q = src[importer.SRC_JOBS]['jobs'][0]['quotes'][0]
    q.update(adders=[{'label': 'Access', 'amount': 25}], adders_total=25, total=1275.25)
    q['body'] = 'Estimate\n  Insulation  $1,250.25\n  Access   $25.00\n  TOTAL  $1,275.25\n'
    q['hash'] = hashlib.sha256(q['body'].encode()).hexdigest()[:12]
    write(store, src)
    (_, est), = rows(store, 'estimate')
    assert (est['total'], est['subtotal']) == (1275.25, 1250.25)
    assert est['pricing_inputs']['adders'] == q['adders']
    assert not rows(store, 'invoice')


def test_same_sum_does_not_hide_changed_line_amounts(store):
    src = bundle()
    q = src[importer.SRC_JOBS]['jobs'][0]['quotes'][0]
    q['body'] = 'Estimate\n  One  $1,000.00\n  Two  $250.25\n  TOTAL  $1,250.25\n'
    q['hash'] = hashlib.sha256(q['body'].encode()).hexdigest()[:12]
    q['lines'] = [dict(q['lines'][0], name='One', amount=900),
                  dict(q['lines'][0], name='Two', amount=350.25)]
    assert write(store, src)['unmapped']
    assert not rows(store, 'estimate')


def test_duplicate_job_cannot_introduce_two_active_versions(store):
    src = bundle()
    jobs = src[importer.SRC_JOBS]['jobs']
    jobs.append({**jobs[0], 'quotes': [snapshot('Q2')]})
    with pytest.raises(importer.ImportRefused):
        write(store, src)
    assert not rows(store, 'estimate') and not rows(store, 'contact')


def test_unsupported_invoice_object_never_becomes_a_number(store):
    src = bundle()
    src[importer.SRC_JOBS]['jobs'][0]['invoice'] = {'q': 'Q1'}
    assert write(store, src)['unmapped']
    assert not rows(store, 'invoice')
    (_, job), = rows(store, 'job')
    assert not job.get('invoice_no')


@pytest.mark.parametrize('number', [123, 'A-123'])
def test_explicit_invoice_number_keeps_matching_job_reference_without_a_payment(store, number):
    src = bundle()
    src[importer.SRC_JOBS]['jobs'][0]['invoice'] = number
    write(store, src)
    (jid, job), = rows(store, 'job')
    (_, invoice), = rows(store, 'invoice')
    assert invoice['job_id'] == jid
    assert invoice['number'] == job['invoice_no'] == str(number)
    assert not rows(store, 'payment')


def test_malformed_send_log_leaves_an_issued_quote_with_warning(store):
    src = bundle()
    src[importer.SRC_JOBS]['jobs'][0]['activity'] = 5
    assert write(store, src)['unmapped']
    (_, est), = rows(store, 'estimate')
    assert est['status'] == 'issued' and 'sent_at' not in est


def test_archived_estimate_is_not_recreated_on_replay(store):
    src = bundle()
    write(store, src)
    eid = rows(store, 'estimate')[0][0]
    store.set_archived('estimate', eid, True, by='owner')
    report = write(store, src)
    assert sum(c['created'] for c in report['collections'].values()) == 0
    assert not rows(store, 'estimate')

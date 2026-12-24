"""The money and date rules (services/biz/rules.py) through the real routes. Made-up data only."""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from tests.test_biz_hub import (B, KEY_A, SRC, _c, _iso, anon, app_client, client, dirs, env,  # noqa: F401
                                owner, platform)

SUMMARY = f'{B}/hub/summary'
HOME = f'{B}/hub/home'
BALANCES = f'{B}/money/balances'
NY = 'America/New_York'


def _money(c, **kw):
    return c.get(HOME, **kw).get_json()['sections']['money']


def _jobs(c, **kw):
    return c.get(HOME, **kw).get_json()['sections']['jobs']


def _inv(c, number='I-1', amount=5000, status='sent', **extra):
    return _c(client=c, coll='invoice', data={'number': number, 'amount': amount, 'status': status, **extra})


def _pay(c, amount, invoice=None, **extra):
    data = {'amount': amount, 'paid_at': _iso(datetime.now(timezone.utc)), **extra}
    if invoice:
        data['invoice_id'] = invoice['id']
    return _c(c, 'payment', data)


def _status(c, invoice):
    return c.get(f'{B}/invoice/{invoice["id"]}').get_json()['data'].get('status')


def _company(c, tz):
    _c(c, 'company', {'name': 'Made Up Co', 'timezone': tz})


# ── what is still owed ──────────────────────────────────────────────────────
def test_a_part_payment_leaves_only_the_rest_owed_everywhere(client, owner):
    inv = _inv(client, due_on='2020-01-01')
    _pay(client, 4000, inv)
    assert _status(client, inv) == 'partial'
    for url in (SUMMARY, HOME):
        c = client.get(url).get_json()['sections']['money']['counts']
        assert (c['invoices_unpaid_value'], c['invoices_overdue_value'], c['invoices_review']) == (1000, 1000, 0)
    b = client.get(BALANCES).get_json()
    assert b['invoices'][inv['id']]['owed'] == 1000 and b['invoices'][inv['id']]['paid'] == 4000
    assert b['totals']['invoices_unpaid_value'] == 1000


def test_paying_the_rest_marks_it_paid(client, owner):
    inv = _inv(client)
    _pay(client, 4000, inv)
    second = _pay(client, 1000, inv)
    assert _status(client, inv) == 'paid'
    assert second['invoices_moved'] == [{'id': inv['id'], 'number': 'I-1', 'status': 'paid'}]
    c = _money(client)['counts']
    assert (c['invoices_unpaid'], c['invoices_unpaid_value']) == (0, 0)


def test_a_draft_that_gets_paid_is_paid(client, owner):
    inv = _inv(client, status='draft', amount=250)
    _pay(client, 250, inv)
    assert _status(client, inv) == 'paid'


def test_taking_a_payment_back_reopens_the_invoice(client, owner):
    inv = _inv(client, amount=100)
    p = _pay(client, 100, inv)
    assert _status(client, inv) == 'paid'
    r = client.post(f'{B}/payment/{p["id"]}/archive', json={})
    assert r.status_code == 200, r.get_json()
    assert _status(client, inv) == 'sent'
    assert _money(client)['counts']['invoices_unpaid_value'] == 100


def test_a_payment_that_was_corrected_moves_the_status(client, owner):
    inv = _inv(client, amount=100)
    p = _pay(client, 100, inv)
    r = client.patch(f'{B}/payment/{p["id"]}', json={'data': {'amount': 40}}, headers={'If-Match': str(p['version'])})
    assert r.status_code == 200, r.get_json()
    assert _status(client, inv) == 'partial'


def test_marked_paid_by_hand_is_not_taken_back_by_a_later_small_payment(client, owner):
    inv = _inv(client, status='paid', amount=900)
    _pay(client, 50, inv)
    assert _status(client, inv) == 'paid'


def test_void_is_never_touched(client, owner):
    inv = _inv(client, status='void', amount=10)
    _pay(client, 10, inv)
    assert _status(client, inv) == 'void'


@pytest.mark.parametrize('why', ['part paid with no payment on file', 'payment on the job not on any invoice',
                                 'no status', 'no amount'])
def test_when_payments_cannot_be_matched_it_says_check_not_a_sum(client, owner, why):
    job = _c(client, 'job', {'title': 'Roof'})
    data = {'number': 'I-7', 'amount': 700, 'status': 'sent', 'job_id': job['id']}
    if why.startswith('part paid'):
        data['status'] = 'partial'
    if why == 'no status':
        del data['status']
    if why == 'no amount':
        del data['amount']
    inv = _c(client, 'invoice', data)
    if why.startswith('payment on the job'):
        _c(client, 'payment', {'amount': 300, 'job_id': job['id']})
    m = _money(client)
    assert m['counts']['invoices_unpaid_value'] is None and m['counts']['invoices_review'] == 1
    assert m['reason'] == 'Check the balance on 1 invoice'
    assert client.get(BALANCES).get_json()['invoices'][inv['id']]['owed'] is None


def test_a_cash_sale_with_no_job_does_not_cloud_the_totals(client, owner):
    _inv(client, amount=300)
    _pay(client, 80)
    assert _money(client)['counts']['invoices_unpaid_value'] == 300


def test_imported_payments_keep_the_source_status(client, owner):
    from services.biz.store import BizStore  # noqa: F401  (the importer writes through the same create)
    inv = _inv(client, amount=60)
    store = client.application.extensions['biz']['store']
    store.create('payment', {'amount': 60, 'invoice_id': inv['id']}, by='import', source={'channel': 'import'})
    assert _status(client, inv) == 'sent'
    assert client.get(BALANCES).get_json()['invoices'][inv['id']]['owed'] == 0
    assert _money(client)['counts']['invoices_unpaid'] == 0


def test_balances_need_a_login_and_refuse_a_tenant(client, anon):
    assert client.get(BALANCES).status_code == 401
    assert client.get(BALANCES, headers={'X-Agent-Key': KEY_A}).status_code == 200
    assert client.get(BALANCES + '?tenant=tenant-b', headers={'X-Agent-Key': KEY_A}).status_code == 400


# ── never a second record ───────────────────────────────────────────────────
def _post(c, coll, data, idem=None, **kw):
    body = {'data': data, 'source': SRC}
    if idem is not None:
        body['idem'] = idem
    return c.post(f'{B}/{coll}', json=body, **kw)


def test_the_same_key_twice_makes_one_payment(client, owner):
    inv = _inv(client, amount=100)
    data = {'amount': 100, 'invoice_id': inv['id'], 'paid_at': '2026-12-01'}
    first = _post(client, 'payment', data, 'hub-key-0001')
    again = _post(client, 'payment', data, 'hub-key-0001')
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.get_json()['id'] == first.get_json()['id'] and again.get_json()['replayed'] is True
    assert len(client.get(f'{B}/payment').get_json()['records']) == 1
    other = _post(client, 'payment', data, 'hub-key-0002')
    assert other.status_code == 201 and len(client.get(f'{B}/payment').get_json()['records']) == 2


def test_the_same_key_with_other_details_adds_nothing(client, owner):
    _post(client, 'invoice', {'number': 'A', 'amount': 1}, 'hub-key-0003')
    r = _post(client, 'invoice', {'number': 'A', 'amount': 2}, 'hub-key-0003')
    assert r.status_code == 409 and r.get_json()['code'] == 'idem_reused'
    assert len(client.get(f'{B}/invoice').get_json()['records']) == 1


@pytest.mark.parametrize('bad', ['short', 'has space in it', 'x' * 81, 12345678])
def test_a_bad_key_is_refused(client, owner, bad):
    r = _post(client, 'contact', {'name': 'A'}, bad)
    assert r.status_code == 422 and r.get_json()['code'] == 'bad_idem'


def test_the_server_says_what_a_page_may_rely_on(client, owner):
    assert {'create_idem', 'money_balances', 'estimate_valid_until'} <= set(
        client.get(f'{B}/health').get_json()['features'])


# ── days are the business's, not UTC ────────────────────────────────────────
def _summary_at(c, now, viewer=None):
    from services.biz import hub
    store = c.application.extensions['biz']['store']
    return hub.summary(store, company_only=True, now=now, viewer_zone=viewer)['sections']


def test_a_job_is_late_only_when_its_time_has_passed(client, owner):
    _c(client, 'job', {'title': 'Nine', 'status': 'scheduled', 'scheduled_at': '2026-12-10T09:00:00-05:00'})
    two_hours_before = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    after = datetime(2026, 12, 10, 14, 1, tzinfo=timezone.utc)
    assert _summary_at(client, two_hours_before)['jobs']['counts']['late'] == 0
    assert _summary_at(client, after)['jobs']['counts']['late'] == 1


def test_a_day_without_a_time_is_late_only_after_that_day_there(client, owner):
    _company(client, NY)
    _c(client, 'job', {'title': 'Today', 'status': 'scheduled', 'scheduled_at': '2026-12-10'})
    _inv(client, amount=10, due_on='2026-12-10')
    # 10 Dec 21:00 in New York is already 11 Dec in UTC
    evening = datetime(2026, 12, 11, 2, 0, tzinfo=timezone.utc)
    s = _summary_at(client, evening)
    assert s['jobs']['counts']['late'] == 0 and s['money']['counts']['invoices_overdue'] == 0
    next_day = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)
    s = _summary_at(client, next_day)
    assert s['jobs']['counts']['late'] == 1 and s['money']['counts']['invoices_overdue'] == 1


def test_the_viewers_zone_counts_only_when_the_business_has_none(client, owner):
    _inv(client, amount=10, due_on='2026-12-10')
    evening = datetime(2026, 12, 11, 2, 0, tzinfo=timezone.utc)
    assert _summary_at(client, evening)['money']['counts']['invoices_overdue'] == 1            # UTC
    assert _summary_at(client, evening, NY)['money']['counts']['invoices_overdue'] == 0
    _company(client, 'Asia/Tokyo')
    assert _summary_at(client, evening, NY)['money']['counts']['invoices_overdue'] == 1        # business wins


@pytest.mark.parametrize('junk', ['Eastern', '../../etc/passwd', 'America', ''])
def test_free_text_time_zones_are_not_guessed_and_never_break_the_page(client, owner, junk):
    _company(client, junk or 'x')
    r = client.get(HOME, headers={'X-Time-Zone': junk})
    assert r.status_code == 200
    assert client.get(BALANCES, headers={'X-Time-Zone': junk}).get_json()['timezone'] == 'UTC'


# ── quotes past their date ──────────────────────────────────────────────────
def test_an_expired_quote_is_not_open(client, owner):
    today = datetime.now(ZoneInfo('UTC')).date()
    _c(client, 'estimate', {'title': 'Old', 'status': 'sent', 'total': 9000,
                            'valid_until': (today - timedelta(days=30)).isoformat()})
    _c(client, 'estimate', {'title': 'Live', 'status': 'sent', 'total': 100,
                            'valid_until': today.isoformat()})
    _c(client, 'estimate', {'title': 'No date', 'status': 'issued', 'total': 7})
    _c(client, 'estimate', {'title': 'Won', 'status': 'accepted', 'total': 5, 'valid_until': '2020-01-01'})
    c = _money(client)['counts']
    assert (c['estimates_open'], c['estimates_open_value']) == (2, 107)
    assert (c['estimates_expired'], c['estimates_expired_value']) == (1, 9000)

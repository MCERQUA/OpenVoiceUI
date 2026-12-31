"""Private quote links, two disposable businesses, real HTTP gate and SQLite."""
from datetime import datetime, timezone

import json

import pytest

from routes.biz import get_store
from services.biz import importer
from tests.test_biz_importer_quotes import bundle, rows, snapshot
from tests.test_biz_quoting import ADMIN, OPERATOR, clerk, platform, qworld  # noqa: F401

BASE = '/api/biz/v1/quoting'
PUBLIC = '/api/quote-approval/v1'


def seed(c, sent=False):
    source = bundle()
    doc = source[importer.SRC_JOBS]
    doc['tenant'] = c.tenant
    job = doc['jobs'][0]
    job['quotes'][0]['issued_at'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    if not sent:
        job['activity'] = []
    else:
        job['activity'][0]['at'] = job['quotes'][0]['issued_at']
    (c.ws / 'business/jobs.json').write_text(json.dumps(doc))
    with c.inside(), c.app.app_context():
        db = get_store()
        assert not importer.run(db, source, dry_run=False, expect_tenant=c.tenant)['rejects']
        return db, rows(db, 'estimate')[0][0]


def issue(rid):
    return f'{BASE}/estimates/{rid}/approval-links'


def private(link):
    return BASE + '/approval-links/' + link['link_id']


def mint(c, rid):
    res = c.owner('POST', issue(rid), json={})
    assert res.status_code == 201, res.data[:300]
    return res.json


def header(link):
    return {'X-Quote-Token': link['url'].split('#')[1]}


def decide(c, link, **kw):
    body = dict(signature='Sample Signer', decision='approve', content_hash=snapshot()['hash'])
    return c.call('POST', PUBLIC + '/decision', headers=header(link), json={**body, **kw})


def test_wrong_tenant_and_roles(qworld):
    a, b = qworld.values()
    db, rid = seed(a)
    seed(b)
    for who in (ADMIN, OPERATOR, None):
        assert a.call('POST', issue(rid), as_user=who, json={}).status_code in (401, 403)
    assert b.owner('POST', issue(rid), json={}).status_code == 404
    res = a.agent('POST', issue(rid), json={})
    assert res.status_code == 201
    link = res.json
    # The blueprint rejects missing capabilities before any view runs, even for an owner or agent.
    for caller in (a.call, a.owner, a.agent):
        assert caller('GET', PUBLIC + '/quote').status_code == 403
        assert caller('POST', PUBLIC + '/decision', json={
            'signature': 'Sample Signer', 'decision': 'approve', 'content_hash': link['content_hash']
        }).status_code == 403
    assert b.call('GET', PUBLIC + '/quote', headers=header(link)).status_code == 404
    assert decide(b, link).status_code == 404
    assert b.owner('GET', private(link)).status_code == 404
    assert a.call('GET', PUBLIC + '/quote?tenant=x', headers=header(link)).status_code == 400
    assert a.call('GET', PUBLIC + '/quote', headers={**header(link), 'Origin': 'https://invalid.example'}).status_code == 403
    assert a.call('GET', PUBLIC + '/quote/other').status_code != 200


@pytest.mark.parametrize('case', ['revoked', 'expired', 'replaced', 'amount', 'line', 'engine'])
def test_old_link_refuses_read_and_decision(case, qworld, monkeypatch):
    a = qworld['a']
    db, rid = seed(a)
    link = mint(a, rid)
    if case == 'revoked':
        assert a.owner('POST', private(link) + '/revoke', json={}).status_code == 200
    elif case == 'expired':
        monkeypatch.setattr('services.biz.quote_approval.now', lambda: link['expires_at'])
    elif case == 'replaced':
        db.create('estimate', {'title': 'New quote', 'status': 'issued', 'version_label': 'Q2',
                               'job_id': rows(db, 'estimate')[0][1]['job_id']}, by='owner')
    elif case == 'engine':
        path = a.ws / 'business/jobs.json'
        doc = json.loads(path.read_text())
        doc['jobs'][0]['quotes'].append(snapshot('Q2'))
        path.write_text(json.dumps(doc))
    elif case == 'amount':
        db.update('estimate', rid, {'total': 1250.26}, expected_version=1, by='owner')
        assert a.owner('POST', issue(rid), json={}).status_code == 409
    else:
        db.update('line_item', rows(db, 'line_item')[0][0], {'amount': 1250.26}, expected_version=1, by='owner')
    for response in (a.call('GET', PUBLIC + '/quote', headers=header(link)), decide(a, link)):
        assert response.status_code in (409, 410)
        assert response.json['message'] and 'quote' not in response.json
    assert rows(db, 'estimate')[0][1]['status'] == 'issued'


@pytest.mark.parametrize('choice,stage', [('approve', 'accepted'), ('decline', 'declined')])
def test_frozen_receipt_and_double_decision(qworld, choice, stage):
    a = qworld['a']
    db, rid = seed(a)
    link, other = mint(a, rid), mint(a, rid)
    token = header(link)['X-Quote-Token']
    assert link['url'] == '/quote-approval#' + token and len(token) == 43
    page = a.call('GET', '/quote-approval')
    assert page.status_code == 200 and 'nonce-' in page.headers['Content-Security-Policy']
    response = a.call('GET', PUBLIC + '/quote', headers=header(link))
    assert 'no-store' in response.headers['Cache-Control']
    quote = response.json['quote']
    assert quote['business_name'] == a.tenant + ' Insulation LLC'
    assert quote['currency'] == 'USD' and quote['total'] == quote['items'][0]['total'] == '1250.25'
    assert quote['content_hash'] == snapshot()['hash']
    assert 'pricing_inputs' not in quote and 'contact_id' not in quote
    assert decide(a, link, signature=' ').status_code == 400
    assert decide(a, link, total=0).status_code == 400
    assert decide(a, link, content_hash='incorrect').status_code == 409
    assert decide(a, link, decision=choice).status_code == 200
    assert decide(a, link).status_code == decide(a, other).status_code == 409
    receipt = a.owner('GET', private(link))
    assert token not in receipt.text and receipt.json['signature'] == 'Sample Signer'
    assert receipt.json['signed_at'] and receipt.json['decision'] == choice
    assert receipt.json['content_hash'] == quote['content_hash']
    assert rows(db, 'estimate')[0][1]['status'] == stage
    with db._read() as conn:
        assert token not in str(conn.execute('SELECT * FROM quote_approval_links').fetchone()[:])
        assert conn.execute('SELECT version FROM records WHERE id=?', (rid,)).fetchone()[0] == 2


def test_only_verified_issued(qworld):
    a = qworld['a']
    db, rid = seed(a, sent=True)
    assert a.owner('POST', issue(rid), json={}).status_code == 409
    data = rows(db, 'estimate')[0][1]
    fake = db.create('estimate', {**data, 'status': 'issued'}, by='owner')
    assert a.owner('POST', issue(fake['id']), json={}).status_code == 409


def test_competing_signatures_have_one_winner(qworld):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from services.biz import quote_approval

    a = qworld['a']
    db, rid = seed(a)
    links = [mint(a, rid), mint(a, rid)]
    barrier = Barrier(2)

    def attempt(i):
        barrier.wait(timeout=10)
        try:
            quote_approval.visit(db, header(links[i])['X-Quote-Token'],
                                 dict(decision=['approve', 'decline'][i], signature='Sample Signer',
                                      content_hash=links[i]['content_hash']))
            return 200
        except quote_approval.Refused as exc:
            return exc.status

    with a.inside(), ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, [0, 1])) == [200, 409]
    with db._read() as conn:
        winners = conn.execute('SELECT decision FROM quote_approval_links WHERE signed_at IS NOT NULL').fetchall()
    assert len(winners) == 1
    assert rows(db, 'estimate')[0][1]['status'] == {'approve': 'accepted', 'decline': 'declined'}[winners[0][0]]


def test_brand_and_validity_frozen_at_issue(qworld):
    from PIL import Image
    a = qworld['a']
    db, rid = seed(a)
    path = a.ws / 'quoting/company.json'
    info = json.loads(path.read_text())
    Image.new('RGB', (40, 20)).save(a.ws / 'logo.png')
    info.update(estimate_header={'logo': 'logo.png'}, estimate_validity_days=1)
    path.write_text(json.dumps(info))
    assert a.owner('POST', issue(rid), json={'expires_in': True}).status_code == 400
    link = mint(a, rid)
    path.write_text('{}')
    quote = a.call('GET', PUBLIC + '/quote', headers=header(link)).json['quote']
    assert quote['logo'].startswith('data:image/png;base64,')
    assert quote['business_name'] == info['company']['name']
    assert link['expires_at'] == datetime.fromisoformat(quote['valid_until'] + 'T00:00:00+00:00').timestamp() + 86400
    assert a.owner('POST', issue(rid), json={}).status_code == 409


def test_unpublished_engine_edits_block_approval(qworld):
    a = qworld['a']
    db, rid = seed(a)
    link = mint(a, rid)
    path = a.ws / 'business/jobs.json'
    doc = json.loads(path.read_text())
    doc['jobs'][0]['quotes'][0]['total'] += .01
    path.write_text(json.dumps(doc))
    assert decide(a, link).status_code == 409
    assert a.owner('POST', issue(rid), json={}).status_code == 409
    assert a.owner('GET', private(link)).json['signed_at'] is None

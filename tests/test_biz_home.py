"""The live Home reads one authenticated company store even when the source is down."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_biz_hub import (B, _c, _iso, _seed, anon, app_client, client, dirs, env,  # noqa: F401
                                owner, platform)

HOME = f'{B}/hub/home'
NEEDS = f'{B}/feed?view=needs&source=company&limit=5'
NOW = datetime.now(timezone.utc)
STAMP = _iso(NOW - timedelta(minutes=4))
OLD = _iso(NOW - timedelta(hours=4))


def _write(c, env, name, data, *, stamp=STAMP, tenant='tenant-a', key=None):
    assert c.get(f'{B}/health').status_code == 200
    value = {'tenant': tenant, 'section': name, 'as_of': stamp, 'payload': data}
    with sqlite3.connect(env['a'] / 'business.db') as conn:
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                     ('hub.snapshot.v1.' + (key or name), json.dumps(value)))


def _get(c):
    r = c.get(HOME)
    assert r.status_code == 200, r.status_code
    return r.get_json()['sections']


def _leads(n):
    return {'counts': {'total': n + 1, 'new': n, 'spam': 1, 'quoted': 0, 'contacted': 0, 'won': 0, 'lost': 0},
            'last_activity': OLD}


def _course():
    return {'counts': {'awaiting_client': 23}, 'next': {
        'client_actions': [{'id': 'm0.step-' + str(i), 'title': f'Check item {i}', 'why': 'Confirm',
                            'module': {'id': 'm0', 'title': 'Start'}, 'updated_at': STAMP} for i in (1, 2)],
        'recent_events': [{'item': 'First step', 'to': 'done', 'at': STAMP}],
        'progress': {'overall_pct': 34, 'modules': {
            'm0': {'awaiting_client': 23, 'pct': 34, 'recurring': False}}}}}


def test_company_counts_and_clock_survive_failed_upstream(client, owner, env, platform):
    _seed(client)
    _c(client, 'contact', {'name': 'Supply office', 'type': 'supplier'})
    _write(client, env, 'leads', _leads(7), stamp=OLD)
    _write(client, env, 'seo', {'counts': {'projects': 1, 'reports': 3, 'domains': 1},
                                'domains': ['site.example'], 'last_activity': STAMP})
    _write(client, env, 'site', {'counts': {'sites': 2, 'workspace_sites': 1, 'domains': 1,
                                              'published_domains': 1, 'with_ai': 0, 'with_topical_map': 0},
                                 'domains': ['site.example'], 'published_domains': ['site.example']})
    _write(client, env, 'ads', {'counts': {'campaigns': 1, 'last_run_status': 'ok', 'clicks': 4, 'spend': 0,
                                           'window_from': STAMP[:10], 'window_to': STAMP[:10]},
                                'guard': None, 'last_activity': STAMP, 'run_at': STAMP})
    _write(client, env, 'crm', {'counts': {'contacts': 93, 'open_deals': 28}})
    platform.mode = 'refuse'
    for _ in range(2):
        s = _get(client)
        assert s['customers']['counts']['customers'] == 2
        assert s['jobs']['counts']['open'] == 3
        assert s['money']['counts']['invoices_unpaid_value'] == 800
        assert s['crm']['counts'] == {'contacts': 93, 'open_deals': 28}
        assert s['leads']['counts']['new'] == 7
        assert s['leads']['as_of'] == OLD and s['leads']['stale']
        assert s['seo']['counts']['reports'] == 3 and s['seo']['as_of'] == STAMP
        assert s['site']['primary_url'] == 'https://site.example'
        assert s['ads']['counts']['clicks'] == 4
        assert all(s[k]['as_of'] for k in ('customers', 'jobs', 'money', 'team', 'inventory'))
        assert 'Customer Secret Name' not in json.dumps(s)
    assert not platform.calls


def test_initial_sync_is_distinct_from_measured_zero(client, owner, env, platform):
    initial = _get(client)
    assert initial['leads']['state'] == 'not_built'
    assert initial['leads']['counts'] == {} and initial['leads']['as_of'] is None
    _write(client, env, 'leads', _leads(0))
    _write(client, env, 'seo', {'counts': {'projects': 0, 'reports': 0, 'domains': 0},
                                'domains': [], 'last_activity': None})
    s = _get(client)
    for name, field in [('leads', 'new'), ('seo', 'reports')]:
        assert s[name]['state'] == 'live' and s[name]['counts'][field] == 0
        assert s[name]['as_of'] == STAMP
    assert not platform.calls


def test_invalid_snapshot_never_borrows_or_leaks_another_company(client, owner, env, platform):
    _write(client, env, 'crm', {'counts': {'contacts': 10, 'open_deals': 2}})
    for wrong in [dict(tenant='tenant-b'), dict(tenant=None), dict(stamp='bad'),
                  dict(stamp=_iso(NOW + timedelta(days=1)))]:
        _write(client, env, 'leads', _leads(98761), **wrong)
        s = _get(client)
        assert s['leads']['counts'] == {} and '98761' not in json.dumps(s)
        assert s['crm']['counts']['contacts'] == 10
    _write(client, env, 'seo', {'counts': {'reports': 98761}}, key='leads')
    assert _get(client)['leads']['counts'] == {}
    for wrong in [True, -1, '9', 2.5, None, 90]:
        broken = _leads(2)
        broken['counts']['new'] = wrong
        _write(client, env, 'leads', broken)
        assert _get(client)['leads']['counts'] == {}
    assert not platform.calls


def test_request_cannot_choose_company(client, owner, platform):
    for url in [HOME, NEEDS]:
        assert client.get(url, headers={'X-Tenant': 'tenant-b'}).status_code == 400
    assert client.get(HOME + '?tenant=tenant-b').status_code == 400
    assert not platform.calls


def test_home_still_requires_login(client, anon, platform):
    assert client.get(HOME).status_code == 401
    assert not platform.calls


@pytest.mark.parametrize('fields', [
    {'amount': 55}, {'status': 'overdue'}, {'amount': 55, 'status': 'partial'}])
def test_incomplete_invoice_never_becomes_a_balance(client, owner, fields):
    _c(client, 'invoice', {'number': 'I-5', **fields})
    s = _get(client)['money']
    assert s['counts']['invoices_unpaid_value'] is None
    assert s['counts']['invoices_review'] == 1 and s['verdict'] == 'warn'


def test_distinguish_an_opportunity_from_a_job_and_an_estimate_from_a_payment(client, owner, env):
    _write(client, env, 'crm', {'counts': {'contacts': 5, 'open_deals': 4}})
    _c(client, 'estimate', {'title': 'Issued', 'total': 120, 'status': 'sent'})
    s = _get(client)
    assert s['jobs']['counts']['open'] == 0
    assert s['crm']['counts']['open_deals'] == 4
    assert s['money']['counts']['invoices_unpaid_value'] == 0
    assert s['money']['counts']['estimates_open'] == 1


def test_plan_and_needs_are_read_from_db_without_a_network_request(client, owner, env, platform):
    _write(client, env, 'course', _course())
    h = _get(client)
    assert h['course']['counts']['awaiting_client'] == 23
    assert len(h['course']['next']['client_actions']) == 2
    r = client.get(NEEDS)
    assert r.status_code == 200
    ans = r.get_json()
    assert len(ans['cards']) == 2 and ans['counts']['needs'] == 23
    assert ans['counts']['needs_not_shown'] == 21
    assert all('approve' in card['verbs'] and card['state_version'] == 0 for card in ans['cards'])
    assert ans['sources']['course']['as_of'] == STAMP
    assert not platform.calls


def test_no_course_snapshot_does_not_look_like_a_clear_inbox(client, owner, platform):
    body = client.get(NEEDS).get_json()
    assert not platform.calls
    assert body['sources']['course']['status'] == 'unreachable'
    assert body['cards'] == []


def test_foreign_or_malformed_plan_is_not_exposed_in_the_feed(client, owner, env, platform):
    for company in ('tenant-a', 'tenant-b'):
        data = _course()
        data['next']['client_actions'][0].update(tenant='tenant-b', title='DO NOT DISPLAY')
        _write(client, env, 'course', data, tenant=company)
        for path in [NEEDS, HOME]:
            r = client.get(path)
            assert r.status_code == 200 and b'DO NOT DISPLAY' not in r.data
    assert not platform.calls


def test_untrusted_source_metadata_or_mixed_clock_does_not_escape(client, owner, env, platform):
    _write(client, env, 'crm', {'counts': {'contacts': 1, 'open_deals': 2}})
    for other in [dict(tenant='tenant-b'), dict(owner_tenant='tenant-b'), dict(detail='no private rows'),
                  dict(last_activity=_iso(NOW + timedelta(days=1)))]:
        _write(client, env, 'leads', {**_leads(7), **other})
        data = _get(client)
        assert data['leads']['counts'] == {}
        assert data['crm']['counts']['open_deals'] == 2
    assert not platform.calls


def test_duplicate_envelope_keys_never_change_the_selected_owner(client, owner, env, platform):
    _write(client, env, 'leads', _leads(5))
    with sqlite3.connect(env['a'] / 'business.db') as db:
        db.execute("""UPDATE meta SET value = '{"tenant":"tenant-b",' || substr(value, 2)
                      WHERE key = 'hub.snapshot.v1.leads'""")
    assert _get(client)['leads']['state'] == 'unreachable'
    assert not platform.calls


def test_plan_preview_never_promises_more_steps_than_the_module_owns(client, owner, env, platform):
    plan = _course()
    plan['next']['progress']['modules']['m0']['awaiting_client'] = 1
    plan['next']['progress']['modules']['m1'] = {'awaiting_client': 22, 'pct': None, 'recurring': True}
    _write(client, env, 'course', plan)
    assert _get(client)['course']['counts'] == {}
    assert client.get(NEEDS).get_json()['cards'] == []
    assert not platform.calls


def test_company_needs_is_read_only_uncached_and_no_fallback(client, owner, env, platform):
    _write(client, env, 'course', _course())
    for path in (HOME, NEEDS):
        response = client.get(path)
        assert response.status_code == 200
        assert response.cache_control.no_store and not response.cache_control.public
    assert client.get(NEEDS.replace('needs', 'recent')).status_code == 400
    assert not platform.calls


def test_duplicate_preview_card_uses_one_record_without_crashing(client, owner, env, platform, monkeypatch):
    from services.biz import feed
    _write(client, env, 'course', _course())
    original = feed.deliverables_source

    def repeated(store, now):
        from services.biz.home import plan_source
        out = original(store, now)
        out['cards'].extend(plan_source(store, now)['cards'])
        return out

    monkeypatch.setattr(feed, 'deliverables_source', repeated)
    assert len(client.get(NEEDS).get_json()['cards']) == 2
    assert not platform.calls


def test_no_preview_for_an_agent_key_or_sandbox(client, anon, env, monkeypatch, platform):
    from tests.test_biz_hub import KEY_A, SBX_KEY
    key = {'X-Agent-Key': KEY_A}
    assert client.get(HOME, headers=key).status_code == 200
    with sqlite3.connect(env['a'] / 'business.db') as db:
        value = {'tenant': 'tenant-a', 'section': 'course', 'as_of': STAMP, 'payload': _course()}
        db.execute("INSERT INTO meta(key,value) VALUES ('hub.snapshot.v1.course',?)", (json.dumps(value),))
    plan = client.get(HOME, headers=key).get_json()['sections']['course']
    assert plan['counts']['awaiting_client'] == 23 and 'next' not in plan
    monkeypatch.setenv('BIZ_SANDBOXES', 'one')
    monkeypatch.setenv('BIZ_SANDBOX_KEY_ONE', SBX_KEY)
    headers = {'X-Agent-Key': SBX_KEY}
    sandbox = client.get(HOME, headers=headers).get_json()
    assert sandbox['sandbox'] == 'one'
    for s in ('course', 'leads', 'seo', 'crm', 'ads', 'site'):
        assert sandbox['sections'][s]['state'] == 'sandbox'
        assert sandbox['sections'][s]['counts'] == {}
    assert not platform.calls


def test_misbound_database_is_refused_for_both_company_reads(client, env, owner, platform):
    from services.biz.store import BizStore
    other = BizStore(env['a'], 'tenant-b')
    other.create('contact', {'name': 'Other company'}, by='fixture')
    other.close()
    for path in (HOME, NEEDS):
        r = client.get(path)
        assert r.status_code == 503 and r.get_json()['code'] == 'biz_tenant_mismatch'
    assert not platform.calls


def test_receipts_for_an_invoice_come_off_what_is_owed(client, owner):
    invoice = _c(client, 'invoice', {'number': 'I-6', 'amount': 110, 'status': 'sent'})
    for amount in (20, 50):
        _c(client, 'payment', {'amount': amount, 'invoice_id': invoice['id'], 'paid_at': STAMP})
    s = _get(client)['money']
    assert s['counts']['invoices_review'] == 0
    assert s['counts']['invoices_unpaid_value'] == 40
    assert s['counts']['payments_30d_value'] == 70


def test_counts_refuse_mixed_records_before_aggregation():
    from services.biz import hub
    from contextlib import nullcontext
    from types import SimpleNamespace
    with sqlite3.connect(':memory:') as db:
        db.executescript("""
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO meta VALUES ('tenant','tenant-a');
            CREATE TABLE records(id TEXT PRIMARY KEY, tenant TEXT, collection TEXT, data TEXT, source TEXT,
                                 created_at TEXT, updated_at TEXT, archived_at TEXT);
            INSERT INTO records VALUES ('r', 'tenant-b', 'contact', '{}','{}',NULL,NULL,NULL);
        """)
        store = SimpleNamespace(tenant='tenant-a', read_only=True, _read=lambda: nullcontext(db),
                                pack_enabled=lambda name: False)
        from services.biz.schema import SchemaError
        with pytest.raises(SchemaError) as exc:
            hub.summary(store, company_only=True)
        assert exc.value.code == 'biz_tenant_mismatch'


def _tickets(env, items, *, text=None):
    path = env['a'] / 'feed-inbound' / 'support-tickets.json'
    path.parent.mkdir(exist_ok=True)
    path.write_text(text if text is not None else json.dumps(
        {'schema': 'feed-inbound/1', 'tenant': 'tenant-a', 'as_of': STAMP, 'items': items}), encoding='utf-8')


@pytest.mark.parametrize('text,state', [(None, 'not_built'), ('{half', 'unreachable'),
                                        ('{"schema": "feed-inbound/1", "tenant": "tenant-b", "items": []}',
                                         'unreachable')])
def test_support_that_cannot_be_read_is_never_zero(client, owner, env, platform, text, state):
    _get(client)
    if text is not None:
        _tickets(env, [], text=text)
    s = _get(client)['support']
    assert (s['state'], s['verdict'], s['counts']) == (state, 'unknown', {})
    assert 'No support tickets' not in s['reason']


def test_an_empty_ticket_list_that_was_read_says_none(client, owner, env, platform):
    _get(client)
    _tickets(env, [])
    s = _get(client)['support']
    assert (s['state'], s['counts']['total']) == ('empty', 0)


def test_urgent_and_withdrawn_counts_are_separate(client, owner, env, platform):
    _get(client)
    with sqlite3.connect(env['a'] / 'business.db') as conn:
        def seed(key, collection, data):
            conn.execute("""INSERT INTO records(id,tenant,collection,data,version,created_at,created_by,
                            updated_at,updated_by,archived_at,source) VALUES (?,?,?,?,1,?,'fixture',?,'fixture',NULL,?)""",
                         (key, 'tenant-a', collection, json.dumps(data), STAMP, STAMP, '{}'))
        seed('post-one', 'soc_post', {'state': 'awaiting_approval'})
        seed('post-two', 'soc_post', {'state': 'withdrawn'})
        seed('old-row', 'c_support_ticket', {'status': 'open'})     # database rows are not the ticket list
    _tickets(env, [{'id': 'T-1', 'title': 'Phone line', 'status': 'open', 'section': 'urgent'},
                   {'id': 'T-2', 'title': 'Logo', 'status': 'closed'}])
    h = _get(client)
    assert h['social']['counts'] == {'posts': 2, 'awaiting_approval': 1}
    assert h['support']['counts'] == {'total': 2, 'open': 1, 'closed': 1, 'urgent': 1}
    assert h['support']['as_of'] == h['social']['as_of'] == STAMP
    # the Support page's own answer: the two screens cannot disagree
    assert client.get(f'{B}/support/tickets').get_json()['counts'] == h['support']['counts']
    assert not platform.calls


def test_foreign_ads_guard_is_not_part_of_a_verified_update(client, owner, env):
    _write(client, env, 'ads', {'counts': {'last_run_status': 'ok', 'clicks': 45},
                                'guard': {'limits': {'tenant': 'tenant-b', 'monthly_cap_micros': 86125}},
                                'last_activity': STAMP, 'run_at': STAMP})
    h = _get(client)
    assert h['ads']['counts'] == {}
    assert '86125' not in json.dumps(h)


@pytest.mark.parametrize('change,expected', [
    ({'ok': False}, 502), ({'ok': 1}, 502), ({'ok': None}, 502),
    ({'status': None, 'changed': None}, 502), ({'status': 'awaiting_client'}, 502),
    ({'status': 'awaiting_client', 'changed': False}, 502), ({'status': []}, 502),
    ({'changed': False}, 502), ({'changed': 1}, 502), ({'changed': 'true'}, 502),
    ({'item_id': 'other'}, 502), ({'tenant': 'tenant-b'}, 502),
    ({'to': 'done'}, 502), ({'from': 'locked'}, 502), ({'error': 'failed'}, 502),
    ({'status': 'done', 'changed': False}, 409),
    ({'from': 'awaiting_client', 'to': 'awaiting_verify'}, 200),
    ({'status': 'done', 'from': 'queued', 'to': 'done'}, 200),
])
def test_home_course_receipt(client, env, owner, monkeypatch, change, expected):
    """A matching identifier alone cannot approve a step. A saved approval can leave the live feed."""
    from services.biz import feed
    _write(client, env, 'course', _course())
    item = 'm0.step-1'
    cid = feed.card_id('course', f'tenant-a/{item}')
    sent = []
    result = dict(ok=True, status='awaiting_verify', item_id=item, changed=True)
    result.update(change)
    result = {k: v for k, v in result.items() if v is not None}

    def transport(method, base, path, tenant, *, body=None, token=None):
        assert tenant == 'tenant-a'
        if method == 'POST':
            assert body == {'item_id': item} and token
            sent.append(body)
            return 200, result
        # A completed step may disappear from the live projection immediately.
        rows = [] if sent else [{'id': item, 'state': {'status': 'awaiting_client', 'updated_at': STAMP}}]
        return 200, {'tenant': tenant, 'modules': [{'items': rows}]}

    monkeypatch.setattr(feed, '_platform', transport)
    url = f'{B}/feed/{cid}/actions'
    response = client.post(url, json={'verb': 'approve', 'idem': 'approve-step-001'}, headers={'If-Match': '0'})
    assert len(sent) == 1
    with sqlite3.connect(env['a'] / 'business.db') as db:
        saved = db.execute("SELECT data, version FROM records WHERE collection='feed_state'").fetchall()
    assert len(saved) == int(expected == 200)
    payload = response.get_json()
    assert response.status_code == expected, payload
    if expected != 200:
        assert payload['code'] == ('already_confirmed' if expected == 409 else 'course_unreachable')
        assert 'receipt' not in payload
        return

    card = payload['card']
    data = json.loads(saved[0][0])
    assert saved[0][1] == card['state_version'] == payload['state_version'] == 1
    assert payload['replayed'] is False and card['id'] == cid
    assert card['kind'] == 'notice' and not card['needs_you'] and 'approve' not in card['verbs']
    assert card['status'] == ('confirmed' if result['status'] == 'done' else 'delivered')
    assert 'Tap Approve' not in card['body'] and not any(k.startswith('_') for k in card)
    assert card['mine']['approved_at'] == data['approved_at'] == payload['receipt']['at']
    assert payload['receipt'] == data['approve_receipt'] == {
        'system': 'course', 'item_id': item, 'status': result['status'], 'changed': True, 'at': data['approved_at']}
    assert cid not in [c['id'] for c in client.get(NEEDS).get_json()['cards']]
    # A new request still needs an eligible card. No approval is reconstructed from a saved id alone.
    again = client.post(url, json={'verb': 'approve', 'idem': 'approve-step-002'}, headers={'If-Match': '1'})
    assert again.status_code == 404 and len(sent) == 1


@pytest.mark.parametrize('verb', ['comment', 'approve'])
def test_home_saved_action_survives_card_leaving_feed(client, owner, env, monkeypatch, verb):
    """A card can leave the list between the authorized write and the response."""
    from services.biz import feed
    from tests.test_biz_hub import KEY_A, OWNER, SRC, _as
    _as(monkeypatch, None)
    r = client.post(f'{B}/feed/posts', json={
        'kind': 'approval', 'title': 'Review text', 'body': 'Please review', 'source': SRC,
        'idem': 'request-review-001'}, headers={'X-Agent-Key': KEY_A})
    assert r.status_code == 201, r.get_json()
    _as(monkeypatch, OWNER)
    cid = r.get_json()['card_id']
    project = feed.project
    calls = []

    def current(*args, **kwargs):
        state = project(*args, **kwargs)
        if calls:
            state['cards'].pop(cid, None)
        calls.append(cid)
        return state

    monkeypatch.setattr(feed, 'project', current)
    url = f'{B}/feed/{cid}/actions'
    response = client.post(url, json={'verb': verb, 'idem': 'review-item-101', 'text': '  Check the dates  '},
                           headers={'If-Match': '0'})
    with sqlite3.connect(env['a'] / 'business.db') as db:
        assert db.execute("SELECT count(*) FROM records WHERE collection='feed_state'").fetchone()[0] == 1
    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    card, receipt = payload['card'], payload['receipt']
    assert card['id'] == cid and card['state_version'] == payload['state_version'] == 1
    assert not payload['replayed'] and receipt['system'] == 'feed'
    assert not any(k.startswith('_') for k in card)
    if verb == 'approve':
        assert receipt['post_id'] == card['source']['ref'] and receipt['decision'] == 'approved'
        assert card['mine']['approved_at'] == receipt['at'] and 'approve' not in card['verbs']
        assert not card['needs_you']
    else:
        last = card['updates'][-1]
        assert last['id'] == 'p' + receipt['comment_id'][:12] and last['by'] == 'you'
        assert last['text'] == 'Check the dates' and card['last_activity'] == last['at']
        assert len(card['updates']) == card['update_count'] and 'approve' in card['verbs']
        assert not any(k.startswith('_') for k in last)
    assert client.post(url, json={'verb': verb, 'idem': 'review-item-102', 'text': 'Second'},
                       headers={'If-Match': '1'}).status_code == 404


def _publish_tickets(env, **changes):
    inbound = env['a'] / 'feed-inbound'
    inbound.mkdir(parents=True, exist_ok=True)
    body = {'schema': 'feed-inbound/1', 'tenant': 'tenant-a', 'as_of': STAMP, 'items': [
        {'id': '1', 'status': 'open', 'title': 'One', 'tag': 'URGENT'}, {'id': '2', 'status': 'closed', 'title': 'Two'}]}
    (inbound / 'support-tickets.json').write_text(json.dumps(dict(body, **changes)))


def test_home_counts_the_requests_the_support_page_lists(client, owner, env, platform):
    _publish_tickets(env)
    support = _get(client)['support']
    assert support['state'] == 'live' and support['counts'] == {'total': 2, 'open': 1, 'urgent': 1, 'closed': 1}


def test_a_ticket_list_that_cannot_be_trusted_is_unknown_not_zero(client, owner, env, platform):
    _publish_tickets(env, tenant='tenant-b')
    support = _get(client)['support']
    assert support['state'] == 'unreachable' and support['verdict'] == 'unknown' and support['counts'] == {}


@pytest.mark.parametrize('raw', [b'{"schema": "feed-inbound/1", "title": "\xff\xfe"}', b'[' * 200000],
                         ids=['not-utf8', 'nested-too-deep'])
def test_a_broken_ticket_file_never_takes_home_down(client, owner, env, platform, raw):
    inbound = env['a'] / 'feed-inbound'
    inbound.mkdir(parents=True, exist_ok=True)
    (inbound / 'support-tickets.json').write_bytes(raw)
    support = _get(client)['support']
    assert support['state'] == 'unreachable' and support['verdict'] == 'unknown' and support['counts'] == {}


def test_home_says_what_the_menu_needs_to_know(client, owner, env, platform):
    sections = _get(client)
    assert sections['money']['counts']['cost_entries'] == 0 and sections['money']['counts']['tax_filings'] == 0
    assert sections['team']['counts']['messages'] == 0 and sections['team']['counts']['time_entries'] == 0
    assert sections['jobs']['counts']['events'] == 0

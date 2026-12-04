"""Feed app phase 2, steps 4-5 on the business side: what the agent posts (feed_post), the owner's comments and
approvals back to the agent, and the two host snapshots (promises, social posts being prepared).

Cases come from the design (feed app section 8 phase 2 steps 4-5, section 2 card contract, client-backend design
sections 7-8), not from the code: only this business's agent posts, author_role from the caller, same-origin
links only, a post carrying money needs a sonnet/opus second reader, no delete (withdraw keeps it), one
idempotency key per write, a reply must answer a card of THIS business, and a host snapshot is shown only when it
names this business (TENANT CHECK 1). N10 runs two containers side by side (tests/test_biz_feed.py `world`).
"""
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_biz_feed import (B, ITEM, KEY, OWNER, SRC, _act, _feed, _iso, _platform_admin, _seed, cid,  # noqa: F401
                                 clerk, platform, world)
from tests.test_biz_feed_contract import violations

NOW = datetime.now(timezone.utc)
CHECK = {'by': 'tenant-a-reviewer@<mesh-domain>', 'model': 'claude-sonnet-4', 'verdict': 'PASS', 'at': _iso(NOW - timedelta(hours=1))}


def _post(c, **kw):
    body = {'kind': 'deliverable', 'title': 'Your new quote page', 'body': 'Here it is.', 'url': '/pages/quote.html',
            'idem': f'post-{time.time_ns()}', 'source': SRC}
    body.update(kw)
    body = {k: v for k, v in body.items() if v is not None}
    return c.agent('POST', f'{B}/feed/posts', json=body)


def _posts_in_db(c):
    con = sqlite3.connect(c.db_dir / 'business.db')
    rows = [json.loads(r[0]) for r in con.execute("SELECT data FROM records WHERE collection = 'feed_post'")]
    con.close()
    return rows


def _card(c, card_id):
    r = c.owner('GET', f'{B}/feed/{card_id}')
    assert r.status_code == 200, r.get_json()
    return r.get_json()


# ── step 4: the agent posts ─────────────────────────────────────────────────────────────────────
def test_an_agent_post_is_a_card_in_its_owners_feed_and_meets_the_contract(world):
    a = world['a']
    r = _post(a, media=[{'type': 'image', 'url': '/uploads/quote-preview.png'}], topic='quote')
    assert r.status_code == 201, r.get_json()
    out = r.get_json()
    pid = out['post']['id']
    assert out['card_id'] == cid('deliverable', pid) and out['replayed'] is False
    assert out['post']['data']['author_role'] == 'agent'
    card = _card(a, out['card_id'])
    assert (card['kind'], card['status'], card['author'], card['needs_you']) == (
        'deliverable', 'delivered', 'your assistant', False)
    assert card['source'] == {'type': 'deliverable', 'ref': pid, 'url': '/pages/quote.html'}
    assert card['media'] == [{'type': 'image', 'url': '/uploads/quote-preview.png'}]
    assert 'comment' in card['verbs'] and 'approve' not in card['verbs']
    assert violations(card) == []
    f = _feed(a)
    assert f['sources']['deliverables']['status'] == 'live'
    assert out['card_id'] in {c['id'] for c in f['cards']}
    for c in f['cards']:
        assert violations(c) == [], (c['id'], violations(c))
    # a post is not ALSO a "record changed" card (feed_post is a system collection)
    assert not any(c['source']['type'] == 'record' and c['source']['ref'].startswith('feed_post/') for c in f['cards'])


def test_only_the_agent_posts_and_never_through_the_generic_record_routes(world):
    a = world['a']
    r = a.owner('POST', f'{B}/feed/posts', json={'kind': 'notice', 'title': 'x', 'idem': 'owner-post-1'})
    assert r.status_code == 403 and r.get_json()['code'] == 'agent_only'
    for who in (a.agent, a.owner):
        r = who('POST', f'{B}/feed_post', json={'data': {'kind': 'notice', 'title': 'sneaky', 'author_role': 'owner'},
                                                'source': SRC})
        assert r.status_code == 409 and r.get_json()['code'] == 'use_feed_route', r.get_json()
    pid = _post(a).get_json()['post']['id']
    r = a.agent('PATCH', f'{B}/feed_post/{pid}', json={'data': {'author_role': 'owner'}, 'source': SRC},
                headers={'If-Match': '1'})
    assert r.status_code == 409 and r.get_json()['code'] == 'use_feed_route'
    r = a.agent('POST', f'{B}/feed_post/{pid}/archive', json={'source': SRC})
    assert r.status_code == 409 and r.get_json()['code'] == 'use_feed_route'
    # the body cannot pick its author
    r = _post(a, author_role='owner')
    assert r.status_code == 422
    assert [p['author_role'] for p in _posts_in_db(a)] == ['agent']
    # agent writes say where they came from
    r = a.agent('POST', f'{B}/feed/posts', json={'kind': 'notice', 'title': 'no source', 'idem': 'no-source-1'})
    assert r.status_code == 422 and r.get_json()['code'] == 'source_required'


def test_a_repeated_post_is_written_once(world):
    a = world['a']
    r1 = _post(a, idem='same-key-0001')
    assert r1.status_code == 201, r1.get_json()
    r2 = _post(a, idem='same-key-0001', title='A different title')
    assert r1.status_code == 201 and r2.status_code == 200 and r2.get_json()['replayed'] is True
    assert r2.get_json()['post']['id'] == r1.get_json()['post']['id']
    assert len(_posts_in_db(a)) == 1


@pytest.mark.parametrize('field, value', [
    ('url', 'https://evil.example/page.html'), ('url', '//evil.example/x'), ('url', '/pages/../../etc/passwd'),
    ('url', 'javascript:alert(1)'), ('url', '/api/biz/v1/export'), ('url', 'https://tenant-b.jam-bot.com/pages/x.html'),
    ('media', [{'type': 'image', 'url': 'https://evil.example/x.png'}]),
    ('media', [{'type': 'image', 'url': '/pages/x.html'}]), ('media', [{'type': 'script', 'url': '/uploads/x.js'}]),
    ('media', [{'type': 'image', 'url': '/uploads/x.png', 'onload': 'x'}]),
])
def test_links_and_media_stay_on_this_businesss_own_site(world, field, value):
    a = world['a']
    r = _post(a, **{field: value})
    assert r.status_code == 422, (field, value, r.get_json())
    assert _posts_in_db(a) == []


@pytest.mark.parametrize('text', ['Your quote comes to $4,200', 'Total: 4200 dollars', 'about 3,150.00 USD',
                                  'Deposit $ 500 due Friday'])
def test_a_post_that_carries_money_needs_a_second_reader(world, text):
    a = world['a']
    r = _post(a, body=text)
    assert r.status_code == 422 and r.get_json()['code'] == 'claim_check_required'
    for bad in (dict(CHECK, model='glm-5-turbo'), dict(CHECK, model='claude-haiku-4'), dict(CHECK, verdict='FAIL'),
                dict(CHECK, at=_iso(NOW - timedelta(days=9))), {k: v for k, v in CHECK.items() if k != 'by'},
                dict(CHECK, extra='x')):
        r = _post(a, body=text, claim_check=bad)
        assert r.status_code == 422, (bad, r.get_json())
    assert _posts_in_db(a) == []
    r = _post(a, body=text, claim_check=CHECK)
    assert r.status_code == 201, r.get_json()
    card = _card(a, r.get_json()['card_id'])
    assert 'second-reader-checked' in card['flags']
    # no money, no check needed (a phone number or a count is not money)
    assert _post(a, body='Call 555-0199 about the 3 photos.').status_code == 201


def test_an_approval_the_agent_asks_for_is_answered_on_the_server(world):
    a, plat = world['a'], world['platform']
    r = _post(a, kind='approval', title='OK to post this picture?', url=None,
              media=[{'type': 'image', 'url': '/uploads/holiday-post.png'}], topic='social')
    card_id = r.get_json()['card_id']
    card = _card(a, card_id)
    assert card['needs_you'] is True and card['status'] == 'open' and 'approve' in card['verbs']
    assert card_id in {c['id'] for c in _feed(a, 'needs')['cards']}
    before = len(plat.confirms())
    r = _act(a, card_id, 'approve', if_match=0)
    assert r.status_code == 200, r.get_json()
    rec = r.get_json()['receipt']
    assert rec['system'] == 'feed' and rec['decision'] == 'approved' and rec['post_id'] == card['source']['ref']
    assert len(plat.confirms()) == before                               # nothing goes to the platform
    card = _card(a, card_id)
    assert card['needs_you'] is False and card['mine']['approved_at'] and 'approve' not in card['verbs']
    assert _act(a, card_id, 'approve', if_match=1).status_code == 409   # nothing left to approve
    resp = a.agent('GET', f'{B}/feed/responses').get_json()['responses']
    assert [(x['type'], x['card_id'], x['answered']) for x in resp] == [('approved', card_id, False)]


def test_comments_reach_the_agent_and_its_reply_lands_on_the_same_card(world):
    a = world['a']
    _seed(a, 'C')
    course = cid('course', f'tenant-a/{ITEM}')
    post_card = _post(a).get_json()['card_id']
    r = _act(a, course, 'comment', if_match=0, text='What does this step mean?')
    assert r.status_code == 200, r.get_json()
    assert r.get_json()['receipt']['comment_id']
    r = _act(a, post_card, 'comment', if_match=0, text='Can you make the logo bigger?', idem='comment-key-01')
    assert r.status_code == 200
    again = _act(a, post_card, 'comment', if_match=1, text='Can you make the logo bigger?', idem='comment-key-01')
    assert again.status_code == 200 and again.get_json()['replayed'] is True
    assert sum(1 for p in _posts_in_db(a) if p['author_role'] == 'owner') == 2
    for bad in ('', '   ', 'x' * 2001, None):
        assert _act(a, post_card, 'comment', if_match=2, text=bad).status_code == 422
    resp = a.agent('GET', f'{B}/feed/responses?unanswered=1').get_json()
    assert resp['count'] == 2 and {x['card_id'] for x in resp['responses']} == {course, post_card}
    assert all(x['type'] == 'comment' and not x['answered'] for x in resp['responses'])
    # the agent answers on the card; it is an update there, never a new card
    r = _post(a, kind='notice', title='Logo is bigger now', body='Done, have a look.', url=None, reply_to=post_card)
    assert r.status_code == 201 and r.get_json()['card_id'] == post_card
    card = _card(a, post_card)
    assert [(u['by'], u['text']) for u in card['updates']] == [
        ('you', 'Can you make the logo bigger?'), ('your assistant', 'Done, have a look.')]
    assert violations(card) == []
    left = a.agent('GET', f'{B}/feed/responses?unanswered=1').get_json()['responses']
    assert [x['card_id'] for x in left] == [course]
    assert len([c for c in _feed(a)['cards'] if c['source']['type'] == 'deliverable']) == 1
    # the owner sees the same answers
    assert a.owner('GET', f'{B}/feed/responses').get_json()['count'] == 2


def test_the_agent_withdraws_its_own_post_and_it_stays(world):
    a = world['a']
    out = _post(a, kind='approval', title='Approve this?', url=None).get_json()
    pid, card_id = out['post']['id'], out['card_id']
    path = f'{B}/feed/posts/{pid}/withdraw'
    assert a.owner('POST', path, json={'reason': 'x'}, if_match=1).status_code == 403
    assert a.agent('POST', path, json={'reason': 'wrong picture', 'source': SRC}).status_code == 428
    assert a.agent('POST', path, json={'reason': 'wrong picture', 'source': SRC}, if_match=7).status_code == 409
    assert a.agent('POST', path, json={'source': SRC}, if_match=1).status_code == 422
    r = a.agent('POST', path, json={'reason': 'wrong picture', 'source': SRC}, if_match=1)
    assert r.status_code == 200, r.get_json()
    card = _card(a, card_id)
    assert card['status'] == 'withdrawn' and card['needs_you'] is False and 'approve' not in card['verbs']
    assert 'wrong picture' in card['body']
    assert _act(a, card_id, 'approve', if_match=0).status_code == 409
    assert len(_posts_in_db(a)) == 1                                    # kept, never deleted
    assert a.agent('POST', f'{B}/feed/posts/00000000-0000-4000-8000-00000000abcd/withdraw',
                   json={'reason': 'x', 'source': SRC}, if_match=1).status_code == 404


def test_a_replacement_shows_the_old_post_as_withdrawn(world):
    a = world['a']
    old = _post(a, title='Quote v1').get_json()
    new = _post(a, title='Quote v2', supersedes=old['post']['id']).get_json()
    assert _card(a, old['card_id'])['status'] == 'withdrawn' and 'superseded' in _card(a, old['card_id'])['flags']
    c2 = _card(a, new['card_id'])
    assert c2['status'] == 'delivered' and any('replaces' in u['text'] for u in c2['updates'])
    assert _post(a, supersedes='00000000-0000-4000-8000-00000000abcd').status_code == 404


def test_n10_posts_comments_and_responses_never_cross_businesses(world):
    a, b = world['a'], world['b']
    b_post = _post(b, title='B secret deliverable NONCE-B').get_json()
    b_card = b_post['card_id']
    # A's agent key at B's container
    r = b.call('POST', f'{B}/feed/posts', agent_key=KEY['tenant-a'],
               json={'kind': 'notice', 'title': 'x', 'idem': 'cross-0001', 'source': SRC})
    assert r.status_code == 403
    assert b.call('GET', f'{B}/feed/responses', agent_key=KEY['tenant-a']).status_code == 403
    # A's owner session at B
    assert b.call('GET', f'{B}/feed/responses', as_user=OWNER['tenant-a']).status_code == 403
    # A's agent replying, at A, to B's card: not found, nothing written
    r = _post(a, kind='notice', title='hi', url=None, reply_to=b_card)
    assert r.status_code == 404 and _posts_in_db(a) == []
    # A's owner commenting, at A, on B's card: not found
    assert _act(a, b_card, 'comment', if_match=0, text='hello').status_code == 404
    # A's agent superseding B's post id at A: not found
    assert _post(a, supersedes=b_post['post']['id']).status_code == 404
    # naming a business is refused
    r = a.agent('POST', f'{B}/feed/posts?tenant=tenant-b', json={'kind': 'notice', 'title': 'x', 'idem': 'tp-000001',
                                                                 'source': SRC})
    assert r.status_code == 400
    assert 'NONCE-B' not in json.dumps(_feed(a)) and 'NONCE-B' not in json.dumps(
        a.agent('GET', f'{B}/feed/responses').get_json())


def test_an_admin_reads_but_never_posts(world):
    from tests.test_biz_feed import ADMIN
    a = world['a']
    with _platform_admin(a):
        r = a.call('POST', f'{B}/feed/posts', as_user=ADMIN, json={'kind': 'notice', 'title': 'x', 'idem': 'adm-0001'})
        assert r.status_code == 403 and r.get_json()['code'] == 'admin_read_only'
        assert a.call('GET', f'{B}/feed/responses', as_user=ADMIN).status_code == 200
    assert _posts_in_db(a) == []


# ── the host snapshots: promises and social posts being prepared, this business only ────────────
def _snap(c, name, entries, **kw):
    d = c.db_dir / 'feed-inbound'
    d.mkdir(parents=True, exist_ok=True)
    payload = {'schema': 'feed-inbound/1', 'source': name, 'tenant': c.tenant, 'generated_at': _iso(NOW), 'items': entries}
    payload.update(kw)
    (d / f'{name}.json').write_text(json.dumps(payload))


PROMISES = [
    {'id': 'p-upcoming-1', 'phase': 'upcoming', 'due_utc': _iso(NOW + timedelta(hours=20)), 'when_local': 'Thu 9:00 AM',
     'what': 'Reminder: crew arrives at 9'},
    {'id': 'p-sent-1', 'phase': 'sent', 'due_utc': _iso(NOW - timedelta(hours=5)), 'when_local': 'today 4:00 AM',
     'what': 'Your estimate is ready'},
    {'id': 'p-late-1', 'phase': 'not_confirmed', 'due_utc': _iso(NOW - timedelta(hours=2)), 'when_local': 'today',
     'what': 'Call back about the attic'},
    {'id': 'p-x', 'phase': 'mystery', 'due_utc': _iso(NOW), 'what': 'dropped: unknown phase'},
    {'id': '../escape', 'phase': 'sent', 'due_utc': _iso(NOW), 'what': 'dropped: bad id'},
]


def test_promises_snapshot_becomes_read_only_cards(world):
    a = world['a']
    _snap(a, 'promises', PROMISES)
    f = _feed(a)
    s = f['sources']['promises']
    assert s['status'] == 'live' and s['cards'] == 3
    cards = {c['source']['ref']: c for c in f['cards'] if c['source']['type'] == 'promise'}
    assert set(cards) == {'tenant-a/p-upcoming-1', 'tenant-a/p-sent-1', 'tenant-a/p-late-1'}
    assert cards['tenant-a/p-upcoming-1']['status'] == 'open' and 'Thu 9:00 AM' in cards['tenant-a/p-upcoming-1']['body']
    assert cards['tenant-a/p-sent-1']['status'] == 'confirmed'
    assert cards['tenant-a/p-late-1']['status'] == 'in_progress'
    for c in cards.values():
        assert c['needs_you'] is False and 'approve' not in c['verbs'] and violations(c) == []
    assert _act(a, cards['tenant-a/p-sent-1']['id'], 'approve', if_match=0).status_code == 409


@pytest.mark.parametrize('mutate, status', [
    ({'tenant': 'tenant-b'}, 'refused'), ({'tenant': None}, 'refused'), ({'schema': 'other/9'}, 'refused'),
    ({'source': 'social'}, 'refused'), ({'items': 'nope'}, 'refused'), ({'generated_at': None}, 'refused'),
])
def test_a_snapshot_for_another_business_or_in_another_shape_shows_nothing(world, mutate, status):
    a = world['a']
    _snap(a, 'promises', PROMISES, **mutate)
    f = _feed(a)
    assert f['sources']['promises']['status'] == status and f['sources']['promises']['cards'] == 0
    assert not any(c['source']['type'] == 'promise' for c in f['cards'])


def test_a_missing_old_or_unreadable_snapshot_is_said(world):
    a = world['a']
    assert _feed(a)['sources']['promises']['status'] == 'not_connected'
    _snap(a, 'promises', PROMISES, generated_at=_iso(NOW - timedelta(hours=7)))
    s = _feed(a)['sources']['promises']
    assert s['status'] == 'unreachable' and '7 hours' in s['reason'] and s['cards'] == 3      # last known, said old
    (a.db_dir / 'feed-inbound' / 'promises.json').write_text('{not json')
    assert _feed(a)['sources']['promises']['status'] == 'unreachable'
    (a.db_dir / 'feed-inbound' / 'promises.json').unlink()
    os.symlink('/etc/hostname', a.db_dir / 'feed-inbound' / 'promises.json')
    assert _feed(a)['sources']['promises']['status'] == 'refused'
    _snap(a, 'social', [])
    s = _feed(a)['sources']['social']
    assert s['status'] == 'empty' and s['reason']


def test_social_snapshot_shows_only_checked_pictures_on_this_site(world):
    a = world['a']
    _snap(a, 'social', [
        {'job_id': 'thanksgiving-20261126T100000', 'occasion': 'Thanksgiving', 'opened_at': _iso(NOW - timedelta(hours=3)),
         'assets': [{'url': '/uploads/tg.png', 'type': 'image', 'reviewed': True},
                    {'url': '/uploads/tg-draft.png', 'type': 'image', 'reviewed': False},
                    {'url': 'https://evil.example/x.png', 'type': 'image', 'reviewed': True},
                    {'url': '/uploads/../../x.png', 'type': 'image', 'reviewed': True}]},
        {'job_id': 'winter-20261201T100000', 'occasion': 'Winter promo', 'assets': []},
    ])
    f = _feed(a)
    cards = {c['source']['ref']: c for c in f['cards'] if c['source']['type'] == 'social'}
    tg = cards['tenant-a/thanksgiving-20261126T100000']
    assert tg['kind'] == 'media' and tg['media'] == [{'type': 'image', 'url': '/uploads/tg.png'}]
    w = cards['tenant-a/winter-20261201T100000']
    assert w['kind'] == 'notice' and w['media'] == [] and 'checked' in w['body']
    for c in cards.values():
        assert violations(c) == []


def test_n10_the_same_snapshot_item_is_a_different_card_in_each_business(world):
    a, b = world['a'], world['b']
    _snap(a, 'promises', PROMISES[:1])
    _snap(b, 'promises', PROMISES[:1])
    ida = {c['id'] for c in _feed(a)['cards'] if c['source']['type'] == 'promise'}
    idb = {c['id'] for c in _feed(b)['cards'] if c['source']['type'] == 'promise'}
    assert len(ida) == 1 and len(idb) == 1 and ida.isdisjoint(idb)
    # a copy of B's snapshot dropped into A's dir is refused, never shown in A
    (a.db_dir / 'feed-inbound' / 'promises.json').write_text((b.db_dir / 'feed-inbound' / 'promises.json').read_text())
    assert _feed(a)['sources']['promises']['status'] == 'refused'


def test_no_browser_storage_in_the_post_code():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ('services/biz/feed_posts.py', 'default-schemas/core/feed_post.json'):
        text = open(os.path.join(root, rel), encoding='utf-8').read()
        for word in ('localStorage', 'sessionStorage', 'indexedDB', 'IndexedDB'):
            assert word not in text, (rel, word)


def test_the_agent_cli_builds_posts_the_backend_accepts(world, monkeypatch, capsys):
    """tools/biz/jb-feed.py (what the agent runs in its container) through this business's real routes."""
    import importlib.util
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location('jb_feed_cli', os.path.join(root, 'tools/biz/jb-feed.py'))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    a = world['a']
    monkeypatch.setenv('AGENT_API_KEY', KEY['tenant-a'])
    sent = []

    def via_backend(method, path, body=None, headers=None):
        sent.append((method, path, body))
        r = a.agent(method, '/api/biz/v1' + path, json=body, headers=headers or {})
        return (0 if r.status_code < 400 else 1), r.get_json()
    monkeypatch.setattr(cli, '_call', via_backend)
    assert cli.main(['post', '--kind', 'approval', '--title', 'OK to post this?', '--image', '/uploads/p.png',
                     '--topic', 'social', '--why', 'owner asked for a holiday post by text', '--channel', 'sms']) == 0
    out = json.loads(capsys.readouterr().out)
    card = _card(a, out['card_id'])
    assert card['kind'] == 'approval' and card['media'] == [{'type': 'image', 'url': '/uploads/p.png'}]
    assert sent[0][2]['source']['words'] == 'owner asked for a holiday post by text'
    # money without a second reader: refused, exit 1
    assert cli.main(['post', '--kind', 'deliverable', '--title', 'Quote', '--body', 'Total $1,200', '--why', 'x']) == 1
    assert json.loads(capsys.readouterr().out)['code'] == 'claim_check_required'
    assert cli.main(['post', '--kind', 'deliverable', '--title', 'Quote', '--body', 'Total $1,200', '--why', 'x',
                     '--check-by', 'reviewer@<mesh-domain>', '--check-model', 'claude-opus-4', '--check-at', CHECK['at']]) == 0
    capsys.readouterr()
    assert _act(a, out['card_id'], 'comment', if_match=0, text='Yes, but brighter').status_code == 200
    assert cli.main(['responses', '--unanswered']) == 0
    resp = json.loads(capsys.readouterr().out)
    assert resp['count'] == 1 and resp['responses'][0]['text'] == 'Yes, but brighter'
    pid = card['source']['ref']
    assert cli.main(['withdraw', pid, '--reason', 'owner wants a new one', '--version', '1', '--why', 'owner text']) == 0
    assert _card(a, out['card_id'])['status'] == 'withdrawn'
    src = open(os.path.join(root, 'tools/biz/jb-feed.py'), encoding='utf-8').read()
    assert 'tenant' not in src.split('"""', 2)[2]                       # the CLI never names a business

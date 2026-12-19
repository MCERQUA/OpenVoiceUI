"""pack:social — Postiz connect links (Social > Accounts) and Postiz back-sync onto the post card.

Connect links: the host mints, per business, a single-use platform OAuth link against THAT business's own Postiz
workspace and writes feed-inbound/social-connect.json. GET /soc/integrations carries a `connect` block that points at
OUR redirect route; GET /soc/integrations/connect/<platform> sends a person to the platform login (302) and gives the
agent key the link as JSON. Negative controls: no slice, a slice for another business, a foreign host, plain http,
an expired link, a symlinked slice, an unknown platform.

Back-sync: POST /soc/posts/<id>/postiz-sync (agent key only) records what Postiz and the platform say about a post
that was already pushed: state, live link, reach. Negative controls: a person, a post never pushed, a Postiz post id
that is not this post's, another business's post, a non-platform link, bad numbers, a post that never left approval.
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

from tests.test_biz_soc_pack import S, _approve, _get, _new, world  # noqa: F401
from tests.test_biz_feed import B, clerk, platform  # noqa: F401
from tests.test_biz_wave1b_social_brand import KEY_A, OWNER_A, _close_store, _make_app

FB = 'https://www.facebook.com/v25.0/dialog/oauth?client_id=1&redirect_uri=x&state=abc123&scope=a'


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _connect_slice(db, tenant, links, schema='feed-inbound/1'):
    fi = db / 'feed-inbound'
    fi.mkdir(parents=True, exist_ok=True)
    (fi / 'social-connect.json').write_text(json.dumps(
        {'schema': schema, 'tenant': tenant, 'as_of': _iso(datetime.now(timezone.utc)), 'links': links}))


def _link(url=FB, platform='facebook', minutes=50):
    return {'platform': platform, 'url': url, 'expires_at': _iso(datetime.now(timezone.utc) + timedelta(minutes=minutes))}


# ── connect links ────────────────────────────────────────────────────────────────────────────────
def test_connect_block_and_redirect_for_own_business(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        _connect_slice(db, 'acme', [_link()])
        body = c.get(f'{B}/soc/integrations').get_json()
        cb = body['connect']
        assert cb['state'] == 'ready' and cb['single_use'] is True
        assert cb['links'] == [{'platform': 'facebook', 'label': 'Facebook Page',
                                'href': '/api/biz/v1/soc/integrations/connect/facebook',
                                'expires_at': cb['links'][0]['expires_at']}]
        assert FB not in json.dumps(body)          # the OAuth URL is handed out only at click time
        r = c.get(f'{B}/soc/integrations/connect/facebook')
        assert r.status_code == 302 and r.headers['Location'] == FB
        assert 'no-store' in r.headers['Cache-Control']
        r = c.get(f'{B}/soc/integrations/connect/facebook?format=json')
        assert r.status_code == 200 and r.get_json()['url'] == FB
    finally:
        _close_store(app)


def test_connect_negative_controls(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        # no slice at all: honest not_provisioned, the route says 409, never a fake link
        assert c.get(f'{B}/soc/integrations').get_json()['connect']['state'] == 'not_provisioned'
        r = c.get(f'{B}/soc/integrations/connect/facebook')
        assert r.status_code == 409 and r.get_json()['code'] == 'connect_not_provisioned'
        # a slice written for ANOTHER business is refused whole
        _connect_slice(db, 'other-biz', [_link()])
        assert c.get(f'{B}/soc/integrations').get_json()['connect']['state'] == 'unknown'
        assert c.get(f'{B}/soc/integrations/connect/facebook').status_code == 404
        # wrong schema
        _connect_slice(db, 'acme', [_link()], schema='feed-inbound/0')
        assert c.get(f'{B}/soc/integrations').get_json()['connect']['state'] == 'unknown'
        # foreign host, plain http, missing state, nearly expired, unknown platform: every link dropped
        _connect_slice(db, 'acme', [
            _link('https://evil.example/dialog/oauth?state=abc123'),
            _link('http://www.facebook.com/dialog/oauth?state=abc123'),
            _link('https://www.facebook.com/dialog/oauth?client_id=1'),
            _link(minutes=2),
            _link(platform='bluesky', url='https://bsky.app/x?state=abc123'),
        ])
        cb = c.get(f'{B}/soc/integrations').get_json()['connect']
        assert cb['state'] == 'expired' and cb['links'] == []
        r = c.get(f'{B}/soc/integrations/connect/facebook')
        assert r.status_code == 409 and r.get_json()['code'] == 'connect_expired'
        assert c.get(f'{B}/soc/integrations/connect/bluesky').status_code == 404
        assert c.get(f'{B}/soc/integrations/connect/..%2Fetc').status_code == 404
        # a symlinked slice is refused (never followed)
        fi = db / 'feed-inbound'
        real = tmp_path / 'elsewhere.json'
        real.write_text(json.dumps({'schema': 'feed-inbound/1', 'tenant': 'acme', 'links': [_link()]}))
        (fi / 'social-connect.json').unlink()
        os.symlink(real, fi / 'social-connect.json')
        assert c.get(f'{B}/soc/integrations').get_json()['connect']['state'] == 'unknown'
    finally:
        _close_store(app)


# ── back-sync ────────────────────────────────────────────────────────────────────────────────────
def _force_pushed(c, pid, state='in_postiz', pz_ids=('pzpost0001',)):
    """What the A4 publisher leaves on a post after a live draft push (state + postiz record)."""
    con = sqlite3.connect(c.db_dir / 'business.db')
    data = json.loads(con.execute('SELECT data FROM records WHERE id = ?', (pid,)).fetchone()[0])
    data['state'] = state
    data['postiz'] = {'org_id': 'org-1', 'postiz_post_ids': list(pz_ids), 'mode': 'draft', 'pushed_at': '2026-12-19T18:00:00Z'}
    con.execute('UPDATE records SET data = ? WHERE id = ?', (json.dumps(data), pid))
    con.commit()
    con.close()


SYNC_SRC = {'channel': 'web', 'ref': 'postiz-back-sync', 'confidence': 1.0, 'words': 'postiz back-sync'}


def _sync(c, pid, **kw):
    body = {'source': SYNC_SRC, 'postiz_post_id': 'pzpost0001', 'postiz_state': 'QUEUE'}
    body.update(kw)
    return c.agent('POST', f'{S}/posts/{pid}/postiz-sync', json=body)


def test_back_sync_published_link_and_reach_land_on_the_card(world):
    a = world['a']
    p = _new(a)
    _force_pushed(a, p['id'])
    live = 'https://www.facebook.com/122151451233033706/posts/122151451227033706'
    r = _sync(a, p['id'], postiz_state='PUBLISHED', release_url=live, publish_date='2026-12-19T18:05:00Z',
              platform_check={'verified': True, 'is_published': True, 'checked_at': '2026-12-19T18:06:00Z'},
              metrics={'reach': 120, 'likes': 7, 'comments': 2, 'shares': 1}, metrics_as_of='2026-12-19T18:06:00Z')
    assert r.status_code == 200, r.get_json()
    card = _get(a, p['id'])
    assert card['state'] == 'published' and card['view'] == 'published'
    assert card['live_url'] == live and card['live_verified'] is True
    assert card['published_at'] == '2026-12-19T18:05:00Z'
    assert card['metrics'] == {'reach': 120, 'likes': 7, 'comments': 2, 'shares': 1}
    # the list feed (JamDash Overview reads metrics + published_at from it) carries the same fields
    lst = a.owner('GET', f'{S}/posts?view=published').get_json()['posts']
    assert [x['id'] for x in lst] == [p['id']] and lst[0]['metrics']['reach'] == 120
    # the same report again changes nothing and writes nothing
    r2 = _sync(a, p['id'], postiz_state='PUBLISHED', release_url=live, publish_date='2026-12-19T18:05:00Z',
               platform_check={'verified': True, 'is_published': True, 'checked_at': '2026-12-19T18:06:00Z'},
               metrics={'reach': 120, 'likes': 7, 'comments': 2, 'shares': 1}, metrics_as_of='2026-12-19T18:06:00Z')
    assert r2.status_code == 200 and r2.get_json()['changed'] is False
    # newer reach updates the numbers, not the state
    r3 = _sync(a, p['id'], postiz_state='PUBLISHED', release_url=live, metrics={'reach': 300, 'likes': 9},
               metrics_as_of='2026-12-19T19:00:00Z')
    assert r3.status_code == 200 and r3.get_json()['metrics'] == {'reach': 300, 'likes': 9}
    assert r3.get_json()['published_at'] == '2026-12-19T18:05:00Z'


def test_back_sync_unverified_publish_is_a_postiz_claim_and_error_is_failed(world):
    a = world['a']
    p = _new(a)
    _force_pushed(a, p['id'])
    r = _sync(a, p['id'], postiz_state='PUBLISHED', release_url='https://www.facebook.com/1/posts/2')
    card = r.get_json()
    assert card['state'] == 'published' and card['live_verified'] is False   # Postiz says so; the platform did not
    q = _new(a)
    _force_pushed(a, q['id'])
    r = _sync(a, q['id'], postiz_state='ERROR', error='Page token expired')
    assert r.status_code == 200 and r.get_json()['state'] == 'failed' and r.get_json()['view'] == 'problems'
    assert r.get_json()['postiz_error'] == 'Page token expired'
    d = _new(a)
    _force_pushed(a, d['id'])
    r = _sync(a, d['id'], postiz_state='DRAFT', drift=True)
    assert r.get_json()['state'] == 'drift'


def test_back_sync_negative_controls(world):
    a, b = world['a'], world['b']
    p = _new(a)
    # a post that was never pushed
    r = _sync(a, p['id'], postiz_state='PUBLISHED', release_url='https://www.facebook.com/1/posts/2')
    assert r.status_code == 409 and r.get_json()['code'] == 'not_pushed'
    _force_pushed(a, p['id'])
    # a person (even the owner) cannot record a sync
    r = a.owner('POST', f'{S}/posts/{p["id"]}/postiz-sync',
                json={'postiz_post_id': 'pzpost0001', 'postiz_state': 'PUBLISHED'})
    assert r.status_code == 403 and r.get_json()['code'] == 'publisher_only'
    # a Postiz post id that is not this post's
    r = _sync(a, p['id'], postiz_post_id='pzpost9999', postiz_state='PUBLISHED')
    assert r.status_code == 403 and r.get_json()['code'] == 'foreign_postiz_post'
    # another business's agent key cannot reach this post at all
    r = b.agent('POST', f'{S}/posts/{p["id"]}/postiz-sync',
                json={'source': SYNC_SRC, 'postiz_post_id': 'pzpost0001', 'postiz_state': 'PUBLISHED'})
    assert r.status_code in (403, 404)
    # a non-platform or plain-http link never reaches a card
    for bad in ('https://evil.example/x', 'http://www.facebook.com/1/posts/2', 'javascript:alert(1)'):
        r = _sync(a, p['id'], postiz_state='PUBLISHED', release_url=bad)
        assert r.status_code == 422 and r.get_json()['code'] == 'bad_release_url'
    # bad numbers and bad states
    for m in ({'reach': -1}, {'reach': 1.5}, {'reach': True}, {'reach': '12'}):
        assert _sync(a, p['id'], metrics=m).status_code == 422
    assert _sync(a, p['id'], postiz_state='DELETED').status_code == 422
    assert _sync(a, p['id'], postiz_post_id='../x').status_code == 422
    # a post still waiting for approval is never moved by a sync
    w = _new(a)
    con = sqlite3.connect(a.db_dir / 'business.db')
    data = json.loads(con.execute('SELECT data FROM records WHERE id = ?', (w['id'],)).fetchone()[0])
    data['postiz'] = {'postiz_post_ids': ['pzpost0001']}
    con.execute('UPDATE records SET data = ? WHERE id = ?', (json.dumps(data), w['id']))
    con.commit()
    con.close()
    r = _sync(a, w['id'], postiz_state='PUBLISHED', release_url='https://www.facebook.com/1/posts/2')
    assert r.status_code == 409 and r.get_json()['code'] == 'not_pushed_state'
    assert _get(a, w['id'])['state'] == 'awaiting_approval'

"""pack:social -- a post's time has come: posted by hand, or out by itself (scheduled in Postiz).

By hand: GET /soc/due names the approved posts a person has to post (with the exact words per platform), POST
/soc/posts/<id>/posted closes one platform, undo puts it back. Negative controls: not approved, an edited post, a stale
version, an agent without words, a platform the post is not for, a platform that goes out by itself, twice.

By itself: approved + dated is scheduled only where SOC_POSTIZ_SCHEDULE_TENANTS names the business AND its owner turned it
on; a post is out of the schedule only when the publisher says it read it back. Negative controls: switch off, no date,
date too near, the date moved after the bundle was read, another business's key, ids that are not this post's.
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_biz_feed import B, clerk, platform  # noqa: F401
from tests.test_biz_soc_pack import (  # noqa: F401
    S, SRC, SocContainer, _age_approvals, _all_three_platforms_allowed, _approve, _get, _new, _settings, world)

SAID = {'channel': 'sms', 'ref': 'm-1', 'confidence': 1, 'words': 'I posted it on Facebook'}
ORG = 'org-0000-1111'


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _in(**kw):
    return _iso(datetime.now(timezone.utc) + timedelta(**kw))


def _due(c, who='owner'):
    r = getattr(c, who)('GET', f'{S}/due')
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _posted(c, post, platform, who='owner', **kw):
    return getattr(c, who)('POST', f'{S}/posts/{post["id"]}/posted',
                           json={'version': post['current_version'], 'platform': platform, **kw})


def _set(c, pid, **data):
    """Change stored fields behind the routes' back (a date in the past cannot be typed in)."""
    con = sqlite3.connect(c.db_dir / 'business.db')
    d = json.loads(con.execute('SELECT data FROM records WHERE id = ?', (pid,)).fetchone()[0])
    d.update(data)
    con.execute('UPDATE records SET data = ? WHERE id = ?', (json.dumps(d), pid))
    con.commit()
    con.close()


def _approved(c, when=None, platforms=('facebook', 'instagram'), **kw):
    p = _new(c, platforms=list(platforms), **({'scheduled_at': when} if when else {}), **kw)
    assert _approve(c, p).status_code == 200
    _age_approvals(c, p['id'])
    return _get(c, p['id'])


# ── by hand ──
def test_a_post_whose_time_has_come_is_there_to_post_with_the_words_the_owner_read(world):  # noqa: F811
    a = world['a']
    due, later, never = _approved(a, _in(minutes=-5)), _approved(a, _in(days=3)), _approved(a)
    _new(a, scheduled_at=_in(minutes=-5), title='Not approved')
    d = _due(a)
    assert [(c['id'], c['when']) for c in d['to_post']] == [(due['id'], 'now'), (later['id'], 'later'),
                                                            (never['id'], 'no_date')]
    assert d['counts'] == {'now': 1, 'later': 1, 'no_date': 1, 'coming': 0} and d['by_itself'] is False
    now = d['to_post'][0]
    words = {p['platform']: p['words'] for p in now['platforms']}
    assert words == {'facebook': 'Happy holidays\n\nFrom all of us.\n\n#Holidays', 'instagram': 'Happy holidays from all of us'}
    assert now['media'][0]['src'] == '/uploads/holiday.png'
    assert _due(world['b'])['to_post'] == []                 # another business sees nothing of it


def test_i_posted_it_closes_one_platform_at_a_time_and_undo_puts_it_back(world):  # noqa: F811
    a = world['a']
    p = _approved(a, _in(minutes=-5))
    r = _posted(a, p, 'facebook')
    body = r.get_json()
    assert r.status_code == 200 and body['state'] == 'approved' and body['left'] == ['instagram']
    assert body['by_hand']['facebook']['version'] == 1 and body['published_at'] and body['live_verified'] is False
    assert [x['status'] for x in _due(a)['to_post'][0]['platforms']] == ['posted', 'hand']
    assert _posted(a, p, 'facebook').get_json()['code'] == 'already_posted'
    r = _posted(a, p, 'instagram', who='team')
    assert r.get_json()['state'] == 'published' and r.get_json()['view'] == 'published'
    assert _due(a)['to_post'] == []
    ev = [e['type'] for e in a.owner('GET', f'{S}/posts/{p["id"]}/timeline').get_json()['events']]
    assert ev.count('soc_posted_by_hand') == 2
    r = _posted(a, p, 'instagram', undo=True)
    assert r.get_json()['state'] == 'approved' and set(r.get_json()['by_hand']) == {'facebook'}
    r = _posted(a, p, 'facebook', undo=True)
    assert r.get_json()['by_hand'] == {} and 'by_hand' not in json.dumps(_due(a))
    assert _posted(a, p, 'facebook', undo=True).get_json()['code'] == 'nothing_to_undo'


def test_only_an_approved_post_can_be_marked_as_posted(world):  # noqa: F811
    a = world['a']
    p = _new(a, scheduled_at=_in(minutes=-5))
    assert _posted(a, p, 'facebook').get_json()['code'] == 'not_owner_approved'
    p = _approved(a, _in(minutes=-5))
    assert _posted(a, {**p, 'current_version': 2}, 'facebook').get_json()['code'] == 'stale_version'
    assert _posted(a, p, 'youtube').get_json()['code'] == 'bad_platforms'
    assert _posted(a, p, 'facebook', who='agent').status_code == 422
    assert _posted(a, p, 'facebook', who='agent', source={**SAID, 'words': ''}).status_code == 422
    assert _posted(world['b'], p, 'facebook').status_code == 404
    # words changed after the approval: the approval covers other words, so it is nobody's to post
    con = sqlite3.connect(a.db_dir / 'business.db')
    vid, raw = con.execute("SELECT id, data FROM records WHERE collection='soc_version' AND json_extract(data,'$.post')=?",
                           (p['id'],)).fetchone()
    con.execute('UPDATE records SET data=? WHERE id=?', (raw.replace('Happy holidays from', 'Buy now from'), vid))
    con.commit()
    con.close()
    assert _due(a)['to_post'] == [] and _posted(a, p, 'facebook').get_json()['code'] == 'not_owner_approved'


def test_the_agent_marks_it_with_the_persons_words(world):  # noqa: F811
    a = world['a']
    p = _approved(a, _in(minutes=-5), platforms=('facebook',))
    r = _posted(a, p, 'facebook', who='agent', source=SAID)
    assert r.status_code == 200 and r.get_json()['state'] == 'published'


@pytest.mark.parametrize('v,plat,want', [
    ({'caption': 'Hi', 'hashtags': ['One', '#two']}, 'facebook', 'Hi\n\n#One #two'),
    ({'caption': 'Hi #one', 'hashtags': ['One', 'two']}, 'facebook', 'Hi #one\n\n#two'),
    ({'caption': 'FACEBOOK:\nlong words\n\nINSTAGRAM:\nshort'}, 'instagram', 'short'),
    ({'caption': 'FACEBOOK:\nlong words\n\nINSTAGRAM:\nshort'}, 'google_business',
     'FACEBOOK:\nlong words\n\nINSTAGRAM:\nshort'),
    ({'caption': 'shared', 'per_platform': {'facebook': {'hook': 'A', 'contact_line': 'B', 'hashtags': []}},
      'hashtags': ['x']}, 'facebook', 'A\n\nB'),
    ({}, 'facebook', '')])
def test_the_exact_words(v, plat, want):
    from services.biz.packs.social import words_for
    assert words_for(v, plat) == want


@pytest.mark.parametrize('why,part', [('Error validating access token: session has expired', 'Connect the page again'),
                                      ('(#200) requires pages_manage_posts permission', 'permission'),
                                      ('Invalid image aspect ratio', 'picture'), ('zzz', 'did not say why'), (None, 'did not')])
def test_a_failure_is_said_in_plain_words(why, part):
    from services.biz.packs.social import plain_reason
    assert part in plain_reason(why)


# ── by itself ──
@pytest.fixture()
def auto(tmp_path, platform, clerk):  # noqa: F811
    c = SocContainer('tenant-a', tmp_path / 'clients', platform, clerk, {'SOC_POSTIZ_SCHEDULE_TENANTS': 'zzz, tenant-a'})
    assert c.owner('POST', f'{B}/packs/social/enable', json={}).status_code == 200
    r = _settings(c, publisher_mode='live', after_approve='postiz_schedule')
    assert r.status_code == 200 and r.get_json()['schedule_push'] is True, r.get_json()
    yield c
    c.close()


def _bundle(c, p):
    return c.agent('GET', f'{S}/posts/{p["id"]}/publish-bundle')


def _record(c, p, mode='scheduled', who='agent', **kw):
    b = {'mode': mode, 'source': SRC, 'content_hash': p['content']['content_hash'], 'scheduled_at': p['scheduled_at'],
         'postiz': {'org_id': ORG, 'post_ids': {'facebook': 'cmx-fb-0001'}}}
    return getattr(c, who)('POST', f'{S}/posts/{p["id"]}/postiz', json={**b, **kw})


def _sync(c, p, **kw):
    return c.agent('POST', f'{S}/posts/{p["id"]}/postiz-sync', json={'source': SRC, 'postiz_post_id': 'cmx-fb-0001', **kw})


def test_going_out_by_itself_needs_the_server_switch_and_the_owner(world, auto):  # noqa: F811
    a = world['a']                                          # no switch: refused, whatever the owner asks
    assert _settings(a, publisher_mode='live', after_approve='postiz_schedule').get_json()['code'] == 'live_not_available'
    assert a.owner('GET', f'{S}/settings').get_json()['schedule_push'] is False
    assert _settings(auto, after_approve='postiz_draft').get_json()['code'] == 'settings_conflict'
    # the switch is taken away later: the setting alone schedules nothing
    p = _approved(auto, _in(days=2))
    assert _bundle(auto, p).get_json()['postiz_type'] == 'schedule'
    auto.extra_env['SOC_POSTIZ_SCHEDULE_TENANTS'] = 'zzz'
    assert _bundle(auto, p).get_json()['code'] == 'live_not_available'
    assert _record(auto, p).status_code == 409


def test_what_the_publisher_gets_and_when_it_is_refused(auto):
    p = _approved(auto, _in(days=2))
    b = _bundle(auto, p).get_json()
    assert b['tenant'] == 'tenant-a' and b['words']['instagram'] == 'Happy holidays from all of us'
    assert _bundle(auto, _approved(auto)).get_json()['code'] == 'no_date'
    for when in (_in(minutes=5), _in(minutes=-5)):
        assert _bundle(auto, _approved(auto, when)).get_json()['code'] == 'date_too_near'
    fresh = _new(auto, scheduled_at=_in(days=2))
    _approve(auto, fresh)
    assert _bundle(auto, fresh).get_json()['code'] == 'undo_window'
    assert _settings(auto, pause_all=True).status_code == 200
    assert _bundle(auto, p).get_json()['code'] == 'paused' and _record(auto, p).get_json()['code'] == 'paused'


def test_scheduled_then_published_and_the_other_platform_is_left_for_a_person(auto):
    p = _approved(auto, _in(days=2))
    assert _due(auto)['coming'][0]['waiting'] is True
    for bad in ({'content_hash': '0' * 64}, {'scheduled_at': _in(days=9)},
                {'postiz': {'org_id': ORG, 'post_ids': {'youtube': 'cmx-yt-0001'}}},
                {'postiz': {'org_id': ORG, 'post_ids': {}}}, {'postiz': {'org_id': "x'; drop", 'post_ids': {'facebook': 'cmx-fb-0001'}}}):
        assert _record(auto, p, **bad).status_code in (409, 422), bad
    assert _record(auto, p, who='owner').status_code in (403, 422)
    r = _record(auto, p)
    assert r.status_code == 200 and r.get_json()['recorded'] == 'scheduled', r.get_json()
    card = _get(auto, p['id'])
    assert (card['state'], card['effective_state'], card['view']) == ('in_postiz', 'scheduled', 'scheduled')
    assert 'by itself' in card['next_step'] and card['you']['can_edit'] is False
    assert _record(auto, p).status_code in (403, 409)        # never twice
    d = _due(auto)
    assert d['counts']['coming'] == 1 and d['to_post'][0]['when'] == 'later'
    st = {x['platform']: x['status'] for x in d['coming'][0]['platforms']}
    assert st == {'facebook': 'auto', 'instagram': 'hand'}
    assert _posted(auto, p, 'facebook').get_json()['code'] == 'goes_by_itself'
    day = p['scheduled_at'][:10]
    cal = auto.owner('GET', f'{S}/calendar?from={day}&to={day}').get_json()
    assert cal['days'][day][0]['state'] == 'scheduled'
    _sync(auto, p, postiz_state='PUBLISHED', release_url='https://www.facebook.com/1/posts/2', publish_date=_in(minutes=-1))
    _set(auto, p['id'], scheduled_at=_in(minutes=-2))
    d = _due(auto)
    assert d['coming'] == [] and d['to_post'][0]['when'] == 'now' and _get(auto, p['id'])['state'] == 'published'
    assert _posted(auto, p, 'instagram').status_code == 200 and _due(auto)['to_post'] == []


def test_a_post_that_failed_says_why_and_can_be_posted_by_hand(auto):
    p = _approved(auto, _in(days=2), platforms=('facebook',))
    _record(auto, p)
    _sync(auto, p, postiz_state='ERROR', error='Error validating access token: Session has expired')
    c = _due(auto)['to_post'][0]
    assert (c['when'], c['failed']) == ('now', True) and 'Connect the page again' in c['platforms'][0]['reason']
    assert 'access token' not in json.dumps(_due(auto))      # the raw text stays with the team
    assert _posted(auto, p, 'facebook').get_json()['state'] == 'published'


def test_out_of_the_schedule_only_when_the_publisher_read_it_back(auto):
    p = _approved(auto, _in(days=2), platforms=('facebook',))
    un = f'{S}/posts/{p["id"]}/unschedule'
    assert auto.owner('POST', un, json={'version': 1}).get_json()['code'] == 'not_scheduled'
    _record(auto, p)
    assert auto.owner('POST', un, json={}).status_code == 428
    assert auto.owner('POST', un, json={'version': 1, 'scheduled_at': _in(days=-1)}).get_json()['code'] == 'date_in_past'
    moved = _in(days=6)
    r = auto.owner('POST', un, json={'version': 1, 'scheduled_at': moved, 'tz': 'America/Phoenix'})
    assert r.status_code == 200 and r.get_json()['may_be_too_late'] is False
    c = _get(auto, p['id'])
    assert c['state'] == 'in_postiz' and c['next_step'].startswith('Being taken out')          # asked is not done
    assert _due(auto)['coming'][0]['platforms'][0]['status'] == 'recalling'
    assert _record(auto, p, mode='recalled', postiz_post_ids=['cmx-other-1']).get_json()['code'] == 'ids_differ'
    r = _record(auto, p, mode='recalled', postiz_post_ids=['cmx-fb-0001'])
    assert r.status_code == 200 and r.get_json()['state'] == 'approved'
    c = _get(auto, p['id'])
    assert c['scheduled_at'] == moved and c['tz'] == 'America/Phoenix' and c['verdict']['verdict'] == 'OWNER-APPROVED'
    assert _sync(auto, p, postiz_state='DRAFT').get_json()['code'] == 'not_pushed'             # what is left of it there is not ours
    assert _record(auto, c, postiz={'org_id': ORG, 'post_ids': {'facebook': 'cmx-fb-0002'}}).status_code == 200
    # not wanted any more: withdrawn, and the approval ends with it
    r = auto.team('POST', un, json={'version': 1, 'then': 'withdrawn'})
    assert r.status_code == 200
    r = _record(auto, c, mode='recalled', postiz_post_ids=['cmx-fb-0002'])
    c = _get(auto, p['id'])
    assert c['state'] == 'withdrawn' and c['approvals'] == [] and c['postiz']['recalled_ids'] == ['cmx-fb-0001', 'cmx-fb-0002']
    assert _due(auto)['coming'] == [] and _due(auto)['to_post'] == []


def test_minutes_before_its_time_the_answer_says_it_may_be_too_late(auto):
    p = _approved(auto, _in(days=2), platforms=('facebook',))
    _record(auto, p)
    _set(auto, p['id'], scheduled_at=_in(minutes=4))
    r = auto.owner('POST', f'{S}/posts/{p["id"]}/unschedule', json={'version': 1}).get_json()
    assert r['may_be_too_late'] is True and 'may still go out' in r['says']


def test_late_without_word_from_the_scheduler_is_not_called_posted_nor_offered_twice(auto):
    p = _approved(auto, _in(days=2), platforms=('facebook',))
    _record(auto, p)
    _set(auto, p['id'], scheduled_at=_in(hours=-2))
    d = _due(auto)
    assert d['to_post'] == [] and d['coming'][0]['platforms'][0]['status'] == 'unconfirmed'
    # somebody put it back to draft inside Postiz: Postiz may post it all the same, so it is not offered to a person
    _sync(auto, p, postiz_state='DRAFT')
    assert _due(auto)['to_post'] == [] and _get(auto, p['id'])['effective_state'] == 'scheduled'
    assert _posted(auto, p, 'facebook').get_json()['code'] == 'goes_by_itself'

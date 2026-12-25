"""The Home refresh writes the verified updates that GET /hub/home reads, and nothing else."""
import json
import os
import sqlite3

import pytest

from tests.test_biz_hub import (B, _ads_live, anon, app_client, client, dirs, env,  # noqa: F401
                                owner, platform)
from tests.test_biz_home import HOME, NEEDS, STAMP

COURSE = {
    'tenant': 'tenant-a',
    'progress': {'overall_pct': 42.7, 'modules': {
        'm0': {'recurring': False, 'total': 15, 'done': 15, 'awaiting_client': 0, 'pct': 100},
        'm2': {'recurring': False, 'total': 7, 'done': 4, 'awaiting_client': 1, 'pct': 57.1},
        'm4': {'recurring': False, 'total': 30, 'done': 2, 'awaiting_client': 22, 'pct': 6.7}}},
    'client_actions': [
        {'id': 'm2.domain.email', 'num': '2.6', 'title': 'Email on the domain', 'owner': 'together',
         'why': 'Domain quotes win', 'micro_lesson': 'A long lesson', 'status': 'awaiting_client',
         'module': {'id': 'm2', 'title': 'Going Live: Your Domain'}, 'updated_at': STAMP},
        {'id': 'm4.nap.apple', 'num': '4.2', 'title': 'Apple Maps listing', 'owner': 'client', 'why': None,
         'micro_lesson': '', 'status': 'awaiting_client',
         'module': {'id': 'm4', 'title': 'The NAP Web'}, 'updated_at': STAMP}],
    'recent_events': [{'at': STAMP, 'type': 'achievement', 'item': 'fifty-keywords', 'from': '', 'to': 'earned',
                       'source': 'sync', 'evidence': {'url': '', 'value': '50'}, 'note': 'Fifty', 'title': 'Fifty'}],
}
SITES = {'tenant': 'tenant-a', 'websites': [{'folder': 'example-a.com', 'domain': 'example-a.com'}]}


def _refresh():
    from services.biz import home_refresh
    code, result = home_refresh.run_once()
    return code, result.get('sections', result)


def _envelopes(env):
    with sqlite3.connect(env['a'] / 'business.db') as conn:
        return dict(conn.execute("SELECT key, value FROM meta WHERE key LIKE 'hub.snapshot.v1.%'").fetchall())


def _step(ident, status, at, owner='jambot', title='Step', **more):
    return {'id': ident, 'owner': owner, 'title': title, 'state': {'status': status, 'updated_at': at}, **more}


STATE = {'tenant': 'tenant-a', 'tpl_vars': {'CITY': 'Sampleton'}, 'modules': [{'id': 'm2', 'items': [
    _step('m2.old', 'done', '2026-07-01T10:00:00Z', title='Older finished step'),
    _step('m2.mine', 'done', '2026-07-09T10:00:00Z', owner='client', title='The owner did this alone'),
    _step('m2.open', 'awaiting_client', '2026-07-09T10:00:00Z', title='Still waiting'),
    _step('m2.blank', 'done', '2026-07-09T10:00:00Z', title=''),
    _step('m2.gap', 'done', '2026-07-09T10:00:00Z', title='Page for {{UNKNOWN}}'),
    _step('m2.city', 'done', '2026-07-03T10:00:00Z', title='Listing in {{CITY}}', client_title=None)]}],
    'sprints': [{'items': [_step('dyn.a', 'done', '2026-07-05T10:00:00Z', owner='together', title='x',
                                 client_title='New flyer')]}]}


def _marked(item, source='agent', before='in_progress'):
    return {'item': item, 'from': before, 'to': 'done', 'source': source, 'at': STAMP}


# the step log: what our agent marked done
HISTORY = {'tenant': 'tenant-a', 'events': [_marked(i) for i in
                                            ('m2.old', 'm2.mine', 'm2.blank', 'm2.gap', 'm2.city', 'dyn.a')]}


@pytest.fixture()
def sources(platform):
    platform.extra['/api/course/item-history'] = HISTORY
    platform.extra['/api/course/state'] = STATE
    platform.extra.update({'/api/course/next': COURSE, '/api/websites/available': SITES})
    platform.ads.update(_ads_live())
    return platform


def test_refresh_fills_the_home_and_page_loads_stay_offline(client, owner, env, sources):
    before = client.get(HOME).get_json()['sections']
    assert all(before[s]['state'] == 'not_built' for s in ('leads', 'seo', 'site', 'ads', 'course'))
    code, report = _refresh()
    assert code == 0, report
    assert {k: v for k, v in report.items() if k != 'crm'} == {
        'leads': 'written', 'seo': 'written', 'site': 'written', 'ads': 'written', 'course': 'written'}
    sources.calls.clear()
    s = client.get(HOME).get_json()['sections']
    assert s['leads']['source'] == 'snapshot' and s['leads']['counts']['new'] == 2
    assert s['seo']['counts']['reports'] == 1 and s['seo']['domains'] == ['example-a.com']
    assert s['site']['primary_url'] == 'https://example-a.com'
    assert s['ads']['counts']['clicks'] == 8 and s['ads']['state'] == 'live'
    assert s['course']['counts']['awaiting_client'] == 23
    assert [a['id'] for a in s['course']['next']['client_actions']] == ['m2.domain.email', 'm4.nap.apple']
    assert s['crm']['state'] == 'not_built'          # no CRM source: still says it is waiting
    assert all(s[k]['as_of'] and not s[k]['stale'] for k in ('leads', 'seo', 'site', 'ads', 'course'))
    needs = client.get(NEEDS).get_json()
    assert needs['counts']['needs'] == 23 and len(needs['cards']) == 2
    assert needs['sources']['course']['status'] == 'live'
    assert not sources.calls                         # the page loads read the saved updates only


def test_saved_updates_hold_counts_not_people(client, owner, env, sources):
    client.get(HOME)
    _refresh()
    saved = json.dumps(_envelopes(env))
    for private in ('Lead Person Secret', '555-0100', 'Ads Campaign Secret Name', 'A long lesson'):
        assert private not in saved


@pytest.mark.parametrize('mode', ['refuse', 'garbage'])
def test_unreadable_source_keeps_the_last_good_update(client, owner, env, sources, mode):
    client.get(HOME)
    assert _refresh()[0] == 0
    good = _envelopes(env)
    sources.mode = mode
    code, report = _refresh()
    assert code == 1
    assert all(report[k].startswith("kept:") for k in ("leads", "seo", "site", "ads", "course")), report
    assert _envelopes(env) == good
    assert client.get(HOME).get_json()['sections']['leads']['counts']['new'] == 2


def test_another_companys_plan_is_never_saved(client, owner, env, sources):
    client.get(HOME)
    sources.extra['/api/course/next'] = dict(COURSE, tenant='tenant-b')
    _, report = _refresh()
    assert report['course'].startswith('kept:')
    assert 'hub.snapshot.v1.course' not in _envelopes(env)
    foreign = json.loads(json.dumps(COURSE))
    foreign['client_actions'][0]['module']['tenant'] = 'tenant-b'
    sources.extra['/api/course/next'] = foreign
    _, report = _refresh()
    assert report['course'].startswith('kept:')
    assert 'hub.snapshot.v1.course' not in _envelopes(env)


def test_a_plan_that_does_not_add_up_is_not_saved(client, owner, env, sources):
    client.get(HOME)
    short = json.loads(json.dumps(COURSE))
    short['client_actions'] = short['client_actions'][:1]          # 23 waiting but one preview row
    sources.extra['/api/course/next'] = short
    _, report = _refresh()
    assert report['course'].startswith('kept:')
    assert 'hub.snapshot.v1.course' not in _envelopes(env)


def test_no_platform_is_refused_without_writing(client, owner, env, monkeypatch):
    client.get(HOME)
    monkeypatch.setenv('BIZ_PLATFORM_API_URL', 'off')
    code, result = _refresh()
    assert code == 2 and 'refused' in result
    assert _envelopes(env) == {}


@pytest.mark.parametrize('raw, expected', [('', 0), ('off', 0), ('0', 0), ('60', 300), ('2400', 2400),
                                           ('3600', 3000), ('99999', 3000), ('x', 1800)])
def test_refresh_interval(monkeypatch, raw, expected):
    from services.biz import home_refresh
    monkeypatch.setenv('BIZ_HOME_REFRESH_S', raw)
    assert home_refresh.interval_s() == expected


def test_default_interval_is_inside_the_stale_window(monkeypatch):
    from services.biz import home, home_refresh
    monkeypatch.delenv('BIZ_HOME_REFRESH_S', raising=False)
    assert 0 < home_refresh.interval_s() * 2 <= home.STALE_AFTER.total_seconds()
    # the longest allowed pass, slept 10% late, still lands before the saved figure goes stale
    assert home_refresh.MAX_INTERVAL_S * 1.1 < home.STALE_AFTER.total_seconds()


def test_background_passes_are_spread_out(monkeypatch):
    import time as _time
    from services.biz import home_refresh
    sleeps, passes = [], []

    class Stop(BaseException):
        pass

    def fake_sleep(s):
        sleeps.append(s)
        if len(sleeps) > 3:
            raise Stop

    monkeypatch.setenv('BIZ_HOME_REFRESH_S', '1800')
    monkeypatch.setattr(_time, 'sleep', fake_sleep)
    monkeypatch.setattr(home_refresh, 'run_once', lambda: passes.append(1) or (0, {}))
    monkeypatch.setattr('threading.Thread.start', lambda self: None)
    drawn = []
    monkeypatch.setattr(home_refresh.random, 'uniform', lambda lo, hi: drawn.append((lo, hi)) or hi)
    t = home_refresh.start_background()
    with pytest.raises(Stop):
        t._target()
    assert drawn == [(20, 300), (0.9, 1.1), (0.9, 1.1), (0.9, 1.1)]
    assert sleeps[0] == 300 and all(s == pytest.approx(1980) for s in sleeps[1:]) and len(passes) == 3


def test_one_ads_meta_read_per_pass(client, owner, env, sources):
    client.get(HOME)
    sources.calls.clear()
    assert _refresh()[1]['ads'] == 'written'
    assert [p for p, _ in sources.calls if p.startswith('/api/ads/v1/meta')] == ['/api/ads/v1/meta']


def test_plan_free_text_is_capped_like_the_events(client, owner, env, sources):
    client.get(HOME)
    long = json.loads(json.dumps(COURSE))
    long['client_actions'][0].update(title='T' * 5000, why='W' * 5000)
    long['client_actions'][0]['module']['title'] = 'M' * 5000
    sources.extra['/api/course/next'] = long
    assert _refresh()[1]['course'] == 'written'
    saved = json.loads(_envelopes(env)['hub.snapshot.v1.course'])['payload']['next']['client_actions'][0]
    assert saved['title'] == 'T' * 240 and saved['why'] == 'W' * 240 and saved['module']['title'] == 'M' * 240
    shown = client.get(HOME).get_json()['sections']['course']['next']['client_actions'][0]
    assert len(shown['title']) == 240


def test_home_keeps_only_finished_work_by_name(client, owner, env, sources):
    client.get(HOME)
    assert _refresh()[1]['course'] == 'written'
    events = client.get(HOME).get_json()['sections']['course']['next']['recent_events']
    assert [e['title'] for e in events] == ['New flyer', 'Listing in Sampleton', 'Older finished step']
    assert all(e['to'] == 'done' and e['at'] for e in events)
    assert set(events[0]) == {'title', 'item', 'to', 'type', 'at'}


@pytest.mark.parametrize('state', [dict(STATE, tenant='tenant-b'), 'not a course',
                                   dict(STATE, modules=[{'items': [{'tenant': 'tenant-b'}]}])])
def test_steps_that_cannot_be_trusted_keep_the_last_list(client, owner, env, sources, state):
    client.get(HOME)
    assert _refresh()[1]['course'] == 'written'
    good = _finished(env)
    sources.extra['/api/course/state'] = state
    assert _refresh()[1]['course'] == 'written'
    assert good and _finished(env) == good


def _finished(env):
    return json.loads(_envelopes(env)['hub.snapshot.v1.course'])['payload']['next']['recent_events']


@pytest.mark.parametrize('broken', ['/api/course/state', '/api/course/item-history'])
def test_a_failed_step_read_does_not_stop_the_plan_update(client, owner, env, sources, broken):
    from services.biz import home_refresh
    client.get(HOME)
    assert _refresh()[1]['course'] == 'written'
    before = _finished(env)
    getattr(home_refresh, '_OURS', {}).clear()
    changed = json.loads(json.dumps(COURSE))
    changed['progress']['overall_pct'] = 55.5
    sources.extra['/api/course/next'] = changed
    sources.extra[broken] = {'tenant': 'tenant-b'}                  # not an answer we may use
    assert _refresh()[1]['course'] == 'written'
    course = json.loads(_envelopes(env)['hub.snapshot.v1.course'])['payload']
    assert course['next']['progress']['overall_pct'] == 55.5       # the plan itself moved on
    assert before and course['next']['recent_events'] == before


def test_a_step_found_already_done_is_not_called_our_work(client, owner, env, sources):
    sources.extra['/api/course/item-history'] = {'tenant': 'tenant-a', 'events': [
        _marked('m2.old', source='sync', before='queued'),          # found on their own website
        _marked('m2.city', before='done'),                          # noted again after it was found
        _marked('dyn.a')]}
    client.get(HOME)
    assert _refresh()[1]['course'] == 'written'
    assert [e['title'] for e in _finished(env)] == ['New flyer']


# ── a brand-new business ─────────────────────────────────────────────────────
NOT_SEEDED = (404, {'error': 'not seeded'})       # the course service's answer (course-routes.js, GET /next)


def test_a_brand_new_business_is_caught_up(client, owner, env, platform):
    """Every part answers "nothing yet". The Home page (MCERQUA/jamdash) tests its new-business screen with exactly
    these two answers: NEW_BUSINESS_OUT=<file> writes them for its scripts/fixtures/new-business.json."""
    platform.extra.update({
        '/api/course/next': NOT_SEEDED, '/api/course/state': NOT_SEEDED,
        '/api/leads/stats': {'stats': {'total': 0, 'new_count': 0, 'contacted': 0, 'quoted': 0, 'won': 0, 'lost': 0,
                                       'spam': 0}},
        '/api/leads': {'leads': []}, '/api/seo/projects': {'projects': []}, '/api/seo/reports': {'reports': []},
        '/api/websites/available': {'tenant': 'tenant-a', 'websites': []}})
    client.get(HOME)
    report = _refresh()[1]
    assert report['course'] == 'written', report
    home = client.get(HOME).get_json()
    course = home['sections']['course']
    assert course['state'] == 'empty' and course['counts'] == {} and 'next' not in course
    needs = client.get(NEEDS).get_json()
    assert needs['sources']['course']['status'] == 'empty', needs['sources']
    assert needs['counts']['needs'] == 0 and needs['cards'] == []
    assert not {n: s for n, s in needs['sources'].items() if s['status'] not in ('live', 'empty')}
    out = os.getenv('NEW_BUSINESS_OUT')
    if out:
        with open(out, 'w', encoding='utf-8') as f:
            json.dump({'home': home, 'feed': needs}, f, indent=1, sort_keys=True)


@pytest.mark.parametrize('answer', [(404, {'error': 'Not Found'}), (404, []), (500, {'error': 'not seeded'})])
def test_another_failure_is_not_taken_for_no_course(client, owner, env, sources, answer):
    client.get(HOME)
    assert _refresh()[1]['course'] == 'written'
    good = _envelopes(env)['hub.snapshot.v1.course']
    sources.extra['/api/course/next'] = answer
    assert _refresh()[1]['course'].startswith('kept:')
    assert _envelopes(env)['hub.snapshot.v1.course'] == good


def test_only_the_newest_finish_says_who_did_it(client, owner, env, sources):
    sources.extra['/api/course/item-history'] = {'tenant': 'tenant-a', 'events': [          # newest first
        _marked('m2.old', source='sync', before='queued'),           # found done again after ours was taken back
        {'item': 'm2.old', 'from': 'done', 'to': 'queued', 'source': 'host-correction', 'at': STAMP},
        _marked('m2.old'),
        {'item': 'm2.city', 'from': 'in_progress', 'to': 'done', 'at': STAMP},        # nobody named
        _marked('dyn.a'),
        _marked('dyn.a', source='sync', before='queued')]}
    client.get(HOME)
    assert _refresh()[1]['course'] == 'written'
    assert [e['title'] for e in _finished(env)] == ['New flyer']


@pytest.mark.parametrize('when', ['0001-01-01T00:00:00+05:00', '0001-01-01', '9999-12-31T23:00:00-05:00'])
def test_a_date_that_makes_no_sense_is_unknown_not_a_crash(client, owner, env, sources, when):
    from services.biz import feed, hub
    assert hub._parse_ts(when) is None and feed._parse(when) is None
    state = json.loads(json.dumps(STATE))
    state['modules'][0]['items'][0]['state']['updated_at'] = when
    sources.extra['/api/course/state'] = state
    client.get(HOME)
    assert _refresh()[1]['course'] == 'written'
    assert [e['title'] for e in _finished(env)] == ['New flyer', 'Listing in Sampleton']

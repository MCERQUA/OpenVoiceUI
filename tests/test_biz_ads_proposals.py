"""pack:ads approve flow (2026-12-07, the platform host, NEWBORN [probation]): ads_proposal + the owner's approve / decline.

Cases come from the rules (Mike 2026-12-07 "i dont want to approve anything if theres no system to run it yet"; memory
every-ad-dollar-must-buy-knowledge; clients are jail cells), not from the code:
  * only the business's own agent proposes; only the OWNER decides (agent key 403, platform admin 403);
  * a proposal is an experiment: hypothesis, metric and review date are required and land on the Test board;
  * money needs a second reader (claim_check) and whole-cent micros; an amount is required;
  * approving only moves it to approved (nothing else changes); a decision is final and idempotent; If-Match;
  * the generic record routes cannot write it (route-owned), and another business cannot see or decide it (404).
  * "the OWNER" is ONE named Clerk id (BIZ_OWNER_USER_ID) signed in with Clerk on the business's own origin: any other
    allowlisted user, a staff-origin session (even the named owner's) and the platform admin on any origin are 403;
    an unset owner id refuses everyone (PR #668 review B1/B2, probes ported below);
  * the linked experiment's decision fields are written only by the decide route (review N1).
Runs two containers side by side (tests/test_biz_feed.py `world`).
"""
import contextlib
import itertools
import time
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_biz_feed import B, OWNER, SRC, _platform_admin, clerk, platform, world  # noqa: F401

NOW = datetime.now(timezone.utc)
CHECK = {'by': 'acme reviewer', 'model': 'claude-sonnet-4', 'verdict': 'PASS',
         'at': (NOW - timedelta(hours=1)).isoformat(timespec='seconds').replace('+00:00', 'Z')}
_SEQ = itertools.count(1)


def _idem(prefix):
    # Unique per call, but never a long digit run: a 19-digit time.time_ns() id is Luhn-valid ~1 in 10 runs and the
    # card-number guard (services/biz/schema.py contains_card_number) then refuses the body with 422.
    return f'{prefix}-n{next(_SEQ):04d}'


REVIEW = (NOW.date() + timedelta(days=14)).isoformat()


def _enable(c):
    r = c.agent('POST', f'{B}/packs/ads/enable', json={'source': SRC})
    assert r.status_code == 200, r.get_json()


def _propose(c, **kw):
    body = {'kind': 'campaign_build', 'title': 'Roofing test in Visalia',
            'summary': 'A small Search campaign for roofing searches in Visalia, built paused.',
            'hypothesis': 'Roofing searches in Visalia bring at least one booked roofing call in 30 days.',
            'metric': 'calls from the roofing campaign; cost per call', 'review_date': REVIEW,
            'money': {'monthly_micros': 100_000_000, 'daily_budget_micros': 3_290_000},
            'claim_check': CHECK, 'draft_ref': 'visalia-roofing-20261207', 'idem': _idem('prop'),
            'source': SRC}
    body.update(kw)
    body = {k: v for k, v in body.items() if v is not None}
    return c.agent('POST', f'{B}/ads/proposals', json=body)


def _decide(c, pid, decision, version, idem=None, who=None, **extra):
    body = {'decision': decision, 'idem': idem or _idem('dec'), **extra}
    call = who or c.owner
    return call('POST', f'{B}/ads/proposals/{pid}/decide', json=body, if_match=version)


def test_needs_the_pack(world):
    r = world['a'].agent('GET', f'{B}/ads/proposals')
    assert r.status_code == 404 and r.get_json()['code'] == 'pack_not_enabled'


def test_agent_proposes_and_it_is_an_experiment_on_the_test_board(world):
    a = world['a']
    _enable(a)
    r = _propose(a)
    assert r.status_code == 201, r.get_json()
    out = r.get_json()
    p, e = out['proposal'], out['experiment']
    assert p['data']['state'] == 'proposed' and p['data']['proposed_by_role'] == 'agent'
    assert p['data']['money'] == {'daily_budget_micros': 3_290_000, 'monthly_micros': 100_000_000}
    assert e['data']['question'].startswith('Roofing searches') and e['data']['metric'].startswith('calls')
    assert e['data']['details']['review_date'] == REVIEW and e['data']['details']['proposal_id'] == p['id']
    assert e['data']['status'] == 'queued' and p['data']['experiment_id'] == e['id']
    lst = a.owner('GET', f'{B}/ads/proposals?state=proposed').get_json()
    assert [x['id'] for x in lst['proposals']] == [p['id']]
    board = a.owner('GET', f'{B}/ads/board').get_json()
    assert board['lists']['ads_proposal']['by_state'] == {'proposed': 1}


def test_retry_with_the_same_idem_writes_nothing(world):
    a = world['a']
    _enable(a)
    r1 = _propose(a, idem='same-idem-123')
    r2 = _propose(a, idem='same-idem-123')
    assert r1.status_code == 201 and r2.status_code == 200 and r2.get_json()['replayed'] is True
    assert r1.get_json()['proposal']['id'] == r2.get_json()['proposal']['id']
    assert a.owner('GET', f'{B}/ads/proposals').get_json()['count'] == 1


@pytest.mark.parametrize('over,code', [
    ({'hypothesis': None}, 'bad_hypothesis'),                        # no question = no knowledge bought
    ({'metric': None}, 'bad_metric'),
    ({'review_date': None}, 'bad_review_date'),
    ({'review_date': '2020-01-01'}, 'bad_review_date'),
    ({'review_date': '2026-13-40'}, 'bad_review_date'),
    ({'money': None}, 'bad_money'),
    ({'money': {'max_cpc_micros': 2_000_000}}, 'bad_money'),         # no amount the owner approves
    ({'money': {'daily_budget_micros': 3_290_001}}, 'bad_money'),    # not whole cents
    ({'money': {'daily_budget_micros': -10_000}}, 'bad_money'),
    ({'money': {'daily_budget_micros': True}}, 'bad_money'),
    ({'money': {'daily_budget_micros': 1_000_000, 'tip': 1}}, 'bad_money'),
    ({'claim_check': None}, 'claim_check_required'),                 # money needs a second reader
    ({'claim_check': dict(CHECK, model='glm-5')}, 'claim_check_required'),
    ({'claim_check': dict(CHECK, verdict='FAIL')}, 'claim_check_failed'),
    ({'kind': 'enable_everything'}, 'bad_kind'),
    ({'draft_ref': '../etc/passwd'}, 'bad_draft_ref'),
    ({'tenant': 'tenant-b'}, None),                                   # naming a tenant: refused before anything
    ({'state': 'approved'}, 'bad_request'),                           # the body cannot pre-approve itself
    ({'idem': 'x'}, 'idem_required'),
])
def test_bad_proposals_are_refused_and_write_nothing(world, over, code):
    a = world['a']
    _enable(a)
    r = _propose(a, **over)
    assert r.status_code in (400, 422), r.get_json()
    if code:
        assert r.get_json()['code'] == code, r.get_json()
    assert a.owner('GET', f'{B}/ads/proposals').get_json()['count'] == 0
    assert a.owner('GET', f'{B}/ads_experiment').get_json()['records'] == []


def test_owner_cannot_propose(world):
    a = world['a']
    _enable(a)
    r = a.owner('POST', f'{B}/ads/proposals', json={'kind': 'campaign_build', 'idem': 'owner-prop-1'})
    assert r.status_code == 403 and r.get_json()['code'] == 'agent_only'


def test_owner_approves_and_only_the_state_moves(world):
    a = world['a']
    _enable(a)
    p = _propose(a).get_json()['proposal']
    r = _decide(a, p['id'], 'approve', p['version'], reason='Yes go ahead')
    assert r.status_code == 200, r.get_json()
    d = r.get_json()['proposal']['data']
    assert d['state'] == 'approved' and d['decided_by'] == f'clerk:{OWNER["tenant-a"]}' and d['decided_at']
    assert d['decision_reason'] == 'Yes go ahead'
    assert {k: v for k, v in d.items() if k not in ('state', 'decided_by', 'decided_at', 'decision_reason',
                                                     'decision_idem_sha256')} == \
        {k: v for k, v in p['data'].items() if k != 'state'}       # nothing else changed (money, draft, hypothesis)
    exp = a.owner('GET', f'{B}/ads_experiment/{p["data"]["experiment_id"]}').get_json()
    assert exp['data']['details']['decision'] == 'approved' and exp['data']['status'] == 'queued'
    assert 'nothing has changed in the ad account' in r.get_json()['next']


def test_owner_declines_and_the_test_is_stopped_with_his_words(world):
    a = world['a']
    _enable(a)
    p = _propose(a).get_json()['proposal']
    r = _decide(a, p['id'], 'decline', p['version'], reason='Not this month')
    assert r.status_code == 200 and r.get_json()['proposal']['data']['state'] == 'declined'
    exp = a.owner('GET', f'{B}/ads_experiment/{p["data"]["experiment_id"]}').get_json()
    assert exp['data']['status'] == 'stopped' and 'Not this month' in exp['data']['decision']


def test_agent_and_platform_admin_can_never_decide(world):
    a = world['a']
    _enable(a)
    p = _propose(a).get_json()['proposal']
    r = _decide(a, p['id'], 'approve', p['version'], who=a.agent)
    assert r.status_code == 403 and r.get_json()['code'] == 'owner_only'
    with _platform_admin(a):
        r = a.call('POST', f'{B}/ads/proposals/{p["id"]}/decide', as_user='user_platform_admin',
                   json={'decision': 'approve', 'idem': 'admin-dec-1'}, if_match=p['version'])
        assert r.status_code == 403 and r.get_json()['code'] == 'admin_read_only', r.get_json()
    assert a.owner('GET', f'{B}/ads/proposals/{p["id"]}').get_json()['proposal']['data']['state'] == 'proposed'


def test_decision_is_final_idempotent_and_needs_if_match(world):
    a = world['a']
    _enable(a)
    p = _propose(a).get_json()['proposal']
    r = a.owner('POST', f'{B}/ads/proposals/{p["id"]}/decide', json={'decision': 'approve', 'idem': 'dec-final-1'})
    assert r.status_code == 428
    r = _decide(a, p['id'], 'approve', p['version'] + 5, idem='dec-final-1')
    assert r.status_code == 409 and r.get_json()['code'] == 'version_conflict'
    r1 = _decide(a, p['id'], 'approve', p['version'], idem='dec-final-1')
    assert r1.status_code == 200
    v = r1.get_json()['proposal']['version']
    r2 = _decide(a, p['id'], 'approve', v, idem='dec-final-1')                 # the same tap again: replay
    assert r2.status_code == 200 and r2.get_json()['replayed'] is True
    r3 = _decide(a, p['id'], 'decline', v, idem='dec-final-2')                 # changing his mind is a new proposal
    assert r3.status_code == 409 and r3.get_json()['code'] == 'already_decided'
    r = _decide(a, p['id'], 'maybe', v)
    assert r.status_code == 422 and r.get_json()['code'] == 'bad_decision'


def test_generic_record_routes_cannot_write_or_flip_a_proposal(world):
    a = world['a']
    _enable(a)
    p = _propose(a).get_json()['proposal']
    for who in (a.agent, a.owner):
        r = who('POST', f'{B}/ads_proposal', json={'data': {'kind': 'campaign_build', 'title': 'x', 'hypothesis': 'h',
                                                             'metric': 'm', 'review_date': REVIEW,
                                                             'state': 'approved'}, 'source': SRC})
        assert r.status_code == 409 and r.get_json()['code'] == 'use_feed_route', r.get_json()
        r = who('PATCH', f'{B}/ads_proposal/{p["id"]}', json={'data': {'state': 'approved'}, 'source': SRC},
                headers={'If-Match': str(p['version'])})
        assert r.status_code == 409
    assert a.owner('GET', f'{B}/ads/proposals/{p["id"]}').get_json()['proposal']['data']['state'] == 'proposed'


def test_another_business_cannot_see_or_decide_it(world):
    a, b = world['a'], world['b']
    _enable(a)
    _enable(b)
    p = _propose(a).get_json()['proposal']
    assert b.owner('GET', f'{B}/ads/proposals').get_json()['count'] == 0
    r = b.owner('GET', f'{B}/ads/proposals/{p["id"]}')
    assert r.status_code == 404
    r = _decide(b, p['id'], 'approve', p['version'])
    assert r.status_code == 404
    # tenant-b's owner session is not a user of tenant-a
    r = a.call('POST', f'{B}/ads/proposals/{p["id"]}/decide', as_user=OWNER['tenant-b'],
               json={'decision': 'approve', 'idem': 'cross-dec-1'}, if_match=p['version'])
    assert r.status_code in (401, 403)
    assert a.owner('GET', f'{B}/ads/proposals/{p["id"]}').get_json()['proposal']['data']['state'] == 'proposed'


def test_agent_withdraws_its_own_proposal_and_it_stays(world):
    a = world['a']
    _enable(a)
    p = _propose(a).get_json()['proposal']
    r = a.owner('POST', f'{B}/ads/proposals/{p["id"]}/withdraw', json={'reason': 'x'})
    assert r.status_code == 403
    r = a.agent('POST', f'{B}/ads/proposals/{p["id"]}/withdraw', json={'reason': 'owner changed the budget',
                                                                        'source': SRC})
    assert r.status_code == 200 and r.get_json()['proposal']['data']['state'] == 'withdrawn'
    r = _decide(a, p['id'], 'approve', r.get_json()['proposal']['version'])
    assert r.status_code == 409 and r.get_json()['code'] == 'already_decided'
    assert a.owner('GET', f'{B}/ads/proposals?state=withdrawn').get_json()['count'] == 1


# ── PR #668 review: who "the owner" is (B1, B2) and the experiment's decision fields (N1) ──────────────────────────
@contextlib.contextmanager
def _env(c, **kv):
    """Run c's calls with extra env / allowlist (restored after)."""
    import os
    import services.auth as auth
    orig = c.inside
    allow = kv.pop('allowed', None)

    @contextlib.contextmanager
    def inside():
        with orig():
            saved = {k: os.environ.get(k) for k in kv}
            saved_allow = auth._ALLOWED_USER_IDS
            for k, v in kv.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            if allow is not None:
                auth._ALLOWED_USER_IDS = set(allow)
            try:
                yield
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
                auth._ALLOWED_USER_IDS = saved_allow
    c.inside = inside
    try:
        yield
    finally:
        c.inside = orig


def _state(a, pid):
    return a.owner('GET', f'{B}/ads/proposals/{pid}').get_json()['proposal']['data']['state']


def test_a_second_allowlisted_user_who_is_not_the_owner_cannot_approve(world):
    """B1: acme has 4 ALLOWED_USER_IDS / 3 ADMIN_USER_IDS; every allowlisted Clerk user is biz_role 'owner'."""
    a = world['a']
    _enable(a)
    p = _propose(a).get_json()['proposal']
    with _env(a, allowed={OWNER['tenant-a'], 'user_office_helper'}):
        r = a.call('POST', f'{B}/ads/proposals/{p["id"]}/decide', as_user='user_office_helper',
                   json={'decision': 'approve', 'idem': 'helper-dec-1'}, if_match=p['version'])
        assert r.status_code == 403 and r.get_json()['code'] == 'not_the_owner', r.get_json()
        assert _state(a, p['id']) == 'proposed'
        r = _decide(a, p['id'], 'approve', p['version'])                        # positive control: the named owner
        assert r.status_code == 200 and r.get_json()['proposal']['data']['state'] == 'approved', r.get_json()


@pytest.mark.parametrize('owner_env', [None, '', '  ', 'not-a-clerk-id', 'clerk:user_owner_a'])
def test_no_named_owner_means_nobody_decides(world, owner_env):
    a = world['a']
    _enable(a)
    p = _propose(a).get_json()['proposal']
    with _env(a, BIZ_OWNER_USER_ID=owner_env):
        r = _decide(a, p['id'], 'approve', p['version'])
        assert r.status_code == 403 and r.get_json()['code'] == 'owner_not_configured', r.get_json()
    assert _state(a, p['id']) == 'proposed'


def test_the_owner_id_naming_the_platform_admin_still_never_lets_him_decide(world):
    a = world['a']
    _enable(a)
    p = _propose(a).get_json()['proposal']
    with _platform_admin(a), _env(a, BIZ_OWNER_USER_ID='user_platform_admin'):
        r = a.call('POST', f'{B}/ads/proposals/{p["id"]}/decide', as_user='user_platform_admin',
                   json={'decision': 'approve', 'idem': 'admin-dec-2'}, if_match=p['version'])
        assert r.status_code == 403 and r.get_json()['code'] == 'admin_read_only', r.get_json()
    assert _state(a, p['id']) == 'proposed'


def test_agent_cannot_forge_the_decision_on_the_linked_experiment(world):
    """N1: ads_experiment is not route-owned, but its details.decision / decided_at / proposal_id are."""
    a = world['a']
    _enable(a)
    out = _propose(a).get_json()
    e = out['experiment']
    for forged in ({'decision': 'approved'}, {'decided_at': '2026-12-07T00:00:00Z'}, {'proposal_id': 'other'}):
        for who in (a.agent, a.owner):
            det = dict(e['data']['details'], **forged)
            r = who('PATCH', f'{B}/ads_experiment/{e["id"]}', json={'data': {'details': det}, 'source': SRC},
                    headers={'If-Match': str(e['version'])})
            assert r.status_code == 403 and r.get_json()['code'] == 'decision_route_owned', r.get_json()
    det = {k: v for k, v in e['data']['details'].items() if k != 'proposal_id'}   # dropping the link is a change too
    r = a.agent('PATCH', f'{B}/ads_experiment/{e["id"]}', json={'data': {'details': det}, 'source': SRC},
                headers={'If-Match': str(e['version'])})
    assert r.status_code == 403 and r.get_json()['code'] == 'decision_route_owned'
    r = a.agent('POST', f'{B}/ads_experiment', json={'data': {'name': 'Forged', 'details': {'decision': 'approved'}},
                                                     'source': SRC})
    assert r.status_code == 403 and r.get_json()['code'] == 'decision_route_owned', r.get_json()
    # the agent still runs the Test board: other fields, and details with the decision keys untouched
    det = dict(e['data']['details'], note='built paused')
    r = a.agent('PATCH', f'{B}/ads_experiment/{e["id"]}', json={'data': {'details': det, 'metric': 'calls'},
                                                               'source': SRC}, headers={'If-Match': str(e['version'])})
    assert r.status_code == 200, r.get_json()
    r = a.agent('POST', f'{B}/ads_experiment', json={'data': {'name': 'Plain test', 'details': {'x': 1}}, 'source': SRC})
    assert r.status_code in (200, 201), r.get_json()
    # and the owner's decide route still writes them
    p = out['proposal']
    r = _decide(a, p['id'], 'approve', p['version'])
    assert r.status_code == 200
    exp = a.owner('GET', f'{B}/ads_experiment/{e["id"]}').get_json()
    assert exp['data']['details']['decision'] == 'approved' and exp['data']['details']['note'] == 'built paused'


# B2: the staff origin (BIZ_STAFF_ORIGIN; set on no fleet tenant 2026-12-07) never decides for the owner
from tests import test_biz_crt_pack as crt  # noqa: E402
from tests.test_biz_crt_pack import dirs, h  # noqa: E402,F401


def _sbx_propose(h):
    h.agent()
    h.ok(h.post('/packs/ads/enable'))
    body = {'kind': 'budget_change', 'title': 'More budget', 'hypothesis': 'h1 hypothesis', 'metric': 'calls',
            'review_date': REVIEW, 'money': {'daily_budget_micros': 50_000_000}, 'claim_check': CHECK,
            'idem': _idem('sbx-prop')}
    return h.ok(h.post('/ads/proposals', body), 201)['proposal']


def _staff_decide(h, pid, version, user):
    h.staff(user)
    hdr = dict(h.h, **{'If-Match': str(version)})
    return h.c.post(f'{B}/ads/proposals/{pid}/decide', json={'decision': 'approve', 'idem': _idem('stf')},
                    headers=hdr, base_url=h.base)


def test_staff_origin_session_cannot_approve_ad_spend_even_as_the_named_owner(h, monkeypatch):
    monkeypatch.setenv('BIZ_OWNER_USER_ID', crt.STAFF_2)
    p = _sbx_propose(h)
    r = _staff_decide(h, p['id'], p['version'], crt.STAFF_2)
    assert r.status_code == 403 and r.get_json()['code'] == 'owner_only', (r.status_code, r.get_json())


def test_platform_admin_on_the_staff_origin_cannot_approve(h, monkeypatch):
    """g.biz_admin is set only in the Clerk branch; PackContext.is_platform_admin also checks the staff session."""
    import services.auth as auth
    monkeypatch.setattr(auth, '_PLATFORM_ADMIN_USER_IDS', {crt.STAFF_1})
    monkeypatch.setenv('BIZ_OWNER_USER_ID', crt.STAFF_1)
    p = _sbx_propose(h)
    r = _staff_decide(h, p['id'], p['version'], crt.STAFF_1)
    assert r.status_code == 403 and r.get_json().get('code') == 'admin_read_only', (r.status_code, r.get_json())

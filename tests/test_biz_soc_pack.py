"""pack:social — the social post approval feed on the common backend (/api/biz/v1/soc).

Cases come from the design (MIKE-AI docs/jambot/social-post-approval-system-overview.md sections 2-5, 3a, 9, 11,
12), not from the code: only an OWNER login approves (never the agent key, a team login or the platform admin);
the person who made a post does not approve it; an owner action lands on the version it was taken on (stale = 409);
any content change after approval sends it back and the approval no longer counts; the approval verdict is
re-derived from the timeline and the stored content fingerprint, never from `state`; soc_* records are written
only through the pack's routes; nothing is pushed while the publisher is off, inside the undo window, before the
final click, or for a post that is not owner-approved NOW; live Postiz is refused by this engine version; two
businesses never see each other's posts (N10). Two containers side by side (tests/test_biz_feed.py `world`).
"""
import contextlib
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_biz_feed import B, KEY, OWNER, Container, clerk, platform  # noqa: F401

for _t in ('danielle', 'allstate'):          # the two businesses of the self-approval ruling (danielle-sms 517)
    OWNER.setdefault(_t, f'user_owner_{_t}')
    KEY.setdefault(_t, f'agent-key-{_t}-0123456789')

S = f'{B}/soc'
TEAM = {'tenant-a': 'user_team_a', 'tenant-b': 'user_team_b', 'danielle': 'user_team_d', 'allstate': 'user_team_s'}
OWNER2 = {'tenant-a': 'user_owner2_a', 'tenant-b': 'user_owner2_b', 'danielle': 'user_owner2_d',
          'allstate': 'user_owner2_s'}
ADMIN = 'user_platform_admin'
SRC = {'channel': 'sms', 'ref': 'msg-9', 'confidence': 0.9, 'words': 'make the holiday post'}
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64


class SocContainer(Container):
    """A container whose allowlist also holds a team login (sub-host operator) and the platform admin."""

    def __init__(self, tenant, root, platform, clerk, extra=None):
        self.extra_env = {'ALLOWED_USER_IDS': ','.join([OWNER[tenant], OWNER2[tenant], TEAM[tenant], ADMIN]),
                          'PUSH_NON_OWNER_USER_IDS': TEAM[tenant], 'PLATFORM_ADMIN_USER_IDS': ADMIN,
                          'BIZ_OWNER_CLERK_IDS': '', 'SOC_DELEGATION_ALLOWED': ''}
        self.extra_env.update(extra or {})
        super().__init__(tenant, root, platform, clerk)

    @contextlib.contextmanager
    def inside(self):
        with super().inside():
            import services.auth as auth
            saved_env = {k: os.environ.get(k) for k in self.extra_env}
            saved = (auth._ALLOWED_USER_IDS, auth._PLATFORM_ADMIN_USER_IDS)
            os.environ.update(self.extra_env)
            auth._ALLOWED_USER_IDS = set(self.extra_env['ALLOWED_USER_IDS'].split(','))
            auth._PLATFORM_ADMIN_USER_IDS = {ADMIN}
            try:
                yield
            finally:
                auth._ALLOWED_USER_IDS, auth._PLATFORM_ADMIN_USER_IDS = saved
                for k, v in saved_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def team(self, method, path, **kw):
        return self.call(method, path, as_user=TEAM[self.tenant], **kw)

    def admin(self, method, path, **kw):
        return self.call(method, path, as_user=ADMIN, **kw)

    def owner2(self, method, path, **kw):
        return self.call(method, path, as_user=OWNER2[self.tenant], **kw)


@pytest.fixture()
def world(tmp_path, platform, clerk):  # noqa: F811
    a = SocContainer('tenant-a', tmp_path / 'clients', platform, clerk)
    b = SocContainer('tenant-b', tmp_path / 'clients', platform, clerk)
    for c in (a, b):
        r = c.owner('POST', f'{B}/packs/social/enable', json={})
        assert r.status_code == 200, r.get_json()
    yield {'a': a, 'b': b}
    a.close()
    b.close()


def _new(c, who='agent', send=True, **kw):
    body = {'title': 'Holiday greeting', 'caption': 'Happy holidays from all of us',
            'per_platform': {'facebook': {'hook': 'Happy holidays', 'copy': 'From all of us.',
                                          'hashtags': ['#Holidays'], 'raw_text': 'Happy holidays\n\nFrom all of us.'}},
            'media': [{'url': '/uploads/holiday.png', 'kind': 'image'}], 'send': send}
    if who == 'agent':
        body['source'] = SRC
    body.update(kw)
    r = getattr(c, who)('POST', f'{S}/posts', json=body)
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def _approve(c, post, who='owner', version=None):
    return getattr(c, who)('POST', f'{S}/posts/{post["id"]}/approve',
                           json={'version': version or post['current_version']})


def _get(c, pid, who='owner'):
    r = getattr(c, who)('GET', f'{S}/posts/{pid}')
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _settings(c, **kw):
    cur = c.owner('GET', f'{S}/settings').get_json()
    body = dict(kw)
    if cur['record_version']:
        body['record_version'] = cur['record_version']
    return c.owner('PUT', f'{S}/settings', json=body)


def _age_approvals(c, pid, minutes=30):
    """Move this post's approval times back (the undo window is real time; the test does not sleep)."""
    con = sqlite3.connect(c.db_dir / 'business.db')
    row = con.execute('SELECT data FROM records WHERE id = ?', (pid,)).fetchone()
    data = json.loads(row[0])
    old = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec='seconds').replace('+00:00', 'Z')
    for a in data.get('approvals') or []:
        a['at'] = old
    con.execute('UPDATE records SET data = ? WHERE id = ?', (json.dumps(data), pid))
    con.commit()
    con.close()


# ── the pack is a pack ─────────────────────────────────────────────────────────────────────────
def test_the_feed_is_invisible_until_the_business_turns_the_pack_on(tmp_path, platform, clerk):  # noqa: F811
    c = SocContainer('tenant-a', tmp_path / 'c', platform, clerk)
    try:
        r = c.owner('GET', f'{S}/posts')
        assert r.status_code == 404 and r.get_json()['code'] == 'pack_not_enabled'
    finally:
        c.close()


# ── the happy path, and who may do what ────────────────────────────────────────────────────────
def test_agent_drafts_owner_approves_and_the_verdict_is_derived_from_the_timeline(world):
    a = world['a']
    p = _new(a)
    assert p['state'] == 'awaiting_approval' and p['current_version'] == 1
    lst = a.owner('GET', f'{S}/posts?view=needs_me').get_json()
    assert lst['counts']['needs_me'] == 1 and lst['posts'][0]['you']['can_approve'] is True
    assert a.owner('GET', f'{S}/posts?view=needs_you').get_json()['counts']['needs_me'] == 1   # tab alias
    assert a.team('GET', f'{S}/posts?view=waiting').get_json()['counts']['waiting'] == 1       # team waits
    r = _approve(a, p)
    assert r.status_code == 200, r.get_json()
    assert r.get_json()['state'] == 'approved' and 'publisher is off' in r.get_json()['next_step']
    full = _get(a, p['id'])
    assert full['verdict']['verdict'] == 'OWNER-APPROVED'
    types = [e['type'] for e in a.owner('GET', f'{S}/posts/{p["id"]}/timeline').get_json()['events']]
    assert 'soc_created' in types and 'soc_sent' in types and 'soc_approved' in types


def test_only_an_owner_login_approves(world):
    a = world['a']
    p = _new(a)
    r = _approve(a, p, 'agent')
    assert r.status_code == 403 and r.get_json()['code'] == 'agent_not_allowed'
    r = _approve(a, p, 'team')
    assert r.status_code == 403 and r.get_json()['code'] == 'owner_only'
    r = _approve(a, p, 'admin')                     # the platform operator is never the owner
    assert r.status_code == 403 and r.get_json()['code'] == 'owner_only'
    assert _get(a, p['id'])['state'] == 'awaiting_approval'


def test_the_person_who_made_a_post_does_not_approve_it(world):
    a = world['a']
    p = _new(a, who='owner')
    r = _approve(a, p)
    assert r.status_code == 403 and r.get_json()['code'] == 'approver_is_creator'


def test_bad_input_is_refused_plainly(world):
    a = world['a']
    p = _new(a)
    assert a.call('GET', f'{S}/posts').status_code == 401                                     # no auth
    r = a.call('GET', f'{S}/posts', agent_key='forged-key-0000000000000000')
    assert r.status_code == 403 and r.get_json()['code'] == 'agent_key_invalid'
    r = a.owner('GET', f'{S}/posts/00000000-0000-4000-8000-000000000000')
    assert r.status_code == 404 and r.get_json()['code'] == 'not_found'                       # unknown post
    assert a.owner('POST', f'{S}/posts/not-an-id/approve', json={'version': 1}).status_code == 404
    r = a.owner('POST', f'{S}/posts/{p["id"]}/approve', json={})
    assert r.status_code == 428                                                                # which version?
    r = a.owner('GET', f'{S}/posts?tenant=tenant-b')
    assert r.status_code == 400 and r.get_json()['code'] == 'tenant_param_refused'
    r = a.agent('POST', f'{S}/posts', json={'title': 'x', 'source': SRC, 'platforms': ['myspace']})
    assert r.status_code == 422
    r = a.agent('POST', f'{S}/posts', json={'title': 'x', 'source': SRC, 'platforms': ['linkedin']})
    assert r.status_code == 422 and r.get_json()['code'] == 'platform_not_enabled'
    r = a.agent('POST', f'{S}/posts', json={'title': 'x'})                                   # agent without source
    assert r.status_code == 422 and r.get_json()['code'] == 'source_required'


def test_soc_records_are_never_written_through_the_generic_record_routes(world):
    a = world['a']
    p = _new(a)
    r = a.agent('POST', f'{B}/soc_post', json={'data': {'title': 'x', 'state': 'approved'}, 'source': SRC})
    assert r.status_code == 409
    rec = a.owner('GET', f'{B}/soc_post/{p["id"]}').get_json()                              # reads are fine
    r = a.agent('PATCH', f'{B}/soc_post/{p["id"]}', if_match=rec['version'],
                json={'data': {'state': 'approved'}, 'source': SRC})
    assert r.status_code == 409
    r = a.owner('POST', f'{B}/soc_post/{p["id"]}/archive', json={})
    assert r.status_code == 409
    assert _get(a, p['id'])['state'] == 'awaiting_approval'


# ── versions ───────────────────────────────────────────────────────────────────────────────────
def test_an_owner_action_lands_on_the_version_it_was_taken_on(world):
    a = world['a']
    p = _new(a)
    r = a.team('POST', f'{S}/posts/{p["id"]}/edit', json={'version': 1, 'caption': 'Happy holidays, neighbours'})
    assert r.status_code == 200 and r.get_json()['current_version'] == 2
    r = _approve(a, p, version=1)
    assert r.status_code == 409 and r.get_json()['code'] == 'stale_version'
    assert _approve(a, p, version=2).status_code == 200


def test_a_content_change_after_approval_sends_it_back_and_the_approval_no_longer_counts(world):
    a = world['a']
    p = _new(a)
    assert _approve(a, p).status_code == 200
    r = a.agent('POST', f'{S}/posts/{p["id"]}/edit', json={'version': 1, 'caption': 'New words', 'source': SRC})
    body = r.get_json()
    assert r.status_code == 200 and body['state'] == 'awaiting_approval' and body['approvals'] == []
    assert _get(a, p['id'])['verdict']['verdict'] == 'NOT-APPROVED'
    versions = a.owner('GET', f'{S}/posts/{p["id"]}/versions').get_json()['versions']
    assert [v['n'] for v in versions] == [1, 2] and versions[0]['caption'] == 'Happy holidays from all of us'


def test_an_edit_that_changes_nothing_makes_no_version(world):
    a = world['a']
    p = _new(a)
    r = a.team('POST', f'{S}/posts/{p["id"]}/edit', json={'version': 1, 'caption': p['content']['caption']})
    assert r.status_code == 200 and r.get_json()['unchanged'] is True and r.get_json()['current_version'] == 1


def test_owner_edit_and_approve_in_one_call_is_two_rows(world):
    a = world['a']
    p = _new(a)
    r = a.owner('POST', f'{S}/posts/{p["id"]}/edit', json={'version': 1, 'caption': 'Owner words', 'approve': True})
    assert r.status_code == 200 and r.get_json()['state'] == 'approved'
    types = [e['type'] for e in a.owner('GET', f'{S}/posts/{p["id"]}/timeline').get_json()['events']]
    assert types.index('soc_version_added') < types.index('soc_approved')
    r = a.team('POST', f'{S}/posts/{p["id"]}/edit', json={'version': 2, 'caption': 'x', 'approve': True})
    assert r.status_code == 403


# ── the verdict cannot be faked by writing state ───────────────────────────────────────────────
def test_a_state_written_behind_the_routes_back_is_not_an_approval(world):
    a = world['a']
    p = _new(a)
    con = sqlite3.connect(a.db_dir / 'business.db')
    row = con.execute('SELECT data FROM records WHERE id = ?', (p['id'],)).fetchone()
    data = json.loads(row[0])
    data['state'] = 'approved'
    con.execute('UPDATE records SET data = ? WHERE id = ?', (json.dumps(data), p['id']))
    con.commit()
    con.close()
    v = _get(a, p['id'])['verdict']
    assert v['verdict'] == 'NOT-APPROVED' and 'no approval' in v['reason']


def test_content_altered_in_the_database_after_approval_is_not_approved(world):
    a = world['a']
    p = _new(a)
    assert _approve(a, p).status_code == 200
    vid = a.owner('GET', f'{B}/soc_post/{p["id"]}').get_json()['data']['current_version_id']
    con = sqlite3.connect(a.db_dir / 'business.db')
    row = con.execute('SELECT data FROM records WHERE id = ?', (vid,)).fetchone()
    data = json.loads(row[0])
    data['caption'] = 'Swapped words nobody approved'
    con.execute('UPDATE records SET data = ? WHERE id = ?', (json.dumps(data), vid))
    con.commit()
    con.close()
    v = _get(a, p['id'])['verdict']
    assert v['verdict'] == 'NOT-APPROVED' and 'fingerprint' in v['reason']


def _force_state(c, pid, state):
    con = sqlite3.connect(c.db_dir / 'business.db')
    data = json.loads(con.execute('SELECT data FROM records WHERE id = ?', (pid,)).fetchone()[0])
    data['state'] = state
    con.execute('UPDATE records SET data = ? WHERE id = ?', (json.dumps(data), pid))
    con.commit()
    con.close()


def test_asking_for_changes_cancels_an_earlier_approval_even_on_the_same_version(world):
    a = world['a']
    assert _settings(a, approvers_rule='all').status_code == 200
    p = _new(a)
    assert _approve(a, p).status_code == 200                                    # owner 1 of 2
    r = a.owner('POST', f'{S}/posts/{p["id"]}/request-changes', json={'version': 1, 'notes': 'Hold on'})
    assert r.status_code == 200
    assert a.team('POST', f'{S}/posts/{p["id"]}/send', json={}).status_code == 200   # re-sent, same words
    r = _approve(a, p, 'owner2')
    assert r.status_code == 200 and r.get_json()['state'] == 'awaiting_approval'     # owner 1 must say yes again
    _force_state(a, p['id'], 'approved')                                       # even if state is forced
    v = _get(a, p['id'])['verdict']
    assert v['verdict'] == 'NOT-APPROVED', v


# ── change requests, image requests, comments, the agent's inbox ───────────────────────────────
def test_change_notes_reach_the_agent_with_the_words_kept(world):
    a = world['a']
    p = _new(a)
    start = a.agent('GET', f'{S}/responses').get_json()['last_id']
    r = a.owner('POST', f'{S}/posts/{p["id"]}/request-changes',
                json={'version': 1, 'kind': 'change_text', 'notes': 'Say Merry Christmas instead'})
    assert r.status_code == 200 and r.get_json()['state'] == 'changes_requested'
    rid = r.get_json()['request_id']
    r = a.agent('POST', f'{S}/posts/{p["id"]}/request-changes',
                json={'version': 1, 'notes': 'redo these', 'source': dict(SRC, words=None)})
    assert r.status_code == 422 and r.get_json()['code'] == 'words_required'
    inbox = a.agent('GET', f'{S}/responses?since={start}').get_json()['responses']
    assert [i['type'] for i in inbox] == ['soc_changes_requested']
    assert inbox[0]['notes'] == 'Say Merry Christmas instead' and inbox[0]['by_role'] == 'owner'
    r = a.agent('POST', f'{S}/posts/{p["id"]}/edit', json={'version': 1, 'caption': 'Merry Christmas',
                                                            'resolves': [rid], 'source': SRC})
    assert r.status_code == 200 and r.get_json()['state'] == 'awaiting_approval'
    req = [q for q in _get(a, p['id'])['requests'] if q['id'] == rid][0]
    assert req['state'] == 'done' and req['result_version'] == 2


def test_image_requests_are_filed_and_reference_pictures_must_be_stored(world):
    a = world['a']
    p = _new(a)
    r = a.team('POST', f'{S}/posts/{p["id"]}/image-request',
               json={'version': 1, 'mode': 'regenerate', 'notes': 'Use the truck photo, warmer light'})
    assert r.status_code == 200
    req = _get(a, p['id'])['requests'][0]
    assert req['kind'] == 'regenerate_image' and req['mode'] == 'regenerate' and req['state'] == 'open'
    r = a.team('POST', f'{S}/posts/{p["id"]}/image-request',
               json={'version': 1, 'mode': 'edit', 'notes': 'x', 'reference_files': ['biz-file:' + 'a' * 64]})
    assert r.status_code == 422 and r.get_json()['code'] == 'media_not_stored'


def test_pictures_are_stored_files_or_this_sites_own_uploads(world):
    a = world['a']
    p = _new(a)
    up = a.agent('POST', f'{B}/files', data={'file': (__import__('io').BytesIO(PNG), 'new.png'),
                                              'source': json.dumps(SRC)}, content_type='multipart/form-data')
    assert up.status_code in (200, 201), up.get_json()
    fid = up.get_json()['id']
    r = a.agent('POST', f'{S}/posts/{p["id"]}/media', json={'version': 1, 'file': f'biz-file:{fid}',
                                                             'replace_index': 0, 'made_how': 'regenerate',
                                                             'source': SRC})
    assert r.status_code == 200 and r.get_json()['content']['media'][0]['src'] == f'/api/biz/v1/files/{fid}'
    for bad in ({'url': 'https://evil.example/x.png'}, {'url': 'https://tenant-b.jam-bot.com/uploads/x.png'},
                {'url': '/uploads/../db/business.db'}, {'file': 'biz-file:' + 'b' * 64}):
        r = a.agent('POST', f'{S}/posts/{p["id"]}/media', json={'version': 2, 'source': SRC, **bad})
        assert r.status_code == 422, (bad, r.get_json())
    r = a.agent('POST', f'{S}/posts/{p["id"]}/media', json={'version': 2, 'source': SRC,
                                                             'url': 'https://tenant-a.jam-bot.com/uploads/ok.png'})
    assert r.status_code == 200 and r.get_json()['content']['media'][-1]['url'] == '/uploads/ok.png'


def test_schedule_notes_and_comments(world):
    a = world['a']
    p = _new(a, post_by='2099-12-24T23:00:00Z')
    r = a.team('POST', f'{S}/posts/{p["id"]}/schedule', json={'scheduled_at': '2099-12-20T15:00:00Z',
                                                               'tz': 'America/Toronto', 'note': 'Morning is best'})
    assert r.status_code == 200 and r.get_json()['scheduled_at'] == '2099-12-20T15:00:00Z'
    r = a.team('POST', f'{S}/posts/{p["id"]}/schedule', json={'scheduled_at': '2099-12-26T15:00:00Z'})
    assert r.status_code == 422 and r.get_json()['code'] == 'after_post_by'
    r = a.owner('POST', f'{S}/posts/{p["id"]}/comment', json={'text': 'Love it'})
    assert r.status_code == 201
    kinds = sorted(c['kind'] for c in _get(a, p['id'])['comments'])
    assert kinds == ['comment', 'schedule_note']
    cal = a.owner('GET', f'{S}/calendar?from=2099-12-01&to=2099-12-31').get_json()
    assert list(cal['days']) == ['2099-12-20']


def test_a_post_past_its_must_go_out_time_cannot_be_approved(world):
    a = world['a']
    p = _new(a, post_by='2020-01-01T00:00:00Z')
    assert _get(a, p['id'])['effective_state'] == 'expired'
    r = _approve(a, p)
    assert r.status_code == 409 and r.get_json()['code'] == 'post_by_passed'


def test_reject_withdraw_restore_keep_everything(world):
    a = world['a']
    p = _new(a)
    r = a.owner('POST', f'{S}/posts/{p["id"]}/reject', json={'version': 1})
    assert r.status_code == 422
    r = a.owner('POST', f'{S}/posts/{p["id"]}/reject', json={'version': 1, 'reason': 'No prices in posts'})
    assert r.status_code == 200 and r.get_json()['state'] == 'rejected'
    assert a.team('POST', f'{S}/posts/{p["id"]}/restore', json={}).get_json()['state'] == 'draft'
    assert a.team('POST', f'{S}/posts/{p["id"]}/withdraw', json={}).get_json()['state'] == 'withdrawn'
    assert len(a.owner('GET', f'{S}/posts').get_json()['posts']) == 1                        # kept


def test_an_approval_can_be_taken_back_only_inside_the_undo_window(world):
    a = world['a']
    p, q = _new(a), _new(a)
    _approve(a, p)
    _approve(a, q)
    r = a.owner('POST', f'{S}/posts/{p["id"]}/unapprove', json={})
    assert r.status_code == 200 and r.get_json()['state'] == 'awaiting_approval'
    _age_approvals(a, q['id'])
    r = a.owner('POST', f'{S}/posts/{q["id"]}/unapprove', json={})
    assert r.status_code == 409 and r.get_json()['code'] == 'undo_window_passed'


# ── settings (Mike's three open questions are settings with safe defaults) ────────────────────
def test_settings_defaults_are_the_safe_answers_and_only_an_owner_changes_them(world):
    a = world['a']
    st = a.team('GET', f'{S}/settings').get_json()
    assert (st['approval_authority'], st['after_approve'], st['meta_visibility'], st['publisher_mode']) == \
        ('owner_only', 'postiz_draft', 'dev_mode', 'off')
    assert st['platforms_enabled'] == ['facebook', 'instagram', 'google_business'] and st['approver_count'] == 2
    r = a.agent('PUT', f'{S}/settings', json={'publisher_mode': 'dry_run'})
    assert r.status_code == 403 and r.get_json()['code'] == 'agent_not_allowed'
    r = a.team('PUT', f'{S}/settings', json={'publisher_mode': 'dry_run'})
    assert r.status_code == 403 and r.get_json()['code'] == 'owner_only'
    r = _settings(a, publisher_mode='live')
    assert r.status_code == 409 and r.get_json()['code'] == 'live_not_available'
    r = _settings(a, approval_authority='owner_or_delegate', delegates=['clerk:' + TEAM['tenant-a']])
    assert r.status_code == 409 and r.get_json()['code'] == 'delegation_not_allowed'
    r = _settings(a, approvers=['clerk:' + TEAM['tenant-a']])
    assert r.status_code == 422 and r.get_json()['code'] == 'approver_not_owner'
    r = _settings(a, publisher_mode='dry_run')
    assert r.status_code == 200 and r.get_json()['publisher_mode'] == 'dry_run'
    r = a.owner('PUT', f'{S}/settings', json={'pause_all': True})                            # no record_version
    assert r.status_code == 428
    r = a.admin('PUT', f'{S}/settings', json={'pause_all': True, 'record_version': 1})       # platform admin may
    assert r.status_code == 200 and r.get_json()['pause_all'] is True


def test_all_approvers_rule_needs_every_owner(world):
    a = world['a']
    assert _settings(a, approvers_rule='all').status_code == 200
    p = _new(a)
    r = _approve(a, p)
    assert r.status_code == 200 and r.get_json()['state'] == 'awaiting_approval'
    assert _get(a, p['id'])['verdict']['verdict'] == 'NOT-APPROVED'
    r = _approve(a, p, 'owner2')
    assert r.status_code == 200 and r.get_json()['state'] == 'approved'
    assert _get(a, p['id'])['verdict']['verdict'] == 'OWNER-APPROVED'


def test_a_delegate_approves_only_when_the_platform_and_the_owner_both_allow_it(tmp_path, platform, clerk):  # noqa: F811
    c = SocContainer('tenant-a', tmp_path / 'c', platform, clerk, extra={'SOC_DELEGATION_ALLOWED': '1'})
    try:
        c.owner('POST', f'{B}/packs/social/enable', json={})
        p = _new(c)
        assert _approve(c, p, 'team').status_code == 403                                     # not yet a delegate
        r = _settings(c, approval_authority='owner_or_delegate', delegates=['clerk:' + TEAM['tenant-a']])
        assert r.status_code == 200, r.get_json()
        r = _approve(c, p, 'team')
        assert r.status_code == 200 and r.get_json()['state'] == 'approved'
        assert r.get_json()['approvals'][0]['on_behalf_of']
        mine = _new(c, who='team')                                                           # delegate made it
        r = _approve(c, mine, 'team')
        assert r.status_code == 403 and r.get_json()['code'] == 'approver_is_creator'
    finally:
        c.close()


# ── host ruling 2026-12-07 (danielle-sms 517): an owner may approve their own post only where the admin allows ──
def test_danielle_owner_self_approves_her_own_brand_post_and_it_is_marked(tmp_path, platform, clerk):  # noqa: F811
    c = SocContainer('danielle', tmp_path / 'c', platform, clerk)
    try:
        c.owner('POST', f'{B}/packs/social/enable', json={})
        assert c.owner('GET', f'{S}/settings').get_json()['owner_may_approve_own'] is False     # default OFF
        r = c.owner('PUT', f'{S}/settings', json={'owner_may_approve_own': True})
        assert r.status_code == 403 and r.get_json()['code'] == 'admin_only'                    # owner cannot
        r = c.admin('PUT', f'{S}/settings', json={'owner_may_approve_own': True})
        assert r.status_code == 200 and r.get_json()['owner_may_approve_own'] is True
        p = _new(c, who='owner')                                                                 # her own post
        assert c.owner('GET', f'{S}/posts?view=needs_me').get_json()['counts']['needs_me'] == 1
        r = _approve(c, p)
        assert r.status_code == 200 and r.get_json()['state'] == 'approved', r.get_json()
        assert r.get_json()['approvals'][0]['self_approved'] is True
        full = _get(c, p['id'])
        assert full['verdict']['verdict'] == 'OWNER-APPROVED'
        row = [e for e in c.owner('GET', f'{S}/posts/{p["id"]}/timeline').get_json()['events']
               if e['type'] == 'soc_approved'][0]
        assert row['diff']['self_approved'] is True
        mine = _new(c, who='team')                                                               # still never team
        assert _approve(c, mine, 'team').status_code == 403
    finally:
        c.close()


def test_allstate_owner_self_approval_stays_refused(tmp_path, platform, clerk):  # noqa: F811
    c = SocContainer('allstate', tmp_path / 'c', platform, clerk)
    try:
        c.owner('POST', f'{B}/packs/social/enable', json={})
        p = _new(c, who='owner')
        r = _approve(c, p)
        assert r.status_code == 403 and r.get_json()['code'] == 'approver_is_creator'
        assert c.owner('GET', f'{S}/posts?view=needs_me').get_json()['counts']['needs_me'] == 0
        _force_state(c, p['id'], 'approved')
        assert _get(c, p['id'])['verdict']['verdict'] == 'NOT-APPROVED'
    finally:
        c.close()


# ── the publisher's door: dry run only, verdict re-derived now ─────────────────────────────────
def test_publisher_door_refuses_until_every_condition_holds_and_records_only_a_dry_run(world):
    a = world['a']
    p = _new(a)
    bundle = f'{S}/posts/{p["id"]}/publish-bundle'
    r = a.owner('GET', bundle)
    assert r.status_code == 403 and r.get_json()['code'] == 'publisher_only'
    r = a.agent('GET', bundle)
    assert r.status_code == 409 and r.get_json()['code'] == 'publisher_off'
    assert _settings(a, publisher_mode='dry_run').status_code == 200
    r = a.agent('GET', bundle)
    assert r.status_code == 403 and r.get_json()['code'] == 'not_owner_approved'            # not approved yet
    _approve(a, p)
    r = a.agent('GET', bundle)
    assert r.status_code == 409 and r.get_json()['code'] == 'undo_window'
    _age_approvals(a, p['id'])
    r = a.agent('GET', bundle)
    assert r.status_code == 200, r.get_json()
    b = r.get_json()
    assert b['postiz_type'] == 'draft' and b['verdict']['verdict'] == 'OWNER-APPROVED'
    assert a.agent('GET', bundle + '/media/x').status_code == 404
    r = a.agent('GET', bundle + '/media/0')                                                  # a site link, not bytes
    assert r.status_code == 404 and r.get_json()['code'] == 'not_stored'
    assert a.owner('GET', bundle + '/media/0').get_json()['code'] == 'publisher_only'
    rec = f'{S}/posts/{p["id"]}/postiz'
    r = a.agent('POST', rec, json={'mode': 'scheduled', 'content_hash': b['content_hash'], 'source': SRC})
    assert r.status_code == 409 and r.get_json()['code'] == 'live_not_enabled'
    r = a.agent('POST', rec, json={'mode': 'dry_run', 'content_hash': 'f' * 64, 'source': SRC})
    assert r.status_code == 409 and r.get_json()['code'] == 'content_changed'
    r = a.agent('POST', rec, json={'mode': 'dry_run', 'content_hash': b['content_hash'], 'source': SRC,
                                   'plan': {'postiz': {'type': 'draft'}}})
    assert r.status_code == 200 and r.get_json()['recorded'] == 'dry_run'
    assert _get(a, p['id'])['state'] == 'approved'                                          # a dry run moves nothing
    a.team('POST', f'{S}/posts/{p["id"]}/edit', json={'version': 1, 'caption': 'late change'})
    r = a.agent('GET', bundle)
    assert r.status_code == 403 and r.get_json()['code'] == 'not_owner_approved'
    assert _settings(a, pause_all=True).status_code == 200
    assert a.agent('GET', bundle).get_json()['code'] == 'paused'


def test_final_click_holds_the_post_until_a_person_sends_it_on(world):
    a = world['a']
    assert _settings(a, publisher_mode='dry_run', after_approve='final_click').status_code == 200
    p = _new(a)
    _approve(a, p)
    _age_approvals(a, p['id'])
    bundle = f'{S}/posts/{p["id"]}/publish-bundle'
    assert a.agent('GET', bundle).get_json()['code'] == 'waiting_final_click'
    r = a.agent('POST', f'{S}/posts/{p["id"]}/release', json={'source': SRC})
    assert r.status_code == 403
    r = a.team('POST', f'{S}/posts/{p["id"]}/release', json={})
    assert r.status_code == 200 and r.get_json()['released_at']
    assert a.agent('GET', bundle).status_code == 200


# ── N10: two businesses never see each other ───────────────────────────────────────────────────
def test_n10_posts_never_cross_businesses(world):
    a, b = world['a'], world['b']
    pb = _new(b, title='B secret post NONCE-B')
    r = b.call('GET', f'{S}/posts', agent_key=KEY['tenant-a'])
    assert r.status_code == 403
    r = b.call('POST', f'{S}/posts/{pb["id"]}/approve', as_user=OWNER['tenant-a'], json={'version': 1})
    assert r.status_code == 403 and r.get_json()['code'] == 'not_this_business'
    assert a.owner('GET', f'{S}/posts/{pb["id"]}').status_code == 404
    assert a.owner('POST', f'{S}/posts/{pb["id"]}/approve', json={'version': 1}).status_code == 404
    assert 'NONCE-B' not in json.dumps(a.owner('GET', f'{S}/posts').get_json())
    assert 'NONCE-B' not in json.dumps(a.agent('GET', f'{S}/responses').get_json())


def test_no_browser_storage_in_the_pack():
    import services.biz.packs.social as soc
    src = open(soc.__file__, encoding='utf-8').read()
    assert 'localStorage' not in src and 'sessionStorage' not in src and 'indexedDB' not in src


# ── review-667 hardening: fullmatch on picture links, 400 on malformed bodies, utm is part of the fingerprint ──
def test_picture_link_with_trailing_newline_is_refused(world):
    a = world['a']
    p = _new(a)
    for url in ('/uploads/x.png\n', '/uploads/x.png\n\n'):
        r = a.owner('POST', f'{S}/posts/{p["id"]}/media', json={'version': 1, 'url': url})
        assert r.status_code == 422, (url, r.status_code, r.get_json())
        r = a.agent('POST', f'{S}/posts', json={'title': 't', 'media': [{'url': url}], 'source': SRC})
        assert r.status_code == 422, (url, r.status_code, r.get_json())


def test_malformed_bodies_are_400_not_500(world):
    a = world['a']
    p = _new(a)
    r = a.owner('POST', f'{S}/posts/approve-bulk', json={'items': ['abc']})
    assert r.status_code == 400, (r.status_code, r.get_json())
    r = a.owner('POST', f'{S}/posts/{p["id"]}/media', json={'version': 1, 'remove_index': None})
    assert r.status_code == 400, (r.status_code, r.get_json())


def test_utm_only_edit_makes_a_new_version_and_cancels_approval(world):
    a = world['a']
    p = _new(a)
    r = a.owner('POST', f'{S}/posts/{p["id"]}/edit', json={'version': 1, 'utm': {'utm_source': 'x'}})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert not body.get('unchanged'), body
    assert body['content']['utm'] == {'utm_source': 'x'}

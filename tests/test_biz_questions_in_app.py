"""Tests for test-dev in-app tap answers, text-not-used status, tap restriction list, and unversioned sync repair.

Synthetic fixtures only — zero client data, zero literal secret-format strings.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from services.biz import questions as _q
from services.biz import sms_transport as _transport
from services.biz import verified_owner as _vo
from services.biz.store import BizStore

B = '/api/biz/v1'
OWNER_PHONE = '+15550107777'
OWNER_UID = 'user_owner_inapp_01'
OTHER_UID = 'user_other_person_02'
ADMIN_UID = 'user_platform_admin_03'
AGENT_KEY = 'agent-key-inapp-pilot-0123456789'


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _write_owner_record(
    path: Path,
    tenant: str = 'test-dev',
    *,
    phones=(OWNER_PHONE,),
    logins=(OWNER_UID,),
    verified_at: str | None = None,
):
    if verified_at is None:
        verified_at = _iso(datetime.now(timezone.utc) - timedelta(days=2))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        'tenant': tenant,
        'owners': [{
            'phones': list(phones),
            'logins': list(logins),
            'method': 'code_by_text',
            'verified_at': verified_at,
            'verified_by': 'operator',
        }],
    }), encoding='utf-8')


@pytest.fixture()
def make_inapp_env(tmp_path, monkeypatch):
    def _factory(
        tenant: str = 'test-dev',
        *,
        enable: bool = True,
        owner_logins=(OWNER_UID,),
        verified_at: str | None = None,
        admin_uids=(),
        in_app_env: str | None = None,
        allow_tenants: str | None = None,
    ):
        db_dir = tmp_path / tenant / 'db'
        db_dir.mkdir(parents=True, exist_ok=True)
        owner_file = tmp_path / tenant / 'owner-ro' / 'owner.json'
        # Intentionally NO sms.jsonl created — text is not used here.
        missing_transport = tmp_path / tenant / 'transport-ro' / 'sms.jsonl'

        monkeypatch.setenv('JAMBOT_TENANT', tenant)
        monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))
        monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
        monkeypatch.delenv('ONBOARDING_FEED_ENABLED', raising=False)
        monkeypatch.delenv('ONBOARDING_FEED_OFF', raising=False)
        if allow_tenants is None:
            monkeypatch.delenv('ONBOARDING_FEED_TENANTS', raising=False)
        else:
            monkeypatch.setenv('ONBOARDING_FEED_TENANTS', allow_tenants)
        if in_app_env is None:
            monkeypatch.delenv('ONBOARDING_FEED_IN_APP_TENANTS', raising=False)
        else:
            monkeypatch.setenv('ONBOARDING_FEED_IN_APP_TENANTS', in_app_env)

        monkeypatch.setattr(_vo, 'PATH', str(owner_file))
        monkeypatch.setattr(_vo, '_on_read_only_mount', lambda fd: True)
        monkeypatch.setattr(_transport, 'PATH', str(missing_transport))
        monkeypatch.setattr(_transport, '_on_read_only_mount', lambda fd: True)

        _write_owner_record(owner_file, tenant=tenant, logins=owner_logins, verified_at=verified_at)
        if enable:
            (db_dir / 'onboarding-feed.on').write_text('enabled\n', encoding='utf-8')

        from flask import Flask, g
        from services import auth as _auth
        from routes.biz import biz_bp

        admin_set = set(admin_uids)
        monkeypatch.setattr(_auth, 'is_platform_admin', lambda uid: uid in admin_set)
        monkeypatch.setattr(_auth, 'get_token_from_request', lambda: None)

        app = Flask(__name__)
        app.config['TESTING'] = True
        app.config['CLERK_AUTH_ENABLED'] = True

        @app.before_request
        def _inject_test_session():
            from flask import request
            uid = request.headers.get('X-Test-Clerk-Uid')
            if uid:
                g.clerk_user_id = uid
            staff = request.headers.get('X-Test-Staff-By')
            if staff:
                g.biz_staff_by = staff
                g.staff_host = True

        app.register_blueprint(biz_bp)
        client = app.test_client()

        def call_clerk(uid: str, method: str, path: str, payload=None, headers=None):
            h = {'X-Test-Clerk-Uid': uid}
            if headers:
                h.update(headers)
            return client.open(B + path, method=method, json=payload, headers=h)

        def call_agent(method: str, path: str, payload=None, headers=None):
            h = {'X-Agent-Key': AGENT_KEY}
            if headers:
                h.update(headers)
            return client.open(B + path, method=method, json=payload, headers=h)

        def call_staff(method: str, path: str, payload=None, headers=None):
            h = {'X-Test-Staff-By': 'staff:ops'}
            if headers:
                h.update(headers)
            return client.open(B + path, method=method, json=payload, headers=h)

        return {
            'clerk': call_clerk,
            'agent': call_agent,
            'staff': call_staff,
            'db_dir': db_dir,
            'owner_file': owner_file,
            'tenant': tenant,
        }

    return _factory


def test_in_app_default_status_line_and_restricted_questions_excluded(make_inapp_env, monkeypatch):
    # Default-OFF still blocks /tap even for verified owner
    off = make_inapp_env('test-dev', enable=False)
    assert off['clerk'](OWNER_UID, 'GET', '/questions/next').status_code == 503
    assert off['clerk'](
        OWNER_UID, 'POST', '/questions/booking.calendar/tap',
        {'choice': 'google'}, headers={'If-Match': 'none'},
    ).status_code == 503

    # Default enabled test-dev says plainly "text is not used here" (status line, not a fault)
    env = make_inapp_env('test-dev', enable=True)
    r_next = env['clerk'](OWNER_UID, 'GET', '/questions/next?n=20')
    assert r_next.status_code == 200
    body = r_next.get_json()
    assert body['in_app_only'] is True
    assert body['text_only_pilot'] is False
    assert body['text_status'] == 'text is not used here'
    assert body['channel'] == 'app'
    qids = [q['qid'] for q in body['questions']]
    # Outbound-messaging questions must stay OUT of the in-app list
    assert 'alerts.lead_notify_targets' not in qids
    assert 'company.public_email' not in qids
    assert 'company.legal_name' not in qids
    assert 'booking.calendar' in qids
    assert 'company.name' in qids

    r_facts = env['clerk'](OWNER_UID, 'GET', '/questions/facts')
    assert r_facts.status_code == 200
    fbody = r_facts.get_json()
    assert fbody['text_status'] == 'text is not used here'
    assert 'alerts.lead_notify_targets' not in fbody['statuses']
    assert 'company.legal_name' not in fbody['statuses']

    # Non-in-app pilot tenant stays strictly 403 text_only_pilot
    sms_env = make_inapp_env('pilot-sms', enable=True, in_app_env='test-dev', allow_tenants='test-dev,pilot-sms')
    r_sms = sms_env['clerk'](
        OWNER_UID, 'POST', '/questions/booking.calendar/tap',
        {'choice': 'google'}, headers={'If-Match': 'none'},
    )
    assert r_sms.status_code == 403 and r_sms.get_json()['code'] == 'text_only_pilot'


def test_in_app_tap_auth_gates_clerk_verified_owner_only(make_inapp_env):
    env = make_inapp_env('test-dev', enable=True, owner_logins=(OWNER_UID,), admin_uids=(ADMIN_UID, OWNER_UID))

    # 1. Agent session is NEVER allowed to tap
    r_ag = env['agent']('POST', '/questions/booking.calendar/tap', {'choice': 'google'}, headers={'If-Match': 'none'})
    assert r_ag.status_code == 403 and r_ag.get_json()['code'] == 'owner_login_required'

    # 2. Staff session is refused at the route layer AND directly in tap_answer
    r_st = env['staff']('POST', '/questions/booking.calendar/tap', {'choice': 'google'}, headers={'If-Match': 'none'})
    assert r_st.status_code == 403
    store = BizStore(env['db_dir'], tenant='test-dev')
    with pytest.raises(_q.QuestionError) as exc_st:
        _q.tap_answer(store, 'booking.calendar', {'choice': 'google'}, if_match='none',
                      by=f'clerk:{OWNER_UID}', session='staff', agent=False)
    assert exc_st.value.status == 403 and exc_st.value.code == 'owner_login_required'

    # 3. Other Clerk user (not in owner.json) is refused
    r_oth = env['clerk'](OTHER_UID, 'POST', '/questions/booking.calendar/tap', {'choice': 'google'}, headers={'If-Match': 'none'})
    assert r_oth.status_code == 403 and r_oth.get_json()['code'] == 'owner_not_verified'

    # 4. Platform admin who is NOT in this tenant's owner.json is refused with admin_read_only
    r_adm = env['clerk'](ADMIN_UID, 'POST', '/questions/booking.calendar/tap', {'choice': 'google'}, headers={'If-Match': 'none'})
    assert r_adm.status_code == 403 and r_adm.get_json()['code'] == 'admin_read_only'

    # 5. Verified owner who is also platform admin on their own test-dev tenant CAN tap and undo
    r_ok = env['clerk'](OWNER_UID, 'POST', '/questions/booking.calendar/tap', {'choice': 'google'}, headers={'If-Match': 'none'})
    assert r_ok.status_code == 201, r_ok.get_json()
    fact_id = r_ok.get_json()['fact']['id']
    r_undo = env['clerk'](OWNER_UID, 'POST', '/questions/booking.calendar/retract', {'reason': 'mistap'}, headers={'If-Match': fact_id})
    assert r_undo.status_code == 201, r_undo.get_json()

    # 6. Expired owner proof (> 365 days) returns 409 proof_expired (never silent no)
    old_at = _iso(datetime.now(timezone.utc) - timedelta(days=400))
    _write_owner_record(env['owner_file'], tenant='test-dev', logins=(OWNER_UID,), verified_at=old_at)
    r_exp = env['clerk'](OWNER_UID, 'POST', '/questions/booking.calendar/tap', {'choice': 'google'}, headers={'If-Match': 'none'})
    assert r_exp.status_code == 409 and r_exp.get_json()['code'] == 'proof_expired'


def test_in_app_tap_forbids_money_logins_legal_names_and_messaging(make_inapp_env):
    env = make_inapp_env('test-dev', enable=True)

    forbidden = [
        ('company.legal_name', {'value': 'Acme Holdings LLC'}),
        ('alerts.lead_notify_targets', {'value': '+15550109999'}),
        ('alerts.lead_notify_email', {'value': 'leads@example.com'}),
        ('company.public_email', {'value': 'info@example.com'}),
        ('pricing.ranges', {'value': '$500-$1000'}),
        ('offer.financing', {'value': 'Yes via lender'}),
        ('analytics.access', {'choice': 'done'}),
        ('comms.window_and_frequency', {'value': '9-5'}),
        ('reviews.ask_workflow', {'value': 'assistant'}),
    ]
    for qid, payload in forbidden:
        r = env['clerk'](OWNER_UID, 'POST', f'/questions/{qid}/tap', payload, headers={'If-Match': 'none'})
        assert r.status_code == 403, f'{qid} should be 403, got {r.status_code}: {r.get_json()}'
        assert r.get_json()['code'] == 'tap_not_allowed'

    # Even after answering company.name, its followup company.legal_name stays OUT of /questions/next
    r_name = env['clerk'](
        OWNER_UID, 'POST', '/questions/company.name/tap',
        {'value': 'North Star Roofing'}, headers={'If-Match': 'none'},
    )
    assert r_name.status_code == 201, r_name.get_json()
    next_qids = [q['qid'] for q in env['clerk'](OWNER_UID, 'GET', '/questions/next?n=20').get_json()['questions']]
    assert 'company.legal_name' not in next_qids


def test_in_app_tap_happy_path_shown_back_undo_if_match_and_secrets(make_inapp_env):
    env = make_inapp_env('test-dev', enable=True)

    # Missing If-Match -> 409
    r_no_im = env['clerk'](OWNER_UID, 'POST', '/questions/booking.calendar/tap', {'choice': 'google'})
    assert r_no_im.status_code == 409 and r_no_im.get_json()['code'] == 'if_match_conflict'

    # Invalid choice -> 422
    r_bad_ch = env['clerk'](
        OWNER_UID, 'POST', '/questions/booking.calendar/tap',
        {'choice': 'carrier_pigeon'}, headers={'If-Match': 'none'},
    )
    assert r_bad_ch.status_code == 422 and r_bad_ch.get_json()['code'] == 'invalid_choice'

    # Secret refused -> 422 (runtime-built probe, no literal key string)
    probe = 'sk' + '-ant-' + ('a' * 32)
    r_sec = env['clerk'](
        OWNER_UID, 'POST', '/questions/company.name/tap',
        {'value': f'Acme {probe}'}, headers={'If-Match': 'none'},
    )
    assert r_sec.status_code == 422 and r_sec.get_json()['code'] == 'secret_refused'

    # Valid choice tap -> 201, proof="tap", shown_back + undo descriptor
    r1 = env['clerk'](
        OWNER_UID, 'POST', '/questions/booking.calendar/tap',
        {'choice': 'google', 'tap_id': 'tap-cal-001'}, headers={'If-Match': 'none'},
    )
    assert r1.status_code == 201, r1.get_json()
    d1 = r1.get_json()
    assert d1['fact']['proof'] == 'tap'
    assert d1['fact']['channel'] == 'web'
    assert d1['fact']['value'] == 'google'
    assert d1['fact']['by_owner'] is True
    assert 'google' in d1['shown_back'].lower()
    assert d1['undo'] == {
        'method': 'POST',
        'path': '/api/biz/v1/questions/booking.calendar/retract',
        'if_match': d1['fact']['id'],
    }
    assert d1['text_status'] == 'text is not used here'
    assert (env['db_dir'] / 'owner-facts-block.md').is_file()

    # Stale If-Match ('none') now fails with 409
    r_stale = env['clerk'](
        OWNER_UID, 'POST', '/questions/booking.calendar/tap',
        {'choice': 'outlook'}, headers={'If-Match': 'none'},
    )
    assert r_stale.status_code == 409 and r_stale.get_json()['code'] == 'if_match_conflict'

    # Immediate undo via the returned undo descriptor restores open state
    undo = d1['undo']
    r_undo = env['clerk'](OWNER_UID, 'POST', '/questions/booking.calendar/retract', {'reason': 'wrong tap'},
                          headers={'If-Match': undo['if_match']})
    assert r_undo.status_code == 201
    assert r_undo.get_json()['restore'] is None
    assert r_undo.get_json()['current_fact_id'] == 'none'


def test_unversioned_sync_failure_does_not_mark_newest_commit_failed(make_inapp_env, monkeypatch):
    """gpt follow-up (questions.py 900-907 & 1048): a sync without a known version that fails must NOT
    mark the newest committed version as publish_failed or write .owner-facts-block.pending."""
    env = make_inapp_env('test-dev', enable=True)

    # First commit a valid tap so owner_facts_last_commit has a real published commit (db_version=1, publish_failed=0)
    r1 = env['clerk'](
        OWNER_UID, 'POST', '/questions/booking.calendar/tap',
        {'choice': 'google'}, headers={'If-Match': 'none'},
    )
    assert r1.status_code == 201
    store = BizStore(env['db_dir'], tenant='test-dev')
    pending_file = env['db_dir'] / '.owner-facts-block.pending'
    assert not pending_file.exists()

    # Simulate an unversioned sync (commit_ver=0) failing BEFORE reading snap_db (at catalog_load)
    monkeypatch.setattr(_q, 'load_catalog', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('boom')))
    _q._LAST_PUBLISH_FAIL_VER.pop(str(store.path), None)
    path, pending, reason = _q._sync_owner_facts_block(store)
    assert path is None and pending is True and 'catalog_load' in reason

    # Newest commit MUST NOT be marked publish_failed and NO pending marker file written
    assert str(store.path) not in _q._LAST_PUBLISH_FAIL_VER
    assert not pending_file.exists()
    con = sqlite3.connect(str(store.path))
    row = con.execute("SELECT db_version, publish_failed FROM owner_facts_last_commit WHERE tenant='test-dev'").fetchone()
    con.close()
    assert row is not None and row[0] >= 1 and row[1] == 0


def test_calendar_link_refused_for_tap_and_admin_retract_checks_proof_age(make_inapp_env):
    """Access link `booking.calendar_link` must require read-back (refused for in-app tap),
    and admin `/retract` bypass must enforce the 365-day owner login proof age limit."""
    env = make_inapp_env('test-dev', enable=True, admin_uids=(OWNER_UID,))

    # 1. booking.calendar_link must be structurally refused for in-app tap (403 tap_not_allowed)
    #    and omitted from channel=app next_questions.
    r_next = env['clerk'](OWNER_UID, 'GET', '/questions/next?n=20&channel=app')
    assert r_next.status_code == 200
    assert 'booking.calendar_link' not in [q['qid'] for q in r_next.get_json()['questions']]

    r_cal = env['clerk'](
        OWNER_UID, 'POST', '/questions/booking.calendar_link/tap',
        {'value': 'https://calendar.example.com/owner'}, headers={'If-Match': 'none'},
    )
    assert r_cal.status_code == 403 and r_cal.get_json()['code'] == 'tap_not_allowed'

    # 2. Admin session carrying a verified-owner login with EXPIRED (>365d) proof must NOT be allowed to retract!
    r_ok = env['clerk'](
        OWNER_UID, 'POST', '/questions/booking.calendar/tap',
        {'choice': 'google'}, headers={'If-Match': 'none'},
    )
    assert r_ok.status_code == 201
    fid = r_ok.get_json()['fact']['id']

    # Age the owner proof past 365 days
    owner_file = env['owner_file']
    doc = json.loads(owner_file.read_text(encoding='utf-8'))
    doc['owners'][0]['verified_at'] = '2024-01-01T00:00:00Z'
    owner_file.write_text(json.dumps(doc), encoding='utf-8')

    r_exp = env['clerk'](
        OWNER_UID, 'POST', '/questions/booking.calendar/retract',
        {'reason': 'expired admin retract'}, headers={'If-Match': fid},
    )
    assert r_exp.status_code == 409 and r_exp.get_json()['code'] == 'proof_expired'

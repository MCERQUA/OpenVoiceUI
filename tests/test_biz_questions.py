"""Onboarding Questions Feed backend tests (pledge b8e86763, host 2026-12-30-096).

Synthetic fixtures only — zero client data, zero literal secret-format strings (all probes built at runtime).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from services.biz import feed as _feed
from services.biz import questions as _q
from services.biz import verified_owner as _vo

B = '/api/biz/v1'
OWNER_PHONE = '+15550107777'
OTHER_PHONE = '+15550108888'
AGENT_KEY = 'agent-key-questions-pilot-0123456789'


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _write_owner_record(path: Path, tenant: str = 'test-dev', phones=(OWNER_PHONE,), verified_at: str | None = None):
    if verified_at is None:
        verified_at = _iso(datetime.now(timezone.utc) - timedelta(days=2))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        'tenant': tenant,
        'owners': [{
            'phones': list(phones),
            'logins': ['user_owner_pilot'],
            'method': 'code_by_text',
            'verified_at': verified_at,
            'verified_by': 'operator',
        }],
    }), encoding='utf-8')


@pytest.fixture()
def make_client(tmp_path, monkeypatch):
    def _factory(tenant: str = 'test-dev', *, enable: bool = False, write_owner: bool = True,
                 verified_at: str | None = None):
        db_dir = tmp_path / tenant / 'db'
        db_dir.mkdir(parents=True, exist_ok=True)
        owner_file = tmp_path / tenant / 'owner-ro' / 'owner.json'

        monkeypatch.setenv('JAMBOT_TENANT', tenant)
        monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))
        monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
        monkeypatch.delenv('ONBOARDING_FEED_ENABLED', raising=False)
        monkeypatch.delenv('ONBOARDING_FEED_OFF', raising=False)
        monkeypatch.delenv('ONBOARDING_FEED_TENANTS', raising=False)

        monkeypatch.setattr(_vo, 'PATH', str(owner_file))
        monkeypatch.setattr(_vo, '_on_read_only_mount', lambda fd: True)
        if write_owner:
            _write_owner_record(owner_file, tenant=tenant, verified_at=verified_at)
        if enable:
            (db_dir / 'onboarding-feed.on').write_text('enabled\n', encoding='utf-8')

        from flask import Flask
        from routes.biz import biz_bp
        app = Flask(__name__)
        app.config['TESTING'] = True
        app.register_blueprint(biz_bp)
        client = app.test_client()

        def call(method, path, payload=None, headers=None):
            h = {'X-Agent-Key': AGENT_KEY}
            if headers:
                h.update(headers)
            return client.open(B + path, method=method, json=payload, headers=h)

        return {'call': call, 'db_dir': db_dir, 'owner_file': owner_file, 'tenant': tenant}

    return _factory


# ── 1. Default-OFF, .off override, test-dev allowlist, route_owned ─────────────────────────────
def test_default_off_kill_switch_and_pilot_allowlist(make_client, monkeypatch):
    # Default-OFF on test-dev -> 503
    c = make_client('test-dev', enable=False)
    r = c['call']('GET', '/questions/next')
    assert r.status_code == 503 and r.get_json()['code'] == 'feed_off'
    r2 = c['call']('POST', '/questions/company.name/ask', {'channel': 'sms', 'to': OWNER_PHONE})
    assert r2.status_code == 503 and r2.get_json()['code'] == 'feed_off'

    # Non-pilot tenant refused even with .on file
    other = make_client('other-client', enable=True)
    r3 = other['call']('GET', '/questions/next')
    assert r3.status_code == 503 and r3.get_json()['code'] == 'feed_off'

    # Enabled on test-dev -> 200 and includes the 10 pilot questions
    live = make_client('test-dev', enable=True)
    r4 = live['call']('GET', '/questions/next?n=20')
    assert r4.status_code == 200
    body = r4.get_json()
    assert body['text_only_pilot'] is True
    assert len(body['questions']) == 10

    # .off file beats .on -> 503
    (live['db_dir'] / 'onboarding-feed.off').write_text('stop\n', encoding='utf-8')
    r5 = live['call']('GET', '/questions/next')
    assert r5.status_code == 503 and r5.get_json()['code'] == 'feed_off'

    # env ONBOARDING_FEED_OFF=1 beats everything
    (live['db_dir'] / 'onboarding-feed.off').rename(live['db_dir'] / 'onboarding-feed.off.old')
    monkeypatch.setenv('ONBOARDING_FEED_OFF', '1')
    r6 = live['call']('GET', '/questions/next')
    assert r6.status_code == 503 and r6.get_json()['code'] == 'feed_off'


def test_owner_fact_is_route_owned_on_generic_records(make_client):
    c = make_client('test-dev', enable=True)
    r = c['call']('POST', '/owner_fact', {
        'data': {'qid': 'company.name', 'status': 'answered', 'value': 'Fake Co'},
        'source': {'channel': 'sms', 'ref': 'x', 'confidence': 0.95, 'words': 'fake'},
    })
    assert r.status_code == 409 and r.get_json().get('route') == '/api/biz/v1/questions/answer'


# ── 2. Text-only pilot guard (host mail 002 & 096) ─────────────────────────────────────────────
def test_text_only_pilot_refuses_jamdash_taps(make_client):
    c = make_client('test-dev', enable=True)
    r = c['call']('POST', '/questions/company.name/tap', {'choice': 'right'})
    assert r.status_code == 403 and r.get_json()['code'] == 'text_only_pilot'
    r2 = c['call']('POST', '/questions/company.name/ask', {'channel': 'jamdash', 'to': OWNER_PHONE})
    assert r2.status_code == 403 and r2.get_json()['code'] == 'text_only_pilot'


# ── 3. Verified owner proof: 365-day expiry & verified_at pre-date refusal ─────────────────────
def test_verified_owner_365d_expiry_and_predate_refusal(make_client):
    # Expired proof (>365 days) -> 409 proof_expired (never silent no)
    old_ver = _iso(datetime.now(timezone.utc) - timedelta(days=400))
    c_exp = make_client('test-dev', enable=True, verified_at=old_ver)
    r_exp = c_exp['call']('POST', '/questions/company.public_email/ask', {'channel': 'sms', 'to': OWNER_PHONE})
    assert r_exp.status_code == 409
    assert r_exp.get_json()['code'] == 'proof_expired'
    assert 'ask for owner proof again' in r_exp.get_json()['error'].lower()

    # Pre-verified_at inbound yes -> 409 predates_verification
    ver_at = _iso(datetime.now(timezone.utc) - timedelta(minutes=10))
    c = make_client('test-dev', enable=True, verified_at=ver_at)
    assert c['call']('POST', '/questions/company.public_email/ask', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 201
    m1 = c['call']('POST', '/questions/inbound', {
        'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'hello@example.com',
        'at': _iso(datetime.now(timezone.utc) - timedelta(minutes=5)),
    })
    assert m1.status_code == 201
    assert c['call']('POST', '/questions/answer', {'message_id': m1.get_json()['message_id']},
                     headers={'If-Match': 'none'}).status_code == 201
    assert c['call']('POST', '/questions/company.public_email/readback',
                     {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 201
    # Plant a yes whose timestamp is BEFORE verified_at
    m_pre = c['call']('POST', '/questions/inbound', {
        'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'Yes',
        'at': _iso(datetime.now(timezone.utc) - timedelta(hours=2)),
    })
    assert m_pre.status_code == 201
    r_pre = c['call']('POST', '/questions/answer', {'message_id': m_pre.get_json()['message_id']},
                      headers={'If-Match': 'none'})
    assert r_pre.status_code == 409 and r_pre.get_json()['code'] == 'predates_verification'


# ── 4. Full read-back flow, Rule 4 wording, If-Match, thanks idle, owner-facts-block.md ────────
def test_readback_answer_if_match_thanks_idle_and_block(make_client):
    c = make_client('test-dev', enable=True)
    call = c['call']

    # Ask -> free text reply -> confirm (NOT answered)
    assert call('POST', '/questions/company.public_email/ask', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 201
    m1 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'hello@example.com'})
    assert m1.status_code == 201
    a1 = call('POST', '/questions/answer', {'message_id': m1.get_json()['message_id']}, headers={'If-Match': 'none'})
    assert a1.status_code == 201
    assert a1.get_json()['fact']['status'] == 'confirm'
    assert a1.get_json()['fact']['value'] == 'hello@example.com'

    # Host Rule 4: next asks "We have X. Is that right?" when a value is held
    nxt = call('GET', '/questions/next?n=20').get_json()['questions']
    email_q = next(q for q in nxt if q['qid'] == 'company.public_email')
    assert email_q['ask'] == 'We have hello@example.com. Is that right?'

    # Wrong If-Match refused -> 409
    rb = call('POST', '/questions/company.public_email/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    assert rb.status_code == 201
    assert rb.get_json()['text'] == 'I have your public email as hello@example.com, right?'

    m2 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'Yes'})
    assert m2.status_code == 201
    bad_match = call('POST', '/questions/answer', {'message_id': m2.get_json()['message_id']},
                     headers={'If-Match': 'wrong-id'})
    assert bad_match.status_code == 409 and bad_match.get_json()['code'] == 'if_match_conflict'

    # Clear yes -> answered + owner-facts-block.md written
    a2 = call('POST', '/questions/answer', {'message_id': m2.get_json()['message_id']}, headers={'If-Match': 'none'})
    assert a2.status_code == 201
    fact = a2.get_json()['fact']
    assert fact['status'] == 'answered' and fact['proof'] == 'readback' and fact['value'] == 'hello@example.com'

    block = (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')
    assert '## OWNER FACTS' in block
    assert '`company.public_email`: hello@example.com' in block

    # Thanks directly after yes -> 200 idle, stores nothing, answer still stands
    m3 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'ok thanks!'})
    assert m3.status_code == 201
    a3 = call('POST', '/questions/answer', {'message_id': m3.get_json()['message_id']},
              headers={'If-Match': fact['id']})
    assert a3.status_code == 200 and a3.get_json()['status'] == 'idle'
    facts_now = call('GET', '/questions/facts').get_json()
    assert facts_now['statuses']['company.public_email'] == 'answered'

    # Later correction words after yes -> confirm (reopens question!)
    m4 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'actually use sales@example.com'})
    assert m4.status_code == 201
    a4 = call('POST', '/questions/answer', {'message_id': m4.get_json()['message_id']},
              headers={'If-Match': fact['id']})
    assert a4.status_code == 201 and a4.get_json()['fact']['status'] == 'confirm'
    assert call('GET', '/questions/facts').get_json()['statuses']['company.public_email'] == 'confirm'


# ── 5. Two-step exact confirmation (needs_exact) ───────────────────────────────────────────────
def test_compound_value_requires_word_for_word_second_yes(make_client):
    c = make_client('test-dev', enable=True)
    call = c['call']
    assert call('POST', '/questions/company.name/ask', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 201
    m1 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'Acme Co and we close at 5'})
    assert call('POST', '/questions/answer', {'message_id': m1.get_json()['message_id']}, headers={'If-Match': 'none'}).status_code == 201

    rb1 = call('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    assert rb1.status_code == 201 and rb1.get_json()['exact'] is False
    m2 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'Yes'})
    a2 = call('POST', '/questions/answer', {'message_id': m2.get_json()['message_id']}, headers={'If-Match': 'none'})
    assert a2.status_code == 201 and a2.get_json()['fact']['status'] == 'confirm' and a2.get_json()['fact']['agreed'] is True

    rb2 = call('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    assert rb2.status_code == 201 and rb2.get_json()['exact'] is True
    assert rb2.get_json()['text'].startswith('Word for word, is ')
    m3 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'Yes'})
    a3 = call('POST', '/questions/answer', {'message_id': m3.get_json()['message_id']}, headers={'If-Match': 'none'})
    assert a3.status_code == 201 and a3.get_json()['fact']['status'] == 'answered'


# ── 6. Secret refusal BEFORE storage (runtime-built probes, Rule 10) ───────────────────────────
def test_secret_refused_before_storage(make_client):
    c = make_client('test-dev', enable=True)
    call = c['call']
    key_probe = 'sk' + '-ant-' + ('A' * 34)
    pw_probe = 'my email password is ' + 'Hun' + 'ter2xyz99'
    for bad_text in (key_probe, pw_probe):
        r = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': bad_text})
        assert r.status_code == 422 and r.get_json()['code'] == 'secret_refused'
    # Verify nothing landed in SQLite activity table
    con = sqlite3.connect(str(c['db_dir'] / 'business.db'))
    n = con.execute("SELECT COUNT(*) FROM activity WHERE type = 'question_inbound'").fetchone()[0]
    con.close()
    assert n == 0


# ── 7. Undo / retract works WHILE FEED IS OFF and walks back 3 -> 2 -> 1 -> none ───────────────
def test_retract_works_while_off_and_walks_back_chain(make_client):
    c = make_client('test-dev', enable=True)
    call = c['call']
    ids = []
    cur_match = 'none'
    for val in ('one@example.com', 'two@example.com', 'three@example.com'):
        assert call('POST', '/questions/company.public_email/ask', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 201
        m_in = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': val})
        assert call('POST', '/questions/answer', {'message_id': m_in.get_json()['message_id']},
                    headers={'If-Match': cur_match}).status_code == 201
        assert call('POST', '/questions/company.public_email/readback',
                    {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 201
        m_yes = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'Yes'})
        a = call('POST', '/questions/answer', {'message_id': m_yes.get_json()['message_id']},
                 headers={'If-Match': 'none'})
        assert a.status_code == 201 and a.get_json()['fact']['status'] == 'answered'
        cur_match = a.get_json()['fact']['id']
        ids.append(cur_match)

    # Turn the feed OFF — next returns 503, but retract MUST still work (design §7)!
    (c['db_dir'] / 'onboarding-feed.off').write_text('stopped\n', encoding='utf-8')
    assert call('GET', '/questions/next').status_code == 503

    r1 = call('POST', '/questions/company.public_email/retract', {'reason': 'undo 3'}, headers={'If-Match': ids[2]})
    assert r1.status_code == 201 and r1.get_json()['restore'] == 'two@example.com'
    r2 = call('POST', '/questions/company.public_email/retract', {'reason': 'undo 2'}, headers={'If-Match': ids[1]})
    assert r2.status_code == 201 and r2.get_json()['restore'] == 'one@example.com'
    r3 = call('POST', '/questions/company.public_email/retract', {'reason': 'undo 1'}, headers={'If-Match': ids[0]})
    assert r3.status_code == 201 and r3.get_json()['restore'] is None


# ── 8. Catalog rules: "none" email, "something else" calendar, booking=0 not-applicable ────────
def test_catalog_rules_none_calendar_and_booking_gate(make_client):
    c = make_client('test-dev', enable=True)
    call = c['call']

    # Rule 3: booking=0 -> booking.* marked not-applicable and excluded from next
    nxt_no_book = call('GET', '/questions/next?n=20&booking=0').get_json()['questions']
    assert all(not q['qid'].startswith('booking.') for q in nxt_no_book)
    facts_no_book = call('GET', '/questions/facts?booking=0').get_json()
    assert facts_no_book['statuses']['booking.calendar'] == 'not-applicable'
    assert facts_no_book['statuses']['booking.consult_availability'] == 'not-applicable'

    # Rule 1: "none" on company.public_email is a real answer, stored and never asked again
    assert call('POST', '/questions/company.public_email/ask', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 201
    m1 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'none'})
    assert call('POST', '/questions/answer', {'message_id': m1.get_json()['message_id']}, headers={'If-Match': 'none'}).status_code == 201
    rb1 = call('POST', '/questions/company.public_email/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    assert rb1.status_code == 201 and rb1.get_json()['value'] == 'none'
    m2 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'Yes'})
    a2 = call('POST', '/questions/answer', {'message_id': m2.get_json()['message_id']}, headers={'If-Match': 'none'})
    assert a2.status_code == 201 and a2.get_json()['fact']['status'] == 'answered' and a2.get_json()['fact']['value'] == 'none'
    nxt_after = call('GET', '/questions/next?n=20').get_json()['questions']
    assert all(q['qid'] != 'company.public_email' for q in nxt_after)

    # Rule 2: "something else" on booking.calendar is a real answer
    assert call('POST', '/questions/booking.calendar/ask', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 201
    mc1 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'something else'})
    assert call('POST', '/questions/answer', {'message_id': mc1.get_json()['message_id']}, headers={'If-Match': 'none'}).status_code == 201
    rbc = call('POST', '/questions/booking.calendar/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    assert rbc.status_code == 201
    mc2 = call('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'Yes'})
    ac2 = call('POST', '/questions/answer', {'message_id': mc2.get_json()['message_id']}, headers={'If-Match': 'none'})
    assert ac2.status_code == 201 and ac2.get_json()['fact']['status'] == 'answered'


# ── 9. Feed integration: questions_source off vs on, course suppression ────────────────────────
def test_feed_questions_source_and_course_suppression(make_client):
    from services.biz.store import BizStore
    c_off = make_client('test-dev', enable=False)
    st_off = BizStore(c_off['db_dir'], c_off['tenant'])
    src_off = _feed.questions_source(st_off, datetime.now(timezone.utc))
    assert src_off['status'] == 'empty' and src_off['cards'] == []
    assert _q.covered_course_items(st_off) == set()

    c_on = make_client('test-dev', enable=True)
    st_on = BizStore(c_on['db_dir'], c_on['tenant'])
    src_on = _feed.questions_source(st_on, datetime.now(timezone.utc))
    assert src_on['status'] == 'live' and len(src_on['cards']) == 10
    assert all(card['kind'] == 'question' and card['needs_you'] is True and card['_approvable'] is False
               for card in src_on['cards'])
    covered = _q.covered_course_items(st_on)
    assert {'m0.canon.name', 'm0.canon.phone', 'm3.gbp.hours'} <= covered

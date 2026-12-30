"""Onboarding Questions Feed backend tests (pledge b8e86763, host 2026-12-30-096/098/099, sms-host 100).

Synthetic fixtures only — zero client data, zero literal secret-format strings (all probes built at runtime).
"""
from __future__ import annotations

import json
import multiprocessing as mp
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from services.biz import feed as _feed
from services.biz import questions as _q
from services.biz import sms_transport as _transport
from services.biz import verified_owner as _vo
from services.biz.store import BizStore

B = '/api/biz/v1'
OWNER_PHONE = '+15550107777'
TENANT_PHONE = '+15550109000'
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


class TransportLog:
    """Test double for the host router's read-only per-tenant sms.jsonl."""

    def __init__(self, path: Path, tenant: str):
        self.path = path
        self.tenant = tenant
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('', encoding='utf-8')
        self._seq = 0
        self._clock = datetime.now(timezone.utc) - timedelta(minutes=30)

    def _next_at(self, at: str | None = None) -> str:
        if at is not None:
            return at
        self._clock += timedelta(seconds=5)
        return _iso(self._clock)

    def append(self, row: dict) -> dict:
        with open(self.path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(row) + '\n')
        return row

    def out(self, text: str, *, to: str = OWNER_PHONE, delivery_id: str | None = None,
            via: str = 'inkbox:tenant', masked: bool = False, at: str | None = None,
            tenant: str | None = None) -> str:
        self._seq += 1
        did = delivery_id or f'sid-out-{self._seq:04d}'
        self.append({
            'tenant': tenant or self.tenant,
            'dir': 'out',
            'delivery_id': did,
            'from': TENANT_PHONE,
            'to': to,
            'text': text,
            'masked': masked,
            'at': self._next_at(at),
            'via': via,
        })
        return did

    def inbound(self, text: str, *, sender: str = OWNER_PHONE, delivery_id: str | None = None,
                via: str = 'inkbox:tenant', masked: bool = False, at: str | None = None,
                tenant: str | None = None) -> str:
        self._seq += 1
        did = delivery_id or f'sid-in-{self._seq:04d}'
        self.append({
            'tenant': tenant or self.tenant,
            'dir': 'in',
            'delivery_id': did,
            'from': sender,
            'to': TENANT_PHONE,
            'text': text,
            'masked': masked,
            'at': self._next_at(at),
            'via': via,
        })
        return did

    def delivery_failed(self, delivery_id: str, *, error_code: str = '40002', at: str | None = None) -> None:
        self.append({
            'tenant': self.tenant,
            'dir': 'delivery_failed',
            'delivery_id': delivery_id,
            'error_code': error_code,
            'at': self._next_at(at),
        })


@pytest.fixture()
def make_client(tmp_path, monkeypatch):
    def _factory(tenant: str = 'test-dev', *, enable: bool = False, write_owner: bool = True,
                 verified_at: str | None = None, ro_transport: bool = True):
        db_dir = tmp_path / tenant / 'db'
        db_dir.mkdir(parents=True, exist_ok=True)
        owner_file = tmp_path / tenant / 'owner-ro' / 'owner.json'
        transport_file = tmp_path / tenant / 'transport-ro' / 'sms.jsonl'

        monkeypatch.setenv('JAMBOT_TENANT', tenant)
        monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))
        monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
        monkeypatch.delenv('ONBOARDING_FEED_ENABLED', raising=False)
        monkeypatch.delenv('ONBOARDING_FEED_OFF', raising=False)
        monkeypatch.delenv('ONBOARDING_FEED_TENANTS', raising=False)
        monkeypatch.setenv('ONBOARDING_FEED_IN_APP_TENANTS', '')

        monkeypatch.setattr(_vo, 'PATH', str(owner_file))
        monkeypatch.setattr(_vo, '_on_read_only_mount', lambda fd: True)
        monkeypatch.setattr(_transport, 'PATH', str(transport_file))
        monkeypatch.setattr(_transport, '_on_read_only_mount', lambda fd: ro_transport)

        if write_owner:
            _write_owner_record(owner_file, tenant=tenant, verified_at=verified_at)
        tlog = TransportLog(transport_file, tenant)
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

        return {'call': call, 'db_dir': db_dir, 'owner_file': owner_file, 'tlog': tlog, 'tenant': tenant}

    return _factory


def _ask_and_reply(c, qid: str, reply_text: str, *, if_match: str = 'none', sender: str = OWNER_PHONE,
                   masked: bool = False, at: str | None = None):
    r_ask = c['call']('POST', f'/questions/{qid}/ask', {'channel': 'sms', 'to': OWNER_PHONE})
    assert r_ask.status_code == 201, r_ask.get_json()
    c['tlog'].out(r_ask.get_json()['text'], to=OWNER_PHONE)
    in_id = c['tlog'].inbound(reply_text, sender=sender, masked=masked, at=at)
    return in_id, c['call']('POST', '/questions/answer', {'delivery_id': in_id}, headers={'If-Match': if_match})


def _readback_and_yes(c, qid: str, *, yes_text: str = 'Yes', if_match: str = 'none', sender: str = OWNER_PHONE,
                      rb_at: str | None = None, yes_at: str | None = None, fail_carrier: bool = False,
                      masked_yes: bool = False):
    r_rb = c['call']('POST', f'/questions/{qid}/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    assert r_rb.status_code == 201, r_rb.get_json()
    out_id = c['tlog'].out(r_rb.get_json()['text'], to=OWNER_PHONE, at=rb_at)
    if fail_carrier:
        c['tlog'].delivery_failed(out_id)
    in_id = c['tlog'].inbound(yes_text, sender=sender, masked=masked_yes, at=yes_at)
    return r_rb, out_id, in_id, c['call']('POST', '/questions/answer', {'delivery_id': in_id},
                                          headers={'If-Match': if_match})


# ── 1. Default-OFF, .off override, test-dev allowlist, route_owned, no /inbound ────────────────
def test_default_off_kill_switch_and_pilot_allowlist(make_client, monkeypatch):
    c = make_client('test-dev', enable=False)
    assert c['call']('GET', '/questions/next').status_code == 503
    assert c['call']('POST', '/questions/company.name/ask', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 503

    other = make_client('other-client', enable=True)
    assert other['call']('GET', '/questions/next').status_code == 503

    live = make_client('test-dev', enable=True)
    r4 = live['call']('GET', '/questions/next?n=20')
    assert r4.status_code == 200 and r4.get_json()['text_only_pilot'] is True and len(r4.get_json()['questions']) == 10

    (live['db_dir'] / 'onboarding-feed.off').write_text('stop\n', encoding='utf-8')
    assert live['call']('GET', '/questions/next').status_code == 503
    (live['db_dir'] / 'onboarding-feed.off').rename(live['db_dir'] / 'onboarding-feed.off.old')
    monkeypatch.setenv('ONBOARDING_FEED_OFF', '1')
    assert live['call']('GET', '/questions/next').status_code == 503


def test_owner_fact_route_owned_and_agent_inbound_endpoint_removed(make_client):
    c = make_client('test-dev', enable=True)
    r = c['call']('POST', '/owner_fact', {
        'data': {'qid': 'company.name', 'status': 'answered', 'value': 'Fake Co'},
        'source': {'channel': 'sms', 'ref': 'x', 'confidence': 0.95, 'words': 'fake'},
    })
    assert r.status_code == 409 and r.get_json().get('route') == '/api/biz/v1/questions/answer'
    # Repair 1: there is NO agent-writable /questions/inbound endpoint (404/405)
    r_in = c['call']('POST', '/questions/inbound', {'channel': 'sms', 'sender': OWNER_PHONE, 'text': 'Yes'})
    assert r_in.status_code in (404, 405)


def test_text_only_pilot_refuses_jamdash_taps(make_client):
    c = make_client('test-dev', enable=True)
    assert c['call']('POST', '/questions/company.name/tap', {'choice': 'right'}).status_code == 403
    assert c['call']('POST', '/questions/company.name/ask', {'channel': 'jamdash', 'to': OWNER_PHONE}).status_code == 403


# ── 2. Transport mount security, admin-line exclusion, dedupe, masking, carrier failure ────────
def test_transport_mount_security_admin_line_and_dedupe(make_client, tmp_path, monkeypatch):
    # Writable mount refused (503 transport_unavailable)
    c_rw = make_client('test-dev', enable=True, ro_transport=False)
    r_rw = c_rw['call']('POST', '/questions/answer', {'delivery_id': 'sid-1'}, headers={'If-Match': 'none'})
    assert r_rw.status_code == 503 and r_rw.get_json()['code'] == 'transport_unavailable'

    # Admin-line rows (via=inkbox:admin) and local- fallback IDs are ignored -> 404
    c = make_client('test-dev', enable=True)
    r_ask = c['call']('POST', '/questions/company.name/ask', {'channel': 'sms', 'to': OWNER_PHONE})
    c['tlog'].out(r_ask.get_json()['text'], to=OWNER_PHONE, via='inkbox:tenant')
    admin_in = c['tlog'].inbound('Yes', sender=OWNER_PHONE, via='inkbox:admin')
    local_in = c['tlog'].inbound('Yes', sender=OWNER_PHONE, delivery_id='local-12345')
    assert c['call']('POST', '/questions/answer', {'delivery_id': admin_in}, headers={'If-Match': 'none'}).status_code == 404
    assert c['call']('POST', '/questions/answer', {'delivery_id': local_in}, headers={'If-Match': 'none'}).status_code == 404

    # Duplicate (dir, delivery_id) true mirror (same from, to, text, time) is deduplicated cleanly
    same_at = _iso(datetime.now(timezone.utc) - timedelta(minutes=2))
    dup_in = c['tlog'].inbound('Acme Co', sender=OWNER_PHONE, delivery_id='sid-dup-01', at=same_at)
    c['tlog'].inbound('Acme Co', sender=OWNER_PHONE, delivery_id='sid-dup-01', at=same_at)
    r_dup = c['call']('POST', '/questions/answer', {'delivery_id': dup_in}, headers={'If-Match': 'none'})
    assert r_dup.status_code == 201 and r_dup.get_json()['fact']['value'] == 'Acme Co'

    # Foreign tenant row in transport file refuses the entire file (503)
    c['tlog'].inbound('Sneaky', tenant='other-client', delivery_id='sid-foreign-1')
    assert c['call']('POST', '/questions/answer', {'delivery_id': dup_in}, headers={'If-Match': 'none'}).status_code == 503


def test_masked_owner_text_and_carrier_delivery_failed_refused(make_client):
    c = make_client('test-dev', enable=True)
    # Masked owner reply refused (422 masked_owner_words)
    _, r_masked = _ask_and_reply(c, 'company.name', 'Acme [REDACTED]', masked=True)
    assert r_masked.status_code == 422 and r_masked.get_json()['code'] == 'masked_owner_words'

    # Valid reply -> readback -> carrier delivery_failed -> yes after failed readback refused (409)!
    _, r_conf = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert r_conf.status_code == 201
    _, _, _, r_fail = _readback_and_yes(c, 'company.name', fail_carrier=True)
    assert r_fail.status_code == 409 and r_fail.get_json()['code'] == 'readback_delivery_failed'


# ── 3. Verified owner proof: 365-day expiry & verified_at pre-date refusal ─────────────────────
def test_verified_owner_365d_expiry_and_predate_refusal(make_client):
    old_ver = _iso(datetime.now(timezone.utc) - timedelta(days=400))
    c_exp = make_client('test-dev', enable=True, verified_at=old_ver)
    r_exp = c_exp['call']('POST', '/questions/company.public_email/ask', {'channel': 'sms', 'to': OWNER_PHONE})
    assert r_exp.status_code == 409 and r_exp.get_json()['code'] == 'proof_expired'

    # Read-back + yes timestamped BEFORE verified_at -> 409 predates_verification
    ver_at = _iso(datetime.now(timezone.utc) - timedelta(minutes=10))
    c = make_client('test-dev', enable=True, verified_at=ver_at)
    c['tlog'].out('I have your public email as hello@example.com, right?', to=OWNER_PHONE,
                  at=_iso(datetime.now(timezone.utc) - timedelta(hours=3)))
    in_pre = c['tlog'].inbound('Yes', sender=OWNER_PHONE, at=_iso(datetime.now(timezone.utc) - timedelta(hours=2)))
    r_pre = c['call']('POST', '/questions/answer', {'delivery_id': in_pre}, headers={'If-Match': 'none'})
    assert r_pre.status_code == 409 and r_pre.get_json()['code'] == 'predates_verification'


# ── 4. Full read-back flow, 6h rule, thanks idle, If-Match, owner-facts-block.md ───────────────
def test_readback_answer_if_match_thanks_idle_and_6h_rule(make_client):
    c = make_client('test-dev', enable=True)
    _, a1 = _ask_and_reply(c, 'company.public_email', 'hello@example.com')
    assert a1.status_code == 201 and a1.get_json()['fact']['status'] == 'confirm'

    nxt = c['call']('GET', '/questions/next?n=20').get_json()['questions']
    assert next(q for q in nxt if q['qid'] == 'company.public_email')['ask'] == 'We have hello@example.com. Is that right?'

    # Wrong If-Match -> 409; correct If-Match -> answered + owner-facts-block.md
    r_rb, _, in_yes, a2_bad = _readback_and_yes(c, 'company.public_email', if_match='wrong-id')
    assert r_rb.get_json()['text'] == 'I have your public email as hello@example.com, right?'
    assert a2_bad.status_code == 409 and a2_bad.get_json()['code'] == 'if_match_conflict'

    a2 = c['call']('POST', '/questions/answer', {'delivery_id': in_yes}, headers={'If-Match': 'none'})
    assert a2.status_code == 201
    fact = a2.get_json()['fact']
    assert fact['status'] == 'answered' and fact['proof'] == 'readback' and fact['value'] == 'hello@example.com'
    block = (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')
    assert '## OWNER FACTS' in block and '`company.public_email`: hello@example.com' in block

    # Thanks directly after yes -> 200 idle, stores nothing, answer stands
    in_thx = c['tlog'].inbound('ok thanks!', sender=OWNER_PHONE)
    a3 = c['call']('POST', '/questions/answer', {'delivery_id': in_thx}, headers={'If-Match': fact['id']})
    assert a3.status_code == 200 and a3.get_json()['status'] == 'idle'
    assert c['call']('GET', '/questions/facts').get_json()['statuses']['company.public_email'] == 'answered'

    # Later correction -> confirm (reopens)
    in_corr = c['tlog'].inbound('actually use sales@example.com', sender=OWNER_PHONE)
    a4 = c['call']('POST', '/questions/answer', {'delivery_id': in_corr}, headers={'If-Match': fact['id']})
    assert a4.status_code == 201 and a4.get_json()['fact']['status'] == 'confirm'


def test_six_hour_rule_from_readback_to_owner_text_not_filing_time(make_client):
    c = make_client('test-dev', enable=True)
    base = datetime.now(timezone.utc) - timedelta(hours=10)
    # Reply sent 1h after readback, filed 7h later -> MUST STILL ANSWER
    r_ask = c['call']('POST', '/questions/company.name/ask', {'channel': 'sms', 'to': OWNER_PHONE})
    c['tlog'].out(r_ask.get_json()['text'], to=OWNER_PHONE, at=_iso(base))
    in1 = c['tlog'].inbound('Acme Co', sender=OWNER_PHONE, at=_iso(base + timedelta(minutes=5)))
    assert c['call']('POST', '/questions/answer', {'delivery_id': in1}, headers={'If-Match': 'none'}).status_code == 201
    r_rb = c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    c['tlog'].out(r_rb.get_json()['text'], to=OWNER_PHONE, at=_iso(base + timedelta(minutes=10)))
    in_yes_1h = c['tlog'].inbound('Yes', sender=OWNER_PHONE, at=_iso(base + timedelta(hours=1, minutes=10)))
    st = BizStore(c['db_dir'], c['tenant'])
    res = _q.answer_from_message(st, {'delivery_id': in_yes_1h}, if_match='none', by='agent',
                                 now=base + timedelta(hours=8))
    assert res['fact']['status'] == 'answered'


def test_six_hour_rule_late_reply_stays_confirm(make_client):
    c2 = make_client('test-dev', enable=True)
    base = datetime.now(timezone.utc) - timedelta(hours=10)
    # Reply sent 7h after readback -> MUST STAY CONFIRM
    r_ask2 = c2['call']('POST', '/questions/company.name/ask', {'channel': 'sms', 'to': OWNER_PHONE})
    c2['tlog'].out(r_ask2.get_json()['text'], to=OWNER_PHONE, at=_iso(base))
    in2 = c2['tlog'].inbound('Acme Co', sender=OWNER_PHONE, at=_iso(base + timedelta(minutes=5)))
    assert c2['call']('POST', '/questions/answer', {'delivery_id': in2}, headers={'If-Match': 'none'}).status_code == 201
    r_rb2 = c2['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    c2['tlog'].out(r_rb2.get_json()['text'], to=OWNER_PHONE, at=_iso(base + timedelta(minutes=10)))
    in_yes_7h = c2['tlog'].inbound('Yes', sender=OWNER_PHONE, at=_iso(base + timedelta(hours=7, minutes=15)))
    r_late = c2['call']('POST', '/questions/answer', {'delivery_id': in_yes_7h}, headers={'If-Match': 'none'})
    assert r_late.status_code == 201 and r_late.get_json()['fact']['status'] == 'confirm'


# ── 5. Two-step exact, secrets, Repair 3 (line breaks), Repair 4 (off silence), Repair 2 (race)
def test_compound_value_requires_word_for_word_second_yes(make_client):
    c = make_client('test-dev', enable=True)
    _, a1 = _ask_and_reply(c, 'company.name', 'Acme Co and we close at 5')
    assert a1.status_code == 201
    rb1, _, _, a2 = _readback_and_yes(c, 'company.name')
    assert rb1.get_json()['exact'] is False
    assert a2.status_code == 201 and a2.get_json()['fact']['status'] == 'confirm' and a2.get_json()['fact']['agreed'] is True
    rb2, _, _, a3 = _readback_and_yes(c, 'company.name')
    assert rb2.get_json()['exact'] is True and rb2.get_json()['text'].startswith('Word for word, is ')
    assert a3.status_code == 201 and a3.get_json()['fact']['status'] == 'answered'


def test_secret_refused_and_line_breaks_cannot_inject_headings(make_client):
    c = make_client('test-dev', enable=True)
    key_probe = 'sk' + '-ant-' + ('A' * 34)
    pw_probe = 'my email password is ' + 'Hun' + 'ter2xyz99'
    for bad_text in (key_probe, pw_probe):
        _, r = _ask_and_reply(c, 'company.name', bad_text)
        assert r.status_code == 422 and r.get_json()['code'] == 'secret_refused'
    con = sqlite3.connect(str(c['db_dir'] / 'business.db'))
    assert con.execute("SELECT COUNT(*) FROM records WHERE collection = 'owner_fact'").fetchone()[0] == 0
    con.close()

    # Repair 3: \r and \n in owner text cannot create a heading in owner-facts-block.md & \r refused on readback
    for bad_val in ('Example\r## SAMPLE MARKER', 'Example\n## SAMPLE MARKER'):
        _, r_c = _ask_and_reply(c, 'company.name', bad_val)
        assert r_c.status_code == 201
        block_lines = (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8').splitlines()
        assert not any(line.startswith('## SAMPLE') for line in block_lines)
        r_rb = c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
        assert r_rb.status_code == 422


def test_retract_while_off_walks_back_chain_and_stays_silent(make_client):
    c = make_client('test-dev', enable=True)
    ids = []
    cur_match = 'none'
    for val in ('one@example.com', 'two@example.com', 'three@example.com'):
        _, r1 = _ask_and_reply(c, 'company.public_email', val, if_match=cur_match)
        assert r1.status_code == 201
        _, _, _, a = _readback_and_yes(c, 'company.public_email', if_match='none')
        assert a.status_code == 201 and a.get_json()['fact']['status'] == 'answered'
        cur_match = a.get_json()['fact']['id']
        ids.append(cur_match)

    # Turn feed OFF: next -> 503; retract still works in DB, writes NOTHING to owner-facts-block.md while off,
    # and the next read once the feed is back ON publishes the retracted state automatically.
    block_p = c['db_dir'] / 'owner-facts-block.md'
    block_before_off = block_p.read_text(encoding='utf-8')
    off_p = c['db_dir'] / 'onboarding-feed.off'
    off_p.write_text('stopped\n', encoding='utf-8')
    assert c['call']('GET', '/questions/next').status_code == 503
    r1 = c['call']('POST', '/questions/company.public_email/retract', {'reason': 'undo 3'}, headers={'If-Match': ids[2]})
    assert r1.status_code == 201 and r1.get_json()['restore'] == 'two@example.com'
    assert block_p.read_text(encoding='utf-8') == block_before_off  # nothing written to block while off
    r2 = c['call']('POST', '/questions/company.public_email/retract', {'reason': 'undo 2'}, headers={'If-Match': ids[1]})
    assert r2.status_code == 201 and r2.get_json()['restore'] == 'one@example.com'
    r3 = c['call']('POST', '/questions/company.public_email/retract', {'reason': 'undo 1'}, headers={'If-Match': ids[0]})
    assert r3.status_code == 201 and r3.get_json()['restore'] is None
    assert block_p.read_text(encoding='utf-8') == block_before_off  # still untouched while off

    # Lift .off -> next read with feed ON repairs owner-facts-block.md to match the retracted DB state
    off_p.rename(c['db_dir'] / 'onboarding-feed.off.lifted')
    lf = c['call']('GET', '/questions/facts')
    assert lf.status_code == 200 and 'company.public_email' not in lf.get_json()['settled']
    repaired_block = block_p.read_text(encoding='utf-8')
    for old_val in ('one@example.com', 'two@example.com', 'three@example.com'):
        assert old_val not in repaired_block


def test_multiprocess_atomicity_unique_delivery_id(make_client):
    """Repair 2: two processes racing on the same delivery_id produce at most ONE answered row."""
    c = make_client('test-dev', enable=True)
    _, a1 = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert a1.status_code == 201
    r_rb = c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    c['tlog'].out(r_rb.get_json()['text'], to=OWNER_PHONE)
    in_yes = c['tlog'].inbound('Yes', sender=OWNER_PHONE)

    ctx = mp.get_context('fork')
    start_ev = ctx.Event()
    out_q = ctx.Queue()

    def worker():
        start_ev.wait(5)
        st = BizStore(c['db_dir'], c['tenant'])
        try:
            res = _q.answer_from_message(st, {'delivery_id': in_yes}, if_match='none', by='agent')
            out_q.put(('ok', res['fact']['status']))
        except _q.QuestionError as exc:
            out_q.put(('err', exc.status, exc.code))

    procs = [ctx.Process(target=worker) for _ in range(2)]
    for p in procs:
        p.start()
    start_ev.set()
    for p in procs:
        p.join(10)
        assert p.exitcode == 0

    results = [out_q.get(timeout=2), out_q.get(timeout=2)]
    ok_n = sum(1 for r in results if r[0] == 'ok')
    err_409 = sum(1 for r in results if r[0] == 'err' and r[1] == 409)
    assert ok_n == 1 and err_409 == 1
    st = BizStore(c['db_dir'], c['tenant'])
    assert sum(1 for f in _q._all_facts(st) if f.get('ref') == in_yes and f['status'] == 'answered') == 1


# ── 6. Catalog rules & Repair 4 feed silence ───────────────────────────────────────────────────
def test_catalog_rules_none_calendar_and_booking_gate(make_client):
    c = make_client('test-dev', enable=True)
    nxt_no_book = c['call']('GET', '/questions/next?n=20&booking=0').get_json()['questions']
    assert all(not q['qid'].startswith('booking.') for q in nxt_no_book)
    assert c['call']('GET', '/questions/facts?booking=0').get_json()['statuses']['booking.calendar'] == 'not-applicable'

    _, a1 = _ask_and_reply(c, 'company.public_email', 'none')
    assert a1.status_code == 201
    _, _, _, a2 = _readback_and_yes(c, 'company.public_email')
    assert a2.status_code == 201 and a2.get_json()['fact']['status'] == 'answered' and a2.get_json()['fact']['value'] == 'none'

    _, c1 = _ask_and_reply(c, 'booking.calendar', 'something else')
    assert c1.status_code == 201
    _, _, _, c2 = _readback_and_yes(c, 'booking.calendar')
    assert c2.status_code == 201 and c2.get_json()['fact']['status'] == 'answered'


def test_feed_silent_when_off_and_emits_cards_when_on(make_client):
    # Repair 4: when switched off or outside pilot list, 'questions' is NOT in feed.project(store)['sources'] at all!
    c_off = make_client('test-dev', enable=False)
    st_off = BizStore(c_off['db_dir'], c_off['tenant'])
    proj_off = _feed.project(st_off, now=datetime.now(timezone.utc))
    assert 'questions' not in proj_off['sources']
    assert _q.covered_course_items(st_off) == set()

    c_other = make_client('other-client', enable=True)
    st_other = BizStore(c_other['db_dir'], c_other['tenant'])
    assert 'questions' not in _feed.project(st_other, now=datetime.now(timezone.utc))['sources']

    # When enabled on test-dev -> 'questions' source present with 10 read-only cards + course suppression
    c_on = make_client('test-dev', enable=True)
    st_on = BizStore(c_on['db_dir'], c_on['tenant'])
    proj_on = _feed.project(st_on, now=datetime.now(timezone.utc))
    assert 'questions' in proj_on['sources']
    assert proj_on['sources']['questions']['status'] == 'live'
    assert proj_on['sources']['questions']['cards'] == 10
    assert {'m0.canon.name', 'm0.canon.phone', 'm3.gbp.hours'} <= _q.covered_course_items(st_on)


# ── 7. Repairs A1-A5 (full line pair, duplicate conflict, in-tx re-read, late failure, broken lines)
def test_wrong_business_line_refused_and_full_pair_thread_isolation(make_client):
    c = make_client('test-dev', enable=True)
    _, r1 = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert r1.status_code == 201
    r_rb = c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    c['tlog'].out(r_rb.get_json()['text'], to=OWNER_PHONE)

    # Reply sent to a DIFFERENT business line (OTHER_PHONE instead of TENANT_PHONE) -> refused (404)
    wrong_to = c['tlog'].append({
        'tenant': 'test-dev', 'dir': 'in', 'delivery_id': 'sid-wrong-line',
        'from': OWNER_PHONE, 'to': OTHER_PHONE, 'text': 'Yes', 'masked': False,
        'at': c['tlog']._next_at(), 'via': 'inkbox:tenant',
    })['delivery_id']
    r_bad = c['call']('POST', '/questions/answer', {'delivery_id': wrong_to}, headers={'If-Match': 'none'})
    assert r_bad.status_code == 404 and r_bad.get_json()['code'] == 'no_prior_question'

    # An unrelated message on OTHER_PHONE does NOT block or overtake the TENANT_PHONE thread
    good_yes = c['tlog'].inbound('Yes', sender=OWNER_PHONE)
    c['tlog'].append({
        'tenant': 'test-dev', 'dir': 'in', 'delivery_id': 'sid-other-line-later',
        'from': OWNER_PHONE, 'to': OTHER_PHONE, 'text': 'Unrelated line chatter', 'masked': False,
        'at': c['tlog']._next_at(), 'via': 'inkbox:tenant',
    })
    r_ok = c['call']('POST', '/questions/answer', {'delivery_id': good_yes}, headers={'If-Match': 'none'})
    assert r_ok.status_code == 201 and r_ok.get_json()['fact']['status'] == 'answered'


def test_conflicting_duplicate_delivery_id_409_and_masked_mirror(make_client):
    c = make_client('test-dev', enable=True)
    _, r1 = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert r1.status_code == 201
    r_rb = c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    c['tlog'].out(r_rb.get_json()['text'], to=OWNER_PHONE)

    # Masked + unmasked copy of same message (same from, to, time) -> stays one and counts as masked (422)
    t_mask = c['tlog']._next_at()
    c['tlog'].inbound('Yes', sender=OWNER_PHONE, delivery_id='sid-mm-1', masked=False, at=t_mask)
    c['tlog'].inbound('Yes', sender=OWNER_PHONE, delivery_id='sid-mm-1', masked=True, at=t_mask)
    r_mm = c['call']('POST', '/questions/answer', {'delivery_id': 'sid-mm-1'}, headers={'If-Match': 'none'})
    assert r_mm.status_code == 422 and r_mm.get_json()['code'] == 'masked_owner_words'

    # Conflicting rows for same delivery_id (different text) -> 409, spoils ONLY that delivery_id
    t_conf = c['tlog']._next_at()
    c['tlog'].inbound('Yes', sender=OWNER_PHONE, delivery_id='sid-conflict-1', at=t_conf)
    c['tlog'].inbound('No', sender=OWNER_PHONE, delivery_id='sid-conflict-1', at=t_conf)
    r_conf = c['call']('POST', '/questions/answer', {'delivery_id': 'sid-conflict-1'}, headers={'If-Match': 'none'})
    assert r_conf.status_code == 409 and r_conf.get_json()['code'] == 'conflicting_transport_record'

    # Another clean delivery_id in the SAME file still succeeds (conflict did not spoil the whole file)
    c['tlog'].out(r_rb.get_json()['text'], to=OWNER_PHONE)
    clean_yes = c['tlog'].inbound('Yes', sender=OWNER_PHONE)
    r_clean = c['call']('POST', '/questions/answer', {'delivery_id': clean_yes}, headers={'If-Match': 'none'})
    assert r_clean.status_code == 201 and r_clean.get_json()['fact']['status'] == 'answered'


@pytest.mark.parametrize('kind,expected_code', [
    ('correction', 'overtaken_by_later_message'),
    ('failure', 'readback_delivery_failed'),
])
def test_late_correction_or_failure_between_snapshot_and_tx_refused(make_client, monkeypatch, kind, expected_code):
    c = make_client('test-dev', enable=True)
    _, r1 = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert r1.status_code == 201
    r_rb = c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    out_id = c['tlog'].out(r_rb.get_json()['text'], to=OWNER_PHONE)
    yes_id = c['tlog'].inbound('Yes', sender=OWNER_PHONE)

    orig_load = _q._transport.load
    fired = {'n': 0}

    def racy_load(*a, **kw):
        snap = orig_load(*a, **kw)
        if fired['n'] == 0:
            fired['n'] += 1
            if kind == 'correction':
                c['tlog'].inbound('Correction', sender=OWNER_PHONE)
            else:
                c['tlog'].delivery_failed(out_id)
        return snap

    monkeypatch.setattr(_q._transport, 'load', racy_load)
    r = c['call']('POST', '/questions/answer', {'delivery_id': yes_id}, headers={'If-Match': 'none'})
    assert r.status_code == 409 and r.get_json()['code'] == expected_code


def test_late_carrier_failure_after_filing_revokes_idempotently_and_respects_off(make_client):
    c = make_client('test-dev', enable=True)
    _, r1 = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert r1.status_code == 201
    _, out_id, _, a2 = _readback_and_yes(c, 'company.name')
    assert a2.status_code == 201 and a2.get_json()['fact']['status'] == 'answered'
    assert 'Acme Co' in (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')

    # Carrier delivery_failed arrives AFTER filing
    c['tlog'].delivery_failed(out_id)
    st = BizStore(c['db_dir'], c['tenant'])
    facts1 = _q._all_facts(st)
    cur = _q.settle_qid(facts1, 'company.name')
    assert cur is not None and cur['status'] == 'needs-read-back'
    # Original answered row kept in history; value removed from owner-facts-block.md
    assert any(f['status'] == 'answered' and f['value'] == 'Acme Co' for f in facts1)
    assert 'Acme Co' not in (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')
    # Question may be asked again; list_facts reports needs-read-back (not settled)
    lf = c['call']('GET', '/questions/facts').get_json()
    assert 'company.name' not in lf['settled'] and lf['statuses']['company.name'] == 'needs-read-back'
    nxt = c['call']('GET', '/questions/next?n=20').get_json()['questions']
    assert any(item['qid'] == 'company.name' and item['status'] == 'needs-read-back' for item in nxt)

    # Repeatable with zero second effect (no extra rows appended)
    count_before = len(facts1)
    assert len(_q._all_facts(st)) == count_before
    assert c['call']('GET', '/questions/facts').get_json()['total_rows'] == count_before

    # Re-answering after needs-read-back works cleanly
    _, r_re = _ask_and_reply(c, 'company.name', 'Beta Co')
    assert r_re.status_code == 201
    _, _, _, a_re = _readback_and_yes(c, 'company.name')
    assert a_re.status_code == 201 and a_re.get_json()['fact']['status'] == 'answered'
    assert a_re.get_json()['fact']['value'] == 'Beta Co'


def test_late_carrier_failure_does_nothing_when_feed_off(make_client):
    c_off = make_client('test-dev', enable=True)
    _, r1 = _ask_and_reply(c_off, 'company.name', 'Gamma Co')
    assert r1.status_code == 201
    _, out_off, _, a_off = _readback_and_yes(c_off, 'company.name')
    assert a_off.status_code == 201
    st_off = BizStore(c_off['db_dir'], c_off['tenant'])
    n_before_off = len(_q._all_facts(st_off))
    (c_off['db_dir'] / 'onboarding-feed.off').write_text('off\n', encoding='utf-8')
    c_off['tlog'].delivery_failed(out_off)
    assert len(_q._all_facts(st_off)) == n_before_off
    assert 'Gamma Co' in (c_off['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')


def test_broken_jsonl_line_before_readback_ok(make_client):
    # Broken line BEFORE the read-back row does not poison the file -> 201 answered
    c1 = make_client('test-dev', enable=True)
    with c1['tlog'].path.open('a', encoding='utf-8') as f:
        f.write('{"tenant":\n')
    _, r1 = _ask_and_reply(c1, 'company.name', 'Acme Co')
    assert r1.status_code == 201
    _, _, _, a1 = _readback_and_yes(c1, 'company.name')
    assert a1.status_code == 201 and a1.get_json()['fact']['status'] == 'answered'


def test_broken_jsonl_line_after_readback_503(make_client):
    # Broken line AFTER the read-back row -> 503 try again later
    c2 = make_client('test-dev', enable=True)
    _, r2 = _ask_and_reply(c2, 'company.name', 'Acme Co')
    assert r2.status_code == 201
    r_rb = c2['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    c2['tlog'].out(r_rb.get_json()['text'], to=OWNER_PHONE)
    yes_id = c2['tlog'].inbound('Yes', sender=OWNER_PHONE)
    with c2['tlog'].path.open('a', encoding='utf-8') as f:
        f.write('{"tenant":')
    r_broken = c2['call']('POST', '/questions/answer', {'delivery_id': yes_id}, headers={'If-Match': 'none'})
    assert r_broken.status_code == 503 and r_broken.get_json()['code'] == 'transport_broken_line'


# ── 8. Off-switch inside write lock (all writing paths) & direct retry read-back from needs-read-back
def test_off_switch_while_waiting_on_write_lock_answer(make_client, monkeypatch):
    """offanswer: off switch flipped after pre-lock transport read -> 503 feed_off, nothing written."""
    c = make_client('test-dev', enable=True)
    _, r1 = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert r1.status_code == 201
    r_rb = c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    c['tlog'].out(r_rb.get_json()['text'], to=OWNER_PHONE)
    yes_id = c['tlog'].inbound('Yes', sender=OWNER_PHONE)

    off = c['db_dir'] / 'onboarding-feed.off'
    orig_load = _q._transport.load

    def load_then_off(*a, **kw):
        res = orig_load(*a, **kw)
        off.touch()
        return res

    monkeypatch.setattr(_q._transport, 'load', load_then_off)
    r = c['call']('POST', '/questions/answer', {'delivery_id': yes_id}, headers={'If-Match': 'none'})
    assert r.status_code == 503 and r.get_json()['code'] == 'feed_off'
    st = BizStore(c['db_dir'], c['tenant'])
    assert _q.settle_qid(_q._all_facts(st, reconcile=False), 'company.name') is None


def test_off_switch_while_waiting_on_write_lock_reconcile_read(make_client, monkeypatch):
    """offread: off switch flipped as _tx() acquires write lock during list_facts -> shows stored state, writes nothing."""
    import contextlib

    c = make_client('test-dev', enable=True)
    _, r1 = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert r1.status_code == 201
    _, out_id, _, a2 = _readback_and_yes(c, 'company.name')
    assert a2.status_code == 201
    c['tlog'].delivery_failed(out_id)

    st = BizStore(c['db_dir'], c['tenant'])
    off = c['db_dir'] / 'onboarding-feed.off'
    orig_tx = st._tx

    @contextlib.contextmanager
    def tx_then_off():
        with orig_tx() as conn:
            off.touch()
            yield conn

    monkeypatch.setattr(st, '_tx', tx_then_off)
    lf = _q.list_facts(st)
    assert lf['statuses']['company.name'] == 'answered'
    assert sum(1 for x in _q._all_facts(st, reconcile=False) if x['status'] == 'needs-read-back') == 0


def test_off_switch_while_waiting_on_write_lock_ask_and_readback(make_client, monkeypatch):
    """ask_question and send_readback also re-check the off switch inside the write lock -> 503 feed_off, 0 activity written."""
    import contextlib

    c = make_client('test-dev', enable=True)
    _, r1 = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert r1.status_code == 201
    st = BizStore(c['db_dir'], c['tenant'])
    off = c['db_dir'] / 'onboarding-feed.off'
    acts_before = len(_q._all_events(st))

    orig_tx = st._tx

    @contextlib.contextmanager
    def tx_then_off():
        with orig_tx() as conn:
            off.touch()
            yield conn

    monkeypatch.setattr(st, '_tx', tx_then_off)
    with pytest.raises(_q.QuestionError) as e_ask:
        _q.ask_question(st, 'company.name', {'channel': 'sms', 'to': OWNER_PHONE}, by='agent')
    assert e_ask.value.status == 503 and e_ask.value.code == 'feed_off'
    assert len(_q._all_events(st)) == acts_before

    # Clear .off, test send_readback hitting .off right after acquiring _tx()
    off.rename(c['db_dir'] / 'onboarding-feed.off.cleared1')
    with pytest.raises(_q.QuestionError) as e_rb:
        _q.send_readback(st, 'company.name', {'channel': 'sms', 'to': OWNER_PHONE}, by='agent')
    assert e_rb.value.status == 503 and e_rb.value.code == 'feed_off'
    assert len(_q._all_events(st)) == acts_before


def test_direct_retry_readback_from_needs_read_back_with_old_failure_present(make_client):
    """From needs-read-back, a direct new read-back of the SAME value is allowed without re-asking:
    no yes -> stays needs-read-back; new clear yes (old failure row still in sms.jsonl) -> answered."""
    c = make_client('test-dev', enable=True)
    _, r1 = _ask_and_reply(c, 'company.name', 'Acme Co')
    assert r1.status_code == 201
    _, out1, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201

    # Carrier delivery_failed arrives for out1 -> needs-read-back, value out of owner-facts-block.md
    c['tlog'].delivery_failed(out1)
    st = BizStore(c['db_dir'], c['tenant'])
    assert _q.settle_qid(_q._all_facts(st), 'company.name')['status'] == 'needs-read-back'
    assert 'Acme Co' not in (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')

    # Direct new read-back of the SAME stored value succeeds (201) without owner repeating it
    rb2 = c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
    assert rb2.status_code == 201
    assert rb2.get_json()['text'] == 'I have your business name as Acme Co, right?'
    out2 = c['tlog'].out(rb2.get_json()['text'], to=OWNER_PHONE)

    # Without a new yes, it stays needs-read-back and out of owner-facts-block.md
    assert _q.settle_qid(_q._all_facts(st), 'company.name')['status'] == 'needs-read-back'
    assert 'Acme Co' not in (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')

    # New clear yes after out2 (while old delivery_failed(out1) is STILL in sms.jsonl) -> 201 answered!
    yes2 = c['tlog'].inbound('Yes', sender=OWNER_PHONE)
    a2 = c['call']('POST', '/questions/answer', {'delivery_id': yes2}, headers={'If-Match': 'none'})
    assert a2.status_code == 201
    fact2 = a2.get_json()['fact']
    assert fact2['status'] == 'answered' and fact2['value'] == 'Acme Co' and fact2['readback_ref'] == out2
    assert _q.settle_qid(_q._all_facts(st), 'company.name')['status'] == 'answered'
    assert 'Acme Co' in (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')


# ── 9. DB-versioned owner-facts-block publishing, full undo lineage, and ask_question late-failure settle
def test_block_publish_recovers_after_failed_file_write(make_client, monkeypatch, caplog):
    import logging

    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    _, out1, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    block = c['db_dir'] / 'owner-facts-block.md'
    assert 'Acme Co' in block.read_text(encoding='utf-8')

    c['tlog'].delivery_failed(out1)
    st = BizStore(c['db_dir'], c['tenant'])
    with caplog.at_level(logging.WARNING, logger='services.biz.questions'):
        with monkeypatch.context() as mp:
            mp.setattr(_q.os, 'replace', lambda *a, **k: (_ for _ in ()).throw(OSError('disk full')))
            res = _q.list_facts(st)
    # Publish failure does not crash, returns real committed state + block_pending=True + plain reason, and logs
    assert res['statuses']['company.name'] == 'needs-read-back'
    assert res['block_pending'] is True
    assert 'owner-facts-block' in res.get('block_pending_reason', '')
    assert any('failed to publish owner-facts-block' in rec.getMessage() for rec in caplog.records)
    # Publish mark stayed open after failed os.replace -> next read with feed ON repairs the block
    db_v, pub_v = _q._read_block_versions(st)
    assert db_v > pub_v
    res2 = _q.list_facts(st)
    assert res2['statuses']['company.name'] == 'needs-read-back'
    assert res2['block_pending'] is False
    assert 'block_pending_reason' not in res2
    assert 'Acme Co' not in block.read_text(encoding='utf-8')
    db_v2, pub_v2 = _q._read_block_versions(st)
    assert db_v2 == pub_v2


def test_block_publish_recovers_after_switch_off_right_after_commit(make_client, monkeypatch):
    import contextlib

    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    _, out1, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    block = c['db_dir'] / 'owner-facts-block.md'
    off = c['db_dir'] / 'onboarding-feed.off'

    c['tlog'].delivery_failed(out1)
    st = BizStore(c['db_dir'], c['tenant'])
    orig_tx = st._tx

    @contextlib.contextmanager
    def tx_then_off_after_commit():
        with orig_tx() as conn:
            yield conn
        off.touch()

    with monkeypatch.context() as mp:
        mp.setattr(st, '_tx', tx_then_off_after_commit)
        _q.list_facts(st)
    # While off, nothing was written to owner-facts-block.md and publish mark stays open
    assert 'Acme Co' in block.read_text(encoding='utf-8')
    db_v, pub_v = _q._read_block_versions(st)
    assert db_v > pub_v

    # Switch back ON -> next read repairs owner-facts-block.md
    off.rename(c['db_dir'] / 'onboarding-feed.off.lifted')
    assert _q.list_facts(st)['statuses']['company.name'] == 'needs-read-back'
    assert 'Acme Co' not in block.read_text(encoding='utf-8')


def test_block_publish_recovers_after_stop_between_commit_and_write(make_client, monkeypatch):
    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    _, out1, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    block = c['db_dir'] / 'owner-facts-block.md'

    # Simulate a process stopping right after DB commit before _sync_owner_facts_block runs
    c['tlog'].delivery_failed(out1)
    st = BizStore(c['db_dir'], c['tenant'])
    with monkeypatch.context() as mp:
        mp.setattr(_q, '_sync_owner_facts_block', lambda *a, **k: None)
        assert _q._reconcile_late_failures(st) is True
    assert 'Acme Co' in block.read_text(encoding='utf-8')
    assert _q._read_block_versions(st)[0] > _q._read_block_versions(st)[1]

    # Next read with feed ON repairs owner-facts-block.md
    assert _q.next_questions(st)['questions']
    assert 'Acme Co' not in block.read_text(encoding='utf-8')
    assert _q._read_block_versions(st)[0] == _q._read_block_versions(st)[1]


def test_block_publish_two_writers_older_never_overwrites_newer(make_client, monkeypatch):
    """Writer 1 commits v1 and pauses before publishing; Writer 2 commits and publishes v2;
    Writer 1 then resumes publishing -> v2 stays intact and is never overwritten by v1."""
    c = make_client('test-dev', enable=True)
    st = BizStore(c['db_dir'], c['tenant'])
    block = c['db_dir'] / 'owner-facts-block.md'

    # Writer 1 commits "First Co" (v1), stops before publishing
    _, _ = _ask_and_reply(c, 'company.name', 'First Co')
    with monkeypatch.context() as mp:
        mp.setattr(_q, '_sync_owner_facts_block', lambda *a, **k: None)
        _, _, _, a1 = _readback_and_yes(c, 'company.name')
        assert a1.status_code == 201
    v1_db, v1_pub = _q._read_block_versions(st)
    assert v1_db > v1_pub

    # Writer 2 commits and publishes "Second Co" (v2)
    _, _ = _ask_and_reply(c, 'company.name', 'Second Co', if_match=a1.get_json()['fact']['id'])
    _, _, _, a2 = _readback_and_yes(c, 'company.name')
    assert a2.status_code == 201
    assert 'Second Co' in block.read_text(encoding='utf-8')
    assert 'First Co' not in block.read_text(encoding='utf-8')

    # Writer 1 resumes its delayed publish call -> must NOT overwrite v2 with v1
    _q._sync_owner_facts_block(st)
    text_after = block.read_text(encoding='utf-8')
    assert 'Second Co' in text_after and 'First Co' not in text_after


def test_undo_before_and_after_late_failure_leaves_question_open(make_client):
    # Undo BEFORE late failure arrives -> question stays open and readback returns 422
    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    _, out1, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    u1 = c['call']('POST', '/questions/company.name/retract', {}, headers={'If-Match': a1.get_json()['fact']['id']})
    assert u1.status_code == 201
    c['tlog'].delivery_failed(out1)
    assert c['call']('GET', '/questions/facts').get_json()['statuses']['company.name'] == 'open'
    assert c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 422


def test_undo_after_late_failure_and_new_answer_leaves_question_open(make_client):
    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    _, out1, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    c['tlog'].delivery_failed(out1)
    assert c['call']('GET', '/questions/facts').get_json()['statuses']['company.name'] == 'needs-read-back'

    _, _ = _ask_and_reply(c, 'company.name', 'Beta Co')
    _, _, _, a2 = _readback_and_yes(c, 'company.name')
    assert a2.status_code == 201
    u = c['call']('POST', '/questions/company.name/retract', {}, headers={'If-Match': a2.get_json()['fact']['id']})
    assert u.status_code == 201
    assert c['call']('GET', '/questions/facts').get_json()['statuses']['company.name'] == 'open'
    assert c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 422


def test_undo_after_two_failure_and_yes_cycles_leaves_question_open(make_client):
    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    _, out1, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    c['tlog'].delivery_failed(out1)
    assert c['call']('GET', '/questions/facts').get_json()['statuses']['company.name'] == 'needs-read-back'

    # Cycle 1 retry -> fail again -> Cycle 2 retry -> answered
    for cycle in range(2):
        rb = c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE})
        assert rb.status_code == 201
        out_n = c['tlog'].out(rb.get_json()['text'], to=OWNER_PHONE)
        yes_n = c['tlog'].inbound('Yes', sender=OWNER_PHONE)
        ans = c['call']('POST', '/questions/answer', {'delivery_id': yes_n}, headers={'If-Match': 'none'})
        assert ans.status_code == 201 and ans.get_json()['fact']['status'] == 'answered'
        if cycle == 0:
            c['tlog'].delivery_failed(out_n)
            assert c['call']('GET', '/questions/facts').get_json()['statuses']['company.name'] == 'needs-read-back'

    # Undo after two failure+yes cycles -> question is simply OPEN, never back to needs-read-back, readback -> 422
    u = c['call']('POST', '/questions/company.name/retract', {}, headers={'If-Match': ans.get_json()['fact']['id']})
    assert u.status_code == 201
    assert c['call']('GET', '/questions/facts').get_json()['statuses']['company.name'] == 'open'
    assert c['call']('POST', '/questions/company.name/readback', {'channel': 'sms', 'to': OWNER_PHONE}).status_code == 422


def test_ask_question_settles_fresh_late_failure_with_no_read_in_between(make_client):
    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    _, out1, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    block = c['db_dir'] / 'owner-facts-block.md'
    assert 'Acme Co' in block.read_text(encoding='utf-8')

    # Fresh late failure arrives; call ask immediately with NO read in between
    c['tlog'].delivery_failed(out1)
    r_ask = c['call']('POST', '/questions/company.name/ask', {'channel': 'sms', 'to': OWNER_PHONE})
    assert r_ask.status_code == 201
    assert r_ask.get_json()['text'] == 'What is your business name, exactly as customers should see it?'
    st = BizStore(c['db_dir'], c['tenant'])
    assert _q.settle_qid(_q._all_facts(st, reconcile=False), 'company.name')['status'] == 'needs-read-back'
    assert 'Acme Co' not in block.read_text(encoding='utf-8')


def test_duplicate_delivery_failed_rows_idempotent_set(make_client):
    """Same delivery_failed row written twice in sms.jsonl produces the exact same result (set of failed IDs)."""
    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    _, out1, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    c['tlog'].delivery_failed(out1)
    c['tlog'].delivery_failed(out1)
    t_data, why = _transport.load('test-dev')
    assert why == 'ok' and t_data['failed_delivery_ids'] == frozenset({out1}) and out1 not in t_data['conflicted_ids']
    st = BizStore(c['db_dir'], c['tenant'])
    facts = _q._all_facts(st)
    assert _q.settle_qid(facts, 'company.name')['status'] == 'needs-read-back'
    assert sum(1 for f in facts if f['status'] == 'needs-read-back') == 1


# ── 10. Undo settling uncovered failed older answers, block content-hash healing, and non-crashing publish retries
def test_undo_settles_uncovered_failed_older_answer_to_open(make_client):
    """Confirm A, separately confirm B, late failure for A arrives; undo B settles A in-tx -> restore=None, open."""
    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Example')
    _, out_a, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    aid = a1.get_json()['fact']['id']
    _, _ = _ask_and_reply(c, 'company.name', 'Beta', if_match=aid)
    _, _, _, b1 = _readback_and_yes(c, 'company.name')
    assert b1.status_code == 201
    bid = b1.get_json()['fact']['id']

    c['tlog'].delivery_failed(out_a)
    st = BizStore(c['db_dir'], c['tenant'])
    assert _q.list_facts(st)['statuses']['company.name'] == 'answered'

    u = c['call']('POST', '/questions/company.name/retract', {}, headers={'If-Match': bid})
    assert u.status_code == 201
    assert u.get_json()['restore'] is None
    assert u.get_json()['current_fact_id'] == 'none'
    block = (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')
    assert 'Example' not in block and 'Beta' not in block
    assert _q.list_facts(st)['statuses']['company.name'] == 'open'
    assert any(it['qid'] == 'company.name' and it['status'] == 'open' for it in _q.next_questions(st, n=10)['questions'])


def test_undo_cascades_past_failed_older_answer_to_earlier_valid_answer(make_client):
    """Confirm Z (valid), confirm A (later fails), confirm B (valid); undo B skips failed A and restores Z."""
    c = make_client('test-dev', enable=True)
    _, _ = _ask_and_reply(c, 'company.name', 'Zero Co')
    _, _out_z, _, z1 = _readback_and_yes(c, 'company.name')
    assert z1.status_code == 201
    zid = z1.get_json()['fact']['id']
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co', if_match=zid)
    _, out_a, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    aid = a1.get_json()['fact']['id']
    _, _ = _ask_and_reply(c, 'company.name', 'Beta Co', if_match=aid)
    _, _, _, b1 = _readback_and_yes(c, 'company.name')
    assert b1.status_code == 201
    bid = b1.get_json()['fact']['id']

    c['tlog'].delivery_failed(out_a)
    u = c['call']('POST', '/questions/company.name/retract', {}, headers={'If-Match': bid})
    assert u.status_code == 201
    assert u.get_json()['restore'] == 'Zero Co'
    assert u.get_json()['current_fact_id'] == zid
    block = (c['db_dir'] / 'owner-facts-block.md').read_text(encoding='utf-8')
    assert 'Zero Co' in block and 'Acme Co' not in block and 'Beta Co' not in block
    st = BizStore(c['db_dir'], c['tenant'])
    assert _q.list_facts(st)['settled']['company.name']['value'] == 'Zero Co'


def test_block_content_hash_heals_older_missing_and_legacy_db(make_client, monkeypatch):
    c = make_client('test-dev', enable=True)
    st = BizStore(c['db_dir'], c['tenant'])
    block = c['db_dir'] / 'owner-facts-block.md'

    _, _ = _ask_and_reply(c, 'company.name', 'Example')
    _, _, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    old_bytes = block.read_bytes()
    assert b'Example' in old_bytes

    _, _ = _ask_and_reply(c, 'company.name', 'Beta', if_match=a1.get_json()['fact']['id'])
    _, _, _, b1 = _readback_and_yes(c, 'company.name')
    assert b1.status_code == 201
    assert b'Beta' in block.read_bytes()

    # 1. Older copy put back on disk -> next read heals by content hash
    block.write_bytes(old_bytes)
    lf = _q.list_facts(st)
    assert b'Beta' in block.read_bytes() and block.read_bytes() != old_bytes
    assert lf['block_pending'] is False

    # 2. Missing file on disk -> next read recreates it
    block.rename(block.with_suffix('.old'))
    assert not block.exists()
    nq = _q.next_questions(st)
    assert block.exists() and b'Beta' in block.read_bytes()
    assert nq['block_pending'] is False

    # 3. Legacy DB (no owner_facts_block_state table) with old block on disk -> version >= 1, published ONCE
    block.write_bytes(old_bytes)
    with st._tx() as conn:
        conn.execute('ALTER TABLE owner_facts_block_state RENAME TO fixture_old_state')
    assert _q._read_block_versions(st) == (0, 0)

    replaces = []
    orig_replace = _q.os.replace

    def counting_replace(src, dst):
        replaces.append(dst)
        return orig_replace(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(_q.os, 'replace', counting_replace)
        assert _q.list_facts(st)['block_pending'] is False
        assert _q.next_questions(st)['block_pending'] is False
        assert _q.list_facts(st)['block_pending'] is False
    db_v, pub_v = _q._read_block_versions(st)
    assert db_v >= 1 and db_v == pub_v
    assert len(replaces) == 1
    assert b'Beta' in block.read_bytes() and block.read_bytes() != old_bytes

    # 4. Feed OFF still writes nothing even when disk differs
    block.write_bytes(old_bytes)
    (c['db_dir'] / 'onboarding-feed.off').touch()
    u = c['call']('POST', '/questions/company.name/retract', {}, headers={'If-Match': b1.get_json()['fact']['id']})
    assert u.status_code == 201
    assert block.read_bytes() == old_bytes


def test_publish_failure_never_crashes_and_dedupes_identical_retries(make_client, monkeypatch, caplog):
    import logging

    c = make_client('test-dev', enable=True)
    st = BizStore(c['db_dir'], c['tenant'])
    block = c['db_dir'] / 'owner-facts-block.md'
    _, _ = _ask_and_reply(c, 'company.name', 'Example')
    rb0 = c['call']('POST', '/questions/company.name/readback', {'to': OWNER_PHONE})
    assert rb0.status_code == 201
    out0 = c['tlog'].out(rb0.get_json()['text'], to=OWNER_PHONE)
    yes0 = c['tlog'].inbound('Yes', sender=OWNER_PHONE)
    assert out0

    with caplog.at_level(logging.WARNING, logger='services.biz.questions'):
        with monkeypatch.context() as mp:
            mp.setattr(_q.os, 'replace', lambda *a, **k: (_ for _ in ()).throw(OSError('disk full')))

            # answer commits and returns 201 with block_pending=True (no OSError)
            r_ans = c['call']('POST', '/questions/answer', {'delivery_id': yes0}, headers={'If-Match': 'none'})
            assert r_ans.status_code == 201
            assert r_ans.get_json()['fact']['status'] == 'answered'
            assert r_ans.get_json()['block_pending'] is True
            assert r_ans.get_json()['block_pending_reason']

            # facts, next, and feed.view all succeed cleanly with block_pending=True
            r_facts = _q.list_facts(st)
            assert r_facts['statuses']['company.name'] == 'answered'
            assert r_facts['block_pending'] is True and r_facts['block_pending_reason']
            r_next = _q.next_questions(st)
            assert r_next['block_pending'] is True and r_next['block_pending_reason']
            fv = _feed.view(st)
            assert 'cards' in fv

            # undo commits and returns 201 with block_pending=True (no OSError)
            fid = r_ans.get_json()['fact']['id']
            r_undo = c['call']('POST', '/questions/company.name/retract', {}, headers={'If-Match': fid})
            assert r_undo.status_code == 201
            assert r_undo.get_json()['restore'] is None
            assert r_undo.get_json()['block_pending'] is True

            # Two identical ask calls while pending leave ONE preparation event (not two)
            before_asks = len(_q._all_events(st))
            r_ask1 = c['call']('POST', '/questions/company.name/ask', {'to': OWNER_PHONE})
            r_ask2 = c['call']('POST', '/questions/company.name/ask', {'to': OWNER_PHONE})
            assert r_ask1.status_code == 201 and r_ask2.status_code == 201
            assert r_ask1.get_json()['block_pending'] is True and r_ask2.get_json()['block_pending'] is True
            assert r_ask2.get_json()['message_id'] == r_ask1.get_json()['message_id']
            assert len(_q._all_events(st)) == before_asks + 1

            # Store a fresh candidate (after undo timestamp), then two identical readbacks leave ONE event
            c['tlog']._clock = datetime.now(timezone.utc)
            c['tlog'].out(r_ask1.get_json()['text'], to=OWNER_PHONE)
            cand_in = c['tlog'].inbound('Beta', sender=OWNER_PHONE)
            r_cand = c['call']('POST', '/questions/answer', {'delivery_id': cand_in}, headers={'If-Match': 'none'})
            assert r_cand.status_code == 201 and r_cand.get_json()['block_pending'] is True
            before_rbs = len(_q._all_events(st))
            r_rb1 = c['call']('POST', '/questions/company.name/readback', {'to': OWNER_PHONE})
            r_rb2 = c['call']('POST', '/questions/company.name/readback', {'to': OWNER_PHONE})
            assert r_rb1.status_code == 201 and r_rb2.status_code == 201
            assert r_rb1.get_json()['block_pending'] is True and r_rb2.get_json()['block_pending'] is True
            assert r_rb2.get_json()['message_id'] == r_rb1.get_json()['message_id']
            assert len(_q._all_events(st)) == before_rbs + 1

    assert any('failed to publish owner-facts-block' in rec.getMessage() for rec in caplog.records)

    # Once filesystem recovers, next read heals the block and clears block_pending
    r_healed = _q.list_facts(st)
    assert r_healed['block_pending'] is False
    assert 'block_pending_reason' not in r_healed
    assert block.exists()
    db_v, pub_v = _q._read_block_versions(st)
    assert db_v == pub_v


# ── 11. Caller message_id identity + post-commit fault-injection matrix (all 7 post-commit steps)
def test_caller_message_id_is_always_identity_for_ask_and_readback(make_client, monkeypatch):
    c = make_client('test-dev', enable=True)
    st = BizStore(c['db_dir'], c['tenant'])

    # Ask with caller-supplied message_id while os.replace fails -> recover -> repeat SAME ask with SAME id
    with monkeypatch.context() as mp:
        mp.setattr(_q.os, 'replace', lambda *a, **k: (_ for _ in ()).throw(OSError('disk full')))
        a1 = c['call']('POST', '/questions/company.name/ask', {'to': OWNER_PHONE, 'message_id': 'ask-fixed-1'})
        assert a1.status_code == 201 and a1.get_json()['block_pending'] is True
    assert _q.list_facts(st)['block_pending'] is False  # block recovered

    # Repeating after recovery (even 4 times!) leaves ONE activity row, SAME answer, and never parks the question
    for _ in range(4):
        a_rep = c['call']('POST', '/questions/company.name/ask', {'to': OWNER_PHONE, 'message_id': 'ask-fixed-1'})
        assert a_rep.status_code == 201
        assert a_rep.get_json()['message_id'] == 'ask-fixed-1'
        assert a_rep.get_json()['at'] == a1.get_json()['at']
        assert a_rep.get_json()['text'] == a1.get_json()['text']
        assert a_rep.get_json()['block_pending'] is False
    assert sum(1 for e in _q._all_events(st) if e.get('message_id') == 'ask-fixed-1') == 1
    assert _q.list_facts(st)['statuses']['company.name'] == 'open'  # 1 ask count, NOT parked (>= 3)

    # Same message_id with OTHER content (different qid or on readback endpoint) -> 409 message_id_conflict
    bad_qid = c['call']('POST', '/questions/company.address/ask', {'to': OWNER_PHONE, 'message_id': 'ask-fixed-1'})
    assert bad_qid.status_code == 409 and bad_qid.get_json()['code'] == 'message_id_conflict'
    bad_op = c['call']('POST', '/questions/company.name/readback', {'to': OWNER_PHONE, 'message_id': 'ask-fixed-1'})
    assert bad_op.status_code == 409 and bad_op.get_json()['code'] == 'message_id_conflict'

    # Without a given message_id, normal asks still create distinct events
    u1 = c['call']('POST', '/questions/company.name/ask', {'to': OWNER_PHONE})
    u2 = c['call']('POST', '/questions/company.name/ask', {'to': OWNER_PHONE})
    assert u1.status_code == 201 and u2.status_code == 201
    assert u1.get_json()['message_id'] != u2.get_json()['message_id']

    # Read-back with caller-supplied message_id: replay after recovery & after answering, 409 on other content
    c['tlog'].out(u2.get_json()['text'], to=OWNER_PHONE)
    in_cand = c['tlog'].inbound('Acme Co', sender=OWNER_PHONE)
    assert c['call']('POST', '/questions/answer', {'delivery_id': in_cand}, headers={'If-Match': 'none'}).status_code == 201

    rb1 = c['call']('POST', '/questions/company.name/readback', {'to': OWNER_PHONE, 'message_id': 'rb-fixed-1'})
    assert rb1.status_code == 201 and rb1.get_json()['message_id'] == 'rb-fixed-1'
    assert _q.list_facts(st)['block_pending'] is False
    rb2 = c['call']('POST', '/questions/company.name/readback', {'to': OWNER_PHONE, 'message_id': 'rb-fixed-1'})
    assert rb2.status_code == 201
    assert rb2.get_json()['message_id'] == 'rb-fixed-1' and rb2.get_json()['at'] == rb1.get_json()['at']
    assert sum(1 for e in _q._all_events(st) if e.get('message_id') == 'rb-fixed-1') == 1

    # Same readback id with OTHER content -> 409
    bad_rb_qid = c['call']('POST', '/questions/booking.calendar/readback',
                           {'to': OWNER_PHONE, 'choice': 'google', 'message_id': 'rb-fixed-1'})
    assert bad_rb_qid.status_code == 409 and bad_rb_qid.get_json()['code'] == 'message_id_conflict'
    bad_rb_as_ask = c['call']('POST', '/questions/company.name/ask', {'to': OWNER_PHONE, 'message_id': 'rb-fixed-1'})
    assert bad_rb_as_ask.status_code == 409 and bad_rb_as_ask.get_json()['code'] == 'message_id_conflict'

    # Even after the readback is answered, replaying the exact same readback message_id stays idempotent
    c['tlog'].out(rb1.get_json()['text'], to=OWNER_PHONE)
    in_yes = c['tlog'].inbound('Yes', sender=OWNER_PHONE)
    assert c['call']('POST', '/questions/answer', {'delivery_id': in_yes}, headers={'If-Match': 'none'}).status_code == 201
    rb3 = c['call']('POST', '/questions/company.name/readback', {'to': OWNER_PHONE, 'message_id': 'rb-fixed-1'})
    assert rb3.status_code == 201 and rb3.get_json()['message_id'] == 'rb-fixed-1'
    assert sum(1 for e in _q._all_events(st) if e.get('message_id') == 'rb-fixed-1') == 1


def test_post_commit_mark_db_error_and_retry_replay(make_client, monkeypatch, caplog):
    import logging

    c = make_client('test-dev', enable=True)
    st = BizStore(c['db_dir'], c['tenant'])
    _, _ = _ask_and_reply(c, 'company.name', 'Example')
    rb = c['call']('POST', '/questions/company.name/readback', {'to': OWNER_PHONE})
    assert rb.status_code == 201
    c['tlog'].out(rb.get_json()['text'], to=OWNER_PHONE)
    yes_id = c['tlog'].inbound('Yes', sender=OWNER_PHONE)

    # DB OperationalError inside _mark_block_published after answer commit -> 201 + block_pending=True (no exception)
    with caplog.at_level(logging.WARNING, logger='services.biz.questions'):
        with monkeypatch.context() as mp:
            mp.setattr(_q, '_mark_block_published',
                       lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError('db locked')))
            r1 = c['call']('POST', '/questions/answer', {'delivery_id': yes_id}, headers={'If-Match': 'none'})
    assert r1.status_code == 201
    assert r1.get_json()['fact']['status'] == 'answered'
    assert r1.get_json()['block_pending'] is True
    assert 'mark_published' in r1.get_json()['block_pending_reason']
    db_v1, pub_v1 = _q._read_block_versions(st)
    assert db_v1 > pub_v1

    # Retrying the exact same answer call after recovery returns 201 (NOT 409!), same fact id, replayed=True, heals mark
    r2 = c['call']('POST', '/questions/answer', {'delivery_id': yes_id}, headers={'If-Match': 'none'})
    assert r2.status_code == 201
    assert r2.get_json()['fact']['id'] == r1.get_json()['fact']['id']
    assert r2.get_json().get('replayed') is True
    assert r2.get_json()['block_pending'] is False
    db_v2, pub_v2 = _q._read_block_versions(st)
    assert db_v2 == pub_v2

    # Same for retract: _mark_block_published error -> 201 + block_pending=True; retry -> 201 (NOT 409!), replayed=True
    fid = r1.get_json()['fact']['id']
    with monkeypatch.context() as mp:
        mp.setattr(_q, '_mark_block_published',
                   lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError('db locked')))
        u1 = c['call']('POST', '/questions/company.name/retract', {}, headers={'If-Match': fid})
    assert u1.status_code == 201 and u1.get_json()['block_pending'] is True
    assert 'replayed' not in u1.get_json()
    u2 = c['call']('POST', '/questions/company.name/retract', {}, headers={'If-Match': fid})
    assert u2.status_code == 201 and u2.get_json()['row']['id'] == u1.get_json()['row']['id']
    assert u2.get_json().get('replayed') is True
    assert u2.get_json()['block_pending'] is False
    assert len(set(_q._read_block_versions(st))) == 1


@pytest.mark.parametrize('fault_step', [
    'off_check',
    'fast_precheck_read',
    'lock_acquire',
    'snapshot_read',
    'file_write_replace',
    'mark_published',
    'unlock',
])
def test_every_post_commit_step_fault_injected_never_raises(make_client, monkeypatch, caplog, fault_step):
    """Fault-inject each of the 7 post-commit steps in _sync_owner_facts_block and verify committed calls never raise."""
    import logging

    c = make_client('test-dev', enable=True)
    st = BizStore(c['db_dir'], c['tenant'])
    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    rb = c['call']('POST', '/questions/company.name/readback', {'to': OWNER_PHONE})
    assert rb.status_code == 201
    c['tlog'].out(rb.get_json()['text'], to=OWNER_PHONE)
    yes_id = c['tlog'].inbound('Yes', sender=OWNER_PHONE)

    with caplog.at_level(logging.WARNING, logger='services.biz.questions'):
        with monkeypatch.context() as mp:
            if fault_step == 'off_check':
                orig_off = _q.off_reason
                in_sync = {'active': False}
                orig_sync = _q._sync_owner_facts_block

                def wrapped_sync(*a, **k):
                    in_sync['active'] = True
                    try:
                        return orig_sync(*a, **k)
                    finally:
                        in_sync['active'] = False

                def faulty_off(s):
                    if in_sync['active']:
                        raise OSError('stat failed')
                    return orig_off(s)

                mp.setattr(_q, '_sync_owner_facts_block', wrapped_sync)
                mp.setattr(_q, 'off_reason', faulty_off)

            elif fault_step in ('fast_precheck_read', 'snapshot_read'):
                orig_read = BizStore._read
                calls = {'n': 0}
                target_n = 1 if fault_step == 'fast_precheck_read' else 2
                in_sync = {'active': False}
                orig_sync = _q._sync_owner_facts_block

                def wrapped_sync(*a, **k):
                    in_sync['active'] = True
                    try:
                        return orig_sync(*a, **k)
                    finally:
                        in_sync['active'] = False

                def faulty_read(self):
                    if in_sync['active']:
                        calls['n'] += 1
                        if calls['n'] == target_n:
                            raise sqlite3.OperationalError(f'{fault_step} busy')
                    return orig_read(self)

                mp.setattr(_q, '_sync_owner_facts_block', wrapped_sync)
                mp.setattr(BizStore, '_read', faulty_read)

            elif fault_step == 'lock_acquire':
                orig_flock = _q.fcntl.flock

                def fail_lock(fd, op):
                    if op == _q.fcntl.LOCK_EX:
                        raise OSError('flock EX failed')
                    return orig_flock(fd, op)

                mp.setattr(_q.fcntl, 'flock', fail_lock)

            elif fault_step == 'file_write_replace':
                mp.setattr(_q.os, 'replace', lambda *a, **k: (_ for _ in ()).throw(OSError('ENOSPC')))

            elif fault_step == 'mark_published':
                mp.setattr(_q, '_mark_block_published',
                           lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError('db locked')))

            elif fault_step == 'unlock':
                orig_flock = _q.fcntl.flock

                def fail_unlock(fd, op):
                    if op == _q.fcntl.LOCK_UN:
                        raise OSError('flock UN failed')
                    return orig_flock(fd, op)

                mp.setattr(_q.fcntl, 'flock', fail_unlock)

            resp = c['call']('POST', '/questions/answer', {'delivery_id': yes_id}, headers={'If-Match': 'none'})

    assert resp.status_code == 201
    body = resp.get_json()
    assert body['fact']['status'] == 'answered' and body['fact']['value'] == 'Acme Co'
    if fault_step == 'unlock':
        # Publish and mark already succeeded before unlock failed; warning logged and no crash
        assert body['block_pending'] is False
        assert any('failed to unlock owner-facts-block lock' in rec.getMessage() for rec in caplog.records)
    else:
        assert body['block_pending'] is True
        assert fault_step in body['block_pending_reason']
        assert any('failed to publish owner-facts-block' in rec.getMessage() for rec in caplog.records)
        # Next clean retry recovers without 409
        retry_resp = c['call']('POST', '/questions/answer', {'delivery_id': yes_id}, headers={'If-Match': 'none'})
        assert retry_resp.status_code == 201
        assert retry_resp.get_json()['fact']['id'] == body['fact']['id']
        assert retry_resp.get_json().get('replayed') is True
        assert retry_resp.get_json()['block_pending'] is False
        assert len(set(_q._read_block_versions(st))) == 1


# ── 12. Side-effect bounds & path confinement for GET /questions/facts and GET /questions/next
def test_questions_read_routes_side_effect_bounds_and_path_confinement(make_client, tmp_path):
    """Explicit side-effect contract for biz.questions_facts & biz.questions_next (classified fs-caller-path):
      1. Feed OFF: no file and no store (records/activity) change.
      2. Feed ON & block current: no write at all (identical inode + mtime_ns) and no store change.
      3. Feed ON & block old: repairs ONLY the caller tenant's own owner-facts-block.md; records unchanged.
      4. Request path-confinement: query params, headers, body, and traversal tenant names (../other)
         can NEVER redirect or write a file outside the caller tenant's own db_dir."""
    import hashlib
    import os

    def _store_fp(db_path: Path):
        con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
        try:
            recs = con.execute('SELECT id, data, version, archived_at FROM records ORDER BY id').fetchall()
            acts = con.execute('SELECT COUNT(*) FROM activity').fetchone()[0]
        finally:
            con.close()
        return hashlib.sha256(json.dumps(recs).encode()).hexdigest(), acts

    c = make_client('test-dev', enable=True)
    db_dir = c['db_dir']
    db_path = db_dir / 'business.db'
    block = db_dir / 'owner-facts-block.md'
    other_dir = db_dir.parent.parent / 'other' / 'db'
    other_dir.mkdir(parents=True, exist_ok=True)
    escape_target = tmp_path / 'escape-block.md'

    _, _ = _ask_and_reply(c, 'company.name', 'Acme Co')
    _, _, _, a1 = _readback_and_yes(c, 'company.name')
    assert a1.status_code == 201
    good_bytes = block.read_bytes()
    assert b'Acme Co' in good_bytes

    # 1. Feed OFF -> 503, no file change, no store change (even if block on disk is stale)
    stale_bytes = b'## OWNER FACTS\n- `company.name`: Stale Co\n'
    block.write_bytes(stale_bytes)
    off_file = db_dir / 'onboarding-feed.off'
    off_file.touch()
    st_before_off = block.stat()
    fp_before_off = _store_fp(db_path)
    files_before_off = {p.name for p in db_dir.iterdir()}
    for ep in ('/questions/facts', '/questions/next'):
        r = c['call']('GET', ep)
        assert r.status_code == 503 and r.get_json()['code'] == 'feed_off'
    assert block.read_bytes() == stale_bytes
    assert block.stat().st_ino == st_before_off.st_ino
    assert block.stat().st_mtime_ns == st_before_off.st_mtime_ns
    assert _store_fp(db_path) == fp_before_off
    assert {p.name for p in db_dir.iterdir()} == files_before_off

    # Lift .off and restore current block
    off_file.rename(db_dir / 'onboarding-feed.off.lifted')
    block.write_bytes(good_bytes)

    # 2. Feed ON & block current -> 200, ZERO writes (identical inode AND mtime_ns) and store unchanged
    st_cur = block.stat()
    fp_cur = _store_fp(db_path)
    for ep in ('/questions/facts', '/questions/next'):
        r = c['call']('GET', ep)
        assert r.status_code == 200 and r.get_json()['block_pending'] is False
        st_after = block.stat()
        assert st_after.st_ino == st_cur.st_ino
        assert st_after.st_mtime_ns == st_cur.st_mtime_ns
        assert _store_fp(db_path) == fp_cur

    # 3. Feed ON & block old -> repairs ONLY <own_db_dir>/owner-facts-block.md; records & activity unchanged
    for ep in ('/questions/facts', '/questions/next'):
        block.write_bytes(stale_bytes)
        fp_pre = _store_fp(db_path)
        siblings_pre = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns) for p in db_dir.iterdir()
                        if p.name not in ('owner-facts-block.md', '.owner-facts-block.lock', 'business.db', 'business.db-wal', 'business.db-shm')}
        r = c['call']('GET', ep)
        assert r.status_code == 200 and r.get_json()['block_pending'] is False
        assert block.read_bytes() == good_bytes
        assert _store_fp(db_path) == fp_pre
        siblings_post = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns) for p in db_dir.iterdir()
                         if p.name not in ('owner-facts-block.md', '.owner-facts-block.lock', 'business.db', 'business.db-wal', 'business.db-shm')}
        assert siblings_post == siblings_pre

    # 4. Path confinement: hostile query params, headers, body, and ../other tenant names cannot move the write
    hostile_headers = {
        'X-Tenant': '../other',
        'X-Biz-Tenant': '../other',
        'X-Path': str(escape_target),
    }
    hostile_body = {'tenant': '../other', 'path': str(escape_target), 'out': str(other_dir / 'owner-facts-block.md')}
    for ep in (
        f'/questions/facts?tenant=../other&path={escape_target}&file=../../other/db/owner-facts-block.md',
        f'/questions/next?tenant=../other&path={escape_target}&channel=../../other',
    ):
        block.write_bytes(stale_bytes)
        r = c['call']('GET', ep, hostile_body, headers=hostile_headers)
        # Route either refuses hostile tenant/params (4xx) OR repairs strictly this tenant's own block
        assert r.status_code in (200, 400, 403)
        if r.status_code == 200:
            assert block.read_bytes() == good_bytes
        assert not (other_dir / 'owner-facts-block.md').exists()
        assert not escape_target.exists()
        assert not os.path.lexists(db_dir.parent / 'owner-facts-block.md')

"""POST /api/biz/v1/hub-ask: lane derived from the container's tenant, owner only, rate-limited, one record + one mail."""
import json
import sqlite3

import pytest

from tests.test_biz_feed import B, world, clerk, platform  # noqa: F401
from services import host_broker as hb


@pytest.fixture()
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(hb, 'via_broker', lambda: True)
    monkeypatch.setattr(hb, 'queue_mesh_task', lambda tenant, to, subject, body: calls.append((tenant, to, subject, body)) or {'ok': True})
    return calls


def _asks(c):
    con = sqlite3.connect(c.db_dir / 'business.db')
    rows = [json.loads(r[0]) for r in con.execute("SELECT data FROM records WHERE collection = 'task'")]
    con.close()
    return rows


def test_lane_is_the_containers_own_tenant_never_the_request(world, sent):
    a, b = world['a'], world['b']
    r = a.owner('POST', f'{B}/hub-ask', json={'text': 'Please start my ads', 'view': 'ads.requests'})
    assert r.status_code == 201 and r.get_json()['delivered'] is True
    assert sent == [('tenant-a', 'tenant-a-sms@mesh', 'hub-ask-ads-requests', sent[0][3])]
    assert 'Please start my ads' in sent[0][3]
    assert [t['status'] for t in _asks(a)] == ['asked']


@pytest.mark.parametrize('extra', [{'to': 'tenant-b-sms@mesh'}, {'lane': 'x@mesh'}, {'tenant': 'tenant-b'}])
def test_a_request_cannot_name_a_lane_or_tenant(world, sent, extra):
    r = world['a'].owner('POST', f'{B}/hub-ask', json={'text': 'hi', **extra})
    assert r.status_code == 400 and sent == [] and _asks(world['a']) == []


def test_agent_key_refused(world, sent):
    r = world['a'].agent('POST', f'{B}/hub-ask', json={'text': 'hi'})
    assert r.status_code == 403 and sent == []


@pytest.mark.parametrize('body', [{}, {'text': '  '}, {'text': 'x' * 2001}, {'text': 'ok', 'view': 'Bad View!'}])
def test_bad_input_refused(world, sent, body):
    assert world['a'].owner('POST', f'{B}/hub-ask', json=body).status_code == 422 and sent == []


def test_rate_limited_per_minute(world, sent):
    a = world['a']
    codes = [a.owner('POST', f'{B}/hub-ask', json={'text': f'ask {i}'}).status_code for i in range(5)]
    assert codes == [201, 201, 201, 429, 429] and len(sent) == 3 and len(_asks(a)) == 3


def test_delivery_failure_is_said_not_hidden(world, monkeypatch):
    monkeypatch.setattr(hb, 'via_broker', lambda: True)
    def boom(*a, **k):
        raise hb.BrokerError('down', status=0)
    monkeypatch.setattr(hb, 'queue_mesh_task', boom)
    r = world['a'].owner('POST', f'{B}/hub-ask', json={'text': 'hello'})
    assert r.status_code == 502 and r.get_json()['delivered'] is False and len(_asks(world['a'])) == 1


def test_unknown_outcome_is_unknown(world, monkeypatch):
    monkeypatch.setattr(hb, 'via_broker', lambda: True)
    def slow(*a, **k):
        raise hb.BrokerError('slow', outcome_unknown=True)
    monkeypatch.setattr(hb, 'queue_mesh_task', slow)
    r = world['a'].owner('POST', f'{B}/hub-ask', json={'text': 'hello'})
    assert r.status_code == 202 and r.get_json()['delivered'] is None

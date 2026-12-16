"""POST /api/biz/v1/hub-ask: lane derived from the container's tenant, owner only, rate-limited, one record + one mail."""
import json
import sqlite3

import pytest

from tests.test_biz_feed import B, world, clerk, platform  # noqa: F401
from services import host_broker as hb


@pytest.fixture(autouse=True)
def _mesh_domain(monkeypatch):
    """Lane addresses come from OVU_MESH_DOMAIN (no deployment's domain in code); a fake one here."""
    monkeypatch.setenv('OVU_MESH_DOMAIN', 'lanes.test')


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
    assert sent == [('tenant-a', 'tenant-a-sms@lanes.test', 'hub-ask-ads-requests', sent[0][3])]
    assert 'Please start my ads' in sent[0][3]
    assert [t['status'] for t in _asks(a)] == ['asked']


@pytest.mark.parametrize('extra', [{'to': 'tenant-b-sms@lanes.test'}, {'lane': 'x@lanes.test'}, {'tenant': 'tenant-b'}])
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


def test_legacy_path_passes_the_lane_to_mesh_send(monkeypatch):
    """queue_vision_task_legacy's new `to` arg: default unchanged, explicit lane used, unsafe lane refused."""
    import subprocess
    seen = []

    class R:
        returncode = 0
        stdout = stderr = b''

    monkeypatch.setattr(subprocess, 'run', lambda cmd, *a, **k: seen.append(cmd) or R())
    assert hb.queue_vision_task_legacy('tenant-a', 'subj', 'body') is True
    assert f'--to {hb.lane_uri(hb.VISION_LANE_NAME)} ' in seen[0][6]
    assert hb.queue_mesh_task_legacy('tenant-a', 'tenant-a-sms@lanes.test', 'subj', 'body') is True
    assert '--to tenant-a-sms@lanes.test ' in seen[1][6] and seen[1][3] == 'openclaw-tenant-a'
    n = len(seen)
    for bad in ('x;rm -rf /@lanes.test', 'a b@lanes.test', 'nolane', '@lanes.test', ''):
        assert hb.queue_mesh_task_legacy('tenant-a', bad, 'subj', 'body') is False
    assert len(seen) == n  # nothing executed for an unsafe lane


def test_no_mesh_domain_names_the_missing_config(world, sent, monkeypatch):
    monkeypatch.delenv('OVU_MESH_DOMAIN', raising=False)
    r = world['a'].owner('POST', f'{B}/hub-ask', json={'text': 'Please start my ads'})
    assert r.status_code == 503
    j = r.get_json()
    assert j['error'] == 'mesh_not_configured' and 'OVU_MESH_DOMAIN' in j['message']
    assert sent == []

"""Postiz proxy isolation tests (a-c, e), run against a real local fake upstream
over HTTP (no stubs of the proxy). (d) the agency-view banner is a hub UI test."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from services.postiz_proxy import PostizProxy, Refused, Upstream, scan_for_token

KEY = 'pz_TESTKEY_0123456789abcdef'
POSTS = {'posts': [
    {'group': 'ga', 'integration': {'id': 'chA'}}, {'group': 'gb', 'integration': {'id': 'chB'}},
    {'group': 'gx', 'integration': {'id': 'chA'}}, {'group': 'gx', 'integration': {'id': 'chB'}}]}
CHANS = [{'id': 'chA'}, {'id': 'chB'}, {'id': 'chC'}]


class _H(BaseHTTPRequestHandler):
    log = []

    def _send(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200); self.send_header('Content-Length', str(len(b))); self.end_headers()
        self.wfile.write(b)

    def _rec(self):
        n = int(self.headers.get('Content-Length') or 0)
        _H.log.append((self.command, self.path, self.headers.get('Authorization'), self.rfile.read(n)))

    def do_GET(self):
        self._rec(); self._send(CHANS if self.path.startswith('/integrations') else POSTS)

    def do_POST(self): self._rec(); self._send({'ok': True})
    def do_DELETE(self): self._rec(); self._send({'ok': True})
    def log_message(self, *a): pass


@pytest.fixture()
def px(tmp_path):
    srv = HTTPServer(('127.0.0.1', 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _H.log.clear()
    m = tmp_path / 'owner-map.json'
    m.write_text(json.dumps({'ta': ['chA'], 'tb': ['chB']}))
    audit = tmp_path / 'postiz-audit.jsonl'
    off_file = tmp_path / 'proxy.off'
    yield (
        PostizProxy(
            'http://127.0.0.1:%d' % srv.server_port,
            KEY,
            str(m),
            global_off_path=str(off_file),
            tenant_off_dir=str(tmp_path),
            audit_log_path=str(audit),
        ),
        m,
    )
    srv.shutdown()


def _post(ch, t='draft'):
    return {'type': t, 'posts': [{'integration': {'id': ch}}]}


def test_a_cross_tenant_refused(px):
    p, _ = px
    with pytest.raises(Refused): p.create_post('ta', _post('chB'))
    with pytest.raises(Refused): p.delete_post('ta', 'gb')
    with pytest.raises(Refused): p.upload('ta', 'chB', 'x.png', 'AA==')
    assert [c['id'] for c in p.list_channels('ta')] == ['chA']
    assert [x['group'] for x in p.list_posts('ta')] == ['ga', 'gx']
    assert not [l for l in _H.log if l[0] != 'GET']  # nothing mutating reached upstream


def test_b_same_tenant_passes(px):
    p, _ = px
    assert p.create_post('tb', _post('chB')) == {'ok': True}
    assert p.delete_post('tb', 'gb') == {'ok': True}
    assert p.upload('tb', 'chB', 'x.png', 'AA==') == {'ok': True}
    assert all(l[2] == KEY for l in _H.log)


def test_c_unknown_tenant_and_bad_map_refused(px):
    p, m = px
    with pytest.raises(Refused): p.list_channels('nobody')
    with pytest.raises(Refused): p.list_channels(None)
    with pytest.raises(Refused): p.create_post('ta', _post('chC'))  # unmapped channel
    for bad in ('', '{', '[]', '{"ta": "chA"}', '{"ta":["chA"],"tb":["chA"]}'):
        m.write_text(bad)
        with pytest.raises(Refused): p.list_channels('ta')
    m.unlink()
    with pytest.raises(Refused): p.list_channels('ta')


def test_publish_is_approval_gated(px):
    p, _ = px
    with pytest.raises(Refused): p.create_post('ta', _post('chA', 'now'))
    assert p.create_post('ta', _post('chA', 'now'), approved=True) == {'ok': True}


def test_upstream_error_does_not_leak_key():
    p = PostizProxy('http://127.0.0.1:1', KEY, os.devnull)
    with pytest.raises(Refused): p.list_channels('ta')  # bad map first
    with pytest.raises(Upstream) as e:
        import tempfile
        d = tempfile.mkdtemp(); f = os.path.join(d, 'm.json')
        open(f, 'w').write('{"ta":["chA"]}')
        PostizProxy('http://127.0.0.1:1', KEY, f).list_channels('ta')
    assert KEY not in str(e.value)


def test_e_token_scan_negative_control(tmp_path):
    clean = tmp_path / 'clean'; clean.mkdir(); (clean / 'env').write_text('A=1\n')
    hits, unread = scan_for_token([str(clean)], KEY)
    assert hits == [] and unread == []
    planted = tmp_path / 'planted'; (planted / 'deep').mkdir(parents=True)
    (planted / 'deep' / '.env').write_text('POSTIZ_API_KEY=%s\n' % KEY)
    hits, _ = scan_for_token([str(planted)], KEY)
    assert hits == [str(planted / 'deep' / '.env')]  # the scanner CAN fail
    os.symlink(str(planted / 'deep' / '.env'), str(clean / 'lnk'))
    assert scan_for_token([str(clean)], KEY)[0] == []  # symlinks not followed
    with pytest.raises(ValueError): scan_for_token([str(clean)], 'x')


def test_delete_group_spanning_channels_needs_all_owned(px):
    p, _ = px
    # gx spans chA (ta) and chB (tb): neither tenant owns ALL of it, so both refused
    with pytest.raises(Refused): p.delete_post('ta', 'gx')
    with pytest.raises(Refused): p.delete_post('tb', 'gx')
    with pytest.raises(Refused): p.delete_post('ta', 'nope')
    assert not [l for l in _H.log if l[0] != 'GET']


def test_host_437_i_safe_types_draft_only(px):
    """Host 437 (i): _SAFE_TYPES allows ONLY 'draft'; 'schedule' is REFUSED without approval."""
    from services.postiz_proxy import _SAFE_TYPES
    p, _ = px
    assert tuple(_SAFE_TYPES) == ('draft',)
    # Negative control: schedule refused before upstream
    with pytest.raises(Refused):
        p.create_post('ta', _post('chA', 'schedule'))
    assert not [l for l in _H.log if l[0] == 'POST']
    # Positive control: draft passes
    assert p.create_post('ta', _post('chA', 'draft')) == {'ok': True}
    # Approved schedule passes only via explicit approval bridge flag
    assert p.create_post('ta', _post('chA', 'schedule'), approved=True) == {'ok': True}


def test_host_437_ii_global_and_per_tenant_kill_switches(px, tmp_path, monkeypatch):
    """Host 437 (ii) + 435 (c): global proxy.off, per-tenant <tenant>.off, and env overrides checked in _call."""
    p, _ = px
    g_off = tmp_path / 'proxy.off'
    t_off = tmp_path / 'ta.off'

    # Positive control: no kill switch -> POST & DELETE allowed
    assert p.create_post('ta', _post('chA', 'draft')) == {'ok': True}
    assert p.delete_post('ta', 'ga') == {'ok': True}
    _H.log.clear()

    # Global file kill switch -> POST and DELETE refused; GET list_channels still works
    g_off.write_text('paused by host\n', encoding='utf-8')
    assert [c['id'] for c in p.list_channels('ta')] == ['chA']
    with pytest.raises(Refused, match='global kill switch'):
        p.create_post('ta', _post('chA', 'draft'))
    with pytest.raises(Refused, match='global kill switch'):
        p.delete_post('ta', 'ga')
    with pytest.raises(Refused, match='global kill switch'):
        p.upload('ta', 'chA', 'img.png', 'AA==')
    assert not [l for l in _H.log if l[0] in ('POST', 'DELETE')]
    g_off.unlink()

    # Global env override POSTIZ_PROXY_OFF=1 -> POST and DELETE refused
    monkeypatch.setenv('POSTIZ_PROXY_OFF', '1')
    with pytest.raises(Refused, match='POSTIZ_PROXY_OFF'):
        p.create_post('ta', _post('chA', 'draft'))
    with pytest.raises(Refused, match='POSTIZ_PROXY_OFF'):
        p.delete_post('ta', 'ga')
    assert not [l for l in _H.log if l[0] in ('POST', 'DELETE')]
    monkeypatch.delenv('POSTIZ_PROXY_OFF')

    # Per-tenant file kill switch -> ta refused, tb STILL ALLOWED
    t_off.write_text('paused ta\n', encoding='utf-8')
    with pytest.raises(Refused, match='tenant ta'):
        p.create_post('ta', _post('chA', 'draft'))
    with pytest.raises(Refused, match='tenant ta'):
        p.delete_post('ta', 'ga')
    assert p.create_post('tb', _post('chB', 'draft')) == {'ok': True}
    t_off.unlink()

    # Per-tenant env override POSTIZ_PROXY_OFF_TA=1 -> ta refused, tb allowed
    monkeypatch.setenv('POSTIZ_PROXY_OFF_TA', '1')
    with pytest.raises(Refused, match='POSTIZ_PROXY_OFF_TA'):
        p.create_post('ta', _post('chA', 'draft'))
    assert p.create_post('tb', _post('chB', 'draft')) == {'ok': True}
    monkeypatch.delenv('POSTIZ_PROXY_OFF_TA')


def test_host_435_d_e_f_provenance_audit_and_stale_owner_map(px, tmp_path):
    """Host 435 (d) content provenance, (e) per-call audit log, (f) stale/symlink owner-map refused."""
    import time
    p, m = px
    audit_path = tmp_path / 'postiz-audit.jsonl'

    # (d) Cross-tenant provenance stamp refused loudly (top-level, nested, and kwarg)
    with pytest.raises(Refused, match='provenance'):
        p.create_post('ta', {**_post('chA', 'draft'), 'provenance': {'tenant': 'tb'}})
    with pytest.raises(Refused, match='provenance'):
        p.create_post('ta', _post('chA', 'draft'), content_tenant='tb')
    with pytest.raises(Refused, match='provenance'):
        p.create_post('ta', {**_post('chA', 'draft'), 'tenant': 'tb'})
    with pytest.raises(Refused, match='missing content provenance'):
        p.create_post('ta', _post('chA', 'draft'), require_provenance=True)
    assert not [l for l in _H.log if l[0] == 'POST']

    # Matching provenance stamp passes AND internal provenance key is stripped before upstream POST
    payload_ok = {**_post('chA', 'draft'), 'provenance': {'tenant': 'ta', 'source': 'soc-publisher'}}
    assert p.create_post('ta', payload_ok, content_tenant='ta', require_provenance=True) == {'ok': True}
    post_logs = [l for l in _H.log if l[0] == 'POST']
    assert len(post_logs) == 1
    sent_body = json.loads(post_logs[0][3].decode('utf-8'))
    assert 'provenance' not in sent_body

    # (e) Audit log recorded every refused + ok call with content_hash and ZERO secrets
    rows = [json.loads(line) for line in audit_path.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(rows) >= 5
    assert rows[-1]['result'] == 'ok'
    assert rows[-1]['tenant'] == 'ta'
    assert rows[-1]['channel_ids'] == ['chA']
    assert len(rows[-1]['content_hash']) == 64
    assert any(r['result'] == 'refused' and 'provenance' in r['reason'] for r in rows)
    assert KEY not in audit_path.read_text(encoding='utf-8')

    # (f) Stale owner-map mtime refused fail-closed
    old_ts = time.time() - (90000)
    os.utime(m, (old_ts, old_ts))
    with pytest.raises(Refused, match='stale'):
        p.list_channels('ta')
    now_ts = time.time()
    os.utime(m, (now_ts, now_ts))

    # (f) Stale sibling owner-map.meta.json as_of refused fail-closed
    meta = tmp_path / 'owner-map.meta.json'
    meta.write_text(json.dumps({'as_of': '2020-01-01T00:00:00Z'}), encoding='utf-8')
    with pytest.raises(Refused, match='meta stale'):
        p.list_channels('ta')
    meta.unlink()

    # (f) Symlink owner-map refused fail-closed
    sym = tmp_path / 'sym-owner-map.json'
    sym.symlink_to(m)
    p_sym = PostizProxy(p.base, KEY, str(sym), global_off_path=str(tmp_path / 'proxy.off'))
    with pytest.raises(Refused, match='symlink'):
        p_sym.list_channels('ta')


def test_host_433_connector_social_slice_fallback_and_stale_refusal(tmp_path, monkeypatch):
    """Host 433 (a) + 435 (a)(f): hub connector social card reads per-tenant Anchored slice without platform keys."""
    from datetime import datetime, timezone
    from flask import Flask
    from routes.hub_connectors import hub_connectors_bp, _state_social

    monkeypatch.delenv('POSTIZ_OWNER_MAP', raising=False)
    monkeypatch.delenv('POSTIZ_API_KEY', raising=False)

    db_all = tmp_path / 'allstate_db'
    (db_all / 'feed-inbound').mkdir(parents=True)
    now_iso = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    (db_all / 'feed-inbound' / 'social-channels.json').write_text(
        json.dumps({
            'schema': 'feed-inbound/1',
            'tenant': 'allstate',
            'source': 'host:postiz-owner-map',
            'as_of': now_iso,
            'channels': [{'id': 'cmx3he06f0001mr8n0xqb4dak', 'platform': 'facebook', 'name': 'Allstate Spray Foam', 'status': 'connected'}],
        }),
        encoding='utf-8',
    )

    app = Flask(__name__)
    app.register_blueprint(hub_connectors_bp)
    app.config['BIZ_DB_DIR'] = str(db_all)
    with app.app_context():
        st = _state_social('allstate')
        assert st['connected'] is True
        assert st['status'] == 'connected'
        assert st['account'] == 'Allstate Spray Foam'
        # Cross-tenant negative control: reading allstate's slice as danielle -> REFUSED
        st_x = _state_social('danielle')
        assert st_x['connected'] is False
        assert st_x['status'] == 'refused'

    # Stale slice negative control -> REFUSED
    (db_all / 'feed-inbound' / 'social-channels.json').write_text(
        json.dumps({
            'schema': 'feed-inbound/1',
            'tenant': 'allstate',
            'source': 'host:postiz-owner-map',
            'as_of': '2020-01-01T00:00:00Z',
            'channels': [{'id': 'cmx3he06f0001mr8n0xqb4dak', 'platform': 'facebook', 'status': 'connected'}],
        }),
        encoding='utf-8',
    )
    with app.app_context():
        st_stale = _state_social('allstate')
        assert st_stale['connected'] is False
        assert st_stale['status'] == 'refused'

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
    yield PostizProxy('http://127.0.0.1:%d' % srv.server_port, KEY, str(m)), m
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

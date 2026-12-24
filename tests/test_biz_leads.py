"""The core `lead` collection as a read-through to the platform lead system (services/biz/leads.py).

Cases come from the host ruling 2026-12-03 (client-backend design, end of section 15) and the design's
section 4.3 / 8 walls, not from the code:
  list (filters, paging), get, create (tagged lead_source, e.g. "permit"), patch (If-Match, status/notes),
  convert to contact + job (job carries lead_ref; lead marked upstream; idempotent);
  NEGATIVE controls: tenant A cannot get / patch / convert tenant B's lead; a platform that answers with
  another business's row is refused (our own wall, not only the platform's); an unknown or unset tenant is
  refused; a dev sandbox is refused; the lead system down / refusing / 5xx -> a clean 503, never a crash
  or an empty list; no lead is ever written into business.db; a request naming a tenant is refused and the
  lead system is never asked for that tenant.

The platform service (:6350) is a fake on loopback that behaves like the real one: it binds the caller to
one tenant (here by X-Tenant, the real one by source address) and answers 403 for any other, and every
query is WHERE tenant = <bound>. It holds leads for two tenants.
"""
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

OWNER = 'user_owner_a'
KEY_A = 'agent-key-tenant-a'
SBX_KEY = 'sbx-key-one-0123456789abcdef0123456789abcdef'
B = '/api/biz/v1'
SRC = {'channel': 'sms', 'ref': 'msg-1', 'confidence': 0.9, 'words': 'permit lead from the county list'}
AG = {'X-Agent-Key': KEY_A}
SECRET_PHONE = '602-555-0177'


class _Platform:
    """A fake lead system with the real one's scoping: bound tenant only, WHERE tenant = bound."""

    def __init__(self, bound='tenant-a'):
        self.bound, self.mode, self.calls = bound, 'ok', []
        self.leak = False                  # answer with tenant-b's row (a broken platform) to test OUR wall
        self.patch_fails = False
        self.rows, self.next_id = {}, 100
        self.lock = threading.Lock()
        plat = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _body(self):
                n = int(self.headers.get('Content-Length') or 0)
                return json.loads(self.rfile.read(n)) if n else {}

            def _gate(self, method):
                asked = self.headers.get('X-Tenant')
                plat.calls.append((method, self.path, asked))
                if plat.mode == 'refuse' or (asked and asked != plat.bound):
                    self._send(403, {'error': 'Tenant mismatch'})
                    return None
                if plat.mode == '500':
                    self._send(500, {'error': 'db down'})
                    return None
                if plat.mode == 'garbage':
                    data = b'<html>nginx</html>'
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return None
                return plat.bound

            def do_GET(self):
                t = self._gate('GET')
                if t is None:
                    return
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if u.path == '/api/leads':
                    rows = [r for r in plat.rows.values() if r['tenant'] == t or plat.leak]
                    if 'status' in q:
                        rows = [r for r in rows if r['status'] == q['status']]
                    if 'source_site' in q:
                        rows = [r for r in rows if r['source_site'] == q['source_site']]
                    rows.sort(key=lambda r: r['created_at'], reverse=True)
                    lim, off = int(q.get('limit', 500)), int(q.get('offset', 0))
                    page = rows[off:off + lim]
                    return self._send(200, {'leads': page, 'stats': {'total': len(rows)},
                                            'pagination': {'limit': lim, 'offset': off, 'returned': len(page),
                                                           'total': len(rows), 'has_more': off + len(page) < len(rows)}})
                if u.path.startswith('/api/leads/'):
                    r = plat.rows.get(u.path.rsplit('/', 1)[1])
                    if r is None or (r['tenant'] != t and not plat.leak):
                        return self._send(404, {'error': 'Lead not found'})
                    return self._send(200, r)
                self._send(404, {'error': 'nope'})

            def do_POST(self):
                t = self._gate('POST')
                if t is None:
                    return
                if urlparse(self.path).path != '/api/leads':
                    return self._send(404, {'error': 'nope'})
                d = self._body()
                with plat.lock:
                    plat.next_id += 1
                    rid = plat.next_id
                row = plat.add(t, rid, source_site=d.get('source_site') or 'unknown', name=d.get('name'),
                               phone=d.get('phone'), email=d.get('email'), message=d.get('message'),
                               service_type=d.get('service_type'), address=d.get('address'),
                               status=d.get('status') or 'new', notes=d.get('notes'),
                               form_type=d.get('form_type'), raw_data=d.get('raw_data') or {})
                self._send(201, row)

            def do_PATCH(self):
                t = self._gate('PATCH')
                if t is None:
                    return
                if plat.patch_fails:
                    return self._send(500, {'error': 'write failed'})
                r = plat.rows.get(urlparse(self.path).path.rsplit('/', 1)[1])
                if r is None or r['tenant'] != t:          # UPDATE ... WHERE id = $1 AND tenant = $bound
                    return self._send(404, {'error': 'Lead not found'})
                d = self._body()
                if not d.get('status') and 'notes' not in d:
                    return self._send(400, {'error': 'Nothing to update'})
                if d.get('status'):
                    r['status'] = d['status']
                if 'notes' in d:
                    r['notes'] = d['notes']
                plat.tick += 1
                r['updated_at'] = f'2026-12-03T10:{plat.tick // 60:02d}:{plat.tick % 60:02d}.000Z'
                self._send(200, r)

        self.tick = 0
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.url = f'http://127.0.0.1:{self.srv.server_address[1]}'
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def add(self, tenant, rid, **kw):
        ts = f'2026-12-0{1 + rid % 3}T0{rid % 10}:00:00.000Z'
        row = {'id': rid, 'tenant': tenant, 'source_site': 'example-a.com', 'form_type': 'quote', 'name': None,
               'email': None, 'phone': None, 'company': None, 'business_name': None, 'address': None,
               'service_type': None, 'message': None, 'status': 'new', 'notes': None,
               'created_at': ts, 'updated_at': ts, 'raw_data': {}, 'extra_fields': {}}
        row.update(kw)
        self.rows[str(rid)] = row
        return row

    def sent(self, method):
        return [c for c in self.calls if c[0] == method]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _closed_port_url():
    import socket
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return f'http://127.0.0.1:{port}'


# ── fixtures ────────────────────────────────────────────────────────────────
@pytest.fixture()
def platform():
    p = _Platform()
    p.add('tenant-a', 1, name='Alice Attic', phone=SECRET_PHONE, service_type='Attic insulation',
          message='Attic in Mesa, 1200 sq ft', address='12 Elm St, Mesa')
    p.add('tenant-a', 2, name='Bob Basement', status='contacted', source_site='permit')
    p.add('tenant-a', 3, name='Carol Crawl', status='proposal')
    p.add('tenant-b', 50, name='Other Business Customer', phone='480-555-0999', message='tenant-b only')
    yield p
    p.close()


@pytest.fixture()
def env(tmp_path, monkeypatch, platform):
    db = tmp_path / 'clients' / 'tenant-a' / 'db'
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', KEY_A)
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    monkeypatch.setenv('BIZ_DB_DIR', str(db))
    monkeypatch.setenv('BIZ_PLATFORM_API_URL', platform.url)
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    return db


def _make_client():
    from app import create_app
    from routes.biz import biz_bp, jb_sdk_bp
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    app.register_blueprint(biz_bp)
    app.register_blueprint(jb_sdk_bp)
    return app, app.test_client()


@pytest.fixture()
def app_client(env):
    app, client = _make_client()
    yield app, client
    for store in list(app.extensions.get('biz', {}).values()):
        if hasattr(store, 'close'):
            store.close()


@pytest.fixture()
def client(app_client):
    return app_client[1]


@pytest.fixture()
def store(app_client):
    app, client = app_client
    client.get(f'{B}/health', headers=AG)
    return app.extensions['biz']['store']


@pytest.fixture()
def owner(monkeypatch):
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok')
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: OWNER)


def _lead_rows_in_db(db_dir):
    """Every place a lead could have been copied to: lead records, and the secret phone anywhere in the db."""
    conn = sqlite3.connect(str(db_dir / 'business.db'))
    try:
        n = conn.execute("SELECT COUNT(*) FROM records WHERE collection = 'lead'").fetchone()[0]
        hits = 0
        for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            for row in conn.execute(f'SELECT * FROM "{t}"').fetchall():
                hits += sum(1 for v in row if isinstance(v, str) and SECRET_PHONE in v)
        return n, hits
    finally:
        conn.close()


# ── positive controls ────────────────────────────────────────────────────────
def test_list_reads_through_for_this_tenant_only(client, owner, platform):
    r = client.get(f'{B}/lead')
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert [x['id'] for x in body['records']] == ['2', '1', '3']            # newest first
    assert body['read_through'] == 'platform-leads' and body['total'] == 3
    assert all(x['collection'] == 'lead' for x in body['records'])
    assert 'Other Business Customer' not in r.get_data(as_text=True)
    assert all(c[2] == 'tenant-a' for c in platform.calls)
    one = next(x for x in body['records'] if x['id'] == '1')
    assert one['data']['phone'] == SECRET_PHONE and one['data']['service'] == 'Attic insulation'
    assert one['data']['description'] == 'Attic in Mesa, 1200 sq ft' and one['data']['status'] == 'new'
    assert one['lead_ref'] == 'platform-leads:1' and isinstance(one['version'], int) and one['version'] > 0


def test_list_filters_and_paging(client, owner, platform):
    r = client.get(f'{B}/lead', query_string={'where': json.dumps({'status': 'quoted'})})
    assert [x['id'] for x in r.get_json()['records']] == ['3']             # platform 'proposal' == biz 'quoted'
    assert r.get_json()['records'][0]['data']['status'] == 'quoted'
    assert ('GET', '/api/leads?status=proposal&exclude_test=true&limit=50&offset=0', 'tenant-a') in platform.calls
    r = client.get(f'{B}/lead', query_string={'where': json.dumps({'lead_source': 'permit'})})
    assert [x['id'] for x in r.get_json()['records']] == ['2']
    p1 = client.get(f'{B}/lead', query_string={'limit': 2}).get_json()
    assert len(p1['records']) == 2 and p1['next_cursor'] == '2'
    p2 = client.get(f'{B}/lead', query_string={'limit': 2, 'cursor': p1['next_cursor']}).get_json()
    assert len(p2['records']) == 1 and p2['next_cursor'] is None
    assert {x['id'] for x in p1['records'] + p2['records']} == {'1', '2', '3'}
    bad = client.get(f'{B}/lead', query_string={'where': json.dumps({'name': 'Alice'})})
    assert bad.status_code == 400 and bad.get_json()['code'] == 'bad_query'


def test_get_one(client, owner):
    r = client.get(f'{B}/lead/1')
    assert r.status_code == 200 and r.get_json()['data']['name'] == 'Alice Attic'
    assert client.get(f'{B}/lead/999').status_code == 404
    assert client.get(f'{B}/lead/not-a-number').status_code == 404


def test_agent_creates_a_permit_lead_tagged_upstream(client, platform, env):
    r = client.post(f'{B}/lead', headers=AG, json={'source': SRC, 'data': {
        'lead_source': 'permit', 'name': 'Dan Permit', 'address': '9 Oak Ave, Tempe',
        'description': 'Permit 2026-1234: new build, 2400 sq ft', 'service': 'New construction'}})
    assert r.status_code == 201, r.get_json()
    rec = r.get_json()
    assert rec['data']['lead_source'] == 'permit' and rec['data']['status'] == 'new'
    row = platform.rows[rec['id']]
    assert row['tenant'] == 'tenant-a' and row['source_site'] == 'permit' and row['form_type'] == 'biz-api'
    assert row['raw_data']['by'] == 'agent:tenant-a' and row['raw_data']['source'] == {'channel': 'sms', 'ref': 'msg-1'}
    assert platform.sent('POST')[-1][2] == 'tenant-a'
    n, _ = _lead_rows_in_db(env)
    assert n == 0


def test_create_needs_a_source_tag_and_refuses_domains_and_read_only_fields(client, owner, platform):
    assert client.post(f'{B}/lead', json={'data': {'name': 'X'}}).get_json()['code'] == 'validation_failed'
    r = client.post(f'{B}/lead', json={'data': {'name': 'X', 'lead_source': 'otherbusiness.com'}})
    assert r.status_code == 422                       # a domain is web-form intake's, never typed here
    r = client.post(f'{B}/lead', json={'data': {'name': 'X', 'lead_source': 'phone call', 'job_number': '1'}})
    assert r.status_code == 422 and r.get_json()['code'] == 'lead_field_read_only'
    r = client.post(f'{B}/lead', json={'data': {'lead_source': 'permit'}})
    assert r.status_code == 422                       # nothing to call the lead by
    assert not platform.sent('POST')


def test_agent_write_without_source_is_422(client, platform):
    r = client.post(f'{B}/lead', headers=AG, json={'data': {'name': 'X', 'lead_source': 'permit'}})
    assert r.status_code == 422 and not platform.sent('POST')


def test_patch_status_and_notes_with_if_match(client, owner, platform):
    cur = client.get(f'{B}/lead/1').get_json()
    assert client.patch(f'{B}/lead/1', json={'data': {'status': 'contacted'}}).status_code == 428
    r = client.patch(f'{B}/lead/1', json={'data': {'status': 'quoted', 'notes': 'Called, sent quote'}},
                     headers={'If-Match': str(cur['version'])})
    assert r.status_code == 200, r.get_json()
    assert platform.rows['1']['status'] == 'proposal' and platform.rows['1']['notes'] == 'Called, sent quote'
    assert r.get_json()['data']['status'] == 'quoted' and r.get_json()['version'] != cur['version']
    stale = client.patch(f'{B}/lead/1', json={'data': {'status': 'won'}}, headers={'If-Match': str(cur['version'])})
    assert stale.status_code == 409 and stale.get_json()['code'] == 'version_conflict'
    assert platform.rows['1']['status'] == 'proposal'
    v = r.get_json()['version']
    ro = client.patch(f'{B}/lead/1', json={'data': {'phone': '1'}}, headers={'If-Match': str(v)})
    assert ro.status_code == 422 and ro.get_json()['code'] == 'lead_field_read_only'
    blank = client.patch(f'{B}/lead/1', json={'data': {'notes': ''}}, headers={'If-Match': str(v)})
    assert blank.status_code == 200 and blank.get_json().get('unchanged') and platform.rows['1']['notes']
    bad = client.patch(f'{B}/lead/1', json={'data': {'status': 'converted'}}, headers={'If-Match': str(v)})
    assert bad.status_code == 422


def test_convert_makes_contact_and_job_here_and_marks_the_lead(client, owner, platform, store):
    r = client.post(f'{B}/lead/1/convert', json={'job': {'status': 'quoted'}, 'lead_status': 'won'})
    assert r.status_code == 201, r.get_json()
    out = r.get_json()
    assert out['lead_marked'] is True and out['already'] is False
    c, j = out['contact'], out['job']
    assert c['data']['name'] == 'Alice Attic' and c['data']['phone'] == SECRET_PHONE
    assert c['data']['lead_ref'] == 'platform-leads:1'
    assert j['data']['lead_ref'] == 'platform-leads:1' and j['data']['contact_id'] == c['id']
    assert j['data']['title'] == 'Attic insulation' and j['data']['status'] == 'quoted'
    assert platform.rows['1']['status'] == 'won' and j['id'] in platform.rows['1']['notes']
    assert out['lead']['converted']['job_id'] == j['id']
    lead = client.get(f'{B}/lead/1').get_json()
    assert lead['converted']['contact_id'] == c['id']
    # idempotent: the second call creates nothing and sends nothing new
    patches = len(platform.sent('PATCH'))
    again = client.post(f'{B}/lead/1/convert', json={})
    assert again.status_code == 200 and again.get_json()['already'] is True
    assert again.get_json()['job']['id'] == j['id'] and len(platform.sent('PATCH')) == patches
    assert store.aggregate('job')['count'] == 1 and store.aggregate('contact')['count'] == 1


def test_convert_takes_the_next_job_number_when_the_business_uses_the_counter(client, owner, store):
    client.post(f'{B}/counters/job_number/next', json={'prefix': '26', 'pad': 3})
    out = client.post(f'{B}/lead/2/convert', json={}).get_json()
    assert out['job']['data']['job_number'] == '26002'
    assert client.get(f'{B}/lead/2').get_json()['data']['job_number'] == '26002'


def test_convert_links_an_existing_contact(client, owner, store):
    c = client.post(f'{B}/contact', json={'data': {'name': 'Bob B. (existing)'}}).get_json()
    out = client.post(f'{B}/lead/2/convert', json={'contact_id': c['id']}).get_json()
    assert out['job']['data']['contact_id'] == c['id'] and store.aggregate('contact')['count'] == 1


def test_convert_upstream_mark_failure_is_retryable_and_creates_nothing_twice(client, owner, platform, store):
    platform.patch_fails = True
    r = client.post(f'{B}/lead/1/convert', json={})
    assert r.status_code == 503 and r.get_json()['code'] == 'lead_mark_failed'
    assert r.get_json()['job']['id'] and not platform.rows['1']['notes']
    platform.patch_fails = False
    r2 = client.post(f'{B}/lead/1/convert', json={})
    assert r2.status_code == 200 and r2.get_json()['lead_marked'] is True
    assert store.aggregate('job')['count'] == 1 and store.aggregate('contact')['count'] == 1
    assert r2.get_json()['job']['id'] in platform.rows['1']['notes']


def test_reconvert_after_the_job_was_archived_returns_that_job_and_makes_nothing(client, owner, platform, store):
    first = client.post(f'{B}/lead/1/convert', json={}).get_json()
    job_id = first['job']['id']
    assert client.post(f'{B}/job/{job_id}/archive', json={}).status_code == 200
    with store._read() as conn:
        rows_before = conn.execute('SELECT COUNT(*) FROM records').fetchone()[0]
    again = client.post(f'{B}/lead/1/convert', json={})
    assert again.status_code == 200, again.get_json()
    assert again.get_json()['already'] is True and again.get_json()['job']['id'] == job_id
    with store._read() as conn:
        assert conn.execute('SELECT COUNT(*) FROM records').fetchone()[0] == rows_before
        assert conn.execute("SELECT COUNT(*) FROM records WHERE collection = 'job'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM records WHERE collection = 'contact'").fetchone()[0] == 1


def test_two_connections_converting_the_same_lead_at_once_make_one_job(store, env, platform, monkeypatch):
    """Two stores on the same business.db (own pools = own connections, as two gunicorn workers have), both past
    the first lookup before either writes: the write lock + the re-check under it leave exactly one job."""
    from services.biz import leads
    from services.biz.store import BizStore
    other = BizStore(store.db_dir, store.tenant)
    real, gate, seen = leads._job_for, threading.Barrier(2, timeout=20), threading.local()

    def racing(conn, ref):
        row = real(conn, ref)
        if not getattr(seen, 'passed', False):      # each worker's FIRST lookup (outside the lock) waits for the other
            seen.passed = True
            gate.wait()
        return row
    monkeypatch.setattr(leads, '_job_for', racing)
    out, errs = [], []

    def worker(s):
        try:
            out.append(leads.convert_lead(s, '1', {}, by='clerk:user_owner_a'))
        except Exception as e:      # pragma: no cover - a failure shows up in errs
            errs.append(e)
    ts = [threading.Thread(target=worker, args=(s,)) for s in (store, other)]
    try:
        [t.start() for t in ts]
        [t.join(30) for t in ts]
    finally:
        other.close()
    assert not errs, errs
    assert sorted(st for st, _ in out) == [200, 201]
    assert len({r['job']['id'] for _, r in out}) == 1
    with store._read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM records WHERE collection = 'job'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM records WHERE collection = 'contact'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM activity WHERE type = 'lead_converted'").fetchone()[0] == 1


def test_convert_writes_contact_and_job_together_or_not_at_all(client, owner, platform, store):
    r = client.post(f'{B}/lead/1/convert', json={'job': {'status': 'not-a-status'}})
    assert r.status_code == 422
    assert store.aggregate('contact')['count'] == 0 and store.aggregate('job')['count'] == 0
    assert not platform.sent('PATCH')


# ── negative controls: jail cells ────────────────────────────────────────────
def test_tenant_a_cannot_get_patch_or_convert_tenant_b_lead(client, owner, platform, store):
    assert client.get(f'{B}/lead/50').status_code == 404
    r = client.patch(f'{B}/lead/50', json={'data': {'status': 'spam'}}, headers={'If-Match': '1'})
    assert r.status_code == 404
    r = client.post(f'{B}/lead/50/convert', json={})
    assert r.status_code == 404
    assert platform.rows['50']['status'] == 'new' and platform.rows['50']['notes'] is None
    assert not platform.sent('PATCH')
    assert store.aggregate('job')['count'] == 0 and store.aggregate('contact')['count'] == 0


def test_a_platform_that_leaks_another_business_row_is_refused(client, owner, platform, store):
    platform.leak = True                 # the platform's own wall broken: OUR wall must still hold
    r = client.get(f'{B}/lead')
    assert r.status_code == 503 and r.get_json()['code'] == 'lead_system_wrong_business'
    assert 'Other Business Customer' not in r.get_data(as_text=True)
    g = client.get(f'{B}/lead/50')
    assert g.status_code == 404 and 'Other Business Customer' not in g.get_data(as_text=True)
    assert client.patch(f'{B}/lead/50', json={'data': {'status': 'spam'}}, headers={'If-Match': '1'}).status_code == 404
    assert client.post(f'{B}/lead/50/convert', json={}).status_code == 404
    assert not platform.sent('PATCH') and platform.rows['50']['status'] == 'new'
    assert store.aggregate('contact')['count'] == 0


def test_request_naming_a_tenant_is_refused_and_never_asked(client, owner, platform):
    for kw in ({'query_string': {'tenant': 'tenant-b'}}, {'headers': {'X-Tenant': 'tenant-b'}}):
        assert client.get(f'{B}/lead', **kw).status_code == 400
    r = client.post(f'{B}/lead', json={'tenant': 'tenant-b', 'data': {'name': 'X', 'lead_source': 'permit'}})
    assert r.status_code == 400
    assert not any(c[2] == 'tenant-b' for c in platform.calls)


def test_unset_tenant_is_refused(monkeypatch, store, platform):
    from services.biz import leads
    from services.biz.schema import SchemaError
    monkeypatch.delenv('JAMBOT_TENANT', raising=False)
    with pytest.raises(SchemaError) as e:
        leads.list_leads(store)
    assert e.value.status == 503 and e.value.code == 'biz_tenant_unset'
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-b')                     # a store that is not this server's
    with pytest.raises(SchemaError) as e:
        leads.get_lead(store, '50')
    assert e.value.status == 403 and e.value.code == 'tenant_mismatch'
    assert not platform.calls


def test_unknown_tenant_refused_by_the_lead_system_is_a_clean_503(client, owner, platform):
    platform.bound = 'someone-else'      # the platform does not know this container as tenant-a
    for r in (client.get(f'{B}/lead'), client.get(f'{B}/lead/1'),
              client.post(f'{B}/lead', json={'data': {'name': 'X', 'lead_source': 'permit'}})):
        assert r.status_code == 503 and r.get_json()['code'] == 'lead_system_refused'


def test_dev_sandbox_never_reads_the_real_leads(monkeypatch, env, platform):
    monkeypatch.setenv('BIZ_SANDBOXES', 'one')
    monkeypatch.setenv('BIZ_SANDBOX_KEY_ONE', SBX_KEY)
    app, client = _make_client()
    try:
        h = {'X-Agent-Key': SBX_KEY}
        for r in (client.get(f'{B}/lead', headers=h), client.get(f'{B}/lead/1', headers=h),
                  client.post(f'{B}/lead', headers=h, json={'source': SRC, 'data': {'name': 'X', 'lead_source': 'permit'}}),
                  client.post(f'{B}/lead/1/convert', headers=h, json={'source': SRC})):
            assert r.status_code == 409 and r.get_json()['code'] == 'read_through_not_in_sandbox'
        # second wall: the sandbox's store itself (tenant-a-sbx-one) is refused even if the route forgot to say so
        from services.biz import leads
        from services.biz.schema import SchemaError
        sbx_store = app.extensions['biz']['sandbox:one']
        assert sbx_store.tenant == 'tenant-a-sbx-one'
        with pytest.raises(SchemaError) as e:
            leads.list_leads(sbx_store, sandbox=None)
        assert e.value.code == 'read_through_not_in_sandbox'
        assert not platform.calls
    finally:
        for s in list(app.extensions.get('biz', {}).values()):
            if hasattr(s, 'close'):
                s.close()


# ── negative controls: upstream trouble ──────────────────────────────────────
@pytest.mark.parametrize('mode,code', [('500', 'lead_system_error'), ('garbage', 'lead_system_bad_answer'),
                                       ('refuse', 'lead_system_refused')])
def test_upstream_trouble_is_a_clean_503(client, owner, platform, mode, code):
    platform.mode = mode
    for r in (client.get(f'{B}/lead'), client.get(f'{B}/lead/1'),
              client.post(f'{B}/lead', json={'data': {'name': 'X', 'lead_source': 'permit'}}),
              client.post(f'{B}/lead/1/convert', json={})):
        assert r.status_code == 503 and r.get_json()['code'] == code, (r.status_code, r.get_json())


def test_upstream_down_is_a_clean_503_not_an_empty_list(client, owner, monkeypatch, store):
    monkeypatch.setenv('BIZ_PLATFORM_API_URL', _closed_port_url())
    r = client.get(f'{B}/lead')
    assert r.status_code == 503 and r.get_json()['code'] == 'lead_system_unreachable'
    assert 'records' not in r.get_json()
    r = client.post(f'{B}/lead/1/convert', json={})
    assert r.status_code == 503 and store.aggregate('job')['count'] == 0
    monkeypatch.setenv('BIZ_PLATFORM_API_URL', 'off')
    assert client.get(f'{B}/lead').get_json()['code'] == 'lead_system_not_connected'


# ── negative controls: nothing is copied ─────────────────────────────────────
def test_no_lead_is_ever_written_into_business_db(client, owner, platform, env, store):
    client.get(f'{B}/lead')
    v = client.get(f'{B}/lead/1').get_json()['version']
    client.patch(f'{B}/lead/1', json={'data': {'notes': 'x'}}, headers={'If-Match': str(v)})
    client.post(f'{B}/lead', json={'data': {'name': 'Y', 'phone': SECRET_PHONE, 'lead_source': 'permit'}})
    n, hits = _lead_rows_in_db(env)
    assert n == 0 and hits == 0


def test_the_generic_store_never_stores_or_creates_a_lead(store, platform):
    from services.biz.schema import SchemaError
    for call in (lambda: store.create('lead', {'name': 'x'}, by='system'),
                 lambda: store.list('lead'), lambda: store.get('lead', '1'),
                 lambda: store.update('lead', '1', {'status': 'won'}, expected_version=1, by='system'),
                 lambda: store.aggregate('lead')):
        with pytest.raises(SchemaError) as e:
            call()
        assert e.value.code == 'read_through_collection'
    assert not platform.calls


def test_archive_timeline_and_confirm_are_refused_for_leads(client, owner, platform):
    for r in (client.post(f'{B}/lead/1/archive', json={}), client.get(f'{B}/lead/1/timeline'),
              client.post(f'{B}/lead/1/confirm', json={'fields': ['name']})):
        assert r.status_code == 409 and r.get_json()['code'] == 'read_through_collection'
    assert not platform.sent('PATCH')


# ── Spam folder: "Not spam" recover (spam -> new only, tenant-scoped, audited, idempotent) ──
def _spam(platform, rid=60, tenant='tenant-a'):
    return platform.add(tenant, rid, name='Caught Person', email='caught@example.com', phone='480-555-0111',
                        message='We can rank you first on Google', status='spam', form_type='contact',
                        extra_fields={'_spam_screen': {'at': 'x', 'pattern': 'seo-optim'}})


def _audit(env):
    """The audit rows (who, when, which lead) the recover wrote into this business's own activity log."""
    conn = sqlite3.connect(str(env / 'business.db'))
    try:
        return conn.execute("SELECT record_id, by, at, diff FROM activity WHERE type = 'lead_recovered_from_spam'").fetchall()
    finally:
        conn.close()


def test_spam_folder_list_carries_everything_caught_and_the_reason(client, owner, platform):
    _spam(platform)
    r = client.get(f'{B}/lead?where=' + json.dumps({'status': 'spam'}))
    assert r.status_code == 200
    recs = r.get_json()['records']
    assert [x['id'] for x in recs] == ['60']
    d = recs[0]['data']
    assert (d['name'], d['email'], d['phone'], d['description']) == ('Caught Person', 'caught@example.com', '480-555-0111', 'We can rank you first on Google')
    assert d['form_type'] == 'contact' and d['spam_reason'] == 'seo-optim' and d['lead_source'] == 'example-a.com'
    # non-spam leads never carry the spam extras
    assert 'spam_reason' not in client.get(f'{B}/lead/1').get_json()['data']


def test_not_spam_recovers_to_new_audits_and_shows_in_leads(client, owner, platform, store, env):
    _spam(platform)
    r = client.post(f'{B}/lead/60/not-spam', json={})
    assert r.status_code == 200 and r.get_json()['recovered'] is True
    assert platform.rows['60']['status'] == 'new'
    assert '60' in [x['id'] for x in client.get(f'{B}/lead?where=' + json.dumps({'status': 'new'})).get_json()['records']]
    assert '60' not in [x['id'] for x in client.get(f'{B}/lead?where=' + json.dumps({'status': 'spam'})).get_json()['records']]
    rows = _audit(env)
    assert len(rows) == 1 and rows[0][0] == '60' and rows[0][1] and rows[0][2]      # which lead, who, when
    assert 'caught@example.com' not in json.dumps(rows) and 'Caught Person' not in json.dumps(rows)   # no lead content


def test_not_spam_is_idempotent_and_never_touches_a_non_spam_lead(client, owner, platform, store, env):
    _spam(platform)
    assert client.post(f'{B}/lead/60/not-spam', json={}).get_json()['recovered'] is True
    n = len(platform.sent('PATCH'))
    again = client.post(f'{B}/lead/60/not-spam', json={})
    assert again.status_code == 200 and again.get_json() == dict(again.get_json(), recovered=False, already=True)
    assert len(platform.sent('PATCH')) == n and len(_audit(env)) == 1
    # a contacted lead is left exactly as it was
    r = client.post(f'{B}/lead/2/not-spam', json={})
    assert r.status_code == 200 and r.get_json()['recovered'] is False
    assert platform.rows['2']['status'] == 'contacted' and len(platform.sent('PATCH')) == n


def test_not_spam_cannot_reach_another_business_lead(client, owner, platform):
    _spam(platform, rid=70, tenant='tenant-b')
    assert client.post(f'{B}/lead/70/not-spam', json={}).status_code == 404
    assert platform.rows['70']['status'] == 'spam' and not platform.sent('PATCH')
    platform.leak = True
    assert client.post(f'{B}/lead/70/not-spam', json={}).status_code == 404
    assert platform.rows['70']['status'] == 'spam' and not platform.sent('PATCH')
    assert client.post(f'{B}/lead/60/not-spam?tenant=tenant-b', json={}).status_code == 400


# ── the same Save twice (idempotency key) ─────────────────────────────────────
def _save(client, key='lead-key-0001', name='Dan Twice'):
    return client.post(f'{B}/lead', json={'idem': key, 'data': {'lead_source': 'phone call', 'name': name}})


def test_the_same_key_sends_one_lead(client, owner, platform):
    first, again = _save(client), _save(client)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.get_json()['id'] == first.get_json()['id'] and again.get_json()['replayed'] is True
    assert len(platform.sent('POST')) == 1
    other = _save(client, name='Somebody Else')
    assert (other.status_code, other.get_json()['code']) == (409, 'idem_reused')
    assert len(platform.sent('POST')) == 1


def test_a_lead_whose_answer_was_lost_is_not_sent_again(client, owner, platform):
    platform.mode = '500'
    assert _save(client).status_code == 503
    platform.mode = 'ok'
    again = _save(client)
    assert (again.status_code, again.get_json()['code']) == (409, 'maybe_saved')
    assert len(platform.sent('POST')) == 1


def test_a_lead_that_was_refused_may_be_sent_again(client, owner, platform):
    platform.mode = 'refuse'
    assert _save(client).get_json()['code'] == 'lead_system_refused'
    platform.mode = 'ok'
    assert _save(client).status_code == 201

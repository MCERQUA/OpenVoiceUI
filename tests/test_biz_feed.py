"""The client feed: /api/biz/v1/feed (routes/biz_feed.py, services/biz/feed.py). Feed app phase 2, steps 1-2.

Cases come from the feed app design (sections 2, 5, 8, 9) and the client-backend design section 8, not
from the code: the card contract, owner-only actions with If-Match and an idempotency key, no DELETE,
no browser storage, the read-through sources (own activity, course, own manifest; social / promises /
deliverables say "not connected"), and control N10: a tenant can never read or write another tenant's
feed.

N10 runs two "containers" side by side (tenant-a and tenant-b): each its own db dir, agent key, Clerk
allowlist and canvas manifest, exactly what two OVU containers differ by. Sessions are REAL RS256 JWTs
verified by services/auth.py against a test JWKS (no verify stub), so the allowlist that separates two
businesses' owners is the production code. The platform service (:6350) is a fake on loopback that
answers per X-Tenant like the real caller binding, and can be told to misbind (answer for tenant-b
whatever it is asked: the 2026-09-24 class of bug).

Card ids are computed here from the design's formula (section 2), never imported from the code.
"""
import contextlib
import hashlib
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

B = '/api/biz/v1'
NOW = datetime.now(timezone.utc)
SRC = {'channel': 'sms', 'ref': 'msg-1', 'confidence': 0.9, 'words': 'feed test'}
OWNER = {'tenant-a': 'user_owner_a', 'tenant-b': 'user_owner_b'}
KEY = {'tenant-a': 'agent-key-tenant-a-0123456789', 'tenant-b': 'agent-key-tenant-b-0123456789'}
ITEM = 'm1.gbp.claim'               # the SAME curriculum item id exists in every business's course


def cid(stype, ref):
    """Design section 2: id = "c-<sha1(source.type + source.ref)[:10]>"."""
    return 'c-' + hashlib.sha1((stype + ref).encode()).hexdigest()[:10]


def _iso(dt):
    return dt.isoformat(timespec='seconds').replace('+00:00', 'Z')


# ── a Clerk instance of our own: RS256 keys + real verification in services/auth.py ─────────────
@pytest.fixture(scope='module')
def clerk():
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key()))

    def tok(sub, key=None):
        return jwt.encode({'sub': sub, 'iat': int(time.time()), 'exp': int(time.time()) + 300},
                          key or priv, algorithm='RS256')
    def tok_exp(sub):
        return jwt.encode({'sub': sub, 'iat': int(time.time()) - 600, 'exp': int(time.time()) - 300},
                          priv, algorithm='RS256')
    return {'jwk': jwk, 'tok': tok, 'forged': lambda sub: tok(sub, other), 'tok_exp': tok_exp}


# ── a fake platform service: answers for the tenant asked (caller binding), or misbinds on demand ─
class _Platform:
    def __init__(self):
        self.calls, self.mode = [], 'ok'
        self.items = {t: {'status': 'awaiting_client', 'updated_at': _iso(NOW - timedelta(hours=2))}
                      for t in OWNER}
        self.other = {t: {'status': 'awaiting_client', 'updated_at': _iso(NOW - timedelta(hours=2))} for t in OWNER}
        plat = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _asked(self):
                return self.headers.get('X-Tenant')

            def do_GET(self):
                asked = self._asked()
                plat.calls.append(('GET', self.path, asked, self.headers.get('Authorization')))
                if not self.path.startswith('/api/course/state'):
                    return self._send(404, {'error': 'nope'})
                answer_for = 'tenant-b' if plat.mode == 'misbind' else asked
                if answer_for not in OWNER:
                    return self._send(403, {'error': 'Tenant mismatch'})
                st = plat.items[answer_for]
                named = None if plat.mode == 'nameless' else answer_for
                self._send(200, {'tenant': named, 'modules': [{'id': 'm1', 'items': [
                    {'id': ITEM, 'client_title': f'Claim your Google profile ({answer_for} secret title)',
                     'why': 'So customers find you.', 'state': dict(st)},
                    {'id': 'm1.done.recent', 'client_title': 'Logo uploaded',
                     'state': {'status': 'done', 'updated_at': _iso(NOW - timedelta(hours=1))}},
                    {'id': 'm1.locked', 'client_title': 'Later step', 'state': {'status': 'locked'}},
                    {'id': 'm1.other', 'client_title': 'Another step', 'state': dict(plat.other[answer_for])},
                ]}]})

            def do_POST(self):
                asked = self._asked()
                n = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(n) or b'{}')
                plat.calls.append(('POST', self.path, asked, self.headers.get('Authorization'), body))
                if not self.path.startswith('/api/course/confirm'):
                    return self._send(404, {'error': 'nope'})
                if not (self.headers.get('Authorization') or '').startswith('Bearer '):
                    return self._send(401, {'error': 'auth required'})
                if asked not in OWNER:
                    return self._send(400, {'error': 'Invalid tenant'})
                if body.get('item_id') == 'm1.other':
                    plat.other[asked]['status'] = 'awaiting_verify'
                    return self._send(200, {'ok': True, 'item_id': 'm1.other', 'status': 'awaiting_verify',
                                            'changed': True})
                st = plat.items[asked]
                if body.get('item_id') != ITEM:
                    return self._send(404, {'error': 'unknown item'})
                if st['status'] != 'awaiting_client':
                    return self._send(409, {'error': 'not confirmable', 'status': st['status']})
                st['status'] = 'awaiting_verify'
                self._send(200, {'ok': True, 'item_id': ITEM, 'status': 'awaiting_verify', 'changed': True})

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.url = f'http://127.0.0.1:{self.srv.server_address[1]}'
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def confirms(self):
        return [c for c in self.calls if c[0] == 'POST']

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture()
def platform():
    p = _Platform()
    yield p
    p.close()


# ── two containers ──────────────────────────────────────────────────────────────────────────────
class Container:
    """One OVU container: its own env, Clerk allowlist and manifest. Every call runs inside them."""

    def __init__(self, tenant, root, platform, clerk):
        self.tenant, self.platform, self.clerk = tenant, platform, clerk
        self.db_dir = root / tenant / 'db'
        self.manifest = root / tenant / 'canvas-manifest.json'
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        self.manifest.write_text(json.dumps({'version': 1, 'pages': {
            f'{tenant}-quote-tool': {'id': f'{tenant}-quote-tool', 'filename': f'{tenant}-quote-tool.html',
                                     'display_name': f'Quote tool for {tenant}', 'created': _iso(NOW - timedelta(hours=3)),
                                     'modified': _iso(NOW - timedelta(hours=3))}}}))
        self.env = {'CLERK_PUBLISHABLE_KEY': 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk',
                    'AGENT_API_KEY': KEY[tenant], 'JAMBOT_TENANT': tenant, 'BIZ_DB_DIR': str(self.db_dir),
                    'BIZ_PLATFORM_API_URL': platform.url, 'ALLOWED_USER_IDS': OWNER[tenant],
                    'BIZ_OWNER_USER_ID': OWNER[tenant]}
        with self.inside():
            from app import create_app
            from routes.biz import biz_bp, jb_sdk_bp
            self.app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
            self.app.register_blueprint(biz_bp)
            self.app.register_blueprint(jb_sdk_bp)
            self.client = self.app.test_client()

    @contextlib.contextmanager
    def inside(self):
        import routes.canvas as canvas
        import services.auth as auth
        from services.biz import hub
        saved_env = {k: os.environ.get(k) for k in list(self.env) + ['OVUI_DB_PATH', 'CANVAS_REQUIRE_AUTH',
                                                                     'BIZ_SANDBOXES']}
        saved = (auth._ALLOWED_USER_IDS, auth._CLERK_CONFIGURED, dict(auth._jwks_cache), canvas.CANVAS_MANIFEST_PATH)
        os.environ.update(self.env)
        for k in ('OVUI_DB_PATH', 'CANVAS_REQUIRE_AUTH', 'BIZ_SANDBOXES'):
            os.environ.pop(k, None)
        auth._ALLOWED_USER_IDS = {OWNER[self.tenant]}
        auth._CLERK_CONFIGURED = True
        auth._jwks_cache.update({'keys': [self.clerk['jwk']], 'fetched_at': time.time()})
        canvas.CANVAS_MANIFEST_PATH = self.manifest
        hub.clear_cache()
        try:
            yield
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            auth._ALLOWED_USER_IDS, auth._CLERK_CONFIGURED = saved[0], saved[1]
            auth._jwks_cache.clear()
            auth._jwks_cache.update(saved[2])
            canvas.CANVAS_MANIFEST_PATH = saved[3]
            hub.clear_cache()

    def call(self, method, path, *, as_user=None, agent_key=None, token=None, if_match=None, **kw):
        headers = dict(kw.pop('headers', {}) or {})
        if as_user:
            headers['Authorization'] = 'Bearer ' + self.clerk['tok'](as_user)
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if agent_key:
            headers['X-Agent-Key'] = agent_key
        if if_match is not None:
            headers['If-Match'] = str(if_match)
        with self.inside():
            return self.client.open(path, method=method, headers=headers, **kw)

    def owner(self, method, path, **kw):
        return self.call(method, path, as_user=OWNER[self.tenant], **kw)

    def agent(self, method, path, **kw):
        return self.call(method, path, agent_key=KEY[self.tenant], **kw)

    def close(self):
        for store in list(self.app.extensions.get('biz', {}).values()):
            if hasattr(store, 'close'):
                store.close()


@pytest.fixture()
def world(tmp_path, platform, clerk):
    a = Container('tenant-a', tmp_path / 'clients', platform, clerk)
    b = Container('tenant-b', tmp_path / 'clients', platform, clerk)
    yield {'a': a, 'b': b, 'platform': platform}
    a.close()
    b.close()


def _seed(c, nonce):
    """An agent writes a contact (one value flagged for a person's check); the owner writes a job."""
    r = c.agent('POST', f'{B}/contact', json={'data': {'name': f'Customer {nonce}', 'phone': '555-0199'},
                                              'source': dict(SRC, flags=['phone'])})
    assert r.status_code == 201, r.get_json()
    r2 = c.owner('POST', f'{B}/job', json={'data': {'title': f'Attic {nonce}', 'status': 'scheduled'}})
    assert r2.status_code == 201, r2.get_json()
    return r.get_json()['id'], r2.get_json()['id']


def _feed(c, view='all', **kw):
    r = c.owner('GET', f'{B}/feed?view={view}', **kw)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _act(c, card, verb, if_match, idem=None, **extra):
    body = {'verb': verb, 'idem': idem or f'idem-{verb}-{time.time_ns()}', **extra}
    return c.owner('POST', f'{B}/feed/{card}/actions', json=body, if_match=if_match)


# ── the business-logo header ────────────────────────────────────────────────────────────────────
def test_logo_header_comes_from_the_businesss_own_company_record(world):
    a, b = world['a'], world['b']
    assert _feed(a)['header'] == {'logo': None, 'name': None, 'logo_height': 44}       # absent: no header, default 44
    r = a.owner('POST', f'{B}/company', json={'data': {'name': 'Acme Insulation', 'brand': {'logo': '/uploads/acme.png'}}})
    assert r.status_code == 201, r.get_json()
    assert _feed(a)['header'] == {'logo': '/uploads/acme.png', 'name': 'Acme Insulation', 'logo_height': 44}
    assert _feed(b)['header']['logo'] is None                                            # another business never sees it


@pytest.mark.parametrize('setting,want', [(60, 60), (8, 24), (900, 160), ('big', 44), (True, 44), (None, 44)])
def test_logo_height_is_one_server_setting_default_44_and_clamped(world, setting, want):
    a = world['a']
    brand = {'logo': '/uploads/acme.png'}
    if setting is not None:
        brand['feed_logo_height'] = setting
    r = a.owner('POST', f'{B}/company', json={'data': {'name': 'Acme', 'brand': brand}})
    assert r.status_code == 201, r.get_json()
    assert _feed(a)['header']['logo_height'] == want


@pytest.mark.parametrize('bad', ['https://evil.example/logo.png', '/uploads/../secret.png'])
def test_a_remote_or_traversing_logo_is_no_logo(world, bad):
    a = world['a']
    r = a.owner('POST', f'{B}/company', json={'data': {'name': 'Acme', 'brand': {'logo': bad}}})
    assert r.status_code == 201, r.get_json()
    assert _feed(a)['header']['logo'] is None


# ── the feed itself ─────────────────────────────────────────────────────────────────────────────
def test_feed_projects_own_records_course_and_pages(world):
    a = world['a']
    contact, job = _seed(a, 'NONCE-A')
    f = _feed(a)
    assert f['tenant'] == 'tenant-a' and f['view'] == 'all' and f['feed'] == 1
    ids = {c['id']: c for c in f['cards']}
    rc, rj = cid('record', f'contact/{contact}'), cid('record', f'job/{job}')
    assert rc in ids and rj in ids
    assert ids[rc]['needs_you'] is True and 'needs-check' in ids[rc]['flags']    # agent value waits for a check
    assert ids[rc]['author'] == 'your assistant' and ids[rj]['author'] == 'you'
    course = cid('course', f'tenant-a/{ITEM}')
    assert ids[course]['kind'] == 'approval' and ids[course]['needs_you'] and 'approve' in ids[course]['verbs']
    assert cid('course', 'tenant-a/m1.done.recent') in ids                         # done in the last 48 h: a notice
    assert cid('course', 'tenant-a/m1.locked') not in ids                          # locked: not a card
    page = cid('canvas', 'tenant-a-quote-tool')
    assert ids[page]['kind'] == 'canvas_page' and ids[page]['source']['url'] == '/pages/tenant-a-quote-tool.html'
    for c in f['cards']:                                                            # the card contract (design 2)
        assert set(c) >= {'id', 'kind', 'title', 'body', 'author', 'owner', 'tenant', 'at', 'source', 'ledger_id',
                          'status', 'needs_you', 'verbs', 'updates', 'thread', 'media', 'mine', 'state_version'}
        assert c['tenant'] is None and not any(k.startswith('_') for k in c)
    s = f['sources']
    assert (s['records']['status'], s['course']['status'], s['canvas']['status']) == ('live', 'live', 'live')
    for name in ('social', 'promises'):                     # no host snapshot in this container's db dir
        assert s[name]['status'] == 'not_connected' and s[name]['reason']
    assert s['deliverables']['status'] == 'empty' and s['deliverables']['reason']      # nothing posted yet
    needs = {c['id'] for c in _feed(a, 'needs')['cards']}
    assert needs == {rc, course, cid('course', 'tenant-a/m1.other')}


def test_actions_need_if_match_and_survive_a_restart(world, tmp_path, platform, clerk):
    a = world['a']
    _seed(a, 'N')
    card = cid('course', f'tenant-a/{ITEM}')
    r = a.owner('POST', f'{B}/feed/{card}/actions', json={'verb': 'favorite', 'idem': 'idem-fav-0001'})
    assert r.status_code == 428 and r.get_json()['code'] == 'if_match_required'
    r = _act(a, card, 'favorite', if_match=0)
    assert r.status_code == 200, r.get_json()
    v = r.get_json()['state_version']
    assert v == 1 and r.get_json()['card']['mine']['favorite'] is True
    r = _act(a, card, 'folder', if_match=0, folders=['Jobs'])                     # stale: someone acted first
    assert r.status_code == 409 and r.get_json()['code'] == 'version_conflict' and r.get_json()['state_version'] == 1
    assert _act(a, card, 'folder', if_match=v, folders=['Jobs', 'Money']).status_code == 200
    assert _act(a, card, 'read', if_match=v + 1).status_code == 200
    assert _act(a, card, 'archive', if_match=v + 2).status_code == 200
    assert card not in {c['id'] for c in _feed(a, 'needs')['cards']}               # done = out of the main views
    assert card in {c['id'] for c in _feed(a, 'done')['cards']}                    # ...and kept
    # a restart (a new app on the same db dir) keeps every bit of it: state is on the server
    a.close()
    a2 = Container('tenant-a', tmp_path / 'clients', platform, clerk)
    try:
        got = a2.owner('GET', f'{B}/feed/{card}').get_json()
        assert got['mine']['favorite'] is True and got['mine']['folders'] == ['Jobs', 'Money']
        assert got['mine']['read_at'] and got['mine']['archived_at'] and got['state_version'] == 4
        assert _act(a2, card, 'unarchive', if_match=4).status_code == 200
        assert _act(a2, card, 'folder', if_match=5, folders=[]).status_code == 200
        got = a2.owner('GET', f'{B}/feed/{card}').get_json()
        assert got['mine']['archived_at'] is None and got['mine']['folders'] == []
        assert card in {c['id'] for c in _feed(a2, 'needs')['cards']}
    finally:
        a2.close()


def test_a_repeated_idempotency_key_writes_once(world):
    a = world['a']
    card = cid('canvas', 'tenant-a-quote-tool')
    first = _act(a, card, 'favorite', if_match=0, idem='same-key-123')
    again = _act(a, card, 'favorite', if_match=0, idem='same-key-123')             # the retry of the same tap
    assert first.status_code == 200 and again.status_code == 200
    assert first.get_json()['replayed'] is False and again.get_json()['replayed'] is True
    con = sqlite3.connect(a.db_dir / 'business.db')
    n_rows = con.execute("SELECT COUNT(*) FROM records WHERE collection = 'feed_state'").fetchone()[0]
    n_act = con.execute("SELECT COUNT(*) FROM activity WHERE collection = 'feed_state'").fetchone()[0]
    con.close()
    assert (n_rows, n_act) == (1, 1)


def test_keys_and_page_ids_that_look_like_card_numbers_still_work(world):
    """Found by this suite (1 run in 13): a timestamp idem key is a 19-digit run, and about 1 in 10 such runs
    passes Luhn, so storing the raw key made the card-number guard refuse the action (422). Keys and refs are
    stored hashed; the guard stays on for what a person types (folder names)."""
    a = world['a']
    pages = json.loads(a.manifest.read_text())
    pages['pages']['inv-4111111111111111'] = {'id': 'inv-4111111111111111', 'filename': 'inv.html',
                                             'display_name': 'Invoice page', 'created': _iso(NOW)}
    a.manifest.write_text(json.dumps(pages))
    card = cid('canvas', 'inv-4111111111111111')
    r = _act(a, card, 'favorite', if_match=0, idem='tap-4111111111111111')
    assert r.status_code == 200, r.get_json()
    r = _act(a, card, 'folder', if_match=1, folders=['4111 1111 1111 1111'])
    assert r.status_code == 422 and r.get_json()['code'] == 'card_number_refused'


def test_approve_confirms_the_course_for_this_business_as_the_owner(world):
    a, plat = world['a'], world['platform']
    card = cid('course', f'tenant-a/{ITEM}')
    r = _act(a, card, 'approve', if_match=0)
    assert r.status_code == 200, r.get_json()
    rec = r.get_json()
    assert rec['receipt']['system'] == 'course' and rec['receipt']['item_id'] == ITEM
    assert rec['receipt']['status'] == 'awaiting_verify'
    posts = plat.confirms()
    assert len(posts) == 1 and posts[0][2] == 'tenant-a' and 'tenant=tenant-a' in posts[0][1]
    assert posts[0][3].startswith('Bearer ')                                       # the owner's own session
    assert rec['card']['needs_you'] is False and 'approve' not in rec['card']['verbs']
    # approving twice is refused by the feed (nothing approvable left), and nothing more is sent
    r2 = _act(a, card, 'approve', if_match=rec['state_version'])
    assert r2.status_code == 409 and len(plat.confirms()) == 1


def test_only_course_approval_cards_can_be_approved(world):
    a, plat = world['a'], world['platform']
    contact, _ = _seed(a, 'X')
    for card in (cid('record', f'contact/{contact}'), cid('canvas', 'tenant-a-quote-tool')):
        r = _act(a, card, 'approve', if_match=0)
        assert r.status_code == 409 and r.get_json()['code'] == 'not_approvable'
    assert plat.confirms() == []


# ── walls ───────────────────────────────────────────────────────────────────────────────────────
def test_an_agent_reads_the_feed_but_never_acts(world):
    a = world['a']
    card = cid('canvas', 'tenant-a-quote-tool')
    assert a.agent('GET', f'{B}/feed').status_code == 200
    r = a.agent('POST', f'{B}/feed/{card}/actions', json={'verb': 'favorite', 'idem': 'agent-try-1'},
                if_match=0)
    assert r.status_code == 403 and r.get_json()['code'] == 'owner_only'
    # nor through the generic record routes (feed_state is staff_only)
    r = a.agent('POST', f'{B}/feed_state', json={'data': {'card_id': card, 'favorite': True}, 'source': SRC})
    assert r.status_code == 403 and r.get_json()['code'] == 'staff_only'
    con = sqlite3.connect(a.db_dir / 'business.db')
    assert con.execute("SELECT COUNT(*) FROM records WHERE collection = 'feed_state'").fetchone()[0] == 0
    con.close()


def test_unauthenticated_and_forged_sessions_are_401(world, clerk):
    a = world['a']
    card = cid('canvas', 'tenant-a-quote-tool')
    for path, method in ((f'{B}/feed', 'GET'), (f'{B}/feed/{card}', 'GET'), (f'{B}/feed/{card}/actions', 'POST')):
        assert a.call(method, path, json={'verb': 'read', 'idem': 'anon-1234'}).status_code == 401
        r = a.call(method, path, token=clerk['forged'](OWNER['tenant-a']), json={'verb': 'read', 'idem': 'f-1234'})
        assert r.status_code == 401


def test_only_a_real_session_of_another_business_is_403_everything_else_stays_401(world, clerk):
    """403 not_this_business is for a genuine, current session of a user who is not this business's. An expired
    session of the RIGHT owner stays 401 (the page refreshes its token and retries), a forged one stays 401, and
    the 403 is scoped to /api/biz/ (the rest of the app keeps its 401)."""
    a, b = world['a'], world['b']
    other = OWNER['tenant-b']
    for path in (f'{B}/feed', f'{B}/contact', f'{B}/hub/summary', f'{B}/schema'):
        r = a.call('GET', path, as_user=other)
        assert r.status_code == 403 and r.get_json()['code'] == 'not_this_business', (path, r.status_code)
    assert b.call('GET', f'{B}/feed', as_user=OWNER['tenant-b']).status_code == 200       # B's owner, at B: fine
    assert a.call('GET', f'{B}/feed', token=clerk['forged'](other)).status_code == 401     # forged: 401
    # expired, genuinely signed, the right owner: 401 so the page's refresh-and-retry still works
    expired = clerk['tok_exp'](OWNER['tenant-a'])
    r = a.call('GET', f'{B}/feed', token=expired)
    assert r.status_code == 401 and r.get_json()['code'] == 'auth_required'
    # outside /api/biz/ the app's answer is unchanged
    assert a.call('GET', '/api/not-the-business-backend', as_user=other).status_code == 401


def test_no_delete_and_later_verbs_say_so(world):
    a = world['a']
    card = cid('canvas', 'tenant-a-quote-tool')
    assert a.owner('DELETE', f'{B}/feed/{card}').status_code == 405
    for verb in ('edit', 'withdraw'):                       # not owner verbs on the client feed (step 4)
        r = _act(a, card, verb, if_match=0, text='hello')
        assert r.status_code == 501 and r.get_json()['code'] == 'verb_not_built'


def test_unknown_view_and_card_ids(world):
    a = world['a']
    assert a.owner('GET', f'{B}/feed?view=everything').status_code == 400
    assert a.owner('GET', f'{B}/feed/not-a-card').status_code == 404
    assert a.owner('GET', f'{B}/feed/{cid("record", "contact/nope")}').status_code == 404


def test_unreachable_course_is_said_not_hidden(world, monkeypatch):
    a = world['a']
    a.env['BIZ_PLATFORM_API_URL'] = 'http://127.0.0.1:9'
    s = _feed(a)['sources']['course']
    assert s['status'] == 'unreachable' and s['cards'] == 0 and s['reason']


def test_no_browser_storage_anywhere_in_the_feed_code():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ('services/biz/feed.py', 'routes/biz_feed.py', 'default-schemas/core/feed_state.json'):
        text = open(os.path.join(root, rel), encoding='utf-8').read()
        for word in ('localStorage', 'sessionStorage', 'indexedDB', 'IndexedDB'):
            assert word not in text, (rel, word)


# ── N10: a tenant can never read or write another tenant's feed ────────────────────────────────
def _rows_tenants(db):
    con = sqlite3.connect(db)
    out = {t: {r[0] for r in con.execute(f'SELECT DISTINCT tenant FROM {t}')} for t in ('records', 'activity')}
    con.close()
    return out


def test_n10_one_business_never_reaches_another_businesss_feed(world):
    a, b, plat = world['a'], world['b'], world['platform']
    a_contact, a_job = _seed(a, 'NONCE-A')
    b_contact, b_job = _seed(b, 'NONCE-B')
    b_cards = {c['id'] for c in _feed(b)['cards']}
    b_course = cid('course', f'tenant-b/{ITEM}')
    a_course = cid('course', f'tenant-a/{ITEM}')
    assert b_course in b_cards and a_course != b_course          # same curriculum item, different card per business

    # 1. A's owner, signed in for real, is not an owner of B: every feed route at B's container is 403
    #    not_this_business (a real session of the wrong business is forbidden, not "sign in again")
    for method, path in (('GET', f'{B}/feed'), ('GET', f'{B}/feed/{b_course}'),
                         ('POST', f'{B}/feed/{b_course}/actions')):
        r = b.call(method, path, as_user=OWNER['tenant-a'], if_match=0, json={'verb': 'approve', 'idem': 'n10-a-at-b'})
        assert r.status_code == 403, (method, path, r.status_code)
        assert r.get_json()['code'] == 'not_this_business', r.get_json()
        assert 'NONCE-B' not in r.get_data(as_text=True) and 'tenant-b' not in r.get_data(as_text=True)
    # 2. A's agent key at B's container: 403, never a fall-through to a session
    r = b.call('GET', f'{B}/feed', agent_key=KEY['tenant-a'])
    assert r.status_code == 403 and r.get_json()['code'] == 'agent_key_invalid'
    # 3. naming the other business in the request is refused before anything is read
    for kw in ({'query_string': {'view': 'all', 'tenant': 'tenant-b'}}, {'headers': {'X-Tenant': 'tenant-b'}}):
        r = a.owner('GET', f'{B}/feed', **kw)
        assert r.status_code == 400 and r.get_json()['code'] == 'tenant_param_refused'
    r = a.owner('POST', f'{B}/feed/{a_course}/actions', if_match=0,
                json={'verb': 'favorite', 'idem': 'n10-body-tenant', 'tenant': 'tenant-b'})
    assert r.status_code == 400 and r.get_json()['code'] == 'tenant_param_refused'
    # 4. A's owner acting at A on B's card ids: 404, nothing written in A, nothing sent to the platform
    before = len(plat.confirms())
    for card in (b_course, cid('record', f'contact/{b_contact}'), cid('canvas', 'tenant-b-quote-tool')):
        for verb in ('approve', 'favorite'):
            r = _act(a, card, verb, if_match=0)
            assert r.status_code == 404, (card, verb, r.status_code, r.get_json())
            assert a.owner('GET', f'{B}/feed/{card}').status_code == 404
    assert len(plat.confirms()) == before
    con = sqlite3.connect(a.db_dir / 'business.db')
    assert con.execute("SELECT COUNT(*) FROM records WHERE collection = 'feed_state'").fetchone()[0] == 0
    con.close()
    # 5. each feed shows only its own business: no foreign ids, no foreign text
    fa, fb = _feed(a), _feed(b)
    ta, tb = json.dumps(fa), json.dumps(fb)
    assert 'NONCE-B' not in ta and b_contact not in ta and b_job not in ta and 'tenant-b' not in ta.replace(
        '"tenant": "tenant-a"', '')
    assert 'NONCE-A' not in tb and a_contact not in tb and a_job not in tb
    assert {c['id'] for c in fa['cards']}.isdisjoint({c['id'] for c in fb['cards']})
    # 6. B's owner acts in B; A's state is untouched, and vice versa
    assert _act(b, b_course, 'approve', if_match=0).status_code == 200
    assert _act(a, a_course, 'favorite', if_match=0).status_code == 200
    posts = plat.confirms()
    assert [p[2] for p in posts] == ['tenant-b']                 # the platform heard only B, for B
    assert plat.items['tenant-a']['status'] == 'awaiting_client'
    ga = a.owner('GET', f'{B}/feed/{a_course}').get_json()
    assert ga['mine']['favorite'] is True and ga['mine']['approved_at'] is None and ga['needs_you'] is True
    # 7. every row in each file belongs to that file's business, and a foreign row cannot be written
    assert _rows_tenants(a.db_dir / 'business.db') == {'records': {'tenant-a'}, 'activity': {'tenant-a'}}
    assert _rows_tenants(b.db_dir / 'business.db') == {'records': {'tenant-b'}, 'activity': {'tenant-b'}}
    con = sqlite3.connect(a.db_dir / 'business.db')
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("INSERT INTO records(id, tenant, collection, data, version, created_at, created_by, updated_at, "
                    "updated_by) VALUES ('00000000-0000-4000-8000-000000000001', 'tenant-b', 'feed_state', "
                    "'{\"card_id\": \"c-0123456789\"}', 1, 'x', 'x', 'x', 'x')")
    con.close()


def test_n10_a_platform_answer_for_another_business_is_refused(world):
    """The platform misbinds (answers tenant-b's course whatever it is asked). A's feed shows none of it."""
    a, plat = world['a'], world['platform']
    plat.mode = 'misbind'
    f = _feed(a)
    assert all(asked == 'tenant-a' for _, _, asked, *_ in plat.calls)      # we asked for our own business only
    text = json.dumps(f)
    assert 'tenant-b secret title' not in text
    assert f['sources']['course']['status'] == 'refused' and f['sources']['course']['cards'] == 0
    assert not any(c['source']['type'] == 'course' for c in f['cards'])
    r = _act(a, cid('course', f'tenant-b/{ITEM}'), 'approve', if_match=0)
    assert r.status_code == 404 and plat.confirms() == []


# ── added after the independent verification (2026-11-25): window, nameless answer, item, cap, canvas ──
def test_needs_you_survives_a_full_activity_window(world):
    """Verifier fixture: one flagged contact, then 500 newer edits on another record. The flagged contact must
    stay in needs-you, and the records source must say its window was cut (truncated), never just "live"."""
    a = world['a']
    contact, job = _seed(a, 'WINDOW')
    more = []                       # several flagged records out of the window, not just one (verifier w1)
    for i in range(3):
        r = a.agent('POST', f'{B}/contact', json={'data': {'name': f'Flagged {i}'}, 'source': dict(SRC, flags=['name'])})
        assert r.status_code == 201
        more.append(r.get_json()['id'])
    from services.biz.store import BizStore
    with a.inside():
        st = BizStore(a.db_dir, 'tenant-a')
        try:
            rec = st.get('job', job)
            v = rec['version']
            for i in range(500):
                v = st.update('job', job, {'notes': f'edit {i}'}, expected_version=v, by='clerk:user_owner_a')['version']
        finally:
            st.close()
    f = _feed(a, 'needs')
    needs = {c['id'] for c in f['cards']}
    for rid in [contact] + more:
        assert cid('record', f'contact/{rid}') in needs, rid
    rs = f['sources']['records']
    assert rs['truncated'] is True and 'newest' in rs['reason']
    assert rs['needs_total'] == 4 and rs['needs_not_shown'] == 0


def test_a_window_that_is_not_full_is_not_truncated(world):
    a = world['a']
    _seed(a, 'SMALL')
    assert _feed(a)['sources']['records']['truncated'] is False


def test_a_course_answer_that_names_no_business_is_refused(world):
    a, plat = world['a'], world['platform']
    plat.mode = 'nameless'
    f = _feed(a)
    assert f['sources']['course']['status'] == 'refused'
    assert not any(c['source']['type'] == 'course' for c in f['cards'])


def test_approve_confirms_the_cards_own_item_whatever_the_body_says(world):
    a, plat = world['a'], world['platform']
    card = cid('course', f'tenant-a/{ITEM}')
    r = a.owner('POST', f'{B}/feed/{card}/actions', if_match=0,
                json={'verb': 'approve', 'idem': 'item-from-body-1', 'item_id': 'm1.other'})
    assert r.status_code == 200, r.get_json()
    posts = plat.confirms()
    assert len(posts) == 1 and posts[0][4]['item_id'] == ITEM
    assert plat.other['tenant-a']['status'] == 'awaiting_client'


def test_page_size_is_capped(world):
    a = world['a']
    m = json.loads(a.manifest.read_text())
    for i in range(250):
        m['pages'][f'p{i}'] = {'id': f'p{i}', 'filename': f'p{i}.html', 'display_name': f'Page {i}',
                               'created': _iso(NOW)}
    a.manifest.write_text(json.dumps(m))
    r = a.owner('GET', f'{B}/feed?view=all&limit=100000')
    assert r.status_code == 200
    f = r.get_json()
    assert len(f['cards']) == 200 and f['next_cursor'] == 200 and f['total'] > 200


def test_an_unreadable_page_list_is_said_not_hidden(world):
    a = world['a']
    a.manifest.write_text('{not json')
    s = _feed(a)['sources']['canvas']
    assert s['status'] == 'unreachable' and s['cards'] == 0


@pytest.mark.parametrize('window', [500, 5000])
def test_more_flagged_records_than_the_cap_says_so_with_the_real_total(world, monkeypatch, window):
    """Verifier w2: 1003 flagged records (> FLAGGED_LIMIT 1000). Truncated, a reason naming the real total, and a
    needs count that includes the ones not shown; never "every value waiting for your check still is".
    window=5000: the activity window is NOT full, so truncated must come from the flagged cap alone.
    window=500: the window is full too, and 3 flagged records fall outside both lists: said, and counted."""
    import services.biz.feed as feed_mod
    monkeypatch.setattr(feed_mod, 'ACTIVITY_LIMIT', window)
    a = world['a']
    from services.biz.store import BizStore
    with a.inside():
        st = BizStore(a.db_dir, 'tenant-a')
        try:
            for i in range(1003):
                st.create('contact', {'name': f'Bulk {i}'}, by='agent:tenant-a', agent=True,
                          source=dict(SRC, flags=['name']))
        finally:
            st.close()
    r = a.owner('GET', f'{B}/feed?view=needs&limit=5')
    assert r.status_code == 200
    f = r.get_json()
    rs = f['sources']['records']
    assert rs['truncated'] is True and rs['needs_total'] == 1003
    assert '1003' in rs['reason'] and 'still is' not in rs['reason']
    assert (window == 5000) == ('changes' not in rs['reason'])
    shown, cursor = [], 0                    # every needs card, page by page
    while cursor is not None:
        page = a.owner('GET', f'{B}/feed?view=needs&limit=200&cursor={cursor}').get_json()
        shown += page['cards']
        cursor = page['next_cursor']
    shown_records = sum(1 for c in shown if c['source']['type'] == 'record')
    assert shown_records >= 1000 and rs['needs_not_shown'] == 1003 - shown_records
    assert rs['needs_not_shown'] == (3 if window == 500 else 0)
    assert f"so {rs['needs_not_shown']} of them are not shown" in rs['reason']   # 3 and 0: plural
    assert f['counts']['needs'] == len(shown) + rs['needs_not_shown']
    assert f['counts']['needs_not_shown'] == rs['needs_not_shown']


def test_an_archived_flagged_record_never_needs_you_inside_or_outside_the_window(world):
    """Verifier r2: an archived record with flags was needs-you inside the window and not outside it."""
    a = world['a']
    contact, job = _seed(a, 'ARCH')
    rec = a.owner('GET', f'{B}/contact/{contact}').get_json()
    assert a.owner('POST', f'{B}/contact/{contact}/archive', json={}).status_code == 200
    card = cid('record', f'contact/{contact}')
    assert card not in {c['id'] for c in _feed(a, 'needs')['cards']}
    got = a.owner('GET', f'{B}/feed/{card}').get_json()
    assert got['needs_you'] is False and 'archived' in got['flags'] and rec['source']['flags'] == ['phone']


def _bulk_flagged(a, n, archive=0):
    """n flagged contacts written straight to the store; the first `archive` of them archived. Returns ids."""
    from services.biz.store import BizStore
    ids = []
    with a.inside():
        st = BizStore(a.db_dir, 'tenant-a')
        try:
            for i in range(n):
                ids.append(st.create('contact', {'name': f'Bulk {i}'}, by='agent:tenant-a', agent=True,
                                     source=dict(SRC, flags=['name']))['id'])
            for rid in ids[:archive]:
                st.set_archived('contact', rid, True, by='clerk:user_owner_a')
        finally:
            st.close()
    return ids


@pytest.mark.parametrize('n, want_total, capped', [(1003, 1000, False), (1004, 1001, True)])
def test_archived_flagged_records_are_never_counted(world, monkeypatch, n, want_total, capped):
    """Verifier m4/m10: the needs total counts only records still in use. 3 of n flagged are archived.
    1003 -> 1000 live flagged: at the cap, NOT over it: nothing cut. 1004 -> 1001: over the cap, and the
    total from the COUNT query is 1001, not 1004. The window is widened so only the flagged list can cut."""
    import services.biz.feed as feed_mod
    monkeypatch.setattr(feed_mod, 'ACTIVITY_LIMIT', 10000)
    a = world['a']
    _bulk_flagged(a, n, archive=3)
    r = a.owner('GET', f'{B}/feed?view=needs&limit=5')
    assert r.status_code == 200
    rs = r.get_json()['sources']['records']
    assert rs['needs_total'] == want_total and rs['truncated'] is capped
    assert (str(want_total) in rs['reason']) is capped and rs['needs_not_shown'] == 0


def test_an_archived_flagged_record_outside_the_window_is_not_counted(world):
    """Verifier m10: one flagged record, archived, then pushed out of the activity window by 500 newer edits.
    The true count of values waiting for a check is 0, and nothing about it needs the owner."""
    a = world['a']
    (rid,) = _bulk_flagged(a, 1, archive=1)
    r = a.owner('POST', f'{B}/job', json={'data': {'title': 'Busy job', 'status': 'scheduled'}})
    job = r.get_json()['id']
    from services.biz.store import BizStore
    with a.inside():
        st = BizStore(a.db_dir, 'tenant-a')
        try:
            v = st.get('job', job)['version']
            for i in range(500):
                v = st.update('job', job, {'notes': f'edit {i}'}, expected_version=v, by='clerk:user_owner_a')['version']
        finally:
            st.close()
    f = _feed(a, 'needs')
    rs = f['sources']['records']
    assert rs['needs_total'] == 0 and rs['truncated'] is True
    assert cid('record', f'contact/{rid}') not in {c['id'] for c in f['cards']}


# ── review of PR #644: admin is READ-ONLY on a client's feed; the biz-blueprint 403; empty allowlist ──
ADMIN = 'user_platform_admin'


@contextlib.contextmanager
def _platform_admin(c):
    """The platform operator is allowlisted on the tenant (as provisioning does) and is the platform admin."""
    import services.auth as auth
    saved = (auth._ALLOWED_USER_IDS, auth._PLATFORM_ADMIN_USER_IDS)
    orig_inside = c.inside

    @contextlib.contextmanager
    def inside():
        with orig_inside():
            auth._ALLOWED_USER_IDS = {OWNER[c.tenant], ADMIN}
            auth._PLATFORM_ADMIN_USER_IDS = {ADMIN}
            yield
    c.inside = inside
    try:
        yield
    finally:
        c.inside = orig_inside
        auth._ALLOWED_USER_IDS, auth._PLATFORM_ADMIN_USER_IDS = saved


def _admin_rows(c):
    import sqlite3
    db = next(c.db_dir.rglob('business.db'))
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT tenant, by, diff FROM activity WHERE type = 'feed_admin_read'").fetchall()


def test_admin_may_read_a_client_feed_and_the_read_is_recorded(world):
    a = world['a']
    with _platform_admin(a):
        r = a.call('GET', f'{B}/feed?view=all', as_user=ADMIN)
        assert r.status_code == 200 and r.get_json()['tenant'] == 'tenant-a'
        r = a.call('GET', f'{B}/feed/{cid("canvas", "tenant-a-quote-tool")}', as_user=ADMIN)
        assert r.status_code == 200
    rows = _admin_rows(a)
    assert len(rows) == 1, rows                                  # two reads inside 10 minutes = one record
    assert rows[0][0] == 'tenant-a' and rows[0][1] == f'clerk:{ADMIN}' and 'tenant-a' in rows[0][2]
    # an owner's own read leaves no admin record, and the audit row never becomes a card
    assert a.owner('GET', f'{B}/feed?view=all').status_code == 200
    assert len(_admin_rows(a)) == 1
    assert not any('feed_admin_read' in json.dumps(c) for c in _feed(a)['cards'])


def test_admin_cannot_act_on_a_card_and_no_platform_call_is_made(world, platform):
    a = world['a']
    _seed(a, 'N')
    card = cid('course', f'tenant-a/{ITEM}')
    calls_before = len(platform.calls)
    with _platform_admin(a):
        body = {'verb': 'approve', 'idem': 'admin-approve-0001'}
        r = a.call('POST', f'{B}/feed/{card}/actions', as_user=ADMIN, json=body, if_match=0)
        assert r.status_code == 403 and r.get_json()['code'] == 'admin_read_only'
        r = a.call('POST', f'{B}/feed/{card}/actions', as_user=ADMIN, if_match=0,
                   json={'verb': 'favorite', 'idem': 'admin-fav-0001'})
        assert r.status_code == 403 and r.get_json()['code'] == 'admin_read_only'
        # the generic collection route under the feed is closed to it as well
        r = a.call('POST', f'{B}/feed_state', as_user=ADMIN, json={'data': {'card': card}})
        assert r.status_code == 403 and r.get_json()['code'] == 'admin_read_only'
    assert len(platform.calls) == calls_before                    # nothing was sent to the platform
    assert platform.items['tenant-a']['status'] == 'awaiting_client'
    f = _feed(a)
    assert all(not c['mine'].get('favorite') for c in f['cards'])  # nothing written either
    # the owner still can
    assert _act(a, card, 'approve', if_match=0).status_code == 200


def test_the_biz_blueprint_gate_answers_403_not_this_business_on_its_own(tmp_path, clerk):
    """routes/biz.py _authenticate, reached WITHOUT app.py's gate: a bare Flask app holding only the biz blueprint,
    so nothing else answers first. A real session of another business is 403; expired / forged / absent stay 401."""
    import services.auth as auth
    from flask import Flask
    from routes.biz import biz_bp
    env = {'CLERK_PUBLISHABLE_KEY': 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk', 'JAMBOT_TENANT': 'tenant-a',
           'BIZ_DB_DIR': str(tmp_path / 'db'), 'ALLOWED_USER_IDS': OWNER['tenant-a'], 'AGENT_API_KEY': KEY['tenant-a']}
    saved_env = {k: os.environ.get(k) for k in list(env) + ['CANVAS_REQUIRE_AUTH', 'BIZ_SANDBOXES']}
    saved = (auth._ALLOWED_USER_IDS, auth._CLERK_CONFIGURED, dict(auth._jwks_cache))
    os.environ.update(env)
    for k in ('CANVAS_REQUIRE_AUTH', 'BIZ_SANDBOXES'):
        os.environ.pop(k, None)
    auth._ALLOWED_USER_IDS, auth._CLERK_CONFIGURED = {OWNER['tenant-a']}, True
    auth._jwks_cache.update({'keys': [clerk['jwk']], 'fetched_at': time.time()})
    try:
        app = Flask(__name__)
        app.config.update(TESTING=True, CLERK_AUTH_ENABLED=True)
        app.register_blueprint(biz_bp)
        c = app.test_client()
        h = lambda t: {'Authorization': 'Bearer ' + t}
        r = c.get(f'{B}/feed', headers=h(clerk['tok'](OWNER['tenant-b'])))
        assert r.status_code == 403 and r.get_json()['code'] == 'not_this_business'
        assert c.get(f'{B}/feed', headers=h(clerk['forged'](OWNER['tenant-b']))).status_code == 401
        assert c.get(f'{B}/feed', headers=h(clerk['tok_exp'](OWNER['tenant-a']))).status_code == 401
        assert c.get(f'{B}/feed').status_code == 401
        assert c.get(f'{B}/feed', headers=h(clerk['tok'](OWNER['tenant-a']))).status_code == 200
    finally:
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        auth._ALLOWED_USER_IDS, auth._CLERK_CONFIGURED = saved[0], saved[1]
        auth._jwks_cache.clear()
        auth._jwks_cache.update(saved[2])


def test_empty_allowlist_fails_closed_with_401_for_the_real_owner(world, clerk):
    """Clerk configured + ALLOWED_USER_IDS empty = a misconfigured container: everyone is refused, and the
    owner is told to sign in / fix config (401), never "another business" (403)."""
    import services.auth as auth
    a = world['a']
    with a.inside():
        auth._ALLOWED_USER_IDS = set()
        assert auth.token_failure_reason(clerk['tok'](OWNER['tenant-a'])) == auth.TOKEN_ALLOWLIST_EMPTY
        r = a.client.get(f'{B}/feed', headers={'Authorization': 'Bearer ' + clerk['tok'](OWNER['tenant-a'])})
        assert r.status_code == 401 and r.get_json()['code'] == 'auth_required'

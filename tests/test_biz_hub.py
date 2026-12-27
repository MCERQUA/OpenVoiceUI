"""JamBot Hub summary: GET /api/biz/v1/hub/summary (services/biz/hub.py).

Cases come from the Hub build brief (milestone a) and the design's section 8 walls, not from the code:
  happy path on a seeded db (exact counts, verdicts, last activity); unauthenticated -> 401; a wrong
  agent key -> 403; a db that belongs to another tenant -> refused; a request naming a tenant cannot
  change whose data comes back (the gate refuses it, and the platform service is never asked for
  that tenant); an unreachable read-through -> verdict unknown with no number; a dev sandbox never
  shows the dev server's real leads; no record content (names, phones) ever comes back.

The platform service (:6350) is a fake on loopback that behaves like the real caller binding:
it answers only for the tenant it is bound to and refuses any other with 403.
"""
import json
import shutil
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

OWNER = 'user_owner_a'
KEY_A = 'agent-key-tenant-a'
SBX_KEY = 'sbx-key-one-0123456789abcdef0123456789abcdef'
B = '/api/biz/v1'
SRC = {'channel': 'sms', 'ref': 'msg-1', 'confidence': 0.9, 'words': 'hub test'}
NOW = datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat(timespec='seconds').replace('+00:00', 'Z')


# ── a fake platform service, bound to tenant-a like the real caller binding ─
class _Platform:
    def __init__(self, bound='tenant-a', mode='ok'):
        self.bound, self.mode, self.calls = bound, mode, []
        self.ads = {}              # path -> body for /api/ads/v1/* (empty = the store has nothing for this tenant)
        self.extra = {}            # path -> body for any other platform path a test needs (course, websites)
        plat = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                asked = self.headers.get('X-Tenant')
                plat.calls.append((self.path, asked))
                if plat.mode == 'refuse' or (asked and asked != plat.bound):
                    return self._send(403, {'error': 'Tenant mismatch'})
                if plat.mode == 'garbage':
                    return self._send(200, {'nope': True})
                path = self.path.split('?')[0]
                body = {
                    '/api/leads/stats': {'stats': {'total': 9, 'new_count': 2, 'contacted': 3, 'quoted': 1,
                                                   'won': 1, 'lost': 1, 'spam': 1}},
                    '/api/leads': {'leads': [{'created_at': _iso(NOW - timedelta(hours=3)),
                                              'name': 'Lead Person Secret', 'phone': '555-0100'}]},
                    '/api/seo/projects': {'projects': [{'domain': 'example-a.com', 'label': 'A'}]},
                    '/api/seo/reports': {'reports': [{'domain': 'example-a.com',
                                                      'generatedAt': _iso(NOW - timedelta(days=10))}]},
                }.get(path)
                if path.startswith('/api/ads/v1/'):
                    body = plat.ads.get(path, _ADS_EMPTY.get(path))
                body = plat.extra.get(path, body)
                if isinstance(body, tuple):            # (status, body): an answer that is not a 200
                    return self._send(*body)
                if body is None:
                    return self._send(404, {'error': 'nope'})
                self._send(200, body)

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

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


_ADS_TABLES = ('campaigns', 'campaign_by_date', 'keywords', 'search_terms', 'change_events')
_ADS_EMPTY = {'/api/ads/v1/meta': {'tenant': 'tenant-a', 'last_run': None,
                                   'tables': [{'table': t, 'rows_current': 0, 'newest_as_of': None} for t in _ADS_TABLES]}}


def _ads_live(tenant='tenant-a', *, run_status='ok', run_age_h=3, day_rows=None, day_total=None, answer_as=None):
    as_of = _iso(NOW - timedelta(hours=run_age_h))
    days = day_rows if day_rows is not None else [
        {'date': (NOW.date() - timedelta(days=d)).isoformat(), 'campaign_id': '901', 'cost_micros': 12_340_000,
         'clicks': 4, 'impressions': 100, 'conversions': 1.5} for d in (1, 2)]
    who = answer_as or tenant
    return {
        '/api/ads/v1/meta': {'tenant': who, 'tables': [
            {'table': 'campaigns', 'rows_current': 2, 'newest_as_of': as_of},
            {'table': 'campaign_by_date', 'rows_current': len(days), 'newest_as_of': as_of}],
            'last_run': {'run_id': 'r1', 'status': run_status, 'started_at': as_of, 'finished_at': as_of,
                         'window_from': (NOW.date() - timedelta(days=30)).isoformat(),
                         'window_to': NOW.date().isoformat()}},
        '/api/ads/v1/tables/campaigns': {'tenant': who, 'total': 2, 'rows': [
            {'campaign_id': '901', 'name': 'Ads Campaign Secret Name', 'status': 'ENABLED'},
            {'campaign_id': '902', 'name': 'Paused one', 'status': 'PAUSED'}]},
        '/api/ads/v1/tables/campaign_by_date': {'tenant': who, 'total': len(days) if day_total is None else day_total,
                                                'rows': days},
    }


def _closed_port_url():
    import socket
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return f'http://127.0.0.1:{port}'


# ── fixtures ────────────────────────────────────────────────────────────────
@pytest.fixture()
def dirs(tmp_path):
    return {'a': tmp_path / 'clients' / 'tenant-a' / 'db', 'b': tmp_path / 'clients' / 'tenant-b' / 'db'}


@pytest.fixture()
def platform():
    p = _Platform()
    yield p
    p.close()


@pytest.fixture()
def env(dirs, monkeypatch, platform):
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', KEY_A)
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    monkeypatch.setenv('BIZ_DB_DIR', str(dirs['a']))
    monkeypatch.setenv('BIZ_PLATFORM_API_URL', platform.url)
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    from services.biz import hub
    hub.clear_cache()
    yield dirs
    hub.clear_cache()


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


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if user else None)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: user)


@pytest.fixture()
def owner(monkeypatch):
    _as(monkeypatch, OWNER)


@pytest.fixture()
def anon(monkeypatch):
    _as(monkeypatch, None)


def _c(client, coll, data, headers=None):
    r = client.post(f'{B}/{coll}', json={'data': data, 'source': SRC}, headers=headers or {})
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def _seed(client):
    today = NOW.date()
    a = _c(client, 'contact', {'name': 'Customer Secret Name', 'phone': '555-0199'})
    _c(client, 'contact', {'name': 'Second Customer'})
    _c(client, 'job', {'title': 'Late job', 'status': 'scheduled', 'scheduled_at': _iso(NOW - timedelta(days=2)),
                       'contact_id': a['id']})
    _c(client, 'job', {'title': 'Future job', 'status': 'scheduled', 'scheduled_at': _iso(NOW + timedelta(days=3))})
    _c(client, 'job', {'title': 'Running', 'status': 'in_progress'})
    _c(client, 'job', {'title': 'Done', 'status': 'completed'})
    _c(client, 'job', {'title': 'Paid', 'status': 'paid'})
    _c(client, 'estimate', {'title': 'Attic', 'status': 'sent', 'total': 1200.5})
    _c(client, 'estimate', {'title': 'Draft', 'status': 'draft', 'total': 99})
    _c(client, 'invoice', {'number': 'I-1', 'status': 'sent', 'amount': 500, 'due_on': (today - timedelta(days=5)).isoformat()})
    _c(client, 'invoice', {'number': 'I-2', 'status': 'sent', 'amount': 300, 'due_on': (today + timedelta(days=10)).isoformat()})
    _c(client, 'invoice', {'number': 'I-3', 'status': 'paid', 'amount': 800, 'due_on': (today - timedelta(days=50)).isoformat()})
    _c(client, 'payment', {'amount': 800, 'paid_at': _iso(NOW - timedelta(days=2))})
    _c(client, 'payment', {'amount': 50, 'paid_at': _iso(NOW - timedelta(days=60))})
    _c(client, 'person', {'name': 'Crew One'})
    _c(client, 'person', {'name': 'Crew Two', 'active': False})
    p = _c(client, 'product', {'name': 'Open cell set'})
    _c(client, 'stock_move', {'product_id': p['id'], 'qty': 4, 'type': 'receive', 'date': today.isoformat()})
    return a


# ── happy path ──────────────────────────────────────────────────────────────
def test_summary_on_a_seeded_db(client, owner, platform):
    _seed(client)
    r = client.get(f'{B}/hub/summary')
    assert r.status_code == 200, r.get_json()
    h = r.get_json()
    assert h['tenant'] == 'tenant-a' and h['sandbox'] is None and h['hub'] == 1
    assert h['order'] == ['customers', 'jobs', 'money', 'team', 'inventory', 'leads', 'seo', 'site', 'ads']
    # no ad account feeds tenant-a in this fake: the honest empty state, never zeros
    assert s_ads_empty(h['sections']['ads'])
    s = h['sections']
    assert s['customers']['counts'] == {'customers': 2, 'needs_check': 0}
    assert s['customers']['verdict'] == 'ok' and s['customers']['last_activity']
    j = s['jobs']['counts']
    assert (j['jobs'], j['open'], j['scheduled'], j['in_progress'], j['done'], j['late']) == (5, 3, 2, 1, 2, 1)
    assert s['jobs']['verdict'] == 'warn' and 'past its date' in s['jobs']['reason']
    m = s['money']['counts']
    assert (m['estimates'], m['estimates_open'], m['estimates_open_value']) == (2, 1, 1200.5)
    assert (m['invoices'], m['invoices_unpaid'], m['invoices_unpaid_value']) == (3, 2, 800.0)
    assert (m['invoices_overdue'], m['invoices_overdue_value']) == (1, 500.0)
    assert (m['payments'], m['payments_30d'], m['payments_30d_value']) == (2, 1, 800.0)
    assert s['money']['verdict'] == 'warn' and 'past due' in s['money']['reason']
    assert s['team']['counts'] == {'people': 2, 'active': 0, 'active_unknown': 1} and s['team']['verdict'] == 'ok'
    assert s['inventory']['counts']['products'] == 1 and s['inventory']['counts']['stock_moves_30d'] == 1 and s['inventory']['verdict'] == 'ok'
    # read-through: the platform's numbers, asked for THIS tenant only
    assert s['leads']['counts'] == {'total': 9, 'new': 2, 'contacted': 3, 'quoted': 1, 'won': 1, 'lost': 1, 'spam': 1}
    assert s['leads']['verdict'] == 'warn' and s['leads']['source'] == 'platform'
    assert s['leads']['last_activity']
    assert s['seo']['verdict'] == 'ok' and s['seo']['counts'] == {'projects': 1, 'reports': 1, 'domains': 1}
    assert s['site']['verdict'] == 'unknown' and s['site']['domains'] == ['example-a.com']
    assert platform.calls and {t for _, t in platform.calls} == {'tenant-a'}
    assert h['overall']['verdict'] == 'warn' and 'site' in h['overall']['unknown_sections']
    # counts only: no record content, and no lead content, ever comes back
    text = r.get_data(as_text=True)
    for leak in ('Customer Secret Name', '555-0199', 'Lead Person Secret', '555-0100', 'Crew One'):
        assert leak not in text


def s_ads_empty(sec):
    return (sec['verdict'] == 'unknown' and sec['state'] == 'empty' and sec['counts'] == {}
            and 'No ad account' in sec['reason'] and sec['label'] == 'Advertising')


def test_unknown_active_is_never_counted_as_active(client, owner):
    # 3 products with NO `active` field + 1 explicitly inactive -> 0 active, 3 unknown (never counted as measured)
    for n in ('A', 'B', 'C'):
        _c(client, 'product', {'name': n})
    _c(client, 'product', {'name': 'D', 'active': False})
    _c(client, 'person', {'name': 'P1'})
    _c(client, 'person', {'name': 'P2', 'active': True})
    s = client.get(f'{B}/hub/summary').get_json()['sections']
    c = s['inventory']['counts']
    assert (c['products'], c['products_active'], c['products_unknown']) == (4, 0, 3)
    assert '0 active' in s['inventory']['reason'] and '3 not set' in s['inventory']['reason']
    t = s['team']['counts']
    assert (t['people'], t['active'], t['active_unknown']) == (2, 1, 1)


def test_active_true_is_counted(client, owner):
    _c(client, 'product', {'name': 'On', 'active': True})
    _c(client, 'product', {'name': 'Unset'})
    c = client.get(f'{B}/hub/summary').get_json()['sections']['inventory']['counts']
    assert (c['products_active'], c['products_unknown']) == (1, 1)


def test_badly_overdue_invoice_is_bad(client, owner):
    _c(client, 'invoice', {'number': 'I-9', 'status': 'overdue', 'amount': 100,
                           'due_on': (NOW.date() - timedelta(days=45)).isoformat()})
    s = client.get(f'{B}/hub/summary').get_json()['sections']['money']
    assert s['verdict'] == 'bad' and s['counts']['invoices_overdue'] == 1


def test_empty_business_is_unknown_not_zero_ok(client, owner, monkeypatch):
    monkeypatch.setenv('BIZ_PLATFORM_API_URL', 'off')
    h = client.get(f'{B}/hub/summary').get_json()
    for name in ('customers', 'jobs', 'money', 'team', 'inventory'):
        assert h['sections'][name]['verdict'] == 'unknown' and h['sections'][name]['state'] == 'empty'
    assert h['overall']['verdict'] == 'unknown'


def test_agent_key_reads_the_summary(client, anon):
    r = client.get(f'{B}/hub/summary', headers={'X-Agent-Key': KEY_A})
    assert r.status_code == 200 and r.get_json()['tenant'] == 'tenant-a'


def test_summary_is_read_only(client, owner):
    assert client.post(f'{B}/hub/summary', json={}).status_code in (404, 405)


# ── auth walls ──────────────────────────────────────────────────────────────
def test_unauthenticated_is_401(client, anon, platform):
    r = client.get(f'{B}/hub/summary')
    assert r.status_code == 401 and r.get_json()['code'] == 'auth_required'
    assert platform.calls == []


def test_wrong_agent_key_is_403(client, anon, platform):
    r = client.get(f'{B}/hub/summary', headers={'X-Agent-Key': 'agent-key-tenant-b'})
    assert r.status_code == 403 and r.get_json()['code'] == 'agent_key_invalid'
    assert platform.calls == []


# ── jail cell: whose data ───────────────────────────────────────────────────
def test_db_of_another_tenant_is_refused(env, owner, platform):
    from services.biz.store import BizStore
    other = BizStore(env['b'], 'tenant-b')
    other.create('contact', {'name': 'B customer'}, by='test')
    other.close()
    env['a'].mkdir(parents=True, exist_ok=True)
    shutil.copy(env['b'] / 'business.db', env['a'] / 'business.db')
    app, c = _make_client()
    r = c.get(f'{B}/hub/summary')
    assert r.status_code == 503 and r.get_json()['code'] == 'biz_tenant_mismatch'
    assert platform.calls == []


@pytest.mark.parametrize('kw', [
    {'query_string': {'tenant': 'tenant-b'}},
    {'query_string': {'tenant': 'tenant-a'}},
    {'headers': {'X-Tenant': 'tenant-b'}},
])
def test_a_tenant_parameter_never_changes_whose_data(client, owner, platform, kw):
    _seed(client)
    r = client.get(f'{B}/hub/summary', **kw)
    # The engine refuses any request that names a tenant (stricter than ignoring it), so no foreign data can
    # come back, and the platform service is never asked about the named tenant.
    assert r.status_code == 400 and r.get_json()['code'] == 'tenant_param_refused'
    assert all(t == 'tenant-a' for _, t in platform.calls)
    assert 'sections' not in (r.get_json() or {})


def test_platform_is_asked_only_for_the_containers_tenant(client, owner, platform, monkeypatch):
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    client.get(f'{B}/hub/summary')
    assert platform.calls and all(t == 'tenant-a' for _, t in platform.calls)


# ── read-throughs that cannot be reached ────────────────────────────────────
def _assert_unknown_no_number(sec, state='unreachable'):
    assert sec['verdict'] == 'unknown' and sec['state'] == state, sec
    assert sec['counts'] == {} and sec['last_activity'] is None
    assert sec['reason']


def test_unreachable_read_through_is_unknown(client, owner, monkeypatch):
    _seed(client)
    monkeypatch.setenv('BIZ_PLATFORM_API_URL', _closed_port_url())
    h = client.get(f'{B}/hub/summary').get_json()
    for name in ('leads', 'seo', 'site', 'ads'):
        _assert_unknown_no_number(h['sections'][name])
        assert 'could not be reached' in h['sections'][name]['reason']
    assert h['sections']['customers']['counts']['customers'] == 2      # local sections still measured


def test_refusing_read_through_is_unknown(client, owner, platform):
    platform.mode = 'refuse'
    h = client.get(f'{B}/hub/summary').get_json()
    for name in ('leads', 'seo', 'site', 'ads'):
        _assert_unknown_no_number(h['sections'][name])
        assert 'refused' in h['sections'][name]['reason']


def test_malformed_read_through_is_unknown(client, owner, platform):
    platform.mode = 'garbage'
    s = client.get(f'{B}/hub/summary').get_json()['sections']['leads']
    _assert_unknown_no_number(s)


def test_platform_switched_off_is_unknown(client, owner, monkeypatch, platform):
    monkeypatch.setenv('BIZ_PLATFORM_API_URL', 'off')
    h = client.get(f'{B}/hub/summary').get_json()
    for name in ('leads', 'seo', 'site', 'ads'):
        _assert_unknown_no_number(h['sections'][name])
        assert 'not connected' in h['sections'][name]['reason']
    assert platform.calls == []


# ── dev sandbox: fake data, never the dev server's real leads ───────────────
def test_sandbox_summary_never_reads_the_dev_tenants_platform_data(env, anon, monkeypatch, platform):
    monkeypatch.setenv('BIZ_SANDBOXES', 'one')
    monkeypatch.setenv('BIZ_SANDBOX_KEY_ONE', SBX_KEY)
    app, c = _make_client()
    try:
        r = c.post(f'{B}/contact', json={'data': {'name': 'Sample A'}, 'source': SRC}, headers={'X-Agent-Key': SBX_KEY})
        assert r.status_code == 201
        h = c.get(f'{B}/hub/summary', headers={'X-Agent-Key': SBX_KEY}).get_json()
    finally:
        for store in list(app.extensions.get('biz', {}).values()):
            if hasattr(store, 'close'):
                store.close()
    assert h['sandbox'] == 'one' and h['tenant'] == 'tenant-a-sbx-one'
    assert h['sections']['customers']['counts']['customers'] == 1
    for name in ('leads', 'seo', 'site', 'ads'):
        _assert_unknown_no_number(h['sections'][name], state='sandbox')
    assert platform.calls == []


def test_sdk_exposes_hub_summary(client, anon):
    js = client.get('/jb/v1/jb.js').get_data(as_text=True)
    assert "hub: {" in js and "'/hub/summary'" in js
    md = client.get('/jb/v1/sdk.md').get_data(as_text=True)
    assert 'jb.hub.summary()' in md and '/api/biz/v1/hub/summary' in md


# ── ads (2026-11-30): the platform ads store read-through ───────────────────
def test_ads_live_counts_come_from_the_store(client, owner, platform):
    platform.ads = _ads_live()
    r = client.get(f'{B}/hub/summary')
    sec = r.get_json()['sections']['ads']
    assert sec['state'] == 'live' and sec['verdict'] == 'ok' and sec['source'] == 'platform', sec
    c = sec['counts']
    assert (c['campaigns'], c['campaigns_enabled'], c['spend'], c['clicks'], c['impressions'], c['conversions_google']) \
        == (2, 1, 24.68, 8, 200, 3.0)
    assert c['last_run_status'] == 'ok' and c['window_from'] and c['window_to']
    assert 'Google-counted' in sec['reason'] and '$' not in sec['reason']
    assert {t for p, t in platform.calls if p.startswith('/api/ads/v1/')} == {'tenant-a'}
    assert 'Ads Campaign Secret Name' not in r.get_data(as_text=True)          # counts only, never row content


def test_ads_store_answering_for_another_business_is_refused(client, owner, platform):
    # a leaky store (planted): answers tenant-b's numbers to tenant-a's container -> never shown
    platform.ads = _ads_live(answer_as='tenant-b')
    sec = client.get(f'{B}/hub/summary').get_json()['sections']['ads']
    _assert_unknown_no_number(sec)
    assert 'another business' in sec['reason']


def test_ads_partial_window_gives_no_sums(client, owner, platform):
    platform.ads = _ads_live(day_total=999)            # the store holds more rows than it returned: never a partial sum
    c = client.get(f'{B}/hub/summary').get_json()['sections']['ads']['counts']
    assert 'spend' not in c and 'clicks' not in c and c['campaigns'] == 2


def test_ads_unknown_cost_is_not_summed_as_zero(client, owner, platform):
    platform.ads = _ads_live(day_rows=[{'date': NOW.date().isoformat(), 'campaign_id': '901', 'cost_micros': None,
                                        'clicks': 1, 'impressions': 5, 'conversions': 0}])
    c = client.get(f'{B}/hub/summary').get_json()['sections']['ads']['counts']
    assert c['spend'] is None and c['clicks'] == 1


@pytest.mark.parametrize('kw,verdict,words', [
    ({'run_age_h': 24 * 5}, 'warn', '5 days old'),
    ({'run_status': 'failed'}, 'bad', 'failed'),
    ({'run_status': 'partial'}, 'warn', 'partly'),
])
def test_ads_stale_or_failed_pull_is_not_ok(client, owner, platform, kw, verdict, words):
    platform.ads = _ads_live(**kw)
    sec = client.get(f'{B}/hub/summary').get_json()['sections']['ads']
    assert sec['verdict'] == verdict and words in sec['reason'], sec


# ── pack:ads: the human-authored ads records (owner requests, updates, tests, go-live) ─
KEY_B = 'agent-key-tenant-b'
AK = {'X-Agent-Key': KEY_A}


def _enable_ads(c, headers=AK):
    r = c.post(f'{B}/packs/ads/enable', json={'source': SRC}, headers=headers)
    assert r.status_code == 200, r.get_json()


def test_ads_board_needs_the_pack(client, anon):
    r = client.get(f'{B}/ads/board', headers=AK)
    assert r.status_code == 404 and r.get_json()['code'] == 'pack_not_enabled'


def test_agent_writes_open_text_records_and_the_board_counts_them(client, anon, platform):
    _enable_ads(client)
    free = 'Owner said on the phone he wants weekends off in winter; ask again in March. Anything goes in here.'
    req = _c(client, 'task', {'title': 'Ads only on weekdays', 'status': 'in_progress', 'ads_request': True,
                              'notes': free, 'ads_quotes': [{'ts': _iso(NOW), 'channel': 'text', 'text': 'weekdays only'}]},
             headers=AK)
    _c(client, 'task', {'title': 'Pay the invoice', 'status': 'open'}, headers=AK)      # a normal task: not an ads request
    _c(client, 'task', {'title': 'Old ask', 'status': 'not_doing', 'ads_request': True}, headers=AK)
    u1 = _c(client, 'ads_update', {'title': 'Account connected', 'kind': 'account', 'open': True, 'body': free}, headers=AK)
    _c(client, 'ads_update', {'title': 'Still waiting', 'kind': 'ask', 'open': True}, headers=AK)
    _c(client, 'ads_update', {'title': 'Settled', 'kind': 'result', 'closes_id': u1['id']}, headers=AK)
    _c(client, 'ads_experiment', {'name': 'Whole account', 'status': 'queued', 'body': free,
                                  'variants': {'all': 'all campaigns'}}, headers=AK)
    _c(client, 'ads_go_live_step', {'n': 1, 'title': 'Say the go-ahead', 'status': 'done', 'who': ['owner']}, headers=AK)
    _c(client, 'ads_go_live_step', {'n': 2, 'title': 'Build campaigns', 'status': 'waiting_on_host'}, headers=AK)
    _c(client, 'ads_config', {'brand': 'Example Co', 'timezone': 'America/Toronto', 'currency': 'CAD', 'body': free,
                              'gauges': [{'key': 'cpl', 'label': 'Cost per lead', 'direction': 'above', 'stop_line': 60}]},
       headers=AK)
    # the open text comes back exactly as written
    got = client.get(f'{B}/task/{req["id"]}', headers=AK).get_json()
    assert got['data']['notes'] == free and got['data']['ads_request'] is True
    b = client.get(f'{B}/ads/board', headers=AK).get_json()
    assert b['tenant'] == 'tenant-a' and b['config']['exists'] is True and b['empty'] is False
    L = b['lists']
    assert (L['owner_requests']['total'], L['owner_requests']['open']) == (2, 1)
    assert (L['ads_update']['total'], L['ads_update']['open']) == (3, 1)
    assert (L['ads_go_live_step']['total'], L['ads_go_live_step']['done']) == (2, 1)
    assert L['ads_experiment']['by_status'] == {'queued': 1}
    assert free not in json.dumps(b)                                   # the board is counts, never content
    w = client.get(f'{B}/hub/summary', headers=AK).get_json()['sections']['ads']['work']
    assert w == {'settings': True, 'owner_requests_open': 1, 'owner_requests': 2, 'updates_open': 1,
                 'go_live_done': 1, 'go_live_steps': 2, 'tests': 1}


def test_a_second_ads_config_is_refused(client, anon):
    _enable_ads(client)
    _c(client, 'ads_config', {'brand': 'One'}, headers=AK)
    r = client.post(f'{B}/ads_config', json={'data': {'brand': 'Two'}, 'source': SRC}, headers=AK)
    assert r.status_code == 409 and r.get_json()['code'] == 'ads_config_exists'


def test_ads_updates_are_insert_only(client, anon):
    _enable_ads(client)
    u = _c(client, 'ads_update', {'title': 'A note'}, headers=AK)
    r = client.patch(f'{B}/ads_update/{u["id"]}', json={'data': {'title': 'changed'}, 'source': SRC},
                     headers={**AK, 'If-Match': str(u['version'])})
    assert r.status_code == 409 and r.get_json()['code'] == 'append_only'


def test_agent_write_without_a_source_is_refused(client, anon):
    _enable_ads(client)
    r = client.post(f'{B}/ads_update', json={'data': {'title': 'no source'}}, headers=AK)
    assert r.status_code in (400, 422), r.get_json()


def _close(app):
    for st in list(app.extensions.get('biz', {}).values()):
        if hasattr(st, 'close'):
            st.close()


def _client_for(monkeypatch, tenant, db_dir, key):
    monkeypatch.setenv('JAMBOT_TENANT', tenant)
    monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))
    monkeypatch.setenv('AGENT_API_KEY', key)
    return _make_client()


def test_tenant_b_cannot_read_or_write_tenant_a_ads_records(env, anon, monkeypatch):
    """JAIL CELL: tenant A's ads records never reach tenant B, by id, by list, by board, by key or by naming A."""
    app_a, ca = _client_for(monkeypatch, 'tenant-a', env['a'], KEY_A)
    try:
        _enable_ads(ca)
        secret = 'TENANT-A PRIVATE OWNER NOTE'
        ra = _c(ca, 'ads_update', {'title': secret, 'body': secret}, headers=AK)
        rq = _c(ca, 'task', {'title': secret, 'ads_request': True, 'status': 'in_progress', 'notes': secret}, headers=AK)
    finally:
        _close(app_a)
    app_b, cb = _client_for(monkeypatch, 'tenant-b', env['b'], KEY_B)
    hb = {'X-Agent-Key': KEY_B}
    try:
        _enable_ads(cb, headers=hb)
        # by id: not found in B's cell
        assert cb.get(f'{B}/ads_update/{ra["id"]}', headers=hb).status_code == 404
        assert cb.get(f'{B}/task/{rq["id"]}', headers=hb).status_code == 404
        # by list and by board: nothing of A's
        for coll in ('ads_update', 'task'):
            body = cb.get(f'{B}/{coll}', headers=hb).get_data(as_text=True)
            assert secret not in body
        board = cb.get(f'{B}/ads/board', headers=hb).get_json()
        assert board['tenant'] == 'tenant-b' and board['lists']['ads_update']['total'] == 0 \
            and board['lists']['owner_requests']['total'] == 0
        # A's key on B's server: refused, never a fall-through
        r = cb.get(f'{B}/ads_update', headers=AK)
        assert r.status_code == 403 and r.get_json()['code'] == 'agent_key_invalid'
        # naming tenant A (query, header, body) is refused outright
        assert cb.get(f'{B}/ads_update?tenant=tenant-a', headers=hb).get_json()['code'] == 'tenant_param_refused'
        assert cb.get(f'{B}/ads/board', headers={**hb, 'X-Tenant': 'tenant-a'}).get_json()['code'] == 'tenant_param_refused'
        r = cb.post(f'{B}/ads_update', json={'data': {'title': 'x'}, 'source': SRC, 'tenant': 'tenant-a'}, headers=hb)
        assert r.status_code == 400 and r.get_json()['code'] == 'tenant_param_refused'
        # B's write lands in B only
        _c(cb, 'ads_update', {'title': 'B note'}, headers=hb)
    finally:
        _close(app_b)
    # A's database dropped into B's cell is refused (the store checks its own tenant)
    shutil.copy(env['a'] / 'business.db', env['b'] / 'business.db')
    app_x, cx = _client_for(monkeypatch, 'tenant-b', env['b'], KEY_B)
    try:
        r = cx.get(f'{B}/ads_update', headers=hb)
        assert r.status_code == 503 and r.get_json()['code'] == 'biz_tenant_mismatch'
    finally:
        _close(app_x)


# ── ads money rails (2026-12-07): limits + spend watcher verdict pass through for the ceiling tiles ─
def test_ads_guard_passes_limits_and_spend_watch_for_this_business(client, owner, platform):
    live = _ads_live()
    live['/api/ads/v1/meta'].update({
        'limits': {'set': False, 'daily_budget_ceiling_micros': None, 'max_cpc_micros': None,
                   'monthly_cap_micros': None, 'off_switch': 'dry_run', 'error': None, 'source': 'x'},
        'spend_watch': {'verdict': 'FIRE', 'ts': _iso(NOW), 'why': 'spent with no ceiling',
                        'findings': [{'code': 'no_ceiling', 'level': 'stop', 'text': 'no ceiling set'},
                                     {'code': 'x', 'level': 'loud', 'text': 'y'}],
                        'numbers': {'mtd_cost_micros': 316_610_000, 'days_elapsed': 6, 'secret': 'never'}}})
    platform.ads = live
    sec = client.get(f'{B}/hub/summary').get_json()['sections']['ads']
    g = sec['guard']
    assert g['limits'] == {'daily_budget_ceiling_micros': None, 'max_cpc_micros': None, 'monthly_cap_micros': None,
                           'weekly_cap_per_campaign_micros': None, 'schedule_days': None,
                           'set': False, 'off_switch': 'dry_run', 'error': False}
    assert g['budget_guard'] is None                                  # guard not run for this business yet
    sw = g['spend_watch']
    assert sw['verdict'] == 'FIRE' and sw['probation'] is True
    assert [f['code'] for f in sw['findings']] == ['no_ceiling', 'x'] and sw['findings'][1]['level'] == 'warn'
    assert sw['numbers'] == {'mtd_cost_micros': 316_610_000, 'days_elapsed': 6}      # only the known numbers


def test_ads_guard_is_none_when_the_store_predates_it_and_never_from_another_business(client, owner, platform):
    from services.biz import hub
    platform.ads = _ads_live()
    assert client.get(f'{B}/hub/summary').get_json()['sections']['ads']['guard'] is None
    hub.clear_cache()
    other = _ads_live(answer_as='tenant-b')
    other['/api/ads/v1/meta']['limits'] = {'daily_budget_ceiling_micros': 1_000_000}
    platform.ads = other
    sec = client.get(f'{B}/hub/summary').get_json()['sections']['ads']
    assert 'guard' not in sec and sec['verdict'] == 'unknown'


# ── budget guard card (2026-12-07): the host guard that lowers budgets / pauses at the cap, passed through filtered ─
def test_ads_budget_guard_card_passes_known_fields_only(client, owner, platform):
    live = _ads_live()
    live['/api/ads/v1/meta'].update({
        'limits': {'set': True, 'daily_budget_ceiling_micros': 23_000_000, 'max_cpc_micros': 12_000_000,
                   'monthly_cap_micros': 500_000_000, 'weekly_cap_per_campaign_micros': 50_000_000,
                   'schedule_days': ['MON', 'FRI', 'NOPE'], 'off_switch': 'live', 'error': None},
        'budget_guard': {'state': 'over_pace_lowered', 'ts': _iso(NOW), 'headline': 'Over pace: lowering 2 daily budget(s)',
                         'cap_set': True, 'caps': {'monthly_cap_micros': 500_000_000, 'evidence': {'x': 'never'}},
                         'numbers': {'mtd_cost_micros': 300_000_000, 'pct_of_cap': 60.0, 'month': '2026-12',
                                     'secret': 'never', 'week': [{'campaign_id': '1', 'name': 'Core', 'status': 'ENABLED',
                                                                  'wtd_cost_micros': 20_000_000, 'extra': 'never'}]},
                         'last_action': {'kind': 'lower_budgets', 'at': _iso(NOW), 'applied': True, 'verified': True,
                                         'approval_id': 'internal', 'ops': [{'label': 'Core', 'op': 'campaign_budget_decrease',
                                                                             'from': 16_000_000, 'to': 8_000_000}]},
                         'kill_switch': {'active': False, 'path': '<platform-volume>/x'},
                         'findings': [], 'record_path': '/never'}})
    platform.ads = live
    g = client.get(f'{B}/hub/summary').get_json()['sections']['ads']['guard']
    assert g['limits']['weekly_cap_per_campaign_micros'] == 50_000_000 and g['limits']['schedule_days'] == ['MON', 'FRI']
    bg = g['budget_guard']
    assert bg['state'] == 'over_pace_lowered' and bg['cap_set'] is True and bg['probation'] is True
    assert bg['caps']['monthly_cap_micros'] == 500_000_000 and 'evidence' not in bg['caps']
    assert bg['numbers']['mtd_cost_micros'] == 300_000_000 and bg['numbers']['pct_of_cap'] == 60.0
    assert 'secret' not in bg['numbers'] and 'extra' not in bg['numbers']['week'][0]
    assert bg['last_action']['kind'] == 'lower_budgets' and 'approval_id' not in bg['last_action']
    assert bg['last_action']['ops'] == [{'label': 'Core', 'op': 'campaign_budget_decrease', 'from': 16_000_000, 'to': 8_000_000}]
    assert bg['kill_switch_on'] is False and 'record_path' not in bg


def test_ads_budget_guard_no_cap_is_loud_and_unknown_state_is_dropped(client, owner, platform):
    from services.biz import hub
    live = _ads_live()
    live['/api/ads/v1/meta']['budget_guard'] = {'state': 'no_cap', 'cap_set': False, 'headline': 'NO CAP SET: ...'}
    platform.ads = live
    bg = client.get(f'{B}/hub/summary').get_json()['sections']['ads']['guard']['budget_guard']
    assert bg['state'] == 'no_cap' and bg['cap_set'] is False and bg['headline'].startswith('NO CAP SET')
    hub.clear_cache()
    live = _ads_live()
    live['/api/ads/v1/meta']['budget_guard'] = {'state': 'raise_budget', 'cap_set': True}
    platform.ads = live
    assert client.get(f'{B}/hub/summary').get_json()['sections']['ads']['guard']['budget_guard'] is None

"""Who may use /checkpoints/snapshot and /openclaw-ui/, and where each of them connects (SEC-100).

1. POST /checkpoints/snapshot (routes/registry.py) needs a Clerk session or the agent key, publishes only
   to https://api.pinokio.co, and reports a redirect from it as a failed publish.
2. /openclaw-ui/<path> (routes/canvas.py) needs a Clerk session or the agent key, stays below the gateway's
   /openclaw-ui/ basePath and does not follow redirects. The signed-in SPA and the /openclaw-ui WebSocket
   (exact path, self-authenticating admin) pass.
"""
import http.server
import json
import threading

import pytest

AGENT_KEY = 'test-agent-key-sec100b'


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    monkeypatch.setenv('GIT_COMMIT', 'deadbeef' * 5)   # the image bakes one; stands in for it here
    from app import create_app
    import routes.canvas as canvas
    from routes.registry import registry_bp
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    for bp in (canvas.canvas_bp, registry_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    return app.test_client()


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if user else None)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: user)


class _Listener:
    """A local HTTP server standing in for another service; records every request."""

    def __init__(self, status=200, location=None):
        self.hits = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get('Content-Length') or 0)
                if n:
                    self.rfile.read(n)
                outer.hits.append((self.command, self.path, self.headers.get('Authorization')))
                body = json.dumps({'internal': 'INTERNAL-SECRET'}).encode()
                self.send_response(status)
                if location:
                    self.send_header('Location', location)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        self.httpd = http.server.HTTPServer(('127.0.0.1', 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def listener():
    s = _Listener()
    yield s
    s.close()


# ── 1. /checkpoints/snapshot ─────────────────────────────────────────────────────────────────────

def _snapshot(client, registry, **headers):
    return client.post(f'/checkpoints/snapshot?publish=1&registry={registry}',
                       headers={'X-Registry-Token': 'caller-token', **headers})


def test_snapshot_signed_out_is_refused_by_the_gate(client, monkeypatch, listener):
    _as(monkeypatch, None)
    r = _snapshot(client, f'http://127.0.0.1:{listener.port}/any/other/path%3F',
                  **{'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 401 and r.get_json()['code'] == 'auth_required'
    assert listener.hits == []


def test_snapshot_signed_in_refuses_another_registry(client, monkeypatch, listener):
    _as(monkeypatch, 'user_123')
    r = _snapshot(client, f'http://127.0.0.1:{listener.port}/x%3F')
    assert r.status_code == 400 and r.get_json()['error'] == 'registry_not_allowed'
    assert listener.hits == [], 'the server contacted a caller-chosen registry'
    assert b'INTERNAL-SECRET' not in r.data


@pytest.fixture()
def recorded_post(monkeypatch):
    import routes.registry as registry
    calls = []

    class _Resp:
        status_code = 200
        ok = True
        text = '{}'

        def json(self):
            return {'id': 'cp-1'}

    def fake_post(url, **kw):
        calls.append((url, kw))
        return _Resp()

    monkeypatch.setattr(registry.requests, 'post', fake_post)
    return calls, _Resp


def test_snapshot_signed_in_default_registry_publishes_to_pinokio_only(client, monkeypatch, recorded_post):
    calls, _ = recorded_post
    _as(monkeypatch, 'user_123')
    r = client.post('/checkpoints/snapshot?publish=1', headers={'X-Registry-Token': 't'})
    assert r.status_code == 200 and r.get_json()['ok'] is True
    assert len(calls) == 1 and calls[0][0] == 'https://api.pinokio.co/checkpoints'
    assert calls[0][1].get('allow_redirects') is False


def test_snapshot_explicit_pinokio_registry_still_allowed(client, monkeypatch, recorded_post):
    calls, _ = recorded_post
    _as(monkeypatch, 'user_123')
    r = _snapshot(client, 'https://api.pinokio.co/')
    assert r.status_code == 200 and len(calls) == 1


def test_snapshot_registry_redirect_is_a_failure(client, monkeypatch, recorded_post):
    calls, resp = recorded_post
    resp.status_code = 302
    _as(monkeypatch, 'user_123')
    r = client.post('/checkpoints/snapshot?publish=1', headers={'X-Registry-Token': 't'})
    assert r.status_code == 502 and r.get_json()['ok'] is False


# ── 2. /openclaw-ui/<path> ───────────────────────────────────────────────────────────────────────

@pytest.fixture()
def gateway(monkeypatch):
    """Record every request the Control UI proxy sends to the gateway (no network)."""
    import routes.canvas as canvas
    calls = []

    class _Resp:
        status_code = 200
        headers = {'content-type': 'text/html'}

        def iter_content(self, chunk_size=8192):
            yield b'<html>control ui</html>'

    class _Fake:
        def __getattr__(self, name):
            if name in ('get', 'post', 'put', 'delete', 'patch'):
                def f(url, **kw):
                    calls.append((name, url, kw))
                    return _Resp()
                return f
            raise AttributeError(name)

    monkeypatch.setattr(canvas, 'http_requests', _Fake())
    return calls


@pytest.mark.parametrize('method,path', [
    ('GET', '/openclaw-ui/'), ('GET', '/openclaw-ui/index.html'), ('POST', '/openclaw-ui/x'),
    ('DELETE', '/openclaw-ui/x'), ('GET', '/openclaw-ui/..%2Fv1%2Fmodels'),
])
def test_openclaw_ui_signed_out_is_refused_by_the_gate(client, monkeypatch, gateway, method, path):
    _as(monkeypatch, None)
    r = client.open(path, method=method, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 401, (path, r.status_code)
    assert gateway == []


@pytest.mark.parametrize('path', [
    '/openclaw-ui/..%2Fv1%2Fmodels', '/openclaw-ui/%2e%2e/hooks/x', '/openclaw-ui/%2E%2E%2Fv1/models',
    '/openclaw-ui/assets/..%2F..%2Fv1%2Fmodels', '/openclaw-ui/%252e%252e%252fv1%252fmodels',
    '/openclaw-ui/..%5Cv1', '/openclaw-ui/.%2Fx', '/openclaw-ui/%2Fv1%2Fmodels',
])
def test_openclaw_ui_signed_in_stays_below_the_base_path(client, monkeypatch, gateway, path):
    _as(monkeypatch, 'user_123')
    r = client.get(path)
    if r.status_code == 308:
        # Werkzeug's merge_slashes answers '//x' with a redirect to the merged path itself; that
        # stays under /openclaw-ui/ and contacts nothing.
        assert '/openclaw-ui/' in r.headers['Location'] and '..' not in r.headers['Location']
    else:
        assert r.status_code == 400, (path, r.status_code)
    assert gateway == [], f'{path} reached the gateway: {gateway}'


@pytest.mark.parametrize('path,upstream', [
    ('/openclaw-ui/', 'http://openclaw:18789/openclaw-ui/'),
    ('/openclaw-ui/index.html', 'http://openclaw:18789/openclaw-ui/index.html'),
    ('/openclaw-ui/assets/index-Abc123.js', 'http://openclaw:18789/openclaw-ui/assets/index-Abc123.js'),
    ('/openclaw-ui/assets/vendor..min.js', 'http://openclaw:18789/openclaw-ui/assets/vendor..min.js'),
])
def test_openclaw_ui_signed_in_spa_still_proxied(client, monkeypatch, gateway, path, upstream):
    _as(monkeypatch, 'user_123')
    r = client.get(path)
    assert r.status_code == 200 and b'control ui' in r.data
    assert len(gateway) == 1 and gateway[0][1] == upstream
    assert gateway[0][2].get('allow_redirects') is False


def test_openclaw_ui_websocket_path_still_reaches_its_own_handler(client, monkeypatch):
    # The WS route (server.py openclaw_ui_websocket) authenticates itself as an admin; the gate must
    # let the exact path through. The factory app has no socket routes, so the handler's absence
    # shows as 404 -- what matters is that the GATE did not answer (401 / 302).
    _as(monkeypatch, None)
    r = client.get('/openclaw-ui', headers={'Upgrade': 'websocket', 'Origin': 'http://localhost'})
    assert r.status_code not in (401, 302), r.status_code

"""SEC-100: /website-dev and /canvas-proxy go through the normal auth gate, and the dev-server proxy
passes redirects to the browser without following them.

Signed-in and agent-key callers reach both handlers; a redirect to the dev server's own pages stays below
/website-dev. /pages/ keeps its own gate.
"""
import http.server
import threading

import pytest

AGENT_KEY = 'test-agent-key-sec100'


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    from app import create_app
    import routes.canvas as canvas
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    if 'canvas' not in app.blueprints:
        app.register_blueprint(canvas.canvas_bp)
    return app.test_client()


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if user else None)
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: user)


class _FakeResp:
    status_code = 200
    headers = {'content-type': 'text/plain'}
    content = b'dev-server-body'

    def iter_content(self, chunk_size=8192):
        yield self.content


@pytest.fixture()
def upstream(monkeypatch):
    """Record every outbound call the dev proxy makes (no network)."""
    import routes.canvas as canvas
    calls = []

    class _Fake:
        def _rec(self, method):
            def f(url, **kw):
                calls.append((method, url, kw))
                return _FakeResp()
            return f

        def __getattr__(self, name):
            if name in ('get', 'post', 'put', 'delete'):
                return self._rec(name)
            raise AttributeError(name)

    monkeypatch.setattr(canvas, 'http_requests', _Fake())
    return calls


# ── signed out: the gate answers, the handler never runs ────────────────────────────────────────

@pytest.mark.parametrize('method,path', [
    ('GET', '/website-dev/x'), ('GET', '/website-dev/'), ('GET', '/website-dev'), ('GET', '/canvas-proxy'),
])
def test_signed_out_navigation_is_redirected_to_login(client, monkeypatch, upstream, method, path):
    _as(monkeypatch, None)
    r = client.open(path, method=method, headers={'Sec-Fetch-Dest': 'document'})
    assert r.status_code == 302 and '/?redirect=' in r.headers['Location'], (r.status_code, r.data[:80])
    assert b'Dev server unavailable' not in r.data and b'Canvas Error' not in r.data
    assert upstream == []


@pytest.mark.parametrize('method', ['POST', 'PUT', 'DELETE'])
def test_signed_out_write_gets_401(client, monkeypatch, upstream, method):
    _as(monkeypatch, None)
    r = client.open('/website-dev/x', method=method)
    assert r.status_code == 401 and upstream == []


@pytest.mark.parametrize('path', ['/website-dev/x', '/canvas-proxy'])
def test_signed_out_api_call_gets_401(client, monkeypatch, upstream, path):
    _as(monkeypatch, None)
    r = client.get(path, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 401 and r.get_json()['code'] == 'auth_required'
    assert upstream == []


def test_wrong_agent_key_is_not_a_session(client, monkeypatch, upstream):
    _as(monkeypatch, None)
    r = client.get('/website-dev/x', headers={'X-Agent-Key': 'not-the-key', 'X-Requested-With': 'x'})
    assert r.status_code == 401 and upstream == []


# ── signed in / agent key: the handler still runs ───────────────────────────────────────────────

def test_signed_in_reaches_dev_proxy(client, monkeypatch, upstream):
    _as(monkeypatch, 'user_123')
    r = client.get('/website-dev/about?a=1')
    assert r.status_code == 200 and r.data == b'dev-server-body'
    assert len(upstream) == 1
    method, url, kw = upstream[0]
    assert method == 'get' and url.startswith('http://localhost:') and url.endswith('/about')


def test_agent_key_reaches_dev_proxy(client, monkeypatch, upstream):
    _as(monkeypatch, None)
    r = client.get('/website-dev/x', headers={'X-Agent-Key': AGENT_KEY})
    assert r.status_code == 200 and len(upstream) == 1


def test_signed_in_reaches_canvas_proxy_handler(client, monkeypatch):
    _as(monkeypatch, 'user_123')
    r = client.get('/canvas-proxy')
    # the live.html file does not exist in a test tree: the HANDLER's own error page proves it ran
    assert r.status_code == 500 and b'Canvas Error' in r.data


@pytest.mark.parametrize('method', ['get', 'post', 'put', 'delete'])
def test_every_proxy_method_disables_redirects(client, monkeypatch, upstream, method):
    _as(monkeypatch, 'user_123')
    client.open('/website-dev/x', method=method.upper())
    assert len(upstream) == 1 and upstream[0][2].get('allow_redirects') is False


# ── a real upstream redirect is not followed ─────────────────────────────────────────────────────

class _Server:
    def __init__(self, handler):
        self.hits = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                outer.hits.append((self.command, self.path))
                handler(self)

            do_GET = do_POST = do_PUT = do_DELETE = _any

        self.httpd = http.server.HTTPServer(('127.0.0.1', 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def redirect_pair(monkeypatch):
    def target_handler(h):
        h.send_response(200)
        h.send_header('Content-Type', 'text/plain')
        h.end_headers()
        h.wfile.write(b'internal-target-body')

    target = _Server(target_handler)

    def dev_handler(h):
        length = int(h.headers.get('Content-Length') or 0)
        if length:
            h.rfile.read(length)
        h.send_response(302)
        h.send_header('Location', f'http://127.0.0.1:{target.port}/secret')
        h.send_header('Content-Type', 'text/plain')
        h.send_header('Content-Length', '0')
        h.end_headers()

    dev = _Server(dev_handler)
    import routes.canvas as canvas
    monkeypatch.setattr(canvas, 'WEBSITE_DEV_PORT', dev.port)
    yield dev, target
    dev.close()
    target.close()


@pytest.mark.parametrize('content_type', ['text/html; charset=utf-8', 'text/plain'])
@pytest.mark.parametrize('sent,passed_on', [
    ('/about/', '/website-dev/about/'),
    ('/', '/website-dev/'),
    ('/website-dev/about/', '/website-dev/about/'),
    ('about/', '/website-dev/docs/about/'),
    ('?page=2', '/website-dev/docs/x?page=2'),
    ('../../../etc', '/website-dev/etc'),
    ('http://localhost:{port}/about/?a=1#b', '/website-dev/about/?a=1#b'),
    ('http://127.0.0.1:{port}/about', '/website-dev/about'),
    ('http://localhost:1/secret', None),
    ('https://elsewhere.example/x', None),
    ('//elsewhere.example/x', None),
    ('javascript:alert(1)', None),
    ('http://localhost:notaport/x', None),
])
def test_dev_redirect_stays_in_the_preview(client, monkeypatch, content_type, sent, passed_on):
    import routes.canvas as canvas

    class _Redirect(_FakeResp):
        status_code = 301
        headers = {'content-type': content_type, 'Location': sent.format(port=canvas.WEBSITE_DEV_PORT)}

    # requests' headers ignore case; a plain dict does not
    _Redirect.headers['location'] = _Redirect.headers['Location']

    class _Fake:
        def get(self, url, **kw):
            return _Redirect()

    monkeypatch.setattr(canvas, 'http_requests', _Fake())
    _as(monkeypatch, 'user_123')
    r = client.get('/website-dev/docs/x')
    assert r.status_code == 301
    assert r.headers.getlist('Location') == ([passed_on] if passed_on else [])


@pytest.mark.parametrize('method', ['GET', 'POST', 'PUT', 'DELETE'])
def test_upstream_redirect_is_not_followed(client, monkeypatch, redirect_pair, method):
    dev, target = redirect_pair
    _as(monkeypatch, 'user_123')
    r = client.open('/website-dev/x', method=method)
    assert len(dev.hits) == 1
    assert target.hits == [], 'the proxy followed the upstream redirect to a second listener'
    assert b'internal-target-body' not in r.data
    assert r.status_code == 302

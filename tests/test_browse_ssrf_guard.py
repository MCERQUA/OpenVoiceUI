"""SSRF guard for the co-browsing service (deploy/browse-service/server.py).

Covers:
  - _validate_url refusing every non-public address form, including IPv4-mapped,
    6to4, Teredo, NAT64, IPv4-compatible and site-local IPv6, plus decimal/octal/
    hex IPv4 spellings;
  - the loopback egress-guard proxy that every direct-egress browser context is
    forced through (so redirects, client-side navigation, subresources and DNS
    rebinding cannot reach internal hosts), with a positive control proving the
    proxy really forwards allowed traffic;
  - /session/start validating the URL and any caller-supplied proxy BEFORE it
    replaces/evicts sessions;
  - OVU's /api/browse/start no longer forwarding a caller-supplied proxy;
  - an end-to-end Chromium check (skipped unless playwright + a browser are
    installed, e.g. inside the jambot-browse image).
"""
import asyncio
import importlib.util
import os
import socket
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_PY = os.path.join(ROOT, "deploy", "browse-service", "server.py")


def _stub_missing_deps():
    """server.py imports aiohttp/playwright/psutil at module load. The OVU test
    environment may not have the first two; stub just enough to import."""
    stubbed = set()
    try:
        import aiohttp  # noqa: F401
        from aiohttp import web  # noqa: F401
    except ImportError:
        aiohttp = types.ModuleType("aiohttp")
        web = types.ModuleType("aiohttp.web")

        class _HTTPError(Exception):
            def __init__(self, reason=None, **_kw):
                super().__init__(reason)
                self.reason = reason

        for name in ("HTTPBadRequest", "HTTPUnauthorized", "HTTPNotFound",
                     "HTTPServiceUnavailable"):
            setattr(web, name, type(name, (_HTTPError,), {}))
        web.WebSocketResponse = object
        aiohttp.web = web
        aiohttp.WSMsgType = types.SimpleNamespace(TEXT=1, CLOSE=8, ERROR=258)
        sys.modules["aiohttp"] = aiohttp
        sys.modules["aiohttp.web"] = web
        stubbed.add("aiohttp")
    try:
        import playwright.async_api  # noqa: F401
    except ImportError:
        pw = types.ModuleType("playwright")
        api = types.ModuleType("playwright.async_api")
        api.async_playwright = None
        pw.async_api = api
        sys.modules["playwright"] = pw
        sys.modules["playwright.async_api"] = api
        stubbed.add("playwright")
    try:
        import psutil  # noqa: F401
    except ImportError:
        ps = types.ModuleType("psutil")
        ps.virtual_memory = lambda: types.SimpleNamespace(percent=0.0)
        sys.modules["psutil"] = ps
        stubbed.add("psutil")
    return stubbed


_STUBBED = _stub_missing_deps()
_spec = importlib.util.spec_from_file_location("browse_service_server", SERVER_PY)
bs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bs)


@pytest.fixture(autouse=True)
def _no_env_residential_proxy(monkeypatch):
    """The service-level residential proxy (BROWSE_PROXY_SERVER) may be set in
    the environment running the tests; these tests are about DIRECT egress."""
    monkeypatch.setattr(bs, "PROXY_SERVER", "")


# ── 1. _validate_url ────────────────────────────────────────────────────────
BLOCKED_URLS = [
    "http://127.0.0.1/",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.1/",
    "http://172.17.0.1:5001/",
    "http://192.168.1.1/",
    "http://0.0.0.0/",
    "http://198.51.100.7/",
    "http://[::1]/",
    "http://[::]/",
    "http://[fd00::1]/",
    "http://[fe80::1]/",
    # IPv4-mapped IPv6 → judged by the embedded IPv4
    "http://[::ffff:127.0.0.1]:8712/health",
    "http://[::ffff:169.254.169.254]/",
    "http://[::ffff:10.0.0.1]/",
    # transition / translation / legacy IPv6 forms
    "http://[2002:7f00:1::]/",            # 6to4 wrapping 127.0.0.1
    "http://[2002:a9fe:a9fe::1]/",        # 6to4 wrapping 169.254.169.254
    "http://[2001::]/",                   # Teredo
    "http://[2001:0:4136:e378:8000:63bf:3fff:fdd2]/",
    "http://[fec0::1]/",                  # site-local
    "http://[64:ff9b::7f00:1]/",          # NAT64 of 127.0.0.1
    "http://[::127.0.0.1]/",              # IPv4-compatible
    # alternate IPv4 spellings that resolvers accept
    "http://2130706433/",                 # decimal 127.0.0.1
    "http://0x7f.1/",
    "http://017700000001/",
    "http://localhost:8712/health",
    # non-http(s)
    "file:///etc/passwd",
    "ftp://93.184.215.14/",
]


@pytest.mark.parametrize("url", BLOCKED_URLS)
def test_validate_url_blocks_non_public(url):
    ok, reason = bs._validate_url(url)
    assert not ok, f"{url} should be refused, got {reason!r}"


@pytest.mark.parametrize("url", [
    "http://93.184.215.14/",
    "https://[2606:4700:4700::1111]/",
    "http://[::ffff:93.184.215.14]/",     # mapped PUBLIC v4 stays allowed
])
def test_validate_url_allows_public_literals(url):
    ok, reason = bs._validate_url(url)
    assert ok, f"{url} should be allowed, got {reason!r}"


def test_shared_address_space_is_blocked():
    """RFC 6598 shared space (carrier NAT / overlay VPNs), built from the
    network so no host address is written out literally."""
    import ipaddress
    net = ipaddress.ip_network("100.64.0.0/10")
    for ip in (net[1], net[-2], ipaddress.ip_address(f"::ffff:{net[1]}")):
        assert bs._ip_is_blocked(ip), ip
        assert not bs._validate_url(f"http://[{ip}]/" if ip.version == 6
                                    else f"http://{ip}/")[0]


def test_any_private_record_blocks_the_host(monkeypatch):
    """A name with one public and one private record is refused."""
    def fake_gai(host, *a, **k):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 0)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:127.0.0.1", 0, 0, 0)),
        ]
    monkeypatch.setattr(bs.socket, "getaddrinfo", fake_gai)
    assert bs._host_is_blocked("mixed.example")


def test_caller_proxy_must_be_public():
    assert not bs._validate_caller_proxy({"server": "http://169.254.169.254:80"})[0]
    assert not bs._validate_caller_proxy({"server": "http://127.0.0.1:3128"})[0]
    assert not bs._validate_caller_proxy({"server": "[::ffff:10.0.0.5]:3128"})[0]
    assert not bs._validate_caller_proxy("http://93.184.215.14:3128")[0]
    assert bs._validate_caller_proxy({"server": "http://93.184.215.14:3128"})[0]


def test_caller_proxy_allowlist(monkeypatch):
    monkeypatch.setattr(bs, "_ALLOWED_PROXY_HOSTS", {"10.9.8.7"})
    assert bs._validate_caller_proxy({"server": "http://10.9.8.7:3128"})[0]


# ── 2. egress guard proxy ───────────────────────────────────────────────────
SECRET = b"INTERNAL-SECRET-7f3a"


async def _origin(received):
    """Tiny internal HTTP server on loopback; records each request head."""
    async def handle(reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            received.append(head.decode("latin-1"))
            body = SECRET
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                         b"Access-Control-Allow-Origin: *\r\n"
                         b"Content-Length: " + str(len(body)).encode() +
                         b"\r\n\r\n" + body)
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _raw(port, data, read_all=True):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(data)
    await w.drain()
    out = await asyncio.wait_for(r.read(-1) if read_all else r.read(4096), 10)
    w.close()
    return out


def _run(coro):
    return asyncio.run(coro)


def test_proxy_refuses_plain_http_to_loopback():
    async def go():
        received = []
        srv, oport = await _origin(received)
        guard = bs.EgressGuardProxy()
        await guard.start()
        try:
            out = await _raw(guard.port, (
                f"GET http://127.0.0.1:{oport}/secret HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{oport}\r\n\r\n").encode())
        finally:
            await guard.stop()
            srv.close()
        return out, received, guard.refused
    out, received, refused = _run(go())
    assert out.startswith(b"HTTP/1.1 403")
    assert SECRET not in out
    assert received == [], "the internal origin must never be contacted"
    assert refused == 1


@pytest.mark.parametrize("target", [
    "127.0.0.1:{p}", "[::ffff:127.0.0.1]:{p}", "localhost:{p}",
    "169.254.169.254:80", "[2002:7f00:1::]:{p}",
])
def test_proxy_refuses_connect_to_internal(target):
    async def go():
        received = []
        srv, oport = await _origin(received)
        guard = bs.EgressGuardProxy()
        await guard.start()
        try:
            t = target.format(p=oport)
            out = await _raw(guard.port, f"CONNECT {t} HTTP/1.1\r\nHost: {t}\r\n\r\n".encode())
        finally:
            await guard.stop()
            srv.close()
        return out, received
    out, received = _run(go())
    assert out.startswith(b"HTTP/1.1 403"), out[:80]
    assert received == []


def test_proxy_forwards_allowed_traffic(monkeypatch):
    """Positive control: when the policy allows the target, the proxy really
    forwards (plain http in origin-form + Connection: close, and CONNECT)."""
    real = bs._ip_is_blocked
    monkeypatch.setattr(bs, "_ip_is_blocked",
                        lambda ip: False if str(ip) == "127.0.0.1" else real(ip))

    async def go():
        received = []
        srv, oport = await _origin(received)
        guard = bs.EgressGuardProxy()
        await guard.start()
        try:
            plain = await _raw(guard.port, (
                f"GET http://127.0.0.1:{oport}/secret?x=1 HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{oport}\r\nProxy-Connection: keep-alive\r\n\r\n").encode())
            r, w = await asyncio.open_connection("127.0.0.1", guard.port)
            w.write(f"CONNECT 127.0.0.1:{oport} HTTP/1.1\r\n\r\n".encode())
            await w.drain()
            established = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
            w.write(b"GET /tunnel HTTP/1.1\r\nHost: x\r\n\r\n")
            await w.drain()
            tunneled = await asyncio.wait_for(r.read(-1), 5)
            w.close()
        finally:
            await guard.stop()
            srv.close()
        return plain, established, tunneled, received
    plain, established, tunneled, received = _run(go())
    assert SECRET in plain
    assert established.startswith(b"HTTP/1.1 200")
    assert SECRET in tunneled
    assert received[0].startswith("GET /secret?x=1 HTTP/1.1\r\n")
    assert "Connection: close" in received[0]
    assert "Proxy-Connection" not in received[0]
    assert received[1].startswith("GET /tunnel ")


def test_proxy_never_forwards_a_second_request_on_one_connection(monkeypatch):
    """A kept-alive proxy connection must not carry a second request (to a
    different host) past the check."""
    real = bs._ip_is_blocked
    monkeypatch.setattr(bs, "_ip_is_blocked",
                        lambda ip: False if str(ip) == "127.0.0.1" else real(ip))

    async def go():
        received = []
        srv, oport = await _origin(received)
        guard = bs.EgressGuardProxy()
        await guard.start()
        try:
            out = await _raw(guard.port, (
                f"GET http://127.0.0.1:{oport}/one HTTP/1.1\r\nHost: a\r\n\r\n"
                f"GET http://169.254.169.254/two HTTP/1.1\r\nHost: b\r\n\r\n").encode())
        finally:
            await guard.stop()
            srv.close()
        return out, received
    out, received = _run(go())
    assert len(received) == 1 and received[0].startswith("GET /one ")


def test_direct_sessions_are_routed_through_the_guard():
    svc = bs.BrowseService()
    proxy = svc.egress_guard.playwright_proxy()
    assert proxy["server"].startswith("http://127.0.0.1:")
    assert "<-loopback>" in proxy["bypass"]


# ── 3. /session/start validates before touching sessions ───────────────────
needs_real_aiohttp = pytest.mark.skipif(
    "aiohttp" in _STUBBED, reason="aiohttp not installed")


class _Req:
    def __init__(self, body):
        self._body = body
        self.headers = {}

    async def json(self):
        return self._body


@needs_real_aiohttp
@pytest.mark.parametrize("body", [
    {"tenant": "t1", "url": "http://[2002:7f00:1::]/"},
    {"tenant": "t1", "url": "http://169.254.169.254/"},
    {"tenant": "t1", "url": "https://93.184.215.14/",
     "proxy": {"server": "http://169.254.169.254:80"}},
])
def test_h_start_refuses_before_starting_a_session(monkeypatch, body):
    calls = []

    async def fake_start(*a, **k):
        calls.append(a)
        raise AssertionError("start_session must not run for a refused request")
    monkeypatch.setattr(bs, "SERVICE_KEY", "")
    monkeypatch.setattr(bs, "SERVICE_MASTER", "", raising=False)
    monkeypatch.setattr(bs.svc, "start_session", fake_start)
    with pytest.raises(bs.web.HTTPBadRequest):
        _run(bs.h_start(_Req(body)))
    assert calls == []


@needs_real_aiohttp
def test_new_tab_refuses_before_opening_a_tab():
    class _Ctx:
        async def new_page(self):
            raise AssertionError("no tab may be opened for a refused URL")
    sess = types.SimpleNamespace(context=_Ctx(), lock=asyncio.Lock())
    with pytest.raises(bs.web.HTTPBadRequest):
        _run(bs.BrowseService().new_tab(sess, "http://[::ffff:169.254.169.254]/"))


# ── 4. OVU route no longer forwards a caller-supplied proxy ────────────────
def test_ovu_browse_start_does_not_forward_proxy(monkeypatch):
    from flask import Flask
    import routes.browse as rb

    sent = {}

    class _Resp:
        status_code = 200
        content = b"{}"
        text = "{}"

    def fake_post(url, json=None, **kw):
        sent["json"] = json
        return _Resp()
    monkeypatch.setattr(rb.requests, "post", fake_post)
    monkeypatch.setattr(rb, "_set_active", lambda *_a, **_k: None)
    app = Flask(__name__)
    with app.test_request_context("/api/browse/start", method="POST", json={
            "url": "https://example.com/", "width": 800,
            "proxy": {"server": "http://169.254.169.254:80"}}):
        rb.browse_start()
    assert "proxy" not in sent["json"]
    assert sent["json"]["width"] == 800


# ── 5. end to end through real Chromium (only where it is installed) ───────
def _chromium_available():
    if "playwright" in _STUBBED:
        return False
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            return os.path.exists(p.chromium.executable_path)
    except Exception:
        return False


@pytest.mark.skipif(not _chromium_available(), reason="playwright chromium not installed")
@pytest.mark.parametrize("allow_loopback", [False, True])
def test_e2e_page_cannot_reach_internal_host(monkeypatch, allow_loopback):
    """An attacker-controlled page (simulated with set_content) tries client-side
    navigation, an iframe and fetch() to a loopback 'internal' service. With the
    guard none of them can be read back; with loopback allowed (positive
    control) all of them can — proving the browser really goes via the guard."""
    if allow_loopback:
        real = bs._ip_is_blocked
        monkeypatch.setattr(bs, "_ip_is_blocked",
                            lambda ip: False if str(ip) == "127.0.0.1" else real(ip))

    async def go():
        received = []
        srv, oport = await _origin(received)
        svc = bs.BrowseService()
        await svc.startup()
        try:
            sess = await svc.start_session("e2e", "about:blank", 800, 600, None)
            internal = f"http://127.0.0.1:{oport}/secret"
            # fetch() from the page
            fetched = await sess.page.evaluate(
                "u => fetch(u).then(r => r.text()).catch(e => 'ERR ' + e)", internal)
            # iframe subresource
            await sess.page.set_content(f'<iframe src="{internal}"></iframe>')
            await sess.page.wait_for_timeout(1500)
            frame_text = ""
            for fr in sess.page.frames[1:]:
                try:
                    frame_text += await fr.content()
                except Exception:
                    pass
            # client-side top-level navigation (same effect as a 3xx redirect)
            try:
                async with sess.page.expect_navigation(timeout=8000):
                    await sess.page.evaluate(
                        "u => { setTimeout(() => { location.href = u }, 0) }", internal)
            except Exception:
                pass
            dom = {}
            for _ in range(10):        # let a (possibly failed) navigation settle
                await sess.page.wait_for_timeout(500)
                try:
                    dom = await svc.extract_dom(sess)
                    break
                except Exception:
                    continue
            return (fetched, frame_text, dom.get("text", ""), received,
                    svc.egress_guard.refused)
        finally:
            await svc.shutdown()
            srv.close()
    fetched, frame_text, dom_text, received, refused = _run(go())
    secret = SECRET.decode()
    if allow_loopback:
        # (fetch() from an opaque about:blank origin is refused by Chromium
        # itself, so the control asserts the iframe + navigation paths.)
        assert secret in frame_text and secret in dom_text
        assert len(received) >= 2
    else:
        assert secret not in fetched
        assert secret not in frame_text
        assert secret not in dom_text
        assert received == [], f"internal origin was contacted: {received!r}"
        # ...and it was the guard that refused (not some other failure)
        assert refused >= 2


@pytest.mark.skipif(not _chromium_available(), reason="playwright chromium not installed")
def test_e2e_redirect_to_internal_host_is_refused(monkeypatch):
    """A 'public' page (127.0.0.2 is treated as public for this test) passes the
    up-front URL check and answers 302 → an internal address (127.0.0.1). The
    redirect hop must be refused; the internal origin must never be contacted."""
    real = bs._ip_is_blocked
    monkeypatch.setattr(bs, "_ip_is_blocked",
                        lambda ip: False if str(ip) == "127.0.0.2" else real(ip))

    async def go():
        received = []
        srv, oport = await _origin(received)
        hops = []

        async def redirector(reader, writer):
            hops.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write((f"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{oport}/secret"
                          "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").encode())
            await writer.drain()
            writer.close()
        rsrv = await asyncio.start_server(redirector, "127.0.0.2", 0)
        rport = rsrv.sockets[0].getsockname()[1]
        svc = bs.BrowseService()
        await svc.startup()
        try:
            sess = await svc.start_session("e2e", "about:blank", 800, 600, None)
            try:
                await svc.do_action(sess, {"action": "goto",
                                           "url": f"http://127.0.0.2:{rport}/r"})
            except Exception:
                pass
            await sess.page.wait_for_timeout(500)
            dom = await svc.extract_dom(sess)
            return dom.get("text", ""), received, hops, svc.egress_guard.refused
        finally:
            await svc.shutdown()
            srv.close()
            rsrv.close()
    text, received, hops, refused = _run(go())
    assert len(hops) == 1, "positive control: the redirector itself was reached"
    assert SECRET.decode() not in text
    assert received == []
    assert refused >= 1


# ── 6. sessions WITH an egress proxy (prod: BROWSE_PROXY_SERVER is set) ─────
# The residential proxy sits on OUR private network (a tailnet node), so a
# page that can make it connect to a private address reaches that network:
# the proxy box's own loopback, its LAN, other tailnet nodes. And Chromium
# implicitly sends loopback traffic DIRECT, around any configured proxy. So a
# proxied session must still go through the guard, which vets every address
# and hands the upstream proxy only the vetted IP literal.
async def _fake_socks5(targets, require_auth=None):
    """Minimal SOCKS5 server (RFC 1928/1929). Records every CONNECT target as
    'host:port' ('name:<host>:port' when sent as a domain name) and connects
    onward only to 127.0.0.x / localhost (nothing else exists in the test)."""
    async def handle(reader, writer):
        up_w = None
        try:
            ver, n = await reader.readexactly(2)
            methods = await reader.readexactly(n)
            if require_auth:
                if 2 not in methods:
                    writer.write(b"\x05\xff"); await writer.drain(); return
                writer.write(b"\x05\x02"); await writer.drain()
                _v, ul = await reader.readexactly(2)
                user = (await reader.readexactly(ul)).decode()
                (pl,) = await reader.readexactly(1)
                pw = (await reader.readexactly(pl)).decode()
                ok = (user, pw) == require_auth
                writer.write(b"\x01\x00" if ok else b"\x01\x01"); await writer.drain()
                if not ok:
                    return
            else:
                writer.write(b"\x05\x00"); await writer.drain()
            _v, cmd, _r, atyp = await reader.readexactly(4)
            if atyp == 1:
                host = socket.inet_ntop(socket.AF_INET, await reader.readexactly(4))
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, await reader.readexactly(16))
            else:
                (ln,) = await reader.readexactly(1)
                host = "name:" + (await reader.readexactly(ln)).decode()
            port = int.from_bytes(await reader.readexactly(2), "big")
            targets.append(f"{host}:{port}")
            # Like the real box: it connects wherever it is told (names are
            # resolved on the proxy side). Only loopback exists in the test.
            dest = host[len("name:"):] if host.startswith("name:") else host
            if dest == "localhost":
                dest = "127.0.0.1"
            if not dest.startswith("127.0.0."):
                writer.write(b"\x05\x05\x00\x01" + b"\x00" * 6); await writer.drain()
                return
            up_r, up_w = await asyncio.open_connection(dest, port)
            writer.write(b"\x05\x00\x00\x01" + b"\x00" * 6); await writer.drain()
            await asyncio.gather(bs.EgressGuardProxy._pipe(reader, up_w),
                                 bs.EgressGuardProxy._pipe(up_r, writer))
        except Exception:
            pass
        finally:
            for w in (writer, up_w):
                if w is not None:
                    w.close()
    srv = await asyncio.start_server(handle, "127.0.0.3", 0)
    return srv, srv.sockets[0].getsockname()[1]


def _allow(monkeypatch, *ips):
    real = bs._ip_is_blocked
    monkeypatch.setattr(bs, "_ip_is_blocked",
                        lambda ip: False if str(ip) in ips else real(ip))


@pytest.mark.parametrize("auth", [None, ("u-sess", "pw")])
def test_guard_chains_to_socks5_upstream_with_vetted_ip(monkeypatch, auth):
    """Positive + negative control at the proxy level: an allowed CONNECT is
    tunneled through the SOCKS5 upstream as the vetted IP literal (never the
    name, so the upstream cannot re-resolve it); a blocked one never reaches
    the upstream at all."""
    _allow(monkeypatch, "127.0.0.1")

    async def go():
        received, targets = [], []
        srv, oport = await _origin(received)
        ssrv, sport = await _fake_socks5(targets, require_auth=auth)
        up = {"server": f"socks5://127.0.0.3:{sport}"}
        if auth:
            up.update(username=auth[0], password=auth[1])
        guard = bs.EgressGuardProxy(upstream=up)
        await guard.start()
        try:
            r, w = await asyncio.open_connection("127.0.0.1", guard.port)
            w.write(f"CONNECT 127.0.0.1:{oport} HTTP/1.1\r\n\r\n".encode())
            await w.drain()
            established = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
            w.write(b"GET /tunnel HTTP/1.1\r\nHost: x\r\n\r\n")
            await w.drain()
            tunneled = await asyncio.wait_for(r.read(-1), 5)
            w.close()
            plain = await _raw(guard.port, (
                f"GET http://127.0.0.1:{oport}/plain HTTP/1.1\r\nHost: x\r\n\r\n").encode())
            refused = await _raw(guard.port,
                                 b"CONNECT 169.254.169.254:80 HTTP/1.1\r\n\r\n")
        finally:
            await guard.stop()
            srv.close()
            ssrv.close()
        return established, tunneled, plain, refused, targets, received
    established, tunneled, plain, refused, targets, received = _run(go())
    assert established.startswith(b"HTTP/1.1 200")
    assert SECRET in tunneled and SECRET in plain
    assert refused.startswith(b"HTTP/1.1 403")
    # only vetted IP literals reached the upstream, and never the blocked one
    assert all(t.startswith("127.0.0.1:") for t in targets), targets
    assert len(targets) == 2
    assert [h.split(" ")[1] for h in received] == ["/tunnel", "/plain"]


def test_guard_chains_to_http_upstream(monkeypatch):
    """HTTP upstream: CONNECT to the vetted IP literal, with Proxy-Authorization."""
    _allow(monkeypatch, "127.0.0.1")

    async def go():
        received, heads = [], []
        srv, oport = await _origin(received)

        async def http_proxy(reader, writer):
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            heads.append(head)
            target = head.split(" ")[1]
            h, _, p = target.rpartition(":")
            ur, uw = await asyncio.open_connection(h, int(p))
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(bs.EgressGuardProxy._pipe(reader, uw),
                                 bs.EgressGuardProxy._pipe(ur, writer))
        psrv = await asyncio.start_server(http_proxy, "127.0.0.3", 0)
        pport = psrv.sockets[0].getsockname()[1]
        guard = bs.EgressGuardProxy(upstream={
            "server": f"http://127.0.0.3:{pport}", "username": "u", "password": "p"})
        await guard.start()
        try:
            plain = await _raw(guard.port, (
                f"GET http://127.0.0.1:{oport}/plain HTTP/1.1\r\nHost: x\r\n\r\n").encode())
        finally:
            await guard.stop()
            srv.close()
            psrv.close()
        return plain, heads
    plain, heads = _run(go())
    assert SECRET in plain
    assert len(heads) == 1
    assert heads[0].startswith("CONNECT 127.0.0.1:")
    assert "Proxy-Authorization: Basic dTpw" in heads[0]


def test_proxied_sessions_are_routed_through_a_guard(monkeypatch):
    """A session with a residential/caller proxy must NOT hand the proxy to
    Chromium directly (that skips every check and bypasses loopback)."""
    monkeypatch.setattr(bs, "PROXY_SERVER", "socks5://203.0.113.9:1080")
    seen = {}

    class _Ctx:
        def set_default_navigation_timeout(self, _ms):
            pass

        async def new_page(self):
            return object()

        async def new_cdp_session(self, _p):
            return types.SimpleNamespace(on=lambda *_a: None)

        async def close(self):
            pass

    class _Browser:
        async def new_context(self, **kw):
            seen.update(kw)
            return _Ctx()

    async def go():
        svc = bs.BrowseService()
        svc.browser = _Browser()
        svc._wire_downloads = lambda *_a: None
        async def _nav(*_a):
            pass
        svc._navigate = _nav
        sess = await svc.start_session("t", "about:blank", 800, 600, None)
        guard = getattr(sess, "egress_guard", None)
        port_open = guard is not None and guard.server is not None
        await svc.stop_session("t")
        closed = guard is not None and not guard.server.is_serving()
        return sess, guard, port_open, closed
    sess, guard, port_open, closed = _run(go())
    assert seen["proxy"]["server"].startswith("http://127.0.0.1:"), seen["proxy"]
    assert "<-loopback>" in seen["proxy"]["bypass"]
    assert sess.proxied is True
    assert guard.upstream["server"] == "socks5://203.0.113.9:1080"
    assert port_open and closed, "per-session guard must start and stop with the session"


@pytest.mark.skipif(not _chromium_available(), reason="playwright chromium not installed")
def test_e2e_proxied_session_cannot_reach_internal_hosts(monkeypatch):
    """Real Chromium with a (fake) residential SOCKS5 proxy configured, as in
    prod. A 'public' page (127.0.0.2) embeds an iframe to a loopback service
    and an image from 10.0.0.1. Neither may be contacted: not directly (the
    loopback bypass) and not via the upstream proxy. Positive control: the
    public page itself loads, through the upstream, as a vetted IP literal."""
    _allow(monkeypatch, "127.0.0.2")

    async def go():
        received, targets, pub_hits = [], [], []
        srv, oport = await _origin(received)
        ssrv, sport = await _fake_socks5(targets)

        async def public(reader, writer):
            pub_hits.append(await reader.readuntil(b"\r\n\r\n"))
            body = (f'<html><body><p>PUBLIC-PAGE-OK</p>'
                    f'<iframe src="http://127.0.0.1:{oport}/secret"></iframe>'
                    f'<img src="http://10.0.0.1/x.png"></body></html>').encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
                         b"Content-Length: " + str(len(body)).encode() +
                         b"\r\nConnection: close\r\n\r\n" + body)
            await writer.drain()
            writer.close()
        psrv = await asyncio.start_server(public, "127.0.0.2", 0)
        pport = psrv.sockets[0].getsockname()[1]
        monkeypatch.setattr(bs, "PROXY_SERVER", f"socks5://127.0.0.3:{sport}")
        svc = bs.BrowseService()
        await svc.startup()
        try:
            sess = await svc.start_session("e2e", "about:blank", 800, 600, None)
            try:
                await svc.do_action(sess, {"action": "goto",
                                           "url": f"http://127.0.0.2:{pport}/"})
            except Exception:
                pass
            await sess.page.wait_for_timeout(2000)
            frame_text = ""
            for fr in sess.page.frames[1:]:
                try:
                    frame_text += await fr.content()
                except Exception:
                    pass
            dom = await svc.extract_dom(sess)
            return dom.get("text", ""), frame_text, received, list(targets), pub_hits
        finally:
            await svc.shutdown()
            srv.close()
            ssrv.close()
            psrv.close()
    text, frame_text, received, targets, pub_hits = _run(go())
    assert "PUBLIC-PAGE-OK" in text, "positive control: the public page loads"
    assert pub_hits, "positive control: the public origin was reached"
    assert received == [], f"internal origin was contacted: {received!r}"
    assert SECRET.decode() not in frame_text
    assert targets and all(t.startswith("127.0.0.2:") for t in targets), targets


def test_caller_proxy_host_is_vetted_again_at_connect_time(monkeypatch):
    """A caller-supplied proxy passed the public-host check at /session/start,
    but its name could re-resolve (DNS rebinding) to an internal address when
    the guard later connects to it. The guard must vet it again and connect to
    the vetted address. The operator's own BROWSE_PROXY_SERVER is trusted (it
    is a private tailnet address on purpose) and is not vetted."""
    _allow(monkeypatch, "127.0.0.1")

    async def go():
        received, targets = [], []
        srv, oport = await _origin(received)
        ssrv, sport = await _fake_socks5(targets)
        real_gai = socket.getaddrinfo

        async def fake_gai(host, port, *a, **kw):
            if host == "rebind.test":       # passed the check earlier; now internal
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.3", port))]
            return real_gai(host, port, *a, **kw)
        caller = bs.EgressGuardProxy(
            upstream={"server": f"socks5://rebind.test:{sport}"}, vet_upstream=True)
        trusted = bs.EgressGuardProxy(upstream={"server": f"socks5://127.0.0.3:{sport}"})
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "getaddrinfo", fake_gai)
        out = {}
        for name, g in (("caller", caller), ("trusted", trusted)):
            await g.start()
            try:
                out[name] = await _raw(g.port, (
                    f"GET http://127.0.0.1:{oport}/p HTTP/1.1\r\nHost: x\r\n\r\n").encode())
            finally:
                await g.stop()
        srv.close()
        ssrv.close()
        return out, targets
    out, targets = _run(go())
    assert out["caller"].startswith(b"HTTP/1.1 403"), out["caller"][:60]
    assert SECRET in out["trusted"], "positive control: trusted upstream works"
    assert len(targets) == 1


def test_session_vets_caller_proxy_but_not_service_proxy(monkeypatch):
    seen = []
    real = bs.EgressGuardProxy.__init__

    def spy(self, *a, **kw):
        seen.append(kw.get("vet_upstream", False))
        real(self, *a, **kw)
    monkeypatch.setattr(bs.EgressGuardProxy, "__init__", spy)

    class _Ctx:
        def set_default_navigation_timeout(self, _ms): pass
        async def new_page(self): return object()
        async def new_cdp_session(self, _p): return types.SimpleNamespace(on=lambda *_a: None)
        async def close(self): pass

    class _Browser:
        async def new_context(self, **kw): return _Ctx()

    async def go():
        svc = bs.BrowseService()
        svc.browser = _Browser()
        svc._wire_downloads = lambda *_a: None
        async def _nav(*_a): pass
        svc._navigate = _nav
        seen.clear()
        await svc.start_session("a", "about:blank", 8, 8, {"server": "http://203.0.113.5:8080"})
        monkeypatch.setattr(bs, "PROXY_SERVER", "socks5://203.0.113.20:1080")
        await svc.start_session("b", "about:blank", 8, 8, None)
        await svc.stop_session("a")
        await svc.stop_session("b")
    _run(go())
    assert seen == [True, False]

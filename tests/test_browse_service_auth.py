"""Per-tenant auth for the co-browsing service (deploy/browse-service/server.py).

With BROWSE_SERVICE_MASTER set, tenant T's key is HMAC-SHA256(master, T) and a
request is accepted only with the key of the tenant it names. Covers:
  - derivation (independent vector), constant-time compare;
  - open / per-tenant / legacy-shared postures and BROWSE_AUTH_MODE enforce|log;
  - every authenticated handler rejecting: no key, a wrong key, another
    tenant's key (the cross-tenant control), a key in ?key= off the stream;
  - positive controls: the right key reaches the handler's real work;
  - keys never written to logs or /health;
  - OVU's side: the HTTP proxy and the stream leg send THIS tenant's key in a
    header, and a key derived for another tenant is refused end to end;
  - a real-HTTP pass through aiohttp (skipped where aiohttp is not installed).
Replay is out of scope: the key is a static bearer on an internal network.
"""
import asyncio
import hashlib
import hmac
import importlib.util
import logging
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_PY = os.path.join(ROOT, "deploy", "browse-service", "server.py")

MASTER = "m" * 64          # test-only secret
OTHER_MASTER = "n" * 64
TENANT_A = "tenant-a"
TENANT_B = "tenant-b"


def _load_service():
    """server.py imports aiohttp/playwright/psutil at load; stub what is missing
    (the OVU CI environment has no aiohttp or playwright). Stubs this loader
    adds are removed from sys.modules afterwards so other test files still see
    the real import state; the loaded module keeps its own references."""
    before = {k for k in sys.modules if k.split(".")[0] in ("aiohttp", "playwright")}
    try:
        from aiohttp import web  # noqa: F401
    except ImportError:
        if "aiohttp" not in sys.modules:
            aiohttp = types.ModuleType("aiohttp")
            web = types.ModuleType("aiohttp.web")
            aiohttp.web = web
            aiohttp.WSMsgType = types.SimpleNamespace(TEXT=1, CLOSE=8, ERROR=258)
            sys.modules["aiohttp"] = aiohttp
            sys.modules["aiohttp.web"] = web
        web = sys.modules["aiohttp.web"]

        class _HTTPError(Exception):
            def __init__(self, reason=None, **_kw):
                super().__init__(reason)
                self.reason = reason

        for name in ("HTTPBadRequest", "HTTPUnauthorized", "HTTPNotFound",
                     "HTTPServiceUnavailable"):
            if not hasattr(web, name):
                setattr(web, name, type(name, (_HTTPError,), {}))
        if not hasattr(web, "WebSocketResponse"):
            web.WebSocketResponse = object
    try:
        import playwright.async_api  # noqa: F401
    except ImportError:
        pw = types.ModuleType("playwright")
        api = types.ModuleType("playwright.async_api")
        api.async_playwright = None
        pw.async_api = api
        sys.modules.setdefault("playwright", pw)
        sys.modules.setdefault("playwright.async_api", api)
    spec = importlib.util.spec_from_file_location("browse_service_auth_mod", SERVER_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._REAL_AIOHTTP = getattr(sys.modules.get("aiohttp"), "__file__", None) is not None
    for k in [k for k in sys.modules if k.split(".")[0] in ("aiohttp", "playwright")]:
        if k not in before and getattr(sys.modules[k], "__file__", None) is None:
            del sys.modules[k]
    return mod


bs = _load_service()
REAL_AIOHTTP = bs._REAL_AIOHTTP


def key_for(tenant, master=MASTER):
    """Independent derivation (not the module's function)."""
    return hmac.new(master.encode(), tenant.encode(), hashlib.sha256).hexdigest()


class _Req:
    def __init__(self, body=None, query=None, headers=None, path="/session/x"):
        self._body = body or {}
        self.query = query or {}
        self.headers = headers or {}
        self.path = path

    async def json(self):
        return self._body


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture
def per_tenant(monkeypatch):
    monkeypatch.setattr(bs, "SERVICE_MASTER", MASTER)
    monkeypatch.setattr(bs, "SERVICE_KEY", "")
    monkeypatch.setattr(bs, "AUTH_MODE", "")
    monkeypatch.setattr(bs, "_auth_counts", {"denied": 0, "would_deny": 0})


@pytest.fixture
def open_mode(monkeypatch):
    monkeypatch.setattr(bs, "SERVICE_MASTER", "")
    monkeypatch.setattr(bs, "SERVICE_KEY", "")
    monkeypatch.setattr(bs, "AUTH_MODE", "")
    monkeypatch.setattr(bs, "_auth_counts", {"denied": 0, "would_deny": 0})


@pytest.fixture
def fake_svc(monkeypatch):
    """Stand-in for the browser pool: records what the handlers really did."""
    calls = []
    sess = types.SimpleNamespace(tenant=TENANT_A, tabs=[1], active=0,
                                 last_download=None, viewers=set())

    async def start_session(tenant, url, w, h, proxy):
        calls.append(("start", tenant))
        return types.SimpleNamespace(page=types.SimpleNamespace(url=url))

    async def stop_session(tenant):
        calls.append(("stop", tenant))

    async def screenshot(s, full=False):
        calls.append(("screenshot", s.tenant))
        return b"\x89PNG-fake"

    async def safe_title(_page):
        return "t"

    monkeypatch.setattr(bs.svc, "start_session", start_session)
    monkeypatch.setattr(bs.svc, "stop_session", stop_session)
    monkeypatch.setattr(bs.svc, "screenshot", screenshot)
    monkeypatch.setattr(bs.svc, "sessions", {TENANT_A: sess, TENANT_B: sess})
    monkeypatch.setattr(bs, "_safe_title", safe_title)
    monkeypatch.setattr(bs, "_validate_start_url", lambda u: (True, u))
    if not REAL_AIOHTTP:
        monkeypatch.setattr(bs.web, "json_response", lambda d, **k: d, raising=False)
        monkeypatch.setattr(bs.web, "Response", lambda **k: k, raising=False)
    return calls


# Every authenticated handler, called for TENANT_B with the given headers/query.
def _call(handler, headers=None, query_extra=None, tenant=TENANT_B):
    q = {"tenant": tenant, **(query_extra or {})}
    body = {"tenant": tenant, "url": "https://example.com/", "action": "reload"}
    req = _Req(body=body, query=q, headers=headers or {})
    return _run(getattr(bs, handler)(req))


AUTHED_HANDLERS = ["h_start", "h_action", "h_screenshot", "h_dom", "h_status",
                   "h_tabs", "h_download", "h_ip", "h_stop", "h_stream"]


# ── derivation ──────────────────────────────────────────────────────────────
def test_derive_tenant_key_is_hmac_sha256_hex():
    k = bs.derive_tenant_key(MASTER, TENANT_A)
    assert k == key_for(TENANT_A)
    assert len(k) == 64 and k == k.lower()
    assert k != bs.derive_tenant_key(MASTER, TENANT_B)
    assert k != bs.derive_tenant_key(OTHER_MASTER, TENANT_A)


def test_compare_is_constant_time(per_tenant, monkeypatch):
    seen = []
    real = hmac.compare_digest

    def spy(a, b):
        seen.append(True)
        return real(a, b)
    monkeypatch.setattr(bs.hmac, "compare_digest", spy)
    assert bs._authorized_tenant(
        _Req(headers={"X-Browse-Key": key_for(TENANT_A)}), TENANT_A) == TENANT_A
    assert seen, "key comparison must go through hmac.compare_digest"


# ── postures and modes ──────────────────────────────────────────────────────
def test_open_when_no_secret_is_set(open_mode):
    assert bs._auth_mode() == "legacy-transition"
    assert bs._auth_posture() == "open" and bs._auth_action() == "allow"
    assert bs._auth_enforced() is False
    assert bs._authorized_tenant(_Req(), TENANT_A) == TENANT_A


@pytest.mark.parametrize("key,mode", [("", ""), ("", "enforce"), ("legacy-shared-key", ""),
                                      ("legacy-shared-key", "enforce"),
                                      ("legacy-shared-key", "log")])
def test_no_master_is_legacy_transition_never_enforced(open_mode, monkeypatch, key, mode):
    """gpt #798 P1: without a master, open AND legacy shared-key operation are one
    named transition state, never reported as enforced — whatever BROWSE_AUTH_MODE says."""
    monkeypatch.setattr(bs, "SERVICE_KEY", key)
    monkeypatch.setattr(bs, "AUTH_MODE", mode)
    assert bs._auth_mode() == bs.LEGACY_TRANSITION == "legacy-transition"
    assert bs._auth_enforced() is False


def test_legacy_transition_health_and_startup_warning(open_mode, monkeypatch, caplog):
    monkeypatch.setattr(bs.psutil, "virtual_memory", lambda: types.SimpleNamespace(percent=1.0))
    captured = {}

    def jr(d, **_k):
        captured.update(d)
        return d
    monkeypatch.setattr(bs.web, "json_response", jr, raising=False)
    _run(bs.h_health(_Req()))
    assert captured["auth"] == "legacy-transition" and captured["auth_posture"] == "open"
    assert captured["auth_enforced"] is False
    caplog.set_level(logging.INFO, logger="browse")
    bs._log_auth_posture()
    warn = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("legacy-transition" in r.getMessage() and "NOT enforced" in r.getMessage()
               for r in warn)
    caplog.clear()
    monkeypatch.setattr(bs, "SERVICE_KEY", "legacy-shared-key")
    bs._log_auth_posture()
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("legacy-transition" in m and "NOT enforced" in m for m in msgs)
    assert not any("legacy-shared-key" in m for m in msgs)


def test_master_set_defaults_to_enforce(per_tenant):
    assert bs._auth_posture() == "per-tenant"
    assert bs._auth_mode() == "enforce"


@pytest.mark.parametrize("mode", ["lgo", "off", "open", "disabled", "0"])
def test_unrecognised_mode_enforces(per_tenant, monkeypatch, mode):
    monkeypatch.setattr(bs, "AUTH_MODE", mode)
    assert bs._auth_mode() == "enforce"
    with pytest.raises(bs.web.HTTPUnauthorized):
        bs._authorized_tenant(_Req(), TENANT_A)


# ── negative controls, every handler ────────────────────────────────────────
@pytest.mark.parametrize("handler", AUTHED_HANDLERS)
def test_no_key_is_rejected(per_tenant, fake_svc, handler):
    with pytest.raises(bs.web.HTTPUnauthorized):
        _call(handler)
    assert fake_svc == []


@pytest.mark.parametrize("handler", AUTHED_HANDLERS)
def test_wrong_key_is_rejected(per_tenant, fake_svc, handler):
    with pytest.raises(bs.web.HTTPUnauthorized):
        _call(handler, headers={"X-Browse-Key": key_for(TENANT_B, OTHER_MASTER)})
    assert fake_svc == []


@pytest.mark.parametrize("handler", AUTHED_HANDLERS)
def test_other_tenants_key_is_rejected(per_tenant, fake_svc, handler):
    """The cross-tenant control: A's valid key, naming B."""
    with pytest.raises(bs.web.HTTPUnauthorized):
        _call(handler, headers={"X-Browse-Key": key_for(TENANT_A)})
    assert fake_svc == []


@pytest.mark.parametrize("handler", [h for h in AUTHED_HANDLERS if h != "h_stream"])
def test_query_key_only_accepted_on_the_stream(per_tenant, fake_svc, handler):
    with pytest.raises(bs.web.HTTPUnauthorized):
        _call(handler, query_extra={"key": key_for(TENANT_B)})
    assert fake_svc == []


def test_shared_key_is_ignored_when_master_is_set(per_tenant, monkeypatch, fake_svc):
    monkeypatch.setattr(bs, "SERVICE_KEY", "legacy-shared-key")
    with pytest.raises(bs.web.HTTPUnauthorized):
        _call("h_stop", headers={"X-Browse-Key": "legacy-shared-key"})
    assert fake_svc == []


def test_missing_tenant_is_rejected_even_with_a_key(per_tenant):
    with pytest.raises(bs.web.HTTPUnauthorized):
        bs._authorized_tenant(_Req(headers={"X-Browse-Key": key_for("")}), "")


@pytest.mark.parametrize("bad", ["../tenant-a", "x/tenant-a", ".hidden", "a b", "a" * 65])
def test_non_name_tenant_is_refused_even_with_its_own_key(per_tenant, bad):
    """A tenant that is not a plain name could alias another tenant's downloads dir."""
    with pytest.raises(bs.web.HTTPBadRequest):
        bs._authorized_tenant(_Req(headers={"X-Browse-Key": key_for(bad)}), bad)


# ── positive controls ───────────────────────────────────────────────────────
def test_right_key_starts_screenshots_and_stops(per_tenant, fake_svc):
    hdr = {"X-Browse-Key": key_for(TENANT_B)}
    _call("h_start", headers=hdr)
    _call("h_screenshot", headers=hdr)
    _call("h_stop", headers=hdr)
    assert fake_svc == [("start", TENANT_B), ("screenshot", TENANT_A), ("stop", TENANT_B)]


def test_stream_accepts_the_right_key_in_header_or_query(per_tenant):
    k = key_for(TENANT_B)
    assert bs._authorized_tenant(_Req(headers={"X-Browse-Key": k}), TENANT_B,
                                 allow_query=True) == TENANT_B
    assert bs._authorized_tenant(_Req(query={"key": k}), TENANT_B,
                                 allow_query=True) == TENANT_B


def test_open_mode_still_serves(open_mode, fake_svc):
    _call("h_stop")
    assert fake_svc == [("stop", TENANT_B)]


def test_legacy_shared_key(open_mode, monkeypatch, fake_svc):
    monkeypatch.setattr(bs, "SERVICE_KEY", "legacy-shared-key")
    assert bs._auth_posture() == "shared" and bs._auth_mode() == "legacy-transition"
    assert bs._auth_action() == "reject" and bs._auth_enforced() is False
    with pytest.raises(bs.web.HTTPUnauthorized):
        _call("h_stop", headers={"X-Browse-Key": "nope"})
    _call("h_stop", headers={"X-Browse-Key": "legacy-shared-key"})
    assert fake_svc == [("stop", TENANT_B)]


# ── log (transition) mode ───────────────────────────────────────────────────
def test_log_mode_allows_counts_and_logs(per_tenant, monkeypatch, fake_svc, caplog):
    monkeypatch.setattr(bs, "AUTH_MODE", "log")
    caplog.set_level(logging.WARNING, logger="browse")
    _call("h_stop")                                             # no key
    _call("h_stop", headers={"X-Browse-Key": key_for(TENANT_A)})  # wrong tenant
    _call("h_stop", headers={"X-Browse-Key": key_for(TENANT_B)})  # right key
    assert fake_svc == [("stop", TENANT_B)] * 3
    assert bs._auth_counts == {"denied": 0, "would_deny": 2}
    lines = [r.getMessage() for r in caplog.records if "would deny" in r.getMessage()]
    assert len(lines) == 2


def test_per_tenant_log_mode_is_not_enforced(per_tenant, monkeypatch):
    monkeypatch.setattr(bs, "AUTH_MODE", "log")
    assert bs._auth_mode() == "log" and bs._auth_enforced() is False


def test_log_mode_still_refuses_non_name_tenants(per_tenant, monkeypatch):
    monkeypatch.setattr(bs, "AUTH_MODE", "log")
    with pytest.raises(bs.web.HTTPBadRequest):
        bs._authorized_tenant(_Req(), "../x")


# ── secrets never leave ─────────────────────────────────────────────────────
def test_denial_logs_never_contain_a_key(per_tenant, caplog):
    caplog.set_level(logging.DEBUG)
    presented = key_for(TENANT_A)
    with pytest.raises(bs.web.HTTPUnauthorized):
        bs._authorized_tenant(_Req(headers={"X-Browse-Key": presented}), TENANT_B)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "auth denied" in text
    for secret in (presented, key_for(TENANT_B), MASTER):
        assert secret not in text


def test_health_reports_mode_without_secrets(per_tenant, monkeypatch):
    monkeypatch.setattr(bs.psutil, "virtual_memory", lambda: types.SimpleNamespace(percent=1.0))
    captured = {}

    def jr(d, **_k):
        captured.update(d)
        return d
    monkeypatch.setattr(bs.web, "json_response", jr, raising=False)
    _run(bs.h_health(_Req()))
    assert captured["auth"] == "enforce" and captured["auth_posture"] == "per-tenant"
    assert captured["auth_enforced"] is True
    assert captured["auth_would_deny"] == 0
    assert MASTER not in repr(captured)


@pytest.mark.skipif(not REAL_AIOHTTP, reason="aiohttp not installed")
def test_access_log_drops_the_query_string(caplog):
    cls = bs._make_access_logger()
    lg = logging.getLogger("aiohttp.access.test")
    caplog.set_level(logging.INFO, logger="aiohttp.access.test")
    req = types.SimpleNamespace(remote="10.0.0.9", method="GET", path="/session/stream",
                                path_qs="/session/stream?tenant=t&key=SECRETVALUE")
    cls(lg, "")
    cls(lg, "").log(req, types.SimpleNamespace(status=101), 0.01)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "/session/stream" in text and "SECRETVALUE" not in text


# ── OVU side ────────────────────────────────────────────────────────────────
def _ovu_route(monkeypatch, tenant, key):
    import routes.browse as rb
    monkeypatch.setenv("JAMBOT_TENANT", tenant)
    monkeypatch.setattr(rb, "BROWSE_SERVICE_KEY", key)
    monkeypatch.setattr(rb, "_set_active", lambda *_a, **_k: None)
    return rb


@pytest.mark.parametrize("ovu_key,expect_ok", [
    (key_for(TENANT_A), True),          # the tenant's own key
    (key_for(TENANT_B), False),         # another tenant's key
    ("", False),                        # never given a key
])
def test_ovu_proxy_end_to_end(per_tenant, fake_svc, monkeypatch, ovu_key, expect_ok):
    """OVU's /api/browse/stop → the service's auth gate, with what OVU really sends."""
    from flask import Flask
    rb = _ovu_route(monkeypatch, TENANT_A, ovu_key)
    outcome = {}

    class _Resp:
        content = b"{}"

        def __init__(self, status):
            self.status_code = status

    def fake_post(url, json=None, headers=None, **_kw):
        req = _Req(body=json, headers=headers or {})
        try:
            _run(bs.h_stop(req))
            outcome["status"] = 200
        except bs.web.HTTPUnauthorized:
            outcome["status"] = 401
        return _Resp(outcome["status"])
    monkeypatch.setattr(rb.requests, "post", fake_post)
    with Flask(__name__).test_request_context("/api/browse/stop", method="POST"):
        resp = rb.browse_stop()
    assert resp.status_code == (200 if expect_ok else 401)
    assert fake_svc == ([("stop", TENANT_A)] if expect_ok else [])


def test_ovu_stream_leg_sends_key_in_header_not_url(monkeypatch):
    import routes.browse as rb
    k = key_for(TENANT_A)
    _ovu_route(monkeypatch, TENANT_A, k)
    monkeypatch.setattr(rb, "BROWSE_SERVICE_URL", "http://browse.invalid:8712")
    tenant, url, headers = rb.stream_upstream()
    assert tenant == TENANT_A
    assert url == f"ws://browse.invalid:8712/session/stream?tenant={TENANT_A}"
    assert k not in url and "key=" not in url
    assert headers == {"X-Browse-Key": k}
    _ovu_route(monkeypatch, TENANT_A, "")
    assert rb.stream_upstream()[2] is None


# ── real HTTP through aiohttp ───────────────────────────────────────────────
@pytest.mark.skipif(not REAL_AIOHTTP, reason="aiohttp not installed")
def test_real_http_per_tenant(per_tenant, fake_svc):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    async def go():
        app = web.Application()
        app.add_routes([web.get("/health", bs.h_health),
                        web.post("/session/stop", bs.h_stop),
                        web.get("/session/screenshot", bs.h_screenshot)])
        async with TestClient(TestServer(app)) as c:
            out = {}
            out["health"] = (await c.get("/health")).status
            out["nokey"] = (await c.post("/session/stop", json={"tenant": TENANT_B})).status
            out["cross"] = (await c.post("/session/stop", json={"tenant": TENANT_B},
                                         headers={"X-Browse-Key": key_for(TENANT_A)})).status
            out["right"] = (await c.post("/session/stop", json={"tenant": TENANT_B},
                                         headers={"X-Browse-Key": key_for(TENANT_B)})).status
            r = await c.get("/session/screenshot", params={"tenant": TENANT_A},
                            headers={"X-Browse-Key": key_for(TENANT_A)})
            out["png"] = (r.status, (await r.read())[:4])
            return out
    out = asyncio.new_event_loop().run_until_complete(go())
    assert out == {"health": 200, "nokey": 401, "cross": 401, "right": 200,
                   "png": (200, b"\x89PNG")}

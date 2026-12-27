"""
SEC-062: an owner whose session went stale gets their /uploads/ pictures and videos back, and nobody else does.

Measured in enforce mode (SEC-062 watcher, owner_or_public FAIL): an owner's own canvas page loading /uploads/*.png,
*.jpeg and *.mp4 got a bare 401 with reason `session-expired` and grant state `upload_cookie: invalid`. The grant is
signed with a per-instance key that lives in the container, so a recreated container refuses every grant it handed
out, and the ~60 s __session token in the cookie had long expired. The 401 is right. The defect was that nothing
recovered: the media stayed broken until a manual reload.

The fix is client-side (src/core/uploadsMediaRecover.js, inlined by routes/canvas.py into private pages served to a
verified viewer, imported by the shell): probe the failed URL, and only on a 401 call POST /api/uploads/grant with a
fresh Clerk token, then load the element again. The server side is unchanged, and these tests pin that:
  (a) negative control: the measured state (stale grant + expired session) still gets NO media bytes, and an
      expired session cannot mint a grant;
  (b) positive: the recovery path (fresh token -> grant -> same media request) gets the bytes.
"""
from pathlib import Path
import re
import json

import pytest

MEDIA = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
OLD_KEY, NEW_KEY = b"o" * 64, b"n" * 64


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import routes.static_files as sf
    root = tmp_path / "canvas-pages"
    root.mkdir()
    (root / "gallery.html").write_bytes(
        b'<html><head><title>g</title></head><body><img src="/uploads/IMG_1.png">'
        b'<video src="/uploads/clip.mp4"></video></body></html>')
    (root / "public-page.html").write_bytes(b'<html><head></head><body><img src="/uploads/open.png"></body></html>')
    manifest = tmp_path / "canvas-manifest.json"
    manifest.write_text(json.dumps({"pages": {"gallery": {"is_public": False}, "public-page": {"is_public": True}}}))
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", root)
    monkeypatch.setattr(canvas, "CANVAS_MANIFEST_PATH", manifest)
    monkeypatch.setattr(canvas, "_manifest_cache", {"data": None, "mtime": 0})
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)

    up = tmp_path / "uploads"
    up.mkdir()
    (up / "clip.mp4").write_bytes(MEDIA)
    (up / "IMG_1.png").write_bytes(PNG)
    monkeypatch.setattr(sf, "UPLOADS_DIR", up)
    monkeypatch.setattr(sf, "UPLOADS_INDEX", up / ".uploads-index.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_SHADOW_LOG", up / ".uploads-auth-shadow.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_REQUIRE_AUTH", True)
    monkeypatch.setattr(sf, "UPLOADS_AUTH_MODE", "enforce")
    monkeypatch.setattr(sf, "_chunk_key", lambda: NEW_KEY)
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-a")
    monkeypatch.setenv("AGENT_API_KEY", "agent-key-for-tests")

    # Only "fresh-tok" verifies (what Clerk.session.getToken() returns); "stale-tok" is the expired __session.
    import services.auth as auth
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: "user_owner" if t == "fresh-tok" else None)
    monkeypatch.setattr(auth, "token_failure_reason", lambda t: "expired", raising=False)
    return sf


@pytest.fixture()
def client(env):
    import routes.canvas as canvas
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env.static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    c = app.test_client()
    c.set_cookie("__session", "stale-tok", domain="localhost")
    return c


def _stale_grant(env, monkeypatch):
    """A grant this tenant minted before the container was recreated (signed with the previous key)."""
    monkeypatch.setattr(env, "_chunk_key", lambda: OLD_KEY)
    g = env.mint_upload_asset_grant()
    monkeypatch.setattr(env, "_chunk_key", lambda: NEW_KEY)
    return g


def _media(client, path, method="GET"):
    """What an <img>/<video> sends: cookies only, never an Authorization header."""
    return client.open(path, method=method, headers={"Accept": "image/avif,image/webp,*/*", "Range": "bytes=0-7"})


# ---------------------------------------------------------------- (a) negative control: no bytes without a session

def test_measured_state_stale_grant_and_expired_session_gets_no_media_bytes(client, env, monkeypatch):
    client.set_cookie("ovu_upload_assets", _stale_grant(env, monkeypatch), domain="localhost", path="/uploads/")
    for path, raw in (("/uploads/IMG_1.png", PNG), ("/uploads/clip.mp4", MEDIA)):
        r = _media(client, path)
        assert r.status_code == 401, (path, r.status_code)
        assert raw[:8] not in r.data, "an expired session must never receive media bytes"
        assert _media(client, path, method="HEAD").status_code == 401     # the recovery probe sees the 401
    rows = [json.loads(l) for l in env.UPLOADS_SHADOW_LOG.read_text().splitlines()]
    assert rows[-1]["reason"] == "session-expired"                        # the exact measured row shape
    assert rows[-1]["grants"]["upload_cookie"] == "invalid"
    assert rows[-1]["enforce_action"] == "401"


def test_expired_session_cannot_mint_a_grant(client, env, monkeypatch):
    client.set_cookie("ovu_upload_assets", _stale_grant(env, monkeypatch), domain="localhost", path="/uploads/")
    for headers in ({}, {"Authorization": "Bearer stale-tok"}, {"Authorization": "Bearer forged"}):
        r = client.post("/api/uploads/grant", headers=headers)
        assert r.status_code == 401, headers
        assert not [h for h in r.headers.getlist("Set-Cookie") if h.startswith("ovu_upload_assets=")]
    assert _media(client, "/uploads/IMG_1.png").status_code == 401


# ---------------------------------------------------------------- (b) positive: the recovery path

def test_recovery_fresh_token_grant_then_the_same_media_request_loads(client, env, monkeypatch):
    client.set_cookie("ovu_upload_assets", _stale_grant(env, monkeypatch), domain="localhost", path="/uploads/")
    assert _media(client, "/uploads/clip.mp4").status_code == 401         # 1. the element fails
    assert _media(client, "/uploads/clip.mp4", method="HEAD").status_code == 401   # 2. probe: it is auth
    r = client.post("/api/uploads/grant", headers={"Authorization": "Bearer fresh-tok"})   # 3. fresh token
    assert r.status_code == 200
    hdr = [h for h in r.headers.getlist("Set-Cookie") if h.startswith("ovu_upload_assets=")]
    assert len(hdr) == 1 and "Path=/uploads/" in hdr[0] and "HttpOnly" in hdr[0]
    # 4. the element loads again: same request, still no Authorization header, __session still expired
    v = _media(client, "/uploads/clip.mp4")
    assert v.status_code == 206 and v.data == MEDIA[:8]
    i = client.get("/uploads/IMG_1.png", headers={"Accept": "image/avif,image/webp,*/*"})
    assert i.status_code == 200 and i.data == PNG


# ---------------------------------------------------------------- the page gets the recovery script, only for its owner

def test_private_page_served_to_its_verified_owner_carries_the_recovery_script(client):
    r = client.get("/pages/gallery.html", headers={"Authorization": "Bearer fresh-tok"})
    assert r.status_code == 200
    body = r.data
    assert b'<script id="canvas-media-recover">' in body
    assert body.index(b'canvas-media-recover') < body.index(b'<img src="/uploads/IMG_1.png">'), \
        "installed in <head>, before any media element can fail"
    assert b"ovuInstallUploadsMediaRecover(window)" in body


def test_public_or_anonymous_serve_never_carries_the_recovery_script(client, env):
    import services.auth as auth
    r = client.get("/pages/public-page.html")                             # anonymous visitor (stale cookie)
    assert r.status_code == 200 and b"canvas-media-recover" not in r.data
    r = client.get("/pages/public-page.html", headers={"Authorization": "Bearer fresh-tok"})
    assert r.status_code == 200 and b"canvas-media-recover" not in r.data, \
        "a public page's visitor must never be sent to sign-in"
    r = client.get("/pages/gallery.html")                                 # private page, expired session
    assert b"canvas-media-recover" not in r.data


def test_inlined_script_is_the_shared_source_and_cannot_close_its_tag():
    from services.paths import APP_ROOT
    import routes.canvas as canvas
    src = (APP_ROOT / "src" / "core" / "uploadsMediaRecover.js").read_bytes()
    assert b"</script" not in src.lower()
    assert src in canvas._uploads_media_recover_script()
    for banned in (b"localStorage", b"sessionStorage", b"indexedDB"):
        assert banned not in src, "nothing is stored in the browser"


def test_the_app_loads_and_installs_the_recovery():
    """The parts were covered, the wiring was not: a later change of app.js took both lines out and every test stayed green."""
    app = (Path(__file__).resolve().parents[1] / "src" / "app.js").read_text(encoding="utf-8")
    assert re.search(r"^import '\./core/uploadsMediaRecover\.js'", app, re.M)
    assert re.search(r"globalThis\.ovuInstallUploadsMediaRecover\?\.\(window, \{\s*getToken:", app)

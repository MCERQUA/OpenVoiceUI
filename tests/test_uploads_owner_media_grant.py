"""
SEC-062: an owner's own canvas page keeps loading its /uploads/ media after the 60 s Clerk token expires.

Measured 2026-11-22..29 in the shadow logs: 1,488 would-deny rows on allstate, hrsf and sunroom came from the owner's
own browser on their own host (iPhone Safari, Windows Chrome), reason `session-expired`, enforce_action 401. Joined
with the nginx access log, 1,204 of the 1,277 rows that matched carry the referer `/pages/bulk-image-uploader.html`,
the uploads gallery that renders every upload as an <img loading=lazy> or a <video preload=metadata> (mostly .mp4
Range requests). A media element sends cookies, never an Authorization header, and the only cookie it has is
`__session`, which holds a ~60 s Clerk JWT that nothing on a canvas page refreshes. So every lazy image and every
video Range request after the first minute presents an expired token, and under enforce it is a 401.

The /pages/ asset gate already solved this with `ovu_canvas_assets` (scoped to /pages/, so it never reaches
/uploads/). The fix mints a sibling grant, `ovu_upload_assets`, scoped to /uploads/, on the same verified-viewer page
serve, and the uploads gate accepts it. It never opens the /api/uploads listing or an always-private area.
"""
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

MEDIA = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import routes.static_files as sf
    root = tmp_path / "canvas-pages"
    root.mkdir()
    (root / "bulk-image-uploader.html").write_bytes(
        b'<html><body><video src="/uploads/clip.mp4" preload="metadata"></video>'
        b'<img loading="lazy" src="/uploads/shot.jpg"></body></html>')
    (root / "public-page.html").write_bytes(b'<html><body><img src="/uploads/shot.jpg"></body></html>')
    manifest = tmp_path / "canvas-manifest.json"
    manifest.write_text(json.dumps({"pages": {
        "bulk-image-uploader": {"is_public": False}, "public-page": {"is_public": True}}}))
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", root)
    monkeypatch.setattr(canvas, "CANVAS_MANIFEST_PATH", manifest)
    monkeypatch.setattr(canvas, "_manifest_cache", {"data": None, "mtime": 0})
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)

    up = tmp_path / "uploads"
    (up / "sms").mkdir(parents=True)
    (up / "clip.mp4").write_bytes(MEDIA)
    (up / "shot.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * 32)
    (up / "sms" / "inbound.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * 32)
    monkeypatch.setattr(sf, "UPLOADS_DIR", up)
    monkeypatch.setattr(sf, "UPLOADS_INDEX", up / ".uploads-index.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_SHADOW_LOG", up / ".uploads-auth-shadow.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_REQUIRE_AUTH", True)
    monkeypatch.setattr(sf, "UPLOADS_AUTH_MODE", "enforce")
    monkeypatch.setattr(sf, "_chunk_key", lambda: b"k" * 64)
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-a")
    monkeypatch.setenv("AGENT_API_KEY", "agent-key-for-tests")
    return sf


@pytest.fixture()
def client(env):
    import routes.canvas as canvas
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env.static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    return app.test_client()


def _as(monkeypatch, user, token="tok"):
    """user=None with a token = the stale __session cookie case (present, no longer verifies)."""
    import services.auth as auth
    monkeypatch.setattr(auth, "get_token_from_request", lambda: token)
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: user)
    monkeypatch.setattr(auth, "token_failure_reason", lambda t: "expired", raising=False)


def _grant_cookie(resp):
    return [h for h in resp.headers.getlist("Set-Cookie") if h.startswith("ovu_upload_assets=")]


def _open_uploader(client, monkeypatch):
    _as(monkeypatch, "user_owner")
    r = client.get("/pages/bulk-image-uploader.html")
    assert r.status_code == 200
    return r


def _media_fetch(client, path, **kw):
    """What an iPhone <video> sends for the next chunk: Range, Accept */*, no Authorization header."""
    return client.get(path, headers={"Range": "bytes=0-7", "Accept": "*/*"}, **kw)


# ---------------------------------------------------------------- the fix (fail before, pass after)

def test_owner_media_keeps_loading_after_the_clerk_token_expires(client, monkeypatch):
    _open_uploader(client, monkeypatch)
    _as(monkeypatch, None)                       # >60 s later: __session is present but expired
    r = _media_fetch(client, "/uploads/clip.mp4")
    assert r.status_code == 206, r.status_code
    assert r.data == MEDIA[:8]
    assert client.get("/uploads/shot.jpg", headers={"Accept": "image/webp,*/*"}).status_code == 200


def test_verified_private_page_serve_sets_a_scoped_httponly_upload_grant(client, monkeypatch):
    hdr = _grant_cookie(_open_uploader(client, monkeypatch))
    assert len(hdr) == 1
    h = hdr[0]
    assert "Path=/uploads/" in h and "HttpOnly" in h and "Secure" in h and "SameSite=Strict" in h
    assert "Max-Age=43200" in h


def test_granted_fetch_writes_no_would_deny_row(client, env, monkeypatch):
    _open_uploader(client, monkeypatch)
    _as(monkeypatch, None)
    assert _media_fetch(client, "/uploads/clip.mp4").status_code == 206
    assert not env.UPLOADS_SHADOW_LOG.exists() or env.UPLOADS_SHADOW_LOG.read_text() == ""


def test_real_clerk_tokens_end_to_end(client, monkeypatch):
    """No auth mocks: real RS256 tokens. A fresh __session opens the page; the same browser 2 minutes later
    (token expired, exactly the measured row) still plays the video; a browser that never got the grant does not."""
    import services.auth as auth
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "k1"
    monkeypatch.setattr(auth, "_jwks_cache", {"keys": [jwk], "fetched_at": time.time()})
    monkeypatch.setattr(auth, "_ALLOWED_USER_IDS", {"user_owner"})
    monkeypatch.setattr(auth, "_CLERK_CONFIGURED", True)

    def mint(age):
        iat = int(time.time()) - age
        return jwt.encode({"sub": "user_owner", "iat": iat, "nbf": iat - 10, "exp": iat + 60},
                          key, algorithm="RS256", headers={"kid": "k1"})

    client.set_cookie("__session", mint(age=0), domain="localhost")
    assert client.get("/pages/bulk-image-uploader.html").status_code == 200
    client.set_cookie("__session", mint(age=120), domain="localhost")
    assert _media_fetch(client, "/uploads/clip.mp4").status_code == 206

    from app import create_app
    a, _ = create_app(config_override={"TESTING": True})
    import routes.canvas as canvas
    import routes.static_files as sf
    for bp in (canvas.canvas_bp, sf.static_files_bp):
        if bp.name not in a.blueprints:
            a.register_blueprint(bp)
    fresh = a.test_client()                     # never opened the page: same expired token, no grant
    fresh.set_cookie("__session", mint(age=120), domain="localhost")
    assert _media_fetch(fresh, "/uploads/clip.mp4").status_code == 401


# ---------------------------------------------------------------- what must still be denied

def test_without_the_grant_an_expired_session_is_still_401(client, env, monkeypatch):
    _as(monkeypatch, None)
    assert _media_fetch(client, "/uploads/clip.mp4").status_code == 401
    rows = [json.loads(l) for l in env.UPLOADS_SHADOW_LOG.read_text().splitlines()]
    assert rows[-1]["reason"] == "session-expired"
    assert rows[-1]["grants"]["upload_cookie"] == "absent"


def test_anonymous_and_public_serves_never_set_the_upload_grant(client, monkeypatch):
    _as(monkeypatch, None, token=None)
    assert _grant_cookie(client.get("/pages/public-page.html")) == []
    assert _grant_cookie(client.get("/pages/bulk-image-uploader.html")) == []   # redirected/401, no grant
    _as(monkeypatch, "user_owner")       # signed in, but a PUBLIC page: the page gate verified nobody
    assert _grant_cookie(client.get("/pages/public-page.html")) == []


@pytest.mark.parametrize("value", ["", "garbage", "u1.1.0123456789abcdef." + "0" * 64])
def test_forged_upload_grants_rejected(client, monkeypatch, value):
    _as(monkeypatch, None)
    client.set_cookie("ovu_upload_assets", value, path="/uploads/")
    assert _media_fetch(client, "/uploads/clip.mp4").status_code == 401


def test_tampered_expired_cross_tenant_and_other_purpose_grants_rejected(client, env, monkeypatch):
    import routes.canvas as canvas
    sf = env
    _as(monkeypatch, None)
    good = sf.mint_upload_asset_grant()
    _, exp, nonce, sig = good.split(".")
    old = int(time.time()) - 10
    far = int(time.time()) + 10 * 24 * 3600
    bad = [
        f"u1.{int(exp) + 1}.{nonce}.{sig}",                                                    # tampered expiry
        f"u1.{old}.{nonce}.{sf._chunk_sig('upload-assets', old, nonce, 'tenant-a')}",          # expired
        f"u1.{far}.{nonce}.{sf._chunk_sig('upload-assets', far, nonce, 'tenant-a')}",          # beyond the TTL cap
        "u1." + canvas._mint_asset_grant().split(".", 1)[1],                                   # /pages/ grant re-labelled
        "u1." + sf.mint_upload_grant().split(".", 1)[1],                                        # chunk grant re-labelled
    ]
    for value in bad:
        client.set_cookie("ovu_upload_assets", value, path="/uploads/")
        assert _media_fetch(client, "/uploads/clip.mp4").status_code == 401, value
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-b")                                            # minted on tenant-a
    client.set_cookie("ovu_upload_assets", good, path="/uploads/")
    assert _media_fetch(client, "/uploads/clip.mp4").status_code == 401


def test_grant_never_opens_the_listing_or_a_private_area(client, monkeypatch):
    _open_uploader(client, monkeypatch)
    _as(monkeypatch, None)
    assert client.get("/api/uploads").status_code == 401
    assert _media_fetch(client, "/uploads/sms/inbound.jpg").status_code == 401


def test_the_pages_asset_grant_does_not_open_uploads(client, monkeypatch):
    import routes.canvas as canvas
    _as(monkeypatch, None)
    client.set_cookie("ovu_upload_assets", canvas._mint_asset_grant(), path="/uploads/")
    assert _media_fetch(client, "/uploads/clip.mp4").status_code == 401

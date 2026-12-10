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


def test_grant_never_opens_the_listing_or_another_private_area(client, env, monkeypatch):
    _open_uploader(client, monkeypatch)
    _as(monkeypatch, None)
    assert client.get("/api/uploads").status_code == 401
    for area in ("field-dock", "voice-clips"):
        (env.UPLOADS_DIR / area).mkdir(exist_ok=True)
        (env.UPLOADS_DIR / area / "x.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * 32)
        assert _media_fetch(client, f"/uploads/{area}/x.jpg").status_code == 401, area
    # a symlink named like an sms file but resolving into field-dock/ stays closed
    (env.UPLOADS_DIR / "sms" / "sneaky.jpg").symlink_to(env.UPLOADS_DIR / "field-dock" / "x.jpg")
    assert _media_fetch(client, "/uploads/sms/sneaky.jpg").status_code == 401
    # an instance prefix nested under sms/ stays closed too
    monkeypatch.setenv("UPLOADS_PRIVATE_PREFIXES", "sms/secret/")
    (env.UPLOADS_DIR / "sms" / "secret").mkdir()
    (env.UPLOADS_DIR / "sms" / "secret" / "y.jpg").write_bytes(b"\xff\xd8\xff")
    assert _media_fetch(client, "/uploads/sms/secret/y.jpg").status_code == 401


def test_owner_cookie_opens_sms_media_only_with_a_valid_grant(client, env, monkeypatch):
    """Inbound MMS photos embedded in the owner's canvas pages keep loading past the 60 s Clerk token."""
    _open_uploader(client, monkeypatch)
    _as(monkeypatch, None, token=None)
    assert _media_fetch(client, "/uploads/sms/inbound.jpg").status_code == 206
    assert client.get("/api/uploads").status_code == 401                       # still never the listing
    good = env.mint_upload_asset_grant()
    _, exp, nonce, sig = good.split(".")
    old = int(time.time()) - 10
    for value in ("", "garbage", f"u1.{int(exp) + 1}.{nonce}.{sig}",
                  f"u1.{old}.{nonce}.{env._chunk_sig('upload-assets', old, nonce, 'tenant-a')}"):
        client.set_cookie("ovu_upload_assets", value, path="/uploads/")
        assert _media_fetch(client, "/uploads/sms/inbound.jpg").status_code == 401, value


def test_sms_media_without_any_grant_is_401(env, monkeypatch):
    from app import create_app
    import routes.canvas as canvas
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env.static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    _as(monkeypatch, None, token=None)
    assert _media_fetch(app.test_client(), "/uploads/sms/inbound.jpg").status_code == 401


def test_the_pages_asset_grant_does_not_open_uploads(client, monkeypatch):
    import routes.canvas as canvas
    _as(monkeypatch, None)
    client.set_cookie("ovu_upload_assets", canvas._mint_asset_grant(), path="/uploads/")
    assert _media_fetch(client, "/uploads/clip.mp4").status_code == 401


# ---------------------------------------------------------------- the app shell's own media (#620)
# routes/canvas.py mints the grant on a verified PRIVATE-PAGE serve. The shell at / is not a canvas page, so its media
# leaned on the 50 s __session refresh alone, which a suspended iOS tab throttles. The shell now asks
# POST /api/uploads/grant (from refreshSessionCookie, src/app.js) with the fresh token it just took from Clerk.

@pytest.fixture()
def shell(env, monkeypatch):
    """App with Clerk UNconfigured, so app.require_auth is open and these tests measure the route's OWN check (the
    real deployed chain, gate included, is test_shell_grant_real_clerk_tokens_through_the_app_gate). Without this
    the result would depend on whether the shell running pytest happens to export CLERK_PUBLISHABLE_KEY."""
    import routes.canvas as canvas
    from app import create_app
    monkeypatch.delenv("CLERK_PUBLISHABLE_KEY", raising=False)
    monkeypatch.delenv("VITE_CLERK_PUBLISHABLE_KEY", raising=False)
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env.static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    return app.test_client()


def _shell_grant(client, **kw):
    return client.post("/api/uploads/grant", headers={"Authorization": "Bearer tok"}, **kw)


def test_shell_grant_mints_the_same_scoped_httponly_cookie(shell, monkeypatch):
    _as(monkeypatch, "user_owner")
    r = _shell_grant(shell)
    assert r.status_code == 200, r.status_code
    hdr = _grant_cookie(r)
    assert len(hdr) == 1
    h = hdr[0]
    assert "Path=/uploads/" in h and "HttpOnly" in h and "Secure" in h and "SameSite=Strict" in h
    assert "Max-Age=43200" in h
    assert r.headers.get("Cache-Control") == "no-store"


def test_shell_media_keeps_loading_after_the_clerk_token_expires(shell, env, monkeypatch):
    _as(monkeypatch, "user_owner")
    assert _shell_grant(shell).status_code == 200
    _as(monkeypatch, None)                       # the tab was suspended: __session is present but expired
    r = _media_fetch(shell, "/uploads/clip.mp4")
    assert r.status_code == 206, r.status_code
    assert r.data == MEDIA[:8]
    assert not env.UPLOADS_SHADOW_LOG.exists() or env.UPLOADS_SHADOW_LOG.read_text() == ""


@pytest.mark.parametrize("token", [None, "stale"])
def test_shell_grant_refused_without_a_verified_session(shell, monkeypatch, token):
    _as(monkeypatch, None, token=token)          # no token at all / a stale one
    r = shell.post("/api/uploads/grant")
    assert r.status_code == 401
    assert _grant_cookie(r) == []
    assert _media_fetch(shell, "/uploads/clip.mp4").status_code == 401


def test_shell_grant_refused_for_the_agent_key_alone(shell, monkeypatch):
    _as(monkeypatch, None, token=None)
    r = shell.post("/api/uploads/grant", headers={"X-Agent-Key": "agent-key-for-tests"})
    assert r.status_code == 401
    assert _grant_cookie(r) == []


def test_a_grant_cannot_renew_itself(shell, env, monkeypatch):
    """Holding a valid grant, with no session, must not buy a fresh one: the grant would then never lapse."""
    _as(monkeypatch, None)
    shell.set_cookie("ovu_upload_assets", env.mint_upload_asset_grant(), path="/")
    r = shell.post("/api/uploads/grant")
    assert r.status_code == 401
    assert _grant_cookie(r) == []


def test_shell_grant_does_not_widen_past_single_uploads_reads(shell, env, monkeypatch):
    _as(monkeypatch, "user_owner")
    _shell_grant(shell)
    _as(monkeypatch, None, token=None)
    good = env.mint_upload_asset_grant()
    shell.set_cookie("ovu_upload_assets", good, path="/")        # even if a browser sent it everywhere
    assert shell.get("/api/uploads").status_code == 401                          # the listing
    (env.UPLOADS_DIR / "field-dock").mkdir(exist_ok=True)
    (env.UPLOADS_DIR / "field-dock" / "x.jpg").write_bytes(b"\xff\xd8\xff")
    assert _media_fetch(shell, "/uploads/field-dock/x.jpg").status_code == 401   # an always-private area
    r = shell.get("/pages/bulk-image-uploader.html")                             # a private page
    assert r.status_code in (302, 401) and b"preload" not in r.data
    assert shell.post("/api/uploads/grant").status_code == 401                   # a fresh grant


def test_shell_grant_is_bound_to_its_tenant(shell, monkeypatch):
    _as(monkeypatch, "user_owner")
    assert _shell_grant(shell).status_code == 200                # minted on tenant-a
    _as(monkeypatch, None)
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-b")
    assert _media_fetch(shell, "/uploads/clip.mp4").status_code == 401


def test_shell_grant_is_post_only_and_silent_when_uploads_are_not_gated(shell, env, monkeypatch):
    _as(monkeypatch, "user_owner")
    assert shell.get("/api/uploads/grant").status_code == 405
    monkeypatch.setattr(env, "UPLOADS_REQUIRE_AUTH", False)
    r = _shell_grant(shell)
    assert r.status_code == 204 and _grant_cookie(r) == []


def test_shell_grant_real_clerk_tokens_through_the_app_gate(env, monkeypatch):
    """No auth mocks and Clerk configured, so the request also passes app.require_auth: a fresh Bearer token mints,
    the same browser 2 minutes later (expired __session) still plays the video, an expired Bearer mints nothing."""
    import routes.canvas as canvas
    import services.auth as auth
    from app import create_app
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "k1"
    monkeypatch.setattr(auth, "_jwks_cache", {"keys": [jwk], "fetched_at": time.time()})
    monkeypatch.setattr(auth, "_ALLOWED_USER_IDS", {"user_owner"})
    monkeypatch.setattr(auth, "_CLERK_CONFIGURED", True)
    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_Y2xlcmsuZXhhbXBsZS5jb20k")

    def mint(age):
        iat = int(time.time()) - age
        return jwt.encode({"sub": "user_owner", "iat": iat, "nbf": iat - 10, "exp": iat + 60},
                          key, algorithm="RS256", headers={"kid": "k1"})

    def new_client():
        a, _ = create_app(config_override={"TESTING": True})
        for bp in (canvas.canvas_bp, env.static_files_bp):
            if bp.name not in a.blueprints:
                a.register_blueprint(bp)
        return a.test_client()

    c = new_client()
    anon = c.post("/api/uploads/grant")
    assert anon.status_code == 401 and "accepted_credentials" in anon.get_json()   # app.require_auth is live
    r = c.post("/api/uploads/grant", headers={"Authorization": "Bearer " + mint(age=0)})
    assert r.status_code == 200, (r.status_code, r.data[:200])
    c.set_cookie("__session", mint(age=120), domain="localhost")
    assert _media_fetch(c, "/uploads/clip.mp4").status_code == 206

    stale = new_client()
    r = stale.post("/api/uploads/grant", headers={"Authorization": "Bearer " + mint(age=120)})
    assert r.status_code == 401 and _grant_cookie(r) == []
    stale.set_cookie("__session", mint(age=120), domain="localhost")
    assert _media_fetch(stale, "/uploads/clip.mp4").status_code == 401

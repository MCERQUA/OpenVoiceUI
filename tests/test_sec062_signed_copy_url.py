"""
SEC-062 signed Copy URL tests for Upload Center (default-pages/bulk-image-uploader.html)
and POST /api/uploads/share-link.

Verifies:
  1. Authenticated Clerk session (Bearer JWT or same-origin __session cookie) can mint a
     time-limited signed /uploads/<rel>?exp=&sig= URL via POST /api/uploads/share-link.
  2. Minted link verifies cleanly against services.upload_links.verify() (exact HMAC-SHA256
     + exp contract) and succeeds anonymously under UPLOADS_AUTH_MODE=enforce.
  3. Unsigned /uploads/<rel> link STILL returns 401 under enforce (upload is never opened
     publicly), and tampered sig/exp/path or expired links return 401.
  4. Unauthenticated callers (anonymous, expired/invalid Clerk JWT, viewer-only
     ovu_upload_assets cookie without session, wrong X-Agent-Key, cross-origin CSRF POST)
     cannot mint a signed link (401 / 403).
  5. POST /api/uploads/sign remains strictly X-Agent-Key-only (browser session -> 401).
  6. default-pages/bulk-image-uploader.html wires Copy buttons through /api/uploads/share-link
     and never falls back to copying an unsigned /uploads/ URL on auth/signing error.
"""
import json
from pathlib import Path
import time
from urllib.parse import parse_qs, unquote, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa


REPO_ROOT = Path(__file__).resolve().parents[1]
UPLOADER_HTML = REPO_ROOT / "default-pages" / "bulk-image-uploader.html"


def _runtime_sign_key() -> str:
    return "unit-share-sign-key-" + "abcdef0123456789" * 2


def _runtime_agent_key() -> str:
    return "unit-share-agent-key-" + "9876543210fedcba"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import routes.static_files as sf

    up = tmp_path / "uploads"
    (up / "gallery").mkdir(parents=True)
    (up / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\nhero-image")
    (up / "hero.png.meta.json").write_text('{"tool":"internal"}\n', encoding="utf-8")
    (up / "my photo.png").write_bytes(b"\x89PNG\r\n\x1a\nspace-image")
    (up / "gallery" / "shot.jpg").write_bytes(b"\xff\xd8\xff\xe0gallery-shot")
    (up / "proposal.pdf").write_bytes(b"%PDF-1.4 private-proposal")
    (up / ".dotfile.png").write_bytes(b"\x89PNG\r\n\x1a\nhidden")

    outside = tmp_path / "outside.txt"
    outside.write_text("outside-secret", encoding="utf-8")
    (up / "escape.png").symlink_to(outside)

    monkeypatch.setattr(sf, "UPLOADS_DIR", up)
    monkeypatch.setattr(sf, "UPLOADS_INDEX", up / ".uploads-index.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_SHADOW_LOG", up / ".uploads-auth-shadow.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_REQUIRE_AUTH", True)
    monkeypatch.setattr(sf, "UPLOADS_AUTH_MODE", "enforce")
    monkeypatch.setattr(sf, "_chunk_key", lambda: b"c" * 64)
    monkeypatch.delenv("UPLOADS_PUBLIC_FILES", raising=False)
    monkeypatch.delenv("UPLOADS_PRIVATE_PREFIXES", raising=False)
    monkeypatch.delenv("OVU_PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("JAMBOT_TENANT", raising=False)
    monkeypatch.setenv("UPLOADS_SIGNING_KEY", _runtime_sign_key())
    monkeypatch.setenv("AGENT_API_KEY", _runtime_agent_key())

    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "private-uploader.html").write_text(
        '<html><body><img src="/uploads/hero.png"></body></html>',
        encoding="utf-8",
    )
    manifest = tmp_path / "canvas-manifest.json"
    manifest.write_text(
        json.dumps({"pages": {"private-uploader": {"filename": "private-uploader.html", "is_public": False}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", pages)
    monkeypatch.setattr(canvas, "CANVAS_MANIFEST_PATH", manifest)
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)
    monkeypatch.setattr(canvas, "_manifest_cache", {"data": None, "mtime": 0})
    return sf


@pytest.fixture()
def clerk(monkeypatch):
    import services.auth as auth

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "k-share"
    monkeypatch.setattr(auth, "_jwks_cache", {"keys": [jwk], "fetched_at": time.time()})
    monkeypatch.setattr(auth, "_ALLOWED_USER_IDS", {"user_owner"})
    monkeypatch.setattr(auth, "_CLERK_CONFIGURED", True)

    def mint(age=0, life=60, sub="user_owner"):
        iat = int(time.time()) - age
        return jwt.encode(
            {"sub": sub, "iat": iat, "nbf": iat - 10, "exp": iat + life},
            key,
            algorithm="RS256",
            headers={"kid": "k-share"},
        )

    return mint


@pytest.fixture()
def client(env, clerk, monkeypatch):
    import routes.canvas as canvas
    from app import create_app

    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_sec062_signed_copy")
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env.static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    return app.test_client()


def test_authenticated_bearer_session_mints_valid_signed_link_and_unsigned_stays_401(client, clerk):
    from services import upload_links

    # Unsigned link MUST stay 401 under enforce
    assert client.get("/uploads/hero.png").status_code == 401

    r = client.post(
        "/api/uploads/share-link",
        json={"path": "/uploads/hero.png"},
        headers={"Authorization": "Bearer " + clerk()},
    )
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.headers.get("Cache-Control") == "no-store"
    data = r.get_json()
    assert data["ok"] is True
    assert data["path"] == "hero.png"
    assert data["ttl_s"] == upload_links.DEFAULT_TTL_SECONDS

    parts = urlsplit(data["url"])
    q = parse_qs(parts.query)
    assert q.get("exp") and q.get("sig")
    # Exact HMAC-SHA256 + exp verifier check (same contract as LinkGate / serve_upload)
    assert upload_links.verify(unquote(parts.path), q["exp"][0], q["sig"][0]) == upload_links.OK

    # Anonymous external tool fetching the signed link succeeds (200)
    resp_ok = client.get(f"{parts.path}?{parts.query}", headers={"User-Agent": "ExternalTool/1.0"})
    assert resp_ok.status_code == 200
    assert b"hero-image" in resp_ok.data

    # Unsigned link STILL returns 401 (upload was NOT opened publicly)
    assert client.get("/uploads/hero.png", headers={"User-Agent": "ExternalTool/1.0"}).status_code == 401

    # Tampering signature or expiry or reusing signature on another file -> 401
    sig = q["sig"][0]
    exp = q["exp"][0]
    bad_sig = ("0" if sig[0] != "0" else "1") + sig[1:]
    assert client.get(f"{parts.path}?exp={exp}&sig={bad_sig}").status_code == 401
    assert client.get(f"{parts.path}?exp={int(exp) + 1}&sig={sig}").status_code == 401
    assert client.get(f"/uploads/proposal.pdf?exp={exp}&sig={sig}").status_code == 401


def test_authenticated_session_cookie_mints_signed_link_for_spaces_and_private_docs(client, clerk):
    from services import upload_links

    client.set_cookie("__session", clerk(), domain="localhost")
    for rel_path, expected_bytes in [
        ("/uploads/my photo.png", b"space-image"),
        ("/uploads/gallery/shot.jpg", b"gallery-shot"),
        ("/uploads/proposal.pdf", b"private-proposal"),
    ]:
        r = client.post(
            "/api/uploads/share-link",
            json={"path": rel_path},
            headers={"Origin": "http://localhost"},
        )
        assert r.status_code == 200, (rel_path, r.status_code, r.get_data(as_text=True))
        data = r.get_json()
        parts = urlsplit(data["url"])
        q = parse_qs(parts.query)
        assert upload_links.verify(unquote(parts.path), q["exp"][0], q["sig"][0]) == upload_links.OK

        # Clear cookie to prove anonymous external fetch works strictly via signature
        client.delete_cookie("__session", domain="localhost")
        assert client.get(f"{parts.path}?{parts.query}").data.find(expected_bytes) != -1
        # Unsigned path still 401
        assert client.get(parts.path).status_code == 401
        client.set_cookie("__session", clerk(), domain="localhost")
    client.delete_cookie("__session", domain="localhost")


def test_unauthenticated_expired_wrong_user_and_media_cookie_cannot_mint_signed_link(client, clerk):
    # 1. Anonymous -> 401
    r_anon = client.post("/api/uploads/share-link", json={"path": "/uploads/hero.png"})
    assert r_anon.status_code == 401

    # 2. Expired Clerk Bearer JWT -> 401
    r_exp = client.post(
        "/api/uploads/share-link",
        json={"path": "/uploads/hero.png"},
        headers={"Authorization": "Bearer " + clerk(age=120, life=60)},
    )
    assert r_exp.status_code == 401

    # 3. Non-allowlisted user JWT -> 401
    r_other = client.post(
        "/api/uploads/share-link",
        json={"path": "/uploads/hero.png"},
        headers={"Authorization": "Bearer " + clerk(sub="user_not_allowed")},
    )
    assert r_other.status_code == 401

    # 4. Wrong X-Agent-Key -> 401
    r_bad_key = client.post(
        "/api/uploads/share-link",
        json={"path": "/uploads/hero.png"},
        headers={"X-Agent-Key": "wrong-agent-key"},
    )
    assert r_bad_key.status_code == 401

    # 5. Viewer-only ovu_upload_assets cookie WITHOUT live Clerk session -> 401
    client.set_cookie("__session", clerk(age=0), domain="localhost")
    assert client.get("/pages/private-uploader.html").status_code == 200
    client.set_cookie("__session", clerk(age=120, life=60), domain="localhost")
    # Media cookie lets <img> load hero.png, but MUST NOT mint new signed links
    assert client.get("/uploads/hero.png", headers={"Accept": "image/*"}).status_code == 200
    r_cookie_only = client.post("/api/uploads/share-link", json={"path": "/uploads/hero.png"})
    assert r_cookie_only.status_code == 401
    client.delete_cookie("__session", domain="localhost")

    # 6. Cross-origin CSRF POST with valid __session cookie -> 403 csrf_blocked
    client.set_cookie("__session", clerk(age=0), domain="localhost")
    r_csrf = client.post(
        "/api/uploads/share-link",
        json={"path": "/uploads/hero.png"},
        headers={"Origin": "https://evil.example"},
    )
    assert r_csrf.status_code == 403
    client.delete_cookie("__session", domain="localhost")

    # 7. GET method not allowed (405 with valid auth, 401 anonymous)
    assert client.get(
        "/api/uploads/share-link",
        headers={"Authorization": "Bearer " + clerk()},
    ).status_code == 405


def test_share_link_rejects_traversal_dotfiles_sidecars_and_missing_key(client, clerk, monkeypatch):
    hdr = {"Authorization": "Bearer " + clerk()}
    for bad_path in (
        "",
        "../outside.txt",
        ".dotfile.png",
        "escape.png",
        "gallery/../hero.png",
        "hero.png\x00.jpg",
    ):
        r = client.post("/api/uploads/share-link", json={"path": bad_path}, headers=hdr)
        assert r.status_code == 400, (bad_path, r.status_code)

    # Provenance sidecar refused (404)
    assert client.post("/api/uploads/share-link", json={"path": "hero.png.meta.json"}, headers=hdr).status_code == 404
    # Missing file -> 404
    assert client.post("/api/uploads/share-link", json={"path": "nope.png"}, headers=hdr).status_code == 404

    # Missing signing key -> 503 (never silently returns an unsigned URL)
    monkeypatch.delenv("UPLOADS_SIGNING_KEY", raising=False)
    r_nokey = client.post("/api/uploads/share-link", json={"path": "/uploads/hero.png"}, headers=hdr)
    assert r_nokey.status_code == 503
    assert r_nokey.get_json()["ok"] is False


def test_open_self_hosted_mode_returns_204_while_agent_sign_stays_key_only(env, clerk, monkeypatch):
    from app import create_app

    # /api/uploads/sign MUST stay strictly X-Agent-Key-only even with valid Clerk session
    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_sec062_signed_copy")
    app_auth, _ = create_app(config_override={"TESTING": True})
    if env.static_files_bp.name not in app_auth.blueprints:
        app_auth.register_blueprint(env.static_files_bp)
    c_auth = app_auth.test_client()
    assert c_auth.post(
        "/api/uploads/sign",
        json={"path": "hero.png"},
        headers={"Authorization": "Bearer " + clerk()},
    ).status_code == 401

    # Self-hosted open mode (UPLOADS_REQUIRE_AUTH=False and Clerk unconfigured) -> 204
    monkeypatch.setattr(env, "UPLOADS_REQUIRE_AUTH", False)
    monkeypatch.delenv("CLERK_PUBLISHABLE_KEY", raising=False)
    monkeypatch.delenv("VITE_CLERK_PUBLISHABLE_KEY", raising=False)
    app_open, _ = create_app(config_override={"TESTING": True})
    if env.static_files_bp.name not in app_open.blueprints:
        app_open.register_blueprint(env.static_files_bp)
    c_open = app_open.test_client()
    assert c_open.post("/api/uploads/share-link", json={"path": "/uploads/hero.png"}).status_code == 204


def test_bulk_image_uploader_html_uses_share_link_and_has_updated_version_stamp():
    html = UPLOADER_HTML.read_text(encoding="utf-8")
    head = "\n".join(html.splitlines()[:5])
    # installed copies re-seed on a new stamp: it must be the signed-copy one or a later one
    stamp = head.split("openvoiceui-version:", 1)[1].split()[0]
    assert stamp >= "2026-12-16-signed-copy"
    assert "/api/uploads/share-link" in html
    assert "function mintShareUrl(" in html
    assert "async function cpUrl(" in html
    # Never copies raw location.origin+f.url directly on click
    assert "onclick=\"cpUrl('${full}')\"" not in html
    assert "onclick=\"cpUrl('${res.url}')\"" not in html

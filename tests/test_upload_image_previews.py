"""?w=640 on /uploads/<img> answers a small persisted WebP; originals untouched; same auth as serve_upload."""
import io
import json
import os
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from PIL import Image


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import routes.static_files as sf

    up = tmp_path / "uploads"
    up.mkdir()
    # noisy image so the PNG original is big
    im = Image.effect_noise((1600, 1600), 80).convert("RGB")
    im.save(up / "post-1.png")
    (up / "note.txt").write_bytes(b"plain text")
    (up / "tiny.png").write_bytes(b"")
    Image.new("RGB", (100, 100), "red").save(up / "small.png")
    monkeypatch.setattr(sf, "UPLOADS_DIR", up)
    monkeypatch.setattr(sf, "UPLOADS_INDEX", up / ".uploads-index.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_SHADOW_LOG", up / ".uploads-auth-shadow.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_REQUIRE_AUTH", True)
    monkeypatch.setattr(sf, "UPLOADS_AUTH_MODE", "enforce")
    monkeypatch.setattr(sf, "_chunk_key", lambda: b"k" * 64)
    for v in ("UPLOADS_PUBLIC_FILES", "UPLOADS_PRIVATE_PREFIXES", "OVU_PUBLIC_BASE_URL", "JAMBOT_TENANT"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("UPLOADS_SIGNING_KEY", "unit-sign-key-" + "0123456789abcdef" * 2)
    monkeypatch.setenv("AGENT_API_KEY", "unit-agent-key-fedcba9876543210")
    pages = tmp_path / "pages"
    pages.mkdir()
    manifest = tmp_path / "canvas-manifest.json"
    manifest.write_text(json.dumps({"pages": {}}))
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
    jwk["kid"] = "k1"
    monkeypatch.setattr(auth, "_jwks_cache", {"keys": [jwk], "fetched_at": time.time()})
    monkeypatch.setattr(auth, "_ALLOWED_USER_IDS", {"user_owner"})
    monkeypatch.setattr(auth, "_CLERK_CONFIGURED", True)

    def mint():
        iat = int(time.time())
        return jwt.encode({"sub": "user_owner", "iat": iat, "nbf": iat - 10, "exp": iat + 60},
                          key, algorithm="RS256", headers={"kid": "k1"})
    return mint


@pytest.fixture()
def client(env, clerk, monkeypatch):
    import routes.canvas as canvas
    from app import create_app
    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_previews")
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env.static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    c = app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + clerk()
    return c


def test_preview_generated_small_webp(client, env):
    orig = (env.UPLOADS_DIR / "post-1.png").read_bytes()
    r = client.get("/uploads/post-1.png?w=640")
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("image/webp")
    assert len(r.data) < len(orig) / 2
    im = Image.open(io.BytesIO(r.data))
    assert im.format == "WEBP" and im.width == 640
    assert "no-store" in r.headers["Cache-Control"]  # no-cache policy untouched
    assert (env.UPLOADS_DIR / ".previews" / "640" / "post-1.png.webp").is_file()
    assert (env.UPLOADS_DIR / "post-1.png").read_bytes() == orig  # original untouched


def test_second_request_reuses_cached_file(client, env):
    client.get("/uploads/post-1.png?w=640")
    p = env.UPLOADS_DIR / ".previews" / "640" / "post-1.png.webp"
    old = time.time() + 5
    os.utime(p, (old, old))
    before = p.stat().st_mtime_ns
    r = client.get("/uploads/post-1.png?w=640")
    assert r.status_code == 200
    assert p.stat().st_mtime_ns == before


def test_changed_original_rebuilds_preview(client, env):
    client.get("/uploads/post-1.png?w=640")
    p = env.UPLOADS_DIR / ".previews" / "640" / "post-1.png.webp"
    os.utime(p, (1, 1))
    client.get("/uploads/post-1.png?w=640")
    assert p.stat().st_mtime > 1000


def test_auth_enforced_on_preview(env, clerk, monkeypatch):
    import routes.canvas as canvas
    from app import create_app
    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_previews")
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env.static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    anon = app.test_client()
    r = anon.get("/uploads/post-1.png?w=640")
    assert r.status_code in (401, 403)
    assert not (env.UPLOADS_DIR / ".previews").exists()  # nothing generated for the unauthenticated


def test_missing_file_404(client):
    assert client.get("/uploads/nope.png?w=640").status_code == 404


def test_previews_dir_not_servable(client):
    client.get("/uploads/post-1.png?w=640")
    assert client.get("/uploads/.previews/640/post-1.png.webp").status_code == 404


def test_non_image_passes_through(client):
    r = client.get("/uploads/note.txt?w=640")
    assert r.status_code == 200 and r.data == b"plain text"


def test_small_image_and_bad_width_and_corrupt_pass_through(client, env):
    small = (env.UPLOADS_DIR / "small.png").read_bytes()
    assert client.get("/uploads/small.png?w=640").data == small
    full = (env.UPLOADS_DIR / "post-1.png").read_bytes()
    assert client.get("/uploads/post-1.png?w=999999").data == full
    assert client.get("/uploads/post-1.png").data == full
    assert client.get("/uploads/tiny.png?w=640").status_code == 200  # corrupt -> original, no 500


def test_download_keeps_full_file(client, env):
    full = (env.UPLOADS_DIR / "post-1.png").read_bytes()
    r = client.get("/uploads/post-1.png?w=640&download=1")
    assert r.data == full

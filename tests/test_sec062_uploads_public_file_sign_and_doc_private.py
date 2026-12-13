"""
SEC-062 hardening suite:
  1. UPLOADS_PUBLIC_FILES exact-file image-only allowlist.
  2. Key-only POST /api/uploads/sign endpoint (X-Agent-Key only).
  3. Always-private document/archive extensions (.pdf, .docx, .xlsx, .csv, .zip)
     enforced whenever CANVAS_REQUIRE_AUTH is on, regardless of UPLOADS_AUTH_MODE.
"""
import json
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa


def _runtime_sign_key() -> str:
    return "unit-sign-key-" + "0123456789abcdef" * 2


def _runtime_agent_key() -> str:
    return "unit-agent-key-" + "fedcba9876543210"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import routes.static_files as sf

    up = tmp_path / "uploads"
    (up / "brand").mkdir(parents=True)
    (up / "field-dock").mkdir(parents=True)
    (up / "sms").mkdir(parents=True)
    (up / "voice-clips").mkdir(parents=True)
    (up / "receipts").mkdir(parents=True)

    # Synthetic images (all 6 allowed extensions + disallowed .svg/.html/.js)
    (up / "email-logo.jpg").write_bytes(b"\xff\xd8\xff\xe0logo-jpg")
    (up / "photo.jpeg").write_bytes(b"\xff\xd8\xff\xe0photo-jpeg")
    (up / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\nicon")
    (up / "anim.gif").write_bytes(b"GIF89a")
    (up / "brand" / "banner.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
    (up / "hero.avif").write_bytes(b"\x00\x00\x00\x1cftypavif")
    (up / "unlisted.jpg").write_bytes(b"\xff\xd8\xff\xe0unlisted")
    (up / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe0ordinary-photo")
    (up / "vector.svg").write_bytes(b"<svg></svg>")
    (up / "page.html").write_bytes(b"<h1>hi</h1>")
    (up / "app.js").write_bytes(b"console.log(1)")
    (up / ".hidden.jpg").write_bytes(b"\xff\xd8\xff\xe0hidden")
    (up / "brand" / ".dot.png").write_bytes(b"\x89PNG\r\n\x1a\ndot")

    # Always-private prefix files
    (up / "field-dock" / "receipt.jpg").write_bytes(b"\xff\xd8\xff\xe0fd-receipt")
    (up / "sms" / "inbound.jpg").write_bytes(b"\xff\xd8\xff\xe0sms-in")
    (up / "sms" / "invoice.pdf").write_bytes(b"%PDF-1.4 sms-invoice")
    (up / "voice-clips" / "clip.jpg").write_bytes(b"\xff\xd8\xff\xe0vc")
    (up / "receipts" / "r1.jpg").write_bytes(b"\xff\xd8\xff\xe0r1")

    # Always-private document/archive files
    (up / "report.pdf").write_bytes(b"%PDF-1.4 confidential-report")
    (up / "UPPER.PDF").write_bytes(b"%PDF-1.4 upper-pdf")
    (up / "quote.docx").write_bytes(b"PK\x03\x04docx-quote")
    (up / "leads.xlsx").write_bytes(b"PK\x03\x04xlsx-leads")
    (up / "export.csv").write_bytes(b"name,email\nAlice,a@example.test\n")
    (up / "bundle.zip").write_bytes(b"PK\x03\x04zip-bundle")

    # Symlinks for traversal/escape/disguise negative tests
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside-secret")
    (up / "escape-link.jpg").symlink_to(outside)
    (up / "disguised-pdf.jpg").symlink_to(up / "report.pdf")
    (up / "disguised-fd.jpg").symlink_to(up / "field-dock" / "receipt.jpg")

    monkeypatch.setattr(sf, "UPLOADS_DIR", up)
    monkeypatch.setattr(sf, "UPLOADS_INDEX", up / ".uploads-index.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_SHADOW_LOG", up / ".uploads-auth-shadow.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_REQUIRE_AUTH", True)
    monkeypatch.setattr(sf, "UPLOADS_AUTH_MODE", "enforce")
    monkeypatch.setattr(sf, "_chunk_key", lambda: b"k" * 64)
    monkeypatch.delenv("UPLOADS_PUBLIC_FILES", raising=False)
    monkeypatch.delenv("UPLOADS_PRIVATE_PREFIXES", raising=False)
    monkeypatch.delenv("OVU_PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("JAMBOT_TENANT", raising=False)
    monkeypatch.setenv("UPLOADS_SIGNING_KEY", _runtime_sign_key())
    monkeypatch.setenv("AGENT_API_KEY", _runtime_agent_key())

    # Public canvas page embedding both an image and private docs (to prove docs stay closed)
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "public-brochure.html").write_text(
        '<html><body>'
        '<img src="/uploads/photo.jpg">'
        '<a href="/uploads/report.pdf">Report</a>'
        '<a href="/uploads/sms/invoice.pdf">SMS Invoice</a>'
        '<a href="/uploads/quote.docx">Quote</a>'
        '<a href="/uploads/leads.xlsx">Leads</a>'
        '<a href="/uploads/export.csv">CSV</a>'
        '<a href="/uploads/bundle.zip">Zip</a>'
        '</body></html>'
    )
    (pages / "private-home.html").write_text('<html><body><img src="/uploads/photo.jpg"></body></html>')
    manifest = tmp_path / "canvas-manifest.json"
    manifest.write_text(json.dumps({"pages": {
        "public-brochure": {"filename": "public-brochure.html", "is_public": True},
        "private-home": {"filename": "private-home.html", "is_public": False},
    }}))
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

    def mint(age=0, life=60, sub="user_owner"):
        iat = int(time.time()) - age
        return jwt.encode(
            {"sub": sub, "iat": iat, "nbf": iat - 10, "exp": iat + life},
            key,
            algorithm="RS256",
            headers={"kid": "k1"},
        )

    return mint


@pytest.fixture()
def client(env, clerk, monkeypatch):
    import routes.canvas as canvas
    from app import create_app

    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_sec062_uploads_suite")
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env.static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    return app.test_client()


def _shadow_rows(sf):
    p = sf.UPLOADS_SHADOW_LOG
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


# ===========================================================================
# Feature 1: UPLOADS_PUBLIC_FILES exact-file image-only allowlist
# ===========================================================================

def test_public_files_allows_all_six_image_extensions_exact_match(client, env, monkeypatch):
    monkeypatch.setenv(
        "UPLOADS_PUBLIC_FILES",
        "email-logo.jpg, /photo.jpeg; icon.png\nanim.gif\t/brand/banner.webp hero.avif",
    )
    for rel, expected in [
        ("email-logo.jpg", b"logo-jpg"),
        ("photo.jpeg", b"photo-jpeg"),
        ("icon.png", b"icon"),
        ("anim.gif", b"GIF89a"),
        ("brand/banner.webp", b"WEBP"),
        ("hero.avif", b"ftypavif"),
    ]:
        r = client.get(f"/uploads/{rel}", headers={"Accept": "image/*"})
        assert r.status_code == 200, (rel, r.status_code)
        assert expected in r.data
    assert _shadow_rows(env) == []
    # Unlisted sibling stays 401
    assert client.get("/uploads/unlisted.jpg", headers={"Accept": "image/*"}).status_code == 401
    # Removing from env immediately re-closes
    monkeypatch.delenv("UPLOADS_PUBLIC_FILES")
    assert client.get("/uploads/email-logo.jpg", headers={"Accept": "image/*"}).status_code == 401


@pytest.mark.parametrize("bad_env,probe", [
    ("*.jpg", "/uploads/email-logo.jpg"),
    ("email-*.jpg", "/uploads/email-logo.jpg"),
    ("email-logo.jp?", "/uploads/email-logo.jpg"),
    ("brand/", "/uploads/brand/banner.webp"),
    ("brand", "/uploads/brand/banner.webp"),
    ("vector.svg", "/uploads/vector.svg"),
    ("page.html", "/uploads/page.html"),
    ("app.js", "/uploads/app.js"),
    ("report.pdf", "/uploads/report.pdf"),
    ("quote.docx", "/uploads/quote.docx"),
    ("leads.xlsx", "/uploads/leads.xlsx"),
    ("export.csv", "/uploads/export.csv"),
    ("bundle.zip", "/uploads/bundle.zip"),
    (".hidden.jpg", "/uploads/.hidden.jpg"),
    ("brand/.dot.png", "/uploads/brand/.dot.png"),
    ("../email-logo.jpg", "/uploads/email-logo.jpg"),
    ("brand/../email-logo.jpg", "/uploads/email-logo.jpg"),
    ("field-dock/receipt.jpg", "/uploads/field-dock/receipt.jpg"),
    ("sms/inbound.jpg", "/uploads/sms/inbound.jpg"),
    ("voice-clips/clip.jpg", "/uploads/voice-clips/clip.jpg"),
])
def test_public_files_rejects_wildcards_dirs_non_images_dotfiles_and_private_prefixes(
    client, monkeypatch, bad_env, probe
):
    monkeypatch.setenv("UPLOADS_PUBLIC_FILES", bad_env)
    r = client.get(probe, headers={"Accept": "image/*"})
    assert r.status_code in (401, 404), (bad_env, probe, r.status_code)
    assert r.status_code != 200


def test_public_files_respects_custom_private_prefixes_and_symlinks_and_never_opens_listing(
    client, monkeypatch
):
    monkeypatch.setenv("UPLOADS_PRIVATE_PREFIXES", "receipts/")
    monkeypatch.setenv(
        "UPLOADS_PUBLIC_FILES",
        "receipts/r1.jpg, disguised-pdf.jpg, disguised-fd.jpg, email-logo.jpg",
    )
    assert client.get("/uploads/receipts/r1.jpg").status_code == 401
    assert client.get("/uploads/disguised-pdf.jpg").status_code == 401
    assert client.get("/uploads/disguised-fd.jpg").status_code == 401
    assert client.get("/api/uploads").status_code == 401
    assert client.get("/uploads/email-logo.jpg").status_code == 200


# ===========================================================================
# Feature 2: Key-only POST /api/uploads/sign
# ===========================================================================

def test_sign_endpoint_auth_is_strictly_agent_key_only(client, clerk, monkeypatch):
    # Anonymous -> 401
    assert client.post("/api/uploads/sign", json={"path": "email-logo.jpg"}).status_code == 401
    # Wrong X-Agent-Key -> 401
    assert client.post(
        "/api/uploads/sign",
        json={"path": "email-logo.jpg"},
        headers={"X-Agent-Key": "wrong-key"},
    ).status_code == 401
    # Valid Clerk Bearer session WITHOUT X-Agent-Key -> 401
    assert client.post(
        "/api/uploads/sign",
        json={"path": "email-logo.jpg"},
        headers={"Authorization": "Bearer " + clerk()},
    ).status_code == 401
    # Valid Clerk __session cookie WITHOUT X-Agent-Key -> 401
    client.set_cookie("__session", clerk(), domain="localhost")
    assert client.post("/api/uploads/sign", json={"path": "email-logo.jpg"}).status_code == 401
    # Valid Clerk cookie WITH wrong X-Agent-Key -> 401
    assert client.post(
        "/api/uploads/sign",
        json={"path": "email-logo.jpg"},
        headers={"X-Agent-Key": "wrong-key"},
    ).status_code == 401
    client.delete_cookie("__session", domain="localhost")
    # GET method not allowed
    assert client.get(
        "/api/uploads/sign",
        headers={"X-Agent-Key": _runtime_agent_key()},
    ).status_code == 405
    # Fail closed if AGENT_API_KEY is unset
    monkeypatch.delenv("AGENT_API_KEY", raising=False)
    assert client.post(
        "/api/uploads/sign",
        json={"path": "email-logo.jpg"},
        headers={"X-Agent-Key": ""},
    ).status_code == 401
    assert client.post(
        "/api/uploads/sign",
        json={"path": "email-logo.jpg"},
        headers={"X-Agent-Key": _runtime_agent_key()},
    ).status_code == 401


@pytest.mark.parametrize("payload", [
    {},
    {"path": ""},
    {"path": "/"},
    {"path": "/uploads/"},
    {"path": 123},
    {"path": "../outside-secret.txt"},
    {"path": "brand/../email-logo.jpg"},
    {"path": ".hidden.jpg"},
    {"path": "brand/.dot.png"},
    {"path": "brand\\banner.webp"},
    {"path": "email-logo.jpg\x00.png"},
    {"path": "escape-link.jpg"},
    {"path": "email-logo.jpg", "ttl_s": True},
    {"path": "email-logo.jpg", "ttl_s": False},
    {"path": "email-logo.jpg", "ttl_s": "3600"},
    {"path": "email-logo.jpg", "ttl_s": 12.5},
    {"path": "email-logo.jpg", "ttl_s": 0},
    {"path": "email-logo.jpg", "ttl_s": -5},
    {"path": "email-logo.jpg", "ttl_s": 30 * 86400 + 1},
])
def test_sign_endpoint_rejects_bad_paths_and_ttls_with_400(client, payload):
    r = client.post(
        "/api/uploads/sign",
        json=payload,
        headers={"X-Agent-Key": _runtime_agent_key()},
    )
    assert r.status_code == 400, (payload, r.status_code, r.get_data(as_text=True))
    assert r.get_json()["ok"] is False


def test_sign_endpoint_missing_file_and_dir_return_404_and_missing_key_returns_503(client, monkeypatch):
    hdr = {"X-Agent-Key": _runtime_agent_key()}
    assert client.post("/api/uploads/sign", json={"path": "does-not-exist.jpg"}, headers=hdr).status_code == 404
    assert client.post("/api/uploads/sign", json={"path": "brand"}, headers=hdr).status_code == 404

    monkeypatch.delenv("UPLOADS_SIGNING_KEY", raising=False)
    r = client.post("/api/uploads/sign", json={"path": "email-logo.jpg"}, headers=hdr)
    assert r.status_code == 503
    assert r.get_json() == {"ok": False, "error": "uploads signing key not configured"}


def test_sign_endpoint_end_to_end_and_tamper_rejection(client, monkeypatch):
    hdr = {"X-Agent-Key": _runtime_agent_key()}
    # Accepts /uploads/<rel> and default TTL (7d)
    r = client.post("/api/uploads/sign", json={"path": "/uploads/report.pdf"}, headers=hdr)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.headers.get("Cache-Control") == "no-store"
    data = r.get_json()
    assert data["ok"] is True
    assert data["path"] == "report.pdf"
    assert data["ttl_s"] == 7 * 86400
    assert data["query"].startswith("exp=") and "&sig=" in data["query"]
    assert data["url"].endswith("/uploads/report.pdf?" + data["query"])

    # Anonymous GET of minted URL succeeds under enforce
    parts = urlsplit(data["url"])
    signed_rel = f"{parts.path}?{parts.query}"
    resp_ok = client.get(signed_rel)
    assert resp_ok.status_code == 200
    assert b"confidential-report" in resp_ok.data

    # Tampering 1 char of sig -> 401
    q = parse_qs(parts.query)
    sig = q["sig"][0]
    tampered_sig = ("0" if sig[0] != "0" else "1") + sig[1:]
    assert client.get(f"{parts.path}?exp={q['exp'][0]}&sig={tampered_sig}").status_code == 401
    # Tampering exp -> 401
    assert client.get(f"{parts.path}?exp={int(q['exp'][0]) + 1}&sig={sig}").status_code == 401

    # Aliases "file" and "ttl", boundary TTLs (1s and 30d), and internal host base URL
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-synth")
    r2 = client.post(
        "/api/uploads/sign",
        json={"file": "brand/banner.webp", "ttl": 300},
        headers={**hdr, "Host": "openvoiceui:5001"},
    )
    assert r2.status_code == 200
    d2 = r2.get_json()
    assert d2["path"] == "brand/banner.webp" and d2["ttl_s"] == 300
    assert d2["url"].startswith("https://tenant-synth.jam-bot.com/uploads/brand/banner.webp?exp=")

    assert client.post("/api/uploads/sign", json={"path": "email-logo.jpg", "ttl_s": 1}, headers=hdr).status_code == 200
    assert client.post(
        "/api/uploads/sign", json={"path": "email-logo.jpg", "ttl_s": 30 * 86400}, headers=hdr
    ).status_code == 200


# ===========================================================================
# Feature 3: Always-private document extensions regardless of UPLOADS_AUTH_MODE
# ===========================================================================

@pytest.mark.parametrize("mode", ["shadow", "off", "enforce"])
@pytest.mark.parametrize("doc_name", [
    "report.pdf",
    "UPPER.PDF",
    "quote.docx",
    "leads.xlsx",
    "export.csv",
    "bundle.zip",
    "sms/invoice.pdf",
    "does-not-exist.pdf",
])
def test_always_private_docs_denied_in_every_auth_mode_even_if_public_page_or_public_files(
    client, env, monkeypatch, mode, doc_name
):
    monkeypatch.setattr(env, "UPLOADS_AUTH_MODE", mode)
    monkeypatch.setenv("UPLOADS_PUBLIC_FILES", doc_name)
    r = client.get(f"/uploads/{doc_name}")
    assert r.status_code == 401, (mode, doc_name, r.status_code)
    rows = _shadow_rows(env)
    assert rows and rows[-1]["file"] == doc_name and rows[-1]["mode"] == "always-enforce"


@pytest.mark.parametrize("mode", ["shadow", "off", "enforce"])
@pytest.mark.parametrize("raw_name,url_path", [
    ("x.pdf.", "/uploads/x.pdf."),
    ("x.pdf ", "/uploads/x.pdf%20"),
])
def test_always_private_docs_trailing_dot_and_space_denied_in_every_auth_mode(
    client, env, monkeypatch, mode, raw_name, url_path
):
    (env.UPLOADS_DIR / raw_name).write_bytes(b"%PDF-1.4 trailing-char-doc")
    monkeypatch.setattr(env, "UPLOADS_AUTH_MODE", mode)
    r = client.get(url_path)
    assert r.status_code == 401, (mode, raw_name, r.status_code)
    rows = _shadow_rows(env)
    assert rows and rows[-1]["file"] == raw_name and rows[-1]["mode"] == "always-enforce"


def test_always_private_docs_reject_owner_media_cookie_and_disguised_symlink(client, env, clerk, monkeypatch):
    monkeypatch.setattr(env, "UPLOADS_AUTH_MODE", "shadow")
    # Owner opens private page, receives ovu_upload_assets cookie, then Clerk session expires
    client.set_cookie("__session", clerk(age=0), domain="localhost")
    assert client.get("/pages/private-home.html").status_code == 200
    client.set_cookie("__session", clerk(age=120), domain="localhost")
    # Ordinary image works with owner-media cookie; docs (including sms/invoice.pdf) stay 401
    assert client.get("/uploads/photo.jpg", headers={"Accept": "image/*"}).status_code == 200
    assert client.get("/uploads/report.pdf").status_code == 401
    assert client.get("/uploads/sms/invoice.pdf").status_code == 401
    assert client.get("/uploads/disguised-pdf.jpg").status_code == 401


def test_shadow_mode_unchanged_for_non_doc_files(client, env, monkeypatch):
    monkeypatch.setattr(env, "UPLOADS_AUTH_MODE", "shadow")
    # Ordinary unreferenced image in shadow mode still returns 200 + logs a shadow row
    r = client.get("/uploads/unlisted.jpg", headers={"Accept": "image/*"})
    assert r.status_code == 200
    rows = _shadow_rows(env)
    assert any(row["file"] == "unlisted.jpg" and row["mode"] == "shadow" for row in rows)


def test_always_private_docs_allowed_with_agent_key_session_or_signed_url_and_open_when_auth_off(
    client, env, clerk, monkeypatch
):
    monkeypatch.setattr(env, "UPLOADS_AUTH_MODE", "shadow")
    hdr = {"X-Agent-Key": _runtime_agent_key()}
    # X-Agent-Key -> 200
    r_key = client.get("/uploads/report.pdf", headers=hdr)
    assert r_key.status_code == 200 and b"confidential-report" in r_key.data
    # Valid Clerk session -> 200
    r_sess = client.get("/uploads/report.pdf", headers={"Authorization": "Bearer " + clerk()})
    assert r_sess.status_code == 200
    # Signed URL minted via POST /api/uploads/sign -> 200 anonymously
    minted = client.post("/api/uploads/sign", json={"path": "report.pdf"}, headers=hdr).get_json()
    parts = urlsplit(minted["url"])
    r_sig = client.get(f"{parts.path}?{parts.query}")
    assert r_sig.status_code == 200 and b"confidential-report" in r_sig.data
    # Self-hosted open mode (UPLOADS_REQUIRE_AUTH=False) -> 200
    monkeypatch.setattr(env, "UPLOADS_REQUIRE_AUTH", False)
    assert client.get("/uploads/report.pdf").status_code == 200

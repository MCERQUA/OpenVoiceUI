"""
/uploads/ media follows its page's is_public (the /uploads/ sibling of the /pages/ asset gate, SEC-094).

Measured 2026-12-07 on one tenant (shadow log joined with nginx): a PUBLIC canvas page opened from a shared link
(no referer, signed out, Mac Chrome) loaded 200, and every photo, poster and video it embeds from /uploads/ wrote a
would-deny row: reason no-credential, enforce_action 401. Under UPLOADS_AUTH_MODE=enforce the page would render with
11 broken images and videos, and the link-preview fetchers (facebookexternalhit, iMessage) reading its og:image
would get 401 too. The owner-media cookie cannot help: a public page serve verifies nobody, so it never mints one.

The fix: a file a page served without a session embeds is served to anyone (grant `public_page`), single files only.
It never opens the /api/uploads listing, an always-private area, a dotfile or a file only a private page names, and
it closes again the moment the page goes private.
"""
import json

import pytest

PUBLIC_HTML = (
    b'<html><head><meta property="og:image" content="https://tenant-a.jam-bot.com/uploads/og-roof.jpg"></head>'
    b'<body><img src="/uploads/logo.png"><img src="../uploads/rel-shot.jpg">'
    b'<video src="/uploads/spray.mp4" poster="/uploads/spray-poster.jpg"></video>'
    b'<img src="/uploads/sms/inbound.jpg"><img src="/uploads/.uploads-index.jsonl">'
    b'<img src="/uploads/field-dock/receipt.jpg">'
    b'<img src="/uploads/../secret.png"></body></html>'
)
PRIVATE_HTML = b'<html><body><img src="/uploads/private-only.jpg"></body></html>'
FILES = ["og-roof.jpg", "logo.png", "rel-shot.jpg", "spray.mp4", "spray-poster.jpg", "private-only.jpg",
         "unreferenced.jpg"]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import routes.static_files as sf
    root = tmp_path / "canvas-pages"
    root.mkdir()
    (root / "public-page.html").write_bytes(PUBLIC_HTML)
    (root / "private-page.html").write_bytes(PRIVATE_HTML)
    manifest = tmp_path / "canvas-manifest.json"
    manifest.write_text(json.dumps({"pages": {
        "public-page": {"is_public": True}, "private-page": {"is_public": False}}}))
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", root)
    monkeypatch.setattr(canvas, "CANVAS_MANIFEST_PATH", manifest)
    monkeypatch.setattr(canvas, "_manifest_cache", {"data": None, "mtime": 0})
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)

    up = tmp_path / "uploads"
    (up / "sms").mkdir(parents=True)
    (up / "field-dock").mkdir()
    (up / "field-dock" / "receipt.jpg").write_bytes(b"private-receipt")
    for name in FILES:
        (up / name).write_bytes(b"media-" + name.encode())
    (up / "sms" / "inbound.jpg").write_bytes(b"private-mms")
    (up / "sms" / "unembedded.jpg").write_bytes(b"private-mms-2")
    (up / "sms" / "private-only.jpg").write_bytes(b"private-mms-3")
    monkeypatch.setattr(sf, "UPLOADS_DIR", up)
    monkeypatch.setattr(sf, "UPLOADS_INDEX", up / ".uploads-index.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_SHADOW_LOG", up / ".uploads-auth-shadow.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_REQUIRE_AUTH", True)
    monkeypatch.setattr(sf, "UPLOADS_AUTH_MODE", "enforce")
    monkeypatch.setattr(sf, "_chunk_key", lambda: b"k" * 64)
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-a")
    monkeypatch.setenv("AGENT_API_KEY", "agent-key-for-tests")
    sf._manifest_path_for_test = manifest
    return sf


@pytest.fixture()
def client(env, monkeypatch):
    import routes.canvas as canvas
    import services.auth as auth
    from app import create_app
    monkeypatch.setattr(auth, "get_token_from_request", lambda: None)     # signed out: no __session, no Bearer
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: None)
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env.static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    return app.test_client()


IMG = {"Accept": "image/avif,image/webp,image/apng,*/*", "Referer": "https://tenant-a.jam-bot.com/pages/public-page.html"}


# ---------------------------------------------------------------- the fix (fail before, pass after)

@pytest.mark.parametrize("name", ["logo.png", "spray-poster.jpg", "og-roof.jpg", "rel-shot.jpg"])
def test_signed_out_viewer_of_a_public_page_gets_its_media(client, name):
    r = client.get(f"/uploads/{name}", headers=IMG)
    assert r.status_code == 200, (name, r.status_code)
    assert r.data == b"media-" + name.encode()


def test_public_page_video_range_request_plays(client):
    r = client.get("/uploads/spray.mp4", headers={"Range": "bytes=0-4", "Accept": "*/*"})
    assert r.status_code == 206 and r.data == b"media"


def test_link_preview_fetcher_gets_the_og_image(client):
    r = client.get("/uploads/og-roof.jpg", headers={"User-Agent": "facebookexternalhit/1.1", "Accept": "*/*"})
    assert r.status_code == 200


def test_shadow_mode_writes_no_would_deny_row_for_public_page_media(client, env, monkeypatch):
    monkeypatch.setattr(env, "UPLOADS_AUTH_MODE", "shadow")
    for name in ("logo.png", "spray-poster.jpg", "og-roof.jpg"):
        assert client.get(f"/uploads/{name}", headers=IMG).status_code == 200
    assert not env.UPLOADS_SHADOW_LOG.exists() or env.UPLOADS_SHADOW_LOG.read_text() == ""


# ---------------------------------------------------------------- what must still be denied

@pytest.mark.parametrize("name", ["private-only.jpg", "unreferenced.jpg"])
def test_media_no_public_page_embeds_is_still_401(client, env, name):
    assert client.get(f"/uploads/{name}", headers=IMG).status_code == 401
    rows = [json.loads(l) for l in env.UPLOADS_SHADOW_LOG.read_text().splitlines()]
    assert rows[-1]["file"] == name and rows[-1]["reason"] == "no-credential"
    assert rows[-1]["grants"]["public_page"] == "absent"


def test_a_public_page_opens_only_the_sms_files_it_embeds(client):
    """uploads/sms/ (inbound MMS) is the one always-private area the public_page grant reaches, and only for the
    exact files a public page embeds."""
    r = client.get("/uploads/sms/inbound.jpg", headers=IMG)
    assert r.status_code == 200 and r.data == b"private-mms"
    # negatives: an sms file no public page names, one only a private page could name, a sibling by traversal
    assert client.get("/uploads/sms/unembedded.jpg", headers=IMG).status_code == 401
    assert client.get("/uploads/sms/private-only.jpg", headers=IMG).status_code == 401
    assert client.get("/uploads/sms/../sms/unembedded.jpg", headers=IMG).status_code in (401, 404)
    assert client.get("/uploads/sms/inbound.jpg/../unembedded.jpg", headers=IMG).status_code in (401, 404)


def test_a_public_page_never_opens_other_always_private_areas(client):
    # the public page embeds field-dock/receipt.jpg; every private area but sms/ stays closed to it
    assert client.get("/uploads/field-dock/receipt.jpg", headers=IMG).status_code == 401


def test_sms_closes_again_when_the_embedding_page_goes_private(client, env):
    import os, time
    assert client.get("/uploads/sms/inbound.jpg", headers=IMG).status_code == 200
    env._manifest_path_for_test.write_text(json.dumps({"pages": {
        "public-page": {"is_public": False}, "private-page": {"is_public": False}}}))
    t = time.time() + 5
    os.utime(env._manifest_path_for_test, (t, t))
    assert client.get("/uploads/sms/inbound.jpg", headers=IMG).status_code == 401


def test_a_public_page_never_opens_the_listing(client):
    assert client.get("/api/uploads").status_code == 401


def test_dotfiles_and_traversal_named_by_a_public_page_stay_closed(client):
    assert client.get("/uploads/.uploads-index.jsonl").status_code == 404


def test_media_closes_again_when_the_page_goes_private(client, env):
    assert client.get("/uploads/logo.png", headers=IMG).status_code == 200
    env._manifest_path_for_test.write_text(json.dumps({"pages": {
        "public-page": {"is_public": False}, "private-page": {"is_public": False}}}))
    import os, time
    t = time.time() + 5
    os.utime(env._manifest_path_for_test, (t, t))
    assert client.get("/uploads/logo.png", headers=IMG).status_code == 401


def test_a_valid_session_still_opens_private_media(client, monkeypatch):
    import services.auth as auth
    monkeypatch.setattr(auth, "get_token_from_request", lambda: "tok")
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: "user_owner")
    assert client.get("/uploads/private-only.jpg", headers=IMG).status_code == 200


def test_resolver_unit():
    from routes.canvas import _resolve_upload_ref as r
    assert r("/uploads/a.jpg", "") == "a.jpg"
    assert r("https://x.jam-bot.com/uploads/sub/a.jpg", "") == "sub/a.jpg"
    assert r("//x/uploads/a.jpg", "") == "a.jpg"
    assert r("../uploads/a.jpg", "") == "a.jpg"
    assert r("../../uploads/a.jpg", "sub") == "a.jpg"
    for bad in ("/uploads/.x.jpg", "/uploads/../a.jpg", "/pages/a.jpg", "a.jpg", "data:image/png;base64,x.png",
                "/uploads/sub/.hidden.png", "/uploads/"):
        assert r(bad, "") is None, bad

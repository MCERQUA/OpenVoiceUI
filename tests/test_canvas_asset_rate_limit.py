"""
Canvas-page asset GETs a viewer may already load are exempt from the default rate limit (2026-12-02).

Every /pages/ file is ONE Flask-Limiter endpoint bucket (canvas_pages_proxy), so a scroll animation built from
frame images (sunroom-3d-demo, ~1072 files) returned "429 Too Many Requests: 200 per 1 minute" to its signed-in
owner. The exemption applies only when the canvas asset gate would serve the file anyway; anonymous callers of
private assets, HTML pages and API routes keep the limit.
"""
import json

import pytest

LIMIT = 5
BURST = LIMIT * 4


@pytest.fixture()
def pages(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import routes.static_files as sf
    root = tmp_path / "canvas-pages"
    (root / "demo" / "frames").mkdir(parents=True)
    (root / "demo" / "frames" / "f_0001.jpg").write_bytes(b"frame")
    (root / "shared.png").write_bytes(b"pub")
    (root / "private-page.html").write_bytes(b"<html><body><img src='demo/frames/f_0001.jpg'></body></html>")
    (root / "public-page.html").write_bytes(b"<html><body><img src='shared.png'></body></html>")
    manifest = tmp_path / "canvas-manifest.json"
    manifest.write_text(json.dumps({"pages": {
        "private-page": {"is_public": False}, "public-page": {"is_public": True},
    }}))
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", root)
    monkeypatch.setattr(canvas, "CANVAS_MANIFEST_PATH", manifest)
    monkeypatch.setattr(canvas, "_manifest_cache", {"data": None, "mtime": 0})
    monkeypatch.setattr(canvas, "_public_asset_cache", {"sig": None, "at": 0, "refs": frozenset()})
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)
    monkeypatch.setattr(sf, "_chunk_key", lambda: b"k" * 64)
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-a")
    monkeypatch.setenv("RATELIMIT_DEFAULT", f"{LIMIT}/minute")
    return canvas


@pytest.fixture()
def client(pages):
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    if "canvas" not in app.blueprints:
        app.register_blueprint(pages.canvas_bp)
    app.add_url_rule("/api/rate-probe", "rate_probe", lambda: "ok")
    return app.test_client()


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, "get_token_from_request", lambda: "tok" if user else None)
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: user)


def _codes(client, path, n=BURST):
    return [client.get(path).status_code for _ in range(n)]


def test_signed_in_owner_loads_many_frames_without_429(client, monkeypatch):
    _as(monkeypatch, "user_owner")
    codes = _codes(client, "/pages/demo/frames/f_0001.jpg")
    assert codes == [200] * BURST


def test_anonymous_private_asset_stays_gated_and_limited(client, monkeypatch):
    _as(monkeypatch, None)
    codes = _codes(client, "/pages/demo/frames/f_0001.jpg")
    assert 200 not in codes                      # the Clerk asset gate still runs
    assert codes[:LIMIT] == [401] * LIMIT
    assert 429 in codes[LIMIT:]                  # and the limit still applies to anonymous callers


def test_public_page_asset_is_exempt_for_anonymous_viewer(client, monkeypatch):
    _as(monkeypatch, None)
    assert _codes(client, "/pages/shared.png") == [200] * BURST


def test_html_pages_and_api_routes_keep_the_limit_when_signed_in(client, monkeypatch):
    _as(monkeypatch, "user_owner")
    assert 429 in _codes(client, "/pages/private-page.html")
    assert 429 in _codes(client, "/api/rate-probe")


def test_asset_grant_cookie_exempts_after_session_expires(client, monkeypatch):
    _as(monkeypatch, "user_owner")
    r = client.get("/pages/private-page.html")
    assert r.status_code == 200
    _as(monkeypatch, None)                        # Clerk token expired; the page's asset grant cookie remains
    assert _codes(client, "/pages/demo/frames/f_0001.jpg") == [200] * BURST

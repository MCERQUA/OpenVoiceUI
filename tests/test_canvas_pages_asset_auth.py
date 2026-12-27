"""
/pages/ non-asset auth gate (2026-09-15): with CANVAS_REQUIRE_AUTH on, only embedded-asset types are served
(and since 2026-11-21, SEC-094, only when a public page references them -- see test_canvas_pages_asset_default_deny)
without a session; page backups, .htm, data/doc files and extensionless files need one. Slug-only URLs still
redirect to their .html page, and the self-hosted default (auth off) is unchanged.
"""
import pytest


@pytest.fixture()
def pages(tmp_path, monkeypatch):
    import routes.canvas as canvas
    for name, body in {
        "logo.png": b"\x89PNG\r\n", "app.webmanifest": b"{}", "plan.json": b'{"secret": 1}',
        "report.html.bak-20260626-002747": b"<html>old private page</html>", "legacy.htm": b"<html>x</html>",
        "notes": b"no extension file", "slugpage.html": b"<html>slug</html>",
    }.items():
        (tmp_path / name).write_bytes(body)
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", tmp_path)
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)
    return canvas


@pytest.fixture()
def client(pages):
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    if "canvas" not in app.blueprints:
        app.register_blueprint(pages.canvas_bp)
    return app.test_client()


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, "get_token_from_request", lambda: "tok" if user else None)
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: user)


@pytest.mark.parametrize("path,expected", [
    ("logo.png", 401), ("app.webmanifest", 401),   # no public page names them (SEC-094)
    ("plan.json", 401), ("report.html.bak-20260626-002747", 401), ("legacy.htm", 401), ("notes", 401),
])
def test_anonymous(client, monkeypatch, path, expected):
    _as(monkeypatch, None)
    assert client.get(f"/pages/{path}").status_code == expected


def test_slug_only_url_still_redirects(client, monkeypatch):
    _as(monkeypatch, "user_123")
    r = client.get("/pages/slugpage")
    assert r.status_code == 301 and r.headers["Location"].endswith("/pages/slugpage.html")


def test_slug_only_url_of_a_public_page_redirects_without_a_session(client, pages, monkeypatch, tmp_path):
    manifest = tmp_path / "manifest-of-the-test.json"
    manifest.write_text('{"pages": {"slugpage": {"is_public": true}}}')
    monkeypatch.setattr(pages, "CANVAS_MANIFEST_PATH", manifest)
    monkeypatch.setattr(pages, "_manifest_cache", {"data": None, "mtime": 0})
    _as(monkeypatch, None)
    r = client.get("/pages/slugpage")
    assert r.status_code == 301 and r.headers["Location"].endswith("/pages/slugpage.html")


@pytest.mark.parametrize("headers", [
    {}, {"Accept": "text/html"}, {"Accept": "text/html", "Sec-Fetch-Dest": "iframe"},
    {"Accept": "text/html", "Sec-Fetch-Dest": "document"},
], ids=["plain", "browser", "frame", "tab"])
def test_without_a_session_a_short_address_says_nothing_about_the_page(client, monkeypatch, headers):
    _as(monkeypatch, None)
    there, missing = (client.get(f"/pages/{name}", headers=headers) for name in ("slugpage", "no-such-page"))
    assert there.status_code == missing.status_code and there.status_code in (401, 302)
    assert there.data.replace(b"slugpage", b"no-such-page") == missing.data
    assert there.headers.get("Location", "").replace("slugpage", "no-such-page") == missing.headers.get("Location", "")


@pytest.mark.parametrize("headers", [
    {}, {"Accept": "text/html"}, {"Accept": "text/html", "Sec-Fetch-Dest": "iframe"},
    {"Accept": "text/html", "Sec-Fetch-Dest": "document"},
], ids=["plain", "browser", "frame", "tab"])
@pytest.mark.parametrize("tail", ["", "/", "?x=1"])
def test_without_a_session_a_file_without_an_extension_looks_like_a_missing_name(client, monkeypatch, headers, tail):
    _as(monkeypatch, None)
    there, missing = (client.get(f"/pages/{name}{tail}", headers=headers) for name in ("notes", "no-such-page"))
    assert there.status_code == missing.status_code and there.status_code in (401, 302)
    assert b"no extension file" not in there.data
    assert there.data.replace(b"notes", b"no-such-page") == missing.data
    assert there.headers.get("Location", "").replace("notes", "no-such-page") == missing.headers.get("Location", "")


@pytest.mark.parametrize("has_page", [True, False])
def test_a_public_page_of_the_same_name_does_not_open_the_file(client, pages, monkeypatch, tmp_path, has_page):
    manifest = tmp_path / "manifest-of-the-test.json"
    manifest.write_text('{"pages": {"notes": {"is_public": true}}}')
    monkeypatch.setattr(pages, "CANVAS_MANIFEST_PATH", manifest)
    monkeypatch.setattr(pages, "_manifest_cache", {"data": None, "mtime": 0})
    if has_page:
        (tmp_path / "notes.html").write_bytes(b"<html>public</html>")
    _as(monkeypatch, None)
    r = client.get("/pages/notes")
    assert r.status_code == (301 if has_page else 404) and b"no extension file" not in r.data
    _as(monkeypatch, "user_123")
    assert client.get("/pages/notes").data == b"no extension file"


@pytest.mark.parametrize("path", ["plan.json", "report.html.bak-20260626-002747", "legacy.htm", "notes"])
def test_signed_in_user_gets_non_asset_files(client, monkeypatch, path):
    _as(monkeypatch, "user_123")
    assert client.get(f"/pages/{path}").status_code == 200


def test_auth_off_default_unchanged(client, pages, monkeypatch):
    monkeypatch.setattr(pages, "CANVAS_REQUIRE_AUTH", False)
    _as(monkeypatch, None)
    assert client.get("/pages/plan.json").status_code == 200


# Trailing punctuation glued to a page link (2026-11-07, a tenant's "brand-post-checklist.html." 404s).
@pytest.mark.parametrize("bad,clean", [
    ("slugpage.html.", "slugpage.html"), ("slugpage.html,", "slugpage.html"),
    ("slugpage.html).", "slugpage.html"), ("slugpage.html’", "slugpage.html"),
    ("missing.html.", "missing.html"),   # unconditional: the redirect must not reveal which pages exist
])
def test_trailing_punctuation_redirects_to_clean_url(client, monkeypatch, bad, clean):
    _as(monkeypatch, None)
    r = client.get(f"/pages/{bad}")
    assert r.status_code == 301 and r.headers["Location"].endswith(f"/pages/{clean}")


def test_trailing_punctuation_redirect_keeps_query_string(client, monkeypatch):
    _as(monkeypatch, None)
    r = client.get("/pages/slugpage.html.?t=123")
    assert r.status_code == 301 and r.headers["Location"].endswith("/pages/slugpage.html?t=123")


def test_page_backup_is_not_rewritten(client, monkeypatch):
    _as(monkeypatch, None)
    assert client.get("/pages/report.html.bak-20260626-002747").status_code == 401

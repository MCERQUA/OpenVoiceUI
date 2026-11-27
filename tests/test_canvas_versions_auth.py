"""
Canvas page version history follows its page's is_public (2026-11-27).

GET /api/canvas/versions/<page> (listing) and GET /api/canvas/versions/<page>/<ts> (the old HTML) sat under the
public-read /api/canvas/ prefix with no gate of their own, so with CANVAS_REQUIRE_AUTH on, a logged-out caller got
the full HTML of every saved version of a PRIVATE page that /pages/<page>.html answers 401 for (measured on
danielle and test-dev 2026-11-27). Both routes now take the same decision as /pages/ (one gate function,
_page_view_gate): public page -> open, OS page -> open, any other page -> Clerk session (or the tenant's own agent
key, which the app gate accepts on every non-admin path and the canvas-pages skill documents for this listing).
"""
import pytest

TS = 1709510400


@pytest.fixture()
def canvas(tmp_path, monkeypatch):
    import routes.canvas as canvas
    import services.canvas_versioning as cv
    vdir = tmp_path / ".versions"
    vdir.mkdir()
    for page in ("secret", "shown", "desktop", "shown.child"):
        (tmp_path / f"{page}.html").write_bytes(f"<html>{page} now</html>".encode())
        (vdir / f"{page}.{TS}.html").write_bytes(f"<html>{page} old</html>".encode())
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", tmp_path)
    monkeypatch.setattr(cv, "CANVAS_PAGES_DIR", tmp_path)
    monkeypatch.setattr(canvas, "load_canvas_manifest", lambda: {"pages": {
        "secret": {"is_public": False}, "shown": {"is_public": True}, "shown.child": {"is_public": False},
    }})
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)
    monkeypatch.delenv("AGENT_API_KEY", raising=False)
    return canvas


@pytest.fixture()
def client(canvas):
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    if "canvas" not in app.blueprints:
        app.register_blueprint(canvas.canvas_bp)
    return app.test_client()


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, "get_token_from_request", lambda: "tok" if user else None)
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: user)


def _urls(page):
    return (f"/api/canvas/versions/{page}", f"/api/canvas/versions/{page}/{TS}")


@pytest.mark.parametrize("page", ["secret", "secret.html", "never-registered", "%2A"])
def test_anonymous_non_public_page_versions_denied(client, monkeypatch, page):
    _as(monkeypatch, None)
    for url in _urls(page):
        r = client.get(url)
        assert r.status_code == 401, url
        assert b"secret old" not in r.data


def test_anonymous_browser_navigation_also_401_not_html(client, monkeypatch):
    _as(monkeypatch, None)
    r = client.get(f"/api/canvas/versions/secret/{TS}", headers={"Accept": "text/html"})
    assert r.status_code == 401 and b"secret old" not in r.data


def test_pages_route_and_versions_route_agree(client, monkeypatch):
    """The one decision: the page and its history are refused / allowed together."""
    _as(monkeypatch, None)
    assert client.get("/pages/secret.html").status_code == 401
    assert client.get(f"/api/canvas/versions/secret/{TS}").status_code == 401
    assert client.get("/pages/shown.html").status_code == 200
    assert client.get(f"/api/canvas/versions/shown/{TS}").status_code == 200


@pytest.mark.parametrize("page", ["shown", "desktop"])
def test_anonymous_public_or_os_page_versions_allowed(client, monkeypatch, page):
    _as(monkeypatch, None)
    listing, body = _urls(page)
    r = client.get(listing)
    assert r.status_code == 200 and r.get_json()["count"] == 1
    r = client.get(body)
    assert r.status_code == 200 and r.data == f"<html>{page} old</html>".encode()


def test_public_listing_does_not_include_a_dotted_private_page(client, monkeypatch):
    """versions/shown used to glob 'shown.*.html', which also matched private 'shown.child.<ts>.html'."""
    _as(monkeypatch, None)
    names = [v["filename"] for v in client.get("/api/canvas/versions/shown").get_json()["versions"]]
    assert names == [f"shown.{TS}.html"]


def test_signed_in_user_gets_private_page_versions(client, monkeypatch):
    _as(monkeypatch, "user_123")
    listing, body = _urls("secret")
    assert client.get(listing).get_json()["count"] == 1
    r = client.get(body)
    assert r.status_code == 200 and r.data == b"<html>secret old</html>"


def test_tenant_agent_key_gets_private_page_versions(client, monkeypatch):
    _as(monkeypatch, None)
    monkeypatch.setenv("AGENT_API_KEY", "k-agent")
    listing, body = _urls("secret")
    assert client.get(listing, headers={"X-Agent-Key": "k-agent"}).status_code == 200
    assert client.get(body, headers={"X-Agent-Key": "k-agent"}).status_code == 200
    assert client.get(body, headers={"X-Agent-Key": "wrong"}).status_code == 401


def test_auth_off_default_unchanged(client, canvas, monkeypatch):
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", False)
    _as(monkeypatch, None)
    assert client.get("/pages/secret.html").status_code == 200
    for url in _urls("secret"):
        assert client.get(url).status_code == 200, url


def test_wildcard_page_id_is_not_a_glob(client, monkeypatch):
    _as(monkeypatch, "user_123")
    r = client.get("/api/canvas/versions/%2A")
    assert r.status_code == 200 and r.get_json()["count"] == 0


# ── /api/canvas/build-log/<project> (2026-11-27) ─────────────────────────────────────────────────────────────────
# Returns the tenant agent's parsed z-code session lines (agent text, commands run, file paths). Under the same
# public-read /api/canvas/ prefix with no gate of its own, and any project name falls back to ALL session files, so
# test-dev answered a logged-out GET /api/canvas/build-log/x with 200 and 24,875 B. Its one UI caller
# (default-pages/website-setup.html) uses authGet (Bearer + same-origin cookie). Now: auth off -> open (as /pages/),
# else a verified Clerk session or the tenant's own agent key.

BUILD_SECRET = "agent-session-marker-text"


@pytest.fixture()
def build_log(canvas, tmp_path, monkeypatch):
    import json
    ws = tmp_path / "ws"
    sessions = ws / "Agent" / "scripts" / "logs" / "zcode-sessions"
    sessions.mkdir(parents=True)
    line = {"type": "assistant", "timestamp": "2026-11-27T16:00:00Z",
            "message": {"content": [{"type": "text", "text": BUILD_SECRET}]}}
    (sessions / "s1.jsonl").write_text(json.dumps(line) + "\n")
    monkeypatch.setattr(canvas, "WORKSPACE_DIR", ws)
    monkeypatch.setattr(canvas, "_ZCODE_SESSIONS_DIR", sessions)
    return canvas


@pytest.mark.parametrize("project", ["x", "my-site"])
def test_anonymous_build_log_denied(client, build_log, monkeypatch, project):
    _as(monkeypatch, None)
    for accept in ("application/json", "text/html"):
        r = client.get(f"/api/canvas/build-log/{project}", headers={"Accept": accept})
        assert r.status_code == 401, (project, accept)
        assert BUILD_SECRET.encode() not in r.data


def test_signed_in_user_gets_build_log(client, build_log, monkeypatch):
    _as(monkeypatch, "user_123")
    r = client.get("/api/canvas/build-log/x")
    assert r.status_code == 200 and r.get_json()["status"] == "ok"
    assert any(BUILD_SECRET in ln for ln in r.get_json()["lines"])


def test_tenant_agent_key_gets_build_log_wrong_key_does_not(client, build_log, monkeypatch):
    _as(monkeypatch, None)
    monkeypatch.setenv("AGENT_API_KEY", "k-agent")
    assert client.get("/api/canvas/build-log/x", headers={"X-Agent-Key": "k-agent"}).status_code == 200
    r = client.get("/api/canvas/build-log/x", headers={"X-Agent-Key": "wrong"})
    assert r.status_code == 401 and BUILD_SECRET.encode() not in r.data


def test_build_log_auth_off_default_unchanged(client, build_log, monkeypatch):
    monkeypatch.setattr(build_log, "CANVAS_REQUIRE_AUTH", False)
    _as(monkeypatch, None)
    r = client.get("/api/canvas/build-log/x")
    assert r.status_code == 200 and any(BUILD_SECRET in ln for ln in r.get_json()["lines"])


def test_build_log_bad_project_name_still_400_for_signed_in(client, build_log, monkeypatch):
    _as(monkeypatch, "user_123")
    assert client.get("/api/canvas/build-log/Bad.Name").status_code == 400


# ── The 7 remaining private reads under app.py's public-read prefixes (2026-11-27 sweep) ─────────────────────────
# app.py lets every GET under _PUBLIC_READ_PREFIXES skip its global check, so each of these routes must gate itself.
# Measured logged-out on test-dev: the icon global library (other tenants' icon prompts + images), /api/suno list
# (lyrics) and status, /api/canvas/context (current page summary), /api/profiles/active + /<id> (system_prompt),
# /api/faces (enrolled names). All now take _private_canvas_api_denied: auth off -> open (as /pages/), else the
# tenant's own agent key or a verified Clerk session. Callers: the signed-in app / private canvas pages (cookie or
# Bearer) and the tenant agent (X-Agent-Key).

PRIV = "private-marker-7f3a"


@pytest.fixture()
def private_reads(canvas, tmp_path, monkeypatch):
    import routes.icons as icons
    import routes.suno as suno
    import routes.profiles as profiles
    import routes.vision as vision
    # icons: two tenants' generated icons on the shared root
    root = tmp_path / "clients"
    for tenant in ("tenant-a", "tenant-b"):
        gen = root / tenant / "openvoiceui" / "icons" / "generated"
        gen.mkdir(parents=True)
        (gen / "logo.png").write_bytes(b"\x89PNG-" + tenant.encode())
        (gen / "logo.png.meta.json").write_text('{"prompt": "%s %s"}' % (PRIV, tenant))
    monkeypatch.setattr(icons, "GLOBAL_ICONS_ROOT", root)
    monkeypatch.setitem(icons._global_icon_cache, "built_at", 0.0)
    monkeypatch.setitem(icons._global_icon_cache, "items", [])
    # suno: one song with lyrics, one finished job
    music = tmp_path / "music"
    music.mkdir()
    (music / "song.mp3").write_bytes(b"ID3")
    monkeypatch.setattr(suno, "SUNO_API_KEY", "k-suno")
    monkeypatch.setattr(suno, "GENERATED_MUSIC_DIR", music)
    monkeypatch.setattr(suno, "_load_generated_metadata",
                        lambda: {"song.mp3": {"title": PRIV, "lyrics": PRIV, "kind": "jingle"}})
    monkeypatch.setitem(suno.suno_jobs, "job-1", {"status": "complete", "title": PRIV, "url": "/u"})
    # profiles: a full profile carrying a system_prompt
    class _P:
        id = "default"
        def to_dict(self):
            return {"id": "default", "system_prompt": PRIV}
    class _M:
        def list_profiles(self):
            return [{"id": "default"}]
        def get_profile(self, pid):
            return _P() if pid == "default" else None
    monkeypatch.setattr(profiles, "get_profile_manager", lambda: _M())
    monkeypatch.setattr(profiles, "_active_profile_id", "default")
    # faces: one enrolled person
    faces = tmp_path / "faces"
    (faces / PRIV).mkdir(parents=True)
    monkeypatch.setattr(vision, "FACES_DIR", faces)
    # canvas context: what the UI last posted
    monkeypatch.setitem(canvas.canvas_context, "page_content", PRIV)
    monkeypatch.setitem(canvas.canvas_context, "all_pages", [PRIV])
    return canvas


@pytest.fixture()
def pclient(private_reads):
    from app import create_app
    import routes.icons as icons
    import routes.suno as suno
    import routes.profiles as profiles
    import routes.vision as vision
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (private_reads.canvas_bp, icons.icons_bp, suno.suno_bp, profiles.profiles_bp, vision.vision_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    return app.test_client()


PRIVATE_READS = [
    "/api/icons/global-library",
    "/api/icons/global-library/image/tenant-b/logo.png",
    "/api/suno",                          # default action=list
    "/api/suno?action=list",
    "/api/suno?action=list_jingles",
    "/api/suno?action=status&job_id=job-1",
    "/api/canvas/context",
    "/api/profiles/active",
    "/api/profiles/default",
    "/api/faces",
]


@pytest.mark.parametrize("url", PRIVATE_READS)
def test_anonymous_private_read_denied(pclient, monkeypatch, url):
    _as(monkeypatch, None)
    for accept in ("application/json", "text/html"):
        r = pclient.get(url, headers={"Accept": accept})
        assert r.status_code == 401, (url, accept)
        assert PRIV.encode() not in r.data and b"PNG-tenant" not in r.data


@pytest.mark.parametrize("url", PRIVATE_READS)
def test_signed_in_user_gets_private_read(pclient, monkeypatch, url):
    _as(monkeypatch, "user_123")
    r = pclient.get(url)
    assert r.status_code == 200, url
    assert PRIV.encode() in r.data or b"PNG-tenant-b" in r.data, url


@pytest.mark.parametrize("url", PRIVATE_READS)
def test_tenant_agent_key_gets_private_read_wrong_key_does_not(pclient, monkeypatch, url):
    _as(monkeypatch, None)
    monkeypatch.setenv("AGENT_API_KEY", "k-agent")
    assert pclient.get(url, headers={"X-Agent-Key": "k-agent"}).status_code == 200, url
    r = pclient.get(url, headers={"X-Agent-Key": "wrong"})
    assert r.status_code == 401 and PRIV.encode() not in r.data, url


@pytest.mark.parametrize("url", PRIVATE_READS)
def test_private_read_auth_off_default_unchanged(pclient, private_reads, monkeypatch, url):
    monkeypatch.setattr(private_reads, "CANVAS_REQUIRE_AUTH", False)
    _as(monkeypatch, None)
    assert pclient.get(url).status_code == 200, url


@pytest.mark.parametrize("url", ["/api/suno?action=jingle_styles", "/api/profiles", "/api/icons/library"])
def test_harmless_neighbours_stay_open(pclient, monkeypatch, url):
    """Regression guard: the gate is per private read, not the whole prefix."""
    _as(monkeypatch, None)
    assert pclient.get(url).status_code != 401, url

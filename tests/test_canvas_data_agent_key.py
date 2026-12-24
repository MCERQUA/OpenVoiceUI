"""
GET /api/canvas/data/<f>.json accepts the tenant's own agent key (X-Agent-Key), like its POST.

app.py's gate lets the agent key POST any non-admin path, so canvas_data_write already accepted the agent's
writes; but the GET route's own gate (_canvas_data_denied) only took a Clerk session, so with
CANVAS_REQUIRE_AUTH on the agent could write a state file it could not read back through the API
(read-modify-write by the agent broke with a 401). The GET now takes the same grants as the other private
canvas reads: verified Clerk session or the tenant's own agent key. Anonymous and wrong-key callers stay 401.
"""
import json

import pytest

KEY = "k" * 64
MARK = "private-state-9c1e"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import routes.canvas as canvas
    data = tmp_path / "_data"
    data.mkdir()
    (data / "studio-state.json").write_text(json.dumps({"m": MARK}))
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", tmp_path)
    monkeypatch.setattr(canvas, "_CANVAS_DATA_DIR", data)
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)
    monkeypatch.setenv("AGENT_API_KEY", KEY)
    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_x")
    import services.auth as auth
    monkeypatch.setattr(auth, "get_token_from_request", lambda: None)
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: None)
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    if "canvas" not in app.blueprints:
        app.register_blueprint(canvas.canvas_bp)
    return app.test_client()


URL = "/api/canvas/data/studio-state.json"


def test_anonymous_get_denied(client):
    r = client.get(URL)
    assert r.status_code == 401 and MARK.encode() not in r.data


def test_wrong_agent_key_get_denied(client):
    r = client.get(URL, headers={"X-Agent-Key": "x" * 64})
    assert r.status_code == 401 and MARK.encode() not in r.data


def test_agent_key_get_allowed(client):
    r = client.get(URL, headers={"X-Agent-Key": KEY})
    assert r.status_code == 200 and r.get_json() == {"m": MARK}


def test_agent_key_read_modify_write_roundtrip(client):
    h = {"X-Agent-Key": KEY}
    cur = client.get(URL, headers=h).get_json()
    cur["posts"] = [{"id": 1}]
    assert client.post(URL, headers=h, json=cur).status_code == 200
    assert client.get(URL, headers=h).get_json() == {"m": MARK, "posts": [{"id": 1}]}


def test_agent_key_as_bearer_is_not_the_agent_grant(client):
    """The agent key travels in X-Agent-Key; as a Bearer token it is just an invalid Clerk token."""
    r = client.get(URL, headers={"Authorization": f"Bearer {KEY}"})
    assert r.status_code == 401


# ── everything else behind the same gate: what the key opens, and that no other key opens it ─────────────────────

OTHER_INSTANCE_KEY = "o" * 64

#: file below canvas-pages -> URL. All are private: no public page references them.
GATED = {
    "_data/studio-state.json": ["/api/canvas/data/studio-state.json", "/canvas-data/studio-state.json",
                                "/pages/_data/studio-state.json"],
    "_data/.backups/studio-state.merge-20260101T00.json": [
        "/canvas-data/.backups/studio-state.merge-20260101T00.json",
        "/pages/_data/.backups/studio-state.merge-20260101T00.json"],
    "plan-page.html.bak-20260101": ["/pages/plan-page.html.bak-20260101"],
    "plan-page.bak": ["/pages/plan-page.bak"],
    "site-plan.md": ["/pages/site-plan.md"],
    "photo.png": ["/pages/photo.png"],
}
URLS = [(rel, url) for rel, urls in GATED.items() for url in urls]


@pytest.fixture()
def gated(client, tmp_path, monkeypatch):
    import routes.canvas as canvas
    monkeypatch.setattr(canvas, "load_canvas_manifest", lambda: {"pages": {}})
    for rel in GATED:
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"m": MARK}))
    (tmp_path / "plan-page.html").write_text(f"<html><body>{MARK}</body></html>")
    return client


def test_own_agent_key_opens_every_gated_file(gated):
    for _rel, url in URLS:
        r = gated.get(url, headers={"X-Agent-Key": KEY})
        assert r.status_code == 200 and MARK.encode() in r.data, url


@pytest.mark.parametrize("headers", [{}, {"X-Agent-Key": "x" * 64}, {"X-Agent-Key": OTHER_INSTANCE_KEY},
                                     {"X-Agent-Key": KEY[:-1]}, {"X-Agent-Key": ""}],
                         ids=["no-key", "wrong-key", "another-instance", "prefix", "empty"])
def test_no_other_key_opens_any_gated_file(gated, headers):
    for _rel, url in URLS:
        r = gated.get(url, headers=headers)
        assert r.status_code == 401 and MARK.encode() not in r.data, url


@pytest.mark.parametrize("own", [OTHER_INSTANCE_KEY, ""], ids=["another-instance", "no-key-configured"])
def test_this_key_opens_nothing_on_an_instance_that_does_not_own_it(gated, monkeypatch, own):
    monkeypatch.setenv("AGENT_API_KEY", own)
    for _rel, url in URLS:
        r = gated.get(url, headers={"X-Agent-Key": KEY})
        assert r.status_code == 401 and MARK.encode() not in r.data, url


def test_the_key_does_not_open_a_private_page_itself(gated):
    """The live .html is decided by _page_view_gate, which this change leaves alone."""
    r = gated.get("/pages/plan-page.html", headers={"X-Agent-Key": KEY})
    assert r.status_code == 401 and MARK.encode() not in r.data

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

"""POST /api/conversation/interject must say whether the message reached the running turn.

test-dev 2026-12-05 16:36Z: an owner sent a photo message while a reply was in flight. The app
routed it to /interject, the gateway could not steer (comms-brain has no send_steer; every tenant's
app moved to it on 2026-12-04), send_steer returned False, and the endpoint still answered
{"action": "queued"}. The message was gone; the agent replied "I don't see anything attached".

Now the reply carries `delivered` (True only when the gateway took it) and the action is
'not_delivered' when it did not, so the client sends it as its own turn instead. On the pre-change
route the undelivered case FAILS (no `delivered` key, action 'queued').
"""
import pytest


@pytest.fixture(scope="module")
def interject_client():
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    from routes.conversation import conversation_bp
    try:
        app.register_blueprint(conversation_bp)
    except Exception:
        pass
    return app.test_client()


@pytest.fixture
def steer(monkeypatch):
    """Control what the gateway's send_steer answers; record what it was handed."""
    import routes.conversation as conv
    calls = []
    state = {"ok": False}

    def fake_send_steer(message, session_key, gateway_id=None):
        calls.append(message)
        return state["ok"]

    monkeypatch.setattr(conv.gateway_manager, "send_steer", fake_send_steer)
    logged = []
    monkeypatch.setattr(conv, "log_conversation", lambda *a, **k: logged.append(a))
    return state, calls, logged


def _post(client, text):
    return client.post("/api/conversation/interject",
                       json={"message": text, "source": "clawdbot-sendMessage"})


def test_context_not_delivered_when_gateway_cannot_steer(interject_client, steer):
    state, calls, logged = steer
    state["ok"] = False
    r = _post(interject_client, "Give these to host, we are doing a rebrand")
    assert r.status_code == 200
    j = r.get_json()
    assert j["lane"] == "context"
    assert j.get("delivered") is False, j
    assert j["action"] == "not_delivered", j
    assert calls == ["Give these to host, we are doing a rebrand"]
    # logged once, when the client sends it as its own turn - not here as well
    assert logged == []


def test_context_delivered_when_gateway_steers(interject_client, steer):
    state, calls, logged = steer
    state["ok"] = True
    j = _post(interject_client, "also add the blue one").get_json()
    assert j["lane"] == "context"
    assert j["delivered"] is True
    assert j["action"] == "queued"
    assert len(logged) == 1


def test_steer_lane_not_delivered(interject_client, steer):
    state, _calls, _logged = steer
    state["ok"] = False
    j = _post(interject_client, "no wait, stop that and do the other one").get_json()
    if j["lane"] != "steer":
        pytest.skip(f"classifier put this in {j['lane']}, not steer")
    assert j["delivered"] is False
    assert j["action"] == "not_delivered"

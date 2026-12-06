"""
A background push must not land in the middle of a voice turn.

Measured 2026-12-02: a background job's result was pushed into the owner's app
while the agent was still answering her, twice in six hours (bubble, canvas
page and speech over the live reply), and she corrected the agent both times.

Now (services/push_turn_hold.py):
  * POST /api/conversation opens a turn for the request's user and closes it at
    text_done, on an error, when the client disconnects, or when a non-streamed
    reply is returned;
  * a proactive_message frame reaching that user's push socket during the turn
    is held (log: "proactive_push queued_during_turn") and written in arrival
    order once the turn closes;
  * no push is held longer than MAX_HOLD_S, a full hold releases its oldest
    frame, and another user's turn holds nothing.

The socket half runs server.py's own _serve_push_socket / push_proactive_message
(lifted with ast by tests/test_push_socket.py's loader); the turn half runs the
real /api/conversation route with a scripted gateway.
"""

import json
import logging
import threading
from pathlib import Path

import pytest

import routes.conversation as conv
from services import push_turn_hold as pth
from tests.test_push_socket import FakeBrowserSocket, _load, _serve, _wait_until

LOG = "services.push_turn_hold"


@pytest.fixture(autouse=True)
def _clean_turns():
    with pth._lock:
        pth._turns.clear()
    yield
    with pth._lock:
        pth._turns.clear()


def _pushes(ws):
    return [f["text"] for f in ws.sent if f.get("type") == "proactive_message"]


def _visible_socket(tmp_path, user_id=None):
    ns = _load(tmp_path / ".proactive-push.jsonl")
    ws = FakeBrowserSocket()
    if user_id is None:
        _serve(ns, ws)
    else:
        threading.Thread(target=ns["_serve_push_socket"], args=(ws,),
                         kwargs={"keepalive_s": 5.0, "user_id": user_id}, daemon=True).start()
        ws.wait_for(lambda f: f["type"] == "push_ready")
    ws.browser_send({"type": "visibility", "visible": True})
    assert _wait_until(lambda: ws in ns["_push_client_visible"])
    return ns, ws


def _logged(caplog, needle):
    return any(needle in r.getMessage() for r in caplog.records)


# ── socket half: server.py's writer ──────────────────────────────────────────

def test_push_with_no_turn_is_delivered_at_once(tmp_path):
    ns, ws = _visible_socket(tmp_path)
    assert ns["push_proactive_message"]("Report ready. [CANVAS:report]", "main") == 1
    ws.wait_for(lambda f: f.get("type") == "proactive_message")
    assert _pushes(ws) == ["Report ready. [CANVAS:report]"]


def test_push_during_turn_is_held_then_delivered_in_order_after_text_done(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=LOG)
    ns, ws = _visible_socket(tmp_path)
    tok = pth.open_turn(None)
    # Still counted as seen: the tab is open and will get it, so the gateway
    # does not relay it to the owner by text.
    assert ns["push_proactive_message"]("first [CANVAS:a]", "main") == 1
    assert ns["push_proactive_message"]("second", "main") == 1
    assert _wait_until(lambda: _logged(caplog, "proactive_push queued_during_turn n=2"))
    assert _pushes(ws) == [], "a push reached the browser while the turn was open"
    assert pth.close_turn(tok, "text_done")
    ws.wait_for(lambda f: len(_pushes(ws)) >= 2)
    assert _pushes(ws) == ["first [CANVAS:a]", "second"]
    assert _wait_until(lambda: _logged(caplog, "proactive_push flushed reason=turn_closed n=2"))


def test_push_after_turn_closed_follows_the_held_ones(tmp_path):
    ns, ws = _visible_socket(tmp_path)
    tok = pth.open_turn(None)
    ns["push_proactive_message"]("held", "main")
    pth.close_turn(tok)
    ns["push_proactive_message"]("after", "main")
    ws.wait_for(lambda f: len(_pushes(ws)) >= 2)
    assert _pushes(ws) == ["held", "after"]


def test_max_hold_releases_a_push_while_the_turn_stays_open(tmp_path, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger=LOG)
    monkeypatch.setattr(pth, "MAX_HOLD_S", 0.3)
    ns, ws = _visible_socket(tmp_path)
    pth.open_turn(None)   # never closed
    ns["push_proactive_message"]("stuck turn", "main")
    ws.wait_for(lambda f: f.get("type") == "proactive_message", timeout=3.0)
    assert _pushes(ws) == ["stuck turn"]
    assert pth.open_turn_count() == 1, "the turn is still open; the push left on max-hold"
    assert _logged(caplog, "proactive_push flushed reason=max_hold n=1")


def test_overflow_releases_oldest_and_drops_nothing(tmp_path, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger=LOG)
    monkeypatch.setattr(pth, "MAX_HELD", 2)
    ns, ws = _visible_socket(tmp_path)
    tok = pth.open_turn(None)
    for t in ("a", "b", "c"):
        ns["push_proactive_message"](t, "main")
    ws.wait_for(lambda f: f.get("type") == "proactive_message")
    assert _pushes(ws) == ["a"]
    assert _logged(caplog, "proactive_push hold_overflow released_oldest")
    pth.close_turn(tok)
    ws.wait_for(lambda f: len(_pushes(ws)) >= 3)
    assert _pushes(ws) == ["a", "b", "c"]


def test_another_users_turn_holds_nothing(tmp_path):
    ns, ws = _visible_socket(tmp_path, user_id="user_owner123")
    pth.open_turn("user_operator9")
    ns["push_proactive_message"]("for the owner", "main")
    ws.wait_for(lambda f: f.get("type") == "proactive_message")
    assert _pushes(ws) == ["for the owner"]


def test_same_users_turn_holds_their_socket(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=LOG)
    ns, ws = _visible_socket(tmp_path, user_id="user_owner123")
    tok = pth.open_turn("user_owner123")
    ns["push_proactive_message"]("wait for me", "main")
    assert _wait_until(lambda: _logged(caplog, "queued_during_turn n=1"))
    assert _pushes(ws) == []
    pth.close_turn(tok)
    ws.wait_for(lambda f: f.get("type") == "proactive_message")


def test_socket_closing_while_holding_is_logged(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=LOG)
    ns, ws = _visible_socket(tmp_path)
    pth.open_turn(None)
    ns["push_proactive_message"]("never written", "main")
    assert _wait_until(lambda: _logged(caplog, "queued_during_turn n=1"))
    ws.browser_close()
    assert _wait_until(lambda: _logged(caplog, "proactive_push hold_lost_on_socket_close n=1"))


# ── unit: the gate itself ────────────────────────────────────────────────────

def _frame(text):
    return json.dumps({"type": "proactive_message", "text": text, "id": text})


def test_non_push_frames_pass_while_pushes_are_held():
    h = pth.SocketHold(None, "t")
    pth.open_turn(None)
    assert h.offer(_frame("p1"), now=1.0) == []
    ka = json.dumps({"type": "keepalive"})
    assert h.offer(ka, now=1.1) == [ka]
    assert h.held == 1


def test_a_turn_whose_close_was_lost_expires(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger=LOG)
    monkeypatch.setattr(pth, "TURN_STALE_S", 5.0)
    pth.open_turn(None)
    t0 = pth._turns[next(iter(pth._turns))]["t"]
    assert pth.turn_open(None, now=t0 + 1)
    assert not pth.turn_open(None, now=t0 + 6)
    assert _logged(caplog, "proactive_push turn_expired")


def test_close_is_idempotent():
    tok = pth.open_turn(None)
    assert pth.close_turn(tok, "text_done") is True
    assert pth.close_turn(tok, "stream_closed") is False
    assert pth.close_turn(None, "x") is False


def test_clawdbot_bridge_writer_also_runs_the_hold():
    # The /ws/clawdbot writer needs a live gateway socket to run, so this one
    # is a source check: its single writer must route frames through the hold.
    src = (Path(__file__).resolve().parent.parent / "server.py").read_text()
    start = src.index("async def _writer():")
    body = src[start:src.index("async def _from_client():", start)]
    assert 'SocketHold(user_id, "ws/clawdbot")' in body
    assert "hold.offer(frame)" in body and "hold.lost_on_close()" in body


# ── turn half: the real /api/conversation route ──────────────────────────────

class _ScriptedGateway:
    def __init__(self, events, seen):
        self.events = events
        self.seen = seen

    def is_configured(self):
        return True

    def get(self, gateway_id=None):
        return None

    def stream_to_queue(self, event_queue, message, session_key, captured_actions=None, **kw):
        self.seen.append(pth.turn_open(None))   # is the turn open while the agent works?
        for e in self.events:
            event_queue.put(e)


@pytest.fixture(scope="module")
def app_client():
    with pytest.MonkeyPatch.context() as mp:
        for var in ("CLERK_PUBLISHABLE_KEY", "VITE_CLERK_PUBLISHABLE_KEY",
                    "CLERK_SECRET_KEY", "CANVAS_REQUIRE_AUTH"):
            mp.delenv(var, raising=False)
        from app import create_app
        app, _ = create_app(config_override={"TESTING": True})
        from routes.canvas import canvas_bp
        from routes.conversation import conversation_bp
        if "canvas" not in app.blueprints:
            app.register_blueprint(canvas_bp)
        if "conversation" not in app.blueprints:
            app.register_blueprint(conversation_bp)
        yield app.test_client()


@pytest.fixture
def quiet(monkeypatch):
    closes = []
    real_close = pth.close_turn

    def _spy(tok, reason="text_done"):
        ok = real_close(tok, reason)
        if ok:
            closes.append(reason)
        return ok

    monkeypatch.setattr(pth, "close_turn", _spy)
    monkeypatch.setattr(conv, "_tts_generate_b64", lambda text, **kw: "QUJD")
    monkeypatch.setattr(conv, "save_conversation_turn", lambda **kw: None)
    monkeypatch.setattr(conv, "log_conversation", lambda *a, **kw: None)
    monkeypatch.setattr(conv, "log_metrics", lambda m: None)
    monkeypatch.setattr(conv, "_start_stream_offline_relay", lambda **kw: None)
    return closes


def test_streamed_turn_is_open_while_running_and_closes_at_text_done(app_client, monkeypatch, quiet):
    seen = []
    monkeypatch.setattr(conv, "gateway_manager", _ScriptedGateway([
        {"type": "handshake", "ms": 3},
        {"type": "text_done", "response": "The quote is on your screen.", "actions": []},
    ], seen))
    resp = app_client.post("/api/conversation?stream=1",
                           json={"message": "send me the quote", "tts_provider": "groq"})
    types_ = [json.loads(l).get("type") for l in resp.get_data(as_text=True).splitlines() if l.strip()]
    resp.close()
    assert "text_done" in types_
    assert seen == [True], "the turn must be open while the gateway runs"
    assert quiet and quiet[0] == "text_done", quiet
    assert pth.open_turn_count() == 0


def test_streamed_turn_that_errors_still_closes(app_client, monkeypatch, quiet):
    seen = []
    monkeypatch.setattr(conv, "gateway_manager", _ScriptedGateway([
        {"type": "handshake", "ms": 3},
        {"type": "error", "error": "boom"},
    ], seen))
    resp = app_client.post("/api/conversation?stream=1",
                           json={"message": "what is on my calendar", "tts_provider": "groq"})
    types_ = [json.loads(l).get("type") for l in resp.get_data(as_text=True).splitlines() if l.strip()]
    resp.close()
    assert "error" in types_ and "text_done" not in types_
    assert seen == [True]
    assert quiet == ["stream_closed"], quiet
    assert pth.open_turn_count() == 0


def test_client_disconnect_mid_stream_closes_the_turn(app_client, monkeypatch, quiet):
    seen = []
    monkeypatch.setattr(conv, "gateway_manager", _ScriptedGateway([
        {"type": "handshake", "ms": 3},   # then nothing: the reply never comes
    ], seen))
    resp = app_client.post("/api/conversation?stream=1", buffered=False,
                           json={"message": "build me a page", "tts_provider": "groq"})
    first = next(iter(resp.response))
    assert first
    assert pth.open_turn_count() == 1
    resp.close()   # the browser went away
    assert quiet == ["stream_closed"], quiet
    assert pth.open_turn_count() == 0


def test_route_exception_closes_the_turn(app_client, monkeypatch, quiet):
    def _boom():
        assert pth.turn_open(None)
        raise RuntimeError("inner failure")

    monkeypatch.setattr(conv, "_conversation_inner", _boom)
    resp = app_client.post("/api/conversation", json={"message": "hello there"})
    assert resp.status_code == 500
    assert quiet == ["error"]
    assert pth.open_turn_count() == 0

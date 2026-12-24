"""
Offline subagent completions are recorded and relayed through the tenant's
own agent.

A voice-started background subagent that finishes after the owner left is
announced back to the parent session; the orphan continuation collects the
parent's reply and calls server.push_proactive_message(). With no browser
connected that function used to return early with NO receipt, so the result
vanished without a trace (0 .proactive-push.jsonl files fleet-wide; one tenant lost
4 completed jobs incl. a client deliverable, another 12).

Now:
  * push_proactive_message writes a delivered=0 receipt (with session + run
    id) and returns 0 when no browser is connected;
  * the gateway then hands the result to the tenant's own agent in a
    dedicated session, at most once per subagent runId, and never for a
    relay-originated turn.

server.py is a monolith that cannot be imported outside the container (it
creates /app/plugins at import), so the push functions are lifted out of its
source with ast and exercised directly — the code under test is server.py's
own, unmodified.
"""

import ast
import asyncio
import json
import logging
import os
import queue
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import pytest

import services.gateways.openclaw as gw
from services.gateways.openclaw import EventDispatcher, GatewayConnection

SERVER_PY = Path(__file__).resolve().parent.parent / "server.py"

_PUSH_NAMES = {
    "_push_clients_lock", "_push_clients", "_push_client_session",
    "_push_client_visible", "_push_client_user", "_push_receipt_lock",
    "_PUSH_RECEIPT_PATH", "_PUSH_VISIBLE_TTL_S",
    "_register_push_client", "_unregister_push_client", "_set_push_client_visible",
    "_push_client_state", "_PUSH_HEARD_TTL_S", "_PUSH_PLAYING_TTL_S",
    "_push_user_is_operator", "_push_client_seen",
    "_note_push_client_session", "push_proactive_message", "_write_push_receipt", "_push_tts_args",
}


def _load_push_module(receipt_path, tts_calls):
    """Exec server.py's proactive-push definitions in an isolated namespace."""
    tree = ast.parse(SERVER_PY.read_text())
    body = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in _PUSH_NAMES:
            body.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id in _PUSH_NAMES for t in targets):
                body.append(node)

    def fake_tts(text, voice=None, **_kw):
        tts_calls.append(text)
        return "QVVESU8="

    ns = {
        "json": json, "re": re, "time": time, "queue": queue, "uuid": uuid, "os": os,
        "threading": threading, "datetime": datetime, "Path": Path,
        "logger": logging.getLogger("test-proactive-push"),
        "_generate_tts_b64": fake_tts,
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(SERVER_PY), "exec"), ns)
    ns["_PUSH_RECEIPT_PATH"] = receipt_path
    return ns


def _receipts(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# (a) / (b) server.py push_proactive_message
# ---------------------------------------------------------------------------

class TestProactivePushReceipt:
    def test_no_browser_writes_delivered_zero_receipt(self, tmp_path):
        receipt = tmp_path / ".proactive-push.jsonl"
        tts = []
        ns = _load_push_module(receipt, tts)

        result = ns["push_proactive_message"](
            "Your site takeoff is done. [CANVAS:site-takeoff]",
            "main", run_id="run-abc")

        rows = _receipts(receipt)
        assert len(rows) == 1, "an undelivered push must leave a receipt"
        row = rows[0]
        assert row["delivered"] == 0
        assert row["clients"] == 0
        assert row["session_key"] == "main"
        assert row["run_id"] == "run-abc"
        assert row["text"].startswith("Your site takeoff is done.")
        assert result == 0
        assert tts == [], "no audio is generated for a push nobody can hear"

    def test_connected_browser_unchanged(self, tmp_path):
        receipt = tmp_path / ".proactive-push.jsonl"
        tts = []
        ns = _load_push_module(receipt, tts)
        ws = object()
        q = ns["_register_push_client"](ws, user_id="user_owner")
        ns["_set_push_client_visible"](ws, True)  # the tab is in front of the owner

        result = ns["push_proactive_message"]("Done. [CANVAS:report]", "main")

        frame = json.loads(q.get_nowait())
        assert frame["type"] == "proactive_message"
        assert frame["text"] == "Done. [CANVAS:report]"
        assert frame["audio"] == "QVVESU8="
        assert frame["sessionKey"] == "main"
        assert tts == ["Done."]
        rows = _receipts(receipt)
        assert len(rows) == 1
        assert rows[0]["delivered"] == 1 and rows[0]["clients"] == 1
        assert result == 1

    def test_connected_browser_on_other_session_counts_zero(self, tmp_path):
        receipt = tmp_path / ".proactive-push.jsonl"
        ns = _load_push_module(receipt, [])
        ws = object()
        q = ns["_register_push_client"](ws)
        ns["_note_push_client_session"](ws, "other-tab")

        assert ns["push_proactive_message"]("x", "main") == 0
        assert q.empty()
        assert _receipts(receipt)[0]["delivered"] == 0


# ---------------------------------------------------------------------------
# (c) gateway relay through the tenant's own agent
# ---------------------------------------------------------------------------

AGENT = "openvoiceui"
CANON_MAIN = "agent:openvoiceui:main"
RELAY_WIRE_KEY = "agent:openvoiceui:offline-relay"


class FakeWS:
    def __init__(self, on_send=None):
        self.sent = []
        self.on_send = on_send
        self.close_code = None

    async def send(self, raw):
        frame = json.loads(raw)
        self.sent.append(frame)
        if self.on_send is not None:
            asyncio.ensure_future(self.on_send(frame))


def _conn():
    conn = GatewayConnection()
    conn._dispatcher = EventDispatcher()

    async def reply(frame):
        # Answer only the continuation nudge (chat-*), like the gateway would.
        if frame.get("method") != "chat.send" or not frame["id"].startswith("chat-"):
            return
        cid = frame["id"][len("chat-"):]
        d = conn._dispatcher
        await d._route({"type": "res", "id": frame["id"], "ok": True,
                        "payload": {"runId": "cont-run", "status": "started"}})
        await d._route({"type": "event", "event": "agent", "payload": {
            "runId": "cont-run", "sessionKey": CANON_MAIN, "stream": "assistant",
            "data": {"text": "Your takeoff is ready. [CANVAS:site-takeoff]"}}})
        await d._route({"type": "event", "event": "chat", "payload": {
            "runId": "cont-run", "sessionKey": CANON_MAIN, "state": "final"}})

    conn._ws = FakeWS(reply)
    conn._connected = True
    conn._default_agent_id = AGENT
    return conn


def _relays(conn):
    return [f for f in conn._ws.sent
            if f.get("method") == "chat.send" and f["id"].startswith("relay-")]


_REAL_SLEEP = asyncio.sleep


@pytest.fixture
def fast_sleep(monkeypatch):
    async def _instant(_s, *a, **k):
        await _REAL_SLEEP(0)
    monkeypatch.setattr(gw.asyncio, "sleep", _instant)


@pytest.fixture
def handler(monkeypatch):
    calls = []
    state = {"delivered": 0}

    def _h(text, session_key, run_id=None):
        calls.append((text, session_key, run_id))
        return state["delivered"]

    monkeypatch.setattr(gw, "_PROACTIVE_HANDLER", _h)
    return calls, state


async def _settle(conn, n_calls, calls, timeout=3.0):
    """Wait for the push thread (and any relay it schedules) to finish."""
    deadline = time.time() + timeout
    while time.time() < deadline and len(calls) < n_calls:
        await _REAL_SLEEP(0.01)
    for _ in range(20):
        await _REAL_SLEEP(0.01)


class TestOfflineRelay:
    def test_offline_completion_relayed_once_per_run_id(self, fast_sleep, handler):
        calls, state = handler
        conn = _conn()

        async def go():
            await conn._run_orphan_continuation("main", ("sub-run-1",))
            await _settle(conn, 1, calls)
            await conn._run_orphan_continuation("main", ("sub-run-1",))
            await _settle(conn, 2, calls)

        asyncio.run(asyncio.wait_for(go(), timeout=15))

        assert [c[2] for c in calls] == ["sub-run-1", "sub-run-1"]
        relays = _relays(conn)
        assert len(relays) == 1, "a run id is relayed at most once"
        params = relays[0]["params"]
        assert params["sessionKey"] == RELAY_WIRE_KEY
        assert gw._OFFLINE_RELAY_MARKER in params["message"]
        assert "The owner is offline." in params["message"]
        assert "Your takeoff is ready. [CANVAS:site-takeoff]" in params["message"]

    def test_new_run_id_relays_again(self, fast_sleep, handler):
        calls, _ = handler
        conn = _conn()

        async def go():
            await conn._run_orphan_continuation("main", ("sub-run-1",))
            await _settle(conn, 1, calls)
            await conn._run_orphan_continuation("main", ("sub-run-2",))
            await _settle(conn, 2, calls)

        asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert len(_relays(conn)) == 2

    def test_browser_received_it_no_relay(self, fast_sleep, handler):
        calls, state = handler
        state["delivered"] = 1
        conn = _conn()

        async def go():
            await conn._run_orphan_continuation("main", ("sub-run-1",))
            await _settle(conn, 1, calls)

        asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert len(calls) == 1
        assert _relays(conn) == []

    def test_relay_session_turn_never_continues_or_relays(self, fast_sleep, handler):
        calls, _ = handler
        conn = _conn()

        async def go():
            await conn._run_orphan_continuation(gw._OFFLINE_RELAY_SESSION, ("sub-run-9",))
            await _settle(conn, 1, calls, timeout=0.3)

        asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert conn._ws.sent == [], "a relay turn must not be nudged or relayed"
        assert calls == []

    def test_marked_text_is_never_relayed(self):
        conn = _conn()
        text = gw._OFFLINE_RELAY_MSG.format(summary="anything")
        sent = asyncio.run(conn._relay_offline_completion(text, "main", ("r1",)))
        assert sent is False
        assert _relays(conn) == []

    def test_dispatcher_passes_subagent_run_ids_to_hook(self, fast_sleep):
        d = EventDispatcher()
        seen = []
        d.set_orphan_hook(lambda parent, run_ids=(): seen.append((parent, run_ids)))

        async def go():
            for rid in ("sub-b", "sub-a"):
                d._note_orphan_subagent_end({
                    "runId": rid, "stream": "lifecycle", "data": {"phase": "end"},
                    "sessionKey": "agent:openvoiceui:subagent:x",
                    "spawnedBy": CANON_MAIN})
            for _ in range(20):
                await _REAL_SLEEP(0.01)

        asyncio.run(go())
        assert seen == [("main", ("sub-a", "sub-b"))]


class _FakeClock:
    """gw.time stand-in: real module, but time() can be pushed forward."""
    def __init__(self):
        self.offset = 0.0

    def time(self):
        return time.time() + self.offset

    def __getattr__(self, name):
        return getattr(time, name)


class TestSlowParentTurn:
    def test_parent_reply_after_300s_is_still_relayed(self, fast_sleep, handler, monkeypatch):
        # A parent turn after a timed-out child has been measured at 303 s.
        # With a 180 s collect deadline the continuation gave up with no text
        # and returned before any receipt or relay: the completion was lost.
        clock = _FakeClock()
        monkeypatch.setattr(gw, "time", clock)
        calls, state = handler
        conn = _conn()

        async def slow_reply(frame):
            if frame.get("method") != "chat.send" or not frame["id"].startswith("chat-"):
                return
            d = conn._dispatcher
            clock.offset += 303          # the parent's turn takes 303 s
            await d._route({"type": "res", "id": frame["id"], "ok": True,
                            "payload": {"runId": "cont-run", "status": "started"}})
            await d._route({"type": "event", "event": "agent", "payload": {
                "runId": "cont-run", "sessionKey": CANON_MAIN, "stream": "assistant",
                "data": {"text": "The takeoff is done."}}})
            await d._route({"type": "event", "event": "chat", "payload": {
                "runId": "cont-run", "sessionKey": CANON_MAIN, "state": "final"}})

        conn._ws.on_send = slow_reply

        async def go():
            await conn._run_orphan_continuation("main", ("sub-run-slow",))
            await _settle(conn, 1, calls)

        asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert gw._ORPHAN_COLLECT_S >= 600
        assert [c[2] for c in calls] == ["sub-run-slow"], "the slow reply was pushed"
        assert len(_relays(conn)) == 1, "and relayed when nobody received it"


# ---------------------------------------------------------------------------
# OpenClaw's own announce run lands in the parent session (2026-11-22)
# ---------------------------------------------------------------------------
#
# Measured on two tenants (2026-11-16, 2026-11-17): a voice turn spawned a
# sub-agent, yielded, and its HTTP stream hit the 300 s hard timeout. The
# child finished minutes later; ~7 s after its end OpenClaw ran its OWN
# completion turn in the parent session (runId `announce:v1:<child>:<run>`)
# whose final text was the user-facing result. The orphan nudge was sent
# while that run was busy, queue mode `collect` held it until the owner's
# next turn (7.5 / 38 min later), the announce text matched no subscription
# and was dropped, and the continuation left without a receipt or relay.

CHILD_SK = "agent:openvoiceui:subagent:d344e5a1"
ANNOUNCE_RUN = f"announce:v1:{CHILD_SK}:sub-run-1"
ANNOUNCE_TEXT = "The takeoff's done and verified. [CANVAS:mari-grace-takeoff]"


async def _child_end(d, run_id="sub-run-1"):
    await d._route({"type": "event", "event": "agent", "payload": {
        "runId": run_id, "sessionKey": CHILD_SK, "spawnedBy": CANON_MAIN,
        "stream": "lifecycle", "data": {"phase": "end"}}})


async def _announce_run(d, text=ANNOUNCE_TEXT):
    for payload in (
        {"stream": "lifecycle", "data": {"phase": "start"}},
        {"stream": "tool", "data": {"phase": "start", "name": "exec"}},
        {"stream": "assistant", "data": {"text": text[:10]}},
        {"stream": "assistant", "data": {"text": text}},
        {"stream": "lifecycle", "data": {"phase": "end"}},
    ):
        payload.update(runId=ANNOUNCE_RUN, sessionKey=CANON_MAIN)
        await d._route({"type": "event", "event": "agent", "payload": payload})
    await d._route({"type": "event", "event": "chat", "payload": {
        "runId": ANNOUNCE_RUN, "sessionKey": CANON_MAIN, "state": "final"}})


def _queued_nudge_conn(clock):
    """A gateway whose session is busy with the announce run: the nudge is
    ACKed but never runs inside the collect window (it waits for the owner's
    next turn). Every nudge sent pushes the fake clock past the window."""
    conn = _conn()
    nudges = []

    async def never_runs(frame):
        if frame.get("method") != "chat.send" or not frame["id"].startswith("chat-"):
            return
        nudges.append(frame)
        await conn._dispatcher._route({"type": "res", "id": frame["id"], "ok": True,
                                       "payload": {"runId": frame["id"][5:],
                                                   "status": "started"}})
        clock.offset += gw._ORPHAN_COLLECT_S + 1

    conn._ws.on_send = never_runs
    conn._dispatcher.set_orphan_hook(
        lambda parent, run_ids=(): asyncio.ensure_future(
            conn._run_orphan_continuation(parent, run_ids)))
    return conn, nudges


class TestOpenClawAnnounceRun:
    def test_announce_text_is_delivered_and_relayed_without_a_nudge(
            self, fast_sleep, handler, monkeypatch):
        clock = _FakeClock()
        monkeypatch.setattr(gw, "time", clock)
        calls, _ = handler
        conn, nudges = _queued_nudge_conn(clock)
        d = conn._dispatcher

        async def go():
            await _child_end(d)          # orphan noted, debounce pending
            await _announce_run(d)       # OpenClaw's own completion turn
            await _settle(conn, 1, calls)

        asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert [c[0] for c in calls] == [ANNOUNCE_TEXT], \
            "the announce reply must be pushed (and so leave a receipt)"
        assert calls[0][2] == "sub-run-1", "receipt carries the child run id"
        relays = _relays(conn)
        assert len(relays) == 1 and ANNOUNCE_TEXT in relays[0]["params"]["message"]
        assert nudges == [], "no nudge is queued behind the announce run"
        assert d._orphan_capture == {}, "the capture is dropped after use"

    def test_announce_starting_after_the_hook_is_still_captured(
            self, fast_sleep, handler):
        calls, _ = handler
        clock = _FakeClock()
        conn, nudges = _queued_nudge_conn(clock)
        d = conn._dispatcher

        async def go():
            await _child_end(d)
            for _ in range(10):          # hook fires, continuation is waiting
                await _REAL_SLEEP(0.01)
            await _announce_run(d)
            await _settle(conn, 1, calls)

        asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert [c[0] for c in calls] == [ANNOUNCE_TEXT]
        assert nudges == []

    def test_no_announce_run_falls_back_to_the_nudge(self, fast_sleep, handler, monkeypatch):
        class _RunningClock(_FakeClock):
            def time(self):
                self.offset += 1.0       # every look at the clock costs 1 s
                return time.time() + self.offset
        monkeypatch.setattr(gw, "time", _RunningClock())
        calls, _ = handler
        conn = _conn()                   # nudge answered normally
        d = conn._dispatcher
        d.set_orphan_hook(lambda parent, run_ids=(): asyncio.ensure_future(
            conn._run_orphan_continuation(parent, run_ids)))

        async def go():
            await _child_end(d)
            await _settle(conn, 1, calls)

        asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert [c[0] for c in calls] == ["Your takeoff is ready. [CANVAS:site-takeoff]"]
        assert len(_relays(conn)) == 1

    def test_announce_no_reply_then_nudge_no_reply_pushes_nothing(
            self, fast_sleep, handler):
        calls, _ = handler
        conn = _conn()

        async def no_reply(frame):
            if frame.get("method") != "chat.send" or not frame["id"].startswith("chat-"):
                return
            d = conn._dispatcher
            await d._route({"type": "res", "id": frame["id"], "ok": True,
                            "payload": {"runId": "cont-run", "status": "started"}})
            await d._route({"type": "event", "event": "agent", "payload": {
                "runId": "cont-run", "sessionKey": CANON_MAIN, "stream": "assistant",
                "data": {"text": "NO_REPLY"}}})
            await d._route({"type": "event", "event": "chat", "payload": {
                "runId": "cont-run", "sessionKey": CANON_MAIN, "state": "final"}})

        conn._ws.on_send = no_reply
        d = conn._dispatcher
        d.set_orphan_hook(lambda parent, run_ids=(): asyncio.ensure_future(
            conn._run_orphan_continuation(parent, run_ids)))

        async def go():
            await _child_end(d)
            await _announce_run(d, text="NO_REPLY")
            await _settle(conn, 1, calls, timeout=0.5)

        asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert calls == [], "a silent completion is not invented"
        assert _relays(conn) == []

    def test_live_stream_still_owns_the_announce(self, fast_sleep, handler):
        # A browser turn open on the parent session: the dispatcher routes the
        # announce to it and no orphan capture exists, so nothing is pushed.
        calls, _ = handler
        conn = _conn()
        d = conn._dispatcher
        sub = d.subscribe("live-chat", "main")
        sub.state = gw.Subscription.ACTIVE

        async def go():
            await _child_end(d)          # routed to the live sub, not orphaned
            await _announce_run(d)
            await _settle(conn, 1, calls, timeout=0.3)

        asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert calls == []
        assert d._orphan_capture == {}
        assert not sub.event_queue.empty()

    def test_owner_turn_opened_during_the_announce_owns_it(self, fast_sleep, handler):
        calls, _ = handler
        clock = _FakeClock()
        conn, nudges = _queued_nudge_conn(clock)
        d = conn._dispatcher

        async def go():
            await _child_end(d)
            for _ in range(10):          # hook fired, continuation waiting
                await _REAL_SLEEP(0.01)
            sub = d.subscribe("owner-turn", "main")   # owner speaks again
            sub.state = gw.Subscription.ACTIVE
            await _announce_run(d)
            await _settle(conn, 1, calls, timeout=0.3)
            return sub

        sub = asyncio.run(asyncio.wait_for(go(), timeout=15))
        assert calls == [], "the live stream got it; no second (push) delivery"
        assert not sub.event_queue.empty()
        assert nudges == []

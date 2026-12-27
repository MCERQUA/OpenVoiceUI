"""
The proactive-push channel has a socket the app always opens: /ws/push.

Measured 2026-11-14: across all 14 tenants with a .proactive-push.jsonl receipt
file (84 pushes since 2026-10-19), not one push reached a browser (delivered=0
on every row), and no tenant logged a single /ws/clawdbot request. The push rode
only on /ws/clawdbot, which src/app.js opens only from ModeManager.switchMode().
The default transport is already 'supertonic', so init never called
switchMode() and the socket never opened. Background-job results showed up only
at the next voice turn.

Now:
  * server.py serves /ws/push: push-only, no gateway bridge, gated by app.py's
    require_auth (it is NOT a public path) and by a Clerk user in the handler;
  * a push reaching a VISIBLE tab returns 1; a push reaching only hidden tabs
    is still delivered to them but returns 0, so the gateway still relays it
    through the tenant's own agent (a tab left open does not swallow it);
  * each frame carries an id so a tab with two sockets plays it once;
  * the socket sends keepalives while idle and unregisters when it closes.

server.py cannot be imported outside the container, so the push functions are
lifted out of its source with ast (same approach as
test_offline_completion_relay.py) — the code under test is server.py's own.
"""

import ast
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

ROOT = Path(__file__).resolve().parent.parent
SERVER_PY = ROOT / "server.py"
APP_PY = ROOT / "app.py"

_NAMES = {
    "_push_clients_lock", "_push_clients", "_push_client_session",
    "_push_client_visible", "_push_client_user", "_push_receipt_lock",
    "_PUSH_RECEIPT_PATH", "_PUSH_KEEPALIVE_S", "_PUSH_VISIBLE_TTL_S",
    "_push_user_is_operator", "_push_client_seen", "_handle_push_client_frame",
    "_register_push_client", "_unregister_push_client", "_push_queue_for",
    "_note_push_client_session", "_set_push_client_visible",
    "_serve_push_socket", "push_proactive_message", "_write_push_receipt",
    "_push_tts_args", "_push_client_state", "_PUSH_HEARD_TTL_S", "_PUSH_PLAYING_TTL_S",
}


def _load(receipt_path):
    tree = ast.parse(SERVER_PY.read_text())
    body = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in _NAMES:
            body.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id in _NAMES for t in targets):
                body.append(node)
    found = {n.name for n in body if isinstance(n, ast.FunctionDef)}
    missing = {"_serve_push_socket", "_set_push_client_visible"} - found
    assert not missing, f"server.py has no {sorted(missing)} — no always-open push socket"
    ns = {
        "json": json, "re": re, "time": time, "queue": queue, "uuid": uuid, "os": os,
        "threading": threading, "datetime": datetime, "Path": Path,
        "logger": logging.getLogger("test-push-socket"),
        "_generate_tts_b64": lambda text, voice=None, **kw: "QVVESU8=",
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(SERVER_PY), "exec"), ns)
    ns["_PUSH_RECEIPT_PATH"] = receipt_path
    return ns


class FakeBrowserSocket:
    """Stands in for flask_sock's ws: receive() blocks until the browser sends."""

    def __init__(self):
        self._in = queue.Queue()
        self.sent = []
        self.closed = threading.Event()
        self._sent_cv = threading.Condition()

    # server side
    def receive(self):
        msg = self._in.get()
        if msg is None:
            raise ConnectionError("closed")
        return msg

    def send(self, data):
        if self.closed.is_set():
            raise ConnectionError("closed")
        with self._sent_cv:
            self.sent.append(json.loads(data))
            self._sent_cv.notify_all()

    def close(self):
        self.closed.set()

    # browser side
    def browser_send(self, obj):
        self._in.put(json.dumps(obj))

    def browser_close(self):
        self._in.put(None)

    def wait_for(self, pred, timeout=3.0):
        deadline = time.time() + timeout
        with self._sent_cv:
            while True:
                hit = [f for f in self.sent if pred(f)]
                if hit:
                    return hit
                left = deadline - time.time()
                if left <= 0:
                    raise AssertionError(f"no matching frame; sent={self.sent}")
                self._sent_cv.wait(left)


def _serve(ns, ws, keepalive_s=5.0):
    t = threading.Thread(target=ns["_serve_push_socket"], args=(ws,),
                         kwargs={"keepalive_s": keepalive_s}, daemon=True)
    t.start()
    ws.wait_for(lambda f: f["type"] == "push_ready")
    return t


def _wait_until(pred, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return False


def _receipts(path):
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def test_push_route_exists_and_is_not_a_public_path():
    src = SERVER_PY.read_text()
    m = re.search(r'@sock\.route\("/ws/push"\)\s*\ndef (\w+)\(ws\):(.*?)\n\n\n', src, re.S)
    assert m, "server.py must serve the /ws/push socket"
    handler = m.group(2)
    assert re.search(r"_serve_push_socket\(ws\b", handler)
    assert "clerk_user_id" in handler, "the push socket must require an owner session"
    # /ws/clawdbot self-authenticates and is listed as public; /ws/push relies on
    # require_auth, so it must NOT be in the public list.
    public = re.search(r"(?<![A-Z_])_PUBLIC_EXACT = \{(.*?)\n\s*\}", APP_PY.read_text(), re.S)
    assert public, "app.py has no _PUBLIC_EXACT"
    assert "'/ws/clawdbot'" in public.group(1), "regex no longer finds the public list"
    assert "'/ws/push'" not in public.group(1)


def test_visible_tab_gets_the_push_and_counts_as_delivered(tmp_path):
    receipt = tmp_path / ".proactive-push.jsonl"
    ns = _load(receipt)
    ws = FakeBrowserSocket()
    t = _serve(ns, ws)

    ws.browser_send({"type": "visibility", "visible": True})
    assert _wait_until(lambda: ns["_push_client_visible"].get(ws) is not None)

    assert ns["push_proactive_message"]("Takeoff done. [CANVAS:takeoff]", "main") == 1
    frame = ws.wait_for(lambda f: f["type"] == "proactive_message")[0]
    assert frame["text"] == "Takeoff done. [CANVAS:takeoff]"
    assert frame["audio"] == "QVVESU8="
    assert re.fullmatch(r"[0-9a-f]{32}", frame["id"])
    row = _receipts(receipt)[-1]
    assert row["delivered"] == 1 and row["clients"] == 1 and row["visible"] == 1

    ws.browser_close()
    t.join(3)
    assert not t.is_alive()


def test_hidden_tab_still_gets_it_but_the_gateway_still_relays(tmp_path):
    receipt = tmp_path / ".proactive-push.jsonl"
    ns = _load(receipt)
    ws = FakeBrowserSocket()
    t = _serve(ns, ws)  # never reports visibility -> treated as hidden

    assert ns["push_proactive_message"]("Report ready.", "main") == 0, \
        "a background tab must not count as the owner having seen it"
    ws.wait_for(lambda f: f["type"] == "proactive_message")
    row = _receipts(receipt)[-1]
    assert row["delivered"] == 1 and row["visible"] == 0

    ws.browser_send({"type": "visibility", "visible": True})
    assert _wait_until(lambda: ns["_push_client_visible"].get(ws) is not None)
    assert ns["push_proactive_message"]("Second.", "main") == 1

    ws.browser_send({"type": "visibility", "visible": False})
    assert _wait_until(lambda: ws not in ns["_push_client_visible"])
    assert ns["push_proactive_message"]("Third.", "main") == 0

    ws.browser_close()
    t.join(3)


def test_idle_socket_sends_keepalives(tmp_path):
    ns = _load(tmp_path / "r.jsonl")
    ws = FakeBrowserSocket()
    t = _serve(ns, ws, keepalive_s=0.05)
    assert len(ws.wait_for(lambda f: f["type"] == "keepalive")) >= 1
    ws.browser_close()
    t.join(3)
    assert not t.is_alive()


def test_closed_socket_unregisters_and_push_reports_nobody(tmp_path):
    receipt = tmp_path / ".proactive-push.jsonl"
    ns = _load(receipt)
    ws = FakeBrowserSocket()
    t = _serve(ns, ws)
    assert ws in ns["_push_clients"]

    ws.browser_close()
    t.join(3)
    assert not t.is_alive(), "writer must exit when the browser goes away"
    assert ws not in ns["_push_clients"]
    assert ws not in ns["_push_client_visible"]
    assert ws.closed.is_set()

    assert ns["push_proactive_message"]("Nobody home.", "main") == 0
    assert _receipts(receipt)[-1]["clients"] == 0


def test_each_push_has_its_own_id(tmp_path):
    ns = _load(tmp_path / "r.jsonl")
    ws = object()
    q = ns["_register_push_client"](ws)
    ns["_set_push_client_visible"](ws, True)
    assert ns["push_proactive_message"]("a", "main") == 1
    assert ns["push_proactive_message"]("b", "main") == 1
    ids = {json.loads(q.get_nowait())["id"], json.loads(q.get_nowait())["id"]}
    assert len(ids) == 2


# ---------------------------------------------------------------------------
# Review fixes (PR #585)
# ---------------------------------------------------------------------------
# 1. "seen" is owner-only. The platform operator's Clerk id is on every tenant's
#    ALLOWED_USER_IDS, so his open tab used to count as the owner having seen a
#    client's result and the owner relay never fired. His tab still RECEIVES it.
# 2. A visibility report goes stale. The browser re-reports about every 20 s; a
#    report older than _PUSH_VISIBLE_TTL_S (a sleeping laptop whose TCP socket is
#    still "open") does not count, and a socket that never reported (/ws/clawdbot)
#    is not visible.

OPERATOR = "user_operator_test"
OWNER = "user_owner_test"


class _Clock:
    """A stand-in for the time module whose monotonic() the test moves."""

    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def time(self):
        return time.time()

    def sleep(self, s):
        time.sleep(s)


def _with_operator(monkeypatch):
    import services.auth as auth
    monkeypatch.setattr(auth, "_PLATFORM_ADMIN_USER_IDS", {OPERATOR})


def test_operator_tab_receives_the_push_but_does_not_count_as_seen(tmp_path, monkeypatch):
    _with_operator(monkeypatch)
    receipt = tmp_path / ".proactive-push.jsonl"
    ns = _load(receipt)
    ws = FakeBrowserSocket()
    t = threading.Thread(target=ns["_serve_push_socket"], args=(ws,),
                         kwargs={"keepalive_s": 5.0, "user_id": OPERATOR}, daemon=True)
    t.start()
    ws.wait_for(lambda f: f["type"] == "push_ready")
    ws.browser_send({"type": "visibility", "visible": True})
    assert _wait_until(lambda: ns["_push_client_visible"].get(ws) is not None)

    assert ns["push_proactive_message"]("Client report ready.", "main") == 0, \
        "the operator's visible tab must not swallow the owner relay"
    ws.wait_for(lambda f: f["type"] == "proactive_message")  # he still gets it
    row = _receipts(receipt)[-1]
    assert row["delivered"] == 1 and row["visible"] == 0

    ws.browser_close()
    t.join(3)


def test_owner_tab_counts_alongside_an_operator_tab(tmp_path, monkeypatch):
    _with_operator(monkeypatch)
    ns = _load(tmp_path / "r.jsonl")
    op, owner = object(), object()
    q_op = ns["_register_push_client"](op, user_id=OPERATOR)
    q_owner = ns["_register_push_client"](owner, user_id=OWNER)
    ns["_set_push_client_visible"](op, True)
    ns["_set_push_client_visible"](owner, True)
    assert ns["push_proactive_message"]("x", "main") == 1
    assert not q_op.empty() and not q_owner.empty()


def test_operator_is_the_platform_admin_set_not_tenant_admins(monkeypatch):
    # ADMIN_USER_IDS holds the tenant OWNER as well (jambot-create-user.sh), so it
    # must not be the "not seen" set or the owner's own tab would never count.
    import services.auth as auth
    monkeypatch.setattr(auth, "_PLATFORM_ADMIN_USER_IDS", {OPERATOR})
    monkeypatch.setattr(auth, "_ADMIN_USER_IDS", {OPERATOR, OWNER})
    ns = _load(Path("/nonexistent"))
    assert ns["_push_user_is_operator"](OPERATOR) is True
    assert ns["_push_user_is_operator"](OWNER) is False
    assert ns["_push_user_is_operator"](None) is False


def test_both_socket_routes_record_the_user(tmp_path):
    src = SERVER_PY.read_text()
    push = re.search(r'@sock\.route\("/ws/push"\)\s*\ndef \w+\(ws\):(.*?)\n\n\n', src, re.S).group(1)
    assert re.search(r"_serve_push_socket\(ws,\s*user_id=user_id\)", push)
    claw = re.search(r'@sock\.route\("/ws/clawdbot"\)\s*\ndef \w+\(ws\):(.*?)\n@sock\.route', src, re.S).group(1)
    assert re.search(r"_register_push_client\(ws,\s*user_id=user_id\)", claw)


def test_a_stale_visible_report_stops_counting(tmp_path):
    ns = _load(tmp_path / "r.jsonl")
    clock = _Clock()
    ns["time"] = clock
    ws = object()
    ns["_register_push_client"](ws, user_id=OWNER)
    ns["_set_push_client_visible"](ws, True)
    assert ns["push_proactive_message"]("fresh", "main") == 1
    clock.t += ns["_PUSH_VISIBLE_TTL_S"] - 1
    assert ns["push_proactive_message"]("still fresh", "main") == 1
    clock.t += 2  # past the TTL with no new report: the laptop went to sleep
    assert ns["push_proactive_message"]("stale", "main") == 0
    ns["_set_push_client_visible"](ws, True)  # it woke and re-reported
    assert ns["push_proactive_message"]("back", "main") == 1


def test_a_socket_that_never_reports_is_not_visible(tmp_path):
    # /ws/clawdbot used to default to visible forever (visible.get(ws, True)).
    ns = _load(tmp_path / "r.jsonl")
    ws = object()
    q = ns["_register_push_client"](ws)  # exactly how /ws/clawdbot used to register
    assert ns["push_proactive_message"]("x", "main") == 0
    assert not q.empty(), "it still receives the frame"


def test_clawdbot_socket_takes_visibility_reports():
    src = SERVER_PY.read_text()
    claw = re.search(r'@sock\.route\("/ws/clawdbot"\)\s*\ndef \w+\(ws\):(.*?)\n@sock\.route', src, re.S).group(1)
    reader = re.search(r"async def _from_client\(\):(.*?)async def _from_gateway", claw, re.S).group(1)
    assert "_handle_push_client_frame(ws, msg)" in reader
    ns = _load(Path("/nonexistent"))
    ws = object()
    ns["_register_push_client"](ws)
    assert ns["_handle_push_client_frame"](ws, json.dumps({"type": "visibility", "visible": True}))
    assert ns["_push_client_visible"].get(ws) is not None
    assert not ns["_handle_push_client_frame"](ws, json.dumps({"type": "chat.send"}))
    assert not ns["_handle_push_client_frame"](ws, "not json")


# Review follow-up: a sub-host operator (SUBHOST_CLERK_IDS in jambot-create-user.sh)
# is on every tenant's ALLOWED_USER_IDS and in PLATFORM_ADMIN_USER_IDS on none, so
# her visible tab counted as the owner having seen a client's result and the
# offline relay was skipped. PUSH_NON_OWNER_USER_IDS names such ids; it grants
# nothing (not PLATFORM_ADMIN_USER_IDS, which grants vault platform-setup).
SUBHOST = "user_subhost_test"


def test_subhost_tab_does_not_count_as_seen(tmp_path, monkeypatch):
    import services.auth as auth
    monkeypatch.setattr(auth, "_PLATFORM_ADMIN_USER_IDS", {OPERATOR})
    monkeypatch.setenv("PUSH_NON_OWNER_USER_IDS", f" {SUBHOST} ,user_other")
    receipt = tmp_path / ".proactive-push.jsonl"
    ns = _load(receipt)
    sub = object()
    q = ns["_register_push_client"](sub, user_id=SUBHOST)
    ns["_set_push_client_visible"](sub, True)
    assert ns["push_proactive_message"]("Client job done.", "main") == 0, \
        "the sub-host's visible tab must not swallow the owner relay"
    assert not q.empty(), "she still receives the push"
    row = _receipts(receipt)[-1]
    assert row["delivered"] == 1 and row["visible"] == 0

    owner = object()
    ns["_register_push_client"](owner, user_id=OWNER)
    ns["_set_push_client_visible"](owner, True)
    assert ns["push_proactive_message"]("again", "main") == 1, "the owner's tab still counts"


def test_non_owner_list_grants_nothing_and_unset_changes_nothing(monkeypatch):
    import services.auth as auth
    monkeypatch.setattr(auth, "_PLATFORM_ADMIN_USER_IDS", {OPERATOR})
    monkeypatch.setenv("PUSH_NON_OWNER_USER_IDS", SUBHOST)
    assert auth.is_platform_admin(SUBHOST) is False
    ns = _load(Path("/nonexistent"))
    assert ns["_push_user_is_operator"](SUBHOST) is True
    assert ns["_push_user_is_operator"](OWNER) is False
    monkeypatch.delenv("PUSH_NON_OWNER_USER_IDS")
    assert ns["_push_user_is_operator"](SUBHOST) is False
    assert ns["_push_user_is_operator"](OPERATOR) is True


def _open_windows(ns, users):
    windows = []
    for user in users:
        ws = FakeBrowserSocket()
        threading.Thread(target=ns["_serve_push_socket"], args=(ws,),
                         kwargs={"keepalive_s": 5.0, "user_id": user}, daemon=True).start()
        ws.wait_for(lambda f: f["type"] == "push_ready")
        windows.append(ws)
    return windows


def _report(ns, ws, visible, playing=False):
    ns["_handle_push_client_frame"](ws, json.dumps({"type": "visibility", "visible": visible, "playing": playing}))


def _told(ns, windows, text):
    """What each window is told to do with a pushed text: "music", "quiet" or nothing."""
    ns["push_proactive_message"](text, "main")
    frames = [ws.wait_for(lambda f: f.get("text") == text)[0] for ws in windows]
    return ["music" if f.get("music") else "quiet" if f.get("quiet") else "" for f in frames]


def test_a_pushed_music_command_reaches_the_window_it_is_about(tmp_path, monkeypatch):
    """A plays out of view, B is in view: stop must reach A, next must not start a second song in B."""
    _with_operator(monkeypatch)
    ns = _load(tmp_path / "r.jsonl")
    windows = a, b, operator = _open_windows(ns, (None, None, OPERATOR))
    _report(ns, a, False, playing=True)
    _report(ns, b, True)
    _report(ns, operator, True, playing=True)
    assert _told(ns, windows, "Quiet now [MUSIC_STOP]") == ["quiet", "quiet", ""]
    assert _told(ns, windows, "Another [MUSIC_NEXT]") == ["music", "", ""]
    assert _told(ns, windows, "Here it is [MUSIC_PLAY:a.mp3]") == ["", "music", ""]
    assert _told(ns, windows, "[MUSIC_STOP] then [MUSIC_PLAY:b.mp3]") == ["", "music", ""]
    assert _told(ns, windows, "[MUSIC_PLAY:b.mp3] no, [MUSIC_STOP]") == ["quiet", "quiet", ""]
    assert _told(ns, windows, "No music in this one [CANVAS:report]") == ["", "", ""]
    _report(ns, a, False)                                   # nothing plays any more
    assert _told(ns, windows, "Next one [MUSIC_NEXT]") == ["", "music", ""]
    for ws in windows:
        ws.browser_close()


def test_with_nothing_in_view_the_window_used_last_gets_the_music(tmp_path, monkeypatch):
    """The newest open window may be a sleeping phone: it says nothing and would drop the push later."""
    _with_operator(monkeypatch)
    ns = _load(tmp_path / "r.jsonl")
    windows = desk, other, phone = _open_windows(ns, (None, None, None))
    _report(ns, other, True)
    _report(ns, other, False)
    _report(ns, desk, True)
    _report(ns, desk, False)
    _report(ns, other, False)                               # a hidden tab's report is not use
    assert _told(ns, windows, "Play it [MUSIC_PLAY:a.mp3]") == ["music", "", ""]
    ns["_push_client_state"][desk]["heard"] -= 1000         # the desk machine went to sleep
    assert _told(ns, windows, "And again [MUSIC_PLAY:a.mp3]") == ["", "music", ""]
    for ws in windows:
        ws.browser_close()


def _handed_over(ns, window):
    """The later "be quiet" frames this window has, once everything queued before now has arrived."""
    marker = f"marker {time.monotonic()}"
    ns["push_proactive_message"](marker, "main")
    window.wait_for(lambda f: f.get("text") == marker)
    return [f for f in window.sent if f.get("quiet") and f.get("text") == ""]


def test_the_playing_window_stops_only_once_the_new_one_plays(tmp_path, monkeypatch):
    """The chosen window may refuse to play or not find the song: the old one must go on until it plays."""
    _with_operator(monkeypatch)
    ns = _load(tmp_path / "r.jsonl")
    windows = a, b = _open_windows(ns, (None, None))
    _report(ns, a, False, playing=True)
    _report(ns, b, True)
    assert _told(ns, windows, "Here [MUSIC_PLAY:x.mp3]") == ["", "music"]
    _report(ns, b, True)                                     # it did not start there
    assert _handed_over(ns, a) == []
    _report(ns, b, True, playing=True)
    _report(ns, b, True, playing=True)                       # said once
    assert len(_handed_over(ns, a)) == 1 and _handed_over(ns, b) == []

    # a later command replaces what an earlier one was waiting for
    _report(ns, b, True)
    _told(ns, windows, "Again [MUSIC_PLAY:x.mp3]")
    _told(ns, windows, "No, quiet [MUSIC_STOP]")
    _report(ns, b, True, playing=True)
    assert len(_handed_over(ns, a)) == 1

    # the old window has stopped by itself meanwhile; or the answer comes hours later
    _report(ns, b, True)
    _told(ns, windows, "Once more [MUSIC_PLAY:x.mp3]")
    _report(ns, a, False)
    _report(ns, b, True, playing=True)
    assert len(_handed_over(ns, a)) == 1
    _report(ns, a, False, playing=True)
    _report(ns, b, True)
    _told(ns, windows, "Late [MUSIC_PLAY:x.mp3]")
    ns["_push_client_state"][b]["takes_over"] = (ns["_push_client_state"][b]["takes_over"][0], 0.0)
    _report(ns, b, True, playing=True)
    assert len(_handed_over(ns, a)) == 1
    for ws in windows:
        ws.browser_close()


def test_play_stays_in_the_window_that_is_in_view_and_playing(tmp_path, monkeypatch):
    _with_operator(monkeypatch)
    ns = _load(tmp_path / "r.jsonl")
    windows = desk, phone = _open_windows(ns, (None, None))  # the phone connected later
    _report(ns, desk, True, playing=True)
    _report(ns, phone, True)
    assert _told(ns, windows, "Play [MUSIC_PLAY:a.mp3]") == ["music", ""]
    for ws in windows:
        ws.browser_close()


def test_a_window_that_stopped_reporting_is_not_taken_for_playing(tmp_path, monkeypatch):
    """A phone that vanished (a tunnel, a flat battery) said "playing" last: "next" must not go to it."""
    _with_operator(monkeypatch)
    ns = _load(tmp_path / "r.jsonl")
    windows = desk, phone = _open_windows(ns, (None, None))
    _report(ns, desk, True)
    _report(ns, phone, False, playing=True)
    ns["_push_client_state"][phone]["heard"] -= 50
    assert _told(ns, windows, "Next [MUSIC_NEXT]") == ["music", ""]
    _report(ns, desk, False)
    _report(ns, phone, True, playing=True)                   # it was in view when it went
    ns["_push_client_state"][phone]["heard"] -= 50
    assert _told(ns, windows, "Again [MUSIC_NEXT]") == ["music", ""]
    for ws in windows:
        ws.browser_close()


def test_just_hidden_and_just_stopped_count_as_used(tmp_path, monkeypatch):
    _with_operator(monkeypatch)
    ns = _load(tmp_path / "r.jsonl")
    windows = one, two = _open_windows(ns, (None, None))
    _report(ns, one, True)
    _report(ns, two, True)
    _report(ns, two, False)
    _report(ns, one, False)                                  # hidden last: used last
    assert _told(ns, windows, "Play [MUSIC_PLAY:a.mp3]") == ["music", ""]
    _report(ns, two, False, playing=True)
    _report(ns, one, False, playing=True)
    _report(ns, one, False)
    _report(ns, two, False)                                  # stopped last: used last
    assert _told(ns, windows, "Play [MUSIC_PLAY:b.mp3]") == ["", "music"]
    for ws in windows:
        ws.browser_close()


def test_a_hidden_tab_that_reports_once_a_minute_still_counts(tmp_path, monkeypatch):
    _with_operator(monkeypatch)
    ns = _load(tmp_path / "r.jsonl")
    windows = slowed, fresh = _open_windows(ns, (None, None))
    _report(ns, fresh, True)
    _report(ns, fresh, False)
    _report(ns, slowed, True)
    _report(ns, slowed, False)                               # used last
    ns["_push_client_state"][slowed]["heard"] -= 100
    assert _told(ns, windows, "Play [MUSIC_PLAY:a.mp3]") == ["music", ""]
    for ws in windows:
        ws.browser_close()


def test_a_window_of_another_session_is_never_the_chosen_one(tmp_path, monkeypatch):
    _with_operator(monkeypatch)
    ns = _load(tmp_path / "r.jsonl")
    mine, other = _open_windows(ns, (None, None))
    ns["_note_push_client_session"](other, "other")
    _report(ns, mine, True)
    _report(ns, other, True)
    ns["push_proactive_message"]("Play [MUSIC_PLAY:a.mp3]", "main")
    assert mine.wait_for(lambda f: f.get("text") == "Play [MUSIC_PLAY:a.mp3]")[0].get("music") is True
    mine.browser_close()
    other.browser_close()


def test_what_a_window_said_is_forgotten_when_it_connects_or_closes(tmp_path):
    ns = _load(tmp_path / "r.jsonl")
    ws = FakeBrowserSocket()
    ns["_register_push_client"](ws)
    _report(ns, ws, True, playing=True)
    assert ns["_push_client_state"][ws]["playing"]
    ns["_register_push_client"](ws)
    assert ws not in ns["_push_client_state"]
    _report(ns, ws, True, playing=True)
    ns["_unregister_push_client"](ws)
    assert ws not in ns["_push_client_state"]

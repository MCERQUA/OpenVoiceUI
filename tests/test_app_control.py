"""
An agent acts in one open window of one user, outside a turn (server.py push_app_control).

What must hold: only that user's sockets, only ONE window, and "delivered" only when the browser itself said so.
server.py cannot be imported outside the container, so its own functions are lifted out with ast
(same approach as test_push_socket.py).
"""

import ast
import json
import logging
import os
import queue
import re
import threading
import time
from pathlib import Path

SERVER_PY = Path(__file__).resolve().parent.parent / "server.py"
NAMES = {
    "_push_clients_lock", "_push_clients", "_push_client_session", "_push_client_visible", "_push_client_user",
    "_PUSH_VISIBLE_TTL_S", "_push_ack_waiters", "push_app_control", "_handle_push_client_frame",
    "_register_push_client", "_unregister_push_client", "_set_push_client_visible",
    "_push_client_state", "_PUSH_PLAYING_TTL_S",
}
OWNER, OTHER = "user_owner", "user_other"


class Browser:
    """One window: answers every frame with `says`, or stays silent when it is None."""

    def __init__(self, s, user=OWNER, visible=True, says=None):
        self.s, self.says, self.frames = s, says, []
        self.q = s["_register_push_client"](self, user_id=user)
        s["_set_push_client_visible"](self, visible)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            frame = self.q.get()
            if frame is None:
                return
            self.frames.append(json.loads(frame))
            if self.says is not None:
                self.answer(self.frames[-1]["id"], self.says)

    def answer(self, push_id, what):
        self.s["_handle_push_client_frame"](self, json.dumps({**what, "type": "push_ack", "id": push_id}))


def server(tts=lambda text, **k: "AUDIO:" + text):
    body = []
    for node in ast.parse(SERVER_PY.read_text()).body:
        names = [node.name] if isinstance(node, ast.FunctionDef) else [
            t.id for t in (node.targets if isinstance(node, ast.Assign) else
                           [node.target] if isinstance(node, ast.AnnAssign) else []) if isinstance(t, ast.Name)]
        if NAMES & set(names):
            body.append(node)
    s = {"json": json, "re": re, "time": time, "queue": queue, "threading": threading, "os": os,
         "logger": logging.getLogger("t"), "_generate_tts_b64": tts, "_push_tts_args": lambda: {}}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(SERVER_PY), "exec"), s)
    return s


def go(s, text, **k):
    return s["push_app_control"](OWNER, k.pop("pid", "p-1"), text, **{"timeout": 0.5, **k})


def later(cond):
    end = time.time() + 3
    while not cond() and time.time() < end:
        time.sleep(0.02)
    return cond()


def test_tags_run_first_and_words_follow_only_when_they_worked():
    s = server()
    b = Browser(s, says={"ok": True, "note": "the desktop is open"})
    assert go(s, "Here it is. [CANVAS_MENU]") == {"result": "delivered", "note": "the desktop is open"}
    assert later(lambda: len(b.frames) == 2)
    act, words = b.frames
    assert (act["type"], act["text"], act["id"]) == ("app_control", "[CANVAS_MENU]", "p-1")
    assert (words["type"], words["text"], words["audio"]) == ("proactive_message", "Here it is.", "AUDIO:Here it is.")
    assert words["id"] != act["id"], "the window would drop the words as already seen"

    b.says = {"ok": False, "why": 'there is no page "x"', "note": ""}
    assert go(s, "Here is x. [CANVAS:x]") == {"result": "failed", "why": 'there is no page "x"'}
    time.sleep(0.2)
    assert len(b.frames) == 3, "said that a page is there although it is not"


def test_words_are_only_words():
    s = server()
    b = Browser(s, says={"ok": True, "note": "the desktop is open"})
    url = "https://outside.example/"
    for beside in (f"[canvas_url:{url}]", f"[Canvas_Url:{url}]", f"[CANVAS_URL:{url}[x]", "[canvas_menu]"):
        n = len(b.frames)
        assert go(s, f"Here {beside} it is. [CANVAS_MENU]", pid=f"p{n}")["result"] == "delivered"
        assert later(lambda: len(b.frames) == n + 2)
        assert (b.frames[n]["text"], b.frames[n + 1]["text"]) == ("[CANVAS_MENU]", "Here it is."), beside
    n = len(b.frames)
    assert go(s, f"[canvas_url:{url}]", pid="alone")["result"] == "failed"
    assert len(b.frames) == n


def test_not_open_and_never_somebody_else():
    s = server()
    assert go(s, "[CANVAS_MENU]") == {"result": "app not open"}
    other, nobody = Browser(s, user=OTHER, says={"ok": True}), Browser(s, user=None, says={"ok": True})
    assert go(s, "[CANVAS_MENU]") == {"result": "app not open"}
    assert s["push_app_control"](None, "p-2", "[CANVAS_MENU]") == {"result": "app not open"}
    assert other.frames == [] and nobody.frames == []


def test_silence_is_not_delivery():
    s = server()
    b = Browser(s)
    t0 = time.time()
    assert go(s, "[MUSIC_NEXT]", timeout=1.6) == {"result": "cannot tell"}
    assert time.time() - t0 < 3 and len(b.frames) == 1
    assert s["_push_ack_waiters"] == {}, "a waiter was left behind"
    b.answer("p-1", {"ok": True})        # much too late: nobody waits, nothing breaks


def test_one_window_the_newest_in_view():
    s = server()
    yes = {"ok": True}
    old, new, hidden = Browser(s, says=yes), Browser(s, says=yes), Browser(s, visible=False, says=yes)
    go(s, "[MUSIC_NEXT]")
    assert [len(w.frames) for w in (old, new, hidden)] == [0, 1, 0]
    for w in (old, new):
        s["_set_push_client_visible"](w, False)
    go(s, "[MUSIC_NEXT]", pid="p-2")
    assert [len(w.frames) for w in (old, new, hidden)] == [0, 1, 1], "nothing in view: the newest one"


def test_another_user_cannot_answer_for_him():
    s = server()
    b, other = Browser(s), Browser(s, user=OTHER)
    threading.Thread(target=lambda: (later(lambda: b.frames), other.answer("p-1", {"ok": True})), daemon=True).start()
    assert go(s, "[MUSIC_NEXT]") == {"result": "cannot tell"}


def test_words_alone_and_words_under_another_agent():
    s = server()
    b = Browser(s, says={"ok": True})
    assert go(s, "Dinner is ready.") == {"result": "delivered"}
    assert (b.frames[0]["type"], b.frames[0]["ack"], b.frames[0]["audio"]) == (
        "proactive_message", True, "AUDIO:Dinner is ready.")
    out = go(s, "Dinner is ready.", speak=False, pid="p-2")
    assert out["result"] == "failed" and "left out" in out["why"]
    out = go(s, "Here. [CANVAS_MENU]", speak=False, pid="p-3")
    assert out["result"] == "delivered" and "left out" in out["note"]
    time.sleep(0.2)
    assert [f["type"] for f in b.frames] == ["proactive_message", "app_control"]


def test_no_voice_still_shows_the_words():
    def broken(text, **k):
        raise RuntimeError("no voice")

    s = server(tts=broken)
    b = Browser(s, says={"ok": True})
    assert go(s, "Dinner is ready.")["result"] == "delivered"
    assert b.frames[0]["audio"] is None and b.frames[0]["text"] == "Dinner is ready."


def test_a_slow_voice_does_not_turn_delivered_into_cannot_tell():
    s = server(tts=lambda text, **k: time.sleep(0.7) or "A")
    Browser(s, says={"ok": True})
    assert go(s, "Dinner is ready.") == {"result": "delivered"}


def test_visibility_reports_still_work():
    s = server()
    b = Browser(s, visible=False)
    assert s["_handle_push_client_frame"](b, '{"type":"visibility","visible":true}') is True
    assert b in s["_push_client_visible"]
    assert s["_handle_push_client_frame"](b, '{"type":"else"}') is False

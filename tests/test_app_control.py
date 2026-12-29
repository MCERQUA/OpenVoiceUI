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
    "_PUSH_DROP_REASONS", "_PUSH_DROP_MAX", "_push_drop_times", "_log_push_drop",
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
    assert go(s, "Here it is. [CANVAS_MENU]") == {
        "result": "delivered", "note": "the desktop is open; the words were heard"}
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


class Pages(Browser):
    """A window that answers a command with `says` and the words after it with `words`."""

    def __init__(self, s, words=None, **k):
        self.words = words
        super().__init__(s, **k)

    def answer(self, push_id, what):
        if push_id.endswith("-words"):
            what = self.words
        if what is not None:
            super().answer(push_id, what)


OPEN = {"ok": True, "note": "the desktop is open"}


def test_the_answer_says_what_became_of_the_words():
    blocked = "the browser blocks sound until somebody touches the screen: do not send them again"
    for words, told in (({"ok": True}, "the words were heard"),
                        ({"ok": False, "why": blocked}, "words not heard: " + blocked),
                        (None, "cannot tell whether the words were heard")):
        s = server()
        b = Pages(s, says=OPEN, words=words)
        assert go(s, "Here it is. [CANVAS_MENU]") == {"result": "delivered", "note": "the desktop is open; " + told}
        assert b.frames[1]["ack"] is True and b.frames[1]["id"] == "p-1-words"
        assert s["_push_ack_waiters"] == {}


def test_a_failed_command_throws_the_voice_away():
    s = server()
    b = Pages(s, says={"ok": False, "why": "no such page"})
    assert go(s, "Here is x. [CANVAS:x]") == {"result": "failed", "why": "no such page"}
    time.sleep(0.2)
    assert [f["type"] for f in b.frames] == ["app_control"]


def test_a_late_voice_is_still_sent_and_the_call_is_no_longer():
    s = server(tts=lambda text, **k: time.sleep(1.0) or "A")
    b = Pages(s, says=OPEN, words={"ok": True})
    t0 = time.monotonic()
    out = go(s, "Here it is. [CANVAS_MENU]", timeout=0.5)
    assert time.monotonic() - t0 < 0.8
    assert out == {"result": "delivered", "note": "the desktop is open; the words are on their way, not confirmed"}
    assert later(lambda: len(b.frames) == 2)
    assert (b.frames[1]["audio"], b.frames[1]["id"]) == ("A", "p-1-words")


def test_the_voice_is_made_while_the_command_runs_and_the_wait_is_one_timeout():
    s = server(tts=lambda text, **k: time.sleep(0.6) or "A")

    class Slow(Pages):
        def answer(self, push_id, what):
            if not push_id.endswith("-words"):
                time.sleep(0.6)
            super().answer(push_id, what)

    Slow(s, says=OPEN)                              # never answers for the words
    t0 = time.monotonic()
    out = go(s, "Here it is. [CANVAS_MENU]", timeout=1.6)
    assert time.monotonic() - t0 < 1.9
    assert out["note"].endswith("cannot tell whether the words were heard")


def test_a_drop_is_logged_by_id_and_reason_only(caplog):
    s = server()
    signed_in, nobody = Browser(s), Browser(s, user=None)

    def drop(ws, **what):
        assert s["_handle_push_client_frame"](ws, json.dumps({"type": "push_drop", **what})) is True

    caplog.set_level(logging.INFO, logger="t")
    drop(signed_in, id="p-1-words", reason="old", text="SECRET WORDS")
    assert [r.getMessage() for r in caplog.records] == ["Pushed words p-1-words not spoken: they waited too long"]
    caplog.clear()
    drop(nobody, id="p-1", reason="old")
    drop(signed_in, id="the words themselves", reason="old")
    drop(signed_in, id="x" * 81, reason="old")
    drop(signed_in, id="p-1", reason="SECRET WORDS")
    drop(signed_in, id=["p"], reason=["old"])
    s["_unregister_push_client"](signed_in)
    drop(signed_in, id="p-1", reason="old")
    assert caplog.records == []
    again = Browser(s)
    for n in range(50):
        drop(again, id=f"p-{n}", reason="newer")
    lines = [r for r in caplog.records if r.getMessage().startswith("Pushed words")]
    assert len(lines) == s["_PUSH_DROP_MAX"] - 1        # one was used above


def test_text_only_control_keeps_action_and_confirms_display(monkeypatch, tmp_path):
    from services import paths, reply_mode

    monkeypatch.setattr(paths, "DB_PATH", tmp_path / "usage.db")
    reply_mode.set_text_only(True)
    calls = []
    s = server(tts=lambda text, **kw: calls.append(text))
    b = Browser(s, says={"ok": True})
    result = go(s, "Here it is. [CANVAS_MENU]")
    assert calls == []
    assert result == {"result": "delivered", "note": "the words were shown as text"}
    command, words = b.frames
    assert command["text"] == "[CANVAS_MENU]"
    assert words["text"] == "Here it is."
    assert words["audio"] is None and words["text_only"] is True

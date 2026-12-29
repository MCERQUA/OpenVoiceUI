"""POST /api/conversation/interject may only talk to openclaw when openclaw is the gateway in charge.

The steer and fast lanes are openclaw's. With another gateway answering, a message sent while a reply
was in flight could reach (and be answered by) an agent the user is not talking to. And a fast lane
that produced nothing used to report no `delivered` at all, so the client dropped the words.

The real functions are loaded out of routes/conversation.py and run with stand-ins for what they
call, so this needs neither Flask nor a running gateway.
"""
import ast
import importlib.util
import logging
import queue
import sys
import threading
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = (ROOT / "routes" / "conversation.py").read_text(encoding="utf-8")
WANT = ("_mode_command", "_gateway_in_charge", "conversation_interject")

FAST = "open the calendar page"
CONTEXT = "here is one more detail about the colour"
STEER = "no wait, stop that and do the other one"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Clock:
    """time.time() that moves 5 s per look, so the 15 s fast-lane limit passes after a few real seconds."""
    def __init__(self):
        self.now = 1000.0

    def time(self):
        self.now += 5.0
        return self.now


class OpenClaw:
    def __init__(self):
        self.calls, self.events, self.hang = [], [{"type": "text_done", "response": "Opening it."}], None

    def stream_to_queue(self, q, message, session_key, captured_actions=None, **kw):
        self.calls.append(message)
        for event in self.events:
            q.put(event)
        if self.hang is not None:
            self.hang.wait(30)


class Manager:
    def __init__(self):
        self.openclaw, self.steers, self.can_steer = OpenClaw(), [], False

    def get(self, gateway_id):
        assert gateway_id == "openclaw"
        return self.openclaw

    def send_steer(self, message, session_key, gateway_id=None):
        self.steers.append(message)
        return self.can_steer


@pytest.fixture
def world(monkeypatch):
    state = types.SimpleNamespace(profile_gateway=None, broken=False, body={}, logged=[], steered=[])
    state.manager, state.clock = Manager(), Clock()

    classifier = _load(ROOT / "routes" / "message_classifier.py", "routes.message_classifier")
    routes_pkg, profiles_pkg = types.ModuleType("routes"), types.ModuleType("profiles")
    routes_profiles = types.ModuleType("routes.profiles")
    routes_profiles._active_profile_id = "p1"
    manager_mod = types.ModuleType("profiles.manager")

    def get_profile(profile_id):
        if state.broken:
            raise ValueError("profile file cannot be read")
        config = {"gateway_id": state.profile_gateway} if state.profile_gateway else {}
        return types.SimpleNamespace(adapter_config=config)

    manager_mod.get_profile_manager = lambda: types.SimpleNamespace(get_profile=get_profile)
    routes_pkg.profiles, routes_pkg.message_classifier = routes_profiles, classifier
    profiles_pkg.manager = manager_mod
    for name, mod in (("routes", routes_pkg), ("routes.profiles", routes_profiles),
                      ("routes.message_classifier", classifier), ("profiles", profiles_pkg),
                      ("profiles.manager", manager_mod)):
        monkeypatch.setitem(sys.modules, name, mod)

    tree = ast.parse(SOURCE)
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in WANT]
    assert sorted(n.name for n in nodes) == sorted(WANT)
    for n in nodes:
        n.decorator_list = []
    # the real filter, not a stand-in: ordinary words must reach the agent unchanged
    privacy = _load(ROOT / "services" / "spoken_privacy.py", "spoken_privacy_real")
    space = {
        "reply_mode": _load(ROOT / "services" / "reply_mode.py", "reply_mode_real"),
        "mask_spoken": privacy.mask_spoken,
        "safe_turn": privacy.safe_turn,
        "request": types.SimpleNamespace(get_json=lambda silent=False: state.body),
        "jsonify": lambda d: d,
        "logger": logging.getLogger("interject-test"),
        "gateway_manager": state.manager,
        "get_voice_session_key": lambda: "session-1",
        "log_conversation": lambda *a, **k: state.logged.append(a),
        "record_recent_steer": lambda *a: state.steered.append(a),
        "time": state.clock,
        "threading": threading,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "conversation.py", "exec"), space)

    def post(message, **extra):
        state.body = dict(message=message, source="test", **extra)
        return space["conversation_interject"]()

    state.post, state.helper = post, space["_gateway_in_charge"]
    yield state
    if state.manager.openclaw.hang is not None:
        state.manager.openclaw.hang.set()


def not_delivered(answer):
    assert answer["delivered"] is False and answer["action"] == "not_delivered", answer
    assert not answer.get("response"), answer


def test_the_sample_messages_land_in_the_three_lanes(world):
    from routes.message_classifier import classify_message
    assert [classify_message(m, agent_busy=True) for m in (FAST, CONTEXT, STEER)] == ["fast_lane", "context", "steer"]


# -- openclaw in charge: as before ---------------------------------------------------------------
@pytest.mark.parametrize("profile_gateway", [None, "openclaw"])
def test_openclaw_fast_lane_answers_as_before(world, profile_gateway):
    world.profile_gateway = profile_gateway
    answer = world.post(FAST)
    assert answer == {"ok": True, "lane": "fast_lane", "action": "fast_lane", "response": "Opening it.",
                      "steered": False}
    assert world.manager.openclaw.calls == [FAST]
    assert [a[:2] for a in world.logged] == [("user", FAST), ("assistant", "Opening it.")]


@pytest.mark.parametrize("message,lane", [(CONTEXT, "context"), (STEER, "steer")])
def test_openclaw_steering_as_before(world, message, lane):
    world.manager.can_steer = True
    answer = world.post(message)
    assert answer["delivered"] is True and answer["lane"] == lane
    assert world.manager.steers == [message] and len(world.logged) == 1


# -- another gateway in charge: openclaw is never called -----------------------------------------
@pytest.mark.parametrize("message", [FAST, CONTEXT, STEER])
def test_other_gateway_from_the_profile(world, message):
    world.profile_gateway, world.manager.can_steer = "comms-brain", True
    not_delivered(world.post(message))
    assert world.manager.openclaw.calls == [] and world.manager.steers == []
    assert world.logged == [] and world.steered == []


def test_other_gateway_named_by_the_request(world):
    not_delivered(world.post(FAST, gateway_id="hermes"))
    assert world.manager.openclaw.calls == []


def test_request_gateway_wins_over_the_profile(world):
    world.profile_gateway = "comms-brain"
    assert world.post(FAST, gateway_id="openclaw")["response"] == "Opening it."


# -- the fast lane gave nothing: say so ----------------------------------------------------------
@pytest.mark.parametrize("events", [
    [{"type": "text_done", "response": ""}],
    [{"type": "text_done", "response": None}],
    [{"type": "text_done", "response": "   "}],
    [{"type": "error", "error": "boom"}],
    [],
])
def test_empty_fast_answer_is_not_delivered(world, events):
    world.manager.openclaw.events = events
    not_delivered(world.post(FAST))
    assert world.logged == [], "the client sends it as its own turn, which logs it"


def test_fast_lane_timeout_with_no_text_is_not_delivered(world):
    world.manager.openclaw.events, world.manager.openclaw.hang = [], threading.Event()
    not_delivered(world.post(FAST))
    assert world.logged == []


def test_partial_answer_at_the_time_limit_is_returned_as_before(world):
    world.manager.openclaw.events = [{"type": "delta", "text": "Half an ans"}]
    world.manager.openclaw.hang = threading.Event()
    answer = world.post(FAST)
    assert answer["action"] == "fast_lane" and answer["response"] == "Half an ans" and "delivered" not in answer
    assert [a[:2] for a in world.logged] == [("user", FAST), ("assistant", "Half an ans")]


def action(kind):
    return {"type": "action", "action": {"type": kind, "phase": "start", "name": "x"}}


@pytest.mark.parametrize("kind", ["tool", "subagent"])
@pytest.mark.parametrize("finished", [True, False])
def test_empty_answer_after_a_tool_run_is_not_sent_again(world, kind, finished):
    world.manager.openclaw.events = [action(kind)] + ([{"type": "text_done", "response": None}] if finished else [])
    if not finished:
        world.manager.openclaw.hang = threading.Event()
    answer = world.post(FAST)
    assert answer["action"] == "fast_lane" and answer["response"] is None and "delivered" not in answer
    assert [a[:2] for a in world.logged] == [("user", FAST)]


def test_a_run_that_only_started_and_ended_is_not_a_tool_run(world):
    world.manager.openclaw.events = [action("lifecycle"), {"type": "text_done", "response": ""}]
    not_delivered(world.post(FAST))


# -- an unreadable profile ------------------------------------------------------------------------
def test_unreadable_profile_counts_as_openclaw_like_the_main_turn(world):
    world.profile_gateway, world.broken = "comms-brain", True
    assert world.helper({}) is None
    assert world.post(FAST)["response"] == "Opening it."


def test_the_main_turn_uses_the_same_function():
    assert SOURCE.count("gateway_id = _gateway_in_charge(data)") == 1
    assert SOURCE.count("adapter_config.get('gateway_id')") == 1

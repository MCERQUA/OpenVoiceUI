"""OpenRouter gateway plugin (plugins/openrouter): opt-in manifest, request body
from the profile, streaming events, and reasoning_details round-trip."""

import importlib.util
import json
import queue
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = ROOT / "plugins" / "openrouter"


def _load():
    spec = importlib.util.spec_from_file_location("plugins.openrouter.gateway_t", PLUGIN_DIR / "gateway.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeResp:
    def __init__(self, lines, status=200, text=""):
        self._lines = lines
        self.status_code = status
        self.text = text
        self.closed = False

    def iter_lines(self, decode_unicode=True):
        yield from self._lines

    def close(self):
        self.closed = True


def _sse(obj):
    return "data: " + json.dumps(obj)


def _drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


PROFILE = {
    "model": "vendor/test-model",
    "parameters": {
        "max_tokens": 200,
        "reasoning": {"enabled": True},
        "provider": {"only": ["prov/fp16"], "allow_fallbacks": False},
    },
    "system_prompt": "be brief",
    "max_history": 12,
}


@pytest.fixture
def gw(monkeypatch):
    mod = _load()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.delenv("OPENROUTER_BASE_URL", raising=False)
    g = mod.Gateway()
    monkeypatch.setattr(g, "_profile_settings", lambda: dict(PROFILE, parameters=dict(PROFILE["parameters"])))
    return mod, g


def test_manifest_is_opt_in():
    manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text())
    assert manifest["provides"] == "gateway"
    assert manifest["requires_env"] == ["OPENROUTER_API_KEY"]


def test_not_configured_without_key(monkeypatch):
    mod = _load()
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    g = mod.Gateway()
    assert g.is_configured() is False
    q = queue.Queue()
    g.stream_to_queue(q, "hi", "s1")
    ev = _drain(q)
    assert ev[-1]["type"] == "error"


def test_stream_body_events_and_reasoning_round_trip(gw, monkeypatch):
    mod, g = gw
    calls = []
    turn1 = [
        ": OPENROUTER PROCESSING",
        _sse({"provider": "Prov", "model": "vendor/test-model", "choices": [{"delta": {
            "reasoning_details": [{"type": "reasoning.text", "index": 0, "text": "count the ", "format": "x"}]}}]}),
        _sse({"choices": [{"delta": {"reasoning_details": [{"type": "reasoning.text", "index": 0, "text": "r letters"}]}}]}),
        _sse({"choices": [{"delta": {"content": "There are "}}]}),
        _sse({"choices": [{"delta": {"content": "three."}}]}),
        _sse({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 20}}),
        "data: [DONE]",
    ]
    turn2 = [_sse({"choices": [{"delta": {"content": "Yes."}}]}), "data: [DONE]"]
    responses = [_FakeResp(turn1), _FakeResp(turn2)]

    def fake_post(url, json=None, headers=None, stream=None, timeout=None):
        calls.append({"url": url, "body": json, "headers": headers})
        return responses.pop(0)

    monkeypatch.setattr(mod.requests, "post", fake_post)

    q = queue.Queue()
    g.stream_to_queue(q, "how many r in strawberry", "s1")
    ev = _drain(q)
    assert [e["text"] for e in ev if e["type"] == "delta"] == ["There are ", "three."]
    assert ev[-1] == {"type": "text_done", "response": "There are three.", "actions": []}
    assert not any(e["type"] == "error" for e in ev)

    body = calls[0]["body"]
    assert calls[0]["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer test-key-not-real"
    assert body["model"] == "vendor/test-model"
    assert body["stream"] is True
    assert body["reasoning"] == {"enabled": True}
    assert body["provider"] == {"only": ["prov/fp16"], "allow_fallbacks": False}
    assert body["messages"][0]["role"] == "system"
    assert body["messages"][0]["content"].startswith("be brief")
    assert "NO tools" in body["messages"][0]["content"]
    assert g.last_turn["provider"] == "Prov"
    assert g.last_turn["usage"]["completion_tokens"] == 20

    q2 = queue.Queue()
    g.stream_to_queue(q2, "sure?", "s1")
    msgs = calls[1]["body"]["messages"]
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
    assert msgs[2]["content"] == "There are three."
    assert msgs[2]["reasoning_details"] == [
        {"type": "reasoning.text", "index": 0, "text": "count the r letters", "format": "x"}]

    # a different session never sees s1's history
    responses.append(_FakeResp([_sse({"choices": [{"delta": {"content": "ok"}}]})]))
    g.stream_to_queue(queue.Queue(), "hello", "s2")
    assert [m["role"] for m in calls[2]["body"]["messages"]] == ["system", "user"]


def test_http_error_becomes_error_event(gw, monkeypatch):
    mod, g = gw
    monkeypatch.setattr(mod.requests, "post", lambda *a, **k: _FakeResp([], status=402, text="no credits"))
    q = queue.Queue()
    g.stream_to_queue(q, "hi", "s1")
    ev = _drain(q)
    assert ev[-1]["type"] == "error"
    assert "402" in ev[-1]["error"]
    assert g._get_history("s1") == []


def test_mid_stream_error_chunk(gw, monkeypatch):
    mod, g = gw
    lines = [_sse({"choices": [{"delta": {"content": "par"}}]}),
             _sse({"error": {"message": "provider unavailable"}})]
    monkeypatch.setattr(mod.requests, "post", lambda *a, **k: _FakeResp(lines))
    q = queue.Queue()
    g.stream_to_queue(q, "hi", "s1")
    ev = _drain(q)
    assert ev[-1]["type"] == "error" and "provider unavailable" in ev[-1]["error"]
    assert g._get_history("s1") == []


def test_history_is_bounded(gw, monkeypatch):
    mod, g = gw
    monkeypatch.setattr(g, "_profile_settings", lambda: dict(PROFILE, max_history=4))
    monkeypatch.setattr(mod.requests, "post",
                        lambda *a, **k: _FakeResp([_sse({"choices": [{"delta": {"content": "x"}}]})]))
    for i in range(5):
        g.stream_to_queue(queue.Queue(), f"m{i}", "s1")
    hist = g._get_history("s1")
    assert len(hist) == 4
    assert hist[0]["content"] == "m3"


def test_profile_settings_ignores_profiles_routed_elsewhere(monkeypatch):
    mod = _load()
    monkeypatch.setenv("OPENROUTER_MODEL", "env/model")
    g = mod.Gateway()
    import routes.profiles as profiles_mod
    from profiles.manager import Profile

    class _PM:
        def __init__(self, prof):
            self.prof = prof

        def get_profile(self, _pid):
            return self.prof

    other = Profile.from_dict({"id": "x", "name": "x", "llm": {"model": "nope", "parameters": {"a": 1}},
                               "adapter_config": {"gateway_id": "openclaw"}})
    mine = Profile.from_dict({"id": "y", "name": "y", "system_prompt": "sp",
                              "llm": {"model": "vendor/m", "parameters": {"reasoning": {"enabled": True}}},
                              "context": {"max_history_messages": 6},
                              "adapter_config": {"gateway_id": "openrouter"}})
    import profiles.manager as pm_mod
    monkeypatch.setattr(pm_mod, "get_profile_manager", lambda: _PM(other))
    s = g._profile_settings()
    assert s["model"] == "env/model" and s["parameters"] == {}
    monkeypatch.setattr(pm_mod, "get_profile_manager", lambda: _PM(mine))
    s = g._profile_settings()
    assert s == {"model": "vendor/m", "parameters": {"reasoning": {"enabled": True}},
                 "system_prompt": "sp", "max_history": 6}
    assert profiles_mod is not None


def test_merge_reasoning_details_unindexed_and_signature():
    mod = _load()
    acc = []
    mod.merge_reasoning_details(acc, [{"type": "reasoning.encrypted", "data": "abc"}])
    mod.merge_reasoning_details(acc, [{"type": "reasoning.text", "index": 1, "text": "a", "signature": None}])
    mod.merge_reasoning_details(acc, [{"type": "reasoning.text", "index": 1, "text": "b", "signature": "sig"}])
    assert acc == [{"type": "reasoning.encrypted", "data": "abc"},
                   {"type": "reasoning.text", "index": 1, "text": "ab", "signature": "sig"}]


# ---- upstream-error handling (429 -> one fallback retry -> fast client error) ----

def _post_seq(mod, monkeypatch, responses, calls):
    def fake_post(url, json=None, headers=None, stream=None, timeout=None):
        calls.append(json)
        return responses.pop(0)
    monkeypatch.setattr(mod.requests, "post", fake_post)


def test_429_retries_once_with_provider_fallback_then_succeeds(gw, monkeypatch):
    mod, g = gw
    calls = []
    ok = _FakeResp([_sse({"choices": [{"delta": {"content": "hi"}, "finish_reason": "stop"}]}), "data: [DONE]"])
    _post_seq(mod, monkeypatch, [_FakeResp([], status=429, text="rate-limited"), ok], calls)
    q = queue.Queue()
    g.stream_to_queue(q, "hello", "s1")
    ev = _drain(q)
    assert len(calls) == 2
    assert calls[0]["provider"] == {"only": ["prov/fp16"], "allow_fallbacks": False}
    assert calls[1]["provider"] == {"allow_fallbacks": True, "ignore": ["prov"]}
    assert ev[-1]["type"] == "text_done" and ev[-1]["response"] == "hi"
    assert not any(e["type"] == "error" for e in ev)


def test_fallback_body_ignores_failed_provider_and_preserves_existing_ignore():
    mod = _load()
    orig_ignore = ["deepinfra"]
    body = {
        "model": "qwen/qwen3-235b",
        "provider": {
            "only": ["cerebras/fp16", "cerebras/bf16"],
            "ignore": orig_ignore,
            "allow_fallbacks": False,
        },
    }
    fb = mod.Gateway._fallback_body(body)
    assert "only" not in fb["provider"]
    assert fb["provider"]["allow_fallbacks"] is True
    assert fb["provider"]["ignore"] == ["deepinfra", "cerebras"]
    # Original request body must not be mutated
    assert body["provider"]["only"] == ["cerebras/fp16", "cerebras/bf16"]
    assert orig_ignore == ["deepinfra"]

    # Negative control 1: no provider.only -> no spurious ignore key
    fb_no_only = mod.Gateway._fallback_body({"model": "m", "provider": {"allow_fallbacks": False}})
    assert fb_no_only["provider"] == {"allow_fallbacks": True}

    # Negative control 2: different fallback_model -> drops only without banning provider on new model
    fb_other_model = mod.Gateway._fallback_body(
        {"model": "m1", "provider": {"only": ["cerebras/fp16"], "allow_fallbacks": False}},
        fallback_model="vendor/backup",
    )
    assert fb_other_model["model"] == "vendor/backup"
    assert fb_other_model["provider"] == {"allow_fallbacks": True}


def test_fallback_model_used_on_retry_and_not_sent_upstream_first(gw, monkeypatch):
    mod, g = gw
    prof = dict(PROFILE, parameters=dict(PROFILE["parameters"], fallback_model="vendor/backup"))
    monkeypatch.setattr(g, "_profile_settings", lambda: prof)
    calls = []
    ok = _FakeResp([_sse({"choices": [{"delta": {"content": "ok"}}]}), "data: [DONE]"])
    _post_seq(mod, monkeypatch, [_FakeResp([], status=503), ok], calls)
    g.stream_to_queue(queue.Queue(), "hello", "s1")
    assert calls[0]["model"] == "vendor/test-model" and "fallback_model" not in calls[0]
    assert calls[1]["model"] == "vendor/backup"


def test_persistent_429_errors_to_client_fast_no_loop(gw, monkeypatch):
    """NEGATIVE CONTROL: simulated 429 on both tries -> exactly 2 calls, a
    client-visible 'busy' error event, within seconds."""
    mod, g = gw
    calls = []
    _post_seq(mod, monkeypatch, [_FakeResp([], status=429), _FakeResp([], status=429),
                                 _FakeResp([], status=429)], calls)
    q = queue.Queue()
    t0 = __import__("time").time()
    g.stream_to_queue(q, "hello", "s1")
    ev = _drain(q)
    assert __import__("time").time() - t0 < 3
    assert len(calls) == 2
    assert ev[-1]["type"] == "error" and ev[-1]["code"] == "busy"
    assert g.last_turn is None


def test_stream_error_chunk_429_before_text_retries(gw, monkeypatch):
    mod, g = gw
    calls = []
    bad = _FakeResp([_sse({"error": {"code": 429, "message": "rate-limited upstream"}}), "data: [DONE]"])
    ok = _FakeResp([_sse({"choices": [{"delta": {"content": "fine"}}]}), "data: [DONE]"])
    _post_seq(mod, monkeypatch, [bad, ok], calls)
    q = queue.Queue()
    g.stream_to_queue(q, "hello", "s1")
    assert _drain(q)[-1]["response"] == "fine"


def test_empty_answer_with_length_finish_is_a_fast_budget_error(gw, monkeypatch):
    mod, g = gw
    calls = []
    r = _FakeResp([_sse({"choices": [{"delta": {"reasoning_details": [{"index": 0, "text": "thinking"}]},
                                      "finish_reason": "length"}]}),
                   _sse({"choices": [], "usage": {"completion_tokens": 4096}}), "data: [DONE]"])
    _post_seq(mod, monkeypatch, [r], calls)
    q = queue.Queue()
    g.stream_to_queue(q, "canvas?", "s1")
    ev = _drain(q)
    assert len(calls) == 1
    assert ev[-1]["type"] == "error" and ev[-1]["code"] == "budget"
    assert not any(e["type"] == "text_done" for e in ev)


def test_reasoning_raises_small_max_tokens_floor(gw, monkeypatch):
    mod, g = gw
    prof = dict(PROFILE, parameters={"max_tokens": 1024, "reasoning": {"enabled": True}})
    monkeypatch.setattr(g, "_profile_settings", lambda: prof)
    calls = []
    _post_seq(mod, monkeypatch, [_FakeResp([_sse({"choices": [{"delta": {"content": "x"}}]}), "data: [DONE]"])], calls)
    g.stream_to_queue(queue.Queue(), "hi", "s1")
    assert calls[0]["max_tokens"] == mod.REASONING_MAX_TOKENS_FLOOR
    # no reasoning -> the profile cap is respected
    prof2 = dict(PROFILE, parameters={"max_tokens": 1024})
    monkeypatch.setattr(g, "_profile_settings", lambda: prof2)
    _post_seq(mod, monkeypatch, [_FakeResp([_sse({"choices": [{"delta": {"content": "x"}}]}), "data: [DONE]"])], calls)
    g.stream_to_queue(queue.Queue(), "hi", "s2")
    assert calls[1]["max_tokens"] == 1024

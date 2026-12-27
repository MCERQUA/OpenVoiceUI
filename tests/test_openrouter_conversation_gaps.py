"""Tests for OpenRouter follow-up gaps (host 488):
1. routes/conversation.py skips ~13 KB OpenClaw static prompt + [CANVAS_STYLE] +
   [COMPANY_SYSTEM] when gateway_id == 'openrouter' (keeping [CURRENT_USER]),
   while preserving full injection for openclaw.
2. src/app.js does not stick stateless openrouter on 'Reconnecting...' for
   code === 'gateway', while preserving openclaw reconnect behavior.
"""

import json
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

import routes.conversation as conv
import routes.profiles as profiles_mod
import services.canvas_styles as canvas_styles_mod
import services.identity as identity_mod

ROOT = Path(__file__).resolve().parent.parent


class _CaptureGateway:
    def __init__(self, reply="Hello Mike!"):
        self.reply = reply
        self.seen_messages = []
        self.seen_gateway_ids = []

    def is_configured(self):
        return True

    def get(self, gateway_id=None):
        return None

    def stream_to_queue(self, event_queue, message, session_key,
                        captured_actions=None, gateway_id=None, **kwargs):
        self.seen_messages.append(message)
        self.seen_gateway_ids.append(gateway_id)
        event_queue.put({"type": "delta", "text": self.reply})
        event_queue.put({"type": "text_done", "response": self.reply, "actions": []})


@pytest.fixture(scope="module")
def app_client():
    from flask import Flask
    from routes.conversation import conversation_bp
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(conversation_bp)
    yield app.test_client()


def _setup_prompt_mocks(monkeypatch, gw):
    conv._ctx_static_cache.clear()
    monkeypatch.setattr(conv, "gateway_manager", gw)
    monkeypatch.setattr(conv, "_tts_generate_b64", lambda text, **kw: "QUJD")
    monkeypatch.setattr(conv, "save_conversation_turn", lambda **kw: None)
    monkeypatch.setattr(conv, "log_conversation", lambda role, msg, **kw: None)
    monkeypatch.setattr(conv, "log_metrics", lambda m: None)
    monkeypatch.setattr(conv, "_load_voice_system_prompt",
                        lambda: "OPENCLAW_VOICE_SYSTEM_PROMPT_MARKER " + ("x" * 13000))
    monkeypatch.setattr(conv, "build_company_system_tag",
                        lambda: "[COMPANY_SYSTEM: demo-sections]")
    monkeypatch.setattr(canvas_styles_mod, "get_active_style_id", lambda: "warm-editorial")
    monkeypatch.setattr(identity_mod, "get_current_user_tag",
                        lambda uid, tenant: "[CURRENT_USER: Mike (admin)]")
    monkeypatch.setattr(profiles_mod, "speaks_unprompted", lambda: True, raising=False)
    fake_server = types.ModuleType("server")
    fake_server.get_zai_direct_response = lambda *a, **kw: "FLASH"
    monkeypatch.setitem(sys.modules, "server", fake_server)


def test_openrouter_skips_openclaw_static_prompt_and_keeps_current_user(app_client, monkeypatch):
    """POSITIVE: openrouter omits 13 KB voice system prompt, CANVAS_STYLE, and
    COMPANY_SYSTEM, keeps CURRENT_USER, and stays compact (< 1000 chars)."""
    gw = _CaptureGateway()
    _setup_prompt_mocks(monkeypatch, gw)

    resp = app_client.post(
        "/api/conversation?stream=1",
        json={
            "message": "__session_start__",
            "session_id": "test-openrouter-compact",
            "gateway_id": "openrouter",
            "tts_provider": "groq",
            "skip_tts": True,
        },
    )
    assert resp.status_code == 200
    _ = resp.get_data(as_text=True)
    assert len(gw.seen_messages) == 1
    sent = gw.seen_messages[0]
    assert gw.seen_gateway_ids == ["openrouter"]
    assert "OPENCLAW_VOICE_SYSTEM_PROMPT_MARKER" not in sent
    assert "[CANVAS_STYLE:" not in sent
    assert "[COMPANY_SYSTEM:" not in sent
    assert "[CURRENT_USER: Mike (admin)]" in sent
    assert len(sent) < 1000


def test_openrouter_via_active_profile_fallback_skips_static_prompt(app_client, monkeypatch):
    """POSITIVE: when request omits gateway_id and active profile sets
    adapter_config.gateway_id='openrouter', static prompt is still skipped."""
    gw = _CaptureGateway()
    _setup_prompt_mocks(monkeypatch, gw)
    import profiles.manager as pm_mod
    from profiles.manager import Profile

    or_prof = Profile.from_dict({
        "id": "openrouter-test",
        "name": "OpenRouter Test",
        "adapter_config": {"gateway_id": "openrouter"},
    })

    class _PM:
        def get_profile(self, _pid):
            return or_prof

    monkeypatch.setattr(pm_mod, "get_profile_manager", lambda: _PM())
    monkeypatch.setattr(profiles_mod, "_active_profile_id", "openrouter-test")

    resp = app_client.post(
        "/api/conversation?stream=1",
        json={
            "message": "__session_start__",
            "session_id": "test-openrouter-profile-fallback",
            "tts_provider": "groq",
            "skip_tts": True,
        },
    )
    assert resp.status_code == 200
    _ = resp.get_data(as_text=True)
    assert len(gw.seen_messages) == 1
    sent = gw.seen_messages[0]
    assert gw.seen_gateway_ids == ["openrouter"]
    assert "OPENCLAW_VOICE_SYSTEM_PROMPT_MARKER" not in sent
    assert "[CANVAS_STYLE:" not in sent
    assert "[COMPANY_SYSTEM:" not in sent
    assert "[CURRENT_USER: Mike (admin)]" in sent
    assert len(sent) < 1000


def test_openclaw_still_receives_full_static_prompt(app_client, monkeypatch):
    """NEGATIVE CONTROL: openclaw keeps voice system prompt, CANVAS_STYLE,
    COMPANY_SYSTEM, and CURRENT_USER unchanged."""
    gw = _CaptureGateway()
    _setup_prompt_mocks(monkeypatch, gw)

    resp = app_client.post(
        "/api/conversation?stream=1",
        json={
            "message": "__session_start__",
            "session_id": "test-openclaw-full",
            "gateway_id": "openclaw",
            "tts_provider": "groq",
            "skip_tts": True,
        },
    )
    assert resp.status_code == 200
    _ = resp.get_data(as_text=True)
    assert len(gw.seen_messages) == 1
    sent = gw.seen_messages[0]
    assert gw.seen_gateway_ids == ["openclaw"]
    assert "OPENCLAW_VOICE_SYSTEM_PROMPT_MARKER" in sent
    assert "[CANVAS_STYLE:" in sent
    assert "[COMPANY_SYSTEM: demo-sections]" in sent
    assert "[CURRENT_USER: Mike (admin)]" in sent
    assert len(sent) > 13000


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_app_js_stream_error_ends_the_turn_and_frees_the_mic_on_every_gateway():
    """Verify the real if (data.type === 'error') block in src/app.js via Node.

    The server closes the stream right after an error event, whatever the code. The words on the screen stay as they
    were; the microphone opens on every gateway, unless a piece of the voice still sounds (its end opens it)."""
    src = (ROOT / "src" / "app.js").read_text(encoding="utf-8")
    anchor = "if (data.type === 'error') {"
    start = src.index(anchor)
    # Walk braces to extract the exact error-handling block from src/app.js
    depth = 0
    end = start
    for i in range(start, len(src)):
        ch = src[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    block = src[start:end]

    harness = """
const block = %s;
function runCase(gatewayId, data, sounds = 0) {      // sounds: how long the voice still sounds (ms)
    const calls = { console: [], sys: [], thinkingRemoved: 0, mood: null, status: null, resumed: 0, onListening: 0, over: false };
    const window = { _gatewayState: { gateway_id: gatewayId } };
    const ActionConsole = { addEntry: (k, m) => calls.console.push([k, m]) };
    const TranscriptPanel = { removeThinking: () => { calls.thinkingRemoved++; } };
    const FaceModule = { setMood: (m) => { calls.mood = m; } };
    const StatusModule = { update: (s, t) => { calls.status = [s, t]; } };
    const ctx = {
        _voiceActive: true,
        _soundsFor: () => sounds,
        stt: { resume: () => { calls.resumed++; } },
        callbacks: { onListening: () => { calls.onListening++; } },
        addSystemMessage: (m) => calls.sys.push(m),
        _retryBusy: () => false,   // nothing left to queue: the person is asked (queueing: busy-queues-words.test.js)
    };
    const turn = { over: false };
    const fn = new Function('data', 'window', 'ActionConsole', 'TranscriptPanel', 'FaceModule', 'StatusModule', 'turn', 'text', 'opts', block);
    fn.call(ctx, data, window, ActionConsole, TranscriptPanel, FaceModule, StatusModule, turn, 'hello', {});
    calls.over = turn.over;
    return calls;
}
const out = {
    openrouter_gateway: runCase('openrouter', { type: 'error', code: 'gateway' }),
    openrouter_busy: runCase('openrouter', { type: 'error', code: 'busy' }),
    openclaw_gateway: runCase('openclaw', { type: 'error', code: 'gateway' }),
    openclaw_budget: runCase('openclaw', { type: 'error', code: 'budget' }),
    voice_still_sounds: runCase('openclaw', { type: 'error', code: 'gateway' }, 1200),
};
process.stdout.write(JSON.stringify(out));
""" % json.dumps(block)

    proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout)

    # Positive: stateless openrouter + gateway error -> finite error message, mic freed, never stuck on RECONNECTING
    og = res["openrouter_gateway"]
    assert og["sys"] == ["That model hit a temporary error — please try again."]
    assert og["thinkingRemoved"] == 1
    assert og["mood"] == "neutral"
    assert og["status"] == ["idle", "READY"]
    assert og["resumed"] == 1
    assert og["onListening"] == 1

    # Persistent openclaw + gateway error -> the same words as before, and the microphone opens
    cg = res["openclaw_gateway"]
    assert cg["sys"] == ["One moment — reconnecting…"]
    assert cg["status"] == ["thinking", "RECONNECTING..."]
    assert cg["thinkingRemoved"] == 0
    assert (cg["resumed"], cg["onListening"], cg["over"]) == (1, 1, True)
    assert all(r["over"] for r in res.values())
    assert res["voice_still_sounds"]["resumed"] == 0

    # Existing busy/budget behavior preserved
    assert res["openrouter_busy"]["sys"] == ["That model is busy right now — please try again."]
    assert res["openrouter_busy"]["resumed"] == 1
    assert res["openclaw_budget"]["sys"] == ["That answer ran out of room — please try again."]
    assert res["openclaw_budget"]["resumed"] == 1


@pytest.mark.parametrize("ready", [False, True])
def test_connectors_are_offered_in_talk_only_where_they_work(app_client, monkeypatch, ready):
    from routes import key_page
    gw = _CaptureGateway()
    _setup_prompt_mocks(monkeypatch, gw)
    asked = []
    monkeypatch.setattr(key_page, "keys_can_be_entered", lambda tenant: asked.append(tenant) or ready)
    resp = app_client.post("/api/conversation?stream=1", json={
        "message": "__session_start__", "session_id": f"test-connectors-{ready}", "gateway_id": "openclaw",
        "tts_provider": "groq", "skip_tts": True})
    assert resp.status_code == 200
    resp.get_data()
    sent = gw.seen_messages[0]
    assert "OPENCLAW_VOICE_SYSTEM_PROMPT_MARKER" in sent and asked
    assert ("CREATE A CONNECTOR" in sent) is ready and ("/mcp/connectors/drafts" in sent) is ready


def test_the_text_every_account_gets_says_nothing_about_connectors():
    from pathlib import Path
    prompt = (Path(conv.__file__).parent.parent / "prompts" / "voice-system-prompt.md").read_text()
    for text in (prompt, conv._VOICE_INSTRUCTIONS):
        assert "connector" not in text.lower()

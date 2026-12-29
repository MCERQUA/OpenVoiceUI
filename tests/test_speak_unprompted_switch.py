"""
Per-tenant switch: profile conversation.speak_unprompted = false (2026-11-24).

Measured 2026-11-24 00:00:02Z (one tenant): opening the app on a Mac mini fired __session_start__
and the browser spoke "Hi Alex." plus a status line. The owner: "Don't talk to me on the
Mac mini". There was no per-tenant switch: conversation.greeting is only a style hint and the
in-app text-mode toggle resets every time the app opens.

Rule: with speak_unprompted = false the agent never speaks UNPROMPTED. The session-start
greeting, background pushes and untagged canvas auto-speaks are shown as text with no TTS
(and the stream still ends in no_audio so the mic re-opens). A reply to what the user says
still speaks. Unset / true = unchanged platform behaviour (the controls below).
"""

import json
import sys
import types

import pytest

import routes.conversation as conv
import routes.profiles as profiles_mod
from profiles.manager import ProfileManager


# ── the helper reads the ACTIVE profile ──────────────────────────────────────

def _write_profile(d, pid, conversation):
    (d / f"{pid}.json").write_text(json.dumps({
        "id": pid, "name": pid, "conversation": conversation,
        "voice": {"tts_provider": "groq", "voice_id": "autumn"},
    }))


@pytest.mark.parametrize("conversation,expected", [
    ({"speak_unprompted": False}, False),
    ({"speak_unprompted": True}, True),
    ({"speak_unprompted": None}, True),
    ({}, True),                      # field absent: every existing tenant profile
])
def test_helper_follows_the_active_profile(tmp_path, monkeypatch, conversation, expected):
    _write_profile(tmp_path, "default", {})
    _write_profile(tmp_path, "comms-brain", conversation)
    mgr = ProfileManager(str(tmp_path))
    monkeypatch.setattr(profiles_mod, "get_profile_manager", lambda: mgr)
    monkeypatch.setattr(profiles_mod, "_active_profile_id", "comms-brain")
    assert profiles_mod.speaks_unprompted() is expected


def test_helper_speaks_when_the_profile_is_unreadable(monkeypatch):
    def boom():
        raise RuntimeError("no profiles")
    monkeypatch.setattr(profiles_mod, "get_profile_manager", boom)
    assert profiles_mod.speaks_unprompted() is True


def test_field_round_trips_through_to_dict(tmp_path):
    _write_profile(tmp_path, "default", {"speak_unprompted": False})
    prof = ProfileManager(str(tmp_path)).get_profile("default")
    assert prof.to_dict()["conversation"]["speak_unprompted"] is False


# ── the conversation route ───────────────────────────────────────────────────

class _Gateway:
    def __init__(self, reply):
        self.reply = reply

    def is_configured(self):
        return True

    def get(self, gateway_id=None):
        return None

    def stream_to_queue(self, event_queue, message, session_key,
                        captured_actions=None, **kwargs):
        event_queue.put({'type': 'delta', 'text': self.reply})
        event_queue.put({'type': 'text_done', 'response': self.reply, 'actions': []})


@pytest.fixture(scope='module')
def app_client():
    with pytest.MonkeyPatch.context() as mp:
        for var in ('CLERK_PUBLISHABLE_KEY', 'VITE_CLERK_PUBLISHABLE_KEY',
                    'CLERK_SECRET_KEY', 'CANVAS_REQUIRE_AUTH'):
            mp.delenv(var, raising=False)
        from app import create_app
        app, _ = create_app(config_override={'TESTING': True})
        from routes.conversation import conversation_bp
        if 'conversation' not in app.blueprints:
            app.register_blueprint(conversation_bp)
        yield app.test_client()


@pytest.fixture
def tts_calls(monkeypatch):
    calls = []

    def fake_tts(text, **kw):
        calls.append(text)
        return 'QUJD'

    monkeypatch.setattr(conv, '_tts_generate_b64', fake_tts)
    monkeypatch.setattr(conv, 'save_conversation_turn', lambda **kw: None)
    monkeypatch.setattr(conv, 'log_conversation', lambda role, msg, **kw: None)
    monkeypatch.setattr(conv, 'log_metrics', lambda m: None)
    fake_server = types.ModuleType('server')
    fake_server.get_zai_direct_response = lambda *a, **kw: 'FLASH'
    monkeypatch.setitem(sys.modules, 'server', fake_server)
    return calls


def _stream(client, monkeypatch, *, speaks, message, reply, **extra):
    monkeypatch.setattr(profiles_mod, 'speaks_unprompted', lambda: speaks, raising=False)
    monkeypatch.setattr(conv, 'gateway_manager', _Gateway(reply))
    resp = client.post('/api/conversation?stream=1',
                       json={'message': message, 'tts_provider': 'groq', **extra})
    assert resp.status_code == 200
    return [json.loads(l) for l in resp.get_data(as_text=True).splitlines() if l.strip()]


def _types(events):
    return [e.get('type') for e in events]


GREETING = 'Hi Alex. Two leads came in overnight and the Acme page is live.'


def test_quiet_profile_greeting_is_text_only_and_reopens_the_mic(app_client, monkeypatch, tts_calls):
    ev = _stream(app_client, monkeypatch, speaks=False,
                 message='__session_start__', reply=GREETING)
    done = [e for e in ev if e.get('type') == 'text_done']
    assert done and GREETING in done[0].get('response', ''), _types(ev)
    assert tts_calls == [], tts_calls
    assert 'audio' not in _types(ev), _types(ev)
    assert 'no_audio' in _types(ev), _types(ev)


def test_control_default_profile_greeting_still_speaks(app_client, monkeypatch, tts_calls):
    ev = _stream(app_client, monkeypatch, speaks=True,
                 message='__session_start__', reply=GREETING)
    assert tts_calls, 'default profile greeting produced no TTS'
    assert 'audio' in _types(ev), _types(ev)


def test_quiet_profile_still_speaks_replies_to_the_user(app_client, monkeypatch, tts_calls):
    ev = _stream(app_client, monkeypatch, speaks=False,
                 message='what is on my calendar today',
                 reply='You have two estimates this afternoon.')
    assert tts_calls, 'a reply to the user must still speak'
    assert 'audio' in _types(ev), _types(ev)


def test_quiet_profile_unprompted_canvas_speak_is_text_only(app_client, monkeypatch, tts_calls):
    ev = _stream(app_client, monkeypatch, speaks=False,
                 message='The quote page is ready for review',
                 reply='Your quote page is open on screen.', unprompted=True)
    assert tts_calls == [], tts_calls
    assert 'no_audio' in _types(ev), _types(ev)


def test_control_unprompted_flag_is_ignored_when_the_switch_is_on(app_client, monkeypatch, tts_calls):
    ev = _stream(app_client, monkeypatch, speaks=True,
                 message='The quote page is ready for review',
                 reply='Your quote page is open on screen.', unprompted=True)
    assert tts_calls and 'audio' in _types(ev), _types(ev)


# ── the browser marks untagged canvas speaks as unprompted ───────────────────

def test_app_js_marks_untagged_canvas_speak_unprompted():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / 'src' / 'app.js').read_text()
    assert "event.data.userInitiated === true ? {} : { unprompted: true }" in src
    assert "...(opts.unprompted ? { unprompted: true } : {})" in src


# ── background pushes (server.push_proactive_message) ────────────────────────

def _push(monkeypatch, tmp_path, speaks):
    from tests.test_push_tts_profile_voice import _connect, _install_profile, _load
    _install_profile(monkeypatch, "groq", "autumn")
    if speaks is not None:
        sys.modules["routes.profiles"].speaks_unprompted = lambda: speaks
    calls = []
    ns = _load(calls, tmp_path / "r.jsonl")
    ws = _connect(ns)
    ns["push_proactive_message"]("Done - your blog idea bank is on your screen [CANVAS:x]")
    frame = json.loads(ns["_push_clients"][ws].get_nowait())
    return calls, frame


def test_quiet_profile_push_is_text_only(monkeypatch, tmp_path):
    calls, frame = _push(monkeypatch, tmp_path, speaks=False)
    assert calls == [], calls
    assert frame["audio"] is None
    assert "blog idea bank" in frame["text"]


def test_control_default_profile_push_still_speaks(monkeypatch, tmp_path):
    calls, frame = _push(monkeypatch, tmp_path, speaks=True)
    assert calls and frame["audio"]


def test_control_push_speaks_when_the_helper_is_missing(monkeypatch, tmp_path):
    calls, frame = _push(monkeypatch, tmp_path, speaks=None)   # older routes.profiles
    assert calls and frame["audio"]


@pytest.fixture
def account(tmp_path, monkeypatch):
    from services import paths
    def select(name):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        monkeypatch.setattr(paths, 'DB_PATH', folder / 'usage.db')
    select('first')
    return select


def test_reply_preference_is_server_side_and_account_scoped(app_client, account):
    url = '/api/tts/replies'
    assert app_client.get(url).get_json()['text_only'] is False
    for bad in ({}, {'text_only': 'false'}, {'text_only': 1}, ['on']):
        assert app_client.put(url, json=bad).status_code == 400
    assert app_client.put(url, json={'text_only': True}).status_code == 200
    account('second')
    assert app_client.get(url).get_json()['text_only'] is False
    account('first')
    assert app_client.application.test_client().get(url).get_json()['text_only'] is True


@pytest.mark.parametrize('message', ['Hello there', '__session_start__', 'go to sleep', 'wake up'])
def test_text_only_never_starts_speech(app_client, account, monkeypatch, tts_calls, message):
    assert app_client.put('/api/tts/replies', json={'text_only': True}).status_code == 200
    ev = _stream(app_client, monkeypatch, speaks=True, message=message,
                 reply='The meeting starts at eleven. Here is your agenda for the day.')
    assert 'text_done' in _types(ev) and 'no_audio' in _types(ev)
    assert not {'audio', 'tts_error', 'audio_chunk'}.intersection(_types(ev))
    assert tts_calls == []


def test_spoken_switch_both_ways_is_itself_silent(app_client, account, monkeypatch, tts_calls):
    for message, enabled in [('turn off voice', True), ('turn the voice off', True),
                             ('voice off', True), ('be quiet, just write', True),
                             ('replies as text only', True),
                             ('voice back on', False)]:
        ev = _stream(app_client, monkeypatch, speaks=True, message=message, reply='Gateway reply')
        assert app_client.application.test_client().get('/api/tts/replies').get_json()['text_only'] is enabled
        assert 'no_audio' in _types(ev) and not tts_calls
        assert len([e for e in ev if e.get('type') == 'text_done' and e['response']]) == 1
    _stream(app_client, monkeypatch, speaks=True, message='Tell me more', reply=GREETING)
    assert tts_calls


def test_text_only_plain_json_and_direct_audio(app_client, account, monkeypatch, tts_calls):
    assert app_client.put('/api/tts/replies', json={'text_only': True}).status_code == 200
    monkeypatch.setattr(conv, 'gateway_manager', _Gateway(GREETING))
    r = app_client.post('/api/conversation', json={'message': 'hello there'}).get_json()
    assert GREETING in r['response'] and not r.get('audio')
    assert app_client.post('/api/tts/generate', json={'text': 'test', 'purpose': 'reply'}).status_code == 409
    assert not tts_calls


def test_settings_change_during_agent_turn(app_client, account, monkeypatch, tts_calls):
    class Switch(_Gateway):
        def stream_to_queue(self, *args, **kwargs):
            client = app_client.application.test_client()
            r = client.put('/api/tts/replies', json={'text_only': self.reply == 'Text only.'})
            assert r.status_code == 200
            super().stream_to_queue(*args, **kwargs)

    for line in ('Text only.', 'Voice replies are back on.'):
        monkeypatch.setattr(conv, 'gateway_manager', Switch(line))
        r = app_client.post('/api/conversation?stream=1', json={'message': 'change reply preference'})
        frames = [json.loads(x) for x in r.get_data(as_text=True).splitlines() if x]
        assert any(e.get('response') == line for e in frames)
        assert 'no_audio' in _types(frames) and not tts_calls


def test_text_only_interject_and_markup(app_client, account, monkeypatch, tts_calls):
    result = app_client.post('/api/conversation/interject', json={'message': 'Turn the voice off.'})
    assert result.get_json()['text_only'] is True
    def forbidden(*args, **kwargs):
        raise AssertionError('speech provider reached')
    monkeypatch.setattr(conv, 'get_provider', forbidden)
    ev = _stream(app_client, monkeypatch, speaks=True, message='Please read this',
                 reply='[voice:autumn]Hello there.[/voice]', pcm_stream=True)
    assert 'no_audio' in _types(ev) and not tts_calls


@pytest.mark.parametrize('message', ['Just write.', 'text only', 'Please just write', 'What does voice off mean?'])
def test_normal_answers_reach_gateway(app_client, account, monkeypatch, tts_calls, message):
    ev = _stream(app_client, monkeypatch, speaks=True, message=message, reply=GREETING)
    assert any(e.get('response') == GREETING for e in ev)
    assert not app_client.get('/api/tts/replies').json['text_only']


def test_text_only_allows_audio_files(app_client, account, monkeypatch, tmp_path):
    from flask import Flask
    from routes import voice_tool
    from services import voice_markup, tts
    import tts_providers
    calls = []
    wav = voice_markup._make_wav(b'\x10\x00' * 2400, rate=24000)

    class Provider:
        def get_info(self):
            return {'provider_id': 'supertonic', 'audio_format': 'wav'}

        def generate_speech(self, **kwargs):
            calls.append(kwargs['text'])
            return wav

        def is_available(self):
            return True

    for module in (conv, tts, tts_providers):
        monkeypatch.setattr(module, 'get_provider', lambda *a, **kw: Provider())
    monkeypatch.setattr(voice_tool, 'UPLOADS_DIR', tmp_path)
    monkeypatch.setattr(voice_tool, '_profile_voice', lambda: {'provider': 'supertonic', 'voice': 'M1'})
    monkeypatch.setattr(voice_tool, '_encode_mp3', lambda audio: audio)
    monkeypatch.setattr(voice_tool, '_story_links', lambda filename: {})
    app = Flask(__name__)
    app.register_blueprint(voice_tool.voice_tool_bp)
    assert app_client.put('/api/tts/replies', json={'text_only': True}).status_code == 200
    clip = {'provider': 'supertonic', 'text': 'Clip.'}
    assert app_client.post('/api/tts/generate', json=dict(clip, purpose='reply')).status_code == 409
    assert calls == []
    assert app_client.post('/api/tts/generate', json=clip).data == wav
    story = app.test_client().post('/api/tts/story', json={'segments': [{'text': 'Story.'}]})
    assert story.status_code == 200 and story.json['duration_ms'] > 0
    assert (tmp_path / voice_tool.STORIES_DIR_NAME / story.json['filename']).read_bytes().startswith(b'RIFF')
    import base64
    preview = app_client.post('/api/tts/preview', json=dict(clip, text='Preview.'))
    assert base64.b64decode(preview.json['audio_b64']) == wav
    assert calls == ['Clip.', 'Story.', 'Preview.']

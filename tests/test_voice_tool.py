"""Voices as an agent tool (services/voice_markup.py, services/voice_tool_state.py,
routes/voice_tool.py) — markup split, fallback, stitching, policy, mlx grants."""
import base64
import struct

import pytest

from services import voice_markup as vm


def _wav(n_samples=2400, rate=24000, val=1):
    pcm = struct.pack('<h', val) * n_samples
    return vm._make_wav(pcm, rate=rate)


# ── markup ───────────────────────────────────────────────────────────────────

def test_split_carries_open_voice_across_chunks():
    s = vm.VoiceMarkupState()
    assert s.split('Hello. [voice:el-cowboy-bob]Howdy.') == [(None, 'Hello. '), ('el-cowboy-bob', 'Howdy.')]
    assert s.active
    assert s.split('Still him. [/voice] Me again.') == [('el-cowboy-bob', 'Still him. '), (None, ' Me again.')]
    assert not s.active


def test_split_switch_without_close_and_case_insensitive():
    s = vm.VoiceMarkupState()
    segs = s.split('[voice:a]one[VOICE: b ]two[/Voice]three')
    assert segs == [('a', 'one'), ('b', 'two'), (None, 'three')]


def test_strip_markup_keeps_words_and_other_tags():
    assert vm.strip_markup('a [voice:x]b[/voice] c [SLEEP]') == 'a b c [SLEEP]'
    assert not vm.has_markup('[MOOD:happy] hi')


def test_clean_for_tts_strips_or_keeps_voice_tags():
    from routes.conversation import clean_for_tts
    assert 'voice' not in clean_for_tts('Hi [voice:el-bob]there[/voice] friend.')
    kept = clean_for_tts('**Hi** [voice:el-bob]there[/voice] friend.', keep_voice_tags=True)
    assert '[voice:el-bob]' in kept and '[/voice]' in kept and '**' not in kept


# ── stitching ────────────────────────────────────────────────────────────────

def test_stitch_wavs_with_gap():
    out = vm.stitch([_wav(24000), _wav(24000)], gap_ms=500)
    assert vm.wav_duration_ms(out) == 2500


# ── render + fallback ────────────────────────────────────────────────────────

def test_unknown_voice_falls_back_to_profile_voice_and_is_reported(monkeypatch):
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: [])
    calls = []

    def default_gen(t):
        calls.append(t)
        return base64.b64encode(_wav()).decode()

    ev = []
    b64 = vm.render_segments([(None, 'Narrator.'), ('no-such-voice', 'Bad.')],
                             default_provider='supertonic', default_voice='M1',
                             default_generate=default_gen, events=ev)
    assert b64 and calls == ['Narrator.', 'Bad.']
    assert ev[1]['fallback'] is True and 'not on any working provider' in ev[1]['reason']


def test_known_voice_uses_its_engine(monkeypatch):
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: [
        {'provider': 'supertonic', 'free': True, 'usable': True, 'reason': '',
         'voices': [{'id': 'F2', 'name': 'F2', 'cloned': False}]}])
    seen = []
    monkeypatch.setattr(vm, 'speak_one', lambda p, v, t: seen.append((p, v, t)) or _wav())
    ev = []
    b64 = vm.render_segments([('f2', 'Hi.')], default_provider='qwen3-mlx', default_voice='x',
                             default_generate=lambda t: None, events=ev)
    assert b64 and seen == [('supertonic', 'F2', 'Hi.')] and ev[0]['fallback'] is False


def test_failing_voice_falls_back(monkeypatch):
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: [
        {'provider': 'supertonic', 'free': True, 'usable': True, 'reason': '',
         'voices': [{'id': 'F2', 'name': 'F2', 'cloned': False}]}])

    def boom(p, v, t):
        raise RuntimeError('host down')
    monkeypatch.setattr(vm, 'speak_one', boom)
    ev = []
    b64 = vm.render_segments([('F2', 'Hi.')], default_provider='groq', default_voice='autumn',
                             default_generate=lambda t: base64.b64encode(_wav()).decode(), events=ev)
    assert b64 and ev[0]['fallback'] and 'host down' in ev[0]['reason']


def test_resolve_prefers_profile_engine_then_free(monkeypatch):
    cat = [
        {'provider': 'qwen3', 'free': False, 'usable': True, 'reason': '',
         'voices': [{'id': 'Vivian', 'name': 'Vivian', 'cloned': False}]},
        {'provider': 'qwen3-mlx', 'free': True, 'usable': True, 'reason': '',
         'voices': [{'id': 'vivian', 'name': 'vivian', 'cloned': False}]},
    ]
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: cat)
    assert vm.resolve_voice('Vivian')[:2] == ('qwen3-mlx', 'vivian')
    assert vm.resolve_voice('Vivian', prefer_provider='qwen3')[:2] == ('qwen3', 'Vivian')
    assert vm.resolve_voice('qwen3/vivian')[:2] == ('qwen3', 'Vivian')


def test_unusable_provider_is_named(monkeypatch):
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: [
        {'provider': 'resemble', 'free': False, 'usable': False, 'reason': 'recent auth/credit failure: 401',
         'voices': [{'id': 'Luma', 'name': 'Luma', 'cloned': False}]}])
    pid, vid, why = vm.resolve_voice('Luma')
    assert pid is None and '401' in why


# ── policy ───────────────────────────────────────────────────────────────────

class _P:
    def __init__(self, ok=True):
        self.ok = ok

    def is_available(self):
        return self.ok


def test_cost_policy(monkeypatch):
    import tts_providers
    monkeypatch.setattr(tts_providers, 'get_provider', lambda pid: _P())
    monkeypatch.delenv('VOICE_TOOL_PAID_PROVIDERS', raising=False)
    monkeypatch.delenv('VOICE_TOOL_MAX_COST_PER_MIN', raising=False)
    free = vm._provider_entry({'provider_id': 'supertonic', 'status': 'active', 'cost_per_minute': 0.0, 'voices': ['M1']})
    cheap = vm._provider_entry({'provider_id': 'qwen3', 'status': 'active', 'cost_per_minute': 0.003, 'voices': ['Vivian']})
    dear = vm._provider_entry({'provider_id': 'elevenlabs', 'status': 'active', 'cost_per_minute': 0.3, 'voices': ['x']})
    assert free['usable'] and free['free']
    assert cheap['usable'] and not cheap['free']
    assert not dear['usable'] and 'VOICE_TOOL_PAID_PROVIDERS' in dear['reason']
    monkeypatch.setenv('VOICE_TOOL_PAID_PROVIDERS', 'elevenlabs')
    assert vm._provider_entry({'provider_id': 'elevenlabs', 'status': 'active', 'cost_per_minute': 0.3, 'voices': ['x']})['usable']


def test_recent_4xx_makes_provider_unusable(monkeypatch):
    import tts_providers
    monkeypatch.setattr(tts_providers, 'get_provider', lambda pid: _P())
    vm.note_provider_failure('hume-test', 'TTS error 401: out of credits')
    e = vm._provider_entry({'provider_id': 'hume-test', 'status': 'active', 'cost_per_minute': 0.0, 'voices': []})
    assert not e['usable'] and '401' in e['reason']


# ── qwen3-mlx grants / deny ─────────────────────────────────────────────────

def test_mlx_owner_grant_extends_allow_list_but_never_a_deny(monkeypatch, tmp_path):
    import tts_providers.qwen3_mlx_provider as mlx
    import services.voice_tool_state as vts
    monkeypatch.setattr(vts, '_state_path', lambda: tmp_path / 'state.json')
    monkeypatch.setenv('QWEN_MLX_TTS_VOICES', 'el-chadwitch')
    monkeypatch.setenv('QWEN_MLX_TTS_DENY_PREFIXES', 'el-mike,initech')
    assert mlx.voice_allowed('el-chadwitch')
    assert not mlx.voice_allowed('el-cowboy-bob')
    vts._save_state({'sticky': None, 'history': [], 'mlx_granted': ['el-cowboy-bob', 'el-mike-x']})
    assert mlx.voice_allowed('el-cowboy-bob')
    assert not mlx.voice_allowed('el-mike-x')          # deny wins over a grant
    monkeypatch.setattr(mlx, 'served_voices', lambda: ['el-timmy', 'bob-local-mc', 'initech-chloe'])
    assert mlx.tool_voice_ok('el-timmy')                # stock voice, served
    assert not mlx.tool_voice_ok('bob-local-mc')        # personal clone, not a tool voice
    assert not mlx.tool_voice_ok('initech-chloe')      # denied


def test_slow_voice_misses_live_budget_and_falls_back_in_order(monkeypatch):
    import time as _t
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: [
        {'provider': 'qwen3-gpu', 'free': True, 'usable': True, 'reason': '',
         'voices': [{'id': 'slow', 'name': 'slow', 'cloned': True},
                    {'id': 'fast', 'name': 'fast', 'cloned': True}]}])

    def speak(p, v, t):
        if v == 'slow':
            _t.sleep(1.5)
        return _wav(2400 if v == 'fast' else 4800)
    monkeypatch.setattr(vm, 'speak_one', speak)
    ev = []
    t0 = _t.monotonic()
    b64 = vm.render_segments([('fast', 'a'), ('slow', 'b'), (None, 'c')], default_provider='supertonic',
                             default_voice='M1', default_generate=lambda t: base64.b64encode(_wav(240)).decode(),
                             events=ev, budget_s=0.5)
    assert _t.monotonic() - t0 < 1.4
    assert [e['voice'] for e in ev] == ['fast', 'slow', None]
    assert not ev[0]['fallback'] and ev[1]['fallback'] and 'budget' in ev[1]['reason']
    assert b64


def test_story_budget_none_waits_for_slow_voice(monkeypatch):
    import time as _t
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: [
        {'provider': 'qwen3-gpu', 'free': True, 'usable': True, 'reason': '',
         'voices': [{'id': 'slow', 'name': 'slow', 'cloned': True}]}])
    monkeypatch.setattr(vm, 'speak_one', lambda p, v, t: (_t.sleep(0.6), _wav())[1])
    ev = []
    vm.render_segments([('slow', 'b')], default_provider='x', default_voice='y',
                       default_generate=lambda t: None, events=ev, budget_s=None)
    assert ev[0]['fallback'] is False and ev[0]['provider'] == 'qwen3-gpu'


def test_cast_names_resolve_like_the_discord_bot(monkeypatch):
    cat = [{'provider': 'qwen3-mlx', 'free': True, 'usable': True, 'reason': '',
            'voices': [{'id': 'el-cowboy-bob', 'name': 'el-cowboy-bob', 'cloned': False},
                       {'id': 'el-movie-voice', 'name': 'el-movie-voice', 'cloned': False}]}]
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: cat)
    assert vm.resolve_voice('cowboy')[:2] == ('qwen3-mlx', 'el-cowboy-bob')
    assert vm.resolve_voice('Movie Guy')[:2] == ('qwen3-mlx', 'el-movie-voice')
    assert vm.resolve_voice('grandma')[0] is None          # cast member whose voice is not here
    assert {c['name'] for c in vm.cast_for(cat)} == {'cowboy', 'narrator'}
    assert all(c['voice'] not in ('piguy-real', 'mcleod') for c in vm.CAST)


def test_segment_timing_lines_are_written(monkeypatch, tmp_path):
    import json as _json
    import services.paths as sp
    monkeypatch.setattr(sp, 'RUNTIME_DIR', tmp_path)
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: [
        {'provider': 'supertonic', 'free': True, 'usable': True, 'reason': '',
         'voices': [{'id': 'F2', 'name': 'F2', 'cloned': False}]}])
    monkeypatch.setattr(vm, 'speak_one', lambda p, v, t: _wav())
    vm.render_segments([('F2', 'a'), (None, 'b'), ('bogus', 'c')], default_provider='supertonic',
                       default_voice='M1', default_generate=lambda t: base64.b64encode(_wav()).decode())
    files = list((tmp_path / 'voice-tool').glob('timing-*.jsonl'))
    rows = [_json.loads(l) for l in files[0].read_text().splitlines()]
    assert [r['seg'] for r in rows] == [0, 1, 2]
    assert rows[0]['provider'] == 'supertonic' and rows[2]['fallback'] is True
    assert all('gen_ms' in r and 'queue_ms' in r for r in rows)


def test_mlx_hosts_ordered_by_measured_latency(monkeypatch):
    import tts_providers.qwen3_mlx_provider as mlx
    monkeypatch.setattr(mlx, 'stream_hosts', lambda: [('http://globex', 6000), ('http://fred', 6000)])
    monkeypatch.setattr(mlx, 'is_demoted', lambda b: False)
    monkeypatch.setattr(mlx, 'check_health', lambda b: {'state': 'ok', 'voices': ['v']})
    monkeypatch.setattr(mlx, '_LAT', {'http://globex': 2500.0, 'http://fred': 400.0})
    p = mlx.Qwen3MlxProvider.__new__(mlx.Qwen3MlxProvider)
    assert [h for h, _ in p._hosts_for('v')] == ['http://fred', 'http://globex']
    mlx._LAT.clear()
    assert [h for h, _ in p._hosts_for('v')] == ['http://globex', 'http://fred']   # unmeasured = list order


def test_mlx_inflight_request_spreads_to_other_host(monkeypatch):
    import tts_providers.qwen3_mlx_provider as mlx
    monkeypatch.setattr(mlx, 'stream_hosts', lambda: [('http://globex', 6000), ('http://fred', 6000)])
    monkeypatch.setattr(mlx, 'is_demoted', lambda b: False)
    monkeypatch.setattr(mlx, 'check_health', lambda b: {'state': 'ok', 'voices': ['v']})
    monkeypatch.setattr(mlx, '_LAT', {'http://globex': 300.0, 'http://fred': 700.0})
    monkeypatch.setattr(mlx, '_HOST_INFLIGHT', {'http://globex': 1})
    p = mlx.Qwen3MlxProvider.__new__(mlx.Qwen3MlxProvider)
    assert [h for h, _ in p._hosts_for('v')][0] == 'http://fred'


def test_grant_never_unlocks_a_persona_voice(monkeypatch, tmp_path):
    import services.paths as sp
    import services.voice_tool_state as vts
    import tts_providers.qwen3_mlx_provider as mlx
    monkeypatch.setattr(sp, 'RUNTIME_DIR', tmp_path)
    monkeypatch.setenv('QWEN_MLX_TTS_VOICES', 'el-chadwitch')
    monkeypatch.delenv('QWEN_MLX_TTS_DENY_PREFIXES', raising=False)
    vts._save_state({'sticky': None, 'history': [], 'mlx_granted': ['foam-enforcer', 'el-hope']})
    assert mlx.voice_allowed('el-hope')
    assert not mlx.voice_allowed('foam-enforcer')       # hand-added grant to a persona: refused
    (tmp_path / 'db').mkdir()
    assert vts._state_path() == tmp_path / 'db' / 'voice-tool' / 'state.json'


def test_slots_one_per_host(monkeypatch):
    import tts_providers.qwen3_mlx_provider as mlx
    slots = mlx._HostSlots()
    monkeypatch.setattr(mlx, 'stream_hosts', lambda: [('http://globex', 6000)])
    assert slots.acquire(timeout=0.1) and not slots.acquire(timeout=0.1)
    monkeypatch.setattr(mlx, 'stream_hosts', lambda: [('http://globex', 6000), ('http://fred', 6000)])
    assert slots.acquire(timeout=0.1) and not slots.acquire(timeout=0.1)
    slots.release(); slots.release()


def test_slots_are_fifo(monkeypatch):
    import threading, time as _t
    import tts_providers.qwen3_mlx_provider as mlx
    monkeypatch.setattr(mlx, 'stream_hosts', lambda: [('http://globex', 6000)])
    slots = mlx._HostSlots()
    assert slots.acquire(timeout=1)
    got = []
    def w(i):
        assert slots.acquire(timeout=5); got.append(i); _t.sleep(0.02); slots.release()
    ts = []
    for i in range(4):
        t = threading.Thread(target=w, args=(i,)); t.start(); ts.append(t); _t.sleep(0.05)
    slots.release()
    for t in ts:
        t.join()
    assert got == [0, 1, 2, 3]


def test_resolve_voice_provider_plus_cast_alias_and_active_override(monkeypatch):
    import services.voice_markup as vm
    fake_cat = [
        {'provider': 'qwen3-mlx', 'free': True, 'usable': True, 'reason': '',
         'voices': [{'id': 'el-cowboy-bob', 'name': 'el-cowboy-bob', 'cloned': False}]},
        {'provider': 'supertonic', 'free': True, 'usable': True, 'reason': '',
         'voices': [{'id': 'F2', 'name': 'F2', 'cloned': False}]},
        {'provider': 'groq', 'free': False, 'usable': False, 'reason': 'paid',
         'voices': [{'id': 'troy', 'name': 'troy', 'cloned': False}]},
    ]
    monkeypatch.setattr(vm, 'agent_voice_catalog', lambda refresh=False: fake_cat)
    # Provider + cast alias resolves cleanly even when UI selected groq
    assert vm.resolve_voice('qwen3-mlx/cowboy', prefer_provider='groq') == ('qwen3-mlx', 'el-cowboy-bob', '')
    assert vm.resolve_voice('supertonic/F2', prefer_provider='groq') == ('supertonic', 'F2', '')
    # Active profile provider is also usable when pinned
    assert vm.resolve_voice('groq/troy', prefer_provider='groq') == ('groq', 'troy', '')


def test_save_generated_audio_persists_immediately(monkeypatch, tmp_path):
    import base64
    import services.paths as sp
    import services.voice_markup as vm
    monkeypatch.setattr(sp, 'UPLOADS_DIR', tmp_path)
    wav = vm._make_wav(b'\x00\x00' * 240)
    b64 = base64.b64encode(wav).decode()
    url = vm.save_generated_audio(b64, provider='qwen3-mlx', voice='el-cowboy-bob', audio_format='wav', tag='multi')
    assert url and url.startswith('/uploads/voice-clips/') and url.endswith('.wav')
    saved = tmp_path / 'voice-clips' / url.rsplit('/', 1)[-1]
    assert saved.is_file() and saved.read_bytes() == wav


def test_local_qwen_display_name_and_private_voice_clips():
    import json
    from pathlib import Path
    import routes.static_files as sf
    cfg = json.loads((Path(__file__).resolve().parents[1] / 'tts_providers' / 'providers_config.json').read_text())
    assert cfg['providers']['qwen3-mlx']['name'] == 'Qwen3-TTS (Local)'
    assert 'voice-clips/' in sf._BUILTIN_PRIVATE_PREFIXES


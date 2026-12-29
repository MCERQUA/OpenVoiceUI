"""
Tests for OpenVoiceUI voice turnaround speed fixes:
  - Fix 2: Qwen3-MLX raw PCM chunk streaming (provider, services/tts.py,
    routes/conversation.py, _first_chunk_min_chars=30, automatic buffered fallback)
  - Fix 3: Default profile silence_timeout_ms=1400, schema fields, and
    tools/migrate_stt_silence_timeout.py dry-run/apply/rollback helper.
"""

from __future__ import annotations

import base64
import json
import queue
import re
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

RATE = 24000
REPO_ROOT = Path(__file__).resolve().parent.parent


class _StreamingPcmNode(BaseHTTPRequestHandler):
    """Fake Qwen3-MLX node that streams two PCM chunks separated by a controlled delay."""

    mode = "two_chunk_delayed"  # two_chunk_delayed | odd_split | http500 | empty
    chunk_delay_s = 0.30
    calls = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            body = json.dumps({
                "ok": True,
                "model": "fake-qwen-stream",
                "voices": ["char-a", "char-b"],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n) or b"{}")
        type(self).calls.append((self.path, body, dict(self.headers)))
        if self.mode == "http500":
            self.send_response(500)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"boom")
            return
        if self.mode == "empty":
            self.send_response(200)
            self.send_header("Content-Type", "audio/pcm")
            self.send_header("X-Sample-Rate", str(RATE))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        # 0.25s per chunk = 6000 samples = 12000 bytes (> 200ms first chunk threshold)
        c1 = struct.pack("<h", 1200) * (RATE // 4)
        c2 = struct.pack("<h", -1200) * (RATE // 4)
        self.send_response(200)
        self.send_header("Content-Type", "audio/pcm")
        self.send_header("X-Sample-Rate", str(RATE))
        self.send_header("Content-Length", str(len(c1) + len(c2)))
        self.end_headers()

        if self.mode == "odd_split":
            # Split across an odd byte boundary to verify int16 alignment carry-over
            self.wfile.write(c1[:-1])
            self.wfile.flush()
            time.sleep(0.03)
            self.wfile.write(c1[-1:] + c2)
            self.wfile.flush()
        else:
            self.wfile.write(c1)
            self.wfile.flush()
            time.sleep(self.chunk_delay_s)
            self.wfile.write(c2)
            self.wfile.flush()


@pytest.fixture
def stream_node(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _StreamingPcmNode)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    _StreamingPcmNode.mode = "two_chunk_delayed"
    _StreamingPcmNode.chunk_delay_s = 0.30
    _StreamingPcmNode.calls = []
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setenv("QWEN_MLX_TTS_URL", url)
    monkeypatch.delenv("QWEN_MLX_TTS_URLS", raising=False)
    monkeypatch.setenv("QWEN_MLX_TTS_VOICES", "char-a,char-b")
    monkeypatch.setenv("QWEN_MLX_STREAM_PCM", "1")
    from tts_providers import qwen3_mlx_provider as m
    m.reset_state()
    yield url
    srv.shutdown()
    m.reset_state()


# ── Fix 2A: Provider raw PCM chunk streaming ─────────────────────────────────

def test_qwen3_mlx_stream_speech_yields_first_chunk_before_sentence_finishes(stream_node):
    """Chunk 0 must arrive immediately (~<150ms), NOT after the 300ms second chunk."""
    from tts_providers.qwen3_mlx_provider import Qwen3MlxProvider

    p = Qwen3MlxProvider()
    t0 = time.monotonic()
    arrivals = []
    for pcm, rate in p.stream_speech("Sure thing, let me pull that right up for you.", voice="char-a"):
        arrivals.append((time.monotonic() - t0, len(pcm), rate))

    assert len(arrivals) >= 2, f"expected >=2 streamed chunks, got {arrivals}"
    first_t = arrivals[0][0]
    last_t = arrivals[-1][0]
    # First chunk arrives well before the 300ms delay completes
    assert first_t < 0.20, f"first PCM chunk was buffered ({first_t:.3f}s)"
    assert last_t >= 0.25, f"expected second chunk after server delay ({last_t:.3f}s)"
    assert all(r == RATE for _, _, r in arrivals)
    assert all(n % 2 == 0 for _, n, _ in arrivals)
    total_bytes = sum(n for _, n, _ in arrivals)
    assert total_bytes == 2 * (RATE // 4) * 2


def test_qwen3_mlx_stream_speech_preserves_int16_alignment_on_odd_tcp_reads(stream_node):
    """An odd-byte TCP read boundary must never corrupt s16le sample alignment."""
    from tts_providers.qwen3_mlx_provider import Qwen3MlxProvider

    _StreamingPcmNode.mode = "odd_split"
    p = Qwen3MlxProvider()
    chunks = list(p.stream_speech("Checking alignment across odd socket reads now.", voice="char-a"))
    assert len(chunks) >= 2
    assert all(len(pcm) % 2 == 0 for pcm, _ in chunks)
    combined = b"".join(pcm for pcm, _ in chunks)
    expected = (struct.pack("<h", 1200) * (RATE // 4)) + (struct.pack("<h", -1200) * (RATE // 4))
    assert combined == expected


def test_qwen3_mlx_stream_speech_releases_inflight_lock_on_early_close(stream_node):
    """Closing the generator after chunk 0 must still release _INFLIGHT."""
    from tts_providers import qwen3_mlx_provider as m
    from tts_providers.qwen3_mlx_provider import Qwen3MlxProvider

    p = Qwen3MlxProvider()
    gen = p.stream_speech("First chunk only then caller disconnects.", voice="char-a")
    first_pcm, rate = next(gen)
    assert len(first_pcm) > 0 and rate == RATE
    gen.close()
    # Semaphore must be free immediately
    assert m._INFLIGHT.acquire(blocking=False) is True
    m._INFLIGHT.release()


def test_stream_tts_chunks_falls_back_to_buffered_when_stream_fails_before_first_chunk(stream_node, monkeypatch):
    """If streaming fails before chunk 0, services.tts must fall back to buffered WAV (zero silence)."""
    import services.tts as tts

    _StreamingPcmNode.mode = "http500"
    monkeypatch.setattr(tts.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        tts,
        "generate_tts_b64",
        lambda text, voice=None, tts_provider='groq', fallback_state=None, **kw:
            base64.b64encode(b"RIFFfallback-wav").decode("utf-8"),
    )
    chunks = list(tts.stream_tts_chunks("Fallback test sentence.", voice="char-a", tts_provider="qwen3-mlx"))
    assert len(chunks) == 1
    assert chunks[0]["audio_format"] is None
    assert base64.b64decode(chunks[0]["audio"]) == b"RIFFfallback-wav"


def test_stream_tts_chunks_respects_kill_switch_env(stream_node, monkeypatch):
    """QWEN_MLX_STREAM_PCM=0 cleanly disables PCM streaming and uses buffered WAV."""
    import services.tts as tts

    monkeypatch.setenv("QWEN_MLX_STREAM_PCM", "0")
    assert tts.is_pcm_stream_enabled() is False
    called_buffered = []
    monkeypatch.setattr(
        tts,
        "generate_tts_b64",
        lambda text, **kw: (called_buffered.append(text), base64.b64encode(b"RIFFbuf").decode())[1],
    )
    chunks = list(tts.stream_tts_chunks("Kill switch test sentence.", voice="char-a", tts_provider="qwen3-mlx"))
    assert len(called_buffered) == 1
    assert len(chunks) == 1
    assert chunks[0]["audio_format"] is None


# ── Fix 2B: _first_chunk_min_chars = 30 & streaming drain ────────────────────

def test_conversation_first_chunk_min_chars_default_is_30():
    """First spoken chunk cap in routes/conversation.py must default to 30 chars (down from 60)."""
    import os
    conv_path = Path(os.getenv("CONV_SRC", str(REPO_ROOT / "routes" / "conversation.py")))
    src = conv_path.read_text(encoding="utf-8")
    m = re.search(r"TTS_FIRST_CHUNK_MIN_CHARS['\"],\s*['\"](\d+)['\"]", src)
    assert m is not None, "_first_chunk_min_chars must be configurable via TTS_FIRST_CHUNK_MIN_CHARS"
    val = int(m.group(1))
    assert val <= 35, f"_first_chunk_min_chars default regressed to {val} (expected 30)"
    assert val == 30

    from routes.conversation import extract_tts_sentence
    # A 31-char opening sentence must extract immediately at min_len=30 (failed under old 60!)
    s, rem = extract_tts_sentence("Sure thing, let me check that. Then I will update the sheet.", min_len=val)
    assert s == "Sure thing, let me check that."
    assert rem == "Then I will update the sheet."


def test_drain_pending_tts_on_exit_handles_streaming_pcm_entries():
    """Exit flush must deliver queued PCM chunks from streaming entries without dropping."""
    from routes.conversation import drain_pending_tts_on_exit

    done = threading.Event()
    sq: queue.Queue = queue.Queue()
    sq.put({"audio": "cGNtMQ==", "audio_format": "pcm_s16le", "sample_rate": 24000})
    sq.put({"audio": "cGNtMg==", "audio_format": "pcm_s16le", "sample_rate": 24000})
    done.set()

    seen = []

    def _audio_fn(b64, idx, fmt=None, sample_rate=None):
        seen.append((b64, idx, fmt, sample_rate))
        return f"pcm:{b64}:{fmt}:{sample_rate}"

    events, dropped = drain_pending_tts_on_exit(
        [(done, {"streaming": True, "stream_chunks": sq, "error": None})],
        chunks_sent=0,
        audio_event_fn=_audio_fn,
        error_event_fn=lambda e: f"err:{e}",
        cap_seconds=2,
    )
    assert dropped == 0
    assert events == ["pcm:cGNtMQ==:pcm_s16le:24000", "pcm:cGNtMg==:pcm_s16le:24000"]


# ── Fix 3: Default profile, schema fields & migration helper ─────────────────

def test_default_profile_silence_timeout_and_new_schema_fields():
    """profiles/default.json must wait for 3.5 s of quiet (1400 cut people off in the middle of a sentence) and pass schema."""
    from profiles.manager import ProfileManager

    default_path = REPO_ROOT / "profiles" / "default.json"
    data = json.loads(default_path.read_text(encoding="utf-8"))
    silence_ms = data["stt"]["silence_timeout_ms"]
    assert silence_ms == 3500, f"default.json silence_timeout_ms is {silence_ms}"

    # Validate new rollback/tuning fields pass JSON schema validation
    pm = ProfileManager(profiles_dir=REPO_ROOT / "profiles")
    test_profile = json.loads(json.dumps(data))
    test_profile["id"] = "speed-tuning-test"
    test_profile["stt"]["accumulation_delay_ms"] = 700
    test_profile["stt"]["tts_echo_cooldown_ms"] = 600
    test_profile["conversation"]["parallel_call_start"] = True
    test_profile["voice"]["pcm_stream"] = True
    errors = pm.validate_profile(test_profile)
    assert errors == [], f"Schema rejected new voice-speed profile fields: {errors}"


def test_migrate_stt_silence_timeout_dry_run_apply_and_rollback(tmp_path):
    """Migration helper must be dry-run by default, preserve custom values, back up, and roll back."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "migrate_stt_silence_timeout",
        REPO_ROOT / "tools" / "migrate_stt_silence_timeout.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Create two mock tenant directories
    t1_dir = tmp_path / "tenant-legacy" / "openvoiceui" / "profiles"
    t2_dir = tmp_path / "tenant-custom" / "openvoiceui" / "profiles"
    t1_dir.mkdir(parents=True)
    t2_dir.mkdir(parents=True)

    p1 = t1_dir / "default.json"
    p2 = t2_dir / "default.json"
    p1.write_text(json.dumps({"id": "default", "stt": {"provider": "webspeech", "silence_timeout_ms": 3500}}))
    p2.write_text(json.dumps({"id": "default", "stt": {"provider": "webspeech", "silence_timeout_ms": 5000}}))

    # 1. Dry run touches nothing
    dry = mod.migrate_profiles(tmp_path, apply=False)
    assert dry["scanned"] == 2
    assert dry["matched"] == 1
    assert dry["updated"] == 0
    assert dry["skipped_custom"] == 1
    assert json.loads(p1.read_text())["stt"]["silence_timeout_ms"] == 3500

    # 2. Apply updates only 3500 -> 1400, leaves 5000 untouched, writes backup
    applied = mod.migrate_profiles(tmp_path, apply=True, stamp="20261221T080000Z")
    assert applied["updated"] == 1
    assert json.loads(p1.read_text())["stt"]["silence_timeout_ms"] == 1400
    assert json.loads(p2.read_text())["stt"]["silence_timeout_ms"] == 5000
    bak = t1_dir / "default.json.bak-20261221T080000Z"
    assert bak.is_file()
    assert json.loads(bak.read_text())["stt"]["silence_timeout_ms"] == 3500

    # 3. Rollback restores original 3500 without deleting backup
    rb = mod.rollback_profiles(tmp_path, "20261221T080000Z")
    assert rb["restored_count"] == 1
    assert json.loads(p1.read_text())["stt"]["silence_timeout_ms"] == 3500
    assert bak.is_file()


def test_migrate_stt_silence_timeout_uses_neutral_example_paths():
    """Public repo hygiene: helper CLI help/usage must use neutral path examples."""
    src = (REPO_ROOT / "tools" / "migrate_stt_silence_timeout.py").read_text(encoding="utf-8")
    assert "/path/to/clients" in src
    assert "<clients-root>" in src
    assert ("/mnt/" + "clients") not in src


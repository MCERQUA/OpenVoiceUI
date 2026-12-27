"""Tests for chunking in server.py.

fastapi / onnx_asr may be missing here, so small stand-ins are put into
sys.modules before server.py is loaded. The model is a fake whose
recognize() returns a text naming the file it was given, so the order
and joining of pieces can be checked without a real model.

The 150 s files are generated and split only once (cached) to keep the
run fast and light on disk.
"""
import array
import importlib.util
import logging
import math
import os
import shutil
import sys
import tempfile
import types
import wave
from pathlib import Path

import pytest

logging.disable(logging.CRITICAL)


# --- stand-ins for fastapi / onnx_asr -------------------------------------

class FakeModel:
    def __init__(self, fail_on_call=None):
        self.calls = []
        self.fail_on_call = fail_on_call

    def recognize(self, path):
        self.calls.append(path)
        if self.fail_on_call is not None and len(self.calls) == self.fail_on_call:
            raise RuntimeError("boom on piece %d" % len(self.calls))
        base = os.path.basename(path)
        if base.startswith("chunk_"):
            return "part-%s" % base
        return "single"


_FAKE = {"model": None}


class _HTTPException(Exception):
    def __init__(self, status_code, detail=None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class _FastAPI:
    def __init__(self, *args, **kwargs):
        pass

    def on_event(self, *args, **kwargs):
        return lambda fn: fn

    def get(self, *args, **kwargs):
        return lambda fn: fn

    def post(self, *args, **kwargs):
        return lambda fn: fn


def _File(default=None, *args, **kwargs):
    return default


class _UploadFile:
    pass


_fastapi = types.ModuleType("fastapi")
_fastapi.FastAPI = _FastAPI
_fastapi.File = _File
_fastapi.UploadFile = _UploadFile
_fastapi.HTTPException = _HTTPException
sys.modules["fastapi"] = _fastapi

_onnx_asr = types.ModuleType("onnx_asr")
_onnx_asr.load_model = lambda model_id: _FAKE["model"] or FakeModel()
sys.modules["onnx_asr"] = _onnx_asr


def load_server(chunk_s_env=None):
    """Load a fresh copy of server.py with the given PARAKEET_CHUNK_S."""
    if chunk_s_env is None:
        os.environ.pop("PARAKEET_CHUNK_S", None)
    else:
        os.environ["PARAKEET_CHUNK_S"] = str(chunk_s_env)
    sys.modules.pop("server_under_test", None)
    spec = importlib.util.spec_from_file_location(
        "server_under_test", str(Path(__file__).parent / "server.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["server_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


# --- helpers ---------------------------------------------------------------

def make_wav(path, duration_s, silence=(), sample_rate=16000, amplitude=10000):
    """Tone at 440 Hz, with the given (start_s, end_s) ranges silenced."""
    one_sec = array.array(
        "h", [int(amplitude * math.sin(2 * math.pi * 440 * i / sample_rate))
              for i in range(sample_rate)])
    samples = one_sec * int(duration_s)
    for start_s, end_s in silence:
        lo = int(round(start_s * sample_rate))
        hi = int(round(end_s * sample_rate))
        samples[lo:hi] = array.array("h", [0] * (hi - lo))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    return path


def nframes_of(path):
    with wave.open(str(path), "rb") as wf:
        return wf.getnframes()


class FakeUpload:
    def __init__(self, data, filename="test.wav"):
        self._data = data
        self.filename = filename

    async def read(self):
        return self._data


def run_coro(coro):
    """Drive a coroutine without an event loop.

    transcribe() only awaits FakeUpload.read(), which completes
    synchronously, so stepping the coroutine with send(None) is enough.
    This also works where no event loop can be created.
    """
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


def prepare_transcribe(server, fake_model):
    _FAKE["model"] = fake_model
    server._model = None
    server._inflight = 0

    def _copy(src, dst):
        shutil.copyfile(src, dst)
        return True

    server._to_wav16k = _copy

    # Avoid a real ffprobe subprocess; the wave
    # fallback in transcribe() then supplies duration_s.
    class _NoProbe:
        @staticmethod
        def run(*args, **kwargs):
            raise FileNotFoundError("ffprobe stubbed out in tests")

    server.subprocess = _NoProbe


# Cached generation / splitting, so each expensive 150 s file is made
# and split only once for the whole run.
_split_cache = {}
_wav_cache = {}


def cached_split(name, duration_s, silence=(), sample_rate=16000, chunk_s=60):
    if name not in _split_cache:
        base = Path(tempfile.mkdtemp(prefix="chunk-test-"))
        src = make_wav(base / "in.wav", duration_s, silence=silence,
                       sample_rate=sample_rate)
        server = load_server()
        pieces = server.split_wav(str(src), str(base / "out"), chunk_s)
        _split_cache[name] = (str(src), pieces)
    return _split_cache[name]


def cached_wav_bytes(duration_s, silence=(), sample_rate=16000):
    key = (duration_s, silence, sample_rate)
    if key not in _wav_cache:
        base = Path(tempfile.mkdtemp(prefix="chunk-test-"))
        path = make_wav(base / "in.wav", duration_s, silence=silence,
                        sample_rate=sample_rate)
        with open(str(path), "rb") as f:
            _wav_cache[key] = f.read()
    return _wav_cache[key]


# --- split_wav / cut_points ------------------------------------------------

def test_30s_stays_one_piece():
    src, pieces = cached_split("tone30", 30)
    assert pieces == [src]
    assert nframes_of(src) == 30 * 16000


def test_150s_becomes_three_and_sum_and_equally_loud():
    src, pieces = cached_split("tone150", 150)
    assert len(pieces) == 3
    assert all(os.path.exists(p) for p in pieces)
    assert all(nframes_of(p) <= 60 * 16000 for p in pieces)
    # No sample lost or read twice.
    assert sum(nframes_of(p) for p in pieces) == nframes_of(src) == 150 * 16000
    # All equally loud: cut at the end of each piece.
    assert nframes_of(pieces[0]) == 60 * 16000
    assert nframes_of(pieces[1]) == 60 * 16000
    assert nframes_of(pieces[2]) == 30 * 16000


def test_cut_lies_in_silent_place():
    src, pieces = cached_split("silent150", 150, silence=[(55, 57)])
    assert len(pieces) == 3
    assert 55 * 16000 <= nframes_of(pieces[0]) <= 57 * 16000


def test_non_wav_file_one_piece_untouched():
    base = Path(tempfile.mkdtemp(prefix="chunk-test-"))
    src = base / "in.bin"
    src.write_bytes(b"not a wav file at all" * 100)
    before = src.read_bytes()
    server = load_server()
    assert server.split_wav(str(src), str(base / "out"), 60) == [str(src)]
    assert src.read_bytes() == before


def test_non_16k_wav_one_piece_untouched():
    src, pieces = cached_split("rate8000", 70, sample_rate=8000)
    assert pieces == [src]


def test_chunk_s_zero_never_cut():
    server = load_server(chunk_s_env=0)
    assert server.CHUNK_S == 0
    src, pieces = cached_split("zero70", 70, chunk_s=0)
    assert pieces == [src]
    # Also with the explicit argument on a default server.
    server = load_server()
    assert server.split_wav(src, str(Path(src).parent / "out2"), 0) == [src]
    load_server()  # restore default env for any later test


def test_cut_points_quietest_and_ties():
    server = load_server()
    energies = [100] * 750  # 150 s in 0.2 s windows
    for i in range(275, 285):  # 55.0 s .. 57.0 s silent
        energies[i] = 0
    assert server.cut_points(energies, chunk_s=60) == [57 * 16000, 117 * 16000]
    # All equally loud: cut at the end of each piece.
    assert server.cut_points([100] * 750, chunk_s=60) == [960000, 1920000]
    # Shorter than one piece: no cut.
    assert server.cut_points([100] * 150, chunk_s=60) == []


# --- transcribe ------------------------------------------------------------

def test_transcribe_joins_texts_in_order():
    server = load_server()
    fake = FakeModel()
    prepare_transcribe(server, fake)
    result = run_coro(server.transcribe(FakeUpload(cached_wav_bytes(150))))
    assert result["text"] == ("part-chunk_000.wav part-chunk_001.wav "
                              "part-chunk_002.wav")
    assert result["pieces"] == 3
    assert "elapsed_s" in result
    assert result["duration_s"] == 150.0
    assert "rtf" in result
    assert [os.path.basename(p) for p in fake.calls] == [
        "chunk_000.wav", "chunk_001.wav", "chunk_002.wav"]
    assert server._inflight == 0


def test_transcribe_short_has_no_pieces_field():
    server = load_server()
    fake = FakeModel()
    prepare_transcribe(server, fake)
    result = run_coro(server.transcribe(FakeUpload(cached_wav_bytes(30))))
    assert result["text"] == "single"
    assert "pieces" not in result
    assert server._inflight == 0


def test_transcribe_error_second_piece_500_and_inflight_zero():
    server = load_server()
    fake = FakeModel(fail_on_call=2)
    prepare_transcribe(server, fake)
    with pytest.raises(server.HTTPException) as excinfo:
        run_coro(server.transcribe(FakeUpload(cached_wav_bytes(150))))
    assert excinfo.value.status_code == 500
    assert len(fake.calls) == 2
    assert server._inflight == 0

"""Tests for remote-first transcription in server.py.

fastapi / onnx_asr may be missing here, so small stand-ins are put into
sys.modules before server.py is loaded, as in test_server_chunks.py.
The sending is behind one small function, server._post_remote, which
these tests replace outright: there are no sockets in this box. The
real _post_remote is exercised separately with a fake http.client
connection, which records the timeouts it is given.

Empty input: an empty audio upload is still 400 and no remote is asked.
PARAKEET_REMOTES=" , " parses to no remotes at all, so everything stays
exactly as before (local work only, health reports an empty list).
"""
import array
import asyncio
import http.client
import importlib.util
import logging
import math
import os
import shutil
import sys
import tempfile
import time
import types
import wave
from pathlib import Path

import pytest


# --- stand-ins for fastapi / onnx_asr -------------------------------------

class FakeModel:
    def __init__(self):
        self.calls = []

    def recognize(self, path):
        self.calls.append(path)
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

_onnx_asr = types.ModuleType("onnx_asr")
_onnx_asr.load_model = lambda model_id: _FAKE["model"] or FakeModel()


def load_server(monkeypatch, remotes=None, remote_timeout=None):
    """Load a fresh copy of server.py with the given remote env values.

    remotes=None removes PARAKEET_REMOTES; any other value (including
    "" and " , ") is set verbatim. monkeypatch restores the environment
    after the test, so a remote setting cannot leak into other tests.
    """
    if remotes is None:
        monkeypatch.delenv("PARAKEET_REMOTES", raising=False)
    else:
        monkeypatch.setenv("PARAKEET_REMOTES", remotes)
    if remote_timeout is None:
        monkeypatch.delenv("PARAKEET_REMOTE_TIMEOUT_S", raising=False)
    else:
        monkeypatch.setenv("PARAKEET_REMOTE_TIMEOUT_S", remote_timeout)
    # for this test only: test_server_chunks.py has stand-ins of its own under the same names
    monkeypatch.setitem(sys.modules, "fastapi", _fastapi)
    monkeypatch.setitem(sys.modules, "onnx_asr", _onnx_asr)
    sys.modules.pop("server_under_test", None)
    spec = importlib.util.spec_from_file_location(
        "server_under_test", str(Path(__file__).parent / "server.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["server_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


# --- helpers ---------------------------------------------------------------

class FakeUpload:
    def __init__(self, data, filename="test.wav"):
        self._data = data
        self.filename = filename

    async def read(self):
        return self._data


async def _sync_to_thread(func, /, *args, **kwargs):
    """Stand-in for asyncio.to_thread for manual coroutine driving.

    The sealed box cannot create an event loop (socketpair is denied),
    so transcribe() is stepped with send(None) like in
    test_server_chunks.py. Awaiting a real asyncio.to_thread would yield
    to a loop that does not exist; this fake runs the blocking callable
    straight away, which is enough to exercise the remote/local logic.
    The production code still calls the real asyncio.to_thread.
    """
    return func(*args, **kwargs)


def run_coro(coro):
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


def run_transcribe(server, data, filename="test.wav"):
    from unittest import mock
    with mock.patch.object(asyncio, "to_thread", _sync_to_thread):
        return run_coro(server.transcribe(FakeUpload(data, filename)))


def make_wav_bytes(duration_s=1):
    sample_rate = 16000
    samples = array.array(
        "h", [int(10000 * math.sin(2 * math.pi * 440 * i / sample_rate))
              for i in range(sample_rate * duration_s)])
    path = Path(tempfile.mkdtemp(prefix="remote-test-")) / "in.wav"
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    return path.read_bytes()


def prepare_local(server, fake):
    """Make the local path use ``fake`` and record ffmpeg conversions."""
    _FAKE["model"] = fake
    server._model = None
    server._inflight = 0
    ffmpeg_calls = []

    def _copy(src, dst):
        ffmpeg_calls.append((src, dst))
        shutil.copyfile(src, dst)
        return True

    server._to_wav16k = _copy

    class _NoProbe:
        @staticmethod
        def run(*args, **kwargs):
            raise FileNotFoundError("ffprobe stubbed out in tests")

    server.subprocess = _NoProbe
    return ffmpeg_calls


def stub_sender(server, behaviour):
    """Replace server._post_remote; behaviour(address, raw, filename)."""
    calls = []

    def fake_post_remote(address, raw, filename):
        calls.append((address, raw, filename))
        return behaviour(address, raw, filename)

    server._post_remote = fake_post_remote
    return calls


# --- parsing / empty input -------------------------------------------------

def test_parse_remotes_empty_and_comma_only(monkeypatch):
    server = load_server(monkeypatch, remotes=" , ")
    assert server._parse_remotes() == []
    assert server.REMOTES == []
    assert server._get_remotes() == []
    assert server._parse_remotes("") == []
    assert server._parse_remotes("http://a:1 , , http://b:2 ") == [
        "http://a:1", "http://b:2"]
    server = load_server(monkeypatch, remotes="")
    assert server.REMOTES == []


def test_comma_only_remotes_uses_local_way(monkeypatch):
    # " , " is no remotes at all: local work, nobody asked, empty list.
    server = load_server(monkeypatch, remotes=" , ")
    fake = FakeModel()
    ffmpeg_calls = prepare_local(server, fake)
    calls = stub_sender(server, lambda *args: {"text": "should not happen"})
    result = run_transcribe(server, make_wav_bytes())
    assert result["text"] == "single"
    assert result["by"] == "local"
    assert calls == []
    assert len(fake.calls) == 1
    assert len(ffmpeg_calls) == 1
    assert server.health()["remotes"] == []


def test_no_remotes_uses_old_way(monkeypatch):
    server = load_server(monkeypatch, remotes=None)
    fake = FakeModel()
    ffmpeg_calls = prepare_local(server, fake)
    calls = stub_sender(server, lambda *args: {"text": "should not happen"})
    result = run_transcribe(server, make_wav_bytes())
    assert result["text"] == "single"
    assert result["by"] == "local"
    assert calls == []
    assert len(fake.calls) == 1
    assert len(ffmpeg_calls) == 1
    assert server.health()["remotes"] == []


def test_empty_audio_400_and_nobody_asked(monkeypatch):
    server = load_server(monkeypatch, remotes="http://10.0.0.5:8770")
    calls = stub_sender(server, lambda *args: {"text": "should not happen"})
    with pytest.raises(server.HTTPException) as excinfo:
        run_transcribe(server, b"")
    assert excinfo.value.status_code == 400
    assert calls == []


def test_too_big_413_and_nobody_asked(monkeypatch):
    server = load_server(monkeypatch, remotes="http://10.0.0.5:8770")
    server.MAX_BYTES = 4
    calls = stub_sender(server, lambda *args: {"text": "should not happen"})
    with pytest.raises(server.HTTPException) as excinfo:
        run_transcribe(server, b"12345")
    assert excinfo.value.status_code == 413
    assert calls == []


# --- remote success / fallback ----------------------------------------------

def test_first_good_remote(monkeypatch):
    server = load_server(
        monkeypatch, remotes="http://10.0.0.5:8770,http://10.0.0.6:8770")
    fake = FakeModel()
    ffmpeg_calls = prepare_local(server, fake)
    raw = b"THE-AUDIO-BYTES"

    def behaviour(address, _raw, _filename):
        assert address == "http://10.0.0.5:8770"
        return {"text": "hello remote", "duration_s": 1.5}

    calls = stub_sender(server, behaviour)
    result = run_transcribe(server, raw)
    assert result == {"text": "hello remote", "duration_s": 1.5,
                      "by": "http://10.0.0.5:8770"}
    assert calls == [("http://10.0.0.5:8770", raw, "test.wav")]
    # No local model, no ffmpeg.
    assert fake.calls == []
    assert ffmpeg_calls == []
    health = server.health()
    assert [r["ok"] for r in health["remotes"]] == [True, None]


def test_first_fails_second_good(monkeypatch):
    server = load_server(
        monkeypatch, remotes="http://10.0.0.5:8770,http://10.0.0.6:8770")
    fake = FakeModel()
    ffmpeg_calls = prepare_local(server, fake)

    def behaviour(address, _raw, _filename):
        if address == "http://10.0.0.5:8770":
            raise ConnectionError("refused")
        return {"text": "from second"}

    calls = stub_sender(server, behaviour)
    result = run_transcribe(server, b"AUDIO")
    assert result["text"] == "from second"
    assert result["by"] == "http://10.0.0.6:8770"
    assert [c[0] for c in calls] == [
        "http://10.0.0.5:8770", "http://10.0.0.6:8770"]
    assert fake.calls == []
    assert ffmpeg_calls == []
    assert [r["ok"] for r in server.health()["remotes"]] == [False, True]


def test_timeout_failure_goes_to_next(monkeypatch):
    server = load_server(
        monkeypatch, remotes="http://10.0.0.5:8770,http://10.0.0.6:8770")
    prepare_local(server, FakeModel())

    def behaviour(address, _raw, _filename):
        if address == "http://10.0.0.5:8770":
            raise TimeoutError("too slow")
        return {"text": "second answered"}

    stub_sender(server, behaviour)
    result = run_transcribe(server, b"AUDIO")
    assert result["by"] == "http://10.0.0.6:8770"
    assert result["text"] == "second answered"


@pytest.mark.parametrize("fault", ["inside the sender", "raw"])
def test_a_remote_that_hangs_is_left_out_for_a_minute(monkeypatch, fault):
    """It takes the clip and never answers: the next clip must not wait the whole time again."""
    address = "http://10.0.0.5:8770"
    server = load_server(monkeypatch, remotes=address)
    prepare_local(server, FakeModel())

    def behaviour(_address, _raw, _filename):
        raise TimeoutError("too slow") if fault == "raw" else server._RemoteFailure("timeout")

    calls = stub_sender(server, behaviour)
    for _ in range(2):
        assert run_transcribe(server, make_wav_bytes())["by"] == "local"
    assert len(calls) == 1
    assert server.health()["remotes"][0]["ok"] is False


def test_all_fail_goes_local(monkeypatch):
    server = load_server(
        monkeypatch, remotes="http://10.0.0.5:8770,http://10.0.0.6:8770")
    fake = FakeModel()
    ffmpeg_calls = prepare_local(server, fake)

    def behaviour(address, _raw, _filename):
        if address == "http://10.0.0.5:8770":
            raise server._RemoteFailure("http_status", status=500)
        raise server._RemoteFailure("bad_json")

    stub_sender(server, behaviour)
    result = run_transcribe(server, make_wav_bytes())
    assert result["text"] == "single"
    assert result["by"] == "local"
    assert len(fake.calls) == 1
    assert len(ffmpeg_calls) == 1


def test_200_without_text_goes_to_next(monkeypatch):
    server = load_server(
        monkeypatch,
        remotes="http://a:1,http://b:2,http://c:3")
    prepare_local(server, FakeModel())

    def behaviour(address, _raw, _filename):
        if address == "http://a:1":
            return {"duration_s": 2.0}          # 200, but no text
        if address == "http://b:2":
            return {"text": 123}                # text, but not a string
        return {"text": "third"}

    stub_sender(server, behaviour)
    result = run_transcribe(server, b"AUDIO")
    assert result["text"] == "third"
    assert result["by"] == "http://c:3"


def test_http_status_failure_is_not_left_out(monkeypatch):
    server = load_server(monkeypatch, remotes="http://10.0.0.5:8770")
    prepare_local(server, FakeModel())

    def behaviour(*_args):
        raise server._RemoteFailure("http_status", status=500)

    calls = stub_sender(server, behaviour)
    run_transcribe(server, make_wav_bytes())
    run_transcribe(server, make_wav_bytes())
    # Only connect failures are left out; a 500 is asked again.
    assert len(calls) == 2
    assert server.health()["remotes"][0]["ok"] is None


# --- 60 second cooldown ------------------------------------------------------

def test_connect_failure_left_out_60s_then_asked_again(monkeypatch):
    address = "http://10.0.0.5:8770"
    server = load_server(monkeypatch, remotes=address)
    fake = FakeModel()
    prepare_local(server, fake)
    attempts = {"n": 0}

    def behaviour(_address, _raw, _filename):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ConnectionError("refused")
        return {"text": "back again"}

    calls = stub_sender(server, behaviour)
    first = run_transcribe(server, make_wav_bytes())
    assert first["by"] == "local"
    assert len(calls) == 1
    expiry = server._remote_down_until[address]
    assert 59 < expiry - time.time() < 61
    assert server.health()["remotes"][0]["ok"] is False

    # Still inside the 60 seconds: not asked again, local work instead.
    second = run_transcribe(server, make_wav_bytes())
    assert second["by"] == "local"
    assert len(calls) == 1

    # Move the expiry into the past, as 60 seconds passing would.
    server._remote_down_until[address] = time.time() - 1
    third = run_transcribe(server, make_wav_bytes())
    assert third["text"] == "back again"
    assert third["by"] == address
    assert len(calls) == 2
    assert server.health()["remotes"][0]["ok"] is True


# --- health ------------------------------------------------------------------

def test_health_reports_unknown_and_asks_nobody(monkeypatch):
    server = load_server(
        monkeypatch, remotes="http://10.0.0.5:8770,http://10.0.0.6:8770")
    calls = stub_sender(server, lambda *args: {"text": "should not happen"})
    health = server.health()
    assert health["ok"] is True
    assert [r["address"] for r in health["remotes"]] == [
        "http://10.0.0.5:8770", "http://10.0.0.6:8770"]
    assert [r["ok"] for r in health["remotes"]] == [None, None]
    assert calls == []


# --- odd file names -----------------------------------------------------------

def test_odd_filename_passed_to_sender_unchanged(monkeypatch):
    server = load_server(monkeypatch, remotes="http://10.0.0.5:8770")
    prepare_local(server, FakeModel())
    odd = 'we"ird\r\nname.wav'
    calls = stub_sender(server, lambda *args: {"text": "ok"})
    result = run_transcribe(server, b"AUDIO", filename=odd)
    assert result["by"] == "http://10.0.0.5:8770"
    assert calls[0][2] == odd


def test_multipart_body_escapes_odd_filename(monkeypatch):
    server = load_server(monkeypatch, remotes=None)
    raw = b"AUDIO\x00BYTES"
    body, content_type = server._build_multipart(
        raw, 'a"b\r\nc.wav', boundary="TESTBOUNDARY")
    assert content_type == "multipart/form-data; boundary=TESTBOUNDARY"
    assert body.startswith(b"--TESTBOUNDARY\r\n")
    assert b'name="audio"; filename="a\\"b__c.wav"' in body
    assert raw in body
    # The CR/LF in the name must not add header lines: exactly the six
    # CRLFs of the normal header + closing boundary.
    assert body.count(b"\r\n") == 6
    # A backslash in the name is escaped too.
    body2, _ = server._build_multipart(b"X", r"a\b.wav", boundary="B")
    assert b'filename="a\\\\b.wav"' in body2


# --- logging ------------------------------------------------------------------

def test_failure_logs_one_warning_without_audio_or_text(monkeypatch, caplog):
    server = load_server(
        monkeypatch, remotes="http://10.0.0.5:8770,http://10.0.0.6:8770")
    prepare_local(server, FakeModel())

    def behaviour(address, _raw, _filename):
        if address == "http://10.0.0.5:8770":
            raise server._RemoteFailure("http_status", status=503)
        return {"text": "SECRET-TEXT"}

    stub_sender(server, behaviour)
    # test_server_chunks.py disables logging globally; re-enable for this
    # test and restore afterwards.
    previous = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    try:
        with caplog.at_level(logging.WARNING, logger=server.__name__):
            result = run_transcribe(server, b"SECRET-AUDIO")
    finally:
        logging.disable(previous)
    assert result["text"] == "SECRET-TEXT"
    warnings = [r for r in caplog.records
                if r.levelno == logging.WARNING
                and r.name == server.__name__]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "http://10.0.0.5:8770" in message
    assert "http_status" in message
    assert "SECRET-AUDIO" not in message
    assert "SECRET-TEXT" not in message


# --- the real _post_remote, with a fake connection ----------------------------

class _FakeSocket:
    def __init__(self):
        self.timeouts = []

    def settimeout(self, value):
        self.timeouts.append(value)


class _FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    def read(self):
        return self._payload


_CONN_STATE = {}


class _FakeHTTPConnection:
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = _FakeSocket()
        self.request_args = None
        self.closed = False
        _FakeHTTPConnection.instances.append(self)

    def connect(self):
        if _CONN_STATE.get("connect_error") is not None:
            raise _CONN_STATE["connect_error"]

    def request(self, method, path, body=None, headers=None):
        if _CONN_STATE.get("request_error") is not None:
            raise _CONN_STATE["request_error"]
        self.request_args = (method, path, body, headers)

    def getresponse(self):
        return _FakeResponse(_CONN_STATE.get("status", 200),
                             _CONN_STATE.get("payload", b'{"text": "hi"}'))

    def close(self):
        self.closed = True


@pytest.fixture
def fake_connection(monkeypatch):
    _FakeHTTPConnection.instances.clear()
    _CONN_STATE.clear()
    monkeypatch.setattr(http.client, "HTTPConnection", _FakeHTTPConnection)
    yield _FakeHTTPConnection
    _CONN_STATE.clear()


def test_post_remote_connect_timeout_then_answer_timeout(monkeypatch, fake_connection):
    server = load_server(monkeypatch, remotes=None)
    result = server._post_remote("http://10.0.0.5:8770/base", b"XYZ", "a.wav")
    assert result == {"text": "hi"}
    conn = fake_connection.instances[-1]
    assert (conn.host, conn.port) == ("10.0.0.5", 8770)
    assert conn.timeout == 3.0            # 3 seconds to connect
    assert conn.sock.timeouts == [120.0]  # default answer timeout
    method, path, body, headers = conn.request_args
    assert method == "POST"
    assert path == "/base/transcribe?direct=1"
    assert b"XYZ" in body
    assert b'filename="a.wav"' in body
    assert headers["Content-Type"].startswith("multipart/form-data; boundary=")
    assert conn.closed


def test_post_remote_answer_timeout_from_env(monkeypatch, fake_connection):
    server = load_server(monkeypatch, remotes=None, remote_timeout="42")
    assert server.REMOTE_TIMEOUT_S == 42.0
    server._post_remote("http://10.0.0.5:8770", b"XYZ", "a.wav")
    assert fake_connection.instances[-1].sock.timeouts == [42.0]
    bad = load_server(monkeypatch, remotes=None, remote_timeout="bogus")
    assert bad.REMOTE_TIMEOUT_S == 120.0


def test_post_remote_status_json_and_connect_faults(monkeypatch, fake_connection):
    server = load_server(monkeypatch, remotes=None)
    _CONN_STATE["status"] = 500
    _CONN_STATE["payload"] = b"nope"
    with pytest.raises(server._RemoteFailure) as excinfo:
        server._post_remote("http://10.0.0.5:8770", b"X", "a.wav")
    assert excinfo.value.kind == "http_status"
    assert excinfo.value.status == 500

    _CONN_STATE["status"] = 200
    _CONN_STATE["payload"] = b"not json"
    with pytest.raises(server._RemoteFailure) as excinfo:
        server._post_remote("http://10.0.0.5:8770", b"X", "a.wav")
    assert excinfo.value.kind == "bad_json"

    _CONN_STATE.clear()
    _CONN_STATE["connect_error"] = ConnectionRefusedError("refused")
    with pytest.raises(server._RemoteFailure) as excinfo:
        server._post_remote("http://10.0.0.5:8770", b"X", "a.wav")
    assert excinfo.value.kind == "connect"

    _CONN_STATE.clear()
    _CONN_STATE["request_error"] = TimeoutError("slow")
    with pytest.raises(server._RemoteFailure) as excinfo:
        server._post_remote("http://10.0.0.5:8770", b"X", "a.wav")
    assert excinfo.value.kind == "timeout"

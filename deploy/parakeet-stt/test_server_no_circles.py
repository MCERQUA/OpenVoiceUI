"""A clip is passed on once at most; an address or an answer that is no good is left out for a minute."""
import http.client

import pytest

from test_server_remote import (FakeModel, _CONN_STATE, fake_connection, load_server,  # noqa: F401
                                make_wav_bytes, prepare_local, run_coro, FakeUpload, _sync_to_thread)


def run(server, data, **more):
    import asyncio
    from unittest import mock
    with mock.patch.object(asyncio, "to_thread", _sync_to_thread):
        return run_coro(server.transcribe(FakeUpload(data, "test.wav"), **more))


def test_two_computers_that_name_each_other(monkeypatch):
    """A asks B with the mark, B has A on its list and does the work itself."""
    a = load_server(monkeypatch, remotes="http://10.0.0.5:8770")
    b = load_server(monkeypatch, remotes="http://10.0.0.5:8770")
    model_b = FakeModel()
    prepare_local(a, FakeModel())
    prepare_local(b, model_b)
    hops = []

    class ToB:
        """The way to B: what _post_remote really sends decides whether B passes the clip on."""
        def __init__(self, host, port, timeout=None): self.sock = None
        def connect(self): pass
        def close(self): pass
        def request(self, method, path, body=None, headers=None): self.path = path; hops.append(path)
        def getresponse(self):
            import json
            assert len(hops) < 4, "round in circles"
            out = run(b, make_wav_bytes(), direct="direct=1" in self.path)

            class R:
                status = 200
                def read(self): return json.dumps(out).encode()
            return R()

    monkeypatch.setattr(http.client, "HTTPConnection", ToB)
    out = run(a, make_wav_bytes())
    assert out["text"] == "single" and out["by"] == "http://10.0.0.5:8770"
    assert len(hops) == 1 and len(model_b.calls) == 1


def test_a_marked_clip_asks_nobody(monkeypatch):
    server = load_server(monkeypatch, remotes="http://10.0.0.5:8770")
    prepare_local(server, FakeModel())
    server._post_remote = lambda *a: pytest.fail("passed on")
    assert run(server, make_wav_bytes(), direct=True)["by"] == "local"


@pytest.mark.parametrize("address", ["http://10.0.0.5:99999", "http://10.0.0.5:abc", "10.0.0.5:8770", "http://",
                                     "http://10.0.0.5:0", "ftp://10.0.0.5:21", "http://[::1"])
def test_a_bad_address_is_left_out_for_a_minute(monkeypatch, fake_connection, address):  # noqa: F811
    server = load_server(monkeypatch, remotes=address)
    prepare_local(server, FakeModel())
    assert run(server, make_wav_bytes())["by"] == "local"
    assert server.health()["remotes"][0]["ok"] is False
    assert fake_connection.instances == []


@pytest.mark.parametrize("fault", [http.client.BadStatusLine("x"), http.client.IncompleteRead(b"x")])
def test_an_answer_that_is_no_http_is_left_out_for_a_minute(monkeypatch, fake_connection, fault):  # noqa: F811
    server = load_server(monkeypatch, remotes="http://10.0.0.5:8770")
    prepare_local(server, FakeModel())
    _CONN_STATE["request_error"] = fault
    assert run(server, make_wav_bytes())["by"] == "local"
    assert server.health()["remotes"][0]["ok"] is False

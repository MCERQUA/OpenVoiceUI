"""tests/test_deepgram_mip_opt_out.py — Verify every Deepgram request opts out of model training.

Covers:
  1. server.py POST /api/stt/deepgram passes mip_opt_out="true" in query params to api.deepgram.com.
  2. src/providers/DeepgramStreamingSTT.js builds wss://api.deepgram.com/v1/listen with mip_opt_out=true.
  3. Repo-wide static guard: no un-opted-out api.deepgram.com/v1/ endpoint exists anywhere in the repo.
"""
from __future__ import annotations

import ast
import io
import logging
import os
import re
import subprocess
from pathlib import Path

from flask import Flask, jsonify, request
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_deepgram_route_app() -> Flask:
    """Compile the live `deepgram_stt` handler from server.py onto a minimal Flask app."""
    server_path = REPO_ROOT / "server.py"
    source = server_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(server_path))
    fn_node = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "deepgram_stt"
    )
    fn_node.decorator_list = []
    mod = ast.Module(body=[fn_node], type_ignores=[])
    ast.fix_missing_locations(mod)

    app = Flask(__name__)
    ns = {
        "__builtins__": __builtins__,
        "os": os,
        "request": request,
        "jsonify": jsonify,
        "logger": logging.getLogger("test_deepgram_mip_opt_out"),
    }
    exec(compile(mod, str(server_path), "exec"), ns)  # noqa: S102
    app.add_url_rule("/api/stt/deepgram", view_func=ns["deepgram_stt"], methods=["POST"])
    return app


def test_server_deepgram_stt_sends_mip_opt_out_true(monkeypatch):
    monkeypatch.setenv("DEEPGRAM_API_KEY", "dg-unit-probe")  # not-a-key: synthetic unit test value

    captured: list[dict] = []

    class _FakeResp:
        status_code = 200
        text = "{}"

        @staticmethod
        def json():
            return {
                "results": {
                    "channels": [
                        {"alternatives": [{"transcript": "hello world", "confidence": 0.98}]}
                    ]
                }
            }

    def _fake_post(url, params=None, headers=None, data=None, timeout=None, **kwargs):
        captured.append({"url": url, "params": dict(params or {}), "headers": dict(headers or {})})
        return _FakeResp()

    monkeypatch.setattr(requests, "post", _fake_post)

    client = _build_deepgram_route_app().test_client()
    resp = client.post(
        "/api/stt/deepgram",
        data={"audio": (io.BytesIO(b"\x00\x01" * 64), "clip.webm", "audio/webm")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json() == {"transcript": "hello world", "success": True, "confidence": 0.98}
    assert len(captured) == 1
    assert captured[0]["url"] == "https://api.deepgram.com/v1/listen"
    assert captured[0]["params"].get("mip_opt_out") == "true"


def test_streaming_stt_ws_url_carries_mip_opt_out_true():
    js_test = REPO_ROOT / "tests" / "js" / "deepgram-streaming-ptt.test.js"
    proc = subprocess.run(
        ["node", str(js_test)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "PASS  every Deepgram streaming WebSocket URL carries mip_opt_out=true" in proc.stdout


def test_every_api_deepgram_call_site_carries_mip_opt_out():
    hits: dict[str, str] = {}
    for ext in ("*.py", "*.js"):
        for path in REPO_ROOT.rglob(ext):
            rel = path.relative_to(REPO_ROOT).as_posix()
            if rel.startswith(("tests/", "archive/", "node_modules/", ".git/")):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if "api.deepgram.com/v1/" in text:
                hits[rel] = text

    assert sorted(hits.keys()) == [
        "server.py",
        "src/providers/DeepgramStreamingSTT.js",
    ], f"New api.deepgram.com/v1/ call site added — verify mip_opt_out=true: {sorted(hits.keys())}"
    for rel, text in hits.items():
        assert re.search(
            r"""mip_opt_out['"]?\s*:\s*['"]true['"]""", text
        ), f"{rel} calls api.deepgram.com/v1/ without mip_opt_out='true'"

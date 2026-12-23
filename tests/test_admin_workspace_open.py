"""Admin > Workspace Files: opening a file reads the folder that list, save and delete use.

With both blueprints registered in the app's order, GET /api/workspace/file is answered by the
code-workspace route (routes/canvas.py), so a listed file could not be opened.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parent.parent


def _app(monkeypatch, tmp_path):
    import routes.canvas as canvas
    import routes.workspace as ws
    listed = tmp_path / "workspace"
    code = tmp_path / "code-workspace"
    (listed / "Uploads").mkdir(parents=True)
    code.mkdir()
    monkeypatch.setattr(ws, "WORKSPACE_DIR", listed)
    monkeypatch.setitem(ws._WRITABLE_MAP, "Uploads", listed / "Uploads")
    monkeypatch.setattr(canvas, "_workspace_root", lambda: code)
    app = Flask("t")
    app.register_blueprint(canvas.canvas_bp)   # same order as server.py
    app.register_blueprint(ws.workspace_bp)
    return app, listed, code


def test_listed_file_opens_saves_and_reopens(monkeypatch, tmp_path):
    app, listed, _ = _app(monkeypatch, tmp_path)
    (listed / "Uploads" / "a.txt").write_text("real text")
    c = app.test_client()
    names = [e["name"] for e in c.get("/api/workspace/browse?path=Uploads").get_json()["entries"]]
    assert names == ["a.txt"]
    assert c.get("/api/workspace/read?path=Uploads/a.txt").get_json()["content"] == "real text"
    assert c.put("/api/workspace/file?path=Uploads/a.txt", json={"content": "new"}).status_code == 200
    assert c.get("/api/workspace/read?path=Uploads/a.txt").get_json()["content"] == "new"


def test_missing_file_is_an_error_with_no_content(monkeypatch, tmp_path):
    app, _, _ = _app(monkeypatch, tmp_path)
    r = app.test_client().get("/api/workspace/read?path=Uploads/none.txt")
    assert r.status_code == 404 and "content" not in r.get_json()


def test_get_file_still_answers_from_the_code_workspace(monkeypatch, tmp_path):
    app, listed, code = _app(monkeypatch, tmp_path)
    (listed / "Uploads" / "a.txt").write_text("listed")
    (code / "b.txt").write_text("code")
    c = app.test_client()
    assert c.get("/api/workspace/file?path=b.txt").get_json()["content"] == "code"
    assert c.get("/api/workspace/file?path=Uploads/a.txt").status_code == 404


@pytest.mark.parametrize("raw", [b"caf\xe9\n", b"a\x00b", b"\xff\xfe"])
def test_what_cannot_round_trip_is_not_handed_to_the_editor(monkeypatch, tmp_path, raw):
    app, listed, _ = _app(monkeypatch, tmp_path)
    (listed / "Uploads" / "a.txt").write_bytes(raw)
    body = app.test_client().get("/api/workspace/read?path=Uploads/a.txt").get_json()
    assert body["binary"] is True and "content" not in body


def test_line_ends_and_bom_come_through_unchanged(monkeypatch, tmp_path):
    app, listed, _ = _app(monkeypatch, tmp_path)
    (listed / "Uploads" / "a.txt").write_bytes(b"\xef\xbb\xbfa\r\nb\n")
    assert app.test_client().get("/api/workspace/read?path=Uploads/a.txt").get_json()["content"] == "\ufeffa\r\nb\n"


def test_save_is_refused_when_the_file_changed_since_it_was_opened(monkeypatch, tmp_path):
    app, listed, _ = _app(monkeypatch, tmp_path)
    f = listed / "Uploads" / "a.txt"
    f.write_text("one")
    c = app.test_client()
    url = "/api/workspace/file?path=Uploads/a.txt"
    opened = c.get("/api/workspace/read?path=Uploads/a.txt").get_json()["sha256"]
    f.write_text("the agent's edit")
    r = c.put(url, json={"content": "mine", "base_sha256": opened})
    assert r.status_code == 409 and r.get_json()["changed"] and f.read_text() == "the agent's edit"
    now = c.get("/api/workspace/read?path=Uploads/a.txt").get_json()["sha256"]
    saved = c.put(url, json={"content": "mine", "base_sha256": now}).get_json()["sha256"]
    assert c.put(url, json={"content": "mine 2", "base_sha256": saved}).status_code == 200
    f.rename(f.with_suffix(".gone"))
    assert c.put(url, json={"content": "x", "base_sha256": saved}).status_code == 409 and not f.exists()
    assert c.put(url, json={"content": "no hash, as before"}).status_code == 200


def test_a_file_grown_past_the_limit_counts_as_changed(monkeypatch, tmp_path):
    import routes.workspace as ws
    app, listed, _ = _app(monkeypatch, tmp_path)
    f = listed / "Uploads" / "a.txt"
    f.write_text("one")
    c = app.test_client()
    opened = c.get("/api/workspace/read?path=Uploads/a.txt").get_json()["sha256"]
    grown = "x" * (ws.MAX_FILE_SIZE + 1)
    f.write_text(grown)
    r = c.put("/api/workspace/file?path=Uploads/a.txt", json={"content": "mine", "base_sha256": opened})
    assert r.status_code == 409 and r.get_json()["changed"] and f.read_text() == grown


@pytest.mark.parametrize("name", [".env", ".git/config", "node_modules/a.js", "sub/.secret.txt"])
def test_what_the_list_hides_is_not_opened(monkeypatch, tmp_path, name):
    app, listed, _ = _app(monkeypatch, tmp_path)
    f = listed / "Uploads" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("hidden")
    r = app.test_client().get("/api/workspace/read", query_string={"path": "Uploads/" + name})
    assert r.status_code == 404 and "content" not in r.get_json()


def test_editor_in_the_browser():
    if not shutil.which("node"):
        if os.environ.get("CI"):
            pytest.fail("node is needed for this test on CI")
        pytest.skip("node not installed")
    done = subprocess.run(["node", str(ROOT / "tests/js/admin-workspace-open.test.js")],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr

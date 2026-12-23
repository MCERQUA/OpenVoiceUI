"""Admin > Workspace Files: opening a file reads the folder that list, save and delete use.

With both blueprints registered in the app's order, GET /api/workspace/file is answered by the
code-workspace route (routes/canvas.py), so a listed file could not be opened.
"""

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


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_editor_never_saves_a_file_it_did_not_open():
    done = subprocess.run(["node", str(ROOT / "tests/js/admin-workspace-open.test.js")],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr

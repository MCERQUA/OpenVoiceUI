"""The File Explorer desktop page: it reads the folder it lists, shows file text and names as text,
and a newer default page never replaces an installed one without keeping the old bytes."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "default-pages" / "file-explorer.html").read_text(encoding="utf-8")


def _client(monkeypatch, tmp_path):
    import routes.canvas as canvas
    import routes.workspace as ws
    listed = tmp_path / "workspace"
    (listed / "Uploads" / "sub").mkdir(parents=True)
    (listed / "Uploads" / "a.txt").write_text("real text")
    (tmp_path / "code").mkdir()
    monkeypatch.setattr(ws, "WORKSPACE_DIR", listed)
    monkeypatch.setattr(canvas, "_workspace_root", lambda: tmp_path / "code")
    app = Flask("t")
    app.register_blueprint(canvas.canvas_bp)   # same order as server.py
    app.register_blueprint(ws.workspace_bp)
    return app.test_client()


def test_preview_and_tree_answer_from_the_listed_folder(monkeypatch, tmp_path):
    c = _client(monkeypatch, tmp_path)
    assert c.get("/api/workspace/read?path=Uploads/a.txt").get_json()["content"] == "real text"
    assert [d["name"] for d in c.get("/api/workspace/dirs?path=Uploads").get_json()["dirs"]] == ["sub"]


def test_the_page_asks_those_addresses():
    assert "/api/workspace/read?path=" in PAGE and "/api/workspace/dirs?path=" in PAGE
    assert "/api/workspace/file?path=" not in PAGE and "/api/workspace/tree?path=" not in PAGE


def test_installed_copies_are_reseeded():
    """server.py only replaces a seeded page whose version stamp differs."""
    assert any("openvoiceui-version:" in line for line in PAGE.splitlines()[:5])


def _pages_dir(monkeypatch, tmp_path):
    import services.canvas_versioning as v
    from services.safe_open import Anchored
    pages = tmp_path / "canvas-pages"
    pages.mkdir()
    monkeypatch.setattr(v, "CANVAS_PAGES_DIR", pages)
    (pages / "desktop.html").write_bytes(b"changed by the owner")
    return v, pages, Anchored(pages, "desktop.html")


def test_old_page_is_kept_before_it_is_replaced(monkeypatch, tmp_path):
    v, pages, dest = _pages_dir(monkeypatch, tmp_path)
    assert v.overwrite_keeping_old(dest, "desktop.html", b"new") is True
    assert (pages / "desktop.html").read_bytes() == b"new"
    assert [p.read_bytes() for p in (pages / ".versions").iterdir()] == [b"changed by the owner"]


def test_page_is_left_alone_when_the_old_copy_cannot_be_saved(monkeypatch, tmp_path):
    v, pages, dest = _pages_dir(monkeypatch, tmp_path)
    (pages / ".versions").write_text("not a folder")
    assert v.overwrite_keeping_old(dest, "desktop.html", b"new") is False
    assert (pages / "desktop.html").read_bytes() == b"changed by the owner"


def test_the_seeder_replaces_pages_only_that_way():
    server = (ROOT / "server.py").read_text(encoding="utf-8")
    reseed = server[server.index("if dest_ver != src_ver:"):server.index("Skipped seeding default page")]
    assert "overwrite_keeping_old(_dest, src.name" in reseed and "_dest.write_bytes" not in reseed


def test_markdown_and_names_in_the_browser():
    if not shutil.which("node"):
        if os.environ.get("CI"):
            pytest.fail("node is needed for this test on CI")
        pytest.skip("node not installed")
    done = subprocess.run(["node", str(ROOT / "tests/js/file-explorer-page.test.js")],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr

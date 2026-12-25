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
    seeder = (ROOT / "services" / "default_pages.py").read_text(encoding="utf-8")
    reseed = seeder[seeder.index("if dest_ver == src_ver:"):seeder.index("Skipped seeding default page")]
    assert "overwrite_keeping_old(dest, src.name" in reseed and "dest.write_bytes" not in reseed


def _raw(c, path, **kw):
    return c.get("/api/workspace/raw", query_string={"path": path}, **kw)


@pytest.mark.parametrize("name", ["page.html", "pic.svg", "pic.png", "song.mp3", "film.mp4", "a.js", "none.txt"])
def test_raw_is_sandboxed(monkeypatch, tmp_path, name):
    c = _client(monkeypatch, tmp_path)
    if name != "none.txt":   # the error answer too
        (tmp_path / "workspace" / "Uploads" / name).write_bytes(b"<script>x()</script>")
    r = _raw(c, "Uploads/" + name)
    assert r.headers["Content-Security-Policy"] == "sandbox"
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_raw_still_serves_pictures_audio_ranges_and_pdf(monkeypatch, tmp_path):
    c = _client(monkeypatch, tmp_path)
    up = tmp_path / "workspace" / "Uploads"
    (up / "p.png").write_bytes(b"\x89PNG1234")
    (up / "s.mp3").write_bytes(b"0123456789")
    (up / "d.pdf").write_bytes(b"%PDF-1.4")
    r = _raw(c, "Uploads/p.png")
    assert r.status_code == 200 and r.mimetype == "image/png" and r.get_data() == b"\x89PNG1234"
    r = _raw(c, "Uploads/s.mp3", headers={"Range": "bytes=2-5"})
    assert r.status_code == 206 and r.get_data() == b"2345" and r.headers["Content-Range"] == "bytes 2-5/10"
    assert r.mimetype == "audio/mpeg"
    r = _raw(c, "Uploads/d.pdf")
    assert r.status_code == 200 and r.mimetype == "application/pdf" and r.get_data() == b"%PDF-1.4"
    assert "Content-Security-Policy" not in r.headers and r.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("route", ["raw", "read"])
@pytest.mark.parametrize("name", [".env", ".git/config", "node_modules/a.js", "sub/.secret.txt"])
def test_what_the_list_hides_is_not_served(monkeypatch, tmp_path, route, name):
    c = _client(monkeypatch, tmp_path)
    f = tmp_path / "workspace" / "Uploads" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("hidden")
    r = c.get("/api/workspace/" + route, query_string={"path": "Uploads/" + name})
    assert r.status_code == 404 and b"hidden" not in r.get_data()


def test_folder_list_skips_hidden_parts_and_symlinks(monkeypatch, tmp_path):
    c = _client(monkeypatch, tmp_path)
    up = tmp_path / "workspace" / "Uploads"
    (up / ".git" / "objects").mkdir(parents=True)
    (tmp_path / "outside" / "secret").mkdir(parents=True)
    (up / "link").symlink_to(tmp_path / "outside")
    (up / "sub" / "out").symlink_to(tmp_path / "outside")
    (up / "inner").symlink_to(up / "sub")

    def dirs(path):
        return c.get("/api/workspace/dirs", query_string={"path": path}).get_json()["dirs"]

    assert dirs("Uploads") == [{"name": "sub", "path": "Uploads/sub", "has_subdirs": False}]
    assert dirs("Uploads/.git") == [] and dirs("Uploads/inner") == [] and dirs("Uploads/link") == []


def test_two_savers_in_one_second_keep_both_old_pages(monkeypatch, tmp_path):
    v, pages, _ = _pages_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(v.time, "time", lambda: 1000.0)
    first, second = v._save_version("desktop.html", b"one"), v._save_version("desktop.html", b"two")
    assert first != second and first.read_bytes() == b"one" and second.read_bytes() == b"two"
    assert [p.name for p in (first, second)] == ["desktop.1000.html", "desktop.1001.html"]


def test_nothing_is_saved_or_written_when_the_bytes_are_the_same(monkeypatch, tmp_path):
    v, pages, dest = _pages_dir(monkeypatch, tmp_path)
    assert v.overwrite_keeping_old(dest, "desktop.html", b"changed by the owner") is True
    assert not (pages / ".versions").exists()


def test_a_full_disk_leaves_the_old_page(monkeypatch, tmp_path):
    import errno
    v, pages, dest = _pages_dir(monkeypatch, tmp_path)
    real_write = os.write

    def full(fd, data):
        if bytes(data[:3]) == b"new":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", full)
    with pytest.raises(OSError):
        v.overwrite_keeping_old(dest, "desktop.html", b"new page")
    assert (pages / "desktop.html").read_bytes() == b"changed by the owner"


def test_markdown_and_names_in_the_browser():
    if not shutil.which("node"):
        if os.environ.get("CI"):
            pytest.fail("node is needed for this test on CI")
        pytest.skip("node not installed")
    done = subprocess.run(["node", str(ROOT / "tests/js/file-explorer-page.test.js")],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason='root may write everything')
def test_a_page_this_user_may_not_write_stays(monkeypatch, tmp_path):
    from services import canvas_versioning as cv
    from services.safe_open import Anchored
    monkeypatch.setattr(cv, 'CANVAS_PAGES_DIR', tmp_path)
    page = tmp_path / 'desktop.html'
    page.write_text('old')
    page.chmod(0o444)
    with pytest.raises(PermissionError):
        cv.overwrite_keeping_old(Anchored(tmp_path, 'desktop.html'), 'desktop.html', b'new')
    assert page.read_text() == 'old' and not list(tmp_path.rglob('desktop.*.html'))

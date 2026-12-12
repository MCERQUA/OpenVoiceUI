"""Canvas pages keep state on the server, never in the browser.

A page whose script calls localStorage/sessionStorage/indexedDB is refused at
every API write path (POST /api/canvas/pages, PUT and POST /api/workspace/file, path Canvas/...)
with a 422 that tells the agent what to do instead. Comments, visible text and
strings that merely MENTION localStorage are fine; so is a page that uses
/api/canvas/data, and reading Clerk's own session key.
"""
import json

import pytest
from flask import Flask

BAD = """<!DOCTYPE html><html><head><meta name="viewport" content="width=device-width">
<meta name="page-icon" content="list"></head><body><ul id="l"></ul>
<script>
const items = JSON.parse(localStorage.getItem('todo-items') || '[]');
function save() { localStorage.setItem('todo-items', JSON.stringify(items)); }
</script></body></html>"""

COMMENT_ONLY = """<!DOCTYPE html><html><body>
<p>This page never uses localStorage.setItem - state lives on the server.</p>
<!-- old version: <script>localStorage.setItem('x', 1)</script> -->
<script>
// was: localStorage.setItem('todo-items', ...)  -- moved to the server
/* sessionStorage.getItem('tab') removed */
const note = "no localStorage.setItem here";
const tip = `indexedDB.open is not used`;
const re = /localStorage\\.setItem/;
</script></body></html>"""

SERVER_STATE = """<!DOCTYPE html><html><body><ul id="l"></ul>
<script>
async function load() {
  const r = await fetch('/api/canvas/data/todo-state.json');
  return await r.json();
}
async function save(state) {
  await fetch('/api/canvas/data/todo-state.json', {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify(state)});
}
</script></body></html>"""

CLERK_READ = """<!DOCTYPE html><html><body><script>
function authHeaders() {
  const h = {};
  try { var jwt = localStorage.getItem('__clerk_db_jwt') || ''; if (jwt) h['Authorization'] = 'Bearer ' + jwt; } catch(e){}
  return h;
}
</script></body></html>"""


def _client(*bps):
    app = Flask(__name__)
    for bp in bps:
        app.register_blueprint(bp)
    return app.test_client()


@pytest.fixture
def pages(monkeypatch, tmp_path):
    import routes.canvas as canvas
    root = tmp_path / "canvas-pages"
    root.mkdir()
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", root)
    monkeypatch.setattr(canvas, "_CANVAS_DATA_DIR", root / "_data")
    monkeypatch.setattr(canvas, "CANVAS_MANIFEST_PATH", tmp_path / "canvas-manifest.json")
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", False)
    monkeypatch.setattr(canvas, "_notify_brain", lambda *a, **k: None)
    return _client(canvas.canvas_bp), root


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    import routes.workspace as w
    ws = tmp_path / "workspace"
    canvas_dir = tmp_path / "runtime-canvas-pages"
    canvas_dir.mkdir(parents=True)
    ws.mkdir()
    monkeypatch.setattr(w, "WORKSPACE_DIR", ws)
    monkeypatch.setitem(w._WRITABLE_MAP, "Canvas", canvas_dir)
    return _client(w.workspace_bp), canvas_dir


def _post(client, name, html):
    return client.post("/api/canvas/pages", json={"filename": name, "html": html, "title": name})


# ---- POST /api/canvas/pages ------------------------------------------------

def test_page_with_localstorage_setitem_is_rejected(pages):
    client, root = pages
    r = _post(client, "todo.html", BAD)
    assert r.status_code == 422, r.get_data(as_text=True)
    body = r.get_json()
    assert body["error"] == "browser_storage_forbidden"
    assert "/api/canvas/data/" in body["fix"] and "/api/canvas/data/" in body["example"]
    assert len(body["example"].splitlines()) == 3
    assert "POST" in body["migration"] and "once" in body["migration"].lower()
    assert {v["method"] for v in body["violations"]} == {"getItem", "setItem"}
    assert not (root / "todo.html").exists(), "a rejected page must not be written"


def test_update_of_existing_violating_page_is_also_rejected(pages):
    client, root = pages
    (root / "todo.html").write_text(BAD)            # already on disk (made before the guard)
    r = _post(client, "todo.html", BAD.replace("<ul", "<ol"))
    assert r.status_code == 422
    assert "updates of existing pages too" in r.get_json()["message"]
    assert (root / "todo.html").read_text() == BAD, "old page left untouched"


def test_existing_violating_page_is_still_served(pages):
    client, root = pages
    (root / "todo.html").write_text(BAD)
    r = client.get("/pages/todo.html")
    assert r.status_code == 200 and b"localStorage.setItem" in r.get_data()


@pytest.mark.parametrize("snippet", [
    "sessionStorage.setItem('tab', '2');",
    "const req = indexedDB.open('notes', 1);",
    "window.localStorage.removeItem('x');",
    "const s = window.localStorage; s.setItem('a', 1);",
])
def test_other_storage_apis_are_rejected(pages, snippet):
    client, _ = pages
    r = _post(client, "p.html", f"<html><body><script>{snippet}</script></body></html>")
    assert r.status_code == 422, snippet


def test_inline_event_handler_storage_is_rejected(pages):
    client, _ = pages
    r = _post(client, "p.html", '<button onclick="localStorage.clear()">reset</button>')
    assert r.status_code == 422


def test_comment_only_mention_is_accepted(pages):
    client, root = pages
    r = _post(client, "notes.html", COMMENT_ONLY)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert (root / "notes.html").read_text() == COMMENT_ONLY


def test_server_state_page_is_accepted(pages):
    client, root = pages
    r = _post(client, "todo.html", SERVER_STATE)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert (root / "todo.html").exists()


def test_clerk_session_key_read_is_accepted(pages):
    client, root = pages
    r = _post(client, "tradeshow.html", CLERK_READ)
    assert r.status_code == 200, r.get_data(as_text=True)


def test_clerk_key_write_is_not_exempt(pages):
    client, _ = pages
    r = _post(client, "p.html", "<script>localStorage.setItem('__clerk_db_jwt', 'x')</script>")
    assert r.status_code == 422


# ---- PUT /api/workspace/file?path=Canvas/... (file explorer) ----------------

def test_workspace_put_canvas_page_with_storage_is_rejected(workspace):
    client, canvas_dir = workspace
    r = client.put("/api/workspace/file?path=Canvas/todo.html", json={"content": BAD})
    assert r.status_code == 422
    assert r.get_json()["error"] == "browser_storage_forbidden"
    assert not (canvas_dir / "todo.html").exists()


def test_workspace_put_clean_canvas_page_is_accepted(workspace):
    client, canvas_dir = workspace
    r = client.put("/api/workspace/file?path=Canvas/todo.html", json={"content": SERVER_STATE})
    assert r.status_code == 200
    assert (canvas_dir / "todo.html").read_text() == SERVER_STATE


# ---- POST /api/workspace/file (code-workspace editor, routes/canvas.py) ------

@pytest.fixture
def code_workspace(monkeypatch, tmp_path):
    import routes.canvas as canvas
    root = tmp_path / "code-workspace"
    root.mkdir()
    monkeypatch.setattr(canvas, "CODE_WORKSPACE_DIR", root)
    return _client(canvas.canvas_bp), root


def test_workspace_post_canvas_page_with_storage_is_rejected(code_workspace):
    client, root = code_workspace
    r = client.post("/api/workspace/file", json={"path": "Canvas/todo.html", "content": BAD})
    assert r.status_code == 422
    assert r.get_json()["error"] == "browser_storage_forbidden"
    assert not (root / "Canvas" / "todo.html").exists()
    assert not (root / "Canvas").exists()


def test_workspace_post_clean_canvas_page_is_accepted(code_workspace):
    client, root = code_workspace
    r = client.post("/api/workspace/file", json={"path": "Canvas/todo.html", "content": SERVER_STATE})
    assert r.status_code == 200
    assert (root / "Canvas" / "todo.html").read_text() == SERVER_STATE


def test_workspace_post_storage_outside_canvas_is_not_blocked(code_workspace):
    client, root = code_workspace
    r = client.post("/api/workspace/file", json={"path": "notes/todo.html", "content": BAD})
    assert r.status_code == 200


# ---- page linter (advisory: covers pages the agent writes straight to disk) --

def test_linter_reports_browser_storage():
    from services.canvas_styles import lint_page_html
    assert any(i.startswith("BROWSER-STORAGE") for i in lint_page_html(BAD))
    assert not any(i.startswith("BROWSER-STORAGE") for i in lint_page_html(COMMENT_ONLY))
    assert not any(i.startswith("BROWSER-STORAGE") for i in lint_page_html(CLERK_READ))


def test_unterminated_template_literal_does_not_hide_later_calls():
    # Live page shape: a template literal opened with ` and closed with ' (a syntax error)
    # must not mask every line after it.
    from services.canvas_storage_guard import find_browser_storage
    html = "<script>\nvar t = `broken';\nfunction save(){\n  localStorage.setItem('k', 1);\n}\n</script>"
    assert [f["method"] for f in find_browser_storage(html)] == ["setItem"]

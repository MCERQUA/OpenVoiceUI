"""Advisory ([probation]) browser-storage check for canvas pages saved OUTSIDE the API.

The API write paths refuse a page that keeps state in localStorage/sessionStorage/
IndexedDB (tests/test_canvas_no_browser_storage.py). Two paths never pass that guard:
  A. the agent writing straight to workspace/canvas-pages/ (seen by the version watcher);
  B. a plugin page copied into canvas-pages at startup (services/plugins.py).
For both, the page is left exactly as written; a finding is recorded and logged, and
for A the agent gets a one-shot [SYSTEM: [probation] ...] note on its next real turn.

Every positive test reads an OUTSIDE channel (the message the gateway receives, the
HTTP endpoint, the log), so it fails on a tree without the check; every negative
control passes on both trees.
"""
import json
import logging

import pytest
from flask import Flask

import routes.conversation as conv

BAD = """<!DOCTYPE html><html><head><meta name="viewport" content="width=device-width">
<meta name="page-icon" content="list"></head><body><ul id="l"></ul>
<script>
const items = JSON.parse(localStorage.getItem('todo-items') || '[]');
function save() { localStorage.setItem('todo-items', JSON.stringify(items)); }
</script></body></html>"""

CLEAN = """<!DOCTYPE html><html><body><ul id="l"></ul>
<p>This page never uses localStorage.setItem - state lives on the server.</p>
<script>
// was: localStorage.setItem('todo-items', ...)  -- moved to the server
async function load() { return await (await fetch('/api/canvas/data/todo-state.json')).json(); }
async function save(s) { await fetch('/api/canvas/data/todo-state.json', {method: 'POST',
  headers: {'Content-Type': 'application/json'}, body: JSON.stringify(s)}); }
</script></body></html>"""


# --------------------------------------------------------------------------- fixtures

@pytest.fixture
def env(monkeypatch, tmp_path):
    """Isolated canvas-pages dir + findings state dir + a fresh version watcher."""
    import routes.canvas as canvas
    import services.canvas_versioning as cv
    import services.paths as paths
    pages = tmp_path / "canvas-pages"
    pages.mkdir()
    state = tmp_path / "runtime"
    state.mkdir()
    for mod in (cv, canvas, paths):
        monkeypatch.setattr(mod, "CANVAS_PAGES_DIR", pages)
    monkeypatch.setattr(canvas, "CANVAS_MANIFEST_PATH", tmp_path / "canvas-manifest.json")
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", False)
    monkeypatch.setattr(canvas, "_notify_brain", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(cv, "_file_hashes", {})
    monkeypatch.setattr(cv, "_file_contents", {})
    try:
        import services.canvas_storage_findings as csf
        monkeypatch.setattr(csf, "STATE_DIR", state)
    except ImportError:
        pass                     # tree without the advisory check: positives must fail
    app = Flask(__name__)
    app.register_blueprint(canvas.canvas_bp)
    return {"pages": pages, "cv": cv, "http": app.test_client()}


def _agent_writes(env, name, html):
    """The agent's write({path:'workspace/canvas-pages/<name>'}) lands on the shared host
    dir; the running watcher's next pass sees it. Startup scan first, as in server.py."""
    env["cv"]._initial_scan()
    (env["pages"] / name).write_text(html)
    env["cv"]._check_for_changes()


def _findings(env, page=None):
    r = env["http"].get("/api/canvas/storage-findings" + (f"?page={page}" if page else ""))
    assert r.status_code == 200, r.status_code
    return r.get_json()


class _StubGateway:
    def __init__(self):
        self.calls = []

    def is_configured(self):
        return True

    def get(self, gateway_id=None):
        return None

    def stream_to_queue(self, event_queue, message, session_key, captured_actions=None, **kw):
        self.calls.append(message)
        event_queue.put({'type': 'text_done', 'response': 'Sure.', 'actions': []})


@pytest.fixture(scope="module")
def conv_client():
    with pytest.MonkeyPatch.context() as mp:
        for var in ('CLERK_PUBLISHABLE_KEY', 'VITE_CLERK_PUBLISHABLE_KEY',
                    'CLERK_SECRET_KEY', 'CANVAS_REQUIRE_AUTH'):
            mp.delenv(var, raising=False)
        from app import create_app
        app, _ = create_app(config_override={'TESTING': True})
        from routes.conversation import conversation_bp
        if 'conversation' not in app.blueprints:
            app.register_blueprint(conversation_bp)
        yield app.test_client()


@pytest.fixture
def gateway(monkeypatch):
    gw = _StubGateway()
    monkeypatch.setattr(conv, 'gateway_manager', gw)
    monkeypatch.setattr(conv, '_tts_generate_b64', lambda *a, **k: 'QUJD')
    monkeypatch.setattr(conv, 'save_conversation_turn', lambda **kw: None)
    monkeypatch.setattr(conv, 'log_conversation', lambda *a, **kw: None)
    monkeypatch.setattr(conv, 'log_metrics', lambda m: None)
    return gw


def _turn(client, gw, message):
    r = client.post('/api/conversation?stream=1', json={'message': message, 'tts_provider': 'groq'})
    assert r.status_code == 200
    r.get_data()
    return gw.calls[-1]


# --------------------------------------------------------------------------- A: direct write

def test_A_direct_write_of_violating_page_is_recorded_and_page_untouched(env):
    _agent_writes(env, "todo.html", BAD)
    body = _findings(env, "todo.html")
    f = body["finding"]
    assert f and f["status"] == "open" and f["label"] == "[probation]"
    assert f["source"] == "file-write" and f["count"] == 2
    assert f["apis"] == ["localStorage"] and "localStorage" in f["first_snippet"]
    assert (env["pages"] / "todo.html").read_text() == BAD, "advisory: the page is never changed"


def test_A_control_direct_write_of_clean_page_records_nothing(env):
    _agent_writes(env, "todo.html", CLEAN)
    r = env["http"].get("/api/canvas/storage-findings")
    if r.status_code == 404:          # tree without the endpoint: nothing can have been recorded
        return
    assert r.get_json()["count"] == 0
    assert (env["pages"] / "todo.html").read_text() == CLEAN


def test_A_finding_reaches_the_agent_once_on_its_next_turn(env, conv_client, gateway):
    _agent_writes(env, "todo.html", BAD)
    first = _turn(conv_client, gateway, "add milk to the list")
    assert "[SYSTEM: [probation] canvas check" in first
    assert "todo.html" in first and "/api/canvas/data/" in first
    assert "nothing was blocked or changed" in first
    assert first.rstrip().endswith("add milk to the list")       # note is a prefix, user text intact
    second = _turn(conv_client, gateway, "thanks")
    assert "[probation]" not in second, "the note is delivered once, not every turn"
    # still listed for the UI after the agent was told
    assert _findings(env, "todo.html")["finding"]["agent_notified_at"]


def test_A_control_clean_page_gives_the_agent_no_note(env, conv_client, gateway):
    _agent_writes(env, "todo.html", CLEAN)
    msg = _turn(conv_client, gateway, "add milk to the list")
    assert "[probation]" not in msg and "canvas check" not in msg


def test_A_log_line_names_page_and_label(env, caplog):
    with caplog.at_level(logging.WARNING):
        _agent_writes(env, "todo.html", BAD)
    lines = [r.getMessage() for r in caplog.records if "canvas-storage" in r.getMessage()]
    assert any("[probation]" in m and "todo.html" in m and "source=file-write" in m for m in lines), lines


def test_A_clean_resave_resolves_the_finding(env):
    _agent_writes(env, "todo.html", BAD)
    assert _findings(env, "todo.html")["finding"]
    (env["pages"] / "todo.html").write_text(CLEAN)
    env["cv"]._check_for_changes()
    assert _findings(env, "todo.html")["finding"] is None
    assert _findings(env)["count"] == 0


def test_A_scope_pages_on_disk_at_startup_are_not_reported(env):
    # Pre-existing pages are the host-side daily linter's job, not a flood of notes here.
    (env["pages"] / "old.html").write_text(BAD)
    env["cv"]._initial_scan()
    env["cv"]._check_for_changes()
    assert _findings(env)["count"] == 0


def test_A_non_html_assets_are_not_scanned(env):
    env["cv"]._initial_scan()
    (env["pages"] / "app.js").write_text("localStorage.setItem('a', 1)")
    env["cv"]._check_for_changes()
    assert _findings(env)["count"] == 0


# --------------------------------------------------------------------------- B: plugin copy

def _plugin(tmp_path, html, pid="demo-plugin", page="demo.html"):
    root = tmp_path / "plugins"
    d = root / pid
    (d / "pages").mkdir(parents=True)
    (d / "pages" / page).write_text(html)
    (d / "plugin.json").write_text(json.dumps({
        "id": pid, "name": "Demo", "version": "1.0.0",
        "pages": [{"file": f"pages/{page}", "title": "Demo"}]}))
    return root


def _load_plugins(monkeypatch, plugin_root):
    import services.plugins as plugins
    monkeypatch.setattr(plugins, "PLUGIN_DIR", plugin_root)
    plugins.load_plugins(Flask("plugin-test"))


def test_B_violating_plugin_page_is_copied_warned_and_recorded(env, tmp_path, monkeypatch, caplog):
    root = _plugin(tmp_path, BAD)
    with caplog.at_level(logging.WARNING):
        _load_plugins(monkeypatch, root)
    assert (env["pages"] / "demo.html").read_text() == BAD, "warn, not refuse: the plugin installs whole"
    f = _findings(env, "demo.html")["finding"]
    assert f and f["source"] == "plugin:demo-plugin" and f["label"] == "[probation]"
    assert f["notify_agent"] is False, "the fix belongs in the plugin repo, not the tenant agent"
    assert any("[probation]" in r.getMessage() and "plugin:demo-plugin" in r.getMessage()
               for r in caplog.records)


def test_B_control_clean_plugin_page_is_copied_with_no_finding(env, tmp_path, monkeypatch, caplog):
    root = _plugin(tmp_path, CLEAN)
    with caplog.at_level(logging.WARNING):
        _load_plugins(monkeypatch, root)
    assert (env["pages"] / "demo.html").read_text() == CLEAN
    assert not any("canvas-storage" in r.getMessage() for r in caplog.records)
    r = env["http"].get("/api/canvas/storage-findings")
    assert r.status_code == 404 or r.get_json()["count"] == 0


def test_B_plugin_finding_is_not_pushed_to_the_agent(env, tmp_path, monkeypatch, conv_client, gateway):
    _load_plugins(monkeypatch, _plugin(tmp_path, BAD))
    msg = _turn(conv_client, gateway, "hello")
    assert "[probation]" not in msg

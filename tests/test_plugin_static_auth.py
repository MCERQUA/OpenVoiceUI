"""
/plugins/<id>/ serves a face plugin's face assets to anyone, and nothing else (2026-11-27).

index.html loads a face plugin's script + CSS (the URLs /api/plugins/assets lists) before sign-in, so app.py keeps
'/plugins/' as a public prefix. But services/plugins.py registered a Flask static blueprint over the WHOLE plugin dir,
so with CANVAS_REQUIRE_AUTH on a logged-out GET read plugin.json, the plugin's Python source, its example character
profiles and its lore transcripts (measured on test-dev and bhb, 2026-11-27). Now only the files a `faces[]` entry
names, plus static-asset files in the folders they live in, are public; everything else takes the owner gate the
other private reads use (routes/canvas._private_canvas_api_denied: agent key or Clerk session; auth off -> open).
"""
import json
import os

import pytest

PID = "bhb-test-faces"
FACE = {"id": "bighead", "script": "faces/BigHeadFace.js", "css": "faces/bighead.css",
        "preview": "faces/previews/bighead.svg"}

PUBLIC = {
    "faces/BigHeadFace.js": b"/*face-js*/",
    "faces/bighead.css": b"/*face-css*/",
    "faces/previews/bighead.svg": b"<svg>face-svg</svg>",
    "faces/previews/extra.png": b"\x89PNGface-png",          # undeclared, but a static asset in a face folder
}
PRIVATE = {
    "routes/bighead.py": b"# plugin-source",
    "profiles/bryce.json": b'{"system_prompt": "profile-secret"}',
    "lore/transcripts/ep1.txt": b"lore-transcript",
    "voice-samples/clone.mp3": b"ID3voice-sample",
    "faces/face-config.json": b'{"k": "faces-dir-json"}',    # face folder, but not a static-asset type
    "README.md": b"readme-text",
}


@pytest.fixture()
def plugin_root(tmp_path, monkeypatch):
    import services.plugins as plugins
    pdir = tmp_path / "plugins" / PID
    for rel, data in {**PUBLIC, **PRIVATE}.items():
        p = pdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (pdir / "plugin.json").write_text(json.dumps({"id": PID, "name": "t", "faces": [FACE]}))
    monkeypatch.setattr(plugins, "PLUGIN_DIR", tmp_path / "plugins")
    monkeypatch.setattr(plugins, "_registry", {})
    return pdir


@pytest.fixture()
def client(plugin_root, monkeypatch):
    import routes.canvas as canvas
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)
    monkeypatch.delenv("AGENT_API_KEY", raising=False)
    from app import create_app
    from services.plugins import load_plugins
    app, _ = create_app(config_override={"TESTING": True})
    from routes.plugins import plugins_bp
    if "plugins" not in app.blueprints:
        app.register_blueprint(plugins_bp)
    load_plugins(app)
    return app.test_client()


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, "get_token_from_request", lambda: "tok" if user else None)
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: user)


def _url(rel):
    return f"/plugins/{PID}/{rel}"


@pytest.mark.parametrize("rel", sorted(PRIVATE) + ["plugin.json"])
def test_anonymous_non_face_file_denied(client, monkeypatch, rel):
    _as(monkeypatch, None)
    r = client.get(_url(rel))
    assert r.status_code == 401, rel
    body = PRIVATE.get(rel, b'"faces"')
    assert body not in r.data


@pytest.mark.parametrize("rel", sorted(PUBLIC))
def test_anonymous_face_asset_still_served(client, monkeypatch, rel):
    _as(monkeypatch, None)
    r = client.get(_url(rel))
    assert r.status_code == 200, rel
    assert r.data == PUBLIC[rel]
    assert r.headers.get("X-Content-Type-Options") == "nosniff"


def test_face_script_served_as_javascript(client, monkeypatch):
    _as(monkeypatch, None)
    r = client.get(_url("faces/BigHeadFace.js"))
    assert "javascript" in r.headers["Content-Type"]
    assert client.get(_url("faces/bighead.css")).headers["Content-Type"].startswith("text/css")


def test_every_url_the_login_screen_loads_is_served_anonymously(client, monkeypatch):
    """index.html injects exactly what /api/plugins/assets lists, before sign-in."""
    _as(monkeypatch, None)
    assets = client.get("/api/plugins/assets").get_json()
    urls = assets["scripts"] + assets["styles"]
    assert sorted(urls) == sorted([_url(FACE["script"]), _url(FACE["css"])])
    for u in urls:
        assert client.get(u).status_code == 200, u


@pytest.mark.parametrize("rel", sorted(PRIVATE) + ["plugin.json"])
def test_signed_in_owner_reads_the_whole_plugin_dir_as_before(client, monkeypatch, rel):
    _as(monkeypatch, "user_123")
    r = client.get(_url(rel))
    assert r.status_code == 200, rel
    if rel in PRIVATE:
        assert r.data == PRIVATE[rel]


def test_agent_key_reads_non_face_files_wrong_key_does_not(client, monkeypatch):
    _as(monkeypatch, None)
    monkeypatch.setenv("AGENT_API_KEY", "k-agent")
    assert client.get(_url("routes/bighead.py"), headers={"X-Agent-Key": "k-agent"}).status_code == 200
    r = client.get(_url("routes/bighead.py"), headers={"X-Agent-Key": "wrong"})
    assert r.status_code == 401 and b"plugin-source" not in r.data


def test_auth_off_default_unchanged(client, monkeypatch):
    import routes.canvas as canvas
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", False)
    _as(monkeypatch, None)
    for rel in list(PRIVATE) + list(PUBLIC):
        assert client.get(_url(rel)).status_code == 200, rel


@pytest.mark.parametrize("rel", ["faces/../routes/bighead.py", "faces/previews/../../routes/bighead.py",
                                 "faces/./../plugin.json"])
def test_climbing_out_of_a_face_folder_never_reads_a_private_file(client, monkeypatch, rel):
    _as(monkeypatch, None)
    r = client.get(_url(rel))
    assert r.status_code in (401, 404), rel
    assert b"plugin-source" not in r.data and b'"faces"' not in r.data


def test_symlink_in_a_face_folder_is_not_followed(client, plugin_root, monkeypatch):
    _as(monkeypatch, None)
    os.symlink(plugin_root / "routes" / "bighead.py", plugin_root / "faces" / "link.js")
    r = client.get(_url("faces/link.js"))
    assert r.status_code == 404 and b"plugin-source" not in r.data


def test_missing_face_asset_is_404_and_missing_private_is_401(client, monkeypatch):
    """No existence oracle for the private part: the gate answers before the lookup."""
    _as(monkeypatch, None)
    assert client.get(_url("faces/nope.js")).status_code == 404
    assert client.get(_url("lore/nope.txt")).status_code == 401


def test_a_face_declared_at_the_plugin_root_opens_that_file_only():
    from services.plugins import face_public_paths, is_public_face_asset
    files, folders = face_public_paths([{"script": "face.js", "css": "./css/face.css", "preview": "../x.svg"}])
    assert files == {"face.js", "css/face.css"} and folders == {"css"}
    assert is_public_face_asset("face.js", files, folders)
    assert not is_public_face_asset("plugin.json", files, folders)
    assert not is_public_face_asset("other.js", files, folders)      # root is never a public folder
    assert is_public_face_asset("css/more.css", files, folders)
    assert not is_public_face_asset("css/notes.md", files, folders)


def test_a_plugin_without_faces_registers_no_plugin_route(tmp_path, monkeypatch):
    import services.plugins as plugins
    pdir = tmp_path / "plugins" / "nofaces"
    (pdir / "routes").mkdir(parents=True)
    (pdir / "routes" / "x.py").write_bytes(b"# src")
    (pdir / "plugin.json").write_text(json.dumps({"id": "nofaces"}))
    monkeypatch.setattr(plugins, "PLUGIN_DIR", tmp_path / "plugins")
    monkeypatch.setattr(plugins, "_registry", {})
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    plugins.load_plugins(app)
    assert app.test_client().get("/plugins/nofaces/routes/x.py").status_code == 404

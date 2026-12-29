"""Kept links: non-expiring, individually withdrawable /uploads/ media links.

Covers the contract of services/kept_links.py and its integration with
routes/static_files.py:
  - a kept link opens one picture/audio/video file without a session or end time;
  - changed code, changed file, withdrawn entry, other path, private area,
    symlink and damaged list all refuse;
  - the code is stored only as sha256, never listed, and never logged.
"""
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt


AGENT = "kept-test-agent-key"
SIGN_KEY = "kept-test-signing-key-0123456789abcdef"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import routes.static_files as sf
    from services import kept_links

    up = tmp_path / "uploads"
    for d in ("nested", "field-dock", "sms", "voice-clips", "receipts", "later"):
        (up / d).mkdir(parents=True)
    (up / "pic.jpg").write_bytes(b"\xff\xd8\xff\xe0picture-one")
    (up / "pic2.jpg").write_bytes(b"\xff\xd8\xff\xe0picture-two")
    (up / "song.mp3").write_bytes(b"ID3songbytes" * 8)
    (up / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(range(64)))
    (up / "nested" / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\nnested")
    (up / "later" / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\nlater")
    (up / "report.pdf").write_bytes(b"%PDF-1.4 private")
    (up / "page.html").write_bytes(b"<h1>no</h1>")
    (up / "vector.svg").write_bytes(b"<svg/>")
    (up / ".hidden.jpg").write_bytes(b"\xff\xd8\xff\xe0hidden")
    (up / "field-dock" / "r.jpg").write_bytes(b"\xff\xd8\xff\xe0fd")
    (up / "sms" / "r.jpg").write_bytes(b"\xff\xd8\xff\xe0sms")
    (up / "voice-clips" / "v.mp3").write_bytes(b"ID3vc")
    (up / "receipts" / "r1.jpg").write_bytes(b"\xff\xd8\xff\xe0receipt")
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"\xff\xd8\xff\xe0outside")
    (up / "link.jpg").symlink_to(outside)
    (up / "dir-link").symlink_to(up / "nested")

    state = tmp_path / "runtime" / "kept-links.json"
    monkeypatch.setattr(sf, "UPLOADS_DIR", up)
    monkeypatch.setattr(sf, "UPLOADS_INDEX", up / ".uploads-index.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_SHADOW_LOG", up / ".uploads-auth-shadow.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_REQUIRE_AUTH", True)
    monkeypatch.setattr(sf, "UPLOADS_AUTH_MODE", "enforce")
    monkeypatch.setattr(sf, "_chunk_key", lambda: b"k" * 64)
    monkeypatch.setattr(kept_links, "STATE_PATH", state)
    kept_links._HASH_CACHE.clear()
    monkeypatch.delenv("UPLOADS_PUBLIC_FILES", raising=False)
    monkeypatch.delenv("UPLOADS_PRIVATE_PREFIXES", raising=False)
    monkeypatch.setenv("OVU_PUBLIC_BASE_URL", "https://example.test")
    monkeypatch.setenv("UPLOADS_SIGNING_KEY", SIGN_KEY)
    monkeypatch.setenv("AGENT_API_KEY", AGENT)
    return sf, kept_links, up, state


@pytest.fixture()
def clerk(monkeypatch):
    import services.auth as auth

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "k1"
    monkeypatch.setattr(auth, "_jwks_cache", {"keys": [jwk], "fetched_at": time.time()})
    monkeypatch.setattr(auth, "_ALLOWED_USER_IDS", {"user_owner"})
    monkeypatch.setattr(auth, "_CLERK_CONFIGURED", True)

    def mint(age=0, life=600, sub="user_owner"):
        iat = int(time.time()) - age
        return jwt.encode(
            {"sub": sub, "iat": iat, "nbf": iat - 10, "exp": iat + life},
            key,
            algorithm="RS256",
            headers={"kid": "k1"},
        )

    return mint


@pytest.fixture()
def client(env, clerk, monkeypatch):
    import routes.canvas as canvas
    from app import create_app

    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_kept_links")
    app, _ = create_app(config_override={"TESTING": True})
    for bp in (canvas.canvas_bp, env[0].static_files_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)
    return app.test_client()


def _headers(key=AGENT):
    return {"X-Agent-Key": key} if key is not None else {}


def _make(client, path, note="", key=AGENT):
    return client.post("/api/uploads/keep-link", json={"path": path, "note": note},
                       headers=_headers(key))


def _shadow_rows(sf):
    p = sf.UPLOADS_SHADOW_LOG
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


def test_make_list_and_open_without_sign_in_has_no_end_time(client, env):
    sf, kl, up, state = env
    r = _make(client, "/uploads/pic.jpg", "recipient A")
    assert r.status_code == 200, r.get_data(as_text=True)
    data = r.get_json()
    assert data["ok"] is True and data["path"] == "pic.jpg" and data["id"]
    code = data["code"]
    assert len(code) >= 32
    assert "keep=" + code in data["url"]
    assert data["url"].startswith("https://example.test/uploads/pic.jpg?")
    assert "exp=" not in data["url"] and "sig=" not in data["url"]

    # State is under the runtime data folder, outside uploads; only the code hash is stored.
    assert state.exists() and sf.UPLOADS_DIR not in state.parents
    raw = state.read_text()
    assert code not in raw
    entries = json.loads(raw)
    assert len(entries) == 1
    e = entries[0]
    assert e["id"] == data["id"] and e["path"] == "pic.jpg"
    assert e["size"] == len((up / "pic.jpg").read_bytes())
    assert e["sha256"] == hashlib.sha256((up / "pic.jpg").read_bytes()).hexdigest()
    assert e["code_sha256"] == hashlib.sha256(code.encode()).hexdigest()
    assert e["note"] == "recipient A" and e["created"] and e["withdrawn"] is None

    # No session, no agent key: the kept link alone opens the exact bytes, twice.
    for _ in range(2):
        g = client.get("/uploads/pic.jpg?keep=" + code)
        assert g.status_code == 200, g.get_data(as_text=True)
        assert g.data == (up / "pic.jpg").read_bytes()
        assert g.headers.get("X-Robots-Tag") == "noindex, nofollow, noarchive"

    # List exposes id/path/created/withdrawn and never the code or any hash.
    lst = client.get("/api/uploads/keep-link", headers=_headers())
    assert lst.status_code == 200
    body = lst.get_data(as_text=True)
    assert code not in body
    assert e["code_sha256"] not in body and e["sha256"] not in body
    links = lst.get_json()["links"]
    assert links == [{"id": data["id"], "path": "pic.jpg",
                      "created": e["created"], "withdrawn": None}]
    # Alias list path behaves the same.
    assert client.get("/api/uploads/keep-links", headers=_headers()).get_json()["links"] == links


def test_keep_link_api_is_agent_key_only(client, clerk):
    assert _make(client, "pic.jpg", key=None).status_code == 401
    assert _make(client, "pic.jpg", key="wrong").status_code == 401
    assert client.get("/api/uploads/keep-link").status_code == 401
    assert client.post("/api/uploads/keep-link/withdraw", json={"id": "x"}).status_code == 401
    # A valid Clerk session is still not an agent key for these endpoints; reaching the
    # route without X-Agent-Key answers the route's own key-only refusal code.
    r = client.post("/api/uploads/keep-link", json={"path": "pic.jpg"},
                    headers={"Authorization": "Bearer " + clerk()})
    assert r.status_code == 401 and r.get_json()["code"] == "agent_key_required"
    r = client.post("/api/uploads/keep-link/withdraw", json={"id": "x"},
                    headers={"Authorization": "Bearer " + clerk()})
    assert r.status_code == 401 and r.get_json()["code"] == "agent_key_required"
    # Existing sign endpoint keeps its key-only refusal too.
    assert client.post("/api/uploads/sign", json={"path": "pic.jpg"}).status_code == 401


def test_audio_allowed_and_kept_code_never_opens_listing(client, env):
    sf, kl, up, state = env
    r = _make(client, "song.mp3", "song")
    assert r.status_code == 200, r.get_data(as_text=True)
    code = r.get_json()["code"]
    g = client.get("/uploads/song.mp3?keep=" + code)
    assert g.status_code == 200 and g.data == (up / "song.mp3").read_bytes()
    # A kept code opens exactly one file, never the /api/uploads listing.
    assert client.get("/api/uploads?keep=" + code).status_code == 401


def test_changed_code_refused(client, env):
    sf, kl, up, state = env
    code = _make(client, "pic.jpg").get_json()["code"]
    bad = code[:-1] + ("A" if code[-1] != "A" else "B")
    assert client.get("/uploads/pic.jpg?keep=" + bad).status_code == 401
    assert client.get("/uploads/pic.jpg?keep=").status_code == 401
    assert client.get("/uploads/pic.jpg?keep=" + code + "&keep=" + code).status_code == 401
    assert client.get("/uploads/pic.jpg?keep=not-a-code").status_code == 401


def test_overwritten_file_refused_same_size_and_different_size(client, env):
    sf, kl, up, state = env
    code = _make(client, "pic.jpg").get_json()["code"]
    assert client.get("/uploads/pic.jpg?keep=" + code).status_code == 200
    # Cache is warm now. Same-size in-place overwrite changes mtime/ctime and must re-hash.
    p = up / "pic.jpg"
    old = p.stat()
    p.write_bytes(b"\xff\xd8\xff\xe0PICTURE-ONE")
    assert p.stat().st_size == old.st_size
    assert client.get("/uploads/pic.jpg?keep=" + code).status_code == 401
    # A different-size overwrite is also refused.
    p.write_bytes(b"\xff\xd8\xff\xe0PICTURE-ONE-EXTRA")
    assert client.get("/uploads/pic.jpg?keep=" + code).status_code == 401


def test_withdrawn_refused_and_other_links_still_open(client, env):
    sf, kl, up, state = env
    a = _make(client, "pic.jpg", "a").get_json()
    b = _make(client, "pic2.jpg", "b").get_json()
    assert client.get("/uploads/pic.jpg?keep=" + a["code"]).status_code == 200
    assert client.get("/uploads/pic2.jpg?keep=" + b["code"]).status_code == 200

    w = client.post("/api/uploads/keep-link/withdraw", json={"id": a["id"]}, headers=_headers())
    assert w.status_code == 200
    wd = w.get_json()
    assert wd["ok"] is True and wd["id"] == a["id"] and wd["withdrawn"]
    assert client.get("/uploads/pic.jpg?keep=" + a["code"]).status_code == 401
    assert client.get("/uploads/pic2.jpg?keep=" + b["code"]).status_code == 200
    # Withdrawing an unknown id is 404; list shows the withdrawn timestamp.
    assert client.post("/api/uploads/keep-link/withdraw", json={"id": "nope"},
                       headers=_headers()).status_code == 404
    links = client.get("/api/uploads/keep-link", headers=_headers()).get_json()["links"]
    by_id = {x["id"]: x for x in links}
    assert by_id[a["id"]]["withdrawn"] and by_id[b["id"]]["withdrawn"] is None


def test_other_path_refused(client, env):
    sf, kl, up, state = env
    code = _make(client, "pic.jpg").get_json()["code"]
    assert client.get("/uploads/pic.jpg?keep=" + code).status_code == 200
    assert client.get("/uploads/pic2.jpg?keep=" + code).status_code == 401
    assert client.get("/uploads/nested/photo.png?keep=" + code).status_code == 401


def test_name_with_a_space_at_the_end_is_another_file(client, env):
    sf, kl, up, state = env
    (up / "pic.jpg ").write_bytes(b"\xff\xd8\xff\xe0another file")
    code = _make(client, "pic.jpg").get_json()["code"]
    r = client.get("/uploads/pic.jpg%20?keep=" + code)
    assert r.status_code == 401 and b"another file" not in r.data


@pytest.mark.parametrize("rel", [
    "field-dock/r.jpg", "sms/r.jpg", "voice-clips/v.mp3", "receipts/r1.jpg",
    "report.pdf", "page.html", "vector.svg", ".hidden.jpg", "link.jpg", "dir-link/photo.png",
])
def test_private_areas_docs_nonmedia_and_links_refused_at_making(client, env, monkeypatch, rel):
    sf, kl, up, state = env
    monkeypatch.setenv("UPLOADS_PRIVATE_PREFIXES", "receipts/")
    r = _make(client, rel)
    assert r.status_code == 400, (rel, r.status_code, r.get_data(as_text=True))
    assert not state.exists()


def test_private_area_refused_at_opening_after_env_change(client, env, monkeypatch):
    sf, kl, up, state = env
    code = _make(client, "later/photo.png").get_json()["code"]
    assert client.get("/uploads/later/photo.png?keep=" + code).status_code == 200
    monkeypatch.setenv("UPLOADS_PRIVATE_PREFIXES", "later/")
    assert client.get("/uploads/later/photo.png?keep=" + code).status_code == 401


def test_symlink_replacement_refused_at_opening(client, env):
    sf, kl, up, state = env
    code = _make(client, "nested/photo.png").get_json()["code"]
    assert client.get("/uploads/nested/photo.png?keep=" + code).status_code == 200
    # Make a link to a file that becomes a symlink afterwards.
    c2 = _make(client, "later/photo.png").get_json()["code"]
    assert client.get("/uploads/later/photo.png?keep=" + c2).status_code == 200
    target = up / "later" / "photo.png"
    target.rename(up / "later" / "photo.png.old")
    target.symlink_to(up / "nested" / "photo.png")
    assert client.get("/uploads/later/photo.png?keep=" + c2).status_code == 401


@pytest.mark.parametrize("damage", [
    lambda state: state.write_text("{not json"),
    lambda state: state.write_text("{}"),
    lambda state: state.write_text("[] trailing"),
    lambda state: state.write_text(json.dumps([{"id": "x", "path": "pic.jpg"}])),
    lambda state: state.write_text(json.dumps([{"id": "x", "code_sha256": "short", "path": "pic.jpg",
                                                "size": 1, "sha256": "0" * 64, "created": "t",
                                                "note": "", "withdrawn": None}])),
])
def test_damaged_list_refused_with_log_line_without_code(client, env, caplog, damage):
    sf, kl, up, state = env
    code = _make(client, "pic.jpg").get_json()["code"]
    damage(state)
    with caplog.at_level(logging.WARNING):
        r = client.get("/uploads/pic.jpg?keep=" + code)
    assert r.status_code == 401
    text = caplog.text
    assert "kept-link" in text.lower() or "kept-links" in text.lower()
    assert code not in text
    # The list endpoint and new makes fail closed on a damaged list too.
    assert client.get("/api/uploads/keep-link", headers=_headers()).status_code == 503
    assert _make(client, "pic2.jpg").status_code == 503


def test_hash_failure_refused_and_logged_without_code(client, env, monkeypatch, caplog):
    sf, kl, up, state = env
    code = _make(client, "pic.jpg").get_json()["code"]
    kl._HASH_CACHE.clear()
    monkeypatch.setattr(kl, "_sha256_fd", lambda fd: (_ for _ in ()).throw(OSError("boom")))
    with caplog.at_level(logging.WARNING):
        r = client.get("/uploads/pic.jpg?keep=" + code)
    assert r.status_code == 401
    assert "kept" in caplog.text.lower()
    assert code not in caplog.text
    # Making refuses too and leaves the existing list unchanged.
    before = state.read_text()
    assert _make(client, "pic2.jpg").status_code == 400
    assert state.read_text() == before


def test_code_never_in_access_log_shadow_log_or_app_logs(client, env, monkeypatch, caplog):
    sf, kl, up, state = env
    monkeypatch.setattr(sf, "UPLOADS_AUTH_MODE", "shadow")
    code = _make(client, "pic.jpg").get_json()["code"]
    # A denied request in shadow mode records a would-deny row for that filename.
    assert client.get("/uploads/pic2.jpg?keep=" + code).status_code == 200
    rows = _shadow_rows(sf)
    assert rows and rows[-1]["file"] == "pic2.jpg"
    assert code not in json.dumps(rows)
    # Cap log records too.
    with caplog.at_level(logging.DEBUG):
        client.get("/uploads/pic.jpg?keep=" + code)
        client.get("/uploads/pic.jpg?keep=wrong-" + code)
    assert code not in caplog.text
    # Werkzeug access-log filter removes the query from /uploads/ lines, coloured or not.
    from services.access_log_redact import _RedactQuery
    for line in (f'"GET /uploads/pic.jpg?keep={code} HTTP/1.1" 200 -',
                 f'"\x1b[31m\x1b[1mGET /uploads/pic.jpg?keep={code} HTTP/1.1\x1b[0m" 401 -'):
        rec = logging.LogRecord("werkzeug", logging.INFO, "", 0, "%s - - [%s] %s\n",
                                ("1.2.3.4", "18/Dec/2026 00:00:00", line), None)
        _RedactQuery().filter(rec)
        out = rec.getMessage()
        assert code not in out and "/uploads/pic.jpg?[redacted]" in out


def test_range_requests_do_not_rehash_every_time(client, env, monkeypatch):
    sf, kl, up, state = env
    code = _make(client, "clip.mp4").get_json()["code"]
    kl._HASH_CACHE.clear()
    calls = []
    real = kl._sha256_fd
    monkeypatch.setattr(kl, "_sha256_fd", lambda fd: (calls.append(1), real(fd))[1])
    r1 = client.get("/uploads/clip.mp4?keep=" + code, headers={"Range": "bytes=0-19"})
    r2 = client.get("/uploads/clip.mp4?keep=" + code, headers={"Range": "bytes=20-39"})
    assert r1.status_code in (200, 206) and r2.status_code in (200, 206)
    assert len(calls) == 1


def test_signed_links_behave_as_before(client, env):
    sf, kl, up, state = env
    from services import upload_links

    s = upload_links.sign("pic.jpg", "7d")
    r = client.get(f"/uploads/pic.jpg?exp={s['exp']}&sig={s['sig']}")
    assert r.status_code == 200 and r.data == (up / "pic.jpg").read_bytes()
    expired = upload_links.signed_url("pic.jpg", 60, now=int(time.time()) - 3600)
    assert client.get(expired).status_code == 401
    with pytest.raises(upload_links.UploadLinkError):
        upload_links.sign("pic.jpg", upload_links.MAX_TTL_SECONDS + 1)
    # Signed link for one path still does not open another.
    assert client.get(f"/uploads/pic2.jpg?exp={s['exp']}&sig={s['sig']}").status_code == 401


def test_album_name_with_punctuation_never_serves_the_other_folder(client, env, monkeypatch):
    """The gate judges the name as asked, so only that very file may be served."""
    import routes.albums as albums

    _, _, up, _ = env
    monkeypatch.setattr(albums, "UPLOADS_DIR", up)
    monkeypatch.setattr(albums, "ALBUMS_DIR", up / "albums")
    if albums.albums_bp.name not in client.application.blueprints:
        client.application.register_blueprint(albums.albums_bp)
    for name in ("my-trip", "mytrip"):
        (up / "albums" / name).mkdir(parents=True)
        (up / "albums" / name / "pic.jpg").write_bytes(b"\xff\xd8\xff\xe0" + name.encode())

    r = _make(client, "albums/my-trip/pic.jpg")
    assert r.status_code == 200
    got = client.get(r.get_json()["url"].replace("https://example.test", ""))
    assert b"mytrip" not in got.data
    assert got.status_code == 404

    ok = _make(client, "albums/mytrip/pic.jpg")
    assert ok.status_code == 200
    got = client.get(ok.get_json()["url"].replace("https://example.test", ""))
    assert got.status_code == 200 and got.data.endswith(b"mytrip")


def _wide_png(path, colour):
    from PIL import Image

    Image.new("RGB", (800, 400), colour).save(path, "PNG")


def _colour_of(data):
    import io

    from PIL import Image

    return Image.open(io.BytesIO(data)).convert("RGB").getpixel((5, 5))


def test_kept_link_with_a_width_opens_the_linked_picture_not_an_old_preview(client, env):
    sf, _, up, _ = env
    logo = up / "logo.png"
    _wide_png(logo, (255, 0, 0))
    assert sf._preview_rel(logo, 320) is not None
    new = up / "new.png"
    _wide_png(new, (0, 0, 255))
    old = time.time() - 86400
    os.utime(new, (old, old))
    os.replace(new, logo)

    r = _make(client, "logo.png")
    assert r.status_code == 200
    url = r.get_json()["url"].replace("https://example.test", "")
    got = client.get(url + "&w=320")
    assert got.status_code == 200
    red, _, blue = _colour_of(got.data)
    assert blue > 200 and red < 50


def test_preview_is_made_again_when_an_older_dated_picture_takes_the_place(env):
    """mv, cp -p and rsync -t keep the old date, so the date of the change counts too."""
    sf, _, up, _ = env
    logo = up / "logo.png"
    _wide_png(logo, (255, 0, 0))
    rel = sf._preview_rel(logo, 320)
    before = (up / rel).stat().st_mtime_ns
    assert sf._preview_rel(logo, 320) == rel
    assert (up / rel).stat().st_mtime_ns == before, "an unchanged picture keeps its preview"
    new = up / "new.png"
    _wide_png(new, (0, 0, 255))
    old = time.time() - 86400
    os.utime(new, (old, old))
    os.replace(new, logo)
    assert sf._preview_rel(logo, 320) == rel
    red, _, blue = _colour_of((up / rel).read_bytes())
    assert blue > 200 and red < 50

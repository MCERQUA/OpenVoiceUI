"""SEC-062 (2026-12-08): signed voice-story links + would-deny log rotation.

1. POST /api/tts/story returns `url` (bare path, back-compat) AND `signed_url` (absolute, signed with the
   instance UPLOADS_SIGNING_KEY via routes.static_files.agent_upload_url). With voice-stories/ in
   UPLOADS_PRIVATE_PREFIXES the bare link is 401, the signed link 200, a tampered signature 401.
2. The would-deny log used to stop recording at its size cap (one tenant, 2026-12-07 18:20Z, blinding the
   7-day enforce gate). A full log is now renamed to .1 (kept, never deleted) and a fresh one started.
"""
import base64
import json
import struct
import time

import pytest

from tests.test_uploads_private_areas import SIGN_KEY, client, clerk, env, _rows  # noqa: F401  (fixtures)


def _wav():
    from services import voice_markup as vm
    return vm._make_wav(struct.pack('<h', 1) * 2400, rate=24000)


@pytest.fixture()
def story_app(client, env, monkeypatch, tmp_path):  # noqa: F811
    import routes.voice_tool as vt
    monkeypatch.setattr(vt, "UPLOADS_DIR", env.UPLOADS_DIR)
    monkeypatch.setattr(vt, "_encode_mp3", lambda wav: b"ID3fakemp3")
    monkeypatch.setattr(vt, "_profile_voice", lambda: {"provider": "supertonic", "voice": "M1"})
    import services.tts as tts
    monkeypatch.setattr(tts, "generate_tts_b64", lambda *a, **k: base64.b64encode(_wav()).decode())
    from services import voice_markup as vm
    monkeypatch.setattr(vm, "agent_voice_catalog", lambda refresh=False: [])
    monkeypatch.setenv("UPLOADS_PRIVATE_PREFIXES", "voice-stories")
    monkeypatch.setenv("OVU_PUBLIC_BASE_URL", "https://tenant.example.test")
    monkeypatch.setenv("AGENT_API_KEY", "agent-key-private-areas")
    app = client.application
    if "voice_tool" not in app.blueprints:
        app.register_blueprint(vt.voice_tool_bp)
    return client


def _post_story(c):
    return c.post("/api/tts/story", json={"label": "t", "segments": [{"text": "Hello there."}]},
                  headers={"X-Agent-Key": "agent-key-private-areas"})


def test_story_returns_signed_link_that_opens_and_tampered_one_does_not(story_app):
    r = _post_story(story_app)
    assert r.status_code == 200, r.get_data(as_text=True)
    j = r.get_json()
    assert j["url"] == f"/uploads/voice-stories/{j['filename']}"          # back-compat bare path kept
    su = j["signed_url"]
    assert su.startswith("https://tenant.example.test/uploads/voice-stories/") and "exp=" in su and "sig=" in su
    assert 7 * 86400 < j["signed_url_ttl_s"] < 30 * 86400                  # outlives the 7-day default, under the cap
    rel = su.split("https://tenant.example.test", 1)[1]
    assert story_app.get(j["url"]).status_code == 401                      # bare: private prefix, no credential
    assert story_app.get(rel).status_code == 200                           # signed: grant
    head, sig = rel.rsplit("sig=", 1)
    bad = head + "sig=" + ("0" if sig[0] != "0" else "1") + sig[1:]
    assert story_app.get(bad).status_code == 401                           # tampered
    lst = story_app.get("/api/tts/stories", headers={"X-Agent-Key": "agent-key-private-areas"}).get_json()
    assert "sig=" in lst["stories"][0]["signed_url"]                       # re-minted on read
    import routes.voice_tool as vt
    m = json.loads((vt.UPLOADS_DIR / "voice-stories" / "manifest.json").read_text())
    assert "signed_url" not in m["stories"][0]                             # an expiring link is never persisted


def test_story_list_needs_a_login_or_the_agent_key(story_app):
    """Every row of the list opens a private recording, so a stranger must not get the list."""
    j = _post_story(story_app).get_json()
    for h in ({}, {"X-Agent-Key": "wrong"}, {"Authorization": "Bearer a.b.c"}, {"Cookie": "__session=a.b.c"}):
        r = story_app.get("/api/tts/stories", headers=h)
        assert r.status_code == 401, h
        assert b"sig=" not in r.data and j["filename"].encode() not in r.data, h


def _expires_in(url):
    return int(url.split("exp=", 1)[1].split("&", 1)[0]) - time.time()


def test_links_in_the_list_open_for_a_day_and_a_named_story_keeps_the_long_one(story_app):
    """The list hands out one link per recording: one day is enough to listen. What an owner is sent lives long."""
    key = {"X-Agent-Key": "agent-key-private-areas"}
    first, second = _post_story(story_app).get_json(), _post_story(story_app).get_json()
    assert first["filename"] != second["filename"]
    rows = story_app.get("/api/tts/stories", headers=key).get_json()["stories"]
    assert len(rows) == 2
    for row in rows:
        assert row["signed_url_ttl_s"] == 86400 and 86000 < _expires_in(row["signed_url"]) <= 86400
        assert story_app.get(row["signed_url"].split("https://tenant.example.test", 1)[1]).status_code == 200

    named = story_app.get("/api/tts/stories", query_string={"file": first["filename"]}, headers=key).get_json()["stories"]
    assert [r["filename"] for r in named] == [first["filename"]]
    assert named[0]["signed_url_ttl_s"] == first["signed_url_ttl_s"] > 7 * 86400
    assert _expires_in(named[0]["signed_url"]) > 7 * 86400

    # `file` only picks a saved row by its exact name: a path, or another file of that folder, gets no link
    for other in ("not-there.mp3", "manifest.json", "../voice-stories/" + first["filename"],
                  "./" + first["filename"], "/etc/passwd"):
        missing = story_app.get("/api/tts/stories", query_string={"file": other}, headers=key)
        assert missing.status_code == 404 and b"sig=" not in missing.data, other
    assert story_app.get("/api/tts/stories", query_string={"file": first["filename"]}).status_code == 401


def test_a_shorter_lifetime_set_by_the_operator_also_holds_for_the_list(story_app, monkeypatch):
    monkeypatch.setenv("OVU_STORY_LINK_TTL_D", "0.5")
    j = _post_story(story_app).get_json()
    row = story_app.get("/api/tts/stories", headers={"X-Agent-Key": "agent-key-private-areas"}).get_json()["stories"][0]
    assert j["signed_url_ttl_s"] == row["signed_url_ttl_s"] == 43200


def test_story_link_falls_open_to_bare_when_no_signing_key(story_app, monkeypatch):
    monkeypatch.delenv("UPLOADS_SIGNING_KEY", raising=False)
    j = _post_story(story_app).get_json()
    assert j["signed_url"] == "https://tenant.example.test/uploads/voice-stories/" + j["filename"]


def test_shadow_log_rotates_past_cap_and_keeps_recording(client, env, monkeypatch):  # noqa: F811
    sf = env
    (sf.UPLOADS_DIR / "ai-gen-unused.png").write_bytes(b"\x89PNG\r\n\x1a\nx")   # not on a public page -> a would-deny row
    monkeypatch.setattr(sf, "_UPLOADS_SHADOW_MAX_BYTES", 2000)
    for _ in range(40):                                  # anonymous would-deny rows (shadow mode, public file)
        assert client.get("/uploads/ai-gen-unused.png").status_code == 200
    before = len(_rows(sf))
    rotated = sorted(p.name for p in sf.UPLOADS_SHADOW_LOG.parent.glob(".uploads-auth-shadow.jsonl.*"))
    assert rotated and rotated[0].endswith(".1"), rotated                  # rotated, not stopped
    assert sf.UPLOADS_SHADOW_LOG.stat().st_size <= 2000 + 1500
    client.get("/uploads/ai-gen-unused.png")
    assert len(_rows(sf)) >= 1                                             # new rows still land after rotation
    total = before + sum(len(p.read_text().splitlines()) for p in sf.UPLOADS_SHADOW_LOG.parent.glob(".uploads-auth-shadow.jsonl.*"))
    assert total >= 40                                                     # nothing lost: every row is in some file


def test_shadow_rotation_never_deletes_and_failure_is_loud(client, env, monkeypatch, caplog):  # noqa: F811
    sf = env
    (sf.UPLOADS_DIR / "ai-gen-unused.png").write_bytes(b"\x89PNG\r\n\x1a\nx")
    monkeypatch.setattr(sf, "_UPLOADS_SHADOW_MAX_BYTES", 500)
    monkeypatch.setenv("UPLOADS_SHADOW_KEEP", "2")
    for _ in range(80):
        client.get("/uploads/ai-gen-unused.png")
    names = sorted(p.name for p in sf.UPLOADS_SHADOW_LOG.parent.glob(".uploads-auth-shadow.jsonl*"))
    assert any(".old-" in n for n in names), names                         # past KEEP: parked under a new name, kept
    # a rotation that cannot rename is ONE loud error line, not a silent stop
    import logging
    import services.safe_open as so
    sf.UPLOADS_SHADOW_LOG.write_text("x" * 600)
    monkeypatch.setattr(so.Anchored, "rename", lambda self, t: (_ for _ in ()).throw(OSError("read-only")))
    with caplog.at_level(logging.ERROR):
        assert sf._upload_shadow_rotate() is False
    assert "SHADOW LOG ROTATION FAILED" in caplog.text

"""AI answer on every picture (part 1 of 4: the app).

The answer is made by the MAKER of the picture: `ai_real` is the exact word "yes" or "no"
("made or changed by AI so that it could pass as real"), `ai_source` how it was made,
`ai_by` who answered. Words, never true/false: every other value ("", "No ", "false", None,
False, True) is NO ANSWER and never counts as "no". Stand-ins only: no network, no real
account, no real client name.

The shared example, hashed the same by the app and by the publisher:

    version = {"caption":"Hello","hashtags":["#a"],"link":"","media":[{"url":"/uploads/a.png",
              "kind":"image","alt":"x","ai_real":"yes","ai_source":"chatgpt","ai_by":"picture-maker"}],
              "platforms":["facebook"],"per_platform":{},"utm":{}}

Its hash is the sha256 of the same JSON form as today (content_of), with the three names
in the media key list beside file, url, kind, alt, cover. SHA_WITH is that hash with the
three fields; SHA_WITHOUT is the same version without them, and must be the hash today's
code gives.
"""
import json

import pytest

from test_biz_wave1b_social_brand import OWNER_A, _close_store, _make_app as _wave1b_app


SHA_WITH = "f746103ee26ececc390bc96fc4c81b74f0f360dd17848d79737795f4f07e63ec"
SHA_WITHOUT = "0b4265810f5f1ee180c0f9d74a21ea8cc88d1399c8fbbab4edbc5743ce1dbb11"

AGENT = {"X-Agent-Key": "test-agent-key"}
SOURCE = {"channel": "web", "ref": "ai-answer-test", "confidence": 1.0, "words": "test words"}
BASE = "/api/biz/v1/soc"


def _make_app(monkeypatch, tmp_path):
    monkeypatch.setenv("SOC_POSTIZ_DRAFT_TENANTS", "")
    monkeypatch.setenv("SOC_POSTIZ_SCHEDULE_TENANTS", "")
    app, _client, db_dir, uploads = _wave1b_app(tmp_path, monkeypatch, "tenant-a", OWNER_A, "test-agent-key")
    return app, db_dir, uploads


@pytest.fixture()
def client(monkeypatch, tmp_path):
    app, _db, _uploads = _make_app(monkeypatch, tmp_path)
    with app.test_client() as c:
        yield c
    _close_store(app)


def _create(client, media, caption="Hello", hashtags=("#a",), link="", platforms=("facebook",),
            send=False, title="AI answer test"):
    r = client.post(BASE + "/posts", headers=AGENT, json={
        "title": title, "caption": caption, "hashtags": list(hashtags), "link": link,
        "platforms": list(platforms), "media": media, "send": send, "source": SOURCE})
    return r


def _post(client, pid):
    return client.get(f"{BASE}/posts/{pid}").get_json()


def _approve(client, pid, version=1):
    return client.post(f"{BASE}/posts/{pid}/approve", json={"version": version})


def _set_settings(client, **patch):
    cur = client.get(BASE + "/settings").get_json()
    body = {"record_version": cur.get("record_version"), **patch}
    return client.put(BASE + "/settings", json=body)


def _answered_media(ai_real="yes"):
    return {"url": "/uploads/a.png", "kind": "image", "alt": "x",
            "ai_real": ai_real, "ai_source": "chatgpt", "ai_by": "picture-maker"}


# ── _check_media_item: the words ──────────────────────────────────────────────

@pytest.mark.parametrize("ai_real", ["yes", "no"])
def test_ai_answer_yes_and_no_accepted(client, ai_real):
    r = _create(client, [_answered_media(ai_real)])
    assert r.status_code == 201, r.get_data(as_text=True)
    media = _post(client, r.get_json()["id"])["content"]["media"]
    assert media[0]["ai_real"] == ai_real
    assert media[0]["ai_source"] == "chatgpt"
    assert media[0]["ai_by"] == "picture-maker"


@pytest.mark.parametrize("bad", ["", "No ", "false", None, False, True, "YES", 1, "y", "no "])
def test_ai_real_wrong_values_refused(client, bad):
    r = _create(client, [{"url": "/uploads/a.png", "ai_real": bad,
                          "ai_source": "chatgpt", "ai_by": "picture-maker"}])
    assert r.status_code == 422, r.get_data(as_text=True)
    assert r.get_json()["code"] == "bad_media"


@pytest.mark.parametrize("media", [
    {"url": "/uploads/a.png", "ai_real": "yes"},
    {"url": "/uploads/a.png", "ai_real": "yes", "ai_source": "chatgpt"},
    {"url": "/uploads/a.png", "ai_real": "no", "ai_by": "picture-maker"},
    {"url": "/uploads/a.png", "ai_real": "yes", "ai_source": "", "ai_by": "picture-maker"},
    {"url": "/uploads/a.png", "ai_real": "yes", "ai_source": "chatgpt", "ai_by": ""},
])
def test_ai_real_without_source_or_by_refused(client, media):
    r = _create(client, [media])
    assert r.status_code == 422, r.get_data(as_text=True)
    assert r.get_json()["code"] == "bad_media"


@pytest.mark.parametrize("media", [
    {"url": "/uploads/a.png", "ai_source": "chatgpt"},
    {"url": "/uploads/a.png", "ai_by": "picture-maker"},
])
def test_ai_source_or_by_without_ai_real_refused(client, media):
    r = _create(client, [media])
    assert r.status_code == 422, r.get_data(as_text=True)
    assert r.get_json()["code"] == "bad_media"


def test_ai_source_by_text_1_to_80_characters(client):
    too_long = _create(client, [{"url": "/uploads/a.png", "ai_real": "yes",
                                 "ai_source": "x" * 81, "ai_by": "picture-maker"}])
    assert too_long.status_code == 422, too_long.get_data(as_text=True)
    assert too_long.get_json()["code"] == "bad_media"
    not_text = _create(client, [{"url": "/uploads/a.png", "ai_real": "yes",
                                 "ai_source": "chatgpt", "ai_by": 123}])
    assert not_text.status_code == 422, not_text.get_data(as_text=True)
    assert not_text.get_json()["code"] == "bad_media"
    for blank in ({"ai_source": "  ", "ai_by": "picture-maker"}, {"ai_source": "chatgpt", "ai_by": " \t"}):
        r = _create(client, [{"url": "/uploads/a.png", "ai_real": "yes", **blank}])      # only spaces says nothing
        assert (r.status_code, r.get_json()["code"]) == (422, "bad_media"), r.get_data(as_text=True)
    eighty = _create(client, [{"url": "/uploads/a.png", "ai_real": "yes",
                               "ai_source": "x" * 80, "ai_by": "y"}])
    assert eighty.status_code == 201, eighty.get_data(as_text=True)


def test_ai_answer_missing_allowed_in_draft(client):
    r = _create(client, [{"url": "/uploads/a.png", "kind": "image", "alt": "x"}])
    assert r.status_code == 201, r.get_data(as_text=True)
    media = _post(client, r.get_json()["id"])["content"]["media"]
    assert "ai_real" not in media[0]
    assert "ai_source" not in media[0]
    assert "ai_by" not in media[0]


# ── checks(): one more line in the checks of a draft ──────────────────────────

def test_checks_names_unanswered_picture_by_its_number(client):
    r = _create(client, [
        _answered_media(),
        {"url": "/uploads/b.png", "kind": "image", "alt": "y"},
        {"url": "/uploads/c.png", "kind": "image", "alt": "z"},
    ])
    assert r.status_code == 201, r.get_data(as_text=True)
    checks = client.get(f"{BASE}/checks/{r.get_json()['id']}").get_json()["checks"]
    ai = [c for c in checks if c["check"] == "ai_question"]
    assert [c["says"] for c in ai] == [
        "Picture 2: AI question not answered",
        "Picture 3: AI question not answered",
    ]


def test_checks_quiet_when_every_picture_answered(client):
    r = _create(client, [_answered_media("yes"), _answered_media("no")])
    assert r.status_code == 201, r.get_data(as_text=True)
    checks = client.get(f"{BASE}/checks/{r.get_json()['id']}").get_json()["checks"]
    assert not [c for c in checks if c["check"] == "ai_question"]


# ── the approval hash ─────────────────────────────────────────────────────────

def test_hash_shared_example_with_the_three_fields(client):
    r = _create(client, [_answered_media("yes")])
    assert r.status_code == 201, r.get_data(as_text=True)
    assert _post(client, r.get_json()["id"])["content"]["content_hash"] == SHA_WITH


def test_hash_without_the_fields_is_the_old_hash(client):
    r = _create(client, [{"url": "/uploads/a.png", "kind": "image", "alt": "x"}])
    assert r.status_code == 201, r.get_data(as_text=True)
    assert _post(client, r.get_json()["id"])["content"]["content_hash"] == SHA_WITHOUT


def test_answer_changed_after_approval_makes_it_worthless(client):
    r = _create(client, [_answered_media("yes")], send=True)
    assert r.status_code == 201, r.get_data(as_text=True)
    pid = r.get_json()["id"]
    assert _approve(client, pid).status_code == 200
    assert _set_settings(client, publisher_mode="dry_run", undo_window_min=0).status_code == 200
    changed = client.post(f"{BASE}/posts/{pid}/media", json={
        "version": 1, "replace_index": 0, "url": "/uploads/a.png", "kind": "image", "alt": "x",
        "ai_real": "no", "ai_source": "chatgpt", "ai_by": "picture-maker"})
    assert changed.status_code == 200, changed.get_data(as_text=True)
    assert _post(client, pid)["verdict"]["verdict"] == "NOT-APPROVED"
    bundle = client.get(f"{BASE}/posts/{pid}/publish-bundle", headers=AGENT)
    assert bundle.status_code == 403, bundle.get_data(as_text=True)
    assert bundle.get_json()["code"] == "not_owner_approved"


def test_publish_bundle_carries_the_fields(client):
    r = _create(client, [_answered_media("yes")], send=True)
    assert r.status_code == 201, r.get_data(as_text=True)
    pid = r.get_json()["id"]
    assert _set_settings(client, publisher_mode="dry_run", undo_window_min=0).status_code == 200
    assert _approve(client, pid).status_code == 200
    bundle = client.get(f"{BASE}/posts/{pid}/publish-bundle", headers=AGENT).get_json()
    assert bundle["postiz_type"] == "draft"          # the bundle of a dry run
    assert bundle["content_hash"] == SHA_WITH
    assert bundle["media"][0]["ai_real"] == "yes"
    assert bundle["media"][0]["ai_source"] == "chatgpt"
    assert bundle["media"][0]["ai_by"] == "picture-maker"


# ── new versions ──────────────────────────────────────────────────────────────

def test_words_only_edit_keeps_the_answers(client):
    r = _create(client, [_answered_media("yes")])
    assert r.status_code == 201, r.get_data(as_text=True)
    pid = r.get_json()["id"]
    edited = client.post(f"{BASE}/posts/{pid}/edit", json={"version": 1, "caption": "Changed"})
    assert edited.status_code == 200, edited.get_data(as_text=True)
    media = _post(client, pid)["content"]["media"]
    assert media[0]["ai_real"] == "yes"
    assert media[0]["ai_source"] == "chatgpt"
    assert media[0]["ai_by"] == "picture-maker"


def test_replaced_picture_does_not_inherit_the_answer(client):
    r = _create(client, [_answered_media("yes")])
    assert r.status_code == 201, r.get_data(as_text=True)
    pid = r.get_json()["id"]
    replaced = client.post(f"{BASE}/posts/{pid}/media", json={
        "version": 1, "replace_index": 0, "url": "/uploads/other.png", "kind": "image", "alt": "other"})
    assert replaced.status_code == 200, replaced.get_data(as_text=True)
    media = _post(client, pid)["content"]["media"]
    assert "ai_real" not in media[0]
    assert "ai_source" not in media[0]
    assert "ai_by" not in media[0]


# ── feeds: pass the fields on, never fill an answer in ────────────────────────

def test_feed_inbound_passes_the_fields_on(tmp_path, monkeypatch):
    app, db_dir, _uploads = _make_app(monkeypatch, tmp_path)
    inbound = db_dir / "feed-inbound"
    inbound.mkdir(parents=True)
    (inbound / "social.json").write_text(json.dumps({
        "tenant": "tenant-a",
        "items": [
            {"id": "p1", "title": "One", "state": "draft", "platforms": ["facebook"], "caption": "c",
             "media": [{"url": "/uploads/a.png", "kind": "image", "alt": "x",
                        "ai_real": "yes", "ai_source": "chatgpt", "ai_by": "picture-maker"}]},
            {"id": "p2", "title": "Two", "state": "draft", "platforms": ["facebook"], "caption": "c",
             "media": [{"url": "/uploads/b.png", "kind": "image", "alt": "y"}]},
        ]}), encoding="utf-8")
    with app.test_client() as c:
        posts = {p["id"]: p for p in c.get(BASE + "/posts?view=all").get_json()["posts"]}
    _close_store(app)
    m1 = posts["feed:p1"]["media"][0]
    assert m1["ai_real"] == "yes" and m1["ai_source"] == "chatgpt" and m1["ai_by"] == "picture-maker"
    m2 = posts["feed:p2"]["media"][0]
    assert "ai_real" not in m2 and "ai_source" not in m2 and "ai_by" not in m2


def test_uploads_manifest_passes_the_fields_on(tmp_path, monkeypatch):
    app, _db, up_dir = _make_app(monkeypatch, tmp_path)
    uploads = up_dir / "image-gen"
    uploads.mkdir(parents=True)
    (uploads / "manifest.json").write_text(json.dumps({
        "tenant": "tenant-a",
        "items": [
            {"id": "img1", "title": "One", "url": "/uploads/image-gen/a.png",
             "ai_real": "no", "ai_source": "owner-photo", "ai_by": "owner"},
            {"id": "img2", "title": "Two", "url": "/uploads/image-gen/b.png"},
        ]}), encoding="utf-8")
    with app.test_client() as c:
        posts = {p["id"]: p for p in c.get(BASE + "/posts?view=all").get_json()["posts"]}
    _close_store(app)
    m1 = posts["img:img1"]["media"][0]
    assert m1["ai_real"] == "no" and m1["ai_source"] == "owner-photo" and m1["ai_by"] == "owner"
    m2 = posts["img:img2"]["media"][0]
    assert "ai_real" not in m2 and "ai_source" not in m2 and "ai_by" not in m2

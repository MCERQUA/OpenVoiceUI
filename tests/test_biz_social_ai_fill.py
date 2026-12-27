"""Filling in a missing AI answer never cancels an approval: the picture and the words are the same.

POST /posts/<id>/ai-answers fills gaps only; the version and its fingerprint stay as they are. Stand-ins only."""
import pytest

from test_biz_social_ai_answer import AGENT, BASE, SOURCE, _approve, _answered_media, _create, _post, _set_settings
from test_biz_social_ai_answer import client  # noqa: F401  (fixture)

BARE = {"url": "/uploads/a.png", "kind": "image", "alt": "x"}
OTHER = {"url": "/uploads/b.png", "kind": "image", "alt": "y"}


def _fill(client, pid, *answers, version=1, **more):
    return client.post(f"{BASE}/posts/{pid}/ai-answers", headers=AGENT,
                       json={"version": version, "answers": list(answers), "source": SOURCE, **more})


def _a(index=0, ai_real="yes", ai_source="picture tools", ai_by="business agent"):
    return {"index": index, "ai_real": ai_real, "ai_source": ai_source, "ai_by": ai_by}


def _approved(client, media):
    r = _create(client, media, send=True)
    assert r.status_code == 201, r.get_data(as_text=True)
    pid = r.get_json()["id"]
    assert _set_settings(client, publisher_mode="dry_run", undo_window_min=0).status_code == 200
    assert _approve(client, pid).status_code == 200
    return pid


def test_approval_stays_and_the_publisher_gets_the_answers(client):
    pid = _approved(client, [BARE, OTHER])
    before = _post(client, pid)
    r = _fill(client, pid, _a(0, "yes"), _a(1, "no", "owner's upload"))
    assert r.status_code == 200, r.get_data(as_text=True)
    after = _post(client, pid)
    assert after["verdict"]["verdict"] == "OWNER-APPROVED" and after["state"] == "approved"
    assert after["current_version"] == before["current_version"] == 1
    assert after["content"]["content_hash"] == before["content"]["content_hash"]
    assert [m["ai_real"] for m in after["content"]["media"]] == ["yes", "no"]
    b = client.get(f"{BASE}/posts/{pid}/publish-bundle", headers=AGENT)
    assert b.status_code == 200, b.get_data(as_text=True)
    assert [(m["ai_real"], m["ai_source"], m["ai_by"]) for m in b.get_json()["media"]] == [
        ("yes", "picture tools", "business agent"), ("no", "owner's upload", "business agent")]
    assert b.get_json()["content_hash"] == before["content"]["content_hash"]
    assert not [c for c in client.get(f"{BASE}/checks/{pid}").get_json()["checks"] if c["check"] == "ai_question"]


def test_a_partly_answered_post_still_names_the_open_picture(client):
    pid = _approved(client, [BARE, OTHER])
    assert _fill(client, pid, _a(0)).status_code == 200
    says = [c["says"] for c in client.get(f"{BASE}/checks/{pid}").get_json()["checks"] if c["check"] == "ai_question"]
    assert says == ["Picture 2: AI question not answered"]


@pytest.mark.parametrize("media, first", [([_answered_media("yes")], None), ([BARE], _a(0, "yes"))])
def test_it_only_fills_a_gap(client, media, first):
    pid = _approved(client, media)
    if first:
        assert _fill(client, pid, first).status_code == 200
    r = _fill(client, pid, _a(0, "no"))
    assert (r.status_code, r.get_json()["code"]) == (409, "already_answered")
    assert _post(client, pid)["content"]["media"][0]["ai_real"] == "yes"
    same = _fill(client, pid, _a(0, "yes"))
    assert same.status_code == 200 and same.get_json()["unchanged"] is True


def test_one_bad_answer_writes_nothing(client):
    pid = _approved(client, [BARE, OTHER])
    assert _fill(client, pid, _a(0), _a(1, "maybe")).status_code == 422
    assert "ai_real" not in _post(client, pid)["content"]["media"][0]


@pytest.mark.parametrize("bad", [
    _a(ai_real="Yes"), _a(ai_real=True), _a(ai_real=None), _a(ai_real=""), _a(ai_source=""), _a(ai_source="  "),
    _a(ai_by=None), _a(ai_by="x" * 81), _a(index=1), _a(index=-1), _a(index=True), _a(index="0"), "yes"])
def test_bad_answers_refused(client, bad):
    pid = _approved(client, [BARE])
    assert _fill(client, pid, bad).status_code == 422
    assert "ai_real" not in _post(client, pid)["content"]["media"][0]


@pytest.mark.parametrize("answers", [None, [], {}, "yes", [_a()] * 40])
def test_answers_must_be_a_short_list(client, answers):
    pid = _approved(client, [BARE])
    r = client.post(f"{BASE}/posts/{pid}/ai-answers", headers=AGENT, json={"version": 1, "answers": answers,
                                                                          "source": SOURCE})
    assert (r.status_code, r.get_json()["code"]) == (422, "bad_answers")


def test_the_version_must_be_the_one_on_screen(client):
    pid = _approved(client, [BARE])
    assert _fill(client, pid, _a(), version=2).status_code == 409
    assert _fill(client, pid, _a(), version=None).status_code == 428


def test_a_withdrawn_post_is_closed(client):
    pid = _approved(client, [BARE])
    assert client.post(f"{BASE}/posts/{pid}/withdraw", json={"version": 1, "reason": "x"}).status_code == 200
    r = _fill(client, pid, _a())
    assert (r.status_code, r.get_json()["code"]) == (409, "not_open")


def test_another_picture_does_not_inherit_and_the_same_one_keeps_its_answer(client):
    pid = _approved(client, [BARE])
    assert _fill(client, pid, _a()).status_code == 200
    assert client.post(f"{BASE}/posts/{pid}/media", json={"version": 1, **OTHER}).status_code == 200
    media = _post(client, pid)["content"]["media"]
    assert media[0]["ai_real"] == "yes" and "ai_real" not in media[1]


def test_a_copy_takes_the_answer_along(client):
    pid = _approved(client, [BARE])
    assert _fill(client, pid, _a()).status_code == 200
    r = client.post(f"{BASE}/posts/{pid}/reuse", json={"version": 1})
    assert r.status_code == 201, r.get_data(as_text=True)
    assert r.get_json()["content"]["media"][0]["ai_real"] == "yes"


def test_it_is_written_in_the_timeline(client):
    pid = _approved(client, [BARE])
    assert _fill(client, pid, _a()).status_code == 200
    ev = [e for e in client.get(f"{BASE}/posts/{pid}/timeline").get_json()["events"] if e["type"] == "soc_ai_answered"]
    assert len(ev) == 1 and ev[0]["diff"]["answers"] == [{"picture": 1, "ai_real": "yes", "ai_source": "picture tools",
                                                          "ai_by": "business agent"}]


def test_the_list_of_versions_shows_the_late_answer_on_the_current_version_only(client):
    pid = _approved(client, [BARE])
    assert _fill(client, pid, _a()).status_code == 200
    got = lambda: [v["media"][0].get("ai_real") for v in client.get(f"{BASE}/posts/{pid}/versions").get_json()["versions"]]
    assert got() == ["yes"]
    assert client.post(f"{BASE}/posts/{pid}/edit", json={"version": 1, "caption": "Other words"}).status_code == 200
    assert got() == [None, "yes"]                      # version 1 as it was stored, version 2 as it is now

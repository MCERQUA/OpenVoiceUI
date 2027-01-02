"""The room-tickets add-on: who gets a ticket, who does not, and what the ticket says."""
import base64
import hashlib
import hmac
import importlib.util
import json
import time
from pathlib import Path

import pytest
from flask import Flask, g

SECRET = "s" * 40
CONF = {"secret": SECRET, "rooms": {"space/arcade": {"url": "wss://relay.example/space/arcade", "invite": "https://guests.example/",
                                                     "hosts": {"user_one": "owner"}}}}


@pytest.fixture
def call(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "plugins" / "room-tickets" / "routes" / "room_tickets.py"
    spec = importlib.util.spec_from_file_location("room_tickets_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "UPLOADS_DIR", tmp_path)
    app = Flask(__name__)
    app.register_blueprint(mod.room_tickets_bp)     # as services/plugins.py does it: without a prefix
    who = {}

    @app.before_request
    def signed_in():
        if who.get("id"):
            g.clerk_user_id = who["id"]

    def go(user="user_one", conf=CONF, **kw):
        who["id"] = user
        if conf is not None:
            (tmp_path / ".room-tickets").mkdir(exist_ok=True)
            (tmp_path / ".room-tickets" / "config.json").write_text(conf if isinstance(conf, str) else json.dumps(conf))
        return app.test_client().post("/api/rooms/ticket", **kw)
    return go


def test_nothing_set_up_is_404(call):
    assert call(conf=None).status_code == 404


def test_host_gets_a_ticket_the_relay_can_check(call):
    res = call()
    body = res.get_json()
    assert res.status_code == 200 and res.headers["Cache-Control"] == "no-store"
    assert body["url"] == "wss://relay.example/space/arcade" and body["invite"] == "https://guests.example/"
    head, sign = body["ticket"].split(".")
    assert "=" not in body["ticket"]
    assert base64.urlsafe_b64decode(sign + "==") == hmac.new(SECRET.encode(), head.encode(), hashlib.sha256).digest()
    says = json.loads(base64.urlsafe_b64decode(head + "=" * (-len(head) % 4)))
    assert says["who"] == "owner" and says["room"] == "space/arcade" and 0 < says["exp"] - time.time() <= 120
    assert SECRET not in res.get_data(as_text=True)


@pytest.mark.parametrize("user", ["user_two", None, ""])
def test_everybody_else_is_403(call, user):
    assert call(user=user).status_code == 403


@pytest.mark.parametrize("room", ["space/other", "../arcade", 5, ["space/arcade"], ""])
def test_a_room_that_is_not_there_is_403(call, room):
    assert call(json={"room": room}).status_code == 403


def test_two_rooms_need_a_name(call):
    two = {"secret": SECRET, "rooms": {**CONF["rooms"], "space/hall": {"url": "wss://x", "hosts": {"user_one": "owner"}}}}
    assert call(conf=two).status_code == 403
    assert call(conf=two, json={"room": "space/hall"}).status_code == 200


@pytest.mark.parametrize("conf", ["{", "[]", json.dumps({"secret": "short", "rooms": {}}), json.dumps({"secret": SECRET})])
def test_a_broken_file_is_said_and_gives_nothing(call, conf):
    assert call(conf=conf).status_code == 503


def test_settings_behind_a_link_are_not_read(call, tmp_path):
    other = tmp_path / "elsewhere.json"
    other.write_text(json.dumps(CONF))
    (tmp_path / ".room-tickets").mkdir()
    (tmp_path / ".room-tickets" / "config.json").symlink_to(other)
    assert call(conf=None).status_code == 503


def test_per_room_secret_overrides_default_and_fallback_works(call):
    room_secret = "r" * 40  # not-a-key: synthetic test fixture
    multi = {
        "secret": SECRET,  # not-a-key: synthetic test fixture
        "rooms": {
            "danielle/arcade": {"url": "wss://rooms.jam-bot.com/danielle/arcade", "hosts": {"user_one": "owner"}},
            "tidemark/island": {
                "url": "wss://open-rooms.jam-bot.com/tidemark/island",
                "secret": room_secret,  # not-a-key: synthetic test fixture
                "hosts": {"user_one": "owner"},
            },
        },
    }
    # Room with explicit secret signs using room_secret (not top-level SECRET)
    res_tm = call(conf=multi, json={"room": "tidemark/island"})
    assert res_tm.status_code == 200
    body_tm = res_tm.get_json()
    head_tm, sig_tm = body_tm["ticket"].split(".")
    assert base64.urlsafe_b64decode(sig_tm + "==") == hmac.new(room_secret.encode(), head_tm.encode(), hashlib.sha256).digest()
    assert base64.urlsafe_b64decode(sig_tm + "==") != hmac.new(SECRET.encode(), head_tm.encode(), hashlib.sha256).digest()
    assert room_secret not in res_tm.get_data(as_text=True)
    assert SECRET not in res_tm.get_data(as_text=True)

    # Sibling room without per-room secret falls back to top-level SECRET
    res_arc = call(conf=multi, json={"room": "danielle/arcade"})
    assert res_arc.status_code == 200
    head_a, sig_a = res_arc.get_json()["ticket"].split(".")
    assert base64.urlsafe_b64decode(sig_a + "==") == hmac.new(SECRET.encode(), head_a.encode(), hashlib.sha256).digest()


@pytest.mark.parametrize("bad_secret", ["short", "", None, 12345])
def test_invalid_per_room_secret_fails_closed_503(call, bad_secret):
    bad_conf = {
        "secret": SECRET,  # not-a-key: synthetic test fixture
        "rooms": {
            "tidemark/island": {
                "url": "wss://open-rooms.jam-bot.com/tidemark/island",
                "secret": bad_secret,  # not-a-key: parametrized invalid test value
                "hosts": {"user_one": "owner"},
            }
        },
    }
    assert call(conf=bad_conf, json={"room": "tidemark/island"}).status_code == 503

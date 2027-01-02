"""POST /api/rooms/ticket: a signed-in person opens a shared room as its host.

The room itself runs elsewhere (a relay for several people). It believes a host only with a ticket signed here:

    ticket = base64url(JSON {who, room, exp}) + "." + base64url(HMAC-SHA256(secret, first part))

Settings, one file on the server, never in the browser: UPLOADS_DIR/.room-tickets/config.json

    {"secret": "<32 characters or more, default for this account's rooms>",
     "rooms": {"space/room": {"url": "wss://relay.example/space/room",
                              "secret": "<optional per-room secret >=32 chars; overrides top-level secret>",
                              "invite": "https://guests.example/",
                              "hosts": {"<id of the signed-in account>": "<the host's id in the relay's settings>"}}}}

No file = 404, as if the add-on were not there. Only the person's own sign-in counts: the agent key opens no room.
"""

import base64
import hashlib
import hmac
import json
import logging
import re
import time

from flask import Blueprint, g, jsonify, request

from services.paths import UPLOADS_DIR
from services.safe_open import read_beneath

logger = logging.getLogger(__name__)
room_tickets_bp = Blueprint("room_tickets", __name__)

ROOM = re.compile(r"[a-z0-9][a-z0-9-]{0,40}/[a-z0-9][a-z0-9-]{0,40}")
LIFE = 110          # seconds; the relay refuses anything longer than two minutes


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_ticket(secret, who, room, now=None):
    exp = int(now if now is not None else time.time()) + LIFE
    head = _b64(json.dumps({"who": who, "room": room, "exp": exp}, separators=(",", ":")).encode())
    return head + "." + _b64(hmac.new(secret.encode(), head.encode(), hashlib.sha256).digest())


def _settings():
    """The settings, None when there are none. A broken file raises: it must not look like 'not set up'. A link is never followed."""
    try:
        text = read_beneath(UPLOADS_DIR, ".room-tickets/config.json", 65536).decode("utf-8")
    except FileNotFoundError:
        return None
    conf = json.loads(text)
    if not isinstance(conf.get("secret"), str) or len(conf["secret"]) < 32 or not isinstance(conf.get("rooms"), dict):
        raise ValueError("secret or rooms missing")
    for entry in conf["rooms"].values():
        if isinstance(entry, dict) and "secret" in entry:
            if not isinstance(entry["secret"], str) or len(entry["secret"]) < 32:
                raise ValueError("room secret invalid")
    return conf


def _answer(body, status=200):
    res = jsonify(body)
    res.status_code = status
    res.headers["Cache-Control"] = "no-store"
    return res


@room_tickets_bp.route("/api/rooms/ticket", methods=["POST"])   # the whole address: the app does not read "prefix" in plugin.json
def ticket():
    try:
        conf = _settings()
    except (OSError, ValueError, AttributeError) as e:
        logger.error("room tickets: settings cannot be read (%s)", type(e).__name__)
        return _answer({"error": "Rooms are not set up correctly"}, 503)
    if conf is None:
        return _answer({"error": "No rooms here"}, 404)
    asked = request.get_json(silent=True)
    room = asked.get("room") if isinstance(asked, dict) else None
    if room is None and len(conf["rooms"]) == 1:
        room = next(iter(conf["rooms"]))
    entry = conf["rooms"].get(room) if isinstance(room, str) and ROOM.fullmatch(room) else None
    user = getattr(g, "clerk_user_id", None)
    who = entry.get("hosts", {}).get(user) if isinstance(entry, dict) and user else None
    if not who:                 # same answer for an unknown room and for somebody who is not its host
        return _answer({"error": "Not a host of this room"}, 403)
    room_secret = entry.get("secret") or conf["secret"]
    return _answer({"ticket": make_ticket(room_secret, who, room), "url": entry.get("url"), "invite": entry.get("invite")})

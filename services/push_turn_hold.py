"""
Hold background (proactive) pushes while the same user's voice turn is open.

A background job that finishes while the owner is mid-conversation used to land
its push straight into the open turn: a chat bubble, a canvas page and spoken
audio in the middle of the agent's own reply. Owners corrected the agent for it
(two corrections in six hours on one tenant, 2026-12-02).

How it works:
  * routes/conversation.py opens a turn when POST /api/conversation starts and
    closes it when the turn's text_done is written, or when the turn ends any
    other way (error, client disconnect, a non-streamed reply returned). Turns
    are keyed by the Clerk user id of the request (None when Clerk is off), so
    one user's turn never holds another user's pushes.
  * Each push socket writer (/ws/push and /ws/clawdbot in server.py) runs its
    outbound frames through a SocketHold for that socket's user. A
    proactive_message frame that arrives while that user has a turn open is
    held in a per-socket FIFO and logged; every other frame (keepalives,
    gateway relays) passes straight through.
  * Held frames are written, in arrival order, as soon as the turn closes.
    A frame is never held longer than MAX_HOLD_S even if the turn stays open
    (a turn whose close never fires cannot strand a push), and a full hold
    releases its OLDEST frame rather than dropping anything.
  * The hold sits at the socket writer, after delivery was counted, so the
    "seen" count push_proactive_message returns (and the offline relay that
    keys on it) is unchanged: a visible tab still gets the push, just after
    the turn.

Every decision logs one greppable line starting "proactive_push ":
  proactive_push queued_during_turn n=<held> ...   held because a turn is open
  proactive_push flushed reason=turn_closed n=<k>  held frames written after the turn
  proactive_push flushed reason=max_hold n=<k>     held too long, written anyway
  proactive_push hold_overflow released_oldest ... hold full, oldest written now
  proactive_push hold_lost_on_socket_close n=<k>   the socket closed while holding

Fail-open: callers treat any error here as "no hold", so a bug in this module
can delay a push by at most MAX_HOLD_S and can never block one.
"""

import json
import logging
import os
import threading
import time
import uuid
from collections import deque

logger = logging.getLogger(__name__)


def _env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return float(default)


# Longest a single push is held while a turn stays open. A normal voice reply
# reaches text_done well inside this; a turn still open after it is a long tool
# run, and a finished background result should not wait on it any longer.
MAX_HOLD_S = _env_float("PUSH_TURN_MAX_HOLD_S", 120.0)
# Most pushes one socket holds at once; past it the oldest is written at once.
MAX_HELD = max(1, int(_env_float("PUSH_TURN_MAX_HELD", 20)))
# A turn record older than this is treated as closed and logged (its close was
# lost). Longer than the stream's own 600 s hard timeout.
TURN_STALE_S = _env_float("PUSH_TURN_STALE_S", 900.0)
# Writer re-check interval while it holds something.
POLL_S = 0.5

_lock = threading.Lock()
_turns = {}   # token -> {"user": key, "t": monotonic open time, "label": str}


def _key(user_id):
    return user_id or ""


def _mask(key):
    return ("..." + key[-6:]) if key else "none"


def open_turn(user_id, label=""):
    """Record that user_id's voice turn started. Returns the token close_turn takes."""
    tok = uuid.uuid4().hex[:12]
    key = _key(user_id)
    with _lock:
        _turns[tok] = {"user": key, "t": time.monotonic(), "label": label}
        n = sum(1 for r in _turns.values() if r["user"] == key)
    logger.info(f"proactive_push turn_open token={tok} user={_mask(key)} open={n}")
    return tok


def close_turn(token, reason="text_done"):
    """Record that the turn ended. Idempotent: a second close is a no-op (False)."""
    if not token:
        return False
    with _lock:
        rec = _turns.pop(token, None)
    if rec is None:
        return False
    dur_ms = int((time.monotonic() - rec["t"]) * 1000)
    logger.info(f"proactive_push turn_closed token={token} reason={reason} "
                f"user={_mask(rec['user'])} turn_ms={dur_ms}")
    return True


def turn_open(user_id, now=None):
    """True while user_id has a voice turn open (stale records expire here)."""
    now = time.monotonic() if now is None else now
    key = _key(user_id)
    expired = []
    with _lock:
        for tok, rec in list(_turns.items()):
            if now - rec["t"] > TURN_STALE_S:
                expired.append((tok, _turns.pop(tok)))
        is_open = any(r["user"] == key for r in _turns.values())
    for tok, rec in expired:
        logger.warning(f"proactive_push turn_expired token={tok} user={_mask(rec['user'])} "
                       f"after {TURN_STALE_S:.0f}s with no close — treated as closed")
    return is_open


def open_turn_count():
    with _lock:
        return len(_turns)


def is_proactive(frame):
    """True for a proactive_message frame (the only kind that is ever held)."""
    if not isinstance(frame, str) or "proactive_message" not in frame[:80]:
        return False
    try:
        return json.loads(frame).get("type") == "proactive_message"
    except (TypeError, ValueError, AttributeError):
        return False


def _preview(frame):
    try:
        return (json.loads(frame).get("text") or "")[:60].replace("\n", " ")
    except (TypeError, ValueError, AttributeError):
        return ""


class SocketHold:
    """Outbound gate for ONE push socket. Only that socket's writer thread uses it."""

    def __init__(self, user_id, label="push"):
        self.user_id = user_id
        self.label = label
        self._held = deque()   # (monotonic time held, frame), oldest first

    @property
    def held(self):
        return len(self._held)

    def wait_s(self, default):
        """How long the writer may block on its queue before calling due()."""
        return min(default, POLL_S) if self._held else default

    def offer(self, frame, now=None):
        """Take one frame from the socket's queue. Returns the frames to write now, in order."""
        now = time.monotonic() if now is None else now
        out = self.due(now)
        if not is_proactive(frame):
            out.append(frame)
            return out
        # Frames still held after due() mean the turn is open (due() releases
        # everything once it closes), so this one queues behind them in order.
        if not self._held and not turn_open(self.user_id, now):
            out.append(frame)
            return out
        self._held.append((now, frame))
        logger.info(f"proactive_push queued_during_turn n={len(self._held)} socket={self.label} "
                    f"user={_mask(_key(self.user_id))} text={_preview(frame)!r}")
        if len(self._held) > MAX_HELD:
            _, oldest = self._held.popleft()
            out.append(oldest)
            logger.warning(f"proactive_push hold_overflow released_oldest socket={self.label} "
                           f"held={len(self._held)} max={MAX_HELD}")
        return out

    def due(self, now=None):
        """Frames whose hold has ended: all of them once the turn closed, else the ones held MAX_HOLD_S."""
        if not self._held:
            return []
        now = time.monotonic() if now is None else now
        if not turn_open(self.user_id, now):
            waited_ms = int((now - self._held[0][0]) * 1000)
            out = [f for _, f in self._held]
            self._held.clear()
            logger.info(f"proactive_push flushed reason=turn_closed n={len(out)} socket={self.label} "
                        f"waited_ms={waited_ms}")
            return out
        out = []
        while self._held and now - self._held[0][0] >= MAX_HOLD_S:
            out.append(self._held.popleft()[1])
        if out:
            logger.warning(f"proactive_push flushed reason=max_hold n={len(out)} socket={self.label} "
                           f"max_hold_s={MAX_HOLD_S:.0f} (turn still open)")
        return out

    def lost_on_close(self):
        """The socket closed: log anything still held (it cannot be written any more)."""
        if self._held:
            n = len(self._held)
            logger.warning(f"proactive_push hold_lost_on_socket_close n={n} socket={self.label} "
                           f"first={_preview(self._held[0][1])!r}")
            self._held.clear()
            return n
        return 0

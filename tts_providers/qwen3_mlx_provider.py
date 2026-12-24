"""
Qwen3-TTS over a tailnet HTTP stream — provider id ``qwen3-mlx``.

Talks to one or more self-hosted servers that run Qwen3-TTS (mlx-audio on an
Apple-silicon node, or the same contract on a GPU box) and speak
reference-cloned voices. This is the same stream the voice bot's ``ttsOpen``
uses, so a profile on this provider sounds like the bot:

    GET  <base>/health      -> {"ok": true, "model": "...", "loaded": true, "voices": [...]}
    POST <base>/tts/stream  {"text": "<one sentence>", "voice": "<id>", "chunk": 6}
                            headers X-Caller / X-Purpose (no auth on the tailnet servers)
                            -> 200, raw s16le MONO PCM, no WAV header, no framing;
                               the rate is in X-Sample-Rate (24000 when absent);
                               the stream ends when the response ends. Non-200 = failure.

What this provider guarantees:
  * A LIST of hosts, tried in order (QWEN_MLX_TTS_URLS). A host that is down,
    busy past its first-byte timeout, missing the voice, or failing is skipped
    and the next one is tried, all inside one per-sentence budget.
  * FIRST-BYTE TIMEOUT per host (``timeout_ms``): the time from sending the
    request to the first byte of AUDIO. The server only answers once it holds
    its one-at-a-time generation lock, so this is the "is it free" timeout.
  * BUSY IS NOT DOWN. A /health GET can hang while a line is mid-generation.
    A health read that times out on an OPEN port marks the host BUSY: it keeps
    the voices it last reported and is tried after the free hosts. Only a
    refused/unreachable connection marks it DOWN.
  * STICKY DEMOTION (voice-assets DECISIONS 2026-11-09: "no real line pays to
    find out if a dead primary is back"). A REAL line that gets no audio from a
    host (first-byte timeout, or the connection is accepted and closes/drops
    before any audio) demotes that host for real lines. A demoted host is not
    health-checked or asked on the reply path, so with one host the reply goes
    straight to the fallback with no added silence. An OFF-PATH recheck (a
    background thread, every QWEN_MLX_TTS_RECHECK_S) asks it for a short line,
    waits for the first audio byte, then aborts; that proof of speech restores
    it. A bare /health or TCP connect is not proof. A BUSY reading from a /health
    that hangs while the shared generator works is NOT a demotion: that host
    stays tryable (the normal shared-generator case).
  * VOICE PRE-CHECK. A host is only asked for a voice its /health listed. A
    voice no reachable host serves raises TTSVoiceNotFoundError, which
    services/tts.py treats as "fall back now" — the servers have no
    unknown-voice contract, so asking anyway could play a wrong voice.
  * VOICE ALLOW-LIST, fail closed. Only ids named in QWEN_MLX_TTS_VOICES are
    offered or spoken, minus any id matching QWEN_MLX_TTS_DENY_PREFIXES.
    Unset allow-list = no voice is allowed. The stream port is UNAUTHENTICATED
    on the tailnet and the servers carry voices that are not this tenant's
    (other tenants' voices, real people's clones), so this list is the guard.
  * ONE request per SENTENCE (long generations drift off the reference voice);
    every sentence's PCM is stitched into ONE WAV for the rest of the pipeline.
  * ONE request in flight per process (module-level lock).
  * CLEAR FAILURES within budget. Everything raises, so services/tts.py falls
    back (profile ``voice.fallback_provider`` first, then the chain in
    config/tts-fallback.json) inside the sentence's TTS window.

Configuration (environment; the tenant's compose .env — never the profile, so a
profile edit can neither add a host nor widen the voice list):
  QWEN_MLX_TTS_URLS           host list. JSON: [{"url": "http://h:61212/tts/stream", "timeout_ms": 6000}, ...]
                              (the bot's tts_stream_urls shape; plain strings allowed), or
                              CSV: "http://h:61212|6000,http://h2:61212". A trailing /tts/stream is optional.
  QWEN_MLX_TTS_URL            single host (used when QWEN_MLX_TTS_URLS is unset). Neither set = inactive.
  QWEN_MLX_TTS_VOICES         comma-separated allowed voice ids (required)
  QWEN_MLX_TTS_DENY_PREFIXES  comma-separated id prefixes that are never allowed
  QWEN_MLX_TTS_DEFAULT_VOICE  default voice (must be allowed; else first allowed)
  QWEN_MLX_TTS_CHUNK          server "chunk" steps (default 6)
  QWEN_MLX_TTS_CALLER         X-Caller header (default "openvoiceui")
  QWEN_MLX_TTS_PURPOSE        X-Purpose header (default "voice")
  QWEN_MLX_TTS_FIRST_BYTE_MS  default first-byte timeout per host (default 6000)
  QWEN_MLX_TTS_READ_TIMEOUT   seconds of silence allowed between audio reads after the first byte (default 8)
  QWEN_MLX_TTS_SENTENCE_BUDGET_MS  total ms one sentence may spend across all hosts (default 12000)
  QWEN_MLX_TTS_HEALTH_TIMEOUT seconds for a /health read (default 2)
  QWEN_MLX_TTS_CONNECT_TIMEOUT seconds for a TCP connect (default 2)
  QWEN_MLX_TTS_LOCK_TIMEOUT   max seconds to wait for the in-flight slot (default 30, capped by the budget)
  QWEN_MLX_TTS_DEMOTE_AFTER   consecutive real-line no-audio failures that demote a host (default 1, min 1)
  QWEN_MLX_TTS_RECHECK_S      seconds between off-path rechecks of a demoted host (default 30)
  QWEN_MLX_TTS_RECHECK_TEXT   the short line a recheck asks for (default "Checking in.")
  QWEN_MLX_TTS_TOKEN_FILE     optional: file holding a bearer token sent as Authorization on every call
  QWEN_MLX_TTS_TOKEN          optional: the bearer token itself (used when no _FILE is set)
                              Neither set = no Authorization header (the tailnet stream servers take none).
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

import httpx

from .base_provider import (
    TTSProvider,
    TTSConfigurationError,
    TTSGenerationError,
    TTSVoiceNotFoundError,
)

logger = logging.getLogger(__name__)

PROVIDER_ID = "qwen3-mlx"
MIN_SENTENCE_CHARS = 40
DEFAULT_SAMPLE_RATE = 24000

_HEALTH_TTL = {"ok": 30.0, "busy": 5.0, "down": 10.0, "bad": 10.0}
# Content types a PCM stream may arrive with. An error page (text/html, JSON) is
# refused so it is never played as noise. Absent = the bare bot.js contract.
_PCM_TYPES = ("audio/pcm", "audio/l16", "audio/raw", "application/octet-stream")

# base url -> {"state": ok|busy|down|bad, "checked_at", "voices", "model", "error"}
_HEALTH: Dict[str, Dict[str, Any]] = {}
_HEALTH_LOCK = threading.Lock()
# Measured first-byte latency per host (EWMA, ms) — orders healthy hosts fastest first, so
# a slow primary yields to the fallback host (primary node <-> fallback node) by measurement, not by
# list position alone. A host failure counts as its full first-byte timeout.
_LAT: Dict[str, float] = {}
_LAT_ALPHA = 0.3
# Which host served the last generate_speech() on THIS thread (voice-tool timing log).
_TLS = threading.local()
# Requests in flight per host from THIS app. A mac node renders one request at a time, so
# each in-flight request is queue time for the next one: parallel voice-tool segments then
# spread to another host that serves the voice instead of queueing on the fastest.
_HOST_INFLIGHT: Dict[str, int] = {}


def _inflight(base: str, delta: int) -> None:
    with _HEALTH_LOCK:
        _HOST_INFLIGHT[base] = max(0, _HOST_INFLIGHT.get(base, 0) + delta)


def _note_latency(base: str, ms: float) -> None:
    with _HEALTH_LOCK:
        prev = _LAT.get(base)
        _LAT[base] = ms if prev is None else (_LAT_ALPHA * ms + (1 - _LAT_ALPHA) * prev)


def host_latency_ms() -> Dict[str, float]:
    with _HEALTH_LOCK:
        return dict(_LAT)


def last_host_on_thread() -> Optional[str]:
    return getattr(_TLS, "host", None)

class _HostSlots:
    """In-flight requests per process, capped at ONE PER STREAM HOST (re-read from env on
    every acquire). One host = the old single lock, unchanged. Two hosts (node A +
    node B) = two requests at once, and the ranking below sends the second one to the
    host that is not already rendering, so parallel voice segments really run in parallel."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._n = 0
        self._q: List[object] = []   # FIFO: segment 1 of a reply gets the host before segment 2

    def _cap(self) -> int:
        try:
            return max(1, len({b for b, _ in stream_hosts()}))
        except Exception:  # noqa: BLE001
            return 1

    def acquire(self, blocking: bool = True, timeout: Optional[float] = None) -> bool:
        end = None if timeout is None else time.monotonic() + max(0.0, timeout)
        me = object()
        with self._cond:
            self._q.append(me)
            try:
                while self._n >= self._cap() or self._q[0] is not me:
                    if not blocking:
                        return False
                    left = None if end is None else end - time.monotonic()
                    if left is not None and left <= 0:
                        return False
                    self._cond.wait(left)
                self._n += 1
                return True
            finally:
                self._q.remove(me)
                self._cond.notify_all()

    def release(self) -> None:
        with self._cond:
            self._n = max(0, self._n - 1)
            self._cond.notify_all()


# In-flight slots: parallel sentence / segment threads queue here.
_INFLIGHT = _HostSlots()


def _rank_hosts(hosts: List[Tuple[str, int]]) -> List[Tuple[str, int]]:
    """Free hosts before health-busy ones; within each, by measured first-byte EWMA plus a
    penalty per request this app already has in flight there; then list order (so an
    unmeasured host is tried in configured order and gets measured)."""
    pen = _float_env("QWEN_MLX_TTS_INFLIGHT_PENALTY_MS", 1500.0)
    order = {b: i for i, (b, _) in enumerate(stream_hosts())}
    with _HEALTH_LOCK:
        lat, busy_n = dict(_LAT), dict(_HOST_INFLIGHT)
        state = {b: (_HEALTH.get(b) or {}).get("state") for b, _ in hosts}

    def _k(h):
        return (state.get(h[0]) == "busy", lat.get(h[0], 0.0) + busy_n.get(h[0], 0) * pen,
                order.get(h[0], 0))
    return sorted(hosts, key=_k)

# The last generate_speech() outcome, for the shadow check (logs + get_info()).
_LAST: Dict[str, Any] = {}

# Sticky demotion (guarded by _HEALTH_LOCK).
# base url -> {"since", "reason", "voice", "rechecks", "token"}; a host listed here is
# never health-checked or asked on a reply's path until an off-path recheck restores it.
_DEMOTED: Dict[str, Dict[str, Any]] = {}
# base url -> consecutive real-line no-audio failures (reset by any real success)
_NOAUDIO_FAILS: Dict[str, int] = {}


def reset_state() -> None:
    """Forget every cached health reading and the last outcome (tests, config change)."""
    with _HEALTH_LOCK:
        _HEALTH.clear()
        _LAST.clear()
        _DEMOTED.clear()          # a running recheck thread sees its token gone and exits
        _NOAUDIO_FAILS.clear()


# ── configuration helpers (read live so an env change is honoured) ───────────

def _csv_env(name: str) -> List[str]:
    return [v.strip() for v in os.getenv(name, "").split(",") if v.strip()]


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def _normalise_base(url: str) -> Optional[str]:
    """'http://h:61212/tts/stream' or 'http://h:61212/' -> 'http://h:61212'. Non-http(s) -> None."""
    u = (url or "").strip().rstrip("/")
    if u.endswith("/tts/stream"):
        u = u[: -len("/tts/stream")].rstrip("/")
    parts = urlsplit(u)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return u


def stream_hosts() -> List[Tuple[str, int]]:
    """[(base_url, first_byte_timeout_ms)] in the configured order, de-duplicated."""
    default_fb = int(_float_env("QWEN_MLX_TTS_FIRST_BYTE_MS", 6000))
    raw = os.getenv("QWEN_MLX_TTS_URLS", "").strip()
    items: List[Tuple[str, Any]] = []
    if raw:
        if raw.startswith("["):
            try:
                for e in json.loads(raw):
                    if isinstance(e, str):
                        items.append((e, None))
                    elif isinstance(e, dict) and isinstance(e.get("url"), str):
                        items.append((e["url"], e.get("timeout_ms")))
            except ValueError:
                logger.warning("[Qwen3Mlx] QWEN_MLX_TTS_URLS is not valid JSON; no hosts from it")
        else:
            for part in raw.split(","):
                part = part.strip()
                if not part:
                    continue
                url, _, ms = part.partition("|")
                items.append((url, ms or None))
    else:
        single = os.getenv("QWEN_MLX_TTS_URL", "").strip()
        if single:
            items.append((single, None))
    out: List[Tuple[str, int]] = []
    seen = set()
    for url, ms in items:
        base = _normalise_base(url)
        if not base or base in seen:
            if not base:
                logger.warning(f"[Qwen3Mlx] ignoring stream host {url!r} (not an http(s) URL)")
            continue
        seen.add(base)
        try:
            fb = int(ms) if ms not in (None, "") else default_fb
        except (TypeError, ValueError):
            fb = default_fb
        out.append((base, max(100, fb)))
    return out


def _base_url() -> str:
    """First configured host (back-compat helper); '' when none."""
    hosts = stream_hosts()
    return hosts[0][0] if hosts else ""


def voice_denied(voice: Optional[str]) -> bool:
    """True when `voice` matches a deny prefix (cloned real people / other tenants'
    personas). Nothing overrides a deny: not the voice tool, not an owner grant."""
    return bool(voice) and any(voice.startswith(p) for p in _csv_env("QWEN_MLX_TTS_DENY_PREFIXES"))


def _owner_granted() -> List[str]:
    """Voices the tenant OWNER asked their agent to speak in (voice tool STICK,
    services/voice_tool_state.py). Extends the env allow-list; never a deny."""
    try:
        from services.voice_tool_state import mlx_granted_voices
        return list(mlx_granted_voices())
    except Exception:  # noqa: BLE001 — a state read must never break speech
        return []


def voice_allowed(voice: Optional[str]) -> bool:
    """True only if `voice` is on the allow-list (env QWEN_MLX_TTS_VOICES, the tenant's
    DEFAULT set, plus voices the owner explicitly granted through the voice tool) and
    matches no deny prefix."""
    if not voice or voice_denied(voice):
        return False
    if voice in _csv_env("QWEN_MLX_TTS_VOICES"):
        return True
    # A grant only ever unlocks a STOCK voice (tool prefix): the state file sits on a volume
    # an agent can write, so a hand-added grant must not reach another business's persona.
    return voice in _owner_granted() and any(voice.startswith(p) for p in _tool_prefixes())


def _tool_prefixes() -> List[str]:
    return (_csv_env("QWEN_MLX_TTS_TOOL_PREFIXES")
            if os.getenv("QWEN_MLX_TTS_TOOL_PREFIXES") is not None else ["el-"])


def served_voices() -> List[str]:
    """Voices the reachable stream hosts report (last health read), deduped."""
    out: List[str] = []
    with _HEALTH_LOCK:
        for base, _ in stream_hosts():
            st = _HEALTH.get(base)
            if st and st.get("state") in ("ok", "busy"):
                for v in st.get("voices") or []:
                    if v not in out:
                        out.append(v)
    return out


def tool_voice_ok(voice: Optional[str]) -> bool:
    """May the voice TOOL (per-segment markup / saved story) use `voice`?
    Allowed set, or a served voice whose name starts with a tool prefix
    (QWEN_MLX_TTS_TOOL_PREFIXES, default "el-": the stock library voices, never a
    personal *-local-mc clone) — and never a denied voice."""
    if not voice or voice_denied(voice):
        return False
    if voice_allowed(voice):
        return True
    return any(voice.startswith(p) for p in _tool_prefixes() if p) and voice in served_voices()


def tool_voices() -> List[str]:
    """Every voice the tool may use right now (allowed first, then stock served)."""
    out = [v for v in _csv_env("QWEN_MLX_TTS_VOICES") + _owner_granted() if voice_allowed(v)]
    for v in served_voices():
        if v not in out and tool_voice_ok(v):
            out.append(v)
    return out


_TAG_PAUSE = {"pause", "breath", "breathe", "inhale", "exhale", "sigh", "gasp", "beat", "silence"}
_TAG_VOCAL = {"laugh": "Ha ha...", "laughs": "Ha ha...", "laughing": "Ha ha...",
              "chuckle": "Heh...", "chuckles": "Heh...", "giggle": "Heh heh...",
              "snicker": "Heh..."}
_TAG_RE = re.compile(r'\[\s*([A-Za-z][A-Za-z _-]{0,24}?)\s*\]')
_ASTERISK_ACTION_RE = re.compile(r'\*[^*\n]{1,60}\*')


def sanitize_nonverbal_tags(text: str) -> str:
    """Never speak emotion/stage tags. Qwen3-TTS has no non-verbal tokens, so
    [pause]/[breath]/[sigh]... become an ellipsis (a natural pause), [laugh]/
    [chuckle] become a spoken 'Ha ha...'/'Heh...', any other short [tag] and
    *asterisk actions* are dropped. Spoken words are kept."""
    def _tag(m):
        k = m.group(1).strip().lower().replace('-', ' ').replace('_', ' ')
        if k in _TAG_VOCAL:
            return ' ' + _TAG_VOCAL[k] + ' '
        if k in _TAG_PAUSE:
            return '... '
        return ' '
    text = _TAG_RE.sub(_tag, text)
    text = _ASTERISK_ACTION_RE.sub(' ', text)
    text = text.replace('*', '')
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r'(?:\.\.\.\s*){2,}', '... ', text)   # collapse stacked pauses
    text = re.sub(r'\s+([,.!?])', r'\1', text) if False else text
    return text.strip()


def split_sentences(text: str, min_chars: int = MIN_SENTENCE_CHARS) -> List[str]:
    """Split on sentence boundaries; merge fragments shorter than min_chars.

    A short fragment joins the FOLLOWING sentence; a short tail joins the
    previous one. Text with no boundary comes back as a single item.
    """
    parts = [p.strip() for p in re.split(r'(?<=[.!?])\s+', text.strip()) if p.strip()]
    out: List[str] = []
    carry = ""
    for p in parts:
        cur = (carry + " " + p).strip() if carry else p
        if len(cur) < min_chars:
            carry = cur
            continue
        out.append(cur)
        carry = ""
    if carry:
        if out:
            out[-1] = out[-1] + " " + carry
        else:
            out.append(carry)
    return out


def pcm_to_wav(pcm: bytes, sample_rate: int, channels: int = 1, bits: int = 16) -> bytes:
    """Wrap raw little-endian PCM in a canonical 44-byte RIFF/WAVE header."""
    block_align = channels * (bits // 8)
    byte_rate = sample_rate * block_align
    return (struct.pack('<4sI4s', b'RIFF', 36 + len(pcm), b'WAVE')
            + struct.pack('<4sIHHIIHH', b'fmt ', 16, 1, channels, sample_rate,
                          byte_rate, block_align, bits)
            + struct.pack('<4sI', b'data', len(pcm))
            + pcm)


def _auth_headers() -> dict:
    """Optional bearer for servers that require one (e.g. the GPU-box trial TTS). Read on every call so a rotated
    token file is picked up without a restart; an unreadable file means no header, and the server's 401 is then
    the visible error."""
    tok = ""
    path = os.getenv("QWEN_MLX_TTS_TOKEN_FILE", "").strip()
    if path:
        try:
            tok = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            tok = ""
    if not tok:
        tok = os.getenv("QWEN_MLX_TTS_TOKEN", "").strip()
    return {"Authorization": f"Bearer {tok}"} if tok else {}


# ── health: ok / busy / down, per host ───────────────────────────────────────

def _set_health(base: str, **fields) -> Dict[str, Any]:
    with _HEALTH_LOCK:
        cur = _HEALTH.setdefault(base, {"state": None, "checked_at": 0.0, "voices": [],
                                        "model": None, "error": None})
        cur.update(fields)
        cur["checked_at"] = time.time()
        return dict(cur)


def check_health(base: str, force: bool = False) -> Dict[str, Any]:
    """GET <base>/health with a per-state cache. Returns a copy of the host's state.

    ok   — 200 + ok:true; `voices` refreshed.
    busy — the connection was ACCEPTED but no answer came in time (the server
           holds its generation lock): keeps the voices it last reported.
    down — connect refused / unreachable / connect timeout.
    bad  — answered, but not a usable health reply (non-200, ok:false, junk).
    """
    now = time.time()
    with _HEALTH_LOCK:
        cur = _HEALTH.get(base)
        if (not force and cur and cur.get("state")
                and now - cur["checked_at"] < _HEALTH_TTL.get(cur["state"], 10.0)):
            return dict(cur)
    timeout = httpx.Timeout(connect=_float_env("QWEN_MLX_TTS_CONNECT_TIMEOUT", 2.0),
                            read=_float_env("QWEN_MLX_TTS_HEALTH_TIMEOUT", 2.0),
                            write=2.0, pool=2.0)
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.get(f"{base}/health", headers=_auth_headers())
        if r.status_code != 200:
            return _set_health(base, state="bad", error=f"health HTTP {r.status_code}")
        body = r.json()
        if not body.get("ok"):
            return _set_health(base, state="bad", error="server reports ok=false")
        voices = [v for v in (body.get("voices") or []) if isinstance(v, str)]
        return _set_health(base, state="ok", voices=voices, model=body.get("model"), error=None)
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        return _set_health(base, state="down", error=f"unreachable: {type(e).__name__}")
    except httpx.ReadTimeout:
        return _set_health(base, state="busy", error="health read timed out on an open port (busy)")
    except Exception as e:  # bad JSON, protocol error
        return _set_health(base, state="bad", error=f"bad health reply: {type(e).__name__}")


def _voice_refused(base: str, voice: str) -> bool:
    """True only when the host says this caller may not use `voice` (`voice_permitted: false` on
    /health?voice=). A host that does not answer that question is never read as a refusal."""
    timeout = httpx.Timeout(connect=_float_env("QWEN_MLX_TTS_CONNECT_TIMEOUT", 2.0),
                            read=_float_env("QWEN_MLX_TTS_HEALTH_TIMEOUT", 2.0),
                            write=2.0, pool=2.0)
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.get(f"{base}/health", params={"voice": voice}, headers=_auth_headers())
        return r.status_code == 200 and r.json().get("voice_permitted") is False
    except Exception:  # the caller is already failing over; this only picks the wording
        return False


def _any_host_ok() -> bool:
    return any(check_health(b)["state"] in ("ok", "busy") for b, _ in stream_hosts())


# ── one sentence, one host ───────────────────────────────────────────────────

class _HostFailure(Exception):
    """One host could not serve one sentence. `kind` steers the host's health state."""

    def __init__(self, kind: str, msg: str, no_audio: bool = False):
        super().__init__(msg)
        self.kind = kind  # down | busy | voice | http | stream
        # True when the host ACCEPTED the connection and gave no audio at all
        # (first-byte timeout, empty body, dropped before audio): the wedged case.
        self.no_audio = no_audio


def _iter_stream_once(base: str, sentence: str, voice: str, first_byte_ms: int,
                      deadline: float, stop_after_first: bool = False,
                      purpose: Optional[str] = None,
                      first_chunk_ms: Optional[float] = None,
                      chunk_ms: Optional[float] = None) -> Iterator[Tuple[bytes, int, int]]:
    """POST one sentence to one host and yield ``(pcm_bytes, sample_rate, first_byte_ms)`` chunks.

    Raw http.client so the socket timeout can move between phases: connect,
    then the first-byte deadline (headers AND the first audio byte), then a
    rolling between-reads timeout, all clipped to the sentence deadline.
    Every yielded chunk is 2-byte aligned (s16le mono PCM).
    ``first_chunk_ms`` / ``chunk_ms`` set the target PCM duration buffered before
    yielding chunk 0 / subsequent chunks (0 or None yields each read1 immediately).
    ``stop_after_first``: yield as soon as the first audio arrives and close the
    connection (the off-path recheck: proof of speech, audio discarded).
    """
    parts = urlsplit(base)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    path = (parts.path.rstrip("/") or "") + "/tts/stream"
    try:
        chunk = int(os.getenv("QWEN_MLX_TTS_CHUNK", "6"))
    except ValueError:
        chunk = 6
    body = json.dumps({"text": sentence, "voice": voice, "chunk": chunk}).encode()
    headers = {
        "Content-Type": "application/json",
        "X-Caller": os.getenv("QWEN_MLX_TTS_CALLER", "openvoiceui"),
        "X-Purpose": purpose or os.getenv("QWEN_MLX_TTS_PURPOSE", "voice"),
        "Content-Length": str(len(body)),
        **_auth_headers(),
    }
    read_gap = _float_env("QWEN_MLX_TTS_READ_TIMEOUT", 8.0)
    t0 = time.monotonic()
    fb_deadline = min(t0 + first_byte_ms / 1000.0, deadline)

    def _left(until: float) -> float:
        return until - time.monotonic()

    connect_to = min(_float_env("QWEN_MLX_TTS_CONNECT_TIMEOUT", 2.0), max(0.05, _left(fb_deadline)))
    conn = conn_cls(parts.hostname, port, timeout=connect_to)
    try:
        try:
            conn.connect()
        except (OSError, socket.timeout) as e:
            raise _HostFailure("down", f"connect failed: {type(e).__name__}") from e
        sock = conn.sock  # keep a handle: http.client drops conn.sock on Connection: close
        try:
            sock.settimeout(max(0.05, _left(fb_deadline)))
            conn.request("POST", path, body=body, headers=headers)
            resp = conn.getresponse()
        except socket.timeout as e:
            raise _HostFailure("busy", f"no response within first-byte timeout {first_byte_ms}ms",
                               no_audio=True) from e
        except (OSError, http.client.HTTPException) as e:
            raise _HostFailure("stream", f"request failed: {type(e).__name__}", no_audio=True) from e

        if resp.status != 200:
            try:
                sock.settimeout(1.0)
                detail = resp.read(200).decode("utf-8", "replace")
            except Exception:
                detail = ""
            kind = "voice" if resp.status in (400, 404, 422) else "http"
            raise _HostFailure(kind, f"TTS error {resp.status}: {detail[:200]}")
        ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and ctype not in _PCM_TYPES:
            raise _HostFailure("stream", f"unexpected content-type {ctype!r} (want raw PCM)")
        rate_hdr = resp.getheader("X-Sample-Rate")
        try:
            rate = int(rate_hdr) if rate_hdr not in (None, "") else DEFAULT_SAMPLE_RATE
            if rate <= 0:
                raise ValueError
        except ValueError:
            raise _HostFailure("stream", f"bad X-Sample-Rate header {rate_hdr!r}")

        pending = bytearray()
        total_bytes = 0
        yielded_any = False
        first_ms: Optional[int] = None
        first_thresh = (
            max(2, (int(rate * (first_chunk_ms / 1000.0)) * 2) & ~1)
            if (first_chunk_ms and first_chunk_ms > 0) else 2
        )
        chunk_thresh = (
            max(2, (int(rate * (chunk_ms / 1000.0)) * 2) & ~1)
            if (chunk_ms and chunk_ms > 0) else 2
        )
        # Runaway guard (2026-12-08: a 194-char line streamed 163.8 s of audio on one node, no end
        # token, and blocked the node's serialized queue for ~2.5 min). Speech runs ~10-15 chars/s;
        # more than chars*0.1 s + 5 s of audio means the model never stopped: close the stream
        # (frees the node) and fail the sentence so the caller falls back.
        max_audio_s = (len(sentence) * _float_env("QWEN_MLX_TTS_MAX_AUDIO_S_PER_CHAR", 0.1)
                       + _float_env("QWEN_MLX_TTS_MAX_AUDIO_PAD_S", 5.0))
        max_bytes = int(max_audio_s * rate) * 2
        while True:
            if resp.isclosed():  # a Content-Length body was read to its end
                break
            until = fb_deadline if first_ms is None else min(time.monotonic() + read_gap, deadline)
            left = _left(until)
            if left <= 0:
                if first_ms is None:
                    raise _HostFailure("busy", f"no audio within first-byte timeout {first_byte_ms}ms",
                                       no_audio=True)
                raise _HostFailure("stream", "sentence budget exhausted mid-stream")
            try:
                sock.settimeout(max(0.05, left))
                part = resp.read1(65536)
            except socket.timeout as e:
                if first_ms is None:
                    raise _HostFailure("busy", f"no audio within first-byte timeout {first_byte_ms}ms",
                                       no_audio=True) from e
                raise _HostFailure("stream", "audio stream stalled") from e
            except (OSError, http.client.HTTPException) as e:
                raise _HostFailure("stream", f"stream broke: {type(e).__name__}",
                                   no_audio=first_ms is None) from e
            if not part:
                break
            if first_ms is None:
                first_ms = int((time.monotonic() - t0) * 1000)
            total_bytes += len(part)
            pending.extend(part)
            if stop_after_first:
                even = len(pending) & ~1
                if even >= 2:
                    yielded_any = True
                    yield bytes(pending[:even]), rate, first_ms
                    pending.clear()
                break
            if total_bytes > max_bytes:
                secs = total_bytes / 2.0 / rate
                logger.warning(f"[Qwen3Mlx] RUNAWAY audio from {base}: {secs:.1f}s for "
                               f"{len(sentence)} chars (cap {max_audio_s:.1f}s), voice={voice}; "
                               f"stream closed")
                raise _HostFailure("stream", f"runaway audio: {secs:.1f}s for {len(sentence)} chars "
                                             f"(cap {max_audio_s:.1f}s), stream closed")
            thresh = chunk_thresh if yielded_any else first_thresh
            if len(pending) >= thresh:
                even = len(pending) & ~1
                if even >= 2:
                    out = bytes(pending[:even])
                    del pending[:even]
                    yielded_any = True
                    yield out, rate, first_ms
        # Flush any trailing even samples remaining in pending
        even = len(pending) & ~1
        if even >= 2:
            yielded_any = True
            yield bytes(pending[:even]), rate, first_ms or 0
        if not yielded_any:
            if total_bytes > 0 and stop_after_first:
                # 1-byte first read on recheck still proves speech arrived
                return
            raise _HostFailure("stream", "empty audio response", no_audio=True)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _stream_once(base: str, sentence: str, voice: str, first_byte_ms: int,
                 deadline: float, stop_after_first: bool = False,
                 purpose: Optional[str] = None) -> Tuple[bytes, int, int]:
    """POST one sentence to one host. Returns (pcm, sample_rate, first_byte_ms)."""
    buf = bytearray()
    rate = DEFAULT_SAMPLE_RATE
    first_ms = 0
    for part, r, fms in _iter_stream_once(
        base, sentence, voice, first_byte_ms, deadline,
        stop_after_first=stop_after_first, purpose=purpose,
        first_chunk_ms=0, chunk_ms=0,
    ):
        rate = r
        first_ms = fms
        buf.extend(part)
    return bytes(buf), rate, first_ms


# ── sticky demotion + off-path recheck ───────────────────────────────────────

def is_demoted(base: str) -> bool:
    with _HEALTH_LOCK:
        return base in _DEMOTED


def demoted_hosts() -> Dict[str, Dict[str, Any]]:
    """Copy of the demotion table (no thread token)."""
    with _HEALTH_LOCK:
        return {b: {k: v for k, v in d.items() if k != "token"} for b, d in _DEMOTED.items()}


def _note_real_success(base: str) -> None:
    with _HEALTH_LOCK:
        _NOAUDIO_FAILS.pop(base, None)


def _note_real_no_audio(base: str, voice: str, reason: str) -> bool:
    """A REAL line got no audio from `base`. Demote it once the count reaches
    QWEN_MLX_TTS_DEMOTE_AFTER. Returns True when the host is (now) demoted."""
    after = max(1, int(_float_env("QWEN_MLX_TTS_DEMOTE_AFTER", 1)))
    with _HEALTH_LOCK:
        n = _NOAUDIO_FAILS.get(base, 0) + 1
        _NOAUDIO_FAILS[base] = n
        if n < after:
            return False
        if base in _DEMOTED:
            _DEMOTED[base]["reason"] = reason
            return True
        token = object()
        _DEMOTED[base] = {"since": time.time(), "reason": reason, "voice": voice,
                          "rechecks": 0, "token": token}
    logger.warning(f"[Qwen3Mlx] host DEMOTED for real lines (sticky until an off-path recheck "
                   f"speaks): {base}: {reason}")
    threading.Thread(target=_recheck_loop, args=(base, token), daemon=True,
                     name="qwen3-mlx-recheck").start()
    return True


def recheck_host(base: str) -> bool:
    """One off-path proof of speech for a demoted host: a short line, wait for the
    first AUDIO byte, then abort (audio discarded). Success restores the host for
    real lines. Never called on a reply's path. Returns True when the host is
    usable afterwards (restored, or was not demoted)."""
    with _HEALTH_LOCK:
        d = _DEMOTED.get(base)
        if d is None:
            return True
        voice = d["voice"]
        d["rechecks"] += 1
    fb = next((ms for b, ms in stream_hosts() if b == base), None)
    if fb is None:  # no longer configured: nothing to restore
        with _HEALTH_LOCK:
            _DEMOTED.pop(base, None)
            _NOAUDIO_FAILS.pop(base, None)
        return True
    text = os.getenv("QWEN_MLX_TTS_RECHECK_TEXT", "").strip() or "Checking in."
    deadline = time.monotonic() + fb / 1000.0 + _float_env("QWEN_MLX_TTS_CONNECT_TIMEOUT", 2.0)
    try:
        _, _, first_ms = _stream_once(base, text, voice, fb, deadline,
                                      stop_after_first=True, purpose="recheck")
    except _HostFailure as f:
        with _HEALTH_LOCK:
            if base in _DEMOTED:
                _DEMOTED[base]["last_recheck"] = str(f)[:200]
        logger.info(f"[Qwen3Mlx] recheck: {base} still cannot speak ({f}); stays demoted")
        return False
    with _HEALTH_LOCK:
        _DEMOTED.pop(base, None)
        _NOAUDIO_FAILS.pop(base, None)
    logger.warning(f"[Qwen3Mlx] host RESTORED for real lines: {base} spoke on recheck "
                   f"(first audio {first_ms}ms)")
    return True


def _recheck_loop(base: str, token: object) -> None:
    """Background: recheck `base` every QWEN_MLX_TTS_RECHECK_S until it speaks or
    this demotion is gone (restored, reset_state(), re-demoted under a new token)."""
    pause = threading.Event()   # Event.wait, not time.sleep: never shares a patched sleep
    while True:
        pause.wait(max(0.05, _float_env("QWEN_MLX_TTS_RECHECK_S", 30.0)))
        with _HEALTH_LOCK:
            d = _DEMOTED.get(base)
            if d is None or d.get("token") is not token:
                return
        try:
            if recheck_host(base):
                return
        except Exception as e:  # noqa: BLE001 — a recheck bug must not kill the loop silently
            logger.error(f"[Qwen3Mlx] recheck of {base} raised {type(e).__name__}: {e}")


class Qwen3MlxProvider(TTSProvider):
    """Qwen3-TTS on tailnet stream hosts — one sentence per request, host failover, WAV out."""

    def __init__(self):
        super().__init__()
        self._status = "active" if stream_hosts() else "inactive"

    # ── host selection ───────────────────────────────────────────────────────

    def _hosts_for(self, voice: str) -> List[Tuple[str, int]]:
        """Hosts that may serve `voice`: free ones first, then busy ones (by their
        last-known voice list). A DEMOTED host is skipped without a health read
        (that read could itself hang). Raises when none can."""
        hosts = stream_hosts()
        if not hosts:
            raise TTSConfigurationError(PROVIDER_ID, "no stream host set (QWEN_MLX_TTS_URLS / QWEN_MLX_TTS_URL)")
        free, busy, misses, errors, demoted = [], [], [], [], []
        for base, fb in hosts:
            if is_demoted(base):
                demoted.append(base)
                continue
            st = check_health(base)
            if st["state"] in ("ok", "busy"):
                if voice in (st.get("voices") or []):
                    (free if st["state"] == "ok" else busy).append((base, fb))
                else:
                    misses.append(base)
            else:
                errors.append(f"{base}: {st.get('error')}")
        if free or busy:
            return _rank_hosts(free) + _rank_hosts(busy)
        if demoted:
            raise TTSGenerationError(
                PROVIDER_ID, f"{len(demoted)} stream host(s) demoted after a no-audio real line; "
                             "sticky fallback until an off-path recheck speaks")
        if misses:
            if any(_voice_refused(base, voice) for base in misses):
                raise TTSVoiceNotFoundError(
                    PROVIDER_ID, f"voice {voice!r} is not permitted for this tenant")
            raise TTSVoiceNotFoundError(
                PROVIDER_ID, f"voice {voice!r} is not served by any reachable stream host")
        raise TTSGenerationError(PROVIDER_ID, "server unavailable (" + "; ".join(errors) + ")")

    def _synth_sentence(self, sentence: str, voice: str, hosts: List[Tuple[str, int]],
                        deadline: float) -> Tuple[bytes, int, int, str]:
        """One sentence, trying each host in turn until `deadline` (time.monotonic())."""
        failures = []
        for base, fb in hosts:
            if is_demoted(base):   # demoted by an earlier sentence of this reply
                failures.append(f"{base}: demoted")
                continue
            if deadline - time.monotonic() <= 0.05:
                failures.append("budget exhausted")
                break
            _inflight(base, +1)
            try:
                pcm, rate, first_ms = _stream_once(base, sentence, voice, fb, deadline)
                _note_real_success(base)
                if first_ms is not None:
                    _note_latency(base, float(first_ms))
                return pcm, rate, first_ms, base
            except _HostFailure as f:
                _note_latency(base, float(fb))
                failures.append(f"{base}: {f}")
                if f.no_audio:
                    _note_real_no_audio(base, voice, str(f))
                if f.kind == "down":
                    _set_health(base, state="down", error=str(f))
                elif f.kind == "busy":
                    with _HEALTH_LOCK:
                        known = list((_HEALTH.get(base) or {}).get("voices") or [])
                    _set_health(base, state="busy", voices=known, error=str(f))
                logger.warning(f"[Qwen3Mlx] host failed, trying next: {base}: {f}")
            finally:
                _inflight(base, -1)
        msg = "; ".join(failures) or "no host tried"
        m = re.search(r"TTS error (\d{3})", msg)
        # Keep the provider-wide "TTS error NNN" shape so services/tts.py can classify it.
        prefix = f"TTS error {m.group(1)}: " if m and len(hosts) == 1 else ""
        raise TTSGenerationError(PROVIDER_ID, f"{prefix}all stream hosts failed: {msg}")

    def _synth_sentence_stream(self, sentence: str, voice: str, hosts: List[Tuple[str, int]],
                               deadline: float, first_chunk_ms: float,
                               chunk_ms: float) -> Iterator[Tuple[bytes, int, int, str]]:
        """Stream one sentence's PCM chunks. Fails over to the next host ONLY if no
        audio chunk was emitted yet; a mid-stream failure raises TTSGenerationError."""
        failures = []
        for base, fb in hosts:
            if is_demoted(base):
                failures.append(f"{base}: demoted")
                continue
            if deadline - time.monotonic() <= 0.05:
                failures.append("budget exhausted")
                break
            _inflight(base, +1)
            emitted = False
            first_ms: Optional[int] = None
            try:
                for pcm_part, rate, fms in _iter_stream_once(
                    base, sentence, voice, fb, deadline,
                    first_chunk_ms=first_chunk_ms, chunk_ms=chunk_ms,
                ):
                    if not emitted:
                        emitted = True
                        first_ms = fms
                        _note_real_success(base)
                        if first_ms is not None:
                            _note_latency(base, float(first_ms))
                    yield pcm_part, rate, first_ms or 0, base
                return
            except _HostFailure as f:
                _note_latency(base, float(fb))
                failures.append(f"{base}: {f}")
                if f.no_audio:
                    _note_real_no_audio(base, voice, str(f))
                if f.kind == "down":
                    _set_health(base, state="down", error=str(f))
                elif f.kind == "busy":
                    with _HEALTH_LOCK:
                        known = list((_HEALTH.get(base) or {}).get("voices") or [])
                    _set_health(base, state="busy", voices=known, error=str(f))
                if emitted:
                    err = TTSGenerationError(PROVIDER_ID, f"{base}: mid-stream failure: {f}")
                    err.partial_emitted = True  # type: ignore[attr-defined]
                    raise err from f
                logger.warning(f"[Qwen3Mlx] stream host failed before first chunk, trying next: {base}: {f}")
            finally:
                _inflight(base, -1)
        msg = "; ".join(failures) or "no host tried"
        m = re.search(r"TTS error (\d{3})", msg)
        prefix = f"TTS error {m.group(1)}: " if m and len(hosts) == 1 else ""
        raise TTSGenerationError(PROVIDER_ID, f"{prefix}all stream hosts failed: {msg}")

    # ── synthesis ────────────────────────────────────────────────────────────

    def stream_speech(self, text: str, voice: Optional[str] = None,
                      first_chunk_ms: Optional[float] = None,
                      chunk_ms: Optional[float] = None,
                      **kwargs) -> Iterator[Tuple[bytes, int]]:
        """Yield raw s16le mono PCM chunks ``(pcm_bytes, sample_rate)`` as they arrive
        from the upstream Qwen3-MLX stream instead of buffering the full reply into one WAV."""
        self.validate_text(text)
        text = sanitize_nonverbal_tags(text)
        if not text.strip(" .\u2026"):
            return
        if not stream_hosts():
            raise TTSConfigurationError(PROVIDER_ID, "QWEN_MLX_TTS_URLS / QWEN_MLX_TTS_URL not set")
        call_start = time.monotonic()
        _TLS.host = None
        voice = voice or self.get_default_voice()
        if not voice_allowed(voice) and not (kwargs.get("tool_override") and tool_voice_ok(voice)):
            raise TTSVoiceNotFoundError(
                PROVIDER_ID, f"voice {voice!r} is not on the allow-list (QWEN_MLX_TTS_VOICES)")
        hosts = self._hosts_for(voice)

        budget_s = _float_env("QWEN_MLX_TTS_SENTENCE_BUDGET_MS", 12000.0) / 1000.0
        fc_ms = _float_env("QWEN_MLX_TTS_STREAM_FIRST_CHUNK_MS", 200.0) if first_chunk_ms is None else float(first_chunk_ms)
        ch_ms = _float_env("QWEN_MLX_TTS_STREAM_CHUNK_MS", 350.0) if chunk_ms is None else float(chunk_ms)
        sentences = split_sentences(text)
        lock_timeout = max(0.0, min(_float_env("QWEN_MLX_TTS_LOCK_TIMEOUT", 30.0),
                                    call_start + budget_s - time.monotonic()))
        if not _INFLIGHT.acquire(timeout=lock_timeout):
            raise TTSGenerationError(PROVIDER_ID, f"busy: no slot within {lock_timeout:.1f}s")
        hosts = _rank_hosts(hosts)
        t0 = time.time()
        total_pcm = 0
        chunk_count = 0
        rate = None
        first_audio_ms = None
        used = None
        try:
            for i, s in enumerate(sentences):
                order = hosts if used is None else [h for h in hosts if h[0] == used] + \
                    [h for h in hosts if h[0] != used]
                deadline = (call_start if i == 0 else time.monotonic()) + budget_s
                for part, r, first_ms, host_used in self._synth_sentence_stream(
                    s, voice, order, deadline, first_chunk_ms=fc_ms, chunk_ms=ch_ms,
                ):
                    used = host_used
                    _TLS.host = used
                    if rate is None:
                        rate = r
                        first_audio_ms = first_ms
                    elif r != rate:
                        raise TTSGenerationError(
                            PROVIDER_ID, f"sample rate changed mid-reply ({rate} -> {r})")
                    total_pcm += len(part)
                    chunk_count += 1
                    yield part, rate
        except TTSGenerationError as e:
            _LAST.clear()
            _LAST.update(ok=False, voice=voice, error=str(e)[:300], at=time.time())
            raise
        finally:
            _INFLIGHT.release()
        total_ms = int((time.time() - t0) * 1000)
        _TLS.host = used
        _LAST.clear()
        _LAST.update(ok=True, voice=voice, host=used, sample_rate=rate,
                     first_byte_ms=first_audio_ms, total_ms=total_ms,
                     sentences=len(sentences), pcm_bytes=total_pcm,
                     stream_chunks=chunk_count, at=time.time())
        logger.info(f"[Qwen3Mlx] TTS-stream voice={voice} host={used} sentences={len(sentences)} "
                    f"chunks={chunk_count} chars={len(text)} pcm={total_pcm}B rate={rate} "
                    f"first_byte={first_audio_ms}ms total={total_ms}ms")

    def generate_speech(self, text: str, voice: Optional[str] = None, **kwargs) -> bytes:
        self.validate_text(text)
        text = sanitize_nonverbal_tags(text)
        if not text.strip(" .\u2026"):
            return b""  # tag-only chunk: nothing to say
        if not stream_hosts():
            raise TTSConfigurationError(PROVIDER_ID, "QWEN_MLX_TTS_URLS / QWEN_MLX_TTS_URL not set")
        call_start = time.monotonic()  # the first sentence's budget covers health + slot wait
        _TLS.host = None
        voice = voice or self.get_default_voice()
        if not voice_allowed(voice) and not (kwargs.get("tool_override") and tool_voice_ok(voice)):
            raise TTSVoiceNotFoundError(
                PROVIDER_ID, f"voice {voice!r} is not on the allow-list (QWEN_MLX_TTS_VOICES)")
        hosts = self._hosts_for(voice)

        budget_s = _float_env("QWEN_MLX_TTS_SENTENCE_BUDGET_MS", 12000.0) / 1000.0
        sentences = split_sentences(text)
        lock_timeout = max(0.0, min(_float_env("QWEN_MLX_TTS_LOCK_TIMEOUT", 30.0),
                                    call_start + budget_s - time.monotonic()))
        if not _INFLIGHT.acquire(timeout=lock_timeout):
            raise TTSGenerationError(PROVIDER_ID, f"busy: no slot within {lock_timeout:.1f}s")
        hosts = _rank_hosts(hosts)   # re-rank now: another thread may have just taken a host
        t0 = time.time()
        try:
            pcm = bytearray()
            rate = None
            first_audio_ms = None
            used = None
            for i, s in enumerate(sentences):
                # Stick to the host that served the first sentence (same voice files).
                order = hosts if used is None else [h for h in hosts if h[0] == used] + \
                    [h for h in hosts if h[0] != used]
                deadline = (call_start if i == 0 else time.monotonic()) + budget_s
                part, r, first_ms, used = self._synth_sentence(s, voice, order, deadline)
                if rate is None:
                    rate = r
                    first_audio_ms = first_ms  # time to the first PCM byte of the reply
                elif r != rate:
                    raise TTSGenerationError(
                        PROVIDER_ID, f"sample rate changed mid-reply ({rate} -> {r})")
                pcm.extend(part)
        except TTSGenerationError as e:
            _LAST.clear()
            _LAST.update(ok=False, voice=voice, error=str(e)[:300], at=time.time())
            raise
        finally:
            _INFLIGHT.release()
        total_ms = int((time.time() - t0) * 1000)
        _TLS.host = used
        wav = pcm_to_wav(bytes(pcm), rate or DEFAULT_SAMPLE_RATE)
        _LAST.clear()
        _LAST.update(ok=True, voice=voice, host=used, sample_rate=rate,
                     first_byte_ms=first_audio_ms, total_ms=total_ms,
                     sentences=len(sentences), pcm_bytes=len(pcm), at=time.time())
        logger.info(f"[Qwen3Mlx] TTS voice={voice} host={used} sentences={len(sentences)} "
                    f"chars={len(text)} pcm={len(pcm)}B rate={rate} "
                    f"first_byte={first_audio_ms}ms total={total_ms}ms")
        return wav

    # ── provider interface ───────────────────────────────────────────────────

    def list_voices(self) -> List[str]:
        """Allowed voices; intersected with what the reachable hosts report, when known."""
        allowed = [v for v in _csv_env("QWEN_MLX_TTS_VOICES") if voice_allowed(v)]
        served = set()
        known = False
        with _HEALTH_LOCK:
            for base, _ in stream_hosts():
                st = _HEALTH.get(base)
                if st and st.get("state") in ("ok", "busy") and st.get("voices"):
                    known = True
                    served.update(st["voices"])
        if known:
            allowed = [v for v in allowed if v in served]
        return allowed

    def get_default_voice(self) -> Optional[str]:
        d = os.getenv("QWEN_MLX_TTS_DEFAULT_VOICE", "").strip()
        if d and voice_allowed(d):
            return d
        voices = self.list_voices()
        return voices[0] if voices else None

    def is_available(self) -> bool:
        return bool(stream_hosts()) and _any_host_ok() and bool(self.list_voices())

    def health_check(self) -> dict:
        t = time.time()
        states = {b: check_health(b, force=True) for b, _ in stream_hosts()}
        ok = any(s["state"] in ("ok", "busy") for s in states.values())
        return {"ok": ok, "latency_ms": int((time.time() - t) * 1000),
                "detail": {b: s["state"] for b, s in states.items()} or "no host set"}

    def get_info(self) -> Dict[str, Any]:
        hosts = stream_hosts()
        states = {b: check_health(b) for b, _ in hosts}
        ok = any(s["state"] in ("ok", "busy") for s in states.values())
        if not hosts:
            status = "inactive"
        else:
            status = "active" if ok else "offline"
        self._status = status
        errors = [f"{b}: {s.get('error')}" for b, s in states.items() if s.get("error")]
        return {
            "name": "Qwen3-TTS (Local)",
            "provider_id": PROVIDER_ID,
            "status": status,
            "description": ("Qwen3-TTS on tailnet stream hosts (MLX node / GPU box) over HTTP. "
                            "Host list with failover, first-byte timeout, allow-listed voices, WAV output."),
            "quality": "very-high",
            "latency": "fast",
            "cost_per_minute": 0.0,
            "voices": self.list_voices(),
            "features": ["voice-cloning", "self-hosted", "free", "wav-output"],
            "requires_api_key": False,
            "audio_format": "wav",
            "sample_rate": DEFAULT_SAMPLE_RATE,
            # Host URLs (tailnet addresses) stay in the server log; the UI sees order + state.
            "hosts": [{"n": i + 1, "first_byte_ms": fb,
                       "state": "demoted" if is_demoted(b) else states[b]["state"]}
                      for i, (b, fb) in enumerate(hosts)],
            "model": next((s.get("model") for s in states.values() if s.get("model")), None),
            "last": {k: (v if k != "host" else next((i + 1 for i, (b, _) in enumerate(hosts) if b == v), None))
                     for k, v in _LAST.items()},
            "available": ok,
            "error": None if ok else (f"{len(errors)} of {len(hosts)} stream hosts unusable" if hosts
                                      else "no stream host set"),
        }

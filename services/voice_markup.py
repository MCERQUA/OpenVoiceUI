"""
services/voice_markup.py — voices as a TOOL an agent can call (Mike, 2026-12-08:
"voices should be a 'tool' now that can be called and used by agents at will").

Three pieces, shared by the live conversation path and the saved-story endpoint:

1. MARKUP — an agent reply may switch voice for part of what it says:

       Once upon a time... [voice:el-cowboy-bob]Howdy, partner.[/voice] And then...

   ``[voice:<name>]`` opens a voice, ``[/voice]`` returns to the profile voice. A new
   ``[voice:x]`` while one is open just switches. An unclosed tag lasts to the end of
   the reply (the state carries across streamed sentences). ``<name>`` may be a bare
   voice id / clone name, or ``<provider>/<voice>`` to pin the engine. Lower case is the
   documented form: the voice-brain ``voice-say`` drops unknown UPPER-CASE tags.

2. CATALOG — ``agent_voice_catalog()``: every voice on a WORKING provider with a free /
   paid flag and whether the tool may use it on this tenant.

3. RENDER — ``render_segments()``: generate each segment in its voice and stitch them
   into ONE WAV, so the existing one-audio-per-chunk contract to the browser (and the
   wake word / STT lifecycle behind it) is untouched.

POLICY (host ruling 2026-12-08):
  * The tenant's profile voice / allow-list stays the DEFAULT persona voice. Unmarked
    text is spoken exactly as before.
  * The tool may use any voice on a WORKING provider. Free providers (catalog
    cost_per_minute == 0) are always eligible; so are near-free ones at or under
    ``VOICE_TOOL_MAX_COST_PER_MIN`` (default 0.005 $/min — qwen3 via fal.ai is 0.003).
    Dearer providers (groq, resemble, elevenlabs, hume) only when the tenant opts them in
    via ``VOICE_TOOL_PAID_PROVIDERS`` (comma list, or ``*``): there is no TTS budget
    guard in OVU today.
  * A provider that answered 4xx (bad key, out of credits, quota) in the last
    ``VOICE_TOOL_FAIL_TTL_S`` seconds (default 1800) is skipped.
  * Provider-level consent guards are NOT bypassed: qwen3-mlx still enforces its
    ``QWEN_MLX_TTS_VOICES`` allow-list and ``QWEN_MLX_TTS_DENY_PREFIXES`` (cloned real
    people / other tenants' personas); qwen3 / qwen3-gpu clones are tenant-scoped.
  * An unknown, ineligible or failing voice falls back to the PROFILE voice and is
    logged (``### VOICE TOOL``) — never a silent drop, never silence.

[probation] NEWBORN 2026-12-08.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ── markup ───────────────────────────────────────────────────────────────────

_TAG_RE = re.compile(r'\[\s*(/)?\s*voice\s*(?::\s*([^\]\[]{1,80}?))?\s*\]', re.IGNORECASE)


def has_markup(text: Optional[str]) -> bool:
    return bool(text) and bool(_TAG_RE.search(text))


def strip_markup(text: Optional[str]) -> str:
    """Remove every voice tag (keeps the words). For display, logs and legacy paths."""
    if not text:
        return text or ''
    return _TAG_RE.sub('', text)


class VoiceMarkupState:
    """Splits streamed text into (voice_spec | None, text) segments, carrying an open
    ``[voice:x]`` across calls (one instance per reply)."""

    def __init__(self):
        self.current: Optional[str] = None

    @property
    def active(self) -> bool:
        return self.current is not None

    def split(self, text: str) -> List[Tuple[Optional[str], str]]:
        segs: List[Tuple[Optional[str], str]] = []
        pos = 0
        for m in _TAG_RE.finditer(text or ''):
            if m.start() > pos:
                segs.append((self.current, text[pos:m.start()]))
            if m.group(1):              # [/voice]
                self.current = None
            elif m.group(2):            # [voice:name]
                self.current = m.group(2).strip()
            else:                       # bare [voice] — treat as close
                self.current = None
            pos = m.end()
        if pos < len(text or ''):
            segs.append((self.current, text[pos:]))
        # merge neighbours that share a voice, drop whitespace-only pieces
        out: List[Tuple[Optional[str], str]] = []
        for v, t in segs:
            if not t.strip():
                continue
            if out and out[-1][0] == v:
                out[-1] = (v, out[-1][1] + ' ' + t)
            else:
                out.append((v, t))
        return out


# ── provider health (4xx memory) ─────────────────────────────────────────────

_FAIL_LOCK = threading.Lock()
_FAILED: Dict[str, Tuple[float, str]] = {}


def _fail_ttl() -> float:
    try:
        return float(os.getenv('VOICE_TOOL_FAIL_TTL_S', '1800'))
    except ValueError:
        return 1800.0


def note_provider_failure(provider_id: str, err: str) -> None:
    """Remember a 4xx-class failure (bad key / no credits / quota) for the TTL."""
    with _FAIL_LOCK:
        _FAILED[provider_id] = (time.time(), (err or '')[:200])


def provider_recent_failure(provider_id: str) -> Optional[str]:
    with _FAIL_LOCK:
        rec = _FAILED.get(provider_id)
    if not rec:
        return None
    if time.time() - rec[0] > _fail_ttl():
        return None
    return rec[1]


def _is_4xx(err: str) -> bool:
    try:
        from services.tts import _classify_http_error
        if _classify_http_error(err) == '4xx':
            return True
    except Exception:  # noqa: BLE001
        pass
    low = (err or '').lower()
    return any(k in low for k in (' 401', ' 402', ' 403', 'unauthor', 'insufficient', 'quota',
                                  'credits', 'invalid_api_key', 'not set'))


# ── speed tracking (server-side JSONL, per tenant) ───────────────────────────
# One line per spoken segment / chunk / turn: RUNTIME_DIR/voice-tool/timing-YYYYMMDD.jsonl
# (the tenant's own runtime volume). Read by GET /api/tts/voice/timing and by any dispatcher
# that wants measured per-voice / per-host speed. Never blocks or breaks speech.
_TIMING_LOCK = threading.Lock()


def _host_of(provider_id: Optional[str]) -> Optional[str]:
    if provider_id == 'qwen3-mlx':
        try:
            from tts_providers.qwen3_mlx_provider import last_host_on_thread
            return last_host_on_thread()
        except Exception:  # noqa: BLE001
            return None
    return None


def voice_tool_dir() -> Path:
    """Where the voice tool keeps its state + timing logs. RUNTIME_DIR/db is the persisted,
    non-web-served per-tenant volume on hosted tenants (RUNTIME_DIR itself is the container
    layer and is wiped by every recreate/roll — measured 2026-12-08). Falls back to
    RUNTIME_DIR/voice-tool on installs without a db dir."""
    from services.paths import RUNTIME_DIR
    db = Path(RUNTIME_DIR) / 'db'
    return (db / 'voice-tool') if db.is_dir() else (Path(RUNTIME_DIR) / 'voice-tool')


def log_timing(rec: dict) -> None:
    try:
        import json as _json
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        rec = {'ts': now.isoformat(timespec='milliseconds'),
               'tenant': os.getenv('JAMBOT_TENANT', '') or None, **rec}
        d = voice_tool_dir()
        d.mkdir(parents=True, exist_ok=True)
        line = _json.dumps(rec, separators=(',', ':')) + '\n'
        with _TIMING_LOCK:
            with open(d / f"timing-{now.strftime('%Y%m%d')}.jsonl", 'a') as f:
                f.write(line)
    except Exception as e:  # noqa: BLE001
        logger.debug(f'voice timing log failed: {e}')


# ── catalog ──────────────────────────────────────────────────────────────────

_CAT_LOCK = threading.Lock()
_CAT_CACHE: Dict[str, object] = {'at': 0.0, 'data': None}
_CAT_TTL_S = 60.0


def _max_cost() -> float:
    """Paid providers at or under this $/minute are usable by default (qwen3 via fal.ai is
    $0.003/min: a ten-minute story costs three cents). Above it = opt-in only."""
    try:
        return float(os.getenv('VOICE_TOOL_MAX_COST_PER_MIN', '0.005'))
    except ValueError:
        return 0.005


def _paid_optin() -> set:
    raw = os.getenv('VOICE_TOOL_PAID_PROVIDERS', '').strip()
    return {p.strip() for p in raw.split(',') if p.strip()}


def _provider_entry(info: dict) -> dict:
    pid = info.get('provider_id') or info.get('name') or 'unknown'
    cost = info.get('cost_per_minute')
    try:
        cost = float(cost) if cost is not None else None
    except (TypeError, ValueError):
        cost = None
    free = cost == 0.0
    usable, reason = True, ''
    available = True
    try:
        from tts_providers import get_provider
        available = bool(get_provider(pid).is_available())
    except Exception as e:  # noqa: BLE001
        available, reason = False, f'not loadable: {e}'[:120]
    if info.get('status') not in (None, 'active'):
        usable, reason = False, f"status {info.get('status')}"
    elif not available:
        usable, reason = False, reason or 'not configured / not reachable'
    else:
        failed = provider_recent_failure(pid)
        if failed:
            usable, reason = False, f'recent auth/credit failure: {failed}'
        elif not free:
            opt = _paid_optin()
            cheap = cost is not None and cost <= _max_cost()
            if not cheap and '*' not in opt and pid not in opt:
                usable, reason = False, ('paid provider above the voice-tool cost ceiling '
                                         '(VOICE_TOOL_MAX_COST_PER_MIN); opt in with VOICE_TOOL_PAID_PROVIDERS')
    voices: List[dict] = []
    seen = set()
    if pid == 'qwen3-mlx':
        try:
            from tts_providers.qwen3_mlx_provider import tool_voices, voice_allowed
            for v in tool_voices():
                seen.add(v)
                voices.append({'id': v, 'name': v, 'cloned': False,
                               'default_set': bool(voice_allowed(v))})
        except Exception:  # noqa: BLE001
            pass
    for c in info.get('cloned_voices') or []:
        if isinstance(c, dict) and c.get('voice_id') and c['voice_id'] not in seen:
            seen.add(c['voice_id'])
            voices.append({'id': c['voice_id'], 'name': c.get('name') or c['voice_id'], 'cloned': True})
    for v in info.get('voices') or []:
        vid = v if isinstance(v, str) else (v.get('id') or v.get('voice_id') or v.get('name')) if isinstance(v, dict) else None
        if vid and vid not in seen:
            seen.add(vid)
            name = v.get('name', vid) if isinstance(v, dict) else vid
            voices.append({'id': vid, 'name': name, 'cloned': False})
    return {
        'provider': pid,
        'name': info.get('name') or pid,
        'free': free,
        'cost_per_minute': cost,
        'usable': usable,
        'reason': reason,
        'voices': voices,
    }


def agent_voice_catalog(refresh: bool = False) -> List[dict]:
    """Every ACTIVE provider (inactive ones are not listed) with its voices and
    usable/free flags. Usable providers first, free before paid."""
    with _CAT_LOCK:
        if (not refresh and _CAT_CACHE['data'] is not None
                and time.time() - float(_CAT_CACHE['at']) < _CAT_TTL_S):
            data = _CAT_CACHE['data']
        else:
            data = None
    if data is None:
        from tts_providers import list_providers
        raw = list_providers(include_inactive=False, probe=True)
        data = [_provider_entry(i) for i in raw]
        with _CAT_LOCK:
            _CAT_CACHE['data'] = data
            _CAT_CACHE['at'] = time.time()
    # re-evaluate the failure memory on every read (it changes faster than the cache)
    out = []
    for e in data:
        e = dict(e)
        failed = provider_recent_failure(e['provider'])
        if failed and e['usable']:
            e['usable'], e['reason'] = False, f'recent auth/credit failure: {failed}'
        out.append(e)
    out.sort(key=lambda e: (not e['usable'], not e['free'], e['provider']))
    return out


def _norm(s: str) -> str:
    return re.sub(r'[\s_\-]+', '', (s or '').strip().lower())


# ── the Jam-Bot cast (Discord voice bot parity) ─────────────────────────────
# Same characters and voices as the Discord Jam-Bot's CAST_DEFAULT (the Discord bot's
# bot.js cast table), so "do the cowboy" / [voice:narrator] means the same voice in the
# OVU speaker as in the Discord room. Persona voices (piguy-real = Jam-Bot itself,
# mcleod) are left out on purpose: a client's agent never borrows another persona.
# A cast entry is offered only when its voice is usable on THIS tenant.
CAST = [
    {'name': 'narrator', 'aliases': ['narrator', 'movie guy', 'movie voice', 'trailer voice'], 'voice': 'el-movie-voice'},
    {'name': 'cowboy', 'aliases': ['cowboy', 'cowboy bob', 'bob'], 'voice': 'el-cowboy-bob'},
    {'name': 'grandma', 'aliases': ['grandma', 'granny', 'grandma rachel'], 'voice': 'el-grandma-rachel'},
    {'name': 'grampa', 'aliases': ['grampa', 'grandpa', 'gramps', 'grampa werthers'], 'voice': 'el-grampa-werthers'},
    {'name': 'johnny', 'aliases': ['johnny', 'johnny dynamite'], 'voice': 'el-johnny-dynamite'},
    {'name': 'soul daddy', 'aliases': ['soul daddy', 'souldaddy'], 'voice': 'el-soul-daddy'},
    {'name': 'rex', 'aliases': ['rex', 'rex thunder'], 'voice': 'el-rex-thunder'},
    {'name': 'elijah', 'aliases': ['elijah', 'elijah boone'], 'voice': 'el-elijah-boone'},
    {'name': 'leon', 'aliases': ['leon', 'leon deep', 'deep voice'], 'voice': 'el-leon-deep'},
]


def cast_for(catalog: List[dict]) -> List[dict]:
    """The cast entries whose voice is usable on this tenant, with the engine."""
    usable = {}
    for e in catalog:
        if e.get('usable'):
            for v in e.get('voices') or []:
                usable.setdefault(v['id'], e['provider'])
    return [dict(c, provider=usable[c['voice']]) for c in CAST if c['voice'] in usable]


def _cast_voice(spec: str) -> Optional[str]:
    want = _norm(spec)
    for c in CAST:
        if any(_norm(a) == want for a in c['aliases']):
            return c['voice']
    return None


def resolve_voice(spec: str, prefer_provider: Optional[str] = None
                  ) -> Tuple[Optional[str], Optional[str], str]:
    """``spec`` -> (provider_id, voice_id, '') or (None, None, reason).

    ``provider/voice`` pins the engine. A bare name is matched (case / space / dash
    insensitive) against voice ids and clone names on USABLE providers, preferring
    ``prefer_provider`` (the profile's engine), then free, then paid."""
    spec = (spec or '').strip()
    if not spec:
        return None, None, 'empty voice name'
    cat = agent_voice_catalog()
    pin = None
    name = spec
    if '/' in spec:
        p, _, n = spec.partition('/')
        if any(e['provider'] == p.strip() for e in cat):
            pin, name = p.strip(), n.strip()
    name = _cast_voice(name) or name     # "cowboy" or "qwen3-mlx/cowboy" -> el-cowboy-bob
    want = _norm(name)
    order = sorted(cat, key=lambda e: (e['provider'] != prefer_provider, not e['free'], e['provider']))
    blocked = None
    for e in order:
        if pin and e['provider'] != pin:
            continue
        for v in e['voices']:
            if _norm(v['id']) == want or _norm(v['name']) == want:
                # Usable providers always allowed; also allow the tenant's own active
                # provider (prefer_provider) if it is active and has no recent 4xx.
                if e['usable'] or (
                    prefer_provider and e['provider'] == prefer_provider
                    and not provider_recent_failure(e['provider'])
                ):
                    return e['provider'], v['id'], ''
                blocked = blocked or f"{e['provider']}/{v['id']}: {e['reason']}"
    if blocked:
        return None, None, f'voice {spec!r} is not usable ({blocked})'
    return None, None, f'voice {spec!r} is not on any working provider'


# ── audio stitching ──────────────────────────────────────────────────────────

TARGET_RATE = 24000


def _wav_parts(b: bytes) -> Optional[Tuple[int, int, int, bytes]]:
    """(channels, rate, bits, pcm) for a plain PCM RIFF WAV, else None."""
    if len(b) < 44 or b[:4] != b'RIFF' or b[8:12] != b'WAVE':
        return None
    pos, fmt, data = 12, None, None
    while pos + 8 <= len(b):
        cid = b[pos:pos + 4]
        size = struct.unpack('<I', b[pos + 4:pos + 8])[0]
        body = b[pos + 8:pos + 8 + size]
        if cid == b'fmt ' and len(body) >= 16:
            tag, ch, rate = struct.unpack('<HHI', body[:8])
            bits = struct.unpack('<H', body[14:16])[0]
            if tag != 1:
                return None
            fmt = (ch, rate, bits)
        elif cid == b'data':
            data = body
            break
        pos += 8 + size + (size & 1)
    if not fmt or data is None:
        return None
    return fmt[0], fmt[1], fmt[2], data


def _make_wav(pcm: bytes, rate: int = TARGET_RATE, ch: int = 1, bits: int = 16) -> bytes:
    ba = ch * bits // 8
    return (struct.pack('<4sI4s', b'RIFF', 36 + len(pcm), b'WAVE')
            + struct.pack('<4sIHHIIHH', b'fmt ', 16, 1, ch, rate, rate * ba, ba, bits)
            + struct.pack('<4sI', b'data', len(pcm)) + pcm)


def _to_pcm(b: bytes) -> bytes:
    """Any audio bytes -> 16-bit mono PCM at TARGET_RATE (ffmpeg; server temp only)."""
    w = _wav_parts(b)
    if w and w[0] == 1 and w[1] == TARGET_RATE and w[2] == 16:
        return w[3]
    from services.safe_proc import minimal_env
    work = Path(tempfile.mkdtemp(prefix='vtool-'))
    src = work / 'in.bin'
    try:
        src.write_bytes(b)
        r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', str(src), '-f', 's16le',
                            '-ac', '1', '-ar', str(TARGET_RATE), 'pipe:1'],
                           capture_output=True, timeout=60, env=minimal_env(), check=True)
        return r.stdout
    finally:
        src.unlink(missing_ok=True)
        try:
            work.rmdir()
        except OSError:
            pass


def stitch(parts: List[bytes], gap_ms: int = 0) -> bytes:
    """Concatenate audio clips (any mix of WAV / MP3 / rates) into ONE 24 kHz mono WAV."""
    gap = b'\x00\x00' * int(TARGET_RATE * max(0, gap_ms) / 1000)
    pcm = bytearray()
    for i, p in enumerate(x for x in parts if x):
        if i and gap:
            pcm.extend(gap)
        pcm.extend(_to_pcm(p))
    return _make_wav(bytes(pcm))


def wav_duration_ms(b: bytes) -> int:
    w = _wav_parts(b)
    if not w:
        return 0
    ch, rate, bits, pcm = w
    return int(len(pcm) * 1000 / (rate * ch * bits // 8)) if rate and ch and bits else 0


# ── rendering ────────────────────────────────────────────────────────────────

def speak_one(provider_id: str, voice_id: str, text: str) -> bytes:
    """One attempt on exactly this engine + voice (no chain: a wrong voice must not be
    replaced by the chain's generic one). Records 4xx failures."""
    from services.reply_mode import text_only
    if text_only():
        return b''
    from services.tts import _generate_with_provider
    try:
        if provider_id == 'qwen3-mlx':
            # The tool may use stock served voices beyond the tenant's default set
            # (never a denied one): qwen3_mlx_provider.tool_voice_ok.
            from tts_providers import get_provider
            audio = get_provider(provider_id).generate_speech(text=text, voice=voice_id, tool_override=True)
        else:
            audio = _generate_with_provider(provider_id, text, voice_id)
    except Exception as e:  # noqa: BLE001
        if _is_4xx(str(e)):
            note_provider_failure(provider_id, str(e))
        raise
    if not audio:
        raise RuntimeError(f'{provider_id}/{voice_id} returned no audio')
    return audio


def live_segment_budget_s() -> float:
    """Seconds a marked segment may take on a LIVE reply before it is spoken in the
    profile voice instead. The whole chunk must land inside TTS_SENTENCE_TIMEOUT (20 s)
    + TTS_DEFERRED_GRACE (10 s) or the browser gets nothing (measured 2026-12-08: a cold
    qwen3-gpu clone took 32 s and the chunk was dropped)."""
    try:
        return float(os.getenv('VOICE_TOOL_SEGMENT_BUDGET_S', '12'))
    except ValueError:
        return 12.0


def render_segments(segments: List[Tuple[Optional[str], str]], *,
                    default_provider: str, default_voice: str,
                    default_generate: Callable[[str], Optional[str]],
                    clean: Callable[[str], str] = lambda s: s,
                    events: Optional[List[dict]] = None,
                    budget_s: Optional[float] = -1.0) -> Optional[str]:
    """Generate each (voice_spec | None, text) segment and return ONE base64 WAV.

    Segments are generated IN PARALLEL (order kept), so a reply costs its slowest
    segment, not the sum. ``default_generate(text) -> b64`` is the caller's normal
    profile-voice path (with its retries, fallbacks and sticky state), used for unmarked
    text AND as the fallback for a voice that cannot be resolved, fails, or misses
    ``budget_s`` (default: live_segment_budget_s(); None = wait as long as it takes, for
    saved stories). ``events`` collects one dict per segment:
    {voice, provider, used, fallback, reason, chars}."""
    from services.reply_mode import text_only
    if text_only():
        return None
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FTimeout
    if budget_s is not None and budget_s < 0:
        budget_s = live_segment_budget_s()
    jobs = []
    for spec, raw in segments:
        text = clean(raw)
        if text and text.strip():
            jobs.append((spec, text))
    if not jobs:
        return None

    t_submit = time.monotonic()
    timing: Dict[int, dict] = {}

    def _voice_job(i, spec, text):
        t0 = time.monotonic()
        tm = timing.setdefault(i, {})
        tm['queue_ms'] = int((t0 - t_submit) * 1000)
        pid, vid, why = resolve_voice(spec, prefer_provider=default_provider)
        if not pid:
            tm['gen_ms'] = 0
            return None, None, None, why
        try:
            audio = speak_one(pid, vid, text)
            return audio, pid, vid, ''
        except Exception as e:  # noqa: BLE001
            return None, pid, vid, f'{pid}/{vid} failed: {e}'[:300]
        finally:
            tm['gen_ms'] = int((time.monotonic() - t0) * 1000)
            tm['host'] = _host_of(pid)

    def _default_job(i, text):
        t0 = time.monotonic()
        tm = timing.setdefault(i, {})
        tm['queue_ms'] = int((t0 - t_submit) * 1000)
        try:
            return default_generate(text)
        finally:
            tm['gen_ms'] = int((time.monotonic() - t0) * 1000)
            tm['host'] = _host_of(default_provider)

    pool = ThreadPoolExecutor(max_workers=min(6, len(jobs)), thread_name_prefix='vtool')
    try:
        futs = [pool.submit(_voice_job, i, sp, tx) if sp else pool.submit(_default_job, i, tx)
                for i, (sp, tx) in enumerate(jobs)]
        deadline = (time.monotonic() + budget_s) if budget_s is not None else None
        parts: List[bytes] = []
        for idx, ((spec, text), fut) in enumerate(zip(jobs, futs)):
            ev = {'voice': spec, 'chars': len(text), 'provider': None, 'used': None,
                  'fallback': False, 'reason': ''}
            audio = None
            if spec:
                try:
                    wait = None if deadline is None else max(0.0, deadline - time.monotonic())
                    audio, pid, vid, why = fut.result(timeout=wait)
                    if audio:
                        ev.update(provider=pid, used=vid)
                except _FTimeout:
                    why = f'over the live budget ({budget_s:.0f}s)'
                except Exception as e:  # noqa: BLE001
                    why = f'error: {e}'[:300]
                if audio is None:
                    ev.update(fallback=True, reason=why)
                    logger.warning(f"### VOICE TOOL fallback: [voice:{spec}] -> profile voice "
                                   f"{default_provider}/{default_voice}: {why}")
                    _tf = time.monotonic()
                    b64 = default_generate(text)
                    timing.setdefault(idx, {})['fallback_gen_ms'] = int((time.monotonic() - _tf) * 1000)
                    timing[idx]['fallback_host'] = _host_of(default_provider)
                else:
                    b64 = None
            else:
                try:
                    b64 = fut.result()
                except Exception as e:  # noqa: BLE001
                    logger.error(f"### VOICE TOOL: profile-voice segment failed: {e}")
                    b64 = None
            if audio is None and b64:
                audio = base64.b64decode(b64)
                ev.update(provider=ev['provider'] or default_provider,
                          used=ev['used'] or default_voice)
            if audio:
                parts.append(audio)
            else:
                ev['reason'] = (ev['reason'] + '; ' if ev['reason'] else '') + 'no audio from profile voice either'
                logger.error(f"### VOICE TOOL: segment produced no audio ({spec or 'profile'}): {text[:60]!r}")
            if events is not None:
                events.append(ev)
            tm = timing.get(idx, {})
            log_timing({'kind': 'segment', 'seg': idx, 'of': len(jobs), 'voice': spec,
                        'provider': ev['provider'], 'used': ev['used'], 'host': tm.get('host'),
                        'chars': len(text), 'queue_ms': tm.get('queue_ms'), 'gen_ms': tm.get('gen_ms'),
                        'fallback': ev['fallback'], 'fallback_gen_ms': tm.get('fallback_gen_ms'),
                        'fallback_host': tm.get('fallback_host'), 'reason': ev['reason'][:160] or None,
                        'runaway': 'runaway audio' in (ev['reason'] or ''),
                        'ready_ms': int((time.monotonic() - t_submit) * 1000)})
    finally:
        pool.shutdown(wait=False)  # a straggler past the budget finishes in the background, unused
    if not parts:
        return None
    if len(parts) == 1 and not any(e.get('voice') for e in (events or [])):
        return base64.b64encode(parts[0]).decode()
    return base64.b64encode(stitch(parts)).decode()


def save_generated_audio(audio_b64: str, *, provider: str = 'tts', voice: str = 'default',
                         audio_format: str = 'wav', tag: str = 'live') -> Optional[str]:
    """Immediately persist generated TTS audio under UPLOADS_DIR/voice-clips/.
    Returns relative URL '/uploads/voice-clips/<fname>' or None on error (never raises)."""
    if not audio_b64:
        return None
    try:
        from datetime import datetime, timezone
        import uuid as _uuid
        from services.paths import UPLOADS_DIR
        from services.safe_open import atomic_write_beneath
        raw = base64.b64decode(audio_b64)
        if not raw:
            return None
        ext = (audio_format or 'wav').lower().lstrip('.')
        if ext not in ('wav', 'mp3', 'ogg'):
            ext = 'wav'
        safe = lambda s: re.sub(r'[^a-zA-Z0-9_-]+', '-', (s or 'x'))[:24].strip('-') or 'x'
        ts = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
        fname = f'{ts}-{safe(tag)}-{safe(provider)}-{safe(voice)}-{_uuid.uuid4().hex[:6]}.{ext}'
        atomic_write_beneath(UPLOADS_DIR, f'voice-clips/{fname}', raw, create_dirs=True)
        return f'/uploads/voice-clips/{fname}'
    except Exception as e:  # noqa: BLE001
        logger.warning(f'save_generated_audio failed (non-fatal): {e}')
        return None


__all__ = [
    'has_markup', 'strip_markup', 'VoiceMarkupState', 'agent_voice_catalog', 'resolve_voice',
    'note_provider_failure', 'provider_recent_failure', 'stitch', 'wav_duration_ms',
    'speak_one', 'render_segments', 'live_segment_budget_s', 'CAST', 'cast_for', 'log_timing',
    'save_generated_audio',
]

"""
routes/suno.py — Suno AI Song Generation Blueprint

Provides endpoints for generating songs via Suno API (sunoapi.org).
Generated songs land in generated_music/ and show up in the music player.

Endpoints:
  GET/POST  /api/suno              (action: generate|jingle|sfx|status|list|credits)
  POST      /api/suno/callback     (webhook from sunoapi.org)
  GET/POST  /api/suno/completed    (frontend polls for completed songs)

Agent trigger:
  Include [SUNO_GENERATE:prompt text here] in a response to kick off generation.
  The frontend detects the tag, calls /api/suno?action=generate, and polls for completion.
"""

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests as http_requests
import urllib3
from flask import Blueprint, jsonify, request

# ---------------------------------------------------------------------------
# Paths & config
# ---------------------------------------------------------------------------

from services.paths import GENERATED_MUSIC_DIR
from services import song_cues
from services import suno_lyrics
from services import quick_cues
from services.suno_prompt_sanitizer import sanitize_suno_inputs, sanitize_suno_payload
from services.safe_open import Anchored  # no-follow I/O under agent-writable roots
from services.paths import CANVAS_PAGES_DIR as _CANVAS_ROOT  # stems live in canvas-pages/_data
from services import suno_guard

GENERATED_MUSIC_DIR.mkdir(parents=True, exist_ok=True)
GENERATED_METADATA_FILE = GENERATED_MUSIC_DIR / 'generated_metadata.json'

# SFX (action=sfx) land in a dedicated subdir so they are NOT mixed in with the
# music library/player. Kept under generated_music/ so it's already mounted +
# web-served (/generated_music/sfx/<file>) with no compose/mount changes. The
# music list (_action_list) and music metadata/queue intentionally skip these.
GENERATED_SOUNDS_DIR = GENERATED_MUSIC_DIR / 'sfx'
GENERATED_SOUNDS_DIR.mkdir(parents=True, exist_ok=True)

SUNO_API_KEY = os.environ.get('SUNO_API_KEY', '')
SUNO_API_BASE = 'https://api.sunoapi.org'
# File Upload API lives on a DIFFERENT host (same bearer auth). It hosts a remote
# file and returns a public URL used as uploadUrl/voiceUrl/verifyUrl elsewhere.
SUNO_FILE_UPLOAD_BASE = 'https://sunoapiorg.redpandaai.co'
SUNO_WEBHOOK_SECRET = os.environ.get('SUNO_WEBHOOK_SECRET', '')
SUNO_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024  # 50 MB cap on audio downloads

# Callback URL: explicit > auto-derived from DOMAIN > empty
# sunoapi.org requires callBackUrl; auto-derive from DOMAIN if not set explicitly.
_domain = os.environ.get('DOMAIN', '')
SUNO_CALLBACK_URL = (
    os.environ.get('SUNO_CALLBACK_URL')
    or (f'https://{_domain}/api/suno/callback' if _domain else '')
)

# ---------------------------------------------------------------------------
# In-memory job tracking (single-worker deployment)
# ---------------------------------------------------------------------------

suno_jobs: dict = {}  # job_id -> {status, prompt, title, style, created_at, task_id, ...}
completed_songs_queue: list = []  # [{song_id, title, job_id, completed_at, url}, ...]
failed_songs_queue: list = []     # [{job_id, kind, brand, reason, failed_at}, ...]
_suno_lock = threading.Lock()

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Songs in progress: every open page shows them, whoever started them.
# server.py sets the listener (it sends a `song_job` frame down each push socket);
# GET ?action=active is the catch-up read for a page that was not connected.
# ---------------------------------------------------------------------------
ACTIVE_JOB_MAX_AGE_S = 15 * 60   # a job that never ends drops out (src/core/songJobs.js too)
# Mark on a 'submitted' row written by code that also writes closing rows. A task read
# back without it may have failed and been announced already: recovered quietly.
_SUBMIT_ROW_V = 2
_job_listener = None
_collector_on = False            # server.py turns it on (start_collector)
_collector_thread = None
_collecting_jobs: set = set()    # job_ids one status request is collecting right now


def set_job_listener(listener) -> None:
    global _job_listener
    _job_listener = listener


def _is_song_job(job: dict) -> bool:
    """Songs and jingles; not sound effects, not WAV/stem/video/lyrics jobs."""
    return job.get('kind') != 'sfx' and not job.get('process_only')


def _notify_job(event: str, job_id: str, job: dict, title: str = '', **extra) -> None:
    """Tell open pages a song started / finished / failed. Never raises: telling is
    worth less than making the song."""
    try:
        if _job_listener is None or not _is_song_job(job):
            return
        if job.get('quiet') and event != 'done':
            return
        _job_listener({'event': event, 'job_id': job_id,
                       'title': title or job.get('title', ''),
                       'kind': job.get('kind', 'song'), **extra})
    except Exception as exc:
        logger.warning(f'Suno job listener failed ({event}): {exc}')


def _action_active():
    now = time.time()
    jobs = []
    for job_id, job in list(suno_jobs.items()):
        age = now - job.get('created_at', 0)
        if job.get('status') == 'generating' and _is_song_job(job) and not job.get('quiet') and age < ACTIVE_JOB_MAX_AGE_S:
            jobs.append({'job_id': job_id, 'title': job.get('title', ''),
                         'kind': job.get('kind', 'song'), 'elapsed_seconds': max(0, int(age))})
    return jsonify({'action': 'active', 'jobs': jobs})


# ---------------------------------------------------------------------------
# Per-call provider receipt (JamFlow Watch live pulse)
#
# Host-side provider calls emit one JSONL row per call via provider-call-log.sh
# so the Watch map lights the provider node the instant a call happens. This
# container can't reach the host's canonical provider-calls dir, but the
# monitoring-events mount (host: /home/user/monitoring/events) is RW — receipts
# drop into a provider-calls/ subdir there, same one-line schema, and the Watch
# tailer scans that drop dir too. Best-effort: NEVER blocks or fails a
# generation; on containers without the mount the write is invisible/harmless.
# ---------------------------------------------------------------------------
PROVIDER_RECEIPTS_DIR = Path(os.environ.get(
    'PROVIDER_RECEIPTS_DIR', '/app/runtime/monitoring-events/provider-calls'))
_RECEIPT_TENANT = os.environ.get('JAMBOT_TENANT') or os.environ.get('HOST_TENANT', '') or 'unknown'


def _provider_receipt(op: str, units: str = '1') -> None:
    """Append one {ts,provider,tenant,op,units} receipt row — fire-and-forget."""
    try:
        PROVIDER_RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        row = json.dumps({'ts': now.isoformat(timespec='seconds'),
                          'provider': 'suno', 'tenant': _RECEIPT_TENANT,
                          'op': op, 'units': units})
        with open(PROVIDER_RECEIPTS_DIR / f"suno-{now.strftime('%Y-%m-%d')}.jsonl", 'a') as f:
            f.write(row + '\n')
    except Exception:  # never let telemetry touch the generation path
        pass
    # JamBot Books: also record as an api_call to the host-tailed books queue
    # (the receipt path above is unmounted on most containers; this one isn't).
    try:
        from services.jambot_books_hook import record_provider_call
        record_provider_call('suno', endpoint='/generate', op=op, units=units)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Spend guards (NEWBORN 2026-11-13 — services/suno_guard.py has the why).
# Daily cap + 3-retry rule are PROBATION: in the default 'shadow' mode they only log
# "[probation] would-block" and append generated_music/suno-guard-log.jsonl (the host's
# scripts/suno-spend-guard.py independently re-derives the same verdicts from the task log and
# alerts host). SUNO_GUARD_MODE=enforce is the single flag that makes them refuse — Mike's go only.
# ---------------------------------------------------------------------------
def _spend_guard(op: str, text: str, title: str, body: dict):
    """Return (refusal_response_or_None, fingerprint). Never raises; a guard fault = allow."""
    fp = ''
    try:
        fp = suno_guard.fingerprint(text, title)
        owner_ok = str(body.get('owner_confirmed', '')).lower() in ('1', 'true', 'yes')
        now = time.time()
        prior = suno_guard.load_submissions(GENERATED_MUSIC_DIR / 'suno-task-log.jsonl',
                                            since_epoch=now - 2 * 86400, root=GENERATED_MUSIC_DIR)
        verdict = suno_guard.evaluate(prior, op=op, fp=fp, now=now, owner_confirmed=owner_ok,
                                      daily_cap=suno_guard.daily_cap())
        if not verdict['reasons']:
            return None, fp
        mode = suno_guard.mode()
        row = {'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'mode': mode,
               'op': op, 'fp': fp, 'would_block': verdict['would_block'],
               'day_count': verdict['day_count'], 'retry_count': verdict['retry_count'],
               'reasons': verdict['reasons'], 'tenant': _RECEIPT_TENANT}
        try:
            with Anchored(GENERATED_MUSIC_DIR, GENERATED_MUSIC_DIR / 'suno-guard-log.jsonl').open('a') as f:
                f.write(json.dumps(row) + '\n')
        except Exception:
            pass
        if not verdict['would_block']:
            logger.info(f"Suno guard: owner_confirmed past {'; '.join(verdict['reasons'])}")
            return None, fp
        logger.warning(f"[probation] would-block suno {op} mode={mode} tenant={_RECEIPT_TENANT} "
                       f"day_count={verdict['day_count']} retry_count={verdict['retry_count']} "
                       f"reason={'; '.join(verdict['reasons'])}")
        if mode != 'enforce':
            return None, fp
        return (jsonify({'action': 'error', 'guard': 'suno-spend',
                         'response': ('Paused before spending more Suno credits: '
                                      + '; '.join(verdict['reasons'])
                                      + '. Send the owner the best take so far and ask; resend with '
                                        'owner_confirmed=true only after the OWNER says to make more. '
                                        'Every generation already returns 2 versions — do not make '
                                        'extra variants nobody asked for.')}), 429), fp
    except Exception as exc:  # a guard bug must never stop a paid-for request
        logger.warning(f'Suno guard skipped: {exc}')
        return None, fp


def _append_log_row(row: dict) -> None:
    """One row on its own line, also when a crash left the last line unfinished."""
    with Anchored(GENERATED_MUSIC_DIR, GENERATED_MUSIC_DIR / 'suno-task-log.jsonl').open('a+b') as f:
        lead = b''
        if f.seek(0, os.SEEK_END):
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b'\n':
                lead = b'\n'
            f.seek(0, os.SEEK_END)
        f.write(lead + json.dumps(row).encode() + b'\n')


def _task_log(event: str, **fields) -> None:
    """Durable append-only Suno task ledger — generated_music/suno-task-log.jsonl.

    Every submission gets a 'submitted' row (task_id + op + prompt/title) and
    every completion a 'clip' row PER CLIP Suno returns — including the second
    clip we don't download — so task_id ↔ suno_id ↔ filename is always
    recoverable from disk. Born 2026-07-17 after ~150 pre-07-14 tracks lost
    their task ids forever (container logs rotate, metadata never stored them,
    sunoapi.org has no listing API). Rows may duplicate across the callback and
    poller workers — dedupe on read, never on write. Fire-and-forget.
    """
    try:
        row = {'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'),
               'event': event}
        row.update({k: v for k, v in fields.items() if v not in (None, '')})
        _append_log_row(row)
    except Exception:  # never let telemetry touch the generation path
        pass


def _sanitization_log_fields(sanitized) -> dict:
    """Extra task-log fields recording artist/song-name removals when sanitized."""
    if not sanitized or not sanitized.sanitized:
        return {}
    return {
        'prompt_sanitized': True,
        'sanitized_fields': sorted({r['field'] for r in sanitized.removed}),
        'sanitized_removals': sanitized.removed,
    }


def _apply_sanitization_to_response(response_payload: dict, sanitized) -> dict:
    """Attach sanitization metadata + agent-visible note to an endpoint JSON payload."""
    response_payload['prompt_sanitized'] = bool(sanitized and sanitized.sanitized)
    response_payload['sanitized_removals'] = list(sanitized.removed) if sanitized else []
    if sanitized and sanitized.sanitized:
        response_payload['sanitized_note'] = sanitized.note
        if 'response' in response_payload:
            response_payload['response'] = f"{response_payload['response']} Note: {sanitized.note}"
    return response_payload


def _schedule_lyrics_fetch(task_id: str, audio_id: str, filename: str, lyrics: str = '',
                           instrumental: bool = False, kind: str = 'song', paid: bool = True) -> None:
    """LYRICS-AT-GENERATION (2026-10-12): pull Suno word timings ONCE, the moment a song
    completes, in the background. Called from BOTH completion legs (status poll + webhook);
    services/suno_lyrics.py's per-audioId marker makes the second leg a no-op. Every
    get-timestamped-lyrics call is paid — see that module's header."""
    song_cues.request(filename, GENERATED_MUSIC_DIR / filename)  # own try inside: never raises
    then = quick_cues.on_song_saved(GENERATED_MUSIC_DIR / filename, kind)
    # Not known whether it has words: no paid call, and no marker saying it has none
    # (schedule() writes one for "[Instrumental]" lyrics, which is Suno's own word).
    if not paid and not suno_lyrics.is_instrumental_lyrics(lyrics):
        logger.info(f'suno lyrics: {filename} recovered from the task log: no paid call')
        return
    try:
        suno_lyrics.schedule(then=then, task_id=task_id, audio_id=audio_id, filename=filename,
                             lyrics=lyrics or '', instrumental=bool(instrumental), kind=kind,
                             api_key=SUNO_API_KEY, receipt=_provider_receipt)
    except Exception as exc:  # never let this touch song delivery
        logger.warning(f'suno lyrics scheduling failed for {filename}: {exc}')


# ---------------------------------------------------------------------------
# SUNO-REJECT-SURFACED (2026-09-29) — a generation refused AT SUBMIT must reach the agent.
#
# failed_songs_queue only ever received failures AFTER Suno accepted a task (status poll +
# callback). A refusal at submit — `{"code":429,"msg":"The current credits are insufficient"}`
# wrapped in HTTP 200, a missing key, a network error — returned {'action':'error'} to the
# browser, which flashed a 5-second banner and nothing else. Measured 2026-09-28 03:50Z on
# tenant-g: the agent told a client his son's song would be ready in "45 seconds", Suno refused
# it for credits, and neither the agent nor the client was ever told. No task-log row either.
# This hook sits on the blueprint so EVERY submit path (including ones added later) is covered
# without each handler remembering to call it.
# ---------------------------------------------------------------------------
_GENERATION_ACTIONS = frozenset({
    'generate', 'jingle', 'sfx', 'extend', 'cover', 'add_vocals',
    'add_instrumental', 'replace_section', 'voice_generate',
})
_FAILED_QUEUE_MAX = 10


def _record_submit_rejection(kind: str, reason: str, title: str = '', brand: str = '',
                             prompt: str = '') -> None:
    """Queue a submit-time refusal for the agent's next turn + write a durable task-log row."""
    entry = {
        'job_id': f'submit-{uuid.uuid4().hex[:12]}',
        'stage': 'submit',
        'kind': kind,
        'brand': brand,
        'title': title,
        'reason': reason,
        'failed_at': datetime.now().isoformat(),
    }
    with _suno_lock:
        failed_songs_queue.append(entry)
        del failed_songs_queue[:-_FAILED_QUEUE_MAX]
    _task_log('rejected', op=kind, title=title, brand=brand,
              prompt=(prompt or '')[:300], reason=(reason or '')[:300])
    logger.warning(f'Suno {kind} refused at submit: {reason[:200]}')


def _surface_submit_rejection(response):
    try:
        if request.path != '/api/suno':
            return response
        body = (request.get_json(silent=True) or {}) if request.method == 'POST' else {}
        action = body.get('action') or request.args.get('action', 'list')
        if action not in _GENERATION_ACTIONS:
            return response
        data = response.get_json(silent=True)
        if not isinstance(data, dict) or data.get('action') != 'error':
            return response

        def _field(k: str) -> str:
            return str(body.get(k) or request.args.get(k) or '')

        _record_submit_rejection(action, str(data.get('response') or 'refused'),
                                 title=_field('title'), brand=_field('brand'),
                                 prompt=_field('prompt'))
    except Exception as exc:  # telemetry must never break the response
        logger.debug(f'submit-rejection surfacing skipped: {exc}')
    return response


# ---------------------------------------------------------------------------
# Jingle style presets — proven 2026-05-05. The recipe is:
#   customMode: false
#   instrumental: false
#   model: V5
#   prompt: "<brand> vocal logo jingle, <STYLE_DESCRIPTOR>, [Intro"
# The truncated "[Intro" (no closing bracket) signals "this is just an intro"
# so Suno renders ~10-15s instead of a full song.
# ---------------------------------------------------------------------------
JINGLE_STYLE_PRESETS = {
    # `keyword` = 1-3 word adjective inserted before "vocal logo jingle" in v4 recipe.
    # Minimal style signal that adds variety without lengthening the prompt enough
    # to break the truncated `, [Intro` short-form trigger.
    'rock':          {'keyword': 'rock'},
    'country':       {'keyword': 'country'},
    'cinematic':     {'keyword': 'cinematic trailer'},
    'gospel':        {'keyword': 'gospel'},
    'lofi-hiphop':   {'keyword': 'lo-fi hip hop'},
    'jazz':          {'keyword': 'jazz'},
    'edm':           {'keyword': 'EDM festival'},
    'bluegrass':     {'keyword': 'bluegrass'},
    'synthwave':     {'keyword': '80s synthwave'},
    'latin':         {'keyword': 'Latin bossa'},
    'reggae':        {'keyword': 'reggae'},
    'gritty-blues':  {'keyword': 'delta blues'},
    'orchestral':    {'keyword': 'epic orchestral'},
    'punk':          {'keyword': 'punk rock'},
    'rnb':           {'keyword': 'R&B'},
}
_JINGLE_GENDER_WORD = {'m': 'male', 'f': 'female'}


_MAX_DOWNLOAD_REDIRECTS = 3
_V6_TRANSITION_NETS = tuple(ipaddress.ip_network(n) for n in (
    '2002::/16',     # 6to4: embeds an arbitrary IPv4 (e.g. 2002:7f00:1::)
    '2001::/32',     # Teredo: embeds an arbitrary IPv4
    '64:ff9b::/96',  # NAT64: embeds an arbitrary IPv4
    '64:ff9b:1::/48',
    'fec0::/10',     # deprecated site-local
    '::/96',         # IPv4-compatible (::127.0.0.1)
))


def _resolve_download_host(host: str, port: int) -> list:
    """Every address `host` resolves to. A seam so tests never touch real DNS."""
    return [i[4][0] for i in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)]


def _addr_is_public(addr: str) -> bool:
    """True only for a globally routable address. Reuses the connectors guard
    (is_global, mapped IPv4 unwrapped, CGNAT/Tailscale refused) and also refuses
    IPv6 transition ranges that can smuggle a private IPv4."""
    from services.connectors import _is_public_address
    try:
        ip = ipaddress.ip_address(addr.split('%', 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and any(ip in n for n in _V6_TRANSITION_NETS):
        return False
    return _is_public_address(addr)


def _is_safe_download_url(url: str) -> bool:
    """Reject URLs whose host resolves to ANY non-public address (SSRF protection)."""
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        if not hostname or parsed.scheme not in ('http', 'https'):
            return False
        port = parsed.port or (80 if parsed.scheme == 'http' else 443)
        addrs = _resolve_download_host(hostname, port)
        if not addrs:
            return False
        for addr in addrs:
            if not _addr_is_public(addr):
                logger.warning(f'SSRF blocked: {url} resolves to non-public IP {addr}')
                return False
        return True
    except (ValueError, UnicodeError, socket.gaierror, OSError) as exc:
        logger.warning(f'SSRF check failed for {url}: {exc}')
        return False


# Where a webhook may point a download. A webhook body is not proven to come from Suno
# (no signature secret), so it may name only the provider's own file hosts. Seen:
# tempfile.aiquickdraw.com (audioUrl in real callbacks), file.aiquickdraw.com
# (docs.sunoapi.org vocal-separation callback), musicfile.sunoapi.org (cover images in
# real callbacks). The status poller and the server's own collector (_collect_due) are
# not restricted: their URLs come from Suno's own API over our key, so a host missing
# here delays a song until the collector fetches it.
_SUNO_FILE_DOMAINS = ('aiquickdraw.com', 'sunoapi.org')


class _HostRefused(ValueError):
    """A webhook named (or redirected to) a host outside _SUNO_FILE_DOMAINS."""


def _require_suno_file_url(url: str) -> None:
    """https, port 443, no userinfo, a provider host. Parsed with urllib3, the parser
    `requests` connects with: urlparse reads `https://other\\@host/` differently."""
    host = ''
    ok = isinstance(url, str) and '\\' not in url and not any(ord(c) <= 32 for c in url)
    if ok:
        try:
            parts = urllib3.util.parse_url(url)
            host = (parts.host or '').lower().rstrip('.')
            ok = (parts.scheme == 'https' and not parts.auth and parts.port in (None, 443)
                  and any(host == d or host.endswith('.' + d) for d in _SUNO_FILE_DOMAINS))
        except ValueError:
            ok = False
    if not ok:
        raise _HostRefused(f'download refused, not an https Suno file host: {host[:100] or "?"}')


def _safe_get(url: str, timeout=60, stream=False, require_https=False, suno_only=False):
    """GET `url`, following redirects BY HAND so every hop is re-validated
    (scheme, https if required, all resolved addresses public). At most
    _MAX_DOWNLOAD_REDIRECTS hops. Raises ValueError for a refused URL/hop.

    Known residual risk: validation resolves the name and `requests` resolves it
    again, so a DNS-rebinding host could answer public then private between the
    two lookups. Redirects can no longer reach internal hosts, and the body is
    only saved as audio; pinning the socket to the checked address is not done
    because it breaks TLS SNI/cert checks under requests.
    """
    from urllib.parse import urljoin
    current = url
    for _hop in range(_MAX_DOWNLOAD_REDIRECTS + 1):
        if suno_only:
            _require_suno_file_url(current)
        if require_https and not current.lower().startswith('https://'):
            raise ValueError('non-https URL refused')
        if not _is_safe_download_url(current):
            raise ValueError('unsafe download URL refused')
        resp = http_requests.get(current, timeout=timeout, stream=stream, allow_redirects=False)
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get('Location')
            resp.close()
            if not loc:
                raise ValueError('redirect without Location')
            current = urljoin(current, loc)
            continue
        return resp
    raise ValueError('too many redirects')


# ---------------------------------------------------------------------------
# Blueprint
# ---------------------------------------------------------------------------

suno_bp = Blueprint('suno', __name__)
suno_bp.after_request(_surface_submit_rejection)   # SUNO-REJECT-SURFACED — see above

# ---------------------------------------------------------------------------
# Metadata helpers
# ---------------------------------------------------------------------------


def _load_generated_metadata() -> dict:
    if GENERATED_METADATA_FILE.exists():
        try:
            with Anchored(GENERATED_MUSIC_DIR, GENERATED_METADATA_FILE).open() as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _add_song_to_metadata(filename: str, title: str, prompt: str, style: str,
                          duration: float = 0, song_id: str = '',
                          kind: str = 'song', extra: dict = None,
                          task_id: str = '', suno_tags: str = '', style_borrowed: bool = False) -> None:
    """Write a new song entry to generated_metadata.json in the format music.py expects.

    `kind` is 'song' (full track) or 'jingle' (10-15s logo jingle). `extra` is merged
    into the entry — used by jingles to record brand, style_key, vocal_gender.
    """
    entry = {
        'title': title,
        'artist': 'Clawdbot AI',
        'description': prompt[:200] if prompt else 'AI-generated track',
        'genre': _guess_genre(style or prompt),
        'energy': 'high',
        'duration_seconds': round(duration, 1) if duration else 0,
        'fun_facts': [],
        'dj_intro_hints': [],
        'dj_backstory': f'Generated by Clawdbot from prompt: {prompt[:100]}' if prompt else '',
        'made_by': 'Clawdbot',
        'created_date': datetime.now().strftime('%Y-%m-%d'),
        'suno_id': song_id,
        'task_id': task_id,
        'kind': kind,
    }
    if extra:
        entry.update(extra)
    # The style text that was asked for (else Suno's own description of the result). Not shown
    # anywhere and no part of `genre`, which is only a guess: the quick cue sheet reads it.
    # A style an extend or the like borrowed from the parent's guessed genre was not asked for, and
    # Suno's description would only echo it: nothing is recorded then.
    if style_borrowed:
        suno_tags = ''
    asked = '' if style_borrowed or style == 'sfx' else style.strip()
    if asked or suno_tags:
        entry['style_prompt'] = (asked or suno_tags.strip())[:500]

    def mutate(metadata):
        # NEVER lose Suno ids: if a previous entry for this filename already carries a
        # non-empty task_id / suno_id and the incoming write would blank it, keep the
        # old value. (2026-07-14: a metadata rewrite path blanked task_id on same-day
        # tracks, killing vocal-stem separation for them.)
        prev = metadata.get(filename) or {}
        if not asked:
            if prev.get('style_prompt'):
                entry['style_prompt'] = prev['style_prompt']
            elif prev.get('created_date'):
                entry.pop('style_prompt', None)
        for id_key in ('task_id', 'suno_id'):
            if not entry.get(id_key) and prev.get(id_key):
                entry[id_key] = prev[id_key]
        # The same clip saved again (late poll / replayed callback): a title already
        # there, possibly renamed by the owner, stays.
        if song_id and prev.get('suno_id') == song_id and prev.get('title') not in (None, '', 'Generated Track'):
            entry['title'] = prev['title']
        metadata[filename] = entry

    songs = _songs()
    with songs.locked():
        if songs.keep_for_deleted(filename, song_id, entry):
            return
        songs.update_metadata(GENERATED_METADATA_FILE.parent, GENERATED_METADATA_FILE.name, mutate,
                              set_aside_damaged=True)
    if not entry.get('task_id'):
        logger.warning(f'_add_song_to_metadata: {filename} written WITHOUT task_id '
                       f'(song_id={song_id!r}, kind={kind}) — vocal separation will be unavailable')
    # Durable id ledger — append-only, survives any metadata rewrite. stem_separate
    # falls back to this when metadata is missing the ids.
    try:
        if entry.get('suno_id'):
            _append_log_row({'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                             'filename': filename, 'title': title,
                             'task_id': entry.get('task_id', ''),
                             'suno_id': entry.get('suno_id', ''), 'kind': kind})
    except Exception:
        pass


def _is_uuid(s: str) -> bool:
    """Check if string looks like a UUID (hex-hex-hex-hex-hex pattern)."""
    import re
    return bool(re.match(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', s.strip(), re.IGNORECASE))


def _slugify_title(title: str) -> str:
    """Convert a song title to a safe filename slug (no extension)."""
    import re
    import unicodedata
    # If the title is a UUID (Suno sometimes returns song ID as title), reject it
    if _is_uuid(title):
        return 'generated-track'
    # Normalize unicode (e.g., smart quotes → ascii)
    s = unicodedata.normalize('NFKD', title).encode('ascii', 'ignore').decode('ascii')
    # Lowercase, replace non-alnum with hyphens, collapse multiples, strip edges
    s = re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')
    return s[:80] or 'generated-track'


def _unique_filename(directory: Path, base: str, ext: str = '.mp3') -> str:
    """Return a unique filename in directory, appending -2, -3, etc. if needed."""
    candidate = f'{base}{ext}'
    if not (directory / candidate).exists():
        return candidate
    counter = 2
    while (directory / f'{base}-{counter}{ext}').exists():
        counter += 1
    return f'{base}-{counter}{ext}'


def _guess_genre(text: str) -> str:
    """Rough genre guess from prompt keywords."""
    if not text:
        return 'Unknown'
    t = text.lower()
    for genre, keywords in [
        ('Hip-Hop', ['hip hop', 'hiphop', 'rap', 'trap', 'beats']),
        ('Electronic', ['electronic', 'edm', 'techno', 'house', 'synth', 'dance']),
        ('Rock', ['rock', 'metal', 'guitar', 'punk', 'grunge']),
        ('Pop', ['pop', 'catchy', 'radio', 'chorus']),
        ('Country', ['country', 'western', 'cowboy', 'twang']),
        ('Reggae', ['reggae', 'ska', 'dub', 'jamaican']),
        ('Jazz', ['jazz', 'blues', 'soul', 'funk', 'groove']),
    ]:
        if any(kw in t for kw in keywords):
            return genre
    return 'Unknown'


# ---------------------------------------------------------------------------
# Main endpoint
# ---------------------------------------------------------------------------


# 'active' is also NOT in app.py's _PUBLIC_READ_ACTIONS, so the global sign-in check covers it too.
_PRIVATE_READ_ACTIONS = frozenset({'list', 'list_jingles', 'status', 'active'})   # jingle_styles, credits: not tenant data

_CLIENT_REFUSED_ACTIONS = frozenset({
    'generate', 'jingle', 'sfx', 'extend', 'cover', 'add_vocals', 'add_instrumental', 'replace_section',
    'stem_separate', 'wav_convert', 'music_video', 'generate_persona', 'voice_generate',
})


@suno_bp.route('/api/suno', methods=['GET', 'POST'])
def handle_suno():
    """
    Unified Suno endpoint.
    action=generate  — Submit a generation job
    action=status    — Poll job status (downloads when ready)
    action=list      — List generated songs
    action=credits   — Check API credits
    """
    if request.method == 'POST':
        body = request.get_json(silent=True) or {}
        action = body.get('action') or request.args.get('action', 'list')
        # Allow POST body params to override query params
        _q = lambda k, default='': body.get(k) or request.args.get(k, default)
    else:
        body = {}
        action = request.args.get('action', 'list')
        _q = lambda k, default='': request.args.get(k, default)

    # app.py lets GET list/list_jingles/status through its global check (_PUBLIC_READ_ACTIONS). They return this
    # tenant's songs (titles, descriptions, lyrics) and job records, so they gate themselves with the /api/canvas/
    # private-read gate (one policy): logged-out test-dev listed 257 songs, lyrics on 138 (2026-11-27). Callers: the
    # signed-in app + sing-along page (same-origin cookie), admin (Bearer), the agent (X-Agent-Key).
    if action in _PRIVATE_READ_ACTIONS:
        from routes.canvas import _private_canvas_api_denied
        denied = _private_canvas_api_denied('suno?action=' + action)
        if denied:
            return denied

    # Host ruling 2026-12-10: reseller-Suno music is not cleared for client use. Refuse audio-producing actions
    # for client tenants (JAMBOT_TENANT not internal). Kill switch + log: services/suno_client_guard.py.
    if action in _CLIENT_REFUSED_ACTIONS:
        try:
            from services.suno_client_guard import check as _client_guard_check
            _refusal = _client_guard_check(action)
        except Exception:
            _refusal = None
        if _refusal:
            return jsonify({'action': 'error', 'response': _refusal, 'refused': True}), 403

    if not SUNO_API_KEY:
        return jsonify({'action': 'error', 'response': 'SUNO_API_KEY not configured — add it to .env'})

    try:
        # ------------------------------------------------------------------
        if action == 'list':
            return _action_list()

        elif action == 'generate':
            return _action_generate(_q, body)

        elif action == 'jingle':
            return _action_jingle(_q, body)

        elif action == 'sfx':
            return _action_sfx(_q, body)

        elif action == 'list_jingles':
            return _action_list_jingles()

        elif action == 'jingle_styles':
            return jsonify({
                'action': 'jingle_styles',
                'styles': sorted(JINGLE_STYLE_PRESETS.keys()),
                'previews': {k: v['keyword'] for k, v in JINGLE_STYLE_PRESETS.items()},
            })

        elif action == 'status':
            return _action_status(_q('job_id') or _q('song_id'))

        elif action == 'active':
            return _action_active()

        elif action == 'credits':
            return _action_credits()

        # --- Studio editing / processing actions (2026-06-25) ---------------
        elif action == 'extend':
            return _action_extend(_q, body)

        elif action == 'cover':
            return _action_cover(_q, body)

        elif action == 'add_vocals':
            return _action_add_vocals(_q, body)

        elif action == 'add_instrumental':
            return _action_add_instrumental(_q, body)

        elif action == 'replace_section':
            return _action_replace_section(_q, body)

        elif action == 'generate_lyrics':
            return _action_generate_lyrics(_q, body)

        elif action == 'timestamped_lyrics':
            return _action_timestamped_lyrics(_q, body)

        elif action == 'wav_convert':
            return _action_wav_convert(_q, body)

        elif action == 'stem_separate':
            return _action_stem_separate(_q, body)

        elif action == 'stem_result':
            return _action_stem_result(_q, body)

        elif action == 'style_boost':
            return _action_style_boost(_q, body)

        elif action == 'music_video':
            return _action_music_video(_q, body)

        elif action == 'song_details':
            return _action_song_details(_q, body)

        # --- Custom voice cloning + persona + file hosting (2026-07-14) -------
        elif action == 'generate_persona':
            return _action_generate_persona(_q, body)

        elif action == 'voice_validate':
            return _action_voice_validate(_q, body)

        elif action == 'voice_validate_info':
            return _action_voice_validate_info(_q, body)

        elif action == 'voice_generate':
            return _action_voice_generate(_q, body)

        elif action == 'voice_info':
            return _action_voice_info(_q, body)

        elif action == 'voice_check':
            return _action_voice_check(_q, body)

        elif action == 'file_upload':
            return _action_file_upload(_q, body)

        else:
            return jsonify({'action': 'error', 'response': f"Unknown action '{action}'. Use: generate, jingle, sfx, list_jingles, jingle_styles, status, list, credits, extend, cover, add_vocals, add_instrumental, replace_section, generate_lyrics, timestamped_lyrics, wav_convert, stem_separate, stem_result, style_boost, music_video, song_details, generate_persona, voice_validate, voice_validate_info, voice_generate, voice_info, voice_check, file_upload"})

    except Exception as exc:
        logger.exception('Suno endpoint error')
        return jsonify({'action': 'error', 'response': f'Suno error: {exc}'}), 500


# ---------------------------------------------------------------------------
# Action handlers
# ---------------------------------------------------------------------------


def _expected_size(response, data: bytes) -> int:
    """What a whole download measures: the announced length, else what arrived."""
    announced = response.headers.get('Content-Length')
    if announced and not response.headers.get('Content-Encoding'):
        return int(announced)
    return len(data)


def _songs():
    """The player's song manager (routes/music.py owns where it lives)."""
    from routes import music
    from services.song_manager import SongManager
    return SongManager(music.MUSIC_DIR, GENERATED_MUSIC_DIR, music.SONG_STATE_DIR)


def _action_list():
    """Return all generated songs with metadata. Songs in Other are left out."""
    other = {name for source, name in _songs().hidden() if source == 'generated'}
    metadata = _load_generated_metadata()
    songs = []
    for f in sorted(GENERATED_MUSIC_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if f.suffix.lower() in {'.mp3', '.wav', '.ogg', '.m4a'} and f.name not in other:
            meta = metadata.get(f.name, {})
            songs.append({
                'filename': f.name,
                'title': meta.get('title', f.stem),
                'genre': meta.get('genre', 'Unknown'),
                'description': meta.get('description', ''),
                'duration_seconds': meta.get('duration_seconds', 0),
                'made_by': meta.get('made_by', 'Clawdbot'),
                'created_date': meta.get('created_date', ''),
                'url': f'/generated_music/{f.name}',
                'size_bytes': f.stat().st_size,
                # Sing-along support: plain lyrics for estimated timing, and
                # whether Suno per-word timestamps are fetchable (needs both ids).
                'lyrics': meta.get('lyrics', ''),
                'has_word_sync': bool(meta.get('task_id') and meta.get('suno_id')),
            })
    return jsonify({
        'action': 'list',
        'count': len(songs),
        'songs': songs,
        'response': f'Got {len(songs)} AI-generated tracks in the vault!',
    })


def _action_generate(_q, body: dict):
    """Submit a song generation job to Suno API."""
    prompt = _q('prompt') or body.get('prompt', '')
    style = _q('style') or body.get('style', '')
    title = _q('title') or body.get('title', '')
    lyrics = _q('lyrics') or body.get('lyrics', '')
    # str(): a JSON POST carries a real bool, and True.lower() raised AttributeError (-> 500).
    instrumental = str(_q('instrumental') or body.get('instrumental', 'false')).lower() in ('true', '1', 'yes')
    vocal_gender = _q('vocal_gender') or body.get('vocal_gender', 'm')
    # Persona / custom-voice passthrough (2026-07-14). personaId can be a STYLE
    # persona (from generate-persona) or a cloned VOICE id (from the Suno Voice
    # API). personaModel: 'style_persona' (default) or 'voice_persona' (a cloned
    # voice — REQUIRES custom mode, i.e. lyrics). Accept snake_case or camelCase.
    persona_id = (_q('persona_id') or body.get('persona_id') or body.get('personaId') or '').strip()
    persona_model = (_q('persona_model') or body.get('persona_model') or body.get('personaModel') or '').strip()
    # Voice-track flag: the frontend [SUNO_GENERATE:...|voice] tag (or voice=1)
    # asks to sing in THIS tenant's cloned voice. The voiceId lives server-side
    # in the active profile (voice_persona_id) so the browser never handles it —
    # we attach it here. This lets a voice track ride the normal frontend popup /
    # player / "your track is ready" flow instead of a bare direct API call.
    use_voice = str(_q('voice') or body.get('voice', '')).lower() in ('1', 'true', 'yes')
    if use_voice and not persona_id:
        try:
            import json as _jv
            from routes.profiles import _active_profile_id as _apid
            _pf = f'/app/runtime/profiles/{_apid}.json'
            if os.path.exists(_pf):
                _pc = _jv.load(open(_pf))
                _vpid = (_pc.get('voice_persona_id')
                         or (_pc.get('conversation') or {}).get('voice_persona_id') or '').strip()
                if _vpid:
                    persona_id = _vpid
                    persona_model = 'voice_persona'
                    logger.info(f'Suno generate: voice flag → profile {_apid} voiceId {_vpid[:12]}…')
        except Exception as _ve:
            logger.warning(f'Suno voice-flag profile lookup failed: {_ve}')

    if not prompt and not lyrics and not style:
        return jsonify({'action': 'error', 'response': 'Need a prompt, lyrics, or style — tell me what kind of song to make.'})

    # Artist/song-name rewrite guard (host 074 / 080 / songs-never-blocked-on-licences):
    # never block a song, but strip real artist names, real song titles, and
    # "like / parody of / in the style of" framing before submitting to Suno.
    sanitized = sanitize_suno_inputs(
        style=style, prompt=prompt, title=title, lyrics=lyrics, has_lyrics_field=bool(lyrics)
    )
    style = sanitized.style
    prompt = sanitized.prompt
    title = sanitized.title
    lyrics = sanitized.lyrics
    if sanitized.sanitized:
        logger.info(
            'Suno generate: sanitized artist/song reference(s) from %s: %s',
            ','.join(sorted({r['field'] for r in sanitized.removed})),
            sanitized.note,
        )

    # ACTIVE (2026-11-13): Spanish section labels ([Verso 1], [Coro]) -> English, BEFORE the
    # lyrics-vs-description check below. That check only knows English labels, so Spanish lyrics
    # silently went to description mode and Suno wrote its own words (9 wasted takes, 2026-11-11).
    lyrics, _lab_l = suno_guard.normalize_section_labels(lyrics)
    prompt, _lab_p = suno_guard.normalize_section_labels(prompt)
    if _lab_l or _lab_p:
        logger.info(f'Suno generate: section labels normalised {(_lab_l + _lab_p)[:6]}')

    _refusal, _guard_fp = _spend_guard('song', lyrics or prompt or style, title, body)
    if _refusal is not None:
        return _refusal

    # Determine mode: custom (explicit lyrics) vs description (Suno writes lyrics)
    if lyrics:
        song_prompt = lyrics
        has_lyrics = True
    elif (use_voice or persona_model == 'voice_persona') and prompt:
        # Voice track: the prompt IS the lyrics to sing in the cloned voice — go
        # straight to custom mode (do NOT munge it into a description). Lets the
        # frontend tag pass plain-line lyrics (structural [Verse] tags can't ride
        # the [SUNO_GENERATE:...] tag — bracket collision — so plain lines only).
        song_prompt = prompt
        has_lyrics = True
    elif '[Verse' in prompt or '[Chorus' in prompt or '[Hook' in prompt or '[Bridge' in prompt:
        song_prompt = prompt
        has_lyrics = True
    else:
        # Description mode — Suno auto-generates lyrics from the description
        combined = f'{style}. {prompt}' if style and prompt else (style or prompt)
        song_prompt = combined[:500]
        has_lyrics = False

    # Build Suno API request
    if has_lyrics:
        request_body = {
            'prompt': song_prompt,
            'customMode': True,
            'instrumental': instrumental,
            'model': 'V5_5',
            'vocalGender': vocal_gender,
            'negativeTags': 'low quality, mumbling, distorted, off-key',
            'style': style or 'Catchy, Radio-friendly, Professional',
        }
        if title:
            request_body['title'] = title
    else:
        request_body = {
            'prompt': song_prompt,
            'customMode': False,
            'instrumental': instrumental,
            'model': 'V5_5',
            'vocalGender': vocal_gender,
        }

    # Attach persona / cloned-voice if provided. voice_persona only works in
    # custom mode — if a cloned voice was requested in description mode, promote
    # to custom mode (song_prompt then acts as the lyrics) so the voiceId is honored.
    if persona_id:
        request_body['personaId'] = persona_id
        request_body['personaModel'] = persona_model or 'style_persona'
        if request_body['personaModel'] == 'voice_persona' and not request_body.get('customMode'):
            request_body['customMode'] = True
        logger.info(f'Suno generate: persona {request_body["personaModel"]} id={persona_id[:12]}…')

    if SUNO_CALLBACK_URL:
        request_body['callBackUrl'] = SUNO_CALLBACK_URL

    logger.info(f'Suno generate: mode={"custom" if has_lyrics else "auto"} prompt={song_prompt[:80]}')

    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}/api/v1/generate',
            headers={'Authorization': f'Bearer {SUNO_API_KEY}', 'Content-Type': 'application/json'},
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno API response: {resp.status_code} {resp.text[:300]}')

        if resp.status_code == 200:
            data = resp.json()
            if data.get('code') == 200 and data.get('data', {}).get('taskId'):
                task_id = data['data']['taskId']
                job_id = str(uuid.uuid4())
                job_record = {
                    'status': 'generating',
                    'prompt': prompt,
                    'title': title,
                    'style': style,
                    'task_id': task_id,
                    'created_at': time.time(),
                    # Read at completion: an instrumental gets NO paid lyrics call.
                    'instrumental': instrumental,
                }
                if sanitized.sanitized:
                    job_record['prompt_sanitized'] = True
                    job_record['sanitized_removals'] = sanitized.removed
                suno_jobs[job_id] = job_record
                _notify_job('started', job_id, job_record)
                _wake_collector()
                _provider_receipt('song')   # live Watch pulse — task accepted, credits committed
                _task_log('submitted', op='song', task_id=task_id, title=title,
                          style=style, prompt=(prompt or '')[:300],
                          fp=_guard_fp, v=_SUBMIT_ROW_V, instrumental=bool(instrumental),
                          **_sanitization_log_fields(sanitized))
                response_payload = _apply_sanitization_to_response({
                    'action': 'generating',
                    'job_id': job_id,
                    'task_id': task_id,
                    'response': f"Cooking! '{title or 'your track'}' is being generated — check back in 30-60 seconds.",
                    'estimated_seconds': 45,
                }, sanitized)
                return jsonify(response_payload)
            else:
                return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        else:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})

    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_sfx(_q, body: dict):
    """Generate a short non-vocal sound effect / ambient stinger.

    Wraps sunoapi.org's "Sounds Generation (V5)" endpoint
    (POST /api/v1/generate/sounds, 2.5 credits). This is NOT a jingle or a song
    — it produces game SFX, UI blips, stingers, ambient beds, etc. with no
    vocals. Returns a taskId in the same shape as /generate, so the normal
    `action=status` poller downloads + saves the clip when ready.

    Inputs:
      prompt   — required, what the sound should be (max 500 chars).
                 e.g. "retro 8-bit coin pickup blip", "wooden mallet thwack",
                 "ominous low brass sting", "arcade game-over jingle no vocals"
      title    — optional label used for the saved filename + metadata.
      loop     — optional bool; soundLoop (seamless looping bed). Default false.
      tempo    — optional int 1-300; soundTempo (BPM). Omit for auto.
      key      — optional musical key (Any, Cm, C#m, ... B). Omit for Any.
    """
    prompt = (_q('prompt') or body.get('prompt', '')).strip()
    if not prompt:
        return jsonify({'action': 'error', 'response': "Need a description of the sound — e.g. 'retro 8-bit coin pickup blip'."})

    title = (_q('title') or body.get('title', '')).strip()
    cleaned, sanitized = sanitize_suno_payload(
        {'prompt': prompt, 'title': title},
        fallback_fields=('prompt',),
    )
    prompt = cleaned['prompt'][:500]
    title = cleaned['title']
    if sanitized.sanitized:
        logger.info('Suno sfx: sanitized artist/song reference(s): %s', sanitized.note)

    loop_raw = _q('loop') or body.get('loop', False)
    if isinstance(loop_raw, bool):
        sound_loop = loop_raw
    else:
        sound_loop = str(loop_raw).lower() in ('true', '1', 'yes')

    request_body = {
        'prompt': prompt,
        # V5_5 matches the proven story.py path (routes/story.py gen_suno_sound,
        # shipped 2026-05-28). sunoapi.org docs say "V5 only" for this endpoint
        # but production uses V5_5 successfully with better quality — match it.
        'model': 'V5_5',
        'soundLoop': sound_loop,
    }

    # Optional tempo (BPM 1-300)
    tempo_raw = _q('tempo') or body.get('tempo', '')
    if tempo_raw not in (None, ''):
        try:
            tempo = int(tempo_raw)
            if 1 <= tempo <= 300:
                request_body['soundTempo'] = tempo
        except (TypeError, ValueError):
            pass

    # Optional musical key
    key = (_q('key') or body.get('key', '')).strip()
    if key and key.lower() != 'any':
        request_body['soundKey'] = key

    # NOTE: deliberately NO callBackUrl for SFX. SFX complete via polling
    # (action=status), which routes them to the sounds subdir and keeps them out
    # of the music library. The webhook callback path registers results as music,
    # so skipping it prevents SFX from leaking into the music player.

    logger.info(f'Suno sfx: loop={sound_loop} prompt={prompt[:80]}')

    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}/api/v1/generate/sounds',
            headers={'Authorization': f'Bearer {SUNO_API_KEY}', 'Content-Type': 'application/json'},
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno sfx response: {resp.status_code} {resp.text[:300]}')

        if resp.status_code == 200:
            data = resp.json()
            if data.get('code') == 200 and data.get('data', {}).get('taskId'):
                task_id = data['data']['taskId']
                job_id = str(uuid.uuid4())
                job_record = {
                    'status': 'generating',
                    'prompt': prompt,
                    'title': title or prompt[:60],
                    'style': 'sfx',
                    'kind': 'sfx',
                    'task_id': task_id,
                    'created_at': time.time(),
                }
                if sanitized.sanitized:
                    job_record['prompt_sanitized'] = True
                    job_record['sanitized_removals'] = sanitized.removed
                suno_jobs[job_id] = job_record
                _provider_receipt('sfx')   # live Watch pulse — task accepted, credits committed
                _task_log('submitted', op='sfx', task_id=task_id,
                          title=title or prompt[:60], prompt=(prompt or '')[:300],
                          **_sanitization_log_fields(sanitized))
                return jsonify(_apply_sanitization_to_response({
                    'action': 'generating',
                    'job_id': job_id,
                    'task_id': task_id,
                    'kind': 'sfx',
                    'response': f"Generating sound: '{title or prompt[:40]}' — check back in ~20-40 seconds.",
                    'estimated_seconds': 30,
                }, sanitized))
            else:
                return jsonify({'action': 'error', 'response': f"Suno SFX error: {data.get('msg', 'Unknown error')}"})
        else:
            return jsonify({'action': 'error', 'response': f'Suno SFX HTTP {resp.status_code}: {resp.text[:200]}'})

    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


# ── JINGLE LENGTH HONESTY (the host agent 2026-09-06, Mike's request) ──────────────
# Suno's jingle recipe is NOT length-deterministic. Measured over the whole task
# log: 13 jingle requests -> 72 generations, only 16 came back <=20s. That is a
# 22% hit rate, with the SAME parameters returning 9.2s and 167.8s on adjacent
# attempts. The skill doc's own row calls this recipe "v1 untested".
#
# The defect was ours, not Suno's: nothing checked the length, so a 44s and a
# 139s clip were both saved and announced as finished jingles. Mike had to be the
# duration check himself, by listening, four times in a row. A system that
# reports success on output that misses the spec it was handed is the same
# failure as a form POST returning 200 on a lead it never stored.
#
# We do NOT auto-retry — each attempt costs credits, and at a 22% hit rate that
# is ~4 generations per usable jingle. We tell the truth and OFFER.
JINGLE_TARGET_MAX_S = 20.0

def _jingle_length_note(kind: str, duration, title: str) -> str:
    """Return '' when the clip is a usable jingle, else an honest note + retry offer."""
    if kind != 'jingle':
        return ''
    try:
        secs = float(duration or 0)
    except (TypeError, ValueError):
        return ''
    if secs <= 0 or secs <= JINGLE_TARGET_MAX_S:
        return ''
    return (f" Heads up: this one came back {secs:.0f}s, longer than the short jingle"
            f" you asked for. Suno doesn't always hit an exact length — it's a bit of a"
            f" lottery on short clips. Want me to try again?")

def _action_jingle(_q, body: dict):
    """Generate a 10-15 second vocal-logo jingle of a brand name.

    Uses the proven recipe (2026-05-05): customMode=false, instrumental=false,
    model=V5, prompt ending in literal `, [Intro` (truncated half-tag) — that
    suffix tells Suno "this is just an intro" so it stops at ~10-15s instead of
    rendering a full song.

    Inputs:
      brand          — required, the brand/company name to be sung
      style          — preset key (see JINGLE_STYLE_PRESETS) OR freetext descriptor.
                       Random preset chosen if omitted.
      vocal_gender   — m | f (default m). Ignored if instrumental=true.
      instrumental   — true to render the jingle as an instrumental audio-logo.
    """
    import random
    brand = (_q('brand') or body.get('brand', '')).strip()
    if not brand:
        return jsonify({'action': 'error', 'response': "Need a brand/company name to sing."})

    _refusal, _guard_fp = _spend_guard('jingle', f'{brand} jingle', f'{brand} Jingle', body)
    if _refusal is not None:
        return _refusal

    style_in = (_q('style') or body.get('style', '')).strip()
    vocal_gender = (_q('vocal_gender') or body.get('vocal_gender', 'm')).lower()
    if vocal_gender not in ('m', 'f'):
        vocal_gender = 'm'

    instrumental_raw = _q('instrumental') or body.get('instrumental', False)
    if isinstance(instrumental_raw, bool):
        instrumental = instrumental_raw
    else:
        instrumental = str(instrumental_raw).lower() in ('true', '1', 'yes')

    # repeat = how many times the brand is sung (1 = shorter ~8-12s, 2 = ~12-15s, default 2)
    repeat_raw = _q('repeat') or body.get('repeat', 2)
    try:
        repeat = max(1, min(3, int(repeat_raw)))
    except (TypeError, ValueError):
        repeat = 2

    # Resolve style: preset key, freetext, random preset, or BARE (no style at all).
    # `bare` flag forces zero style insertion — produces shortest-possible output.
    bare_raw = _q('bare') or body.get('bare', False)
    bare = bool(bare_raw) if isinstance(bare_raw, bool) else str(bare_raw).lower() in ('true', '1', 'yes')
    if bare:
        style_in = ''  # force empty so style_keyword resolves to ''

    cleaned, sanitized = sanitize_suno_payload(
        {'brand': brand, 'style': style_in},
        fallback_fields=('brand', 'style'),
        fallback_values={'brand': 'Original Brand', 'style': 'upbeat'},
    )
    brand = cleaned['brand']
    style_in = cleaned['style']
    if sanitized.sanitized:
        logger.info('Suno jingle: sanitized artist/song reference(s): %s', sanitized.note)

    style_key = ''
    if bare:
        style_in = ''
    elif style_in and style_in.lower() in JINGLE_STYLE_PRESETS:
        style_key = style_in.lower()
    elif not style_in:
        style_key = random.choice(list(JINGLE_STYLE_PRESETS.keys()))

    # Resolve short style keyword (1-3 words). For freetext, use as-is but trim hard.
    if style_key:
        style_keyword = JINGLE_STYLE_PRESETS[style_key]['keyword']
    else:
        # freetext — strip to first ~3 words to keep the prompt minimal
        style_keyword = ' '.join(style_in.split()[:3]) if style_in else ''
    style_descriptor = style_keyword  # for metadata logging

    # Recipe v4 (2026-05-05): minimalist — matches Mike's verified-working pattern from
    # 2026-05-05 with a single short style keyword inserted before "vocal logo jingle".
    # The truncated `, [Intro` (no closing bracket) signals "this is just an intro" so
    # Suno renders 10-15s instead of a full song. Recipe history:
    #   v1 — multi-clause style descriptor → 30-141s (too long, descriptor inflated output)
    #   v2 — customMode=true skeleton lyrics → 531 refunded (lyrics too short)
    #   v3 — customMode=false with inline [Intro]...[End] block → 400 malformed
    #   v4 — minimal keyword + Mike's exact `, [Intro` truncation
    negative_tags = 'verse, chorus, full song, long intro, padding, extended outro, lengthy, repeat hook, second verse'
    # v5 uses model V5 (not V5.5) — V5.5 tends to render fuller/longer outputs;
    # V5 hits the 10-15s short-form sweet spot more reliably with the truncated
    # `, [Intro` trick.
    # Brand-repeat: 1× sends the brand once (shortest), 2× duplicates it (slightly
    # longer), 3× three times. Each extra brand mention adds brand-word-count words
    # to the prompt — keep total ≤5 words for the [Intro recipe to hold (verified
    # 2026-05-07: prompt ≤5 words = 10-30s output, ≥7 = 60s+).
    brand_phrase = ' '.join([brand] * max(1, repeat))
    if instrumental:
        kw_phrase = f'{style_keyword} ' if style_keyword else ''
        jingle_prompt = f'{brand_phrase} {kw_phrase}instrumental audio logo, [Intro'
        request_body = {
            'prompt': jingle_prompt,
            'customMode': False,
            'instrumental': True,
            'model': 'V5',
            'negativeTags': negative_tags + ', vocals, lyrics, singing',
        }
    else:
        kw_phrase = f'{style_keyword} ' if style_keyword else ''
        jingle_prompt = f'{brand_phrase} {kw_phrase}vocal logo jingle, [Intro'
        request_body = {
            'prompt': jingle_prompt,
            'customMode': False,
            'instrumental': False,
            'model': 'V5',
            'vocalGender': vocal_gender,
            'negativeTags': negative_tags,
        }

    if SUNO_CALLBACK_URL:
        request_body['callBackUrl'] = SUNO_CALLBACK_URL

    logger.info(f'Suno jingle: brand={brand!r} style_key={style_key!r} '
                f'gender={vocal_gender} instrumental={instrumental} repeat={repeat} '
                f'prompt={jingle_prompt[:120]!r}')

    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}/api/v1/generate',
            headers={'Authorization': f'Bearer {SUNO_API_KEY}', 'Content-Type': 'application/json'},
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno jingle API response: {resp.status_code} {resp.text[:300]}')

        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})

        data = resp.json()
        if data.get('code') != 200 or not data.get('data', {}).get('taskId'):
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})

        task_id = data['data']['taskId']
        job_id = str(uuid.uuid4())
        job_record = {
            'status': 'generating',
            'prompt': jingle_prompt,
            'title': f'{brand} Jingle',
            'style': style_descriptor,
            'task_id': task_id,
            'created_at': time.time(),
            'kind': 'jingle',
            'brand': brand,
            'style_key': style_key,
            'vocal_gender': vocal_gender,
            'instrumental': instrumental,
            'repeat': repeat,
        }
        if sanitized.sanitized:
            job_record['prompt_sanitized'] = True
            job_record['sanitized_removals'] = sanitized.removed
        suno_jobs[job_id] = job_record
        _notify_job('started', job_id, job_record)
        _wake_collector()
        _provider_receipt('jingle')   # live Watch pulse — task accepted, credits committed
        _task_log('submitted', op='jingle', task_id=task_id, title=f'{brand} Jingle',
                  style=style_descriptor, prompt=(jingle_prompt or '')[:300],
                  fp=_guard_fp, v=_SUBMIT_ROW_V, instrumental=bool(instrumental),
                  **_sanitization_log_fields(sanitized))
        return jsonify(_apply_sanitization_to_response({
            'action': 'generating',
            'job_id': job_id,
            'task_id': task_id,
            'kind': 'jingle',
            'brand': brand,
            'style_key': style_key,
            'response': f"Cooking your '{brand}' jingle ({style_key or 'custom'}) — ready in ~45-60s.",
            'estimated_seconds': 45,
        }, sanitized))

    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_list_jingles():
    """Return only generations tagged kind=jingle, newest first."""
    metadata = _load_generated_metadata()
    jingles = []
    for f in sorted(GENERATED_MUSIC_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if f.suffix.lower() not in {'.mp3', '.wav', '.ogg', '.m4a'}:
            continue
        meta = metadata.get(f.name, {})
        if meta.get('kind') != 'jingle':
            continue
        jingles.append({
            'filename': f.name,
            'title': meta.get('title', f.stem),
            'brand': meta.get('brand', ''),
            'style_key': meta.get('style_key', ''),
            'vocal_gender': meta.get('vocal_gender', ''),
            'instrumental': meta.get('instrumental', False),
            'duration_seconds': meta.get('duration_seconds', 0),
            'created_date': meta.get('created_date', ''),
            'description': meta.get('description', ''),
            'url': f'/generated_music/{f.name}',
            'size_bytes': f.stat().st_size,
        })
    return jsonify({
        'action': 'list_jingles',
        'count': len(jingles),
        'jingles': jingles,
        'response': f'Got {len(jingles)} jingles in the vault.',
    })


def _claim_collect(job_id: str) -> bool:
    with _suno_lock:
        if job_id in _collecting_jobs:
            return False
        _collecting_jobs.add(job_id)
    return True


def _release_collect(job_id: str) -> None:
    with _suno_lock:
        _collecting_jobs.discard(job_id)


def _action_status(job_id: str):
    """Poll generation status; downloads song when Suno reports SUCCESS."""
    if not job_id:
        # Return status of most recent job
        if suno_jobs:
            job_id = max(suno_jobs.keys())
        else:
            return jsonify({'action': 'status', 'status': 'no_jobs', 'response': 'No songs cooking right now.'})

    if job_id not in suno_jobs:
        return jsonify({'action': 'status', 'status': 'not_found', 'response': "Can't find that job."})

    job = suno_jobs[job_id]
    # Every open page polls every running song, so only one request at a time may
    # collect a given job (download, queue the "ready" / "failed" notice).
    if not _claim_collect(job_id):
        return jsonify({'action': 'status', 'status': 'generating', 'job_id': job_id,
                        'response': 'Still working...'})
    try:
        # WAV / video / lyrics jobs produce a file or text, not a song: their result
        # lives behind a different record-info endpoint (see _PROCESS_RESULTS).
        if job.get('kind') in _PROCESS_RESULTS:
            return _process_status(job_id, job)
        return jsonify(_song_status(job_id, job))
    finally:
        _release_collect(job_id)


def _fail_job(job_id: str, job: dict, task_id: str, reason: str) -> None:
    """Suno could not make the song. The poller and the webhook both report it: once."""
    with _suno_lock:
        if job.get('status') in ('failed', 'complete'):
            return
        job['status'] = 'failed'
        job['error'] = reason
        _queue_failure(job_id, job, task_id, reason)
    _task_log('failed', op=job.get('kind', 'song'), task_id=task_id, reason=str(reason)[:300])
    logger.warning(f'Suno job {job_id} failed: {reason}')
    _notify_job('failed', job_id, job)


def _queue_ready(job, entry: dict) -> None:
    """The collector, a status poll and the webhook can finish one job together."""
    with _suno_lock:
        if job is not None:
            if job.get('announced'):
                return
            job['announced'] = True
        completed_songs_queue.append(entry)


def _queue_failure(job_id: str, job: dict, task_id: str, reason: str) -> None:
    if job.get('quiet'):   # an old row: the owner may have heard this long ago
        return
    failed_songs_queue.append({
        'job_id': job_id,
        'task_id': task_id,
        'kind': job.get('kind', 'song'),
        'brand': job.get('brand', ''),
        'title': job.get('title', ''),
        'reason': reason,
        'failed_at': datetime.now().isoformat(),
    })


# record-info states that mean there will be no song. Anything else stays open; the
# collector's bounded tries end it.
_SONG_FAILED_STATES = frozenset({'CREATE_TASK_FAILED', 'GENERATE_AUDIO_FAILED',
                                 'SENSITIVE_WORD_ERROR', 'FAIL', 'FAILED', 'ERROR'})

_NO_AUDIO_REASONS = {
    'deleted': 'That song was deleted.',
    'too_large': 'The song was made but is too large to save.',
    'gave_up': 'The song was made or paid for, but its audio could not be fetched.',
}


def _no_audio_answer(job_id: str, job: dict) -> dict:
    final = job.get('final', '')
    return {'action': 'status', 'status': 'complete_no_audio', 'job_id': job_id,
            'final': bool(final), 'deleted': final == 'deleted',
            'response': _NO_AUDIO_REASONS.get(
                final, 'The song was made but could not be downloaded yet. The server keeps trying.')}


def _give_up(job_id: str, job: dict, why: str) -> None:
    """No more tries for this task, also not after a restart."""
    job['status'] = 'no_audio'
    job['final'] = why
    _task_log('gave_up', task_id=job.get('task_id', ''), reason=why)
    if why != 'deleted':
        logger.error('Suno: gave up on task %s (%s): %s', job.get('task_id', ''),
                     why, _NO_AUDIO_REASONS[why])
        _queue_failure(job_id, job, job.get('task_id', ''), _NO_AUDIO_REASONS[why])
    _notify_job('no_audio', job_id, job, final=True, deleted=why == 'deleted')


def _song_status(job_id: str, job: dict, retry: bool = False) -> dict:
    """One status check for a song job, downloading it when ready. No Flask objects:
    the collector calls this from its own thread (`retry`: try a no-audio job again)."""
    # A failed job is final: asking again must not queue the failure a second time.
    if job.get('status') == 'failed':
        return {
            'action': 'failed',
            'status': 'failed',
            'job_id': job_id,
            'kind': job.get('kind', 'song'),
            'reason': job.get('error', ''),
            'response': f"Suno couldn't make the song: {job.get('error', '')}",
        }

    # Ready at Suno but not saved: only the collector tries again, on its own schedule.
    if job.get('status') == 'no_audio' and (job.get('final') or not retry):
        return _no_audio_answer(job_id, job)

    # If already complete, just report
    if job.get('status') == 'complete':
        return dict({
            'action': 'complete',
            'status': 'complete',
            'job_id': job_id,
            'song_id': job.get('song_id', ''),
            'title': job.get('title', 'Generated Track'),
            'url': job.get('url', ''),
            'response': (f"Done! '{job.get('title', 'your track')}' is ready to spin!"
                         + _jingle_length_note(job.get('kind', 'song'),
                                               job.get('duration', 0),
                                               job.get('title', 'your track'))),
        })

    elapsed = time.time() - job['created_at']

    # Don't bother polling Suno for the first 20 seconds
    if elapsed < 20:
        return dict({
            'action': 'status',
            'status': 'generating',
            'elapsed_seconds': int(elapsed),
            'response': f'Still cooking — about {max(0, 30 - int(elapsed))} more seconds...',
        })

    task_id = job.get('task_id')
    if not task_id:
        return dict({'action': 'status', 'status': 'generating', 'elapsed_seconds': int(elapsed), 'response': 'Generating...'})

    try:
        check = http_requests.get(
            f'{SUNO_API_BASE}/api/v1/generate/record-info',
            headers={'Authorization': f'Bearer {SUNO_API_KEY}'},
            params={'taskId': task_id},
            timeout=15,
        )
        logger.debug(f'Suno status check: {check.status_code} {check.text[:300]}')

        if check.status_code == 200:
            cdata = check.json()
            if cdata.get('code') == 200:
                status_data = cdata.get('data', {})
                gen_status = status_data.get('status', '')
                # CALLBACK_EXCEPTION is the provider's call to us failing (our own 503
                # does that), not the song: with audio in the answer, collect it.
                if gen_status == 'CALLBACK_EXCEPTION' and any(
                        c.get('audioUrl') or c.get('audio_url') or c.get('sourceAudioUrl')
                        for c in (status_data.get('response') or {}).get('sunoData') or []):
                    gen_status = 'SUCCESS'

                if gen_status == 'SUCCESS':
                    songs = status_data.get('response', {}).get('sunoData', [])
                    # Durable ledger: record EVERY clip id (incl. the second one
                    # we don't download) so task_id ↔ suno_id never gets lost.
                    for _clip in songs:
                        _task_log('clip', task_id=task_id, suno_id=_clip.get('id', ''),
                                  title=_clip.get('title', ''),
                                  duration=_clip.get('duration', 0), leg='poller')
                    # Suno returns 2 clips per generation — only take the first one
                    songs = songs[:1] if songs else []
                    final_why = ''   # set when trying again could not help
                    for song in songs:
                        # sourceAudioUrl is the original/high-quality URL the
                        # sounds endpoint returns (see routes/story.py); kept as
                        # a fallback so SFX jobs download correctly. Additive —
                        # songs/jingles still prefer audioUrl, unchanged.
                        audio_url = song.get('audioUrl') or song.get('audio_url') or song.get('sourceAudioUrl')
                        if not audio_url:
                            continue
                        song_id = song.get('id', task_id)
                        _raw_title = song.get('title') or ''
                        # Suno API sometimes returns song ID as title — reject UUIDs
                        if _raw_title and not _is_uuid(_raw_title):
                            song_title = _raw_title
                        else:
                            song_title = job.get('title') or job.get('prompt', '')[:60] or 'Generated Track'
                        duration = song.get('duration', 0)
                        slug = _slugify_title(song_title)
                        # SFX go to the dedicated sounds subdir, separate from music.
                        _is_sfx = job.get('kind') == 'sfx'
                        _dir = GENERATED_SOUNDS_DIR if _is_sfx else GENERATED_MUSIC_DIR
                        _url_base = '/generated_music/sfx' if _is_sfx else '/generated_music'
                        # Cross-worker dedupe: the webhook callback and this poller
                        # both download "the first clip" from separate gunicorn
                        # workers (suno_jobs is per-worker memory), and
                        # _unique_filename never reuses a name — so the second
                        # writer saved the SAME clip again as <title>-2.mp3.
                        # The shared metadata file is the cross-worker truth:
                        # if this suno_id is already saved, reuse that file.
                        filename = ''
                        if song_id and not _is_sfx:
                            filename = next(
                                (fn for fn, md in _load_generated_metadata().items()
                                 if isinstance(md, dict) and md.get('suno_id') == song_id
                                 and (_dir / fn).exists()), '')
                        if not filename:
                            # a late poll must not bring back a song the person deleted
                            if not _is_sfx and _songs().was_deleted(song_id):
                                final_why = 'deleted'
                                continue
                            if _is_sfx:
                                filename = _unique_filename(_dir, slug)

                        # a song gets its name only once the bytes are here (publish)
                        if not filename or not (_dir / filename).exists():
                            try:
                                audio_resp = _safe_get(audio_url, timeout=60, stream=True)
                            except ValueError:
                                continue
                            if audio_resp.status_code == 200:
                                content_length = int(audio_resp.headers.get('Content-Length', 0))
                                if content_length > SUNO_MAX_DOWNLOAD_BYTES:
                                    logger.warning(f'Suno download rejected: Content-Length {content_length} exceeds limit')
                                    final_why = 'too_large'
                                    continue
                                chunks = []
                                total = 0
                                for chunk in audio_resp.iter_content(chunk_size=65536):
                                    total += len(chunk)
                                    if total > SUNO_MAX_DOWNLOAD_BYTES:
                                        logger.warning(f'Suno download aborted: exceeded {SUNO_MAX_DOWNLOAD_BYTES} bytes')
                                        final_why = 'too_large'
                                        break
                                    chunks.append(chunk)
                                else:
                                    if _is_sfx:
                                        _data = b''.join(chunks)
                                        filename = _songs().add_file(
                                            GENERATED_MUSIC_DIR, f'sfx/{filename}', lambda out: out.write(_data),
                                            paid=True, expected=_expected_size(audio_resp, _data))
                                    else:
                                        filename = _songs().publish(b''.join(chunks), slug, song_id, task_id,
                                                                    GENERATED_METADATA_FILE,
                                                                    expected=_expected_size(audio_resp, b''.join(chunks)))
                                    if filename:
                                        logger.info(f'Suno downloaded: {song_title} → {filename}')
                            else:
                                logger.warning(f'Suno download failed: {audio_resp.status_code}')
                                continue

                        if not filename:  # deleted while it was downloading, or nothing arrived
                            final_why = final_why or ('' if _is_sfx else 'deleted')
                            continue

                        kind = job.get('kind', 'song')
                        song_lyrics = song.get('prompt', '') or song.get('lyrics', '')

                        # SFX are NOT music — keep them out of the music metadata
                        # AND the music player's completed-songs queue so they
                        # don't pollute the music library. The status response
                        # below still returns the URL so the caller gets the clip.
                        if not _is_sfx:
                            extra = {}
                            if kind == 'jingle':
                                extra = {
                                    'brand': job.get('brand', ''),
                                    'style_key': job.get('style_key', ''),
                                    'vocal_gender': job.get('vocal_gender', ''),
                                    'instrumental': job.get('instrumental', False),
                                }
                            if song_lyrics:
                                extra['lyrics'] = song_lyrics
                            _add_song_to_metadata(
                                filename=filename,
                                title=song_title,
                                prompt=job.get('prompt', ''),
                                style=job.get('style', ''),
                                duration=duration,
                                song_id=song_id,
                                kind=kind,
                                extra=extra,
                                task_id=task_id,
                                suno_tags=song.get('tags', ''),
                                style_borrowed=job.get('style_borrowed', False),
                            )
                            # audioId is the clip's own id — never the task_id fallback.
                            _schedule_lyrics_fetch(task_id, song.get('id', ''), filename,
                                                   lyrics=song_lyrics,
                                                   instrumental=job.get('instrumental', False),
                                                   kind=kind, paid=not job.get('words_unknown'))

                        # Update job
                        job['status'] = 'complete'
                        job['song_id'] = song_id
                        job['title'] = song_title
                        job['url'] = f'{_url_base}/{filename}'
                        _notify_job('done', job_id, job)

                        # Notify frontend poller — music only (SFX skip the music queue)
                        if not _is_sfx:
                            _queue_ready(job, {
                                'song_id': song_id,
                                'filename': filename,
                                'title': song_title,
                                'job_id': job_id,
                                'kind': kind,
                                'url': f'{_url_base}/{filename}',
                                'completed_at': datetime.now().isoformat(),
                                'prompt': job.get('prompt', ''),
                                'lyrics': song_lyrics,
                            })

                        return dict({
                            'action': 'complete',
                            'status': 'complete',
                            'job_id': job_id,
                            'song_id': song_id,
                            'title': song_title,
                            'url': f'{_url_base}/{filename}',
                            'response': (f"Done! '{song_title}' is ready to spin!"
                                         + _jingle_length_note(kind, duration, song_title)),
                            'duration_seconds': round(float(duration or 0), 1),
                        })

                    if job.get('kind') == 'sfx':   # not tracked or collected: ask again any time
                        return {'action': 'status', 'status': 'complete_no_audio',
                                'response': 'Song generated but audio unavailable.'}
                    if final_why:
                        _give_up(job_id, job, final_why)
                    elif job.get('status') != 'no_audio':
                        job['status'] = 'no_audio'
                        logger.warning(f'Suno job {job_id}: made, but no audio could be downloaded yet')
                        _notify_job('no_audio', job_id, job)
                    return _no_audio_answer(job_id, job)

                elif gen_status not in _SONG_FAILED_STATES:
                    return dict({
                        'action': 'status',
                        'status': 'generating',
                        'elapsed_seconds': int(elapsed),
                        'response': f'Still cooking ({gen_status})...',
                    })
                else:
                    reason = status_data.get('errorMessage') or status_data.get('msg') or gen_status or 'generation failed'
                    _fail_job(job_id, job, task_id, reason)
                    return dict({
                        'action': 'failed',
                        'status': 'failed',
                        'job_id': job_id,
                        'kind': job.get('kind', 'song'),
                        'reason': reason,
                        'response': f"Suno couldn't make the song: {reason}",
                    })

    except Exception as exc:
        logger.warning(f'Suno status poll error: {exc}')

    return dict({
        'action': 'status',
        'status': 'generating',
        'elapsed_seconds': int(elapsed),
        'response': f'Still working... ({int(elapsed)}s elapsed)',
    })


def _action_credits():
    """Check remaining Suno API credits."""
    try:
        # sunoapi.org's credits endpoint is /api/v1/generate/credit and answers
        # {"code": 200, "data": <number>}. The old /api/v1/account/credits path is a 404,
        # so this check always reported an error (measured 2026-10-12).
        resp = http_requests.get(
            f'{SUNO_API_BASE}/api/v1/generate/credit',
            headers={'Authorization': f'Bearer {SUNO_API_KEY}'},
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict) and data.get('code') not in (None, 200):
                return jsonify({'action': 'error', 'response': f"Credits check failed: {data.get('msg') or data.get('code')}"})
            d = data.get('data') if isinstance(data, dict) else None
            credits = d.get('credits', '?') if isinstance(d, dict) else (d if d is not None else '?')
            return jsonify({'action': 'credits', 'credits': credits, 'response': f'Suno credits remaining: {credits}'})
        return jsonify({'action': 'error', 'response': f'Credits check failed: HTTP {resp.status_code}'})
    except Exception as exc:
        return jsonify({'action': 'error', 'response': f'Credits check error: {exc}'})


# ---------------------------------------------------------------------------
# The server collects its own songs.
#
# A paid song used to be downloaded only when a webhook landed or a page asked for its
# status: a phone locked for a while with no webhook meant nobody ever fetched it. One
# shared thread now asks for every song still unsaved after _COLLECT_AFTER_S. It submits
# nothing, saves through the same dedupe as the poller, stops after a bounded number of
# tries, and does not exist while there is nothing to collect. After a restart the open
# tasks come back from suno-task-log.jsonl.
# ---------------------------------------------------------------------------

_COLLECT_AFTER_S = 120          # webhook and open pages go first
_COLLECT_TICK_S = 30
_COLLECT_FOR_S = 24 * 3600      # then give up (also the oldest task recovered at start)
_COLLECT_MAX_TRIES = 40
_COLLECT_RECOVER_MAX = 20
_COLLECT_OPS = frozenset({'song', 'jingle', 'extend', 'cover', 'add_vocals',
                          'add_instrumental', 'replace_section'})


def _collectable(job: dict) -> bool:
    return (_is_song_job(job) and job.get('kind') not in _PROCESS_RESULTS
            and bool(job.get('task_id')) and not job.get('final')
            and job.get('status') in ('generating', 'no_audio'))


def _collect_delay(tries: int) -> int:
    """Every minute at first, then doubling up to hourly."""
    return 60 if tries < 10 else min(3600, 60 * 2 ** min(tries - 9, 6))


def _collect_due(now: float = None) -> None:
    now = time.time() if now is None else now
    for job_id, job in list(suno_jobs.items()):
        if not _collectable(job):
            continue
        if now < job.get('next_collect', job.get('created_at', now) + _COLLECT_AFTER_S):
            continue
        if not _claim_collect(job_id):
            continue
        try:
            tries = job['collect_tries'] = job.get('collect_tries', 0) + 1
            job['next_collect'] = now + _collect_delay(tries)
            try:
                saved = _song_saved_for_task(job['task_id'])
                if saved:
                    job.update(status='complete', url=f'/generated_music/{saved}')
                    _notify_job('done', job_id, job)
                else:
                    _song_status(job_id, job, retry=True)
            except Exception as exc:
                logger.warning(f'Suno collector: job {job_id}: {exc}')
            if _collectable(job) and (tries >= _COLLECT_MAX_TRIES
                                      or now - job.get('created_at', now) >= _COLLECT_FOR_S):
                _give_up(job_id, job, 'gave_up')
        finally:
            _release_collect(job_id)


def _recover_jobs(now: float = None) -> None:
    """Put back the recent song tasks that have no saved file and no final row."""
    now = time.time() if now is None else now
    submitted, too_old, closed = {}, set(), set()
    try:
        with Anchored(GENERATED_MUSIC_DIR, GENERATED_MUSIC_DIR / 'suno-task-log.jsonl').open(
                errors='replace') as f:
            for line in f:
                try:
                    row = json.loads(line)
                    task_id = row.get('task_id')
                    if not task_id:
                        continue
                    if row.get('filename') or row.get('event') in ('failed', 'gave_up'):
                        closed.add(task_id)
                    elif row.get('event') == 'submitted' and row.get('op') in _COLLECT_OPS:
                        at = datetime.fromisoformat(row['ts']).timestamp()
                        if now - at < _COLLECT_FOR_S:
                            submitted[task_id] = (at, row)
                        else:
                            too_old.add(task_id)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except OSError:
        return
    held = {j.get('task_id') for j in list(suno_jobs.values())}
    open_tasks = sorted(((at, t, row) for t, (at, row) in submitted.items()
                         if t not in closed and t not in held), reverse=True)
    taken = open_tasks[:_COLLECT_RECOVER_MAX]
    for at, task_id, row in taken:
        job = {'status': 'generating', 'task_id': task_id, 'created_at': at,
               'title': row.get('title', ''), 'prompt': row.get('prompt', ''),
               'style': row.get('style', ''),
               'kind': 'song' if row.get('op') == 'song' else row.get('op')}
        new_row = row.get('v') == _SUBMIT_ROW_V
        if not new_row:
            job['quiet'] = True
        if new_row and isinstance(row.get('instrumental'), bool):
            job['instrumental'] = row['instrumental']
        else:
            job['words_unknown'] = True
        if job['kind'] == 'jingle' and job['title'].endswith(' Jingle'):
            job['brand'] = job['title'][:-len(' Jingle')]
        suno_jobs[task_id] = job
    if taken:
        logger.info(f'Suno collector: {len(taken)} unsaved task(s) from the task log')
    left = len(open_tasks) - len(taken) + len(too_old - closed - held)
    if left:
        logger.warning(f'Suno collector: {left} task(s) with no saved song not taken up again '
                       f'(older than {_COLLECT_FOR_S // 3600} h, or over {_COLLECT_RECOVER_MAX})')


def _collector_sleep() -> None:
    """A seam so a test can run the thread without waiting."""
    time.sleep(_COLLECT_TICK_S)


def _collector_run(recover: bool) -> None:
    global _collector_thread
    if recover:
        try:
            _recover_jobs()
        except Exception as exc:
            logger.warning(f'Suno collector: could not read the task log: {exc}')
    while True:
        with _suno_lock:
            if not any(_collectable(j) for j in list(suno_jobs.values())):
                _collector_thread = None
                return
        _collector_sleep()
        try:
            _collect_due()
        except Exception as exc:
            logger.warning(f'Suno collector: {exc}')


def _wake_collector(recover: bool = False) -> None:
    global _collector_thread
    if not _collector_on or not SUNO_API_KEY:
        return
    with _suno_lock:
        if _collector_thread is not None:
            return
        _collector_thread = threading.Thread(target=_collector_run, args=(recover,),
                                             name='suno-collector', daemon=True)
        _collector_thread.start()


def start_collector() -> None:
    """Called once by server.py at app start."""
    global _collector_on
    _collector_on = True
    _wake_collector(recover=True)


# ---------------------------------------------------------------------------
# Studio editing / processing helpers + handlers (2026-06-25)
#
# These wrap sunoapi.org edit/process endpoints (extend, cover, add vocals,
# add/strip instrumental, replace section, lyrics, timestamped lyrics, WAV,
# stem separation, style boost, music video, song details). Endpoint paths
# confirmed against docs.sunoapi.org (2026-06-25). They follow the same
# job-tracking pattern as _action_generate: POST → store taskId in suno_jobs →
# the caller polls action=status. Operations that produce audio (extend, cover,
# add_vocals, add_instrumental, replace_section) return a taskId in the standard
# /generate shape, so the existing _action_status poller downloads + saves them.
#
# Identity resolution: most edit/process endpoints need a Suno {taskId, audioId}
# pair. We resolve these from generated_metadata.json (suno_id == audioId,
# task_id == parent taskId, persisted since 2026-06-25). Upload-based endpoints
# (cover, add_vocals, add_instrumental) instead take a public uploadUrl, which
# we build from the song's web URL via PUBLIC_BASE_URL/DOMAIN.
# ---------------------------------------------------------------------------

# Public base used to build absolute uploadUrl values that sunoapi.org can fetch.
_PUBLIC_BASE_URL = (
    os.environ.get('PUBLIC_BASE_URL')
    or (f'https://{_domain}' if _domain else '')
).rstrip('/')


def _suno_headers() -> dict:
    return {'Authorization': f'Bearer {SUNO_API_KEY}', 'Content-Type': 'application/json'}


def _resolve_song(_q, body: dict) -> dict:
    """Resolve a song reference from request params into a normalized dict.

    Accepts any of: filename, audio_id (suno_id), task_id, song_url.
    Returns {filename, audio_id, task_id, title, style, lyrics, upload_url, meta}.
    Looks up generated_metadata.json by filename when available to backfill
    audio_id / task_id / title / style / lyrics.
    """
    filename = (_q('filename') or body.get('filename', '')).strip()
    audio_id = (_q('audio_id') or body.get('audio_id', '')).strip()
    task_id = (_q('task_id') or body.get('task_id', '')).strip()
    song_url = (_q('song_url') or body.get('song_url', '')).strip()

    meta = {}
    metadata = _load_generated_metadata()

    # If we only got a URL, derive the filename from its last path segment.
    if not filename and song_url:
        filename = song_url.rstrip('/').split('/')[-1]

    if filename and filename in metadata:
        meta = metadata[filename]
        audio_id = audio_id or meta.get('suno_id', '')
        task_id = task_id or meta.get('task_id', '')

    # Build an absolute uploadUrl Suno can fetch.
    upload_url = ''
    if song_url.startswith('http'):
        upload_url = song_url
    elif filename:
        web_path = f'/generated_music/{filename}'
        if _PUBLIC_BASE_URL:
            upload_url = f'{_PUBLIC_BASE_URL}{web_path}'

    return {
        'filename': filename,
        'audio_id': audio_id,
        'task_id': task_id,
        'title': meta.get('title', '') or (Path(filename).stem if filename else ''),
        'style': meta.get('style', '') or meta.get('genre', ''),
        'lyrics': meta.get('lyrics', ''),
        'upload_url': upload_url,
        'meta': meta,
    }


def _submit_suno_job(endpoint: str, request_body: dict, kind: str,
                     job_extra: dict = None, op: str = None,
                     est_seconds: int = 60, response_msg: str = None):
    """POST a generation-style request, register a job, return the standard JSON.

    `endpoint` is the path under SUNO_API_BASE. Used by all audio-producing
    studio actions (extend, cover, add_vocals, add_instrumental, replace_section)
    which return a taskId in the /generate shape the action=status poller reads.
    """
    request_body = dict(request_body)
    _text_keys = ('style', 'tags', 'prompt', 'title', 'fullLyrics')
    present_fields = {k: request_body[k] for k in _text_keys if isinstance(request_body.get(k), str)}
    cleaned, sanitized = sanitize_suno_payload(
        present_fields,
        fallback_fields=('style', 'tags', 'prompt'),
    )
    for k, v in cleaned.items():
        request_body[k] = v
    if sanitized.sanitized:
        logger.info(
            'Suno %s: sanitized artist/song reference(s) from %s: %s',
            kind,
            ','.join(sorted({r['field'] for r in sanitized.removed})),
            sanitized.note,
        )

    if SUNO_CALLBACK_URL:
        request_body.setdefault('callBackUrl', SUNO_CALLBACK_URL)

    logger.info(f'Suno {kind}: POST {endpoint} body={json.dumps(request_body)[:300]}')
    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}{endpoint}',
            headers=_suno_headers(),
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno {kind} response: {resp.status_code} {resp.text[:300]}')

        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})

        data = resp.json()
        if data.get('code') != 200 or not data.get('data', {}).get('taskId'):
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})

        task_id = data['data']['taskId']
        job_id = str(uuid.uuid4())
        job = {
            'status': 'generating',
            'prompt': request_body.get('prompt', ''),
            'title': request_body.get('title', '') or kind.title(),
            'style': request_body.get('style', '') or request_body.get('tags', ''),
            'task_id': task_id,
            'created_at': time.time(),
            'kind': kind,
            'instrumental': bool(request_body.get('instrumental', False)),
        }
        if job_extra:
            job.update(job_extra)
        # Keep sanitized values authoritative on the job record & task log.
        if 'title' in cleaned:
            job['title'] = cleaned['title'] or kind.title()
        if 'style' in cleaned:
            job['style'] = cleaned['style']
        elif 'tags' in cleaned:
            job['style'] = cleaned['tags']
        if sanitized.sanitized:
            job['prompt_sanitized'] = True
            job['sanitized_removals'] = sanitized.removed
        suno_jobs[job_id] = job
        _notify_job('started', job_id, job)
        _wake_collector()
        _provider_receipt(op or kind)
        _task_log('submitted', op=op or kind, task_id=task_id,
                  title=job.get('title', ''), style=job.get('style', ''),
                  prompt=(job.get('prompt', '') or '')[:300],
                  v=_SUBMIT_ROW_V, instrumental=bool(job.get('instrumental', False)),
                  **_sanitization_log_fields(sanitized))
        return jsonify(_apply_sanitization_to_response({
            'action': 'generating',
            'job_id': job_id,
            'task_id': task_id,
            'kind': kind,
            'response': response_msg or f'{kind.replace("_", " ").title()} started — check back shortly.',
            'estimated_seconds': est_seconds,
        }, sanitized))
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_extend(_q, body: dict):
    """Extend/continue an existing song. POST /api/v1/generate/extend."""
    src = _resolve_song(_q, body)
    if not src['audio_id']:
        return jsonify({'action': 'error', 'response': 'Need a song with a known Suno audio id to extend.'})

    prompt = (_q('prompt') or body.get('prompt', '')).strip()
    style = (_q('style') or body.get('style', '')).strip() or src['style'] or 'Same style as original'
    title = (_q('title') or body.get('title', '')).strip() or src['title'] or 'Extended Track'
    model = (_q('model') or body.get('model', '')).strip() or 'V5_5'

    continue_at_raw = _q('continue_at') or body.get('continue_at', '')
    request_body = {
        'audioId': src['audio_id'],
        'model': model,
    }
    if src['task_id']:
        request_body['taskId'] = src['task_id']

    # defaultParamFlag=true → we provide prompt/style/title/continueAt.
    if prompt or continue_at_raw not in (None, ''):
        request_body['defaultParamFlag'] = True
        request_body['prompt'] = prompt or 'Continue the song naturally'
        request_body['style'] = style
        request_body['title'] = title
        try:
            request_body['continueAt'] = float(continue_at_raw)
        except (TypeError, ValueError):
            request_body['continueAt'] = 0
    else:
        request_body['defaultParamFlag'] = False

    return _submit_suno_job(
        '/api/v1/generate/extend', request_body, 'extend',
        job_extra={'title': title, 'style': style,
                   'style_borrowed': not (_q('style') or body.get('style', '')).strip()},
        op='extend',
        response_msg=f"Extending '{title}' — check back in ~60s.",
    )


def _action_cover(_q, body: dict):
    """Generate a cover/remix in a new style. POST /api/v1/generate/upload-cover."""
    src = _resolve_song(_q, body)
    if not src['upload_url']:
        return jsonify({'action': 'error', 'response': 'Need a public song URL to cover — set PUBLIC_BASE_URL/DOMAIN or pass song_url.'})

    prompt = (_q('prompt') or body.get('prompt', '')).strip()
    style = (_q('style') or body.get('style', '')).strip()
    title = (_q('title') or body.get('title', '')).strip() or (f"{src['title']} (Cover)" if src['title'] else 'Cover')
    model = (_q('model') or body.get('model', '')).strip() or 'V5_5'
    instrumental_raw = _q('instrumental') or body.get('instrumental', False)
    instrumental = instrumental_raw if isinstance(instrumental_raw, bool) else str(instrumental_raw).lower() in ('true', '1', 'yes')

    # Custom mode when an explicit style is supplied (lets us steer the remix).
    custom_mode = bool(style)
    request_body = {
        'uploadUrl': src['upload_url'],
        'customMode': custom_mode,
        'instrumental': instrumental,
        'model': model,
    }
    if custom_mode:
        request_body['style'] = style
        request_body['title'] = title
        if not instrumental:
            request_body['prompt'] = prompt or 'Reimagine this song in the new style'
    else:
        request_body['prompt'] = (prompt or 'Cover version')[:500]

    return _submit_suno_job(
        '/api/v1/generate/upload-cover', request_body, 'cover',
        job_extra={'title': title, 'style': style},
        op='cover',
        response_msg=f"Generating cover of '{src['title'] or 'track'}' — check back in ~60s.",
    )


def _action_add_vocals(_q, body: dict):
    """Add vocals to an instrumental track. POST /api/v1/generate/add-vocals."""
    src = _resolve_song(_q, body)
    if not src['upload_url']:
        return jsonify({'action': 'error', 'response': 'Need a public song URL to add vocals — set PUBLIC_BASE_URL/DOMAIN or pass song_url.'})

    prompt = (_q('prompt') or body.get('prompt', '')).strip()
    if not prompt:
        return jsonify({'action': 'error', 'response': 'Describe the vocals/lyrics to add (prompt is required).'})
    style = (_q('style') or body.get('style', '')).strip() or src['style'] or 'Pop'
    title = (_q('title') or body.get('title', '')).strip() or (f"{src['title']} (Vocals)" if src['title'] else 'Vocal Version')
    model = (_q('model') or body.get('model', '')).strip() or 'V5_5'
    vocal_gender = (_q('vocal_gender') or body.get('vocal_gender', '')).strip().lower()

    request_body = {
        'uploadUrl': src['upload_url'],
        'prompt': prompt,
        'title': title,
        'style': style,
        'negativeTags': (_q('negative_tags') or body.get('negative_tags', '')) or 'low quality, off-key, distorted',
        'model': model,
    }
    if vocal_gender in ('m', 'f'):
        request_body['vocalGender'] = vocal_gender

    return _submit_suno_job(
        '/api/v1/generate/add-vocals', request_body, 'add_vocals',
        job_extra={'title': title, 'style': style,
                   'style_borrowed': not (_q('style') or body.get('style', '')).strip()},
        op='add_vocals',
        response_msg=f"Adding vocals to '{src['title'] or 'track'}' — check back in ~60s.",
    )


def _action_add_instrumental(_q, body: dict):
    """Generate an instrumental backing for an a-cappella/vocal track.
    POST /api/v1/generate/add-instrumental."""
    src = _resolve_song(_q, body)
    if not src['upload_url']:
        return jsonify({'action': 'error', 'response': 'Need a public song URL — set PUBLIC_BASE_URL/DOMAIN or pass song_url.'})

    tags = (_q('tags') or body.get('tags', '')).strip() or (_q('style') or body.get('style', '')).strip() or src['style'] or 'instrumental backing'
    title = (_q('title') or body.get('title', '')).strip() or (f"{src['title']} (Instrumental)" if src['title'] else 'Instrumental Version')
    model = (_q('model') or body.get('model', '')).strip() or 'V5_5'

    request_body = {
        'uploadUrl': src['upload_url'],
        'title': title,
        'tags': tags,
        'negativeTags': (_q('negative_tags') or body.get('negative_tags', '')) or 'vocals, singing, lyrics',
        'model': model,
    }

    return _submit_suno_job(
        '/api/v1/generate/add-instrumental', request_body, 'add_instrumental',
        job_extra={'title': title, 'style': tags,
                   'style_borrowed': not ((_q('tags') or body.get('tags', '')).strip() or (_q('style') or body.get('style', '')).strip())},
        op='add_instrumental',
        response_msg=f"Building instrumental for '{src['title'] or 'track'}' — check back in ~60s.",
    )


def _action_replace_section(_q, body: dict):
    """Replace a section of a song. POST /api/v1/generate/replace-section."""
    src = _resolve_song(_q, body)
    if not (src['audio_id'] and src['task_id']):
        return jsonify({'action': 'error', 'response': 'Replace section needs a song with both Suno task id and audio id (re-generate or pick a newer track).'})

    prompt = (_q('prompt') or body.get('prompt', '')).strip()
    if not prompt:
        return jsonify({'action': 'error', 'response': 'Describe the replacement content (prompt is required).'})
    title = (_q('title') or body.get('title', '')).strip() or src['title'] or 'Edited Track'
    tags = (_q('tags') or body.get('tags', '')).strip() or (_q('style') or body.get('style', '')).strip() or src['style'] or 'Same style'
    full_lyrics = (_q('full_lyrics') or body.get('full_lyrics', '')) or src['lyrics'] or prompt

    try:
        start_s = round(float(_q('start_time') or body.get('start_time', 0)), 2)
        end_s = round(float(_q('end_time') or body.get('end_time', 0)), 2)
    except (TypeError, ValueError):
        return jsonify({'action': 'error', 'response': 'start_time and end_time must be numbers (seconds).'})
    if not (end_s > start_s):
        return jsonify({'action': 'error', 'response': 'end_time must be greater than start_time.'})

    request_body = {
        'taskId': src['task_id'],
        'audioId': src['audio_id'],
        'prompt': prompt,
        'tags': tags,
        'title': title,
        'infillStartS': start_s,
        'infillEndS': end_s,
        'fullLyrics': full_lyrics,
    }

    return _submit_suno_job(
        '/api/v1/generate/replace-section', request_body, 'replace_section',
        job_extra={'title': title, 'style': tags,
                   'style_borrowed': not ((_q('tags') or body.get('tags', '')).strip() or (_q('style') or body.get('style', '')).strip())},
        op='replace_section',
        response_msg=f"Replacing {start_s}-{end_s}s of '{title}' — check back in ~60s.",
    )


def _action_generate_lyrics(_q, body: dict):
    """Generate lyrics from a prompt. POST /api/v1/lyrics.

    Lyrics come back asynchronously (callback, or GET /api/v1/lyrics/record-info).
    A process job is registered so `action=status&job_id=...` fetches and returns
    them (and saves them under generated_music/lyrics/). No audio is produced.
    """
    prompt = (_q('prompt') or body.get('prompt', '')).strip()
    if not prompt:
        return jsonify({'action': 'error', 'response': 'Need a prompt describing the lyrics you want.'})

    cleaned, sanitized = sanitize_suno_payload({'prompt': prompt}, fallback_fields=('prompt',))
    prompt = cleaned['prompt']
    if sanitized.sanitized:
        logger.info('Suno generate_lyrics: sanitized artist/song reference(s): %s', sanitized.note)

    request_body = {'prompt': prompt[:200]}
    if SUNO_CALLBACK_URL:
        request_body['callBackUrl'] = SUNO_CALLBACK_URL

    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}/api/v1/lyrics',
            headers=_suno_headers(),
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno generate_lyrics response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200 or not data.get('data', {}).get('taskId'):
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        task_id = data['data']['taskId']
        job_id = str(uuid.uuid4())
        suno_jobs[job_id] = {
            'status': 'generating',
            'title': 'Lyrics',
            'prompt': prompt[:200],
            'task_id': task_id,
            'created_at': time.time(),
            'kind': 'lyrics',
            'process_only': True,
        }
        _provider_receipt('generate_lyrics')
        _task_log('submitted', op='generate_lyrics', task_id=task_id, prompt=prompt[:300],
                  **_sanitization_log_fields(sanitized))
        return jsonify(_apply_sanitization_to_response({
            'action': 'lyrics_generating',
            'job_id': job_id,
            'task_id': task_id,
            'kind': 'lyrics',
            'response': 'Writing lyrics — poll action=status with this job_id for the text.',
            'estimated_seconds': 15,
        }, sanitized))
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_timestamped_lyrics(_q, body: dict):
    """Get timestamped (per-word) lyrics for an existing track.
    POST /api/v1/generate/get-timestamped-lyrics."""
    src = _resolve_song(_q, body)
    task_id = src['task_id'] or (_q('task_id') or body.get('task_id', '')).strip()
    audio_id = src['audio_id'] or (_q('audio_id') or body.get('audio_id', '')).strip()
    if not (task_id and audio_id):
        return jsonify({'action': 'error', 'response': 'Timestamped lyrics need both Suno task id and audio id for the track.'})

    # PAID CALL. An instrumental has nothing to time, and the generation-time fetch
    # (or the host sync) already recorded that — don't buy the same empty answer again
    # every time someone opens the track in the sing-along page.
    if suno_lyrics.known_instrumental(src['filename'], audio_id):
        return jsonify({'action': 'error', 'instrumental': True,
                        'response': 'This track is instrumental — there are no lyrics to time.'})

    _log = {'via': 'action', 'task_id': task_id, 'audio_id': audio_id,
            'filename': src['filename'] or None}
    # Serialize per clip: the second of two concurrent requests then sees the first's saved result.
    with suno_lyrics.audio_lock(audio_id):
        # REUSE BEFORE BUYING (2026-10-18, mike): this path used to call Suno unconditionally, so
        # a clip the generation leg had just paid for was charged again (both clips of two
        # generations, 0.5 credit each). Word timings never expire and are kept at the first fetch.
        have = suno_lyrics.saved_result(src['filename'], audio_id)
        if have:
            logger.info(f'Suno timestamped_lyrics: {audio_id[:8]} already owned - no paid call')
            return jsonify({'action': 'timestamped_lyrics', 'cached': True, 'data': have,
                            'response': 'Got timestamped lyrics (saved copy, no new charge).'})
        if suno_lyrics.fetch_in_flight(audio_id):
            return jsonify({'action': 'error', 'in_flight': True,
                            'response': 'Word timings for this track are being fetched right now - try again in a moment.'})
        return _paid_timestamped_lyrics(task_id, audio_id, src, _log)


def _paid_timestamped_lyrics(task_id: str, audio_id: str, src: dict, _log: dict):
    """The ONE paid explicit fetch. Caller holds suno_lyrics.audio_lock(audio_id)."""
    try:
        resp = suno_lyrics.post_timestamped_lyrics(task_id, audio_id, SUNO_API_KEY)
        logger.info(f'Suno timestamped_lyrics response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            suno_lyrics.log_call({**_log, 'result': 'failed', 'http_status': resp.status_code})
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            suno_lyrics.log_call({**_log, 'result': 'failed', 'http_status': 200,
                                  'suno_code': data.get('code'),
                                  'credits': suno_lyrics.credits_from(data),
                                  'error': f"suno code={data.get('code')} msg={data.get('msg')!r}"[:200]})
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        _d = data.get('data') or {}
        _aw = _d.get('alignedWords') or _d.get('aligned_words') or []
        suno_lyrics.log_call({**_log, 'result': 'ok' if _aw else 'instrumental',
                              'http_status': 200, 'suno_code': 200,
                              'aligned_words': len(_aw) or None,
                              'credits': suno_lyrics.credits_from(data)})
        suno_lyrics.record_paid_result(task_id=task_id, audio_id=audio_id, filename=src['filename'],
                                       aligned=_aw, via='action', extra=suno_lyrics.extra_from(_d))
        quick_cues.schedule_sections(src['filename'])
        _provider_receipt('timestamped_lyrics')
        return jsonify({
            'action': 'timestamped_lyrics',
            'data': data.get('data', {}),
            'response': 'Got timestamped lyrics.',
        })
    except http_requests.RequestException as exc:
        suno_lyrics.log_call({**_log, 'result': 'failed', 'error': f'{type(exc).__name__}: {exc}'[:200]})
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_wav_convert(_q, body: dict):
    """Convert an existing track to lossless WAV. POST /api/v1/wav/generate."""
    src = _resolve_song(_q, body)
    task_id = src['task_id'] or (_q('task_id') or body.get('task_id', '')).strip()
    audio_id = src['audio_id'] or (_q('audio_id') or body.get('audio_id', '')).strip()
    if not (task_id and audio_id):
        return jsonify({'action': 'error', 'response': 'WAV conversion needs both Suno task id and audio id for the track.'})

    request_body = {'taskId': task_id, 'audioId': audio_id}
    if SUNO_CALLBACK_URL:
        request_body['callBackUrl'] = SUNO_CALLBACK_URL
    return _submit_process_job(
        '/api/v1/wav/generate', request_body, 'wav_convert',
        op='wav_convert', est_seconds=20,
        response_msg='Converting to WAV — poll action=status with this job_id for the file.',
        job_extra={'src_filename': src['filename']},
    )


# ---------------------------------------------------------------------------
# Stem separation persistence layer
#
# Every vocal-removal call is BILLED by sunoapi.org with no server-side cache,
# so a lost result = money burned (it happened twice on 2026-07-14: an Errno 13
# on the stems dir, then a Clerk token expiring mid-poll → the browser's poll
# loop 401'd while the paid stems evaporated). Three defenses:
#   1. stem_separate is idempotent: stems already on disk → instant complete;
#      a fresh pending marker → the existing paid task is reused, never resubmitted.
#   2. A background thread polls Suno server-side and lands the stems on disk
#      even if the browser dies, times out, or loses auth.
#   3. The webhook callback also persists vocal_removal_info payloads.
# ---------------------------------------------------------------------------

_STEM_PENDING_TTL = 30 * 60        # reuse a pending task for 30 min before allowing a re-buy
_STEM_POLL_SECONDS = 10
_STEM_POLL_DEADLINE = 15 * 60
_stem_pollers = set()              # task_ids with a live background poller
_stem_pollers_lock = threading.Lock()


def _stems_dir() -> Path:
    from services.paths import CANVAS_PAGES_DIR
    return CANVAS_PAGES_DIR / '_data' / 'stems'


def _stem_name_for(src_name: str, task_id: str) -> str:
    name_stem = Path(src_name).stem if src_name else task_id[:12]
    return ''.join(ch for ch in name_stem if ch.isalnum() or ch in '-_')[:60] or task_id[:12]


def _stem_disk_urls(name_stem: str) -> dict:
    """URLs for stems already persisted to disk ({} if the vocal is missing)."""
    found = {}
    for kind_key in ('vocal', 'instrumental'):
        p = _stems_dir() / f'{name_stem}-{kind_key}.mp3'
        if p.exists() and p.stat().st_size > 0:
            found[kind_key] = f'/canvas-data/stems/{p.name}'
    return found if found.get('vocal') else {}


def _stem_pending_path(name_stem: str) -> Path:
    return _stems_dir() / f'{name_stem}.pending.json'


def _stem_read_pending(name_stem: str) -> dict:
    """Fresh pending marker for this track, or {} (stale/missing/unreadable)."""
    p = _stem_pending_path(name_stem)
    try:
        info = json.loads(Anchored(_CANVAS_ROOT, p).read_text())
        if info.get('task_id') and (time.time() - float(info.get('ts', 0))) < _STEM_PENDING_TTL:
            return info
    except (OSError, ValueError):
        pass
    return {}


def _stem_write_pending(name_stem: str, task_id: str, sep_type: str):
    try:
        Anchored(_CANVAS_ROOT, _stem_pending_path(name_stem)).write_text(json.dumps(
            {'task_id': task_id, 'ts': time.time(), 'type': sep_type}))
    except OSError as exc:
        logger.warning(f'stem pending marker write failed ({name_stem}): {exc}')


def _stem_clear_pending(name_stem: str):
    try:
        Anchored(_CANVAS_ROOT, _stem_pending_path(name_stem)).unlink(missing_ok=True)  # no-follow
    except OSError:
        pass


def _stem_name_from_marker(task_id: str) -> str:
    """Reverse-lookup a track name from pending markers (webhook has only the task id)."""
    try:
        for p in _stems_dir().glob('*.pending.json'):
            try:
                if json.loads(Anchored(_CANVAS_ROOT, p).read_text()).get('task_id') == task_id:
                    return p.name[:-len('.pending.json')]
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return ''


def _find_stem_urls(obj, found: dict):
    """Walk a Suno payload for vocal/instrumental URLs (key-name variants:
    vocal_url / vocalUrl / instrumental_url / ...)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            lk = k.lower().replace('_', '')
            if isinstance(v, str) and v.startswith('http'):
                if lk == 'vocalurl':
                    found['vocal'] = v
                elif lk == 'instrumentalurl':
                    found['instrumental'] = v
            else:
                _find_stem_urls(v, found)
    elif isinstance(obj, list):
        for item in obj:
            _find_stem_urls(item, found)


def _persist_stem_urls(urls: dict, name_stem: str, suno_only: bool = False) -> dict:
    """Download remote stem URLs into the stems dir. Returns local URLs saved."""
    stems_dir = _stems_dir()
    stems_dir.mkdir(parents=True, exist_ok=True)
    saved = {}
    for kind_key, url in urls.items():
        if not _is_safe_download_url(url) or not url.lower().startswith('https://'):
            continue
        p = stems_dir / f'{name_stem}-{kind_key}.mp3'
        if not p.exists():
            try:
                r = _safe_get(url, timeout=120, require_https=True, suno_only=suno_only)
                if r.status_code == 200 and 0 < len(r.content) <= SUNO_MAX_DOWNLOAD_BYTES:
                    Anchored(_CANVAS_ROOT, p).write_bytes(r.content)
                    logger.info(f'stems: downloaded {kind_key} → {p.name} ({len(r.content)} bytes)')
            except _HostRefused:
                raise
            except Exception as exc:
                logger.warning(f'stems: download failed ({kind_key}): {exc}')
                continue
        if p.exists() and p.stat().st_size > 0:
            saved[kind_key] = f'/canvas-data/stems/{p.name}'
    if saved.get('vocal'):
        _stem_clear_pending(name_stem)
    return saved


def _fetch_stems_once(task_id: str, name_stem: str) -> dict:
    """One record-info poll + persist attempt. No Flask objects — safe in threads.
    Returns {'status': 'complete'|'pending'|'failed', 'urls': {...}, 'error': str}."""
    disk = _stem_disk_urls(name_stem)
    if disk:
        _stem_clear_pending(name_stem)
        return {'status': 'complete', 'urls': disk, 'cached': True}

    resp = http_requests.get(
        f'{SUNO_API_BASE}/api/v1/vocal-removal/record-info',
        headers=_suno_headers(), params={'taskId': task_id}, timeout=30)
    if resp.status_code != 200:
        return {'status': 'pending', 'error': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'}
    data = resp.json().get('data') or {}

    urls = {}
    _find_stem_urls(data, urls)
    if not urls.get('vocal'):
        status = str(data.get('successFlag', '') or data.get('status', '')).upper()
        if status in ('CREATE_TASK_FAILED', 'GENERATE_AUDIO_FAILED', 'CALLBACK_EXCEPTION',
                      'SENSITIVE_WORD_ERROR', 'FAIL', 'FAILED'):
            _stem_clear_pending(name_stem)
            return {'status': 'failed', 'error': f'Stem separation failed: {status}'}
        return {'status': 'pending'}

    saved = _persist_stem_urls(urls, name_stem)
    if not saved.get('vocal'):
        return {'status': 'pending', 'error': 'stems ready upstream but the vocal download failed'}
    return {'status': 'complete', 'urls': saved}


def _spawn_stem_poller(task_id: str, name_stem: str):
    """Server-side completion: poll Suno until the paid stems land on disk, so a
    browser timeout / expired session can never lose a billed separation."""
    with _stem_pollers_lock:
        if task_id in _stem_pollers:
            return
        _stem_pollers.add(task_id)

    def _run():
        try:
            deadline = time.time() + _STEM_POLL_DEADLINE
            while time.time() < deadline:
                time.sleep(_STEM_POLL_SECONDS)
                try:
                    res = _fetch_stems_once(task_id, name_stem)
                except Exception as exc:
                    logger.warning(f'stem poller {task_id[:12]}: {exc}')
                    continue
                if res['status'] == 'complete':
                    logger.info(f'stem poller {task_id[:12]}: stems persisted ({name_stem})')
                    return
                if res['status'] == 'failed':
                    logger.warning(f'stem poller {task_id[:12]}: {res.get("error")}')
                    return
            logger.warning(f'stem poller {task_id[:12]}: gave up after {_STEM_POLL_DEADLINE}s '
                           f'(webhook callback may still deliver)')
        finally:
            with _stem_pollers_lock:
                _stem_pollers.discard(task_id)

    threading.Thread(target=_run, name=f'stem-poller-{task_id[:8]}', daemon=True).start()


def _action_stem_separate(_q, body: dict):
    """Separate vocals from music (or full stem split).
    POST /api/v1/vocal-removal/generate.
    Idempotent: cached stems return instantly; a fresh pending task is reused
    instead of resubmitting (every submit is billed)."""
    src = _resolve_song(_q, body)
    task_id = src['task_id'] or (_q('task_id') or body.get('task_id', '')).strip()
    audio_id = src['audio_id'] or (_q('audio_id') or body.get('audio_id', '')).strip()
    if not (task_id and audio_id):
        # Self-heal: the append-only suno-task-log.jsonl records ids at generation
        # time — recover from it when the metadata entry lost them.
        try:
            log_path = GENERATED_MUSIC_DIR / 'suno-task-log.jsonl'
            if log_path.exists():
                for line in Anchored(GENERATED_MUSIC_DIR, log_path).read_text().splitlines():
                    try:
                        row = json.loads(line)
                    except Exception:
                        continue
                    if src['filename'] and row.get('filename') == src['filename'] and row.get('task_id'):
                        task_id = task_id or row['task_id']
                        audio_id = audio_id or row.get('suno_id', '')
                    elif audio_id and row.get('suno_id') == audio_id and row.get('task_id'):
                        task_id = task_id or row['task_id']
        except Exception:
            pass

    if not (task_id and audio_id):
        # Legacy tracks (pre task-id capture in generated_metadata.json) can't be
        # separated — the vocal-removal API only works on a Suno taskId+audioId
        # pair, and there is no reverse lookup by audio id. Distinct code so UIs
        # can degrade gracefully instead of retrying.
        return jsonify({'action': 'error', 'code': 'stem_ids_missing',
                        'response': "This track was generated before Suno task tracking, so the API can't "
                                    "separate its vocals. Newly generated songs support voice lock automatically."})

    sep_type = (_q('type') or body.get('type', '')).strip() or 'separate_vocal'
    if sep_type not in ('separate_vocal', 'split_stem', 'split_stem_advanced'):
        sep_type = 'separate_vocal'

    name_stem = _stem_name_for(src['filename'], task_id)
    try:
        _stems_dir().mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return jsonify({'action': 'error',
                        'response': f'Stems folder is not writable on the server ({exc}). '
                                    'Fix permissions on canvas-pages/_data/stems before separating (each attempt is billed).'})

    # Already separated → free, instant.
    disk = _stem_disk_urls(name_stem)
    if disk:
        return jsonify({'action': 'complete', 'task_id': 'cached',
                        'vocal_url': disk.get('vocal'), 'instrumental_url': disk.get('instrumental'),
                        'response': 'Stems already separated (cached).'})

    # A paid separation is already in flight → reuse it, don't buy another.
    pending = _stem_read_pending(name_stem)
    if pending:
        _spawn_stem_poller(pending['task_id'], name_stem)
        return jsonify({'action': 'generating', 'task_id': pending['task_id'],
                        'kind': 'stem_separate', 'reused': True,
                        'response': 'Separation already in progress — resuming the existing task (not re-billed).'})

    # stemName is required by the API schema for ALL types (only meaningful for
    # split_stem_advanced, which isolates ONE named instrument). Default it so the
    # existing separate_vocal / split_stem behavior keeps working unchanged.
    stem_name = (_q('stem_name') or body.get('stem_name', '')).strip() or 'Lead Vocal'

    request_body = {'taskId': task_id, 'audioId': audio_id, 'type': sep_type, 'stemName': stem_name}
    if SUNO_CALLBACK_URL:
        request_body['callBackUrl'] = SUNO_CALLBACK_URL

    def _on_task_id(new_task_id):
        _stem_write_pending(name_stem, new_task_id, sep_type)
        _spawn_stem_poller(new_task_id, name_stem)

    return _submit_process_job(
        '/api/v1/vocal-removal/generate', request_body, 'stem_separate',
        op='stem_separate', est_seconds=40,
        response_msg=(f"Isolating '{stem_name}' stem — results delivered when ready."
                      if sep_type == 'split_stem_advanced' else
                      'Splitting into stems — results delivered when ready.'
                      if sep_type == 'split_stem' else
                      'Separating vocals from music — results delivered when ready.'),
        on_task_id=_on_task_id,
    )


def _action_stem_result(_q, body: dict):
    """Fetch vocal-separation results and persist the stems locally.
    GET /api/v1/vocal-removal/record-info?taskId=...

    Downloads the vocal (and instrumental) tracks into canvas-pages/_data/stems/
    (served via /canvas-data/stems/<file> — the suno-audio-editor stem bridge dir)
    so lip-sync tools like Character Stage can drive mouths off the isolated
    vocal while the full mix plays. Idempotent per taskId: re-calls return the
    already-downloaded files without re-fetching. Poll this after stem_separate.
    task_id='cached' (from an idempotent stem_separate hit) is served straight
    from disk. Params: task_id (required), filename (optional — names the stems)."""
    task_id = (_q('task_id') or body.get('task_id', '')).strip()
    if not task_id:
        return jsonify({'action': 'error', 'response': 'stem_result needs the task_id returned by stem_separate.'})
    src_name = (_q('filename') or body.get('filename', '')).strip()
    name_stem = _stem_name_for(src_name, task_id)

    try:
        _stems_dir().mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return jsonify({'action': 'error',
                        'response': f'Stems folder is not writable on the server ({exc}).'})

    if task_id == 'cached':
        disk = _stem_disk_urls(name_stem)
        if disk:
            return jsonify({'action': 'complete', 'task_id': task_id,
                            'vocal_url': disk.get('vocal'), 'instrumental_url': disk.get('instrumental'),
                            'response': 'Stems ready (cached).'})
        return jsonify({'action': 'error', 'response': 'No cached stems found for this track.'})

    try:
        res = _fetch_stems_once(task_id, name_stem)
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})

    if res['status'] == 'complete':
        urls = res['urls']
        return jsonify({'action': 'complete', 'task_id': task_id,
                        'vocal_url': urls.get('vocal'), 'instrumental_url': urls.get('instrumental'),
                        'response': 'Stems ready (cached).' if res.get('cached') else 'Stems ready.'})
    if res['status'] == 'failed':
        return jsonify({'action': 'error', 'response': res.get('error', 'Stem separation failed.')})
    return jsonify({'action': 'generating', 'task_id': task_id,
                    'response': res.get('error') or 'Stems not ready yet — poll again in a few seconds.'})


def _action_style_boost(_q, body: dict):
    """Boost/enhance a style description. POST /api/v1/style/generate.

    Synchronous-ish: returns an enhanced style string. Takes free text in
    `content`/`style`/`prompt`.
    """
    content = (_q('content') or body.get('content', '')
               or _q('style') or body.get('style', '')
               or _q('prompt') or body.get('prompt', '')).strip()
    if not content:
        return jsonify({'action': 'error', 'response': 'Need a style description to boost.'})

    cleaned, sanitized = sanitize_suno_payload({'content': content}, fallback_fields=('content',))
    content = cleaned['content']
    if sanitized.sanitized:
        logger.info('Suno style_boost: sanitized artist/song reference(s): %s', sanitized.note)

    request_body = {'content': content[:200]}
    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}/api/v1/style/generate',
            headers=_suno_headers(),
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno style_boost response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        result = data.get('data', {})
        boosted = result.get('result') or result.get('content') or result
        _provider_receipt('style_boost')
        if sanitized.sanitized:
            _task_log('sanitized', op='style_boost', style=content[:200],
                      **_sanitization_log_fields(sanitized))
        return jsonify(_apply_sanitization_to_response({
            'action': 'style_boost',
            'data': result,
            'boosted_style': boosted,
            'response': 'Style enhanced.',
        }, sanitized))
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_music_video(_q, body: dict):
    """Generate a music video for a track. POST /api/v1/mp4/generate."""
    src = _resolve_song(_q, body)
    task_id = src['task_id'] or (_q('task_id') or body.get('task_id', '')).strip()
    audio_id = src['audio_id'] or (_q('audio_id') or body.get('audio_id', '')).strip()
    if not (task_id and audio_id):
        return jsonify({'action': 'error', 'response': 'Music video needs both Suno task id and audio id for the track.'})

    request_body = {'taskId': task_id, 'audioId': audio_id}
    author = (_q('author') or body.get('author', '')).strip()
    domain_name = (_q('domain_name') or body.get('domain_name', '')).strip()
    if author:
        request_body['author'] = author[:50]
    if domain_name:
        request_body['domainName'] = domain_name[:50]
    if SUNO_CALLBACK_URL:
        request_body['callBackUrl'] = SUNO_CALLBACK_URL
    return _submit_process_job(
        '/api/v1/mp4/generate', request_body, 'music_video',
        op='music_video', est_seconds=90,
        response_msg='Rendering music video — this can take a couple minutes. '
                     'Poll action=status with this job_id for the file.',
        job_extra={'src_filename': src['filename']},
    )


def _action_song_details(_q, body: dict):
    """Get full Suno metadata for a generation task.
    GET /api/v1/generate/record-info?taskId=..."""
    src = _resolve_song(_q, body)
    task_id = src['task_id'] or (_q('task_id') or body.get('task_id', '')).strip()
    if not task_id:
        return jsonify({'action': 'error', 'response': 'Need a Suno task id (or a song that has one) for details.'})
    try:
        resp = http_requests.get(
            f'{SUNO_API_BASE}/api/v1/generate/record-info',
            headers={'Authorization': f'Bearer {SUNO_API_KEY}'},
            params={'taskId': task_id},
            timeout=15,
        )
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        return jsonify({
            'action': 'song_details',
            'data': data.get('data', {}),
            'response': 'Fetched song details.',
        })
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _submit_process_job(endpoint: str, request_body: dict, kind: str,
                        op: str = None, est_seconds: int = 30,
                        response_msg: str = None, on_task_id=None,
                        job_extra: dict = None):
    """POST a process request (WAV/stem/video) that returns a taskId but whose
    output is NOT a normal song download. Registers a lightweight job so the UI
    can show it in the queue; results are delivered via callback / song_details.
    on_task_id(task_id) fires after a successful submit (stem pending markers).
    """
    logger.info(f'Suno {kind}: POST {endpoint} body={json.dumps(request_body)[:300]}')
    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}{endpoint}',
            headers=_suno_headers(),
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno {kind} response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200 or not data.get('data', {}).get('taskId'):
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        task_id = data['data']['taskId']
        if on_task_id:
            try:
                on_task_id(task_id)
            except Exception as exc:
                logger.warning(f'{kind} on_task_id hook failed: {exc}')
        job_id = str(uuid.uuid4())
        suno_jobs[job_id] = {
            'status': 'generating',
            'title': kind.replace('_', ' ').title(),
            'task_id': task_id,
            'created_at': time.time(),
            'kind': kind,
            'process_only': True,  # status poller won't try to download as music
            **(job_extra or {}),
        }
        _provider_receipt(op or kind)
        _task_log('submitted', op=op or kind, task_id=task_id,
                  src_task_id=request_body.get('taskId', ''),
                  src_audio_id=request_body.get('audioId', ''))
        return jsonify({
            'action': 'generating',
            'job_id': job_id,
            'task_id': task_id,
            'kind': kind,
            'response': response_msg or f'{kind.replace("_", " ").title()} started.',
            'estimated_seconds': est_seconds,
        })
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


# ---------------------------------------------------------------------------
# Results of process jobs that are not songs (WAV conversion, music video, lyrics)
#
# These were submitted and paid for, but nothing ever fetched their output: the
# status poller asked /api/v1/generate/record-info (the SONG endpoint) and the
# webhook only understood song payloads, so a WAV, a video or a set of lyrics
# never reached the user. Each kind has its own record-info endpoint and its own
# callback shape (sunoapi.org docs: wav/mp4 callbacks are snake_case `task_id`
# with `audioWavUrl` / `video_url`; lyrics callbacks are camelCase `taskId` with
# `callbackType` and a `data` list of {text, title, status}).
# Files land in generated_music/<subdir>/ and are served by routes/music.py at
# /generated_music/<subdir>/<file>. Lyrics are saved as JSON (not served).
# ---------------------------------------------------------------------------

_PROCESS_RESULTS = {
    'wav_convert': {'record': '/api/v1/wav/record-info', 'flag': 'successFlag',
                    'url_keys': ('audioWavUrl', 'audio_wav_url'),
                    'subdir': 'wav', 'ext': '.wav', 'noun': 'WAV file'},
    'music_video': {'record': '/api/v1/mp4/record-info', 'flag': 'successFlag',
                    'url_keys': ('videoUrl', 'video_url'),
                    'subdir': 'video', 'ext': '.mp4', 'noun': 'music video'},
    'lyrics':      {'record': '/api/v1/lyrics/record-info', 'flag': 'status',
                    'subdir': 'lyrics', 'ext': '.json', 'noun': 'lyrics'},
}
_PROCESS_PENDING_FLAGS = ('', 'PENDING', 'TEXT_SUCCESS', 'FIRST_SUCCESS')


def _process_dir(kind: str) -> Path:
    return GENERATED_MUSIC_DIR / _PROCESS_RESULTS[kind]['subdir']


def _process_tid(task_id: str) -> str:
    return ''.join(ch for ch in (task_id or '') if ch.isalnum())[:16] or 'task'


def _existing_process_file(kind: str, task_id: str):
    """A result already saved for this task (the callback and the poller can both land it)."""
    spec = _PROCESS_RESULTS[kind]
    d = _process_dir(kind)
    # also the numbered form (-2, -3, ...) a result gets when its name was taken
    wanted = re.compile(rf'-{_process_tid(task_id)}(-[0-9]+)?{re.escape(spec["ext"])}$')
    if d.is_dir():
        for f in sorted(d.iterdir()):
            if f.is_file() and wanted.search(f.name):
                return f
    return None


def _download_capped(url: str, save_path: Path, require_https: bool = False,
                     suno_only: bool = False) -> Path | None:
    """Download url to save_path with the same SSRF check and size cap as song downloads.

    Returns the path really used (never writes over a file), or None."""
    if url and suno_only:
        _require_suno_file_url(url)
    if not url or not _is_safe_download_url(url):
        return None
    if require_https and not url.lower().startswith('https://'):
        logger.warning('Unsigned Suno callback: rejecting non-https result URL')
        return None
    try:
        r = _safe_get(url, timeout=120, stream=True, require_https=require_https, suno_only=suno_only)
        if r.status_code != 200:
            logger.warning(f'Suno result download failed: HTTP {r.status_code}')
            return None
        if int(r.headers.get('Content-Length', 0) or 0) > SUNO_MAX_DOWNLOAD_BYTES:
            logger.warning('Suno result download rejected: over size limit')
            return None
        chunks, total = [], 0
        for chunk in r.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > SUNO_MAX_DOWNLOAD_BYTES:
                logger.warning('Suno result download aborted: over size limit')
                return None
            chunks.append(chunk)
        if save_path.exists():   # the other leg saved this same result
            return save_path
        data = b''.join(chunks)
        used = _songs().add_file(GENERATED_MUSIC_DIR, save_path.relative_to(GENERATED_MUSIC_DIR).as_posix(),
                                 lambda out: out.write(data), paid=True,
                                 expected=_expected_size(r, data))
        return save_path.with_name(used)
    except _HostRefused:
        raise
    except (http_requests.RequestException, OSError, ValueError) as exc:
        logger.warning(f'Suno result download error: {exc}')
        return None


def _save_process_result(kind: str, task_id: str, payload, src_filename: str = '',
                         require_https: bool = False, suno_only: bool = False):
    """Persist a finished process result. Returns the public URL (media) or the
    lyrics list (lyrics), or None when nothing could be saved."""
    spec = _PROCESS_RESULTS[kind]
    existing = _existing_process_file(kind, task_id)
    if kind == 'lyrics':
        items = [{'title': (i.get('title') or '').strip(), 'text': i.get('text') or ''}
                 for i in (payload or []) if isinstance(i, dict) and i.get('text')
                 and str(i.get('status', 'complete')).lower() != 'failed']
        if not items:
            return None
        if not existing:
            try:
                d = _process_dir(kind)
                d.mkdir(parents=True, exist_ok=True)
                (Anchored(GENERATED_MUSIC_DIR, d / f'lyrics-{_process_tid(task_id)}.json')).write_text(
                    json.dumps({'task_id': task_id, 'lyrics': items}, indent=2))
            except OSError as exc:
                logger.warning(f'Could not save lyrics for {task_id}: {exc}')
        return items
    if not existing:
        base = _slugify_title(Path(src_filename).stem) if src_filename else kind.replace('_', '-')
        save_path = _process_dir(kind) / f'{base}-{_process_tid(task_id)}{spec["ext"]}'
        existing = _download_capped(payload, save_path, require_https=require_https, suno_only=suno_only)
        if not existing:
            return None
        logger.info(f'Suno {kind} saved: {existing.name}')
    return f'/generated_music/{spec["subdir"]}/{existing.name}'


def _finish_process_job(job: dict, kind: str, task_id: str, result) -> None:
    job['status'] = 'complete'
    if kind == 'lyrics':
        job['lyrics'] = result
    else:
        job['url'] = result
    _task_log('result', op=kind, task_id=task_id,
              url=result if isinstance(result, str) else '',
              lyrics=len(result) if isinstance(result, list) else None)


def _process_complete_response(job_id: str, job: dict) -> dict:
    kind = job.get('kind')
    noun = _PROCESS_RESULTS[kind]['noun']
    out = {'action': 'complete', 'status': 'complete', 'job_id': job_id, 'kind': kind,
           'task_id': job.get('task_id', '')}
    if kind == 'lyrics':
        out['lyrics'] = job.get('lyrics', [])
        out['response'] = f"Lyrics ready ({len(out['lyrics'])} version(s))."
    else:
        out['url'] = job.get('url', '')
        out['download_url'] = out['url'] + '?download=1' if out['url'] else ''
        out['response'] = f"Your {noun} is ready: {out['url']}"
    return out


def _process_status(job_id: str, job: dict):
    """Poll a WAV / video / lyrics task and save its result when it is ready."""
    kind = job.get('kind')
    spec = _PROCESS_RESULTS[kind]
    if job.get('status') == 'complete':
        return jsonify(_process_complete_response(job_id, job))
    if job.get('status') == 'failed':
        return jsonify({'action': 'failed', 'status': 'failed', 'job_id': job_id, 'kind': kind,
                        'reason': job.get('error', ''),
                        'response': f"Suno couldn't make the {spec['noun']}: {job.get('error', '')}"})

    elapsed = int(time.time() - job.get('created_at', time.time()))
    still = {'action': 'status', 'status': 'generating', 'job_id': job_id, 'kind': kind,
             'elapsed_seconds': elapsed, 'response': f"Still working on the {spec['noun']}..."}
    task_id = job.get('task_id')
    if not task_id:
        return jsonify(still)
    try:
        check = http_requests.get(f"{SUNO_API_BASE}{spec['record']}",
                                  headers={'Authorization': f'Bearer {SUNO_API_KEY}'},
                                  params={'taskId': task_id}, timeout=15)
        if check.status_code != 200:
            return jsonify(still)
        cdata = check.json()
        if cdata.get('code') != 200:
            return jsonify(still)
        data = cdata.get('data') or {}
        flag = str(data.get(spec['flag']) or '').upper()
        response = data.get('response') or {}
        if kind == 'lyrics':
            payload = response.get('data') or []
        else:
            payload = next((response.get(k) for k in spec['url_keys'] if response.get(k)), '')
        if flag == 'CALLBACK_EXCEPTION':   # our webhook answer, not the result
            flag = 'SUCCESS' if payload else 'PENDING'
        if flag == 'SUCCESS':
            result = _save_process_result(kind, task_id, payload, job.get('src_filename', ''))
            if result is None:
                still['response'] = (f"The {spec['noun']} is ready at Suno but could not be "
                                     'saved yet; poll again.')
                return jsonify(still)
            _finish_process_job(job, kind, task_id, result)
            return jsonify(_process_complete_response(job_id, job))
        if flag in _PROCESS_PENDING_FLAGS:
            return jsonify(still)
        reason = data.get('errorMessage') or flag
        job['status'] = 'failed'
        job['error'] = reason
        _task_log('failed', op=kind, task_id=task_id, reason=reason)
        return jsonify({'action': 'failed', 'status': 'failed', 'job_id': job_id, 'kind': kind,
                        'reason': reason,
                        'response': f"Suno couldn't make the {spec['noun']}: {reason}"})
    except (http_requests.RequestException, ValueError) as exc:
        logger.warning(f'Suno {kind} status poll error: {exc}')
        return jsonify(still)


def _process_callback(data: dict, require_https: bool) -> bool:
    """Handle a webhook for a WAV / video / lyrics task. True when it was one."""
    d = data.get('data') if isinstance(data.get('data'), dict) else {}
    task_id = _callback_task_id(data)   # the id that was checked, never the other spelling
    items = d.get('data')
    if 'audioWavUrl' in d or 'audio_wav_url' in d:
        kind, payload = 'wav_convert', d.get('audioWavUrl') or d.get('audio_wav_url')
    elif 'video_url' in d or 'videoUrl' in d:
        kind, payload = 'music_video', d.get('video_url') or d.get('videoUrl')
    elif (isinstance(items, list) and items
          and all(isinstance(i, dict) and 'text' in i
                  and not (i.get('audioUrl') or i.get('audio_url')) for i in items)):
        kind, payload = 'lyrics', items
    else:
        return False
    job = next((j for j in suno_jobs.values() if j.get('task_id') == task_id), None)
    if data.get('code') != 200 or not payload:
        if job and job.get('status') != 'complete':
            job['status'] = 'failed'
            job['error'] = data.get('msg') or 'Suno reported an error'
        _task_log('failed', op=kind, task_id=task_id, reason=data.get('msg', ''), leg='callback')
        return True
    result = _save_process_result(kind, task_id, payload,
                                  (job or {}).get('src_filename', ''), require_https=require_https,
                                  suno_only=True)
    if result is not None and job:
        _finish_process_job(job, kind, task_id, result)
    elif result is not None:
        _task_log('result', op=kind, task_id=task_id, leg='callback',
                  url=result if isinstance(result, str) else '')
    return True


# ---------------------------------------------------------------------------
# Custom voice cloning + persona + file hosting (2026-07-14)
#
# Suno Voice API (same SUNO_API_BASE + bearer auth) mints a reusable `voiceId`
# from a short source recording, then a user-sung verification of a phrase:
#   file_upload → voice_validate → voice_validate_info → (record phrase) →
#   file_upload → voice_generate → voice_info → voice_check.
# The resulting voiceId is used in _action_generate as personaId +
# personaModel='voice_persona'. `generate_persona` is the separate STYLE-persona
# path (personaModel='style_persona'). All of these are direct calls that return
# the parsed Suno JSON (they carry taskId/phrase/voiceId/isAvailable payloads the
# caller needs), matching the _action_style_boost / _action_song_details shape.
# ---------------------------------------------------------------------------


def _action_generate_persona(_q, body: dict):
    """Create a STYLE persona from a generated track's vocal segment.
    POST /api/v1/generate/generate-persona — SYNC (no callBackUrl); the response
    carries the new personaId. Returns the parsed Suno JSON."""
    src = _resolve_song(_q, body)
    task_id = src['task_id'] or (_q('task_id') or body.get('task_id', '')).strip()
    audio_id = src['audio_id'] or (_q('audio_id') or body.get('audio_id', '')).strip()
    if not (task_id and audio_id):
        return jsonify({'action': 'error', 'response': 'Persona creation needs both Suno task id and audio id for the source track.'})

    name = (_q('name') or body.get('name', '')).strip()
    description = (_q('description') or body.get('description', '')).strip()
    if not name or not description:
        return jsonify({'action': 'error', 'response': 'Persona needs both a name and a description.'})

    style = (_q('style') or body.get('style', '')).strip()
    cleaned, sanitized = sanitize_suno_payload(
        {'name': name, 'description': description, 'style': style},
        fallback_fields=('name', 'description', 'style'),
        fallback_values={'name': 'Original Persona'},
    )
    name = cleaned['name']
    description = cleaned['description']
    style = cleaned['style']
    if sanitized.sanitized:
        logger.info('Suno generate_persona: sanitized artist/song reference(s): %s', sanitized.note)

    vocal_start_raw = _q('vocalStart') or body.get('vocalStart') or _q('vocal_start') or body.get('vocal_start')
    vocal_end_raw = _q('vocalEnd') or body.get('vocalEnd') or _q('vocal_end') or body.get('vocal_end')
    try:
        vocal_start = float(vocal_start_raw) if vocal_start_raw not in (None, '') else 0.0
    except (TypeError, ValueError):
        vocal_start = 0.0
    try:
        vocal_end = float(vocal_end_raw) if vocal_end_raw not in (None, '') else 30.0
    except (TypeError, ValueError):
        vocal_end = 30.0

    request_body = {
        'taskId': task_id,
        'audioId': audio_id,
        'name': name,
        'description': description,
        'vocalStart': vocal_start,
        'vocalEnd': vocal_end,
    }
    if style:
        request_body['style'] = style

    logger.info(f'Suno generate_persona: name={name!r} audio_id={audio_id} '
                f'seg={vocal_start}-{vocal_end}')
    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}/api/v1/generate/generate-persona',
            headers=_suno_headers(),
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno generate_persona response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        _provider_receipt('generate_persona')
        if sanitized.sanitized:
            _task_log('sanitized', op='generate_persona', task_id=task_id, title=name, style=style,
                      **_sanitization_log_fields(sanitized))
        return jsonify(_apply_sanitization_to_response({
            'action': 'ok',
            'data': data.get('data', {}),
            'response': 'Persona created.',
        }, sanitized))
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_voice_validate(_q, body: dict):
    """Voice cloning step 1: validate a source recording + get the phrase to sing.
    POST /api/v1/voice/validate — async (returns taskId + a validation phrase).
    Returns the parsed Suno JSON."""
    voice_url = (_q('voiceUrl') or body.get('voiceUrl') or _q('voice_url') or body.get('voice_url', '')).strip()
    if not voice_url:
        return jsonify({'action': 'error', 'response': 'Need a hosted voiceUrl to validate (use action=file_upload first).'})

    start_raw = _q('vocalStartS') or body.get('vocalStartS') or _q('vocal_start_s') or body.get('vocal_start_s', '')
    end_raw = _q('vocalEndS') or body.get('vocalEndS') or _q('vocal_end_s') or body.get('vocal_end_s', '')
    try:
        start_s = int(start_raw)
        end_s = int(end_raw)
    except (TypeError, ValueError):
        return jsonify({'action': 'error', 'response': 'vocalStartS and vocalEndS must be integers (seconds).'})
    if not (end_s > start_s):
        return jsonify({'action': 'error', 'response': 'vocalEndS must be greater than vocalStartS.'})

    request_body = {'voiceUrl': voice_url, 'vocalStartS': start_s, 'vocalEndS': end_s}
    language = (_q('language') or body.get('language', '')).strip()
    if language:
        request_body['language'] = language
    if SUNO_CALLBACK_URL:
        request_body['callBackUrl'] = SUNO_CALLBACK_URL

    logger.info(f'Suno voice_validate: seg={start_s}-{end_s} url={voice_url[:80]}')
    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}/api/v1/voice/validate',
            headers=_suno_headers(),
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno voice_validate response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        _provider_receipt('voice_validate')
        return jsonify({
            'action': 'voice_validate',
            'data': data.get('data', {}),
            'response': 'Voice validation started — poll action=voice_validate_info for the phrase.',
        })
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_voice_validate_info(_q, body: dict):
    """Voice cloning step 2: fetch the validation phrase + status.
    GET /api/v1/voice/validate-info?taskId=... — returns the parsed Suno JSON."""
    task_id = (_q('task_id') or body.get('task_id', '')).strip()
    if not task_id:
        return jsonify({'action': 'error', 'response': 'Need a Suno task id from action=voice_validate.'})
    try:
        resp = http_requests.get(
            f'{SUNO_API_BASE}/api/v1/voice/validate-info',
            headers={'Authorization': f'Bearer {SUNO_API_KEY}'},
            params={'taskId': task_id},
            timeout=15,
        )
        logger.info(f'Suno voice_validate_info response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        return jsonify({
            'action': 'voice_validate_info',
            'data': data.get('data', {}),
            'response': 'Fetched voice validation info.',
        })
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_voice_generate(_q, body: dict):
    """Voice cloning step 5: mint the cloned voiceId from a verified recording.
    POST /api/v1/voice/generate — async (returns taskId → voiceId). Returns the
    parsed Suno JSON."""
    task_id = (_q('task_id') or body.get('task_id', '')).strip()
    verify_url = (_q('verifyUrl') or body.get('verifyUrl') or _q('verify_url') or body.get('verify_url', '')).strip()
    if not task_id:
        return jsonify({'action': 'error', 'response': 'Need the Suno task id from action=voice_validate.'})
    if not verify_url:
        return jsonify({'action': 'error', 'response': 'Need a hosted verifyUrl (the recording of the phrase).'})

    request_body = {'taskId': task_id, 'verifyUrl': verify_url}
    voice_name = (_q('voiceName') or body.get('voiceName') or _q('voice_name') or body.get('voice_name', '')).strip()
    description = (_q('description') or body.get('description', '')).strip()
    style = (_q('style') or body.get('style', '')).strip()
    cleaned, sanitized = sanitize_suno_payload(
        {'voiceName': voice_name, 'description': description, 'style': style},
        fallback_fields=('description', 'style'),
    )
    voice_name = cleaned['voiceName']
    description = cleaned['description']
    style = cleaned['style']
    if sanitized.sanitized:
        logger.info('Suno voice_generate: sanitized artist/song reference(s): %s', sanitized.note)
    if voice_name:
        request_body['voiceName'] = voice_name
    if description:
        request_body['description'] = description
    if style:
        request_body['style'] = style
    skill = (_q('singerSkillLevel') or body.get('singerSkillLevel')
             or _q('singer_skill_level') or body.get('singer_skill_level', '')).strip() or 'beginner'
    request_body['singerSkillLevel'] = skill
    if SUNO_CALLBACK_URL:
        request_body['callBackUrl'] = SUNO_CALLBACK_URL

    logger.info(f'Suno voice_generate: task_id={task_id} skill={skill} name={voice_name!r}')
    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}/api/v1/voice/generate',
            headers=_suno_headers(),
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno voice_generate response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        _provider_receipt('voice_generate')
        if sanitized.sanitized:
            _task_log('sanitized', op='voice_generate', task_id=task_id, title=voice_name, style=style,
                      **_sanitization_log_fields(sanitized))
        return jsonify(_apply_sanitization_to_response({
            'action': 'voice_generate',
            'data': data.get('data', {}),
            'response': 'Voice generation started — poll action=voice_info for the voiceId.',
        }, sanitized))
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_voice_info(_q, body: dict):
    """Voice cloning step 6: fetch the minted voiceId + status.
    GET /api/v1/voice/record-info?taskId=... — returns the parsed Suno JSON."""
    task_id = (_q('task_id') or body.get('task_id', '')).strip()
    if not task_id:
        return jsonify({'action': 'error', 'response': 'Need a Suno task id from action=voice_generate.'})
    try:
        resp = http_requests.get(
            f'{SUNO_API_BASE}/api/v1/voice/record-info',
            headers={'Authorization': f'Bearer {SUNO_API_KEY}'},
            params={'taskId': task_id},
            timeout=15,
        )
        logger.info(f'Suno voice_info response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        return jsonify({
            'action': 'voice_info',
            'data': data.get('data', {}),
            'response': 'Fetched voice record info.',
        })
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_voice_check(_q, body: dict):
    """Check whether a cloned voice is available for use.
    POST /api/v1/voice/check-voice — this endpoint is inconsistent: the body uses
    snake_case `task_id` (NOT taskId). Returns the parsed Suno JSON (data.isAvailable)."""
    task_id = (_q('task_id') or body.get('task_id', '')).strip()
    if not task_id:
        return jsonify({'action': 'error', 'response': 'Need a Suno task id (or voice task id) to check.'})
    # NOTE: snake_case `task_id` is intentional — this endpoint does not accept taskId.
    request_body = {'task_id': task_id}
    try:
        resp = http_requests.post(
            f'{SUNO_API_BASE}/api/v1/voice/check-voice',
            headers=_suno_headers(),
            json=request_body,
            timeout=15,
        )
        logger.info(f'Suno voice_check response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        return jsonify({
            'action': 'voice_check',
            'data': data.get('data', {}),
            'response': 'Checked voice availability.',
        })
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


def _action_file_upload(_q, body: dict):
    """Host a remote file on the Suno File Upload API (DIFFERENT host) so other
    endpoints can fetch it. POST {SUNO_FILE_UPLOAD_BASE}/api/file-url-upload —
    returns the hosted URL (used as uploadUrl/voiceUrl/verifyUrl). Same bearer auth."""
    file_url = (_q('fileUrl') or body.get('fileUrl') or _q('file_url') or body.get('file_url', '')).strip()
    if not file_url:
        return jsonify({'action': 'error', 'response': 'Need a fileUrl to host.'})
    upload_path = (_q('uploadPath') or body.get('uploadPath')
                   or _q('upload_path') or body.get('upload_path', '')).strip() or 'uploads'
    file_name = (_q('fileName') or body.get('fileName') or _q('file_name') or body.get('file_name', '')).strip()

    request_body = {'fileUrl': file_url, 'uploadPath': upload_path}
    if file_name:
        request_body['fileName'] = file_name

    logger.info(f'Suno file_upload: path={upload_path} url={file_url[:80]}')
    try:
        resp = http_requests.post(
            f'{SUNO_FILE_UPLOAD_BASE}/api/file-url-upload',
            headers=_suno_headers(),
            json=request_body,
            timeout=30,
        )
        logger.info(f'Suno file_upload response: {resp.status_code} {resp.text[:300]}')
        if resp.status_code != 200:
            return jsonify({'action': 'error', 'response': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'})
        data = resp.json()
        if data.get('code') != 200:
            return jsonify({'action': 'error', 'response': f"Suno API error: {data.get('msg', 'Unknown error')}"})
        _provider_receipt('file_upload')
        return jsonify({
            'action': 'file_upload',
            'data': data.get('data', {}),
            'response': 'File hosted.',
        })
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})


# ---------------------------------------------------------------------------
# Webhook callback (sunoapi.org POSTs here when song is done)
# ---------------------------------------------------------------------------
#
# ONLY TASKS THIS TENANT SUBMITTED (2026-11-27). /api/suno/callback is public (Suno posts from
# outside, with no Clerk session) and SUNO_WEBHOOK_SECRET is unset on every container, so any
# caller could post a "complete" payload: the server downloaded the caller's https URL (<= 50 MB)
# into generated_music/ and wrote its title/lyrics into the metadata the agent and the UI read,
# as often as asked. A callback now acts only for a taskId this tenant submitted: one held in
# this worker's suno_jobs, a stem job's pending marker, or a 'submitted' row in the durable
# suno-task-log.jsonl (every callback-carrying submission writes one, and the old image wrote it
# too, so a job submitted before the roll still completes; measured 2026-11-27: 119 of 119
# distinct callback taskIds since 2026-10-01, across all tenants, had that row). Anything else
# is answered 200 `ignored` with no side effect (a 4xx would only invite provider retries). A
# song task that already has its track saved is not saved again (replay -> no duplicate file,
# no second "song ready" notice). Suno's taskIds are random 32-hex ids, readable only through the
# login-gated /api/suno status/list reads. Follow-up, not done: a per-tenant random token in
# callBackUrl, stored server-side at submit time.

_TASK_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


def _callback_task_id(data) -> str:
    d = data.get('data') if isinstance(data, dict) and isinstance(data.get('data'), dict) else {}
    tid = d.get('taskId') or d.get('task_id') or ''
    return tid if isinstance(tid, str) and _TASK_ID_RE.match(tid) else ''


def _task_was_submitted(task_id: str) -> bool:
    """True when THIS tenant submitted task_id (memory, stem marker, or the durable task log)."""
    if not task_id:
        return False
    if any(isinstance(j, dict) and j.get('task_id') == task_id for j in list(suno_jobs.values())):
        return True
    if _stem_name_from_marker(task_id):
        return True
    try:
        with Anchored(GENERATED_MUSIC_DIR, GENERATED_MUSIC_DIR / 'suno-task-log.jsonl').open() as f:
            for line in f:
                if task_id not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(row, dict) and row.get('event') == 'submitted'
                        and row.get('task_id') == task_id):
                    return True
    except OSError:
        pass
    return False


def _song_saved_for_task(task_id: str) -> str:
    """Filename of a track already saved for this song task (either leg), else ''."""
    for fn, md in _load_generated_metadata().items():
        if isinstance(md, dict) and md.get('task_id') == task_id and (GENERATED_MUSIC_DIR / fn).exists():
            return fn
    return ''


@suno_bp.route('/api/suno/callback', methods=['POST'])
def suno_callback():
    """Webhook from sunoapi.org — downloads song and queues frontend notification."""
    try:
        # Verify HMAC signature when a webhook secret is configured.
        # NOTE: SUNO_WEBHOOK_SECRET is NOT provisioned in the fleet .env template
        # yet (verified 2026-07-11), so we cannot fail-closed without breaking
        # every tenant's song delivery. Until the secret is provisioned
        # fleet-wide, an unsigned callback is accepted but constrained: the
        # download is SSRF-checked, restricted to https, and hard-capped at
        # SUNO_MAX_DOWNLOAD_BYTES (50 MB). TODO: add SUNO_WEBHOOK_SECRET to
        # templates/.env then flip this to a 503 fail-closed.
        _require_https = not SUNO_WEBHOOK_SECRET
        if SUNO_WEBHOOK_SECRET:
            sig_header = request.headers.get('X-Suno-Signature', '')
            payload = request.get_data()
            expected = hmac.new(SUNO_WEBHOOK_SECRET.encode(), payload, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig_header, expected):
                logger.warning('Suno callback rejected: invalid signature')
                return jsonify({'status': 'forbidden'}), 403
        else:
            logger.warning(
                'Suno callback accepted UNSIGNED — SUNO_WEBHOOK_SECRET not configured. '
                'Download restricted to https + %d byte cap. Provision the secret '
                'fleet-wide to fail closed.', SUNO_MAX_DOWNLOAD_BYTES
            )

        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            data = {}
        cb_task_id = _callback_task_id(data)
        if not _task_was_submitted(cb_task_id):
            logger.warning('Suno callback IGNORED: taskId %s was not submitted by this tenant',
                           (cb_task_id[:8] + '...') if cb_task_id else '(none)')
            return jsonify({'status': 'ignored', 'reason': 'unknown_task'})
        logger.info(f'Suno callback: {json.dumps(data, indent=2)[:500]}')

        # Vocal-removal completion (different shape: data.vocal_removal_info,
        # snake_case task_id). Persist the paid stems server-side — the browser
        # may have timed out or lost its session while waiting.
        vri = (data.get('data') or {}).get('vocal_removal_info')
        if data.get('code') == 200 and vri:
            cb_task = cb_task_id   # the id that was checked, never the other spelling
            name_stem = _stem_name_from_marker(cb_task) or _stem_name_for('', cb_task or 'stems')
            urls = {}
            _find_stem_urls(vri, urls)
            for url in urls.values():
                _require_suno_file_url(url)
            try:
                saved = _persist_stem_urls(urls, name_stem, suno_only=True)
                logger.info(f'Suno callback: persisted vocal-removal stems for {name_stem}: {list(saved)}')
            except _HostRefused:
                raise
            except Exception as exc:
                logger.warning(f'Suno callback: stem persist failed ({name_stem}): {exc}')
            return jsonify({'status': 'ok'})

        # WAV conversion / music video / lyrics results (not songs).
        if _process_callback(data, _require_https):
            return jsonify({'status': 'ok'})

        cb_data = data.get('data') if isinstance(data.get('data'), dict) else {}
        callback_type = cb_data.get('callbackType', '')
        # Suno reports a failed song with its own code (not 200) and callbackType "error".
        if data.get('code') == 200 or callback_type == 'error':
            # BOTH CASINGS (2026-08-24). Suno's webhook delivers this field as snake_case
            # `task_id` on some callback types and camelCase `taskId` on others. This line read
            # ONLY camelCase, so every snake_case callback wrote its song to metadata with an
            # EMPTY task_id — measured by a host agent: 62 callback rows, ZERO task_ids,
            # while the poller leg was 36/36 clean.
            #
            # Why that is expensive rather than untidy: a Suno taskId+audioId pair is the key to
            # timestamped lyrics, stems, extends, covers and video. Without it the track is a
            # dead audio file. Suno keeps log data only ~2 MONTHS, so a dropped id has an expiry:
            # of 101 test-dev tracks missing the pair, 78 are already past recovery and 13 expire
            # 2026-09-20.
            #
            # The codebase already knew: `cb_task` twelve lines above does the both-casings read
            # correctly for the vocal-removal path. This is the same payload; the difference was
            # that the variable used downstream only checked one spelling.
            task_id = ((data.get('data') or {}).get('taskId')
                       or (data.get('data') or {}).get('task_id', ''))

            # Failure callback — surface to user + agent
            if callback_type == 'error':
                reason = cb_data.get('errorMessage') or data.get('msg') or 'Suno reported an error'
                _job_id, _job = next(((jid, j) for jid, j in list(suno_jobs.items())
                                      if j.get('task_id') == task_id), (None, None))
                if _job is not None:
                    _fail_job(_job_id, _job, task_id, reason)   # once, even after the poller
                elif not any(f.get('task_id') == task_id for f in failed_songs_queue):
                    _queue_failure(task_id, {}, task_id, reason)
                    _task_log('failed', task_id=task_id, reason=str(reason)[:300], leg='callback')
                    _notify_job('failed', task_id, {})
                logger.warning(f'Suno callback reported error for task {task_id}: {reason}')
                return jsonify({'status': 'ok'})

            # sunoapi.org sends: "text" (lyrics ready), "first"/"second" (audio ready), "complete"
            # Only process 'complete' to avoid duplicates (first/second are partial deliveries
            # of the same songs that appear again in complete).
            if callback_type == 'complete' or (
                callback_type not in ('text', 'first', 'second') and data.get('data', {}).get('data')
            ):
                songs = data.get('data', {}).get('data', [])
                # Replay of a finished song task (the poller or an earlier callback already
                # saved its track): nothing to do. Saving again would mint a second file and a
                # second "song ready" notice for the same generation.
                _already = _song_saved_for_task(task_id) if task_id else ''
                if _already:
                    logger.info('Suno callback: task %s... already saved as %s; not saved again',
                                task_id[:8], _already)
                    return jsonify({'status': 'ok', 'duplicate': True})
                # Durable ledger: record EVERY clip id (incl. the second one
                # we don't download) so task_id ↔ suno_id never gets lost.
                for _clip in songs:
                    _task_log('clip', task_id=task_id, suno_id=_clip.get('id', ''),
                              title=_clip.get('title', ''),
                              duration=_clip.get('duration', 0), leg='callback')
                # Suno returns 2 clips per generation — only take the first one
                # (user asked for 1 song, not 2 variations)
                songs = songs[:1] if songs else []
                for song in songs:
                    audio_url = song.get('audioUrl') or song.get('audio_url')
                    if not audio_url:
                        continue  # "text" callback — lyrics only, no audio yet
                    song_id = song.get('id', task_id)
                    _raw_cb_title = song.get('title', '')
                    if _raw_cb_title and not _is_uuid(_raw_cb_title):
                        song_title = _raw_cb_title
                    else:
                        song_title = 'Generated Track'
                    duration = song.get('duration', 0)
                    slug = _slugify_title(song_title)
                    # Cross-worker dedupe (mirror of _action_status): if the
                    # status poller already saved this suno_id, reuse its file
                    # instead of minting a -2 duplicate of the same clip.
                    filename = ''
                    if song_id:
                        filename = next(
                            (fn for fn, md in _load_generated_metadata().items()
                             if isinstance(md, dict) and md.get('suno_id') == song_id
                             and (GENERATED_MUSIC_DIR / fn).exists()), '')
                    if not filename:
                        # nor may a replayed callback
                        if _songs().was_deleted(song_id):
                            logger.info('Suno callback: that song was deleted; not saved again')
                            continue

                    if audio_url and not (filename and (GENERATED_MUSIC_DIR / filename).exists()):
                        _require_suno_file_url(audio_url)
                        if not _is_safe_download_url(audio_url):
                            continue
                        try:
                            audio_resp = _safe_get(audio_url, timeout=60, stream=True,
                                                   require_https=True, suno_only=True)
                            if audio_resp.status_code == 200:
                                content_length = int(audio_resp.headers.get('Content-Length', 0))
                                if content_length > SUNO_MAX_DOWNLOAD_BYTES:
                                    logger.warning(f'Callback download rejected: size {content_length} exceeds limit')
                                    continue
                                chunks = []
                                total = 0
                                for chunk in audio_resp.iter_content(chunk_size=65536):
                                    total += len(chunk)
                                    if total > SUNO_MAX_DOWNLOAD_BYTES:
                                        logger.warning(f'Callback download aborted: exceeded {SUNO_MAX_DOWNLOAD_BYTES} bytes')
                                        break
                                    chunks.append(chunk)
                                else:
                                    filename = _songs().publish(b''.join(chunks), slug, song_id, task_id,
                                                                GENERATED_METADATA_FILE,
                                                                    expected=_expected_size(audio_resp, b''.join(chunks)))
                                    if not filename:
                                        continue  # deleted while it was downloading
                                    logger.info(f'Callback downloaded: {song_title} → {filename}')

                                if not filename:
                                    continue  # over the size cap: nothing was saved

                                # Find matching job
                                prompt = ''
                                style = ''
                                style_borrowed = False
                                job_id = None
                                kind = 'song'
                                extra = {}
                                job_instrumental = False
                                matched = None
                                for jid, job in list(suno_jobs.items()):
                                    if job.get('task_id') == task_id:
                                        job['status'] = 'complete'
                                        job['song_id'] = song_id
                                        job['url'] = f'/generated_music/{filename}'
                                        prompt = job.get('prompt', '')
                                        style = job.get('style', '')
                                        style_borrowed = job.get('style_borrowed', False)
                                        job_id = jid
                                        matched = job
                                        kind = job.get('kind', 'song')
                                        job_instrumental = bool(job.get('instrumental', False))
                                        if kind == 'jingle':
                                            extra = {
                                                'brand': job.get('brand', ''),
                                                'style_key': job.get('style_key', ''),
                                                'vocal_gender': job.get('vocal_gender', ''),
                                                'instrumental': job.get('instrumental', False),
                                            }
                                        break

                                # Capture lyrics from Suno response (description-mode jingles
                                # have Suno-written lyrics; custom-mode songs have provided lyrics)
                                song_lyrics = song.get('prompt', '') or song.get('lyrics', '')
                                if song_lyrics:
                                    extra['lyrics'] = song_lyrics

                                _add_song_to_metadata(filename, song_title, prompt, style,
                                                      duration, song_id, kind=kind, extra=extra,
                                                      task_id=task_id, suno_tags=song.get('tags', ''),
                                                      style_borrowed=style_borrowed)
                                # The job may live in another worker's memory; then the
                                # "[Instrumental]" lyrics are the instrumental signal.
                                _schedule_lyrics_fetch(task_id, song.get('id', ''), filename,
                                                       lyrics=song_lyrics,
                                                       instrumental=job_instrumental, kind=kind,
                                                       paid=not (matched or {}).get('words_unknown'))

                                _queue_ready(matched, {
                                    'song_id': song_id,
                                    'filename': filename,
                                    'title': song_title,
                                    'job_id': job_id or task_id,
                                    'kind': kind,
                                    'url': f'/generated_music/{filename}',
                                    'completed_at': datetime.now().isoformat(),
                                    'prompt': prompt,
                                    'lyrics': song_lyrics,
                                })
                                _notify_job('done', job_id or task_id, {'kind': kind},
                                            title=song_title)
                        except _HostRefused:
                            raise
                        except Exception as exc:
                            logger.warning(f'Callback download error: {exc}')

        return jsonify({'status': 'ok'})

    except _HostRefused as exc:
        # Loud, and not answered "ok": nothing was saved or marked done, so a later
        # callback or status poll can still fetch the song. cb_task_id is what
        # action=song_details needs to recover it by hand.
        logger.error('Suno callback REFUSED for task %s: %s. If that is a real Suno host, '
                     'add it to _SUNO_FILE_DOMAINS.', cb_task_id, exc)
        _task_log('refused', task_id=cb_task_id, reason=str(exc), leg='callback')
        return jsonify({'status': 'retry', 'reason': 'download_refused'}), 503

    except Exception as exc:
        logger.error(f'Suno callback error: {exc}')
        logger.error('Suno callback error: %s', exc)
        return jsonify({'status': 'error', 'message': 'Internal server error'})


# ---------------------------------------------------------------------------
# Completed songs queue (frontend polls this)
# ---------------------------------------------------------------------------


@suno_bp.route('/api/suno/completed', methods=['GET', 'POST'])
def suno_completed():
    """
    GET  — Returns completed songs waiting for notification.
    POST — Clears specific song (or all) from queue after UI has shown it.
    """
    global completed_songs_queue

    if request.method == 'POST':
        song_id = request.args.get('song_id') or (request.get_json(silent=True) or {}).get('song_id')
        if song_id:
            completed_songs_queue = [s for s in completed_songs_queue if s['song_id'] != song_id]
        else:
            completed_songs_queue = []
        return jsonify({'status': 'ok', 'cleared': True})

    if completed_songs_queue:
        return jsonify({'has_completed': True, 'songs': completed_songs_queue, 'count': len(completed_songs_queue)})
    return jsonify({'has_completed': False, 'songs': [], 'count': 0})


@suno_bp.route('/api/suno/failed', methods=['GET', 'POST'])
def suno_failed():
    """
    GET  — Returns failed Suno jobs waiting for notification.
    POST — Clears specific job (or all) from the failed queue after UI showed it.
    """
    global failed_songs_queue

    if request.method == 'POST':
        job_id = request.args.get('job_id') or (request.get_json(silent=True) or {}).get('job_id')
        if job_id:
            failed_songs_queue = [f for f in failed_songs_queue if f.get('job_id') != job_id]
        else:
            failed_songs_queue = []
        return jsonify({'status': 'ok', 'cleared': True})

    if failed_songs_queue:
        return jsonify({'has_failed': True, 'failures': failed_songs_queue, 'count': len(failed_songs_queue)})
    return jsonify({'has_failed': False, 'failures': [], 'count': 0})


@suno_bp.route('/api/suno/song/<filename>', methods=['DELETE'])
def delete_song(filename):
    """Delete a generated song file. Renames to .deleted (never truly removes)."""
    import re
    # Validate filename — only allow safe characters
    if not re.match(r'^[\w\-. ]+\.(mp3|wav|ogg|m4a)$', filename):
        return jsonify({'error': 'Invalid filename'}), 400

    # Same shared delete as the player's: the file is renamed to .deleted (never
    # removed) and its details are kept so Restore brings everything back.
    from routes import music   # late: music owns the song manager and player state
    from services.song_manager import ManagerError
    try:
        archived, gone = _songs().trash('generated', filename)
    except ManagerError as e:
        return jsonify({'error': e.message}), e.status
    except OSError as e:
        logger.error(f'[suno] Failed to archive {filename}: {e}')
        return jsonify({'error': 'Could not delete that song'}), 500
    if not archived:
        return jsonify({'error': 'File not found'}), 404
    music.stop_deleted(gone)
    logger.info(f'[suno] Archived song: {filename} -> {archived}')
    return jsonify({'ok': True, 'archived': archived})

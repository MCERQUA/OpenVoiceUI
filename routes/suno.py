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

import base64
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
from urllib.parse import quote, urlparse

import requests as http_requests
from urllib3.exceptions import NewConnectionError
import urllib3
from flask import Blueprint, g, has_request_context, jsonify, request

# ---------------------------------------------------------------------------
# Paths & config
# ---------------------------------------------------------------------------

from services.paths import GENERATED_MUSIC_DIR, UPLOADS_DIR
from services import song_cues
from services import suno_lyrics
from services import quick_cues
from services.suno_prompt_sanitizer import sanitize_suno_inputs, sanitize_suno_payload
from services.safe_open import Anchored, rel_under, rename_beneath  # no-follow I/O under agent-writable roots
from services.paths import CANVAS_PAGES_DIR as _CANVAS_ROOT  # stems live in canvas-pages/_data
from services import suno_guard, suno_limit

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

# Models (docs.sunoapi.org, 2026-12-27): the V6 names are current, V5_5 and older are deprecated
# but still accepted. THE one place for the default: env SUNO_DEFAULT_MODEL. It stays V5_5 until
# someone has listened and decided. Not covered: jingles (their recipe is pinned to V5) and
# speech (V6 names only, default V6_MINI).
_CURRENT_MODELS = ('V6', 'V6_WILD', 'V6_MINI', 'V6_1', 'V6_1_WILD')
_ALL_MODELS = _CURRENT_MODELS + ('V5_5', 'V5', 'V4_5PLUS', 'V4_5ALL', 'V4_5', 'V4')
SUNO_DEFAULT_MODEL = os.environ.get('SUNO_DEFAULT_MODEL', '').strip() or 'V5_5'
if SUNO_DEFAULT_MODEL not in _ALL_MODELS:
    logging.getLogger(__name__).warning('SUNO_DEFAULT_MODEL is not a Suno model name; using V5_5')
    SUNO_DEFAULT_MODEL = 'V5_5'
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
_version_lock = threading.Lock()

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
# alerts host). Two switches make them refuse, on the owner's go only: SUNO_GUARD_MODE=enforce (daily cap)
# and SUNO_REPEAT_RULE=enforce (same request again). Both off = log only.
# ---------------------------------------------------------------------------
_guard_lock = threading.Lock()
_guard_inflight: dict = {}   # reservation id -> row for a submission that is not in the task log yet
_song_log_failed = False     # a song row could not be written; the next check must write before it trusts
UNCLEAR = 'unclear-'         # task_id of a counted song whose order got an unclear answer
_unconfirmed: dict = {}      # task_id -> when to ask again: reported failed, not yet settled
_CONFIRM_MAX = 200


def _release_reservation(_exc=None) -> None:
    if has_request_context():
        _guard_inflight.pop(g.pop('suno_reservation', None), None)


def _end_reservation(_exc=None) -> None:
    """End of the request. A slot with no song row goes back, unless the order went out and the answer
    does not clearly say the provider did not take it: then it stays counted and one alarm is raised."""
    if not has_request_context():
        return
    sent = g.pop('suno_sent', False)
    rid = g.pop('suno_reservation', None)
    if not rid:
        return
    with _guard_lock:
        if not sent:
            _guard_inflight.pop(rid, None)
            suno_limit.count_forget(time.time(), rid)
            return
        row = _guard_inflight.get(rid)       # the row stays in _guard_inflight
        if row:
            row['task_id'] = UNCLEAR + rid   # in no song log, so it is added to the log's count too
        if row and not suno_limit.count_add(time.time(), {k: row[k] for k in ('ts', 'op', 'task_id', 'rfp')},
                                            replaces=rid):
            _alarm('count-unusable' if suno_limit.kept() else 'count-not-kept')
    _alarm('answer-unclear')
    logger.error(f'Suno guard: unclear provider answer; the song stays counted tenant={_RECEIPT_TENANT}')


def _never_connected(exc: Exception) -> bool:
    """True only when the connection was never opened, so nothing can have reached the provider."""
    if isinstance(exc, http_requests.exceptions.ConnectTimeout):
        return True
    if not isinstance(exc, http_requests.exceptions.ConnectionError):
        return False
    return isinstance(getattr(exc.args[0] if exc.args else None, 'reason', None), NewConnectionError)


def _clearly_refused(resp) -> bool:
    """True for a readable refusal: HTTP 4xx, or HTTP 200 whose body carries a 4xx code."""
    try:
        status = resp.status_code
        if status == 200:
            status = int(resp.json().get('code'))
        return 400 <= status < 500 and status != 408
    except Exception:
        return False


def _post_song(url: str, **kwargs):
    """The POST that orders a song. With a slot reserved, notes whether the provider may have taken it."""
    if not (has_request_context() and g.get('suno_reservation')):
        return http_requests.post(url, **kwargs)
    g.suno_sent = True
    try:
        resp = http_requests.post(url, **kwargs)
    except Exception as exc:
        if _never_connected(exc):
            g.suno_sent = False
        raise
    if _clearly_refused(resp):
        g.suno_sent = False
    return resp


def _guard_log(row: dict) -> None:
    try:
        with Anchored(GENERATED_MUSIC_DIR, GENERATED_MUSIC_DIR / 'suno-guard-log.jsonl').open('a') as f:
            f.write(json.dumps(row) + '\n')
    except Exception:
        pass


def _prior_submissions(since_epoch: float):
    """(rows, bad_lines). rows is None when the log itself cannot be read. Always said out loud."""
    stats = {}
    try:
        rows = suno_guard.load_submissions(GENERATED_MUSIC_DIR / 'suno-task-log.jsonl', since_epoch=since_epoch,
                                           root=GENERATED_MUSIC_DIR, strict=True, stats=stats,
                                           count_broken=_switched_on())
    except OSError as exc:
        logger.error(f'Suno guard: cannot tell (task log unreadable: {type(exc).__name__}) '
                     f'tenant={_RECEIPT_TENANT}')
        return None, 0
    bad = stats.get('bad', 0)
    if bad:
        broken = stats.get('broken', 0)
        note = f' ({broken} broken, each counted as one song)' if broken else ''
        logger.warning(f'Suno guard: skipped {bad} unreadable line(s) in the task log, the rest are counted'
                       f'{note} tenant={_RECEIPT_TENANT}')
    return rows, bad


# The actions that make a song, and every request field they read: words, then numbers and yes/no.
_SONG_ACTIONS = frozenset({'generate', 'jingle', 'extend', 'cover', 'add_vocals', 'add_instrumental',
                           'replace_section', 'upload_extend', 'mashup', 'speech'})
_SONG_TEXT_FIELDS = ('prompt', 'style', 'title', 'lyrics', 'brand', 'tags', 'full_lyrics', 'negative_tags',
                     'model', 'filename', 'audio_id', 'task_id', 'song_url', 'vocal_gender', 'persona_id',
                     'personaId', 'persona_model', 'personaModel', 'script', 'tone')
_SONG_SCALAR_FIELDS = ('instrumental', 'voice', 'bare', 'repeat', 'continue_at', 'start_time', 'end_time',
                       'owner_confirmed')


def _odd_song_field(body: dict):
    """With a switch on, refuse a song request holding a value of the wrong kind (a list where words
    belong). The guard cannot count what it cannot read. null is the same as not sent."""
    if not _switched_on() or _never_refused():
        return None
    try:
        if suno_limit.server_processes() > 1:
            return None      # not armed; _spend_guard says so
    except Exception:
        pass                 # _spend_guard refuses on this
    bad = [k for k in _SONG_TEXT_FIELDS if body.get(k) is not None and not isinstance(body[k], str)]
    bad += [k for k in _SONG_SCALAR_FIELDS
            if body.get(k) is not None and not isinstance(body[k], (str, int, float))]
    if not bad:
        return None
    logger.warning(f'Suno song refused: wrong kind of value in {", ".join(bad)}')
    return jsonify({'action': 'error',
                    'response': f'Nothing was made: send {", ".join(bad)} as plain text.'}), 400


def _switched_on() -> bool:
    return suno_guard.mode() == 'enforce' or suno_guard.repeat_mode() == 'enforce'


def _owner_login() -> bool:
    """True only for a request signed in as the owner. SUNO_OWNER_LOGIN_IDS holds the login id(s);
    g.clerk_user_id is set by app.py after it verified the session. An agent key never sets it, and
    nothing in the request body or address is read. Unset = nobody is exempt."""
    if not has_request_context():
        return False
    ids = {x.strip() for x in os.environ.get('SUNO_OWNER_LOGIN_IDS', '').split(',') if x.strip()}
    uid = g.get('clerk_user_id')
    return bool(uid) and uid in ids


def _never_refused() -> bool:
    """Mike's own two accounts, whoever calls, and the owner's login on any account. The account name is
    the container's JAMBOT_TENANT, read once at start; nothing in a request can change it."""
    return _RECEIPT_TENANT.strip().lower() in suno_guard.OWN_ACCOUNTS or _owner_login()


def _alarm(kind: str) -> None:
    suno_limit.alarm(kind, _RECEIPT_TENANT.strip().lower(), time.time(), GENERATED_MUSIC_DIR)


def _cannot_check(kind: str, op: str, fp: str):
    """The limit cannot be checked: refuse a client account; allow whoever is never refused.
    An account that cannot be named counts as a client. Returns the refusal, or None to allow."""
    tenant = _RECEIPT_TENANT.strip().lower()
    refuse = not _never_refused()
    _alarm(kind)
    logger.error(f'Suno guard: cannot tell ({kind}) tenant={tenant}; '
                 f'{"song refused" if refuse else "nothing refused"}')
    _guard_log({'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'op': op, 'fp': fp,
                'cannot_tell': True, 'refused': refuse, 'tenant': tenant})
    if not refuse:
        return None
    return _limit_refusal(suno_guard.CANNOT_CHECK, suno_guard.CANNOT_CHECK_FACTS), 429


def _limit_refusal(notice: str, facts: str):
    return jsonify({'action': 'error', 'guard': 'suno-spend', 'response': notice, 'facts': facts,
                    'agent_note': f'Facts: {facts} Tell the owner in your own words.'})


def _give_back(task_id: str) -> bool:
    """Call only when the provider's own answer says the song failed. False: it is not marked yet."""
    if not (task_id and _switched_on()):
        return True
    with _guard_lock:
        return suno_limit.count_failed(time.time(), task_id)


def _provider_settled(task_id: str) -> bool:
    """A failure was reported for this order. The webhook is accepted unsigned, so it is only a hint:
    ask the provider. True when nothing is left to do: the song was made, or the provider says it
    failed and it has left the count. Never raises."""
    try:
        if _song_saved_for_task(task_id):
            return True
        check = http_requests.get(
            f'{SUNO_API_BASE}/api/v1/generate/record-info',
            headers={'Authorization': f'Bearer {SUNO_API_KEY}'},
            params={'taskId': task_id},
            timeout=15,
        )
        answer = check.json()
        if check.status_code != 200 or answer.get('code') != 200:
            return False
        status = (answer.get('data') or {}).get('status')
        if status in _SONG_FAILED_STATES:
            return _give_back(task_id)
        return status == 'SUCCESS'
    except Exception as exc:
        logger.warning(f'Suno limit: could not confirm a failed song: {type(exc).__name__}')
        return False


def _ask_later(task_id: str) -> None:
    """The collector asks the provider again, for as long as the order can still be in the count."""
    now = time.time()
    if task_id not in _unconfirmed and len(_unconfirmed) >= _CONFIRM_MAX:
        return
    _unconfirmed.setdefault(task_id, {'since': now, 'tries': 0, 'next': now + _collect_delay(0)})
    _wake_collector()


def _confirm_due(now: float) -> None:
    for task_id, ask in list(_unconfirmed.items()):
        if now - ask['since'] >= suno_limit.COUNT_KEEP_S:
            _unconfirmed.pop(task_id, None)
            continue
        if now < ask['next']:
            continue
        ask['tries'] += 1
        ask['next'] = now + _collect_delay(ask['tries'])
        if _provider_settled(task_id):
            _unconfirmed.pop(task_id, None)


def _recheck_failed(task_ids) -> None:
    """After a restart: a song the task log calls failed or given up, and the count has not marked as
    failed, is asked about again."""
    if not (task_ids and _switched_on()):
        return
    try:
        with _guard_lock:
            left = suno_limit.count_not_given_back(time.time(), task_ids)
    except Exception as exc:
        logger.warning(f'Suno limit: failed songs not looked at again: {type(exc).__name__}')
        return
    for task_id in left:
        _ask_later(task_id)


def _give_back_if_provider_failed(task_id: str) -> None:
    """The webhook reported a failure. Never raises."""
    if task_id and _switched_on() and not _provider_settled(task_id):
        _ask_later(task_id)


def _song_log_writable() -> bool:
    """Asked before money is spent. After a failed write, only a real write proves it works again."""
    global _song_log_failed
    try:
        with Anchored(GENERATED_MUSIC_DIR, GENERATED_MUSIC_DIR / 'suno-task-log.jsonl').open('ab') as f:
            if _song_log_failed:
                f.write(b'\n')
                f.flush()
                os.fsync(f.fileno())
    except OSError:
        return False
    _song_log_failed = False
    return True


def _armed() -> bool:
    """False when more than one server process is seen: the in-memory lock cannot hold then."""
    count = suno_limit.server_processes()
    if count <= 1:
        return True
    logger.error(f'Suno limit NOT ARMED: {count} server processes are running and it needs exactly one; '
                 f'nothing is refused')
    _alarm('processes')
    return False


def _count_private(row: dict) -> None:
    """A bought song also goes into the server-private count. Only with a switch on; never raises."""
    try:
        if not _switched_on() or row.get('op') not in suno_guard.GEN_OPS:
            return
        now = time.time()
        rid = g.get('suno_reservation') if has_request_context() else None
        tid = str(row.get('task_id') or f"noid-{suno_guard._epoch(row.get('ts'))}")   # as the log reader names it
        kept = {'ts': now, 'op': row['op'], 'task_id': str(rid or tid), 'tid': tid,
                'rfp': str(row.get('req_fp') or '')}
        if not suno_limit.count_add(now, kept):
            _alarm('count-unusable' if suno_limit.kept() else 'count-not-kept')
    except Exception as exc:  # the count must never touch a song that is already bought
        logger.error(f'Suno limit: song not counted privately: {type(exc).__name__}')


def _count_cut_off(now: float) -> None:
    """Caller holds _guard_lock."""
    if suno_limit.count_cut_off(now, set(_guard_inflight)):
        _alarm('order-cut-off')
        logger.error(f'Suno guard: the app stopped while a song order was open; it stays counted '
                     f'tenant={_RECEIPT_TENANT}')


def _larger_verdict(one: dict, two: dict) -> dict:
    """Daily cap from whichever count of today is larger, repeat rule from whichever count is larger."""
    day, rep = max(one, two, key=lambda v: v['day_count']), max(one, two, key=lambda v: v['retry_count'])
    reasons = ([r for r in day['reasons'] if r.startswith('daily-cap')]
               + [r for r in rep['reasons'] if not r.startswith('daily-cap')])
    return {'would_block': bool(reasons), 'reasons': reasons,
            'day_count': day['day_count'], 'retry_count': rep['retry_count'],
            'retry_free_at': max(one['retry_free_at'], two['retry_free_at'])}


def _spend_guard(op: str, text: str, title: str, body: dict, fields: dict = None):
    """Return (refusal_response_or_None, fingerprint). Never raises."""
    refusal, fp, armed = None, '', False
    if _switched_on():
        try:
            armed = _armed()
        except Exception as exc:
            logger.error(f'Suno guard: process check failed: {type(exc).__name__}')
            refusal = _cannot_check('guard-fault', op, fp)
    if armed:
        refusal, fp = _spend_guard_switched_on(op, text, title, body, fields)
    elif refusal is None and op in ('song', 'jingle'):
        # Not armed: behave as before this change (songs and jingles only, log only).
        refusal, fp = _spend_guard_log_only(op, text, title, body)
    if refusal is None:
        _count_repeat(op, text, title, fields)
    return refusal, fp


def _count_repeat(op: str, text: str, title: str, fields: dict = None) -> None:
    """While the repeat rule is off, only count what it would have refused."""
    try:
        if op not in suno_guard.GEN_OPS or suno_guard.repeat_mode() == 'enforce' or _owner_login():
            return
        rid = suno_guard.request_fingerprint(op, fields if fields is not None else {'text': text, 'title': title})
        g.suno_tally_id = rid        # remembered as taken only when the provider accepts it
        suno_limit.tally_look(time.time(), rid, suno_guard.DEFAULT_RETRY_LIMIT,
                              suno_guard.DEFAULT_RETRY_WINDOW_S, GENERATED_MUSIC_DIR)
    except Exception as exc:
        logger.debug(f'Suno repeat count skipped: {type(exc).__name__}')


def _spend_guard_log_only(op: str, text: str, title: str, body: dict):
    """The guard with the switches off: the same id and rows as before the limit; it can refuse nothing.
    A damaged, unreadable or very long task log is logged differently than before."""
    fp = ''
    try:
        fp = suno_guard.fingerprint(text, title)
        owner_ok = str(body.get('owner_confirmed', '')).lower() in ('1', 'true', 'yes')
        now = time.time()
        prior, _bad = _prior_submissions(now - 2 * 86400)
        verdict = suno_guard.evaluate(prior or [], op=op, fp=fp, now=now, owner_confirmed=owner_ok,
                                      daily_cap=suno_guard.daily_cap())
        if not verdict['reasons']:
            return None, fp
        mode = suno_guard.mode()
        row = {'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'mode': mode,
               'op': op, 'fp': fp, 'would_block': verdict['would_block'],
               'day_count': verdict['day_count'], 'retry_count': verdict['retry_count'],
               'reasons': verdict['reasons'], 'tenant': _RECEIPT_TENANT}
        _guard_log(row)
        if not verdict['would_block']:
            logger.info(f"Suno guard: owner_confirmed past {'; '.join(verdict['reasons'])}")
            return None, fp
        logger.warning(f"[probation] would-block suno {op} mode={mode} tenant={_RECEIPT_TENANT} "
                       f"day_count={verdict['day_count']} retry_count={verdict['retry_count']} "
                       f"reason={'; '.join(verdict['reasons'])}")
        return None, fp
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


def _spend_guard_switched_on(op: str, text: str, title: str, body: dict, fields: dict = None):
    """At least one switch is on and the limit is armed: count, reserve and refuse."""
    fp = ''
    tenant = _RECEIPT_TENANT.strip().lower()
    try:
        rfp = suno_guard.request_fingerprint(op, fields if fields is not None else {'text': text, 'title': title})
        fp = suno_guard.fingerprint(text, title) if op in ('song', 'jingle') else rfp
        g.suno_req_fp = rfp          # _task_log puts it on the 'submitted' row
        # "The owner said yes" sent by the caller is the agent's claim and counts for nothing. There is no
        # server record of an owner's click or message yet, so this exception is refused.
        claimed = str(body.get('owner_confirmed', '')).lower() in ('1', 'true', 'yes')
        cap = suno_guard.daily_cap()
        # One lock around clock + count + reserve: two songs at the same moment cannot both take the
        # last slot. The clock is read INSIDE, or a slot reserved just after it would look "later"
        # than this request and be left out of the count.
        with _guard_lock:
            now = time.time()
            stamp = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec='seconds')
            for old in [k for k, r in _guard_inflight.items() if r['ts'] < now - 2 * 86400]:
                _guard_inflight.pop(old, None)        # slots kept after an unclear answer
            prior, bad = _prior_submissions(now - 2 * 86400)
            if prior is None:
                return _cannot_check('log-unreadable', op, fp), fp
            if not _song_log_writable():
                return _cannot_check('log-unwritable', op, fp), fp
            try:
                _count_cut_off(now)
                counted = suno_limit.count_check(now, prior)
            except Exception as exc:
                logger.error(f'Suno guard: cannot tell (own song count: {type(exc).__name__}) tenant={tenant}')
                kind = 'count-not-kept' if isinstance(exc, suno_limit.NotKept) else 'count-unusable'
                return _cannot_check(kind, op, fp), fp
            held = {r['task_id'] for r in _guard_inflight.values()}
            unclear = [r for r in counted if r['task_id'].startswith(UNCLEAR) and r['task_id'] not in held]
            # The repeat rule compares whole requests; a row without req_fp never matches.
            # A song the server counted is dated by the server's row, not by the log's. A row dated later
            # than the clock: suno_limit.count_time (a clock set back frees nothing).
            server = {r[k]: r for r in counted for k in ('task_id', 'tid') if r[k]}

            def dated(r):
                kept = server.get(suno_limit.short(r['task_id']), r)
                return dict(r, fp=r.get('rfp') or '',
                            ts=suno_limit.count_time(kept['ts'], kept.get('seen', 0), now))
            back = suno_limit.given_back(counted, cap)     # failed songs leave both counts

            def live(many):
                return [dated(r) for r in many if suno_limit.short(r['task_id']) not in back]
            rows = live(prior + unclear + list(_guard_inflight.values()))
            ids = {r['task_id'] for r in counted}
            own = live(counted + [r for r in _guard_inflight.values() if r['task_id'] not in ids])
            verdict = _larger_verdict(*[suno_guard.evaluate(x, op=op, fp=rfp, now=now, owner_confirmed=False,
                                                            daily_cap=cap) for x in (rows, own)])
            reasons = verdict['reasons']
            daily = [r for r in reasons if r.startswith('daily-cap')]
            repeat = [r for r in reasons if not r.startswith('daily-cap')]
            lifted = bool(daily) and suno_guard.lifted(tenant, now)
            exempt = _never_refused()
            mode, repeat_mode = suno_guard.mode(), suno_guard.repeat_mode()
            stopping = ((daily if mode == 'enforce' and not lifted else [])
                        + (repeat if repeat_mode == 'enforce' else []))
            refuse = bool(stopping) and not exempt
            if not refuse and op in suno_guard.GEN_OPS:
                rid = uuid.uuid4().hex
                _guard_inflight[rid] = {'ts': now, 'op': op, 'task_id': rid, 'fp': fp, 'rfp': rfp}
                g.suno_reservation = rid
                # Written before the order goes out: a process killed during it leaves it counted.
                if not suno_limit.count_add(now, {'ts': now, 'op': op, 'task_id': rid, 'rfp': rfp, 'open': True}):
                    _alarm('count-unusable' if suno_limit.kept() else 'count-not-kept')
        if not reasons:
            return None, fp
        would_block = verdict['would_block'] and (not lifted or bool(repeat))
        row = {'ts': stamp, 'mode': mode, 'repeat_rule': repeat_mode, 'op': op, 'fp': fp,
               'would_block': would_block, 'refused': refuse, 'day_count': verdict['day_count'],
               'retry_count': verdict['retry_count'], 'reasons': reasons, 'tenant': tenant}
        if exempt:
            row['never_refused'] = True
        if lifted:
            row['lifted'] = True
        if claimed:
            row['claim_ignored'] = True
        if bad:
            row['bad_lines'] = bad
        _guard_log(row)
        if not would_block:
            logger.info(f"Suno guard: allowed past {'; '.join(reasons)}")
            return None, fp
        logger.warning(f"[probation] would-block suno {op} mode={mode} repeat_rule={repeat_mode} tenant={tenant} "
                       f"day_count={verdict['day_count']} retry_count={verdict['retry_count']} "
                       f"refused={refuse} reason={'; '.join(reasons)}")
        if not refuse:
            return None, fp
        notice, facts = suno_guard.refusal(stopping, now, cap, verdict['retry_free_at'])
        return (_limit_refusal(notice, facts), 429), fp
    except Exception as exc:  # a guard bug: a client is refused, the owner is not stopped
        logger.error(f'Suno guard: guard fault {type(exc).__name__}: {exc}')
        return _cannot_check('guard-fault', op, fp), fp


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
        if event == 'submitted' and has_request_context() and g.get('suno_req_fp'):
            row['req_fp'] = g.suno_req_fp     # only ever set with a switch on
        if event == 'submitted' and has_request_context() and g.get('suno_tally_id'):
            suno_limit.tally_took(time.time(), g.suno_tally_id, suno_guard.DEFAULT_RETRY_WINDOW_S)
        with _guard_lock:   # the row lands and its reservation goes in one step (no double count)
            if event == 'submitted':
                _count_private(row)     # first, so that a log that cannot be written does not skip it
            _append_log_row(row)
            if event == 'submitted':
                _release_reservation()
    except Exception:  # never let telemetry touch the generation path
        if event == 'submitted' and has_request_context() and g.get('suno_reservation'):
            # Bought but not written down: keep the slot in memory, and check writing before the next one.
            global _song_log_failed
            _song_log_failed = True
            g.pop('suno_reservation')
            _alarm('log-unwritable')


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
    'add_instrumental', 'replace_section', 'voice_generate', 'upload_extend', 'mashup', 'speech',
    'remove_fx', 'midi', 'cover_image', 'recover_audio',
})
_FAILED_QUEUE_MAX = 10


def _record_submit_rejection(kind: str, reason: str, title: str = '', brand: str = '',
                             prompt: str = '', guard: str = '', facts: str = '') -> None:
    """Queue a submit-time refusal for the agent's next turn + write a durable task-log row."""
    entry = {
        'job_id': f'submit-{uuid.uuid4().hex[:12]}',
        'stage': 'submit',
        'kind': kind,
        'brand': brand,
        'title': title,
        'reason': reason,
        'guard': guard,
        'facts': facts,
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
                                 prompt=_field('prompt'), guard=str(data.get('guard') or ''),
                                 facts=str(data.get('facts') or ''))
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
suno_bp.teardown_request(_end_reservation)         # a clearly refused submit gives its slot back


def _count_at_start() -> None:
    """Never raises; the same is done again before every order."""
    try:
        with _guard_lock:
            now = time.time()
            _count_cut_off(now)
            prior, _bad = _prior_submissions(now - 2 * 86400)
            if prior:
                suno_limit.count_check(now, prior)
    except Exception as exc:
        logger.error(f'Suno limit: the song count was not brought up to date at start: {type(exc).__name__}')


@suno_bp.record_once
def _say_whether_armed(_state):
    """At start, with a switch on: take this process's slot and say in the log whether the limit is armed.
    Then note orders a dead process left open, and take the song log into the server's own count."""
    if not _switched_on():
        return
    try:
        if _armed():
            logger.warning('Suno limit armed: one server process')
            if not suno_limit.kept():
                logger.error('Suno limit: the song count folder is not mounted from the host; '
                             'client songs are refused')
                _alarm('count-not-kept')
            else:
                _count_at_start()
    except Exception as exc:
        logger.error(f'Suno limit: process check failed at start: {type(exc).__name__}; client songs are refused')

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


def _save_second_version(clips: list, first: str, require_suno_host: bool = False) -> None:
    """Suno returns two takes and both are paid for. The second goes to generated_music/versions/
    (not a player list) and is named on the first song's metadata entry. Never raises."""
    try:
        if not first or len(clips) < 2:
            return
        clip = clips[1]
        url = clip.get('audioUrl') or clip.get('audio_url') or clip.get('sourceAudioUrl')
        if not url:
            return
        with _version_lock:
            entry = _load_generated_metadata().get(first)
            folder = GENERATED_MUSIC_DIR / 'versions'
            have = (entry or {}).get('second_version') or {}
            if entry is None or (have.get('filename') and (GENERATED_MUSIC_DIR / have['filename']).is_file()):
                return
            folder.mkdir(parents=True, exist_ok=True)
            name, n = f'{Path(first).stem}-v2.mp3', 2
            while (folder / name).exists():
                name, n = f'{Path(first).stem}-v2-{n}.mp3', n + 1
            saved = _download_capped(str(url), folder / name, require_https=True,
                                     suno_only=require_suno_host)
            if not saved:
                return
            note = {'filename': f'versions/{saved.name}', 'suno_id': clip.get('id', ''),
                    'duration_seconds': round(clip.get('duration') or 0, 1), 'version_of': first}

            def mutate(metadata):
                if first in metadata:
                    metadata[first]['second_version'] = note

            _songs().update_metadata(GENERATED_METADATA_FILE.parent, GENERATED_METADATA_FILE.name, mutate)
    except Exception as exc:  # the first take is delivered whatever happens to the second
        logger.warning(f'Suno second take of {first} not saved: {type(exc).__name__}: {exc}')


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
        if prev.get('second_version') and prev.get('suno_id') == song_id:
            entry['second_version'] = prev['second_version']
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
_PRIVATE_READ_ACTIONS = frozenset({'list', 'list_jingles', 'status', 'active', 'song_kit', 'cover_image_info',
                                   'recover_audio_info', 'remove_fx_info', 'midi_info'})   # jingle_styles, credits: not tenant data

_CLIENT_REFUSED_ACTIONS = frozenset({
    'generate', 'jingle', 'sfx', 'extend', 'cover', 'add_vocals', 'add_instrumental', 'replace_section',
    'stem_separate', 'wav_convert', 'music_video', 'generate_persona', 'voice_generate',
    'upload_extend', 'mashup', 'speech', 'remove_fx', 'midi', 'cover_image', 'recover_audio',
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

    if action == 'song_kit':      # reads saved files only, so it needs no API key
        try:
            return _action_song_kit(_q, body)
        except _Bad as exc:
            return jsonify({'action': 'error', 'response': str(exc)})

    if not SUNO_API_KEY and action != 'list':   # the list reads saved files only
        return jsonify({'action': 'error', 'response': 'SUNO_API_KEY not configured — add it to .env'})

    if action in _SONG_ACTIONS:
        _odd = _odd_song_field(body)
        if _odd is not None:
            return _odd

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

        elif action == 'upload_extend':
            return _action_upload_extend(_q, body)

        elif action == 'mashup':
            return _action_mashup(_q, body)

        elif action == 'speech':
            return _action_speech(_q, body)

        elif action == 'voice_regenerate':
            return _action_voice_regenerate(_q, body)

        elif action == 'cover_image':
            return _action_cover_image(_q, body)

        elif action == 'recover_audio':
            return _action_recover_audio(_q, body)

        elif action == 'remove_fx':
            return _action_remove_fx(_q, body)

        elif action == 'midi':
            return _action_midi(_q, body)

        elif action in ('cover_image_info', 'recover_audio_info', 'remove_fx_info', 'midi_info'):
            return _side_info(action[:-len('_info')], _q, body)

        else:
            return jsonify({'action': 'error', 'response': f"Unknown action '{action}'. Use: generate, jingle, sfx, list_jingles, jingle_styles, status, list, credits, extend, cover, add_vocals, add_instrumental, replace_section, generate_lyrics, timestamped_lyrics, wav_convert, stem_separate, stem_result, style_boost, music_video, song_details, generate_persona, voice_validate, voice_validate_info, voice_generate, voice_info, voice_check, file_upload, upload_extend, mashup, speech, voice_regenerate, cover_image, cover_image_info, recover_audio, recover_audio_info, remove_fx, remove_fx_info, midi, midi_info, song_kit"})

    except _Bad as exc:
        return jsonify({'action': 'error', 'response': str(exc)})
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

    model = _one_of(_q, body, ('model',), _ALL_MODELS, SUNO_DEFAULT_MODEL)
    media = {}
    for key, names, most in (('audioUrls', ('audio_urls', 'audioUrls'), 0),
                             ('imageUrls', ('image_urls', 'imageUrls'), 5),
                             ('videoUrls', ('video_urls', 'videoUrls'), 1),
                             ('midiUrls', ('midi_urls', 'midiUrls'), 1)):
        urls = _url_list(_q, body, names, most)
        if urls:
            media[key] = urls

    if not prompt and not lyrics and not style and not media:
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

    # Determine mode: custom (explicit lyrics) vs description (Suno writes lyrics)
    wants_custom = _flag(_q, body, 'custom_mode', 'customMode')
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
    elif wants_custom:
        if not (instrumental and style):
            raise _Bad('custom_mode without lyrics needs instrumental=true and a style: in custom mode '
                       'the prompt is sung word for word.')
        song_prompt = ''
        has_lyrics = True
    else:
        # Description mode — Suno auto-generates lyrics from the description
        combined = f'{style}. {prompt}' if style and prompt else (style or prompt)
        song_prompt = combined[:3000]
        has_lyrics = False
    custom = has_lyrics or bool(persona_id and persona_model == 'voice_persona')

    # The optional fields of the docs. All but the media ones exist in custom mode only.
    extras = {}
    negative = _p(_q, body, 'negative_tags', 'negativeTags')
    if negative:
        extras['negativeTags'] = _fits('negative_tags', negative, 1000)
    duration = _number(_q, body, ('duration',), 10, 360)
    if duration is not None:
        if model not in _CURRENT_MODELS + ('V5_5',):
            raise _Bad('duration only works with V5_5 and the V6 models.')
        extras['duration'] = duration
    for snake, camel in (('style_weight', 'styleWeight'), ('weirdness', 'weirdnessConstraint'),
                         ('audio_weight', 'audioWeight')):
        value = _number(_q, body, (snake, camel), 0, 1)
        if value is not None:
            extras[camel] = value
    variety = _number(_q, body, ('variety',), 0, 4, whole=True)
    if variety is not None:
        extras['variety'] = variety
    if _flag(_q, body, 'max_mode', 'maxMode'):     # the docs: costs twice the credits
        if model not in _CURRENT_MODELS:
            raise _Bad('max_mode only works with the V6 models.')
        extras['maxMode'] = True
    if extras and not custom:
        raise _Bad(f'{", ".join(extras)} need custom mode: send lyrics (or custom_mode=true with '
                   'instrumental=true and a style).')
    if media and custom:
        raise _Bad(f'{", ".join(media)} only work without lyrics (description mode).')
    if instrumental and 'audioWeight' in extras:
        raise _Bad('audio_weight is not supported without vocals.')
    if custom:
        lyric_limit, style_limit = _limits(model)
        _fits('lyrics', song_prompt, lyric_limit)
        _fits('style', style, style_limit)
        title = title[:80]

    shaping = dict(extras, **media)
    if _p(_q, body, 'model'):
        shaping['model'] = model
    _refusal, _guard_fp = _spend_guard('song', lyrics or prompt or style, title, body, fields={
        'lyrics': lyrics, 'prompt': prompt, 'style': style, 'title': title, 'instrumental': instrumental,
        'vocalGender': vocal_gender, 'personaId': persona_id, 'personaModel': persona_model, 'voice': use_voice,
        **shaping})
    if _refusal is not None:
        return _refusal

    # Build Suno API request
    if has_lyrics:
        request_body = {
            'prompt': song_prompt,
            'customMode': True,
            'instrumental': instrumental,
            'model': model,
            'vocalGender': vocal_gender,
            'negativeTags': 'low quality, mumbling, distorted, off-key',
            'style': style or 'Catchy, Radio-friendly, Professional',
        }
        if not song_prompt:
            del request_body['prompt']
        if title:
            request_body['title'] = title
    else:
        # The docs: vocalGender is not to be sent outside custom mode.
        request_body = {
            'prompt': song_prompt,
            'customMode': False,
            'instrumental': instrumental,
            'model': model,
        }
    request_body.update(shaping)

    # Attach persona / cloned-voice if provided. voice_persona only works in
    # custom mode — if a cloned voice was requested in description mode, promote
    # to custom mode (song_prompt then acts as the lyrics) so the voiceId is honored.
    if persona_id:
        request_body['personaId'] = persona_id
        request_body['personaModel'] = persona_model or 'style_persona'
        if request_body['personaModel'] == 'voice_persona' and not request_body.get('customMode'):
            request_body['customMode'] = True
            request_body['vocalGender'] = vocal_gender
        logger.info(f'Suno generate: persona {request_body["personaModel"]} id={persona_id[:12]}…')

    if SUNO_CALLBACK_URL:
        request_body['callBackUrl'] = SUNO_CALLBACK_URL

    logger.info(f'Suno generate: mode={"custom" if has_lyrics else "auto"} prompt={song_prompt[:80]}')

    try:
        resp = _post_song(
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
        'model': _one_of(_q, body, ('model',), _ALL_MODELS, SUNO_DEFAULT_MODEL),
        'soundLoop': sound_loop,
    }
    tempo = _number(_q, body, ('tempo',), 1, 300, whole=True)
    if tempo is not None:
        request_body['soundTempo'] = tempo
    key = _p(_q, body, 'key')
    if key and key.lower() != 'any':
        if key not in _SOUND_KEYS:
            raise _Bad(f'key must be one of: {", ".join(_SOUND_KEYS)}.')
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

    # What the caller asked for, before the random style preset is picked.
    _yes = lambda k: str(_q(k) or body.get(k, False)).lower() in ('true', '1', 'yes')
    _refusal, _guard_fp = _spend_guard('jingle', f'{brand} jingle', f'{brand} Jingle', body, fields={
        'brand': brand, 'style': str(_q('style') or body.get('style', '')), 'instrumental': _yes('instrumental'),
        'bare': _yes('bare'), 'repeat': str(_q('repeat') or body.get('repeat', 2)),
        'vocalGender': str(_q('vocal_gender') or body.get('vocal_gender', 'm')).lower()})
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
        resp = _post_song(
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
        if job.get('record'):
            return _side_status(job)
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
# collector's bounded tries end it. CALLBACK_EXCEPTION is not one of them: it is about the provider's
# call to us, and without audio it says nothing about the song, so such a song stays counted.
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
    """No more tries to fetch this task, also not after a restart."""
    still_open = job.get('status') == 'generating'     # the provider never said how it ended
    job['status'] = 'no_audio'
    job['final'] = why
    _task_log('gave_up', task_id=job.get('task_id', ''), reason=why)
    if still_open and why == 'gave_up' and _switched_on():
        _ask_later(job.get('task_id', ''))     # it may still turn out to have failed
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
                    takes = list(songs or [])
                    songs = takes[:1]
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
                            _save_second_version(takes, filename)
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
                    if not _give_back(task_id):      # the provider's own answer: it no longer counts
                        _ask_later(task_id)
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
                          'add_instrumental', 'replace_section', 'upload_extend', 'mashup'})


def _collectable(job: dict) -> bool:
    return (_is_song_job(job) and job.get('kind') not in _PROCESS_RESULTS
            and bool(job.get('task_id')) and not job.get('final')
            and job.get('status') in ('generating', 'no_audio'))


def _collect_delay(tries: int) -> int:
    """Every minute at first, then doubling up to hourly."""
    return 60 if tries < 10 else min(3600, 60 * 2 ** min(tries - 9, 6))


def _collect_due(now: float = None) -> None:
    now = time.time() if now is None else now
    _confirm_due(now)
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
    submitted, too_old, closed, failed = {}, set(), set(), set()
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
                        ended = row.get('event'), row.get('reason')
                        if ((ended[0] == 'failed' or ended == ('gave_up', 'gave_up')) and
                                now - datetime.fromisoformat(row['ts']).timestamp() < suno_limit.COUNT_KEEP_S):
                            failed.add(task_id)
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
    _recheck_failed(sorted(failed))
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
            if not _unconfirmed and not any(_collectable(j) for j in list(suno_jobs.values())):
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

    _text = ' '.join(str(request_body.get(k) or '') for k in ('audioId', 'prompt', 'title', 'infillStartS'))
    # Same body rule as handle_suno: a GET body is not part of the request (and may not be an object).
    body = (request.get_json(silent=True) or {}) if request.method == 'POST' else {}
    _refusal, _guard_fp = _spend_guard(op or kind, _text, kind, body, fields=request_body)
    if _refusal is not None:
        return _refusal

    logger.info(f'Suno {kind}: POST {endpoint} body={json.dumps(request_body)[:300]}')
    try:
        resp = _post_song(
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
                  fp=_guard_fp, v=_SUBMIT_ROW_V, instrumental=bool(job.get('instrumental', False)),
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

    # In custom mode (the only one here) the prompt IS the lyrics: nothing is ever made up for it.
    prompt = _p(_q, body, 'lyrics', 'prompt')
    given_style = _p(_q, body, 'style')
    style = given_style or src['style'] or 'Same style as original'
    given_title = _p(_q, body, 'title')
    title = (given_title or src['title'] or 'Extended Track')[:100]
    model = _one_of(_q, body, ('model',), _ALL_MODELS, SUNO_DEFAULT_MODEL)
    lyric_limit, style_limit = _limits(model)
    _fits('prompt', prompt, lyric_limit)
    _fits('style', given_style, style_limit)

    request_body = {'audioId': src['audio_id'], 'model': model}
    if src['task_id']:
        request_body['taskId'] = src['task_id']
    continue_at = _number(_q, body, ('continue_at', 'continueAt'), 0, 36000)
    if continue_at is not None:
        length = (src['meta'] or {}).get('duration_seconds') or 0
        if continue_at <= 0 or (length and continue_at >= length):
            raise _Bad('continue_at must be more than 0 and less than the length of the song'
                       + (f' ({length} s).' if length else '.'))
        request_body['continueAt'] = continue_at
    if _flag(_q, body, 'instrumental'):
        if prompt:
            raise _Bad('An instrumental extend takes no lyrics or prompt.')
        request_body['instrumental'] = True
    if prompt:
        request_body['prompt'] = prompt
    steered = bool(prompt) or continue_at is not None
    if given_style or steered:
        request_body['style'] = style[:style_limit]
    if given_title or steered:
        request_body['title'] = title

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

    # This endpoint is always custom mode, where the prompt IS the lyrics: send only the caller's.
    prompt = _p(_q, body, 'lyrics', 'prompt')
    style = _p(_q, body, 'style')
    title = (_p(_q, body, 'title') or (f"{src['title']} (Cover)" if src['title'] else 'Cover'))[:80]
    model = _one_of(_q, body, ('model',), _ALL_MODELS, SUNO_DEFAULT_MODEL)
    instrumental = _flag(_q, body, 'instrumental')
    lyric_limit, style_limit = _limits(model)
    _fits('prompt', prompt, lyric_limit)
    _fits('style', style, style_limit)

    request_body = {'uploadUrl': src['upload_url'], 'instrumental': instrumental, 'model': model,
                    'title': title}
    if style:
        request_body['style'] = style
    if prompt and not instrumental:
        request_body['prompt'] = prompt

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
    model = _one_of(_q, body, ('model',), _ALL_MODELS, SUNO_DEFAULT_MODEL)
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
    model = _one_of(_q, body, ('model',), _ALL_MODELS, SUNO_DEFAULT_MODEL)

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
    if start_s < 0 or round(end_s - start_s, 2) < 10:
        return jsonify({'action': 'error', 'response': 'The replaced part must be at least 10 seconds long.'})
    length = (src['meta'] or {}).get('duration_seconds') or 0
    if length and end_s - start_s > length / 2:
        return jsonify({'action': 'error',
                        'response': f'At most half of the song ({length / 2:.1f} s) can be replaced at once.'})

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


# response field -> file name part (docs: get-vocal-separation-details). originUrl is the mix itself.
_STEM_FIELDS = {'vocalurl': 'vocal', 'instrumentalurl': 'instrumental', 'backingvocalsurl': 'backing_vocals',
                'drumsurl': 'drums', 'bassurl': 'bass', 'guitarurl': 'guitar', 'keyboardurl': 'keyboard',
                'percussionurl': 'percussion', 'stringsurl': 'strings', 'synthurl': 'synth', 'fxurl': 'fx',
                'brassurl': 'brass', 'woodwindsurl': 'woodwinds'}


def _stem_key(name: str) -> str:
    key = re.sub(r'[^a-z0-9]+', '_', str(name).lower()).strip('_')[:40]
    return {'vocals': 'vocal', 'backing_vocal': 'backing_vocals'}.get(key, key)


def _stem_manifest(name_stem: str) -> dict:
    """What was separated for this track: tasks, types and the provider's id of each stem."""
    try:
        sheet = json.loads(Anchored(_CANVAS_ROOT, _stems_dir() / f'{name_stem}.stems.json').read_text())
        return sheet if isinstance(sheet, dict) else {}
    except (OSError, ValueError):
        return {}


def _stem_note(name_stem: str, task_id: str, urls: dict, saved: dict, ids: dict) -> None:
    """Write down what a separation gave. The pending marker goes only when all of it is on disk."""
    sheet = _stem_manifest(name_stem)
    stems = sheet.setdefault('stems', {})
    for key in saved:
        stems.setdefault(key, {})
        if ids.get(key):
            stems[key] = {'id': ids[key], 'task_id': task_id}
    sheet['separations'] = [t for t in sheet.get('separations', []) if t != task_id] + [task_id]
    sheet['missing'] = sorted(set(urls) - set(saved))
    pending = _stem_read_pending(name_stem)
    if pending.get('task_id') == task_id and not sheet['missing']:
        sheet['types'] = sorted(set(sheet.get('types', [])) | {pending.get('type', '')})
        if pending.get('type') == 'split_stem_advanced':
            sheet['advanced'] = sorted(set(sheet.get('advanced', [])) | {pending.get('stem', '')})
    try:
        Anchored(_CANVAS_ROOT, _stems_dir() / f'{name_stem}.stems.json').atomic_write_text(json.dumps(sheet))
    except OSError as exc:
        logger.warning(f'stem sheet write failed ({name_stem}): {exc}')
    if saved and not sheet['missing']:
        _stem_clear_pending(name_stem)


def _stem_disk_urls(name_stem: str) -> dict:
    """URLs for stems already on disk. Without a stem sheet: {} if the vocal is missing."""
    sheet = _stem_manifest(name_stem)
    found = {}
    for kind_key in sorted({'vocal', 'instrumental', *sheet.get('stems', {})}):
        p = _stems_dir() / f'{name_stem}-{_stem_key(kind_key)}.mp3'
        if p.exists() and p.stat().st_size > 0:
            found[kind_key] = f'/canvas-data/stems/{p.name}'
    return found if found.get('vocal') or sheet.get('stems') else {}


def _stem_covered(name_stem: str, sep_type: str, stem: str) -> bool:
    """Is what is asked for already on disk? A two-stem split does not answer for a full one."""
    disk, sheet = _stem_disk_urls(name_stem), _stem_manifest(name_stem)
    if sep_type == 'separate_vocal':
        return bool(disk.get('vocal')) and (not sheet or bool(disk.get('instrumental')))
    if not disk or sheet.get('missing') or sep_type not in sheet.get('types', []):
        return False
    return sep_type == 'split_stem' or stem in sheet.get('advanced', [])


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


def _stem_write_pending(name_stem: str, task_id: str, sep_type: str, stem: str = '', replace: bool = False):
    try:
        Anchored(_CANVAS_ROOT, _stem_pending_path(name_stem)).write_text(json.dumps(
            {'task_id': task_id, 'ts': time.time(), 'type': sep_type, 'stem': stem,
             'replace': replace}))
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


def _find_stem_urls(obj, found: dict, ids: dict = None):
    """Walk a Suno payload for stem URLs (camelCase or snake_case). originData items
    add the provider's ids, and any stem that has no field of its own."""
    extras = []

    def walk(o):
        if isinstance(o, dict):
            url = o.get('audio_url') or o.get('audioUrl')
            group = o.get('stem_type_group_name') or o.get('stemTypeGroupName')
            if group and isinstance(url, str) and url.startswith('http'):
                extras.append((group, url, o.get('id')))
                return
            for k, v in o.items():
                kind = _STEM_FIELDS.get(k.lower().replace('_', ''))
                if isinstance(v, str) and v.startswith('http'):
                    if kind:
                        found[kind] = v
                else:
                    walk(v)
        elif isinstance(o, list):
            for item in o:
                walk(item)

    walk(obj)
    for group, url, stem_id in extras:
        key = next((k for k, u in found.items() if u == url), '') or _stem_key(group)
        if not key:
            continue
        found.setdefault(key, url)
        if stem_id and ids is not None:
            ids.setdefault(key, str(stem_id))


def _persist_stem_urls(urls: dict, name_stem: str, suno_only: bool = False, replace: bool = False) -> dict:
    """Download remote stem URLs into the stems dir. Returns local URLs saved."""
    stems_dir = _stems_dir()
    stems_dir.mkdir(parents=True, exist_ok=True)
    saved = {}
    for kind_key, url in urls.items():
        if not _is_safe_download_url(url) or not url.lower().startswith('https://'):
            continue
        p = stems_dir / f'{name_stem}-{_stem_key(kind_key)}.mp3'
        if replace or not p.exists():
            try:
                r = _safe_get(url, timeout=120, require_https=True, suno_only=suno_only)
                if r.status_code == 200 and 0 < len(r.content) <= SUNO_MAX_DOWNLOAD_BYTES:
                    if p.exists():       # an order made again on purpose: the earlier file is kept
                        rename_beneath(_CANVAS_ROOT, rel_under(_CANVAS_ROOT, p),
                                       rel_under(_CANVAS_ROOT, p.with_name(f'{p.stem}.before-{time.time_ns()}.mp3')))
                    Anchored(_CANVAS_ROOT, p).write_bytes(r.content)
                    logger.info(f'stems: downloaded {kind_key} → {p.name} ({len(r.content)} bytes)')
            except _HostRefused:
                raise
            except Exception as exc:
                logger.warning(f'stems: download failed ({kind_key}): {exc}')
                continue
        if p.exists() and p.stat().st_size > 0:
            saved[kind_key] = f'/canvas-data/stems/{p.name}'
    return saved


def _fetch_stems_once(task_id: str, name_stem: str) -> dict:
    """One record-info poll + persist attempt. No Flask objects — safe in threads.
    Returns {'status': 'complete'|'pending'|'failed', 'urls': {...}, 'error': str}."""
    disk = _stem_disk_urls(name_stem)
    # A running order for THIS task means the files on disk are from an earlier separation.
    if disk and not _stem_manifest(name_stem).get('missing') \
            and _stem_read_pending(name_stem).get('task_id') != task_id:
        return {'status': 'complete', 'urls': disk, 'cached': True}

    resp = http_requests.get(
        f'{SUNO_API_BASE}/api/v1/vocal-removal/record-info',
        headers=_suno_headers(), params={'taskId': task_id}, timeout=30)
    if resp.status_code != 200:
        return {'status': 'pending', 'error': f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'}
    data = resp.json().get('data') or {}

    urls, ids = {}, {}
    _find_stem_urls(data, urls, ids)
    finished = str(data.get('successFlag', '') or '').upper() == 'SUCCESS'
    if not (urls.get('vocal') or (finished and urls)):
        status = str(data.get('successFlag', '') or data.get('status', '')).upper()
        if status in ('CREATE_TASK_FAILED', 'GENERATE_AUDIO_FAILED', 'CALLBACK_EXCEPTION',
                      'SENSITIVE_WORD_ERROR', 'FAIL', 'FAILED'):
            _stem_clear_pending(name_stem)
            return {'status': 'failed', 'error': f'Stem separation failed: {status}'}
        return {'status': 'pending'}

    order = _stem_read_pending(name_stem)
    saved = _persist_stem_urls(urls, name_stem,
                               replace=bool(order.get('replace') and order.get('task_id') == task_id))
    _stem_note(name_stem, task_id, urls, saved, ids)
    if urls.get('vocal') and not saved.get('vocal'):
        return {'status': 'pending', 'error': 'stems ready upstream but the vocal download failed'}
    if set(urls) - set(saved):
        return {'status': 'pending', 'error': 'stems ready upstream but some downloads failed; poll again'}
    return {'status': 'complete', 'urls': _stem_disk_urls(name_stem)}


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

    # stemName only matters for split_stem_advanced (one of the names in the docs).
    stem_name = (_q('stem_name') or body.get('stem_name', '')).strip() or 'Lead Vocal'
    if stem_name not in _STEM_NAMES:
        raise _Bad(f'stem_name must be one of the Suno stem names, e.g. {", ".join(_STEM_NAMES[:12])}.')
    wanted_stem = _stem_key(stem_name) if sep_type == 'split_stem_advanced' else ''

    name_stem = _stem_name_for(src['filename'], task_id)
    try:
        _stems_dir().mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return jsonify({'action': 'error',
                        'response': f'Stems folder is not writable on the server ({exc}). '
                                    'Fix permissions on canvas-pages/_data/stems before separating (each attempt is billed).'})

    # Two equal orders at the same moment: the second waits here and then finds the first one's mark.
    with _side_order_lock:
        # Already separated → free, instant.
        again = _flag(_q, body, 'repeat')     # only on purpose: it is charged again
        if not again and _stem_covered(name_stem, sep_type, wanted_stem):
            disk = _stem_disk_urls(name_stem)
            return jsonify({'action': 'complete', 'task_id': 'cached', 'stems': disk,
                            'vocal_url': disk.get('vocal'), 'instrumental_url': disk.get('instrumental'),
                            'response': 'Stems already separated (cached).'})

        # A paid separation is already in flight → reuse it, don't buy another.
        pending = _stem_read_pending(name_stem)
        if pending:
            _spawn_stem_poller(pending['task_id'], name_stem)
            if (pending.get('type') or sep_type, pending.get('stem') or '') != (sep_type, wanted_stem):
                return jsonify({'action': 'error', 'code': 'stem_busy', 'task_id': pending['task_id'],
                                'response': f"A {pending.get('type')} of this song is still running. Fetch it with "
                                            'stem_result, then ask for this one. Nothing was ordered.'})
            return jsonify({'action': 'generating', 'task_id': pending['task_id'],
                            'kind': 'stem_separate', 'reused': True,
                            'response': 'Separation already in progress — resuming the existing task (not re-billed).'})

        request_body = {'taskId': task_id, 'audioId': audio_id, 'type': sep_type, 'stemName': stem_name}
        if SUNO_CALLBACK_URL:
            request_body['callBackUrl'] = SUNO_CALLBACK_URL

        def _on_task_id(new_task_id):
            _stem_write_pending(name_stem, new_task_id, sep_type, wanted_stem, again)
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
            return jsonify({'action': 'complete', 'task_id': task_id, 'stems': disk,
                            'vocal_url': disk.get('vocal'), 'instrumental_url': disk.get('instrumental'),
                            'response': 'Stems ready (cached).'})
        return jsonify({'action': 'error', 'response': 'No cached stems found for this track.'})

    try:
        res = _fetch_stems_once(task_id, name_stem)
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})

    if res['status'] == 'complete':
        urls = res['urls']
        return jsonify({'action': 'complete', 'task_id': task_id, 'stems': urls,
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

    if not (0 <= vocal_start < vocal_end):
        return jsonify({'action': 'error', 'response': 'vocalEnd must be greater than vocalStart (both 0 or more).'})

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
        if language not in _VOICE_LANGUAGES:
            raise _Bad(f'language must be one of: {", ".join(_VOICE_LANGUAGES)}.')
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
    if skill not in _SINGER_LEVELS:
        raise _Bad(f'singerSkillLevel must be one of: {", ".join(_SINGER_LEVELS)}.')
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
    own = _p(_q, body, 'file')
    if not (file_url or own):
        return jsonify({'action': 'error', 'response': 'Need a fileUrl to host, or file (one of your own).'})
    upload_path = (_q('uploadPath') or body.get('uploadPath')
                   or _q('upload_path') or body.get('upload_path', '')).strip() or 'uploads'
    file_name = (_q('fileName') or body.get('fileName') or _q('file_name') or body.get('file_name', '')).strip()

    upload_path = upload_path.strip('/')     # the docs: no leading or trailing slash
    if '..' in upload_path:
        raise _Bad('uploadPath must not contain "..".')
    request_body = {'fileUrl': file_url, 'uploadPath': upload_path}
    if file_name:
        request_body['fileName'] = file_name

    logger.info(f'Suno file_upload: path={upload_path} source={(own or file_url)[:80]}')
    try:
        resp = _upload_own_file(own, upload_path) if own else http_requests.post(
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
# The rest of the Suno API (2026-12-27): upload_extend, mashup, speech,
# voice_regenerate, song_kit, and the "side results" made FROM a song:
# cover pictures, recovered links, dry (effects removed) audio and MIDI.
# Written from the docs.sunoapi.org pages of that day. Run for real since, except
# upload_extend, mashup and voice_regenerate: those met only a stub server.
# ---------------------------------------------------------------------------

_SOUND_KEYS = ('Any',) + tuple(n + m for m in ('m', '') for n in
                               ('C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'))
_VOICE_LANGUAGES = ('en', 'zh', 'es', 'fr', 'pt', 'de', 'ja', 'ko', 'hi', 'ru')
_SINGER_LEVELS = ('beginner', 'intermediate', 'advanced', 'professional')
_STEM_NAMES = tuple((
    'Lead Vocal|Drum Kit|Kick|Snare|Risers|Bass|Backing Vocals|Piano|Electric Guitar|Percussion|'
    'String Section|Synth|Acoustic Guitar|Sound Effects|Synth Pad|Synth Bass|Guitar|Brass Section|Organ|'
    'Electronic Drum Kit|Lead Electric Guitar|Synth Keys|Rhythm Electric Guitar|Electric Piano|Upright Bass|'
    'Keyboards|Distorted Electric Guitar|Synth Strings|Synth Lead|Woodwinds|Rhythm Acoustic Guitar|Flute|Harp|'
    'Tambourine|Trumpet|Arpeggiator|Accordion|Fiddle|Pedal Steel Guitar|Synth Voice|Violin|Digital Piano|'
    'Synth Brass|Mandolin|Choir|Banjo|Bells|Clarinet|Tenor Saxophone|Trombone|Shaker|French Horn|Glockenspiel|'
    'Electric Bass|Cello|Timpani|Harmonica|Marimba|Vibraphone|Lap Steel Guitar|Saxophone|Orchestra|Horns|'
    'Cymbals|Hand Clap|Oboe|Celesta|Congas|Drone|Alto Saxophone|Double Bass|Ukulele|Harpsichord|'
    'Baritone Saxophone|Xylophone|Tuba|Bass Guitar|Whistle|Lead Guitar|Rhodes|808|Bongos|Bassoon|Cowbell|'
    'Viola|Sitar|Steel Drums|Piccolo|Theremin|Bagpipes|Hi-Hat|Music Box|Melodica|Tabla|Koto|Djembe|Taiko|'
    'Didgeridoo').split('|'))


class _Bad(ValueError):
    """A request the docs would not accept. Raised before anything is sent or paid."""


def _p(_q, body: dict, *names) -> str:
    """The first of these parameters that was sent, as trimmed text ('' when none)."""
    for name in names:
        value = body.get(name)
        if value is None or value == '':
            value = _q(name)
        if value is None or value == '':
            continue
        if not isinstance(value, (str, int, float)):
            raise _Bad(f'{name} must be plain text or a number.')
        value = str(value).strip()
        if value:
            return value
    return ''


def _flag(_q, body: dict, *names) -> bool:
    return _p(_q, body, *names).lower() in ('true', '1', 'yes')


def _number(_q, body: dict, names, low, high, whole=False):
    raw = _p(_q, body, *names)
    if not raw:
        return None
    try:
        value = int(raw) if whole else float(raw)
    except ValueError:
        raise _Bad(f'{names[0]} must be a {"whole number" if whole else "number"}.')
    if not (low <= value <= high):     # also refuses nan
        raise _Bad(f'{names[0]} must be between {low} and {high}.')
    return value


def _one_of(_q, body: dict, names, allowed, default=''):
    value = _p(_q, body, *names) or default
    if value and value not in allowed:
        raise _Bad(f'{names[0]} must be one of: {", ".join(allowed)}.')
    return value


def _text(_q, body: dict, names, limit: int) -> str:
    value = _p(_q, body, *names)
    if len(value) > limit:
        raise _Bad(f'{names[0]} is {len(value)} characters; the limit is {limit}.')
    return value


def _limits(model: str):
    """(lyrics, style) character limits of a model."""
    return (3000, 200) if model == 'V4' else (5000, 1000)


def _fits(name: str, value: str, limit: int) -> str:
    if len(value) > limit:
        raise _Bad(f'{name} is {len(value)} characters; the limit is {limit}.')
    return value


def _url_list(_q, body: dict, names, most: int = 0) -> list:
    given = next((body.get(n) or _q(n) for n in names if body.get(n) or _q(n)), None)
    if given is None:
        return []
    if isinstance(given, str):
        given = [x.strip() for x in given.split(',') if x.strip()]
    if not (isinstance(given, list) and all(isinstance(x, str) and re.match(r'^https?://', x) for x in given)):
        raise _Bad(f'{names[0]} must be a list of http(s) URLs.')
    if most and len(given) > most:
        raise _Bad(f'{names[0]} takes at most {most}.')
    return given


def _own_name(name: str) -> str:
    """A bare file name, never a path."""
    if name and (name != os.path.basename(name) or '\\' in name or name.startswith('.')
                 or any(ord(c) < 32 for c in name)):
        raise _Bad('filename must be the plain name of a song, not a path.')
    return name


def _need_callback() -> str:
    if not SUNO_CALLBACK_URL:
        raise _Bad('Suno requires a callback address for this: set DOMAIN or SUNO_CALLBACK_URL.')
    return SUNO_CALLBACK_URL


def _source_url(name_or_url: str) -> str:
    """A public URL Suno can fetch: an http(s) URL as given, or one of this tenant's songs."""
    if re.match(r'^https?://', name_or_url):
        return name_or_url
    name = _own_name(name_or_url)
    if not (GENERATED_MUSIC_DIR / name).is_file():
        raise _Bad(f'No song named {name!r} in generated_music.')
    if not _PUBLIC_BASE_URL:
        raise _Bad('No public address for this server: set PUBLIC_BASE_URL/DOMAIN or pass a URL.')
    return f'{_PUBLIC_BASE_URL}/generated_music/{quote(name)}'


def _weights(_q, body: dict, request_body: dict) -> None:
    """The optional controls the upload_extend and mashup pages share."""
    gender = _one_of(_q, body, ('vocal_gender', 'vocalGender'), ('m', 'f'))
    if gender:
        request_body['vocalGender'] = gender
    for snake, camel in (('style_weight', 'styleWeight'), ('weirdness', 'weirdnessConstraint'),
                         ('audio_weight', 'audioWeight')):
        value = _number(_q, body, (snake, camel), 0, 1)
        if value is not None:
            request_body[camel] = value
    variety = _number(_q, body, ('variety',), 0, 4, whole=True)
    if variety is not None:
        request_body['variety'] = variety
    persona = _p(_q, body, 'persona_id', 'personaId')
    if persona:
        request_body['personaId'] = persona
        request_body['personaModel'] = _one_of(_q, body, ('persona_model', 'personaModel'),
                                               ('style_persona', 'voice_persona'), 'style_persona')
    if _flag(_q, body, 'max_mode', 'maxMode'):     # the docs: costs twice the credits
        request_body['maxMode'] = True


def _words(_q, body: dict, request_body: dict, model: str, title_limit: int) -> None:
    """Lyrics (sent as `prompt`, so the name filter reads them), style, title, negative tags."""
    lyrics = _text(_q, body, ('lyrics', 'prompt'), 3000 if model == 'V4' else 5000)
    style = _text(_q, body, ('style',), 200 if model == 'V4' else 1000)
    title = _text(_q, body, ('title',), title_limit)
    for key, value in (('prompt', lyrics), ('style', style), ('title', title),
                       ('negativeTags', _p(_q, body, 'negative_tags', 'negativeTags'))):
        if value:
            request_body[key] = value


def _already_cooking(kind: str, request_body: dict, repeat: bool):
    """The same order still being made is handed back, not bought again. -> (digest, response)."""
    digest = suno_guard.request_fingerprint(kind, request_body)
    if not repeat:
        for job_id, job in list(suno_jobs.items()):
            if job.get('order') == digest and job.get('status') == 'generating' \
                    and time.time() - job.get('created_at', 0) < ACTIVE_JOB_MAX_AGE_S:
                return digest, jsonify({'action': 'generating', 'job_id': job_id, 'reused': True,
                                        'task_id': job.get('task_id', ''), 'kind': kind,
                                        'response': 'The same order is already being made (not bought again). '
                                                    'Send repeat=true for another take.'})
    return digest, None


def _action_upload_extend(_q, body: dict):
    """POST /api/v1/generate/upload-extend: lengthen audio that did not come from Suno."""
    source = _p(_q, body, 'song_url', 'uploadUrl', 'filename')
    if not source:
        raise _Bad('Need filename (a song of yours) or song_url (a hosted audio file, up to 8 minutes).')
    model = _one_of(_q, body, ('model',), _ALL_MODELS, SUNO_DEFAULT_MODEL)
    request_body = {'uploadUrl': _source_url(source), 'model': model,
                    'instrumental': _flag(_q, body, 'instrumental'), 'callBackUrl': _need_callback()}
    _words(_q, body, request_body, model, 100)
    at = _number(_q, body, ('continue_at', 'continueAt'), 0, 480)
    if at is not None:
        length = (_load_generated_metadata().get(source) or {}).get('duration_seconds') or 0
        if at <= 0 or (length and at >= length):
            raise _Bad(f'continue_at must be above 0 and below the length of the audio ({length or 480} s).')
        request_body['continueAt'] = at
    _weights(_q, body, request_body)
    with _side_order_lock:
        digest, running = _already_cooking('upload_extend', request_body, _flag(_q, body, 'repeat'))
        if running is not None:
            return running
        title = request_body.get('title') or 'Extended Track'
        return _submit_suno_job('/api/v1/generate/upload-extend', request_body, 'upload_extend',
                                job_extra={'title': title, 'order': digest}, op='upload_extend',
                                response_msg=f"Extending into '{title}': check action=status in about 60s.")


def _action_mashup(_q, body: dict):
    """POST /api/v1/generate/mashup: one new song out of exactly two pieces of audio."""
    given = body.get('filenames') or body.get('song_urls') or body.get('uploadUrlList') \
        or _q('filenames') or _q('song_urls')
    if isinstance(given, str):
        given = [x.strip() for x in given.split(',')]
    if not (isinstance(given, list) and len(given) == 2 and all(isinstance(x, str) and x for x in given)):
        raise _Bad('Mashup needs exactly two sources: filenames (or song_urls) as a list of two.')
    model = _one_of(_q, body, ('model',), _ALL_MODELS, SUNO_DEFAULT_MODEL)
    request_body = {'uploadUrlList': [_source_url(x) for x in given], 'model': model,
                    'callBackUrl': _need_callback()}
    _words(_q, body, request_body, model, 80)
    duration = _number(_q, body, ('duration',), 10, 360, whole=True)
    if duration is not None:
        if model not in _CURRENT_MODELS + ('V5_5',):
            raise _Bad('duration only works with V5_5 and the V6 models.')
        request_body['duration'] = duration
    _weights(_q, body, request_body)
    with _side_order_lock:
        digest, running = _already_cooking('mashup', request_body, _flag(_q, body, 'repeat'))
        if running is not None:
            return running
        title = request_body.get('title') or 'Mashup'
        return _submit_suno_job('/api/v1/generate/mashup', request_body, 'mashup',
                                job_extra={'title': title, 'order': digest}, op='mashup',
                                response_msg=f"Mixing '{title}': check action=status in about 60s.")


def _answer(resp):
    """-> (body, '') for a good provider answer, else (body, what went wrong)."""
    if resp.status_code != 200:
        return {}, f'Suno API HTTP {resp.status_code}: {resp.text[:200]}'
    try:
        data = resp.json()
        code = data.get('code')
    except (ValueError, AttributeError):
        return {}, 'Suno API gave an unreadable answer.'
    return data, '' if code == 200 else f"Suno API error: {data.get('msg', 'Unknown error')}"


def _action_voice_regenerate(_q, body: dict):
    """POST /api/v1/voice/regenerate: a new check phrase for a voice_validate task.
    The callback field really is spelled calBackUrl on this endpoint."""
    task_id = _p(_q, body, 'task_id', 'taskId')
    if not task_id:
        raise _Bad('Need the task_id from action=voice_validate.')
    try:
        resp = http_requests.post(f'{SUNO_API_BASE}/api/v1/voice/regenerate', headers=_suno_headers(),
                                  json={'taskId': task_id, 'calBackUrl': _need_callback()}, timeout=30)
    except http_requests.RequestException as exc:
        return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})
    data, problem = _answer(resp)
    if problem:
        return jsonify({'action': 'error', 'response': problem})
    _provider_receipt('voice_regenerate')
    return jsonify({'action': 'voice_regenerate', 'data': data.get('data') or {},
                    'response': 'New phrase asked for: poll action=voice_validate_info. Only the person '
                                'whose voice it is may sing it, freshly recorded.'})


# --- side results ----------------------------------------------------------
# One record per order in generated_music/kit/: what was asked, for which song, the
# provider task and the files saved. It is what stops a second payment (also after a
# restart) and what song_kit reads.

_SIDE = {
    'cover_image': {'order': '/api/v1/suno/cover/generate', 'record': '/api/v1/suno/cover/record-info',
                    'param': 'taskId', 'subdir': 'covers', 'noun': 'cover pictures'},
    'recover_audio': {'order': '/api/v1/suno/recovery', 'record': '/api/v1/suno/recovery/record-info',
                      'param': 'task_id', 'subdir': 'recovered', 'noun': 'recovered audio'},
    'remove_fx': {'order': '/api/v1/remove-fx/generate', 'record': '/api/v1/remove-fx/record-info',
                  'param': 'taskId', 'subdir': 'removefx', 'noun': 'dry audio'},
    'midi': {'order': '/api/v1/midi/generate', 'record': '/api/v1/midi/record-info',
             'param': 'taskId', 'subdir': 'midi', 'noun': 'MIDI notes'},
    'speech': {'order': '/api/v1/generate/speech', 'record': '/api/v1/generate/record-info',
               'param': 'taskId', 'subdir': 'speech', 'noun': 'speech'},
}
# This lock holds within one process, and the app runs one; with several workers it would have to be a lock on disk.
_side_order_lock = threading.Lock()     # check + order: one at a time (side results, stems, upload_extend, mashup)
_side_save_lock = threading.RLock()     # check the task + save its files: one at a time
_side_pollers: set = set()
_SIDE_POLL_SECONDS = 10
_SIDE_POLL_DEADLINE = 15 * 60


def _kit_dir() -> Path:
    return GENERATED_MUSIC_DIR / 'kit'


def _side_write(rec: dict) -> None:
    _kit_dir().mkdir(parents=True, exist_ok=True)
    Anchored(GENERATED_MUSIC_DIR, _kit_dir() / f"{rec['id']}.json").atomic_write_text(json.dumps(rec, indent=2))


def _side_records() -> list:
    """Every record, oldest first. A bad file is skipped."""
    out = []
    for path in sorted(_kit_dir().glob('*.json')) if _kit_dir().is_dir() else []:
        try:
            rec = json.loads(Anchored(GENERATED_MUSIC_DIR, path).read_text(max_bytes=1024 * 1024))
            if isinstance(rec, dict) and rec.get('id') and rec.get('op') in _SIDE:
                out.append(rec)
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda r: r.get('created', 0))


def _side_of_task(task_id: str):
    return next((r for r in reversed(_side_records()) if task_id and r.get('task_id') == task_id), None)


def _files_there(rec: dict) -> bool:
    files = rec.get('files') or []
    return bool(files) and all((GENERATED_MUSIC_DIR / _SIDE[rec['op']]['subdir'] / f['name']).is_file()
                               for f in files)


def _file_urls(rec: dict) -> list:
    sub = _SIDE[rec['op']]['subdir']
    return [dict(f, url=f"/generated_music/{sub}/{f['name']}") for f in rec.get('files') or []
            if (GENERATED_MUSIC_DIR / sub / f['name']).is_file()]


def _side_parse(op: str, answer: dict):
    """A record-info answer -> ('pending'|'failed'|'done', payload, reason), per the docs page of each."""
    data = answer.get('data')
    code = answer.get('code')
    if op == 'recover_audio':        # 201 running, 200 at least one recovered, 500 none
        if code == 200 and isinstance(data, list):
            good = [i for i in data if isinstance(i, dict) and i.get('status') == 'success' and i.get('audio_url')]
            return ('done', good, '') if good else ('failed', None, 'no track could be recovered')
        if code == 500:
            why = '; '.join(sorted({str(i.get('error')) for i in data or [] if isinstance(i, dict)}))
            return 'failed', None, why or str(answer.get('msg'))
        return 'pending', None, ''
    if code != 200 or not isinstance(data, dict):
        return 'pending', None, ''
    reason = str(data.get('errorMessage') or '')
    if op in ('cover_image', 'midi'):
        flag = data.get('successFlag')
        if flag in ((3,) if op == 'cover_image' else (2, 3)):
            return 'failed', None, reason or f'flag {flag}'
        if flag != 1:
            return 'pending', None, ''
        if op == 'midi':
            midi = data.get('midiData')
            return ('done', midi, '') if midi else ('pending', None, '')
        images = (data.get('response') or {}).get('images') or []
        return ('done', images, '') if images else ('pending', None, '')
    if op == 'remove_fx':
        flag = str(data.get('successFlag') or '').upper()
        tracks = [t for t in (data.get('response') or {}).get('originData') or []
                  if isinstance(t, dict) and t.get('audio_url')]
    else:                            # speech: the music record-info shape
        flag = str(data.get('status') or '').upper()
        tracks = [t for t in (data.get('response') or {}).get('sunoData') or []
                  if isinstance(t, dict) and (t.get('audioUrl') or t.get('audio_url'))]
    if flag in _SONG_FAILED_STATES:
        return 'failed', None, reason or flag
    if flag in ('SUCCESS', 'CALLBACK_EXCEPTION') and tracks:
        return 'done', tracks, ''
    return 'pending', None, ''


def _side_name(rec: dict, part: str, ext: str) -> str:
    src = (rec.get('source') or {}).get('filename') or ''
    base = _slugify_title(Path(src).stem) if src else rec['op'].replace('_', '-')
    return f"{base}-{_process_tid(rec['task_id'])}-{part}{ext}"


def _side_save(rec: dict, payload) -> bool:
    """Put the finished result on disk. True only when every file of it is there."""
    op = rec['op']
    sub = _SIDE[op]['subdir']
    folder = GENERATED_MUSIC_DIR / sub
    folder.mkdir(parents=True, exist_ok=True)
    have = {f['part']: f for f in rec.get('files') or [] if (folder / f['name']).is_file()}
    wanted = []
    if op == 'midi':
        wanted = [('notes', None, '.json', {})]
    else:
        for n, item in enumerate(payload, 1):
            if op == 'cover_image':
                ext = Path(urlparse(str(item)).path).suffix.lower()
                wanted.append((str(n), str(item), ext if ext in ('.png', '.jpg', '.jpeg', '.webp') else '.jpg', {}))
            else:
                url = item.get('audio_url') or item.get('audioUrl')
                extra = {'audio_id': str(item.get('id') or ''), 'title': str(item.get('title') or ''),
                         'duration': item.get('duration') or 0}
                wanted.append((str(n), url, '.mp3', extra))
    for part, url, ext, extra in wanted:
        if part in have:
            continue
        name = _side_name(rec, part, ext)
        if url is None:
            data = json.dumps(payload).encode()
            used = _songs().add_file(GENERATED_MUSIC_DIR, f'{sub}/{name}', lambda out: out.write(data),
                                     paid=True, expected=len(data))
        else:
            # A name already taken belongs to another result: never reused, never written over.
            stem, i = name[:-len(ext)], 2
            while (folder / name).exists():
                name, i = f'{stem}-{i}{ext}', i + 1
            saved = _download_capped(str(url), folder / name, require_https=True)
            used = saved.name if saved else None
        if used:
            have[part] = dict(extra, part=part, name=used)
    rec['files'] = [have[w[0]] for w in wanted if w[0] in have]
    return bool(wanted) and len(rec['files']) == len(wanted)


def _side_refresh(rec: dict) -> dict:
    """Ask the provider once (free) and save what is ready. Returns the record. Never raises."""
    spec = _SIDE[rec['op']]
    with _side_save_lock:
        current = next((r for r in _side_records() if r['id'] == rec['id']), rec)
        if not current.get('task_id') or (current.get('state') == 'complete' and _files_there(current)):
            return current
        try:
            resp = http_requests.get(f"{SUNO_API_BASE}{spec['record']}",
                                     headers={'Authorization': f'Bearer {SUNO_API_KEY}'},
                                     params={spec['param']: current['task_id']}, timeout=15)
            if resp.status_code != 200:
                return current
            state, payload, reason = _side_parse(current['op'], resp.json())
            if state == 'done':
                if _side_save(current, payload):
                    current['state'] = 'complete'
                    _task_log('result', op=current['op'], task_id=current['task_id'])
            elif state == 'failed' and current.get('state') != 'complete':
                current.update(state='failed', error=reason[:300])
                _task_log('failed', op=current['op'], task_id=current['task_id'], reason=reason[:300])
                _give_back(current['task_id'])
            _side_write(current)
        except Exception as exc:
            logger.warning(f"Suno {current['op']} check failed: {type(exc).__name__}: {exc}")
        return current


def _spawn_side_poller(rec: dict) -> None:
    """The server fetches the paid result itself; no page has to stay open."""
    with _side_save_lock:
        if rec['id'] in _side_pollers:
            return
        _side_pollers.add(rec['id'])

    def _run():
        try:
            deadline = time.time() + _SIDE_POLL_DEADLINE
            while time.time() < deadline:
                time.sleep(_SIDE_POLL_SECONDS)
                if _side_refresh(rec).get('state') in ('complete', 'failed'):
                    return
        finally:
            _side_pollers.discard(rec['id'])

    threading.Thread(target=_run, name=f"suno-{rec['op']}", daemon=True).start()


def _side_job(rec: dict) -> str:
    """A job_id for action=status (made again after a restart)."""
    job_id = next((j for j, job in list(suno_jobs.items()) if job.get('record') == rec['id']), '')
    if not job_id:
        job_id = str(uuid.uuid4())
        suno_jobs[job_id] = {'status': 'generating', 'kind': rec['op'], 'record': rec['id'],
                             'title': _SIDE[rec['op']]['noun'], 'task_id': rec.get('task_id', ''),
                             'created_at': time.time(), 'process_only': True}
    return job_id


def _side_response(rec: dict, **extra):
    op, noun = rec['op'], _SIDE[rec['op']]['noun']
    out = {'kind': op, 'task_id': rec.get('task_id', ''), 'job_id': _side_job(rec), **extra}
    job = suno_jobs[out['job_id']]
    if rec.get('state') == 'complete' and _files_there(rec):
        job['status'] = 'complete'
        out.update(action='complete', status='complete', files=_file_urls(rec),
                   response=f'The {noun} is saved.')
        out['url'] = out['files'][0]['url']
    elif rec.get('state') == 'failed':
        job['status'] = 'failed'
        out.update(action='failed', status='failed', reason=rec.get('error', ''),
                   response=f"Suno couldn't make the {noun}: {rec.get('error', '')}")
    else:
        out.update(action='generating', status='generating',
                   response=f'Still working on the {noun}. Poll action=status with this job_id.')
    return jsonify(out)


def _side_status(job: dict):
    rec = next((r for r in _side_records() if r['id'] == job['record']), None)
    if rec is None:
        return jsonify({'action': 'status', 'status': 'not_found', 'response': "Can't find that job."})
    return _side_response(_side_refresh(rec))


def _side_order(op: str, request_body: dict, source: dict, repeat: bool, text: str = ''):
    """Order a side result once. The same order again gets the saved files or the running task."""
    request_body = dict(request_body, callBackUrl=_need_callback())
    key = suno_guard.request_fingerprint(op, request_body)
    body = (request.get_json(silent=True) or {}) if request.method == 'POST' else {}
    with _side_order_lock:
        old = next((r for r in reversed(_side_records()) if r['op'] == op and r.get('key') == key), None)
        if old and not repeat:
            old = _side_refresh(old)
            if old.get('state') == 'complete':
                if _files_there(old):
                    return _side_response(old, cached=True)
                return jsonify({'action': 'error', 'code': 'files_gone',
                                'response': 'This was made before, its files are gone and could not be fetched '
                                            'again. Send repeat=true to pay for it again.'})
            if old.get('state') == 'pending':
                _spawn_side_poller(old)
                return _side_response(old, reused=True)
            if old.get('state') in ('sending', 'unclear'):
                return jsonify({'action': 'error', 'code': 'order_unclear',
                                'response': 'An earlier order of exactly this got no clear answer and may have '
                                            'been charged. Send repeat=true to order it again.'})
        refusal, fp = _spend_guard(op, text or key, op, body, fields=request_body)
        if refusal is not None:
            return refusal
        rec = {'id': f'{op}-{key}-{uuid.uuid4().hex[:8]}', 'op': op, 'key': key, 'state': 'sending',
               'created': time.time(), 'source': source, 'task_id': '', 'files': []}
        try:
            _side_write(rec)     # written first: with no record there is no way to stop a second payment
        except OSError as exc:
            return jsonify({'action': 'error', 'response': f'Cannot write the order record ({exc}); '
                                                           'nothing was ordered.'})
        try:
            resp = _post_song(f"{SUNO_API_BASE}{_SIDE[op]['order']}", headers=_suno_headers(),
                              json=request_body, timeout=30)
        except http_requests.RequestException as exc:
            rec['state'] = 'failed' if _never_connected(exc) else 'unclear'
            _side_write(rec)
            return jsonify({'action': 'error', 'response': f"Couldn't reach Suno API: {exc}"})
        data, problem = _answer(resp)
        inner = data.get('data') if isinstance(data.get('data'), dict) else {}
        task_id = inner.get('taskId') or inner.get('task_id') or ''
        # docs (cover): a second request for the same song answers 400/409 with the existing taskId
        existing = bool(op == 'cover_image' and data.get('code') in (400, 409) and task_id)
        if (problem and not existing) or not (isinstance(task_id, str) and _TASK_ID_RE.match(task_id)):
            rec.update(state='failed' if problem and _clearly_refused(resp) else 'unclear',
                       error=problem[:300])
            _side_write(rec)
            return jsonify({'action': 'error', 'response': problem or 'Suno API returned no task id.'})
        rec.update(state='pending', task_id=task_id)
        _side_write(rec)
        if not existing:
            _provider_receipt(op)
            # Also tells the callback that the task is ours.
            _task_log('submitted', op=op, task_id=task_id, src_task_id=source.get('task_id', ''),
                      src_audio_id=source.get('audio_id', ''), fp=fp)
    if existing:
        rec = _side_refresh(rec)
    if rec.get('state') == 'pending':
        _spawn_side_poller(rec)
    return _side_response(rec, estimated_seconds=60)


def _side_info(op: str, _q, body: dict):
    """The *_info actions: by task_id, or by the song. Only orders this tenant made."""
    task_id = _p(_q, body, 'task_id', 'taskId')
    filename = _own_name(_p(_q, body, 'filename'))
    if not (task_id or filename):
        raise _Bad('Need task_id, or filename of the song it was made from.')
    rec = next((r for r in reversed(_side_records()) if r['op'] == op and
                (r.get('task_id') == task_id if task_id else (r.get('source') or {}).get('filename') == filename)),
               None)
    if rec is None:
        return jsonify({'action': 'error', 'response': f'No {_SIDE[op]["noun"]} was ordered for that here.'})
    return _side_response(_side_refresh(rec))


def _song_source(_q, body: dict) -> dict:
    _own_name(_p(_q, body, 'filename'))
    src = _resolve_song(_q, body)
    return {k: src[k] for k in ('filename', 'audio_id', 'task_id')}


def _own_task(task_id: str) -> bool:
    """One API key can serve several installs: only a task made here may be used."""
    return bool(task_id) and (_task_was_submitted(task_id) or any(
        isinstance(m, dict) and m.get('task_id') == task_id for m in _load_generated_metadata().values()))


def _whole_song_task(_q, body: dict, what: str) -> dict:
    source = _song_source(_q, body)
    if not _own_task(source['task_id']):
        raise _Bad(f'{what} needs a song made here with a known Suno task id (filename or task_id).')
    return source


def _action_cover_image(_q, body: dict):
    source = _whole_song_task(_q, body, 'A cover picture')
    # One per music task (both clips share it), so the order does not name the clip.
    return _side_order('cover_image', {'taskId': source['task_id']}, source, _flag(_q, body, 'repeat'))


def _action_recover_audio(_q, body: dict):
    source = _whole_song_task(_q, body, 'Audio recovery')
    return _side_order('recover_audio', {'sunoTaskId': source['task_id']}, source, _flag(_q, body, 'repeat'))


def _separation_of(source: dict, stem: str):
    """(vocal-separation task id, stem audio id) for a song, from what was saved."""
    name = _stem_name_for(source['filename'], '') if source['filename'] else ''
    sheet = _stem_manifest(name) if name else {}
    if stem:
        hit = (sheet.get('stems') or {}).get(_stem_key(stem))
        if not (hit and hit.get('id')):
            raise _Bad(f'No separated stem {stem!r} with a known id for this song; run stem_separate first. '
                       f'Known: {", ".join(sorted(sheet.get("stems") or {})) or "none"}.')
        return hit['task_id'], hit['id']
    if sheet.get('separations'):
        return sheet['separations'][-1], ''
    try:                              # stems made before the sheet existed: the task log knows the task
        log = Anchored(GENERATED_MUSIC_DIR, GENERATED_MUSIC_DIR / 'suno-task-log.jsonl').read_text()
    except OSError:
        log = ''
    found = ''
    for line in log.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('op') == 'stem_separate' and source['audio_id'] \
                and row.get('src_audio_id') == source['audio_id']:
            found = row.get('task_id') or found
    return found, ''


def _action_midi(_q, body: dict):
    """POST /api/v1/midi/generate. Works on a vocal-separation task, not on a song task."""
    given = _p(_q, body, 'task_id', 'taskId')        # here: the SEPARATION task
    filename = _own_name(_p(_q, body, 'filename'))
    audio_id = _p(_q, body, 'stem_audio_id')
    source = {'filename': filename, 'audio_id': '', 'task_id': ''}
    if filename:
        meta = _load_generated_metadata().get(filename) or {}
        source.update(audio_id=meta.get('suno_id', ''), task_id=meta.get('task_id', ''))
    if given:
        task_id = given
    elif filename:
        task_id, stem_id = _separation_of(source, _p(_q, body, 'stem'))
        audio_id = audio_id or stem_id
    else:
        task_id = ''
    if not (task_id and _task_was_submitted(task_id)):
        raise _Bad('MIDI needs a finished stem separation made here: run action=stem_separate first.')
    request_body = {'taskId': task_id}
    if audio_id:
        request_body['audioId'] = audio_id
    return _side_order('midi', request_body, source, _flag(_q, body, 'repeat'))


def _action_remove_fx(_q, body: dict):
    """POST /api/v1/remove-fx/generate: audio_url alone, or taskId + audioId."""
    source = _song_source(_q, body)
    url = _p(_q, body, 'audio_url', 'audioUrl', 'song_url')
    stem = _p(_q, body, 'stem')
    if url:
        if not re.match(r'^https?://', url):
            raise _Bad('audio_url must be an http(s) URL.')
        request_body = {'audioUrl': url}
    elif stem:
        task_id, audio_id = _separation_of(source, stem)
        request_body = {'taskId': task_id, 'audioId': audio_id}
    elif source['task_id'] and source['audio_id']:
        if not _own_task(source['task_id']):
            raise _Bad('That task was not made here.')
        request_body = {'taskId': source['task_id'], 'audioId': source['audio_id']}
    elif source['filename']:
        request_body = {'audioUrl': _source_url(source['filename'])}
    else:
        raise _Bad('Need filename (optionally with stem), task_id + audio_id, or audio_url.')
    return _side_order('remove_fx', request_body, source, _flag(_q, body, 'repeat'))


def _action_speech(_q, body: dict):
    """POST /api/v1/generate/speech. Simple: prompt. Advanced: script (+ tone etc). Not a fixed voice."""
    script = _text(_q, body, ('script',), 5000)
    custom = bool(script) or _flag(_q, body, 'custom_mode', 'customMode')
    extras = [k for k in ('tone', 'variety', 'vocal_gender', 'vocalGender', 'background_music',
                          'backgroundMusic') if _p(_q, body, k)]
    model = _one_of(_q, body, ('model',), _CURRENT_MODELS, 'V6_MINI')
    request_body = {'customMode': custom, 'model': model}
    if custom:
        if not script or _p(_q, body, 'prompt'):
            raise _Bad('Advanced speech takes script (the words to speak) and no prompt.')
        request_body['script'] = script
        tone = _text(_q, body, ('tone',), 1000)
        if tone:
            request_body['tone'] = tone
        variety = _number(_q, body, ('variety',), 0, 4, whole=True)
        if variety is not None:
            request_body['variety'] = variety
        gender = _one_of(_q, body, ('vocal_gender', 'vocalGender'), ('f', 'm'))
        if gender:
            request_body['vocalGender'] = gender
        if _p(_q, body, 'background_music', 'backgroundMusic'):
            request_body['backgroundMusic'] = _flag(_q, body, 'background_music', 'backgroundMusic')
    else:
        prompt = _text(_q, body, ('prompt',), 3000)
        if not prompt:
            raise _Bad('Need prompt (a one-line scene, Suno writes the words) or script (the words).')
        if extras:
            raise _Bad(f'{", ".join(extras)} only work with script.')
        request_body['prompt'] = prompt
    # The script is spoken word for word, so the artist-name filter leaves it alone.
    cleaned, _ = sanitize_suno_payload({k: request_body[k] for k in ('prompt', 'tone') if k in request_body},
                                       fallback_fields=('prompt', 'tone'))
    request_body.update(cleaned)
    source = _song_source(_q, body)        # optional: the song this talk belongs to
    return _side_order('speech', request_body, source, _flag(_q, body, 'repeat'),
                       text=request_body.get('script') or request_body.get('prompt', ''))


# --- song_kit --------------------------------------------------------------

def _timed_lyrics(filename: str, audio_id: str):
    """The saved word timings, read only. None when none were ever fetched."""
    out = {}
    try:
        path = suno_lyrics.cache_path(filename)
        if path.is_file():
            sheet = json.loads(Anchored(_CANVAS_ROOT, path).read_text(max_bytes=8 * 1024 * 1024))
            if sheet.get('lines'):
                out.update(lines=sheet['lines'], source=sheet.get('source'), offset=sheet.get('offset', 0),
                           url=f'/api/canvas/data/singalong/{path.name}')
        words = suno_lyrics.load_aligned(audio_id) if audio_id else None
        if words:
            out['words'] = words
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning(f'song_kit: saved lyrics of {filename} unreadable: {type(exc).__name__}')
    return out or None


def _cue_sheet(filename: str, size: int):
    """The cue sheet of exactly this audio file, else None."""
    path = song_cues.CUES_DIR / f'cues-{song_cues.slugify(filename)}.json'
    if song_cues._src_bytes(path) != size:
        return None
    try:
        sheet = json.loads(Anchored(_CANVAS_ROOT, path).read_text(max_bytes=64 * 1024))
    except (OSError, ValueError):
        return None
    return {'url': f'/api/canvas/data/song-cues/{path.name}', 'sheet': sheet}


def _existing_song_extra(kind: str, filename: str) -> str:
    """The WAV or video made from this song (named after it by _save_process_result), else ''."""
    folder, ext = _process_dir(kind), _PROCESS_RESULTS[kind]['ext']
    wanted = re.compile(rf'^{re.escape(_slugify_title(Path(filename).stem))}-[0-9A-Za-z]{{9,16}}(-[0-9]+)?'
                        rf'{re.escape(ext)}$')
    for f in sorted(folder.iterdir()) if folder.is_dir() else []:
        if wanted.match(f.name):
            return f'/generated_music/{folder.name}/{f.name}'
    return ''


def _second_version(meta: dict):
    note = meta.get('second_version') or {}
    name = str(note.get('filename') or '')
    if not re.match(r'^versions/[^/\\]+\.mp3$', name) or not (GENERATED_MUSIC_DIR / name).is_file():
        return None
    return dict(note, url=f'/generated_music/{quote(name)}')


def _action_song_kit(_q, body: dict):
    """Everything saved for one song. Reads only: no provider call, nothing written, nothing paid."""
    filename = _own_name(_p(_q, body, 'filename'))
    if not filename:
        raise _Bad('Need filename.')
    audio = GENERATED_MUSIC_DIR / filename
    if not filename.lower().endswith(('.mp3', '.wav', '.ogg', '.m4a')) or audio.is_symlink() \
            or not audio.is_file():
        return jsonify({'action': 'error', 'response': f'No song named {filename!r}.'})
    size = audio.stat().st_size
    meta = _load_generated_metadata().get(filename) or {}
    task_id, audio_id = meta.get('task_id', ''), meta.get('suno_id', '')
    cue = _cue_sheet(filename, size)
    lyrics = _timed_lyrics(filename, audio_id)
    stems = _stem_disk_urls(_stem_name_for(filename, ''))
    made = {op: [] for op in _SIDE}
    for rec in _side_records():
        src = rec.get('source') or {}
        same_task = task_id and src.get('task_id') == task_id
        if src.get('filename') != filename and not (same_task and rec['op'] in ('cover_image', 'recover_audio')):
            continue
        for f in _file_urls(rec):
            if rec['op'] == 'recover_audio' and audio_id and f.get('audio_id') not in ('', audio_id):
                continue
            made[rec['op']].append(f)
    cover = [f['url'] for f in made['cover_image']]
    wav = _existing_song_extra('wav_convert', filename)
    video = _existing_song_extra('music_video', filename)
    # Lines alone are not word timing. Lines that came from Suno are: an order for them is answered from the saved copy.
    timed = lyrics and (lyrics.get('words') or lyrics.get('source') == 'suno')
    missing = [{'part': part, 'action': action, 'note': note} for part, have, action, note in (
        ('cue', cue, '', 'made after a song is saved, by the server or the analysis job; no action'),
        ('lyrics', timed, 'timestamped_lyrics', 'paid once, then saved; instrumentals have none'),
        ('stems', stems, 'stem_separate', 'paid: 10 credits vocal + instrumental, 50 all stems'),
        ('midi', made['midi'], 'midi', 'free; needs stems first'),
        ('cover_image', cover, 'cover_image', 'free; once per music task'),
        ('wav', wav, 'wav_convert', 'paid'),
        ('video', video, 'music_video', 'paid'),
    ) if not have]
    return jsonify({
        'action': 'song_kit', 'filename': filename, 'title': meta.get('title') or audio.stem,
        'file': {'url': f'/generated_music/{quote(filename)}', 'bytes': size,
                 'duration': meta.get('duration_seconds', 0)},
        'task_id': task_id, 'audio_id': audio_id, 'bpm': (cue or {}).get('sheet', {}).get('bpm'),
        'cue': cue, 'lyrics': lyrics, 'stems': stems, 'midi': made['midi'], 'cover_images': cover,
        'second_version': _second_version(meta), 'wav': wav, 'video': video, 'dry': made['remove_fx'], 'recovered': made['recover_audio'],
        'speech': made['speech'], 'missing': missing,
    })


# --- file_upload of this tenant's own file ----------------------------------

_UPLOAD_AUDIO = {'.mp3': 'audio/mpeg', '.wav': 'audio/wav', '.ogg': 'audio/ogg', '.m4a': 'audio/mp4',
                 '.flac': 'audio/flac', '.webm': 'audio/webm', '.aac': 'audio/aac'}
_UPLOAD_BASE64_MAX = 10 * 1024 * 1024     # the docs: above this use the stream upload


def _upload_own_file(rel: str, upload_path: str):
    """`file`: generated_music/<name> or uploads/<name>. Audio only: uploads/ also holds documents."""
    parts = rel.split('/')
    roots = {'generated_music': GENERATED_MUSIC_DIR, 'uploads': UPLOADS_DIR}
    if len(parts) < 2 or parts[0] not in roots or '\\' in rel \
            or any(not p or p.startswith('.') or any(ord(c) < 32 for c in p) for p in parts):
        raise _Bad('file must be generated_music/<name> or uploads/<name>.')
    ext = Path(parts[-1]).suffix.lower()
    if ext not in _UPLOAD_AUDIO:
        raise _Bad(f'Only audio files can be uploaded ({", ".join(_UPLOAD_AUDIO)}).')
    try:
        raw = Anchored(roots[parts[0]], roots[parts[0]].joinpath(*parts[1:])).read_bytes(
            max_bytes=SUNO_MAX_DOWNLOAD_BYTES + 1)
    except OSError:
        raise _Bad(f'Cannot read {rel!r}.')
    if not raw or len(raw) > SUNO_MAX_DOWNLOAD_BYTES:
        raise _Bad(f'{rel!r} is empty or over {SUNO_MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB.')
    # A fresh name each time: the docs say a repeated name may overwrite the hosted file.
    name = f'{_slugify_title(Path(parts[-1]).stem)}-{uuid.uuid4().hex[:8]}{ext}'
    if len(raw) <= _UPLOAD_BASE64_MAX:
        data_url = f'data:{_UPLOAD_AUDIO[ext]};base64,{base64.b64encode(raw).decode()}'
        return http_requests.post(f'{SUNO_FILE_UPLOAD_BASE}/api/file-base64-upload', headers=_suno_headers(),
                                  json={'base64Data': data_url, 'uploadPath': upload_path, 'fileName': name},
                                  timeout=120)
    return http_requests.post(f'{SUNO_FILE_UPLOAD_BASE}/api/file-stream-upload',
                              headers={'Authorization': f'Bearer {SUNO_API_KEY}'},
                              data={'uploadPath': upload_path, 'fileName': name},
                              files={'file': (name, raw, _UPLOAD_AUDIO[ext])}, timeout=180)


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
    if not tid and not d and isinstance(data, dict):
        tid = data.get('task_id') or ''       # audio recovery puts it at the top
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

        # Cover picture / recovery / remove-FX / MIDI / speech: the webhook is only a hint.
        # What is saved comes from the provider's own answer to our key.
        side = _side_of_task(cb_task_id)
        if side:
            _side_refresh(side)
            return jsonify({'status': 'ok'})

        # Vocal-removal completion (different shape: data.vocal_removal_info,
        # snake_case task_id). Persist the paid stems server-side — the browser
        # may have timed out or lost its session while waiting.
        vri = (data.get('data') or {}).get('vocal_removal_info')
        if data.get('code') == 200 and vri:
            cb_task = cb_task_id   # the id that was checked, never the other spelling
            name_stem = _stem_name_from_marker(cb_task) or _stem_name_for('', cb_task or 'stems')
            urls, ids = {}, {}
            _find_stem_urls(vri, urls, ids)
            for url in urls.values():
                _require_suno_file_url(url)
            try:
                order = _stem_read_pending(name_stem)
                saved = _persist_stem_urls(urls, name_stem, suno_only=True,
                                           replace=bool(order.get('replace') and order.get('task_id') == cb_task))
                _stem_note(name_stem, cb_task, urls, saved, ids)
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
                _give_back_if_provider_failed(task_id)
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
                    _save_second_version(songs, _already, require_suno_host=True)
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
                takes = list(songs or [])
                songs = takes[:1]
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
                                _save_second_version(takes, filename, require_suno_host=True)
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

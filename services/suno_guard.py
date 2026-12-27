"""services/suno_guard.py — Suno spend guards (NEWBORN 2026-11-13, Mike: "build the guards").

ONE FILE, TWO COPIES, BYTE-IDENTICAL:
  OpenVoiceUI  services/suno_guard.py              (called by routes/suno.py at submit time)
  host         <operator repo>/scripts/lib/suno_guard.py  (called by scripts/suno-spend-guard.py)
A parity test (scripts/test-suno-spend-guard.py) fails if they differ. Pure stdlib, no Flask.
(services.safe_open is used when present, i.e. inside the app.)

TWO SWITCHES (2026-12-23), each on only for the exact word `enforce`, both OFF by default:
  SUNO_GUARD_MODE   the daily cap refuses.
  SUNO_REPEAT_RULE  the "same request again" rule refuses (off unless the operator turns it on).
Both off = the route only logs, as before. With a switch on, the accounts in OWN_ACCOUNTS are counted
and never refused. On every other account nothing in a request lifts the limit; only the owner's own
login does (the route checks it), and when the limit cannot be checked the route refuses.
The host lifts the daily cap for one account for one UTC day with a mark file the app can read
but not write: <HOST_HOLDS_DIR>/<tenant>.song-lift containing that day as YYYY-MM-DD.

WHY (docs/incidents/2026-11-13-suno-credit-drain-attribution.md): on 2026-11-11 one tenant agent made
10 songs for ONE owner request (112 credits in 35 min). MEASURED cause: the lyrics used Spanish
section labels ([Verso 1], [Intro hablado]); routes/suno.py only treats a prompt as lyrics when it
contains "[Verse"/"[Chorus"/"[Hook"/"[Bridge", so all 9 takes fell through to DESCRIPTION mode
(customMode=false, title dropped, lyrics truncated to 500 chars as a "description") and Suno wrote
its own lyrics and titles (9/9 returned an invented title; 11/11 English-labelled takes kept theirs).
The take that worked switched to [Verse 1].

What this module provides:
  normalize_section_labels(text) — ACTIVE. Rewrites ONLY a whole-line bracket tag whose FIRST word is
      a known Spanish section name ([Verso 1] -> [Verse 1], [Coro] -> [Chorus], [Puente] -> [Bridge]).
      Lyric words, inline brackets, unknown tags and English tags are never touched.
  evaluate(...) — the per-tenant DAILY CAP (default 6 generations/UTC day) and the 3-RETRY RULE
      (a 4th generation of the same lyrics/prompt fingerprint inside 6 h). PROBATION: the caller logs
      "[probation] would-block" and must NOT refuse unless mode() == 'enforce' (env SUNO_GUARD_MODE).
      owner_confirmed=True (the agent states the OWNER asked for more) clears both rules.
Counters are derived from the tenant's own generated_music/suno-task-log.jsonl (per-tenant volume,
server filesystem) — no second counter that can drift, nothing in the browser.
"""

import hashlib
import json
import math
import os
import re
import stat
import unicodedata
from datetime import datetime, timedelta, timezone

# Generations that cost a full song's credits (~12). sfx (2.5), lyrics, stems are not songs.
GEN_OPS = frozenset({'song', 'jingle', 'extend', 'cover', 'add_vocals', 'add_instrumental',
                     'replace_section',
                     # the other paid orders the daily limit and repeat rule cover
                     'upload_extend', 'mashup', 'speech', 'remove_fx', 'midi', 'cover_image', 'recover_audio'})

OWN_ACCOUNTS = frozenset({'test-dev', 'mike'})   # counted, never refused
# What the open page shows. The agent gets facts (below) and words them itself: no line to recite.
CANNOT_CHECK = 'Song not started: the song limit could not be checked.'
CANNOT_CHECK_FACTS = ('limit could not be checked; no song was started; '
                      'sending the request again does not help.')
DEFAULT_DAILY_CAP = 6
DEFAULT_RETRY_LIMIT = 3          # this many prior takes of the same fingerprint -> the next is flagged
DEFAULT_RETRY_WINDOW_S = 6 * 3600
_MAX_EPOCH = 1e11                # a timestamp past this is a broken row, not a song
# The song log is written from the account's side: it can be any kind of file and any size.
MAX_LOG_BYTES = 8 * 1024 * 1024  # only the end of a longer log is read
MAX_LOG_LINE = 256 * 1024        # never more of one line than this is held
MAX_LOG_ROWS = 1000              # the newest songs kept
_TEXT_FIELDS = frozenset({'prompt', 'lyrics', 'fullLyrics', 'title', 'style', 'tags', 'negativeTags', 'brand'})

# Spanish section names -> the English label Suno and routes/suno.py's mode check recognise.
# Keys are accent-stripped, lower-case. Only UNAMBIGUOUS section words are listed on purpose
# ("final", "cierre" are left alone: they are also ordinary words).
_LABEL_MAP = {
    'verso': 'Verse', 'estrofa': 'Verse',
    'coro': 'Chorus', 'estribillo': 'Chorus',
    'precoro': 'Pre-Chorus', 'pre-coro': 'Pre-Chorus', 'pre coro': 'Pre-Chorus',
    'puente': 'Bridge',
    'introduccion': 'Intro',
    'interludio': 'Interlude',
    'gancho': 'Hook',
    'salida': 'Outro',
}
# A section tag is a WHOLE line: optional spaces, [ ... ], optional spaces. Max 80 chars inside.
_TAG_LINE = re.compile(r'^(?P<lead>[ \t]*)\[(?P<inner>[^\[\]\n]{1,80})\](?P<trail>[ \t]*)$', re.M)
# head = first word (or "pre coro"/"pre-coro"), then the rest kept verbatim.
_HEAD = re.compile(r'^(?P<head>pre[\s-]?coro|[^\W\d_]+)(?P<rest>.*)$', re.S | re.I)


def _fold(s: str) -> str:
    """lower-case + strip accents (Introducción -> introduccion)."""
    return ''.join(c for c in unicodedata.normalize('NFKD', s or '')
                   if not unicodedata.combining(c)).lower()


def normalize_section_labels(text: str):
    """Return (new_text, changes). changes = [(old_tag, new_tag), ...]. Pure; never raises."""
    if not text or '[' not in text:
        return text, []
    changes = []

    def _sub(m):
        inner = m.group('inner')
        hm = _HEAD.match(inner.strip())
        if not hm:
            return m.group(0)
        eng = _LABEL_MAP.get(re.sub(r'\s+', ' ', _fold(hm.group('head'))))
        if not eng:
            return m.group(0)
        new_inner = eng + hm.group('rest')
        new = f"{m.group('lead')}[{new_inner}]{m.group('trail')}"
        changes.append((f'[{inner}]', f'[{new_inner}]'))
        return new

    try:
        out = _TAG_LINE.sub(_sub, text)
    except Exception:  # a guard must never break a generation
        return text, []
    return out, changes


def _fp_body(text: str, title: str = '') -> str:
    body = _TAG_LINE.sub('', text or '')
    body = re.sub(r'[^a-z0-9]+', ' ', _fold(body)).strip()
    if not body:
        body = 'title:' + re.sub(r'[^a-z0-9]+', ' ', _fold(title or '')).strip()
    return body


def fingerprint(text: str, title: str = '') -> str:
    """Stable id of "the same lyrics / the same prompt", blind to section tags, case, accents,
    punctuation and whitespace. Hashes the FULL normalized text (2026-12-17: the old first-160-chars
    rule counted a human-driven v1..v5 revision session, where only later lyric lines change, as
    identical resubmits and tripped the 4th-take retry rule). A byte-for-byte resubmit, or one that
    differs only in tags/case/punctuation/whitespace, still matches. Empty text falls back to the title.
    The submit route logs this value as `fp` on every song/jingle row (computed on the full text)."""
    return hashlib.sha1(_fp_body(text, title).encode('utf-8')).hexdigest()[:12]


def fingerprint_legacy(text: str, title: str = '') -> str:
    """The pre-2026-12-17 first-160-chars id. ONLY for old task-log rows that carry no `fp` and whose
    prompt was logged truncated to 300 chars (full text unavailable), so full-hash is impossible there."""
    return hashlib.sha1(_fp_body(text, title)[:160].encode('utf-8')).hexdigest()[:12]


def _norm_text(text: str) -> str:
    """Case, Latin accents, punctuation and spacing removed. Letters of every script are kept, and so
    are section tags: two requests that differ in any word are two requests."""
    s = unicodedata.normalize('NFKD', text.casefold())
    s = ''.join(c if unicodedata.category(c)[0] in 'LNMS' else ' '
                for c in s if not '\u0300' <= c <= '\u036f')
    return ' '.join(s.split())


def request_fingerprint(op: str, fields: dict) -> str:
    """"The same request again": the action plus EVERY field that shapes what is bought (source audio
    or upload, style, tags, title, words, model, voice, section times ...). Text is normalized; ids,
    URLs and numbers are compared exactly. The callback address is not part of the request."""
    canon = {k: (_norm_text(v) if k in _TEXT_FIELDS and isinstance(v, str) else v)
             for k, v in fields.items() if k != 'callBackUrl' and v not in (None, '')}
    blob = json.dumps([op, canon], sort_keys=True, default=str)
    return hashlib.sha1(blob.encode('utf-8', errors='replace')).hexdigest()[:16]


def _epoch(ts) -> float:
    if isinstance(ts, (int, float)):
        return float(ts)
    try:
        return datetime.fromisoformat(str(ts).replace('Z', '+00:00')).timestamp()
    except Exception:
        return 0.0


def _log_lines(f, size: int):
    """Lines from the last MAX_LOG_BYTES of a binary file, read in pieces of at most MAX_LOG_LINE. A
    longer line comes as its first piece only. The line the cut falls in is left out."""
    left = MAX_LOG_BYTES
    skipping = False
    if size > MAX_LOG_BYTES:
        f.seek(size - MAX_LOG_BYTES - 1)
        left += 1
        skipping = True
    while left > 0:
        piece = f.readline(min(MAX_LOG_LINE, left))
        if not piece:
            return
        left -= len(piece)
        if not skipping:
            yield piece.decode('utf-8', errors='replace')
        skipping = not piece.endswith(b'\n')


def _open_log(task_log_path, root):
    """A binary file on a plain file. Never follows a link and never waits on a pipe."""
    try:
        from pathlib import Path
        from services.safe_open import Anchored  # no-follow read (agent-writable dir)
        return Anchored(root or Path(task_log_path).parent, task_log_path).open('rb')
    except ImportError:  # host copy: no app package
        fd = os.open(task_log_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError('not a plain file')
            return os.fdopen(fd, 'rb')
        except BaseException:
            os.close(fd)
            raise


def load_submissions(task_log_path, since_epoch: float = 0.0, root=None, strict: bool = False,
                     stats: dict = None, count_broken: bool = False, partial: bool = False) -> list:
    """Submitted generation rows from one tenant's suno-task-log.jsonl, oldest first, deduped on
    task_id (the log may duplicate rows by design). Each: {ts, op, task_id, fp, rfp}. Unreadable
    file -> [] (or OSError with strict). The log is agent-writable: a broken line is skipped and
    counted in stats['bad'], and every good line is still counted. With count_broken, a line that is
    not whole JSON (a torn write) is also one song, dated by the next whole line, else by the file.
    A log past MAX_LOG_BYTES or MAX_LOG_ROWS sets stats['big']; with strict it is OSError when the
    part left out may hold songs since since_epoch, unless partial."""
    subs, seen, torn = [], set(), []
    cut, dropped, oldest_read = False, False, None

    def date_torn(t):
        for n in torn:
            if t >= since_epoch:
                subs.append({'ts': t, 'op': 'song', 'task_id': f'broken-{n}', 'fp': '', 'rfp': ''})
        torn.clear()

    def trim():
        nonlocal dropped
        if len(subs) > MAX_LOG_ROWS:
            dropped = True
            del subs[:-MAX_LOG_ROWS]
    try:
        with _open_log(task_log_path, root) as f:
            size = os.fstat(f.fileno()).st_size
            cut = size > MAX_LOG_BYTES
            for number, line in enumerate(_log_lines(f, size)):
                if len(subs) >= 2 * MAX_LOG_ROWS:
                    trim()
                if cut and oldest_read is None and line.startswith('{'):
                    try:                     # how far back the part we read goes
                        oldest_read = _epoch(json.loads(line).get('ts')) or None
                    except Exception:
                        pass
                if count_broken and line.strip():
                    try:
                        whole = json.loads(line)
                    except Exception:
                        if len(torn) < MAX_LOG_ROWS:
                            torn.append(number)
                        if stats is not None:
                            stats['bad'] = stats.get('bad', 0) + 1
                            stats['broken'] = stats.get('broken', 0) + 1
                        continue
                    if torn:
                        t = _epoch(whole.get('ts')) if isinstance(whole, dict) else 0.0
                        if 0 < t < _MAX_EPOCH:
                            date_torn(t)
                if '"submitted"' not in line:
                    continue
                try:
                    d = json.loads(line)
                    if d.get('event') != 'submitted':
                        continue
                    op = d.get('op')
                    if not isinstance(op, str):
                        raise ValueError('op')
                    if op not in GEN_OPS:
                        continue
                    t = _epoch(d.get('ts'))
                    if not 0 < t < _MAX_EPOCH:       # also False for NaN
                        raise ValueError('ts')
                    if t < since_epoch:
                        continue
                    tid = str(d.get('task_id') or f"noid-{t}")
                    if tid in seen:
                        continue
                    fp = d.get('fp')
                    if not fp or not isinstance(fp, str):
                        fp = fingerprint_legacy(str(d.get('prompt') or ''), str(d.get('title') or ''))
                    rfp = d.get('req_fp')
                    row = {'ts': t, 'op': op, 'task_id': tid, 'fp': fp,
                           'rfp': rfp if isinstance(rfp, str) else ''}
                except Exception:
                    if stats is not None:
                        stats['bad'] = stats.get('bad', 0) + 1
                    continue
                seen.add(tid)
                subs.append(row)
            if torn:
                date_torn(os.fstat(f.fileno()).st_mtime)
        trim()
        if (cut or dropped) and stats is not None:
            stats['big'] = True
        unsure = dropped or (cut and not (oldest_read and oldest_read < since_epoch))
        if unsure and strict and not partial:
            raise OSError('the song log is too long to be sure of the count')
    except FileNotFoundError:
        return []          # no log yet = no songs yet
    except OSError:
        if strict:
            raise          # the caller must say "cannot tell"
        return []
    subs.sort(key=lambda r: r['ts'])
    return subs


def evaluate(prior: list, *, op: str, fp: str, now: float, owner_confirmed: bool = False,
             daily_cap: int = DEFAULT_DAILY_CAP, retry_limit: int = DEFAULT_RETRY_LIMIT,
             retry_window_s: int = DEFAULT_RETRY_WINDOW_S) -> dict:
    """Decide on ONE new generation given the tenant's PRIOR submissions (rows with ts <= now).
    Returns {would_block, reasons, day_count, retry_count, fp}. Non-generation ops never block."""
    if op not in GEN_OPS:
        return {'would_block': False, 'reasons': [], 'day_count': 0, 'retry_count': 0, 'fp': fp}
    day = datetime.fromtimestamp(now, timezone.utc).date()
    earlier = [r for r in prior if r['ts'] <= now]   # caller passes only PRIOR rows
    day_count = sum(1 for r in earlier
                    if datetime.fromtimestamp(r['ts'], timezone.utc).date() == day)
    same = sorted(r['ts'] for r in earlier if r['fp'] == fp and now - r['ts'] <= retry_window_s)
    retry_count = len(same)
    # When the rule stops refusing: the moment enough of those takes are older than the window.
    free_at = same[-retry_limit] + retry_window_s if 0 < retry_limit <= retry_count else 0.0
    reasons = []
    if day_count >= daily_cap:
        reasons.append(f'daily-cap: generation {day_count + 1} today (cap {daily_cap})')
    if retry_count >= retry_limit:
        reasons.append(f'retry-rule: take {retry_count + 1} of the same lyrics/prompt inside '
                       f'{retry_window_s // 3600}h (limit {retry_limit}) — ask the owner first')
    if owner_confirmed and reasons:
        reasons = [r + ' [owner_confirmed]' for r in reasons]
    return {'would_block': bool(reasons) and not owner_confirmed, 'reasons': reasons,
            'day_count': day_count, 'retry_count': retry_count, 'retry_free_at': free_at, 'fp': fp}


def mode() -> str:
    """'shadow' (default: log + alert only) or 'enforce' (refuse). The ONE flag: SUNO_GUARD_MODE."""
    return 'enforce' if (os.environ.get('SUNO_GUARD_MODE', '') or '').strip().lower() == 'enforce' \
        else 'shadow'


def repeat_mode() -> str:
    """'off' (default) or 'enforce'. The repeat rule's OWN switch: SUNO_REPEAT_RULE."""
    return 'enforce' if (os.environ.get('SUNO_REPEAT_RULE', '') or '').strip().lower() == 'enforce' \
        else 'off'


def daily_cap() -> int:
    try:
        return max(1, int(os.environ.get('SUNO_DAILY_CAP', DEFAULT_DAILY_CAP)))
    except (TypeError, ValueError):
        return DEFAULT_DAILY_CAP


def lifted(tenant: str, now: float, holds_dir=None) -> bool:
    """True when the host has lifted the daily cap for this account for the UTC day of `now`.
    A mark this process could write is not a host mark and is ignored; so is a symlink."""
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', tenant or ''):
        return False
    d = str(holds_dir or os.environ.get('HOST_HOLDS_DIR') or '/app/host-holds')
    path = os.path.join(d, tenant + '.song-lift')
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode) or os.access(path, os.W_OK) or os.access(d, os.W_OK):
            return False
        with open(path, encoding='ascii', errors='replace') as f:
            day = f.read(64).split()
    except OSError:
        return False
    return bool(day) and day[0] == datetime.fromtimestamp(now, timezone.utc).date().isoformat()


def _hours(seconds: float) -> str:
    h = max(1, math.ceil(seconds / 3600))
    return f"about {h} hour{'' if h == 1 else 's'}"


def refusal(reasons: list, now: float, cap: int, retry_free_at: float = 0.0,
            retry_limit: int = DEFAULT_RETRY_LIMIT, retry_window_s: int = DEFAULT_RETRY_WINDOW_S):
    """(notice, facts). The notice is what the open page shows. The facts go to the agent, which tells
    its owner in its own words: which limit, how many, when it starts over, that resending is no use."""
    notices, facts = [], []
    if any(r.startswith('daily-cap') for r in reasons):
        t = datetime.fromtimestamp(now, timezone.utc)
        midnight = t.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        notices.append('daily limit reached')
        facts.append(f'daily limit; {cap} new songs per day, all used; the count starts over in '
                     f'{_hours((midnight - t).total_seconds())}')
    if any(not r.startswith('daily-cap') for r in reasons):
        notices.append('this same request was already made several times')
        again = (f'; this request can be ordered again in {_hours(retry_free_at - now)}'
                 if retry_free_at > now else '')
        facts.append(f'repeat limit; the same request at most {retry_limit} times in '
                     f'{retry_window_s // 3600} hours{again}')
    return (f"Song not started: {' and '.join(notices)}.",
            f"{'. '.join(facts)}; sending the request again does not help.")

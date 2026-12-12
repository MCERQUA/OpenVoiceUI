"""Read-only tenant-scoped Ask History builder (Batch 2, host 223).

Combines strictly THIS container's own data:
  1. Anchored walk of this tenant's ``TRANSCRIPTS_DIR`` (``.json`` conversation turns
     and ``.txt`` saved listen-mode transcripts, no-follow via ``Anchored``, dotfiles
     and secret-named files ignored).
  2. This tenant's ``task`` records with ``hub_ask = True`` from ``store``.

Hard safety invariants (host 223 ruling):
  * Tenant comes strictly from ``store.tenant`` (never from caller query/body/headers).
  * Transcripts can hold client PII or credentials -> every returned text field passes
    through ``redact_sensitive_text`` (strips API/bearer tokens, key=value secrets,
    JWTs, SSNs, and Luhn-valid payment card numbers) and is length-capped.
  * Total returned items are capped (default 50, max 50).
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Any

from services.biz import brand_kit as _bk
from services.biz.schema import _PAN_RE, _luhn_ok
from services.safe_open import Anchored, UnsafePath

MAX_ITEMS = 50
DEFAULT_LIMIT = 50
MAX_TITLE_CHARS = 180
MAX_PREVIEW_CHARS = 320
MAX_TRANSCRIPT_DAYS = 90
MAX_FILES_READ = 250
MAX_TXT_BODY_BYTES = 65536

_REDACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Explicit Authorization headers (Bearer / Basic / Token)
    re.compile(r'\bAuthorization\s*:\s*(?:Bearer|Basic|Token)\s+\S+', re.I),
    # Inline or JSON-style credential assignments FIRST (so OPENAI_API_KEY=sk-... redacts
    # in one pass as OPENAI_API_KEY=[REDACTED] without double-matching [REDACTED])
    re.compile(
        r"""(["']?)([A-Za-z0-9_-]*(?:password|passwd|pwd|api[_-]?key|client[_-]?secret|secret|access[_-]?token|auth[_-]?token|private[_-]?key|token))\1(\s*[:=]\s*)(["']?)(?!\[REDACTED\])([^"'\s,;}\]]{3,})\4""",
        re.I,
    ),
    # Bearer / Basic / Token auth values
    re.compile(r'\b(Bearer|Basic|Token)\s+(?!\[REDACTED\])[A-Za-z0-9._~+/=-]{6,}', re.I),
    # Common provider key prefixes (built generically without concrete secret values)
    re.compile(r'\b(?:sk|pk|rk|ghp|gho|ghu|ghs|xoxb|xoxp|xoxa|xoxr|glpat|AIza|AKIA)[-_A-Za-z0-9]{12,}\b'),
    # JWTs (three base64url segments starting with eyJ)
    re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\b'),
    # US Social Security Number format
    re.compile(r'\b\d{3}-\d{2}-\d{4}\b'),
)


def _redact_pan_match(m: re.Match[str]) -> str:
    digits = re.sub(r'\D', '', m.group(0))
    if 13 <= len(digits) <= 19 and _luhn_ok(digits):
        return '[REDACTED]'
    return m.group(0)


def redact_sensitive_text(text: str, max_chars: int = MAX_PREVIEW_CHARS) -> str:
    """Strip credentials, tokens, SSNs, and Luhn-valid card numbers; cap length."""
    if not text:
        return ''
    s = str(text).strip()
    for rx in _REDACT_PATTERNS:
        if rx.groups >= 5:
            s = rx.sub(r'\1\2\1\3\4[REDACTED]\4', s)
        elif rx.groups == 1:
            s = rx.sub(r'\1 [REDACTED]', s)
        else:
            s = rx.sub('[REDACTED]', s)
    s = _PAN_RE.sub(_redact_pan_match, s)
    s = re.sub(r'\s+', ' ', s).strip()
    if len(s) > max_chars:
        s = s[: max_chars - 1].rstrip() + '…'
    return s


def _norm_ts(raw: str | None, fallback_date: str = '', fallback_time: str = '') -> str:
    if raw:
        s = str(raw).strip()
        if s:
            return s
    if fallback_date:
        t = (fallback_time or '00:00:00').strip()
        return f'{fallback_date}T{t}Z'
    return ''


def _sort_key(item: dict[str, Any]) -> str:
    ts = str(item.get('timestamp') or '')
    return ts


def _read_transcripts(transcripts_dir: str, limit: int) -> list[dict[str, Any]]:
    """Anchored no-follow read of newest .json turns & .txt transcripts."""
    if not transcripts_dir or not os.path.isdir(transcripts_dir) or os.path.islink(transcripts_dir):
        return []

    items: list[dict[str, Any]] = []
    files_read = 0
    try:
        day_dirs = sorted(os.listdir(transcripts_dir), reverse=True)
    except OSError:
        return []

    for day_name in day_dirs[:MAX_TRANSCRIPT_DAYS]:
        if day_name.startswith('.'):
            continue
        day_path = os.path.join(transcripts_dir, day_name)
        if os.path.islink(day_path) or not os.path.isdir(day_path):
            continue
        try:
            fnames = sorted(os.listdir(day_path), reverse=True)
        except OSError:
            continue
        for fname in fnames:
            if fname.startswith('.'):
                continue
            low = fname.lower()
            if low in _bk._BLOCKED_FILENAMES or _bk._SECRET_NAME_RE.search(low):
                continue
            if not (low.endswith('.json') or low.endswith('.txt')):
                continue
            rel = f'{day_name}/{fname}'
            full = os.path.join(day_path, fname)
            if os.path.islink(full):
                continue
            files_read += 1
            if files_read > MAX_FILES_READ:
                return items
            try:
                anc = Anchored(transcripts_dir, rel)
                raw_text = anc.read_text(encoding='utf-8')
            except (UnsafePath, OSError, UnicodeDecodeError):
                continue

            if low.endswith('.json'):
                try:
                    data = json.loads(raw_text)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                user_raw = (data.get('user') or '').strip()
                asst_raw = (data.get('assistant') or '').strip()
                if user_raw == '__session_start__' or (not user_raw and not asst_raw):
                    continue
                user_clean = redact_sensitive_text(user_raw, MAX_TITLE_CHARS)
                asst_clean = redact_sensitive_text(asst_raw, MAX_PREVIEW_CHARS)
                ts = _norm_ts(data.get('timestamp'), str(data.get('date') or day_name), str(data.get('time') or ''))
                items.append({
                    'id': f'turn:{day_name}/{fname}',
                    'channel': 'chat',
                    'title': user_clean or 'Agent conversation',
                    'preview': asst_clean,
                    'timestamp': ts,
                    'date': str(data.get('date') or day_name),
                    'status': 'done',
                    'source': 'transcript',
                })
            else:
                title = fname
                ts = ''
                body_lines: list[str] = []
                in_body = False
                # Read full body up to safety byte limit, REDACT FIRST, then truncate
                body_chars = 0
                for line in raw_text.splitlines():
                    if not in_body:
                        if line.startswith('Title:'):
                            title = line[6:].strip() or fname
                        elif line.startswith('Date:'):
                            ts = line[5:].strip()
                        elif line.strip() == '---':
                            in_body = True
                    else:
                        if body_chars < MAX_TXT_BODY_BYTES:
                            body_lines.append(line)
                            body_chars += len(line) + 1
                items.append({
                    'id': f'txt:{day_name}/{fname}',
                    'channel': 'transcript',
                    'title': redact_sensitive_text(title, MAX_TITLE_CHARS) or 'Saved transcript',
                    'preview': redact_sensitive_text(' '.join(body_lines), MAX_PREVIEW_CHARS),
                    'timestamp': _norm_ts(ts, day_name),
                    'date': day_name,
                    'status': 'done',
                    'source': 'transcript',
                })
            if len(items) >= limit:
                return items
    return items


def _read_hub_ask_tasks(store, limit: int) -> list[dict[str, Any]]:
    """Read this tenant's own hub_ask task records (strictly from store)."""
    try:
        res = store.list('task', where={'hub_ask': True}, limit=limit, sort='-updated_at')
    except Exception:
        return []
    records = res.get('records', []) if isinstance(res, dict) else []
    out: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        data = rec.get('data') if isinstance(rec.get('data'), dict) else {}
        title = redact_sensitive_text(str(data.get('title') or data.get('notes') or 'Hub ask'), MAX_TITLE_CHARS)
        notes = redact_sensitive_text(str(data.get('notes') or ''), MAX_PREVIEW_CHARS)
        if notes == title:
            notes = ''
        ts = str(rec.get('updated_at') or rec.get('created_at') or '')
        out.append({
            'id': f"ask:{rec.get('id') or ''}",
            'channel': 'request',
            'title': title or 'Hub ask',
            'preview': notes,
            'timestamp': ts,
            'date': ts[:10] if len(ts) >= 10 else '',
            'status': str(data.get('status') or 'asked'),
            'view': str(data.get('hub_view') or ''),
            'source': 'hub_ask',
        })
    return out


def build_ask_history(store, transcripts_dir: str, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Return merged, redacted, length-capped history for THIS tenant only."""
    safe_limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_ITEMS))
    tx_items = _read_transcripts(transcripts_dir, safe_limit)
    ask_items = _read_hub_ask_tasks(store, safe_limit)

    combined = tx_items + ask_items
    combined.sort(key=_sort_key, reverse=True)
    capped = len(combined) > safe_limit
    items = combined[:safe_limit]

    counts = {
        'chat': sum(1 for i in items if i['channel'] == 'chat'),
        'transcript': sum(1 for i in items if i['channel'] == 'transcript'),
        'request': sum(1 for i in items if i['channel'] == 'request'),
    }
    return {
        'tenant': store.tenant,
        'items': items,
        'total': len(items),
        'capped': capped,
        'empty': len(items) == 0,
        'counts': counts,
        'as_of': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    }

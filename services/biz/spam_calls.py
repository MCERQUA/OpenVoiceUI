"""Read-only per-business spam-CALL slice reader.

Reads ONLY this container's own Anchored ``db/feed-inbound/spam-calls.json`` slice, written host-side from the
business's own recorded-line call records (counts + the newest calls flagged spam). The host publisher already strips
callers to the last 4 digits; this reader re-checks that and never returns a fuller number.

Fail-closed invariants (same family as ``spam_checklist``):
  * Tenant comes strictly from ``store.tenant`` (never from the caller).
  * Symlinks are refused via ``services.safe_open.Anchored`` (``O_NOFOLLOW``).
  * Cross-tenant slice, unsupported schema, malformed counts/rows -> ``('refused', None, reason)``.
  * No slice -> ``('missing', None, reason)``: this business has no call line / call log (honest empty, never invented).
  * ``screened`` False means calls exist but no spam verdict has ever been recorded for them.
"""
from __future__ import annotations

import json
import re
from typing import Any

from services.safe_open import Anchored, UnsafePath

SLICE_REL_PATH = 'feed-inbound/spam-calls.json'
SLICE_SCHEMA = 'feed-inbound/1'
MAX_RECENT = 25
_COUNT_KEYS = ('total', 'screened', 'kept', 'spam', 'sales', 'skipped_other')
_LAST4_RE = re.compile(r'^\d{4}$')
_REASONS = frozenset({'spam', 'sales'})


def _count(counts: dict, key: str) -> int | None:
    v = counts.get(key)
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        return None
    return v


def read_spam_calls(store) -> tuple[str, dict[str, Any] | None, str | None]:
    """Return ``(status, payload, error)`` where status is ``ok`` | ``missing`` | ``refused``."""
    try:
        raw_text = Anchored(store.db_dir, SLICE_REL_PATH).read_text(encoding='utf-8')
    except FileNotFoundError:
        return 'missing', None, 'No call records are published for this business'
    except (UnsafePath, OSError) as exc:
        return 'refused', None, f'Spam calls slice refused: {exc}'
    try:
        raw = json.loads(raw_text)
    except ValueError:
        return 'refused', None, 'Spam calls slice is not valid JSON'
    if not isinstance(raw, dict):
        return 'refused', None, 'Spam calls slice must be a JSON object'
    if raw.get('schema') != SLICE_SCHEMA:
        return 'refused', None, f"Unsupported spam calls slice schema: {raw.get('schema')!r}"
    if raw.get('tenant') != store.tenant:
        return 'refused', None, 'Spam calls slice tenant mismatch'

    rc = raw.get('counts')
    if not isinstance(rc, dict):
        return 'refused', None, 'Spam calls slice counts must be an object'
    counts: dict[str, int] = {}
    for k in _COUNT_KEYS:
        n = _count(rc, k)
        if n is None:
            return 'refused', None, f'Spam calls slice count {k!r} must be a non-negative integer'
        counts[k] = n
    if counts['screened'] > counts['total'] or counts['spam'] + counts['sales'] > counts['screened']:
        return 'refused', None, 'Spam calls slice counts are inconsistent'

    rows = raw.get('recent_spam')
    if not isinstance(rows, list):
        return 'refused', None, 'Spam calls slice recent_spam must be a list'
    recent: list[dict[str, Any]] = []
    for e in rows[:MAX_RECENT]:
        if not isinstance(e, dict):
            return 'refused', None, 'Spam call row must be an object'
        last4 = str(e.get('caller_last4') or '')
        if not _LAST4_RE.match(last4):
            return 'refused', None, 'Spam call row caller must be exactly the last 4 digits'
        reason = str(e.get('reason') or '')
        if reason not in _REASONS:
            return 'refused', None, f'Spam call row reason invalid: {reason!r}'
        secs = e.get('recording_s')
        recent.append({
            'started': str(e.get('started') or ''),
            'caller_last4': last4,
            'reason': reason,
            'recording_s': secs if isinstance(secs, int) and not isinstance(secs, bool) and secs >= 0 else None,
        })

    return 'ok', {
        'schema': SLICE_SCHEMA,
        'tenant': store.tenant,
        'source': str(raw.get('source') or ''),
        'as_of': str(raw.get('as_of') or ''),
        'screened': counts['screened'] > 0,
        'counts': counts,
        'recent_spam': recent,
    }, None

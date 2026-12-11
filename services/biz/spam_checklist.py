"""Read-only per-business spam-reduction checklist slice reader (host 444).

Reads ONLY this container's own Anchored ``db/feed-inbound/spam-checklist.json``
slice (written host-side from ``docs/jambot/client-spam-reduction-checklist.md``
plus this tenant's own measured ``spam-audit-*.json``).

Fail-closed invariants:
  * Tenant comes strictly from ``store.tenant`` (never from caller query/body).
  * Symlinks are refused via ``services.safe_open.Anchored`` (``O_NOFOLLOW``).
  * Cross-tenant slices (``raw['tenant'] != store.tenant``), unsupported schema,
    or malformed item rows are refused with ``('refused', None, reason)``.
  * Absent slice returns ``('missing', None, reason)`` (honest not-ready, never
    demo fixture data).
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

from services.safe_open import Anchored, UnsafePath

SLICE_REL_PATH = 'feed-inbound/spam-checklist.json'
SLICE_SCHEMA = 'feed-inbound/1'
_VALID_SECTIONS = frozenset({'inbound', 'outbound'})
_VALID_STATES = frozenset({'todo', 'in_progress', 'done'})
_ITEM_ID_RE = re.compile(r'^[AB]\d{1,3}$')


def read_spam_checklist(store) -> tuple[str, dict[str, Any] | None, str | None]:
    """Return ``(status, payload, error)`` where status is ``ok`` | ``missing`` | ``refused``."""
    try:
        anc = Anchored(store.db_dir, SLICE_REL_PATH)
        raw_text = anc.read_text(encoding='utf-8')
    except FileNotFoundError:
        return 'missing', None, 'Spam checklist has not been published for this business yet'
    except (UnsafePath, OSError) as exc:
        return 'refused', None, f'Spam checklist slice refused: {exc}'

    try:
        raw = json.loads(raw_text)
    except ValueError:
        return 'refused', None, 'Spam checklist slice is not valid JSON'
    if not isinstance(raw, dict):
        return 'refused', None, 'Spam checklist slice must be a JSON object'
    if raw.get('schema') != SLICE_SCHEMA:
        return 'refused', None, f"Unsupported spam checklist slice schema: {raw.get('schema')!r}"
    if raw.get('tenant') != store.tenant:
        return 'refused', None, 'Spam checklist slice tenant mismatch'

    raw_items = raw.get('items')
    if not isinstance(raw_items, list) or not raw_items:
        return 'refused', None, 'Spam checklist slice items must be a non-empty list'

    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for entry in raw_items:
        if not isinstance(entry, dict):
            return 'refused', None, 'Spam checklist item must be an object'
        iid = str(entry.get('id') or '').strip()
        if not _ITEM_ID_RE.match(iid) or iid in seen_ids:
            return 'refused', None, f'Invalid or duplicate spam checklist item id: {iid!r}'
        seen_ids.add(iid)
        sec = str(entry.get('section') or '').strip().lower()
        if sec not in _VALID_SECTIONS:
            return 'refused', None, f'Invalid spam checklist section: {sec!r}'
        state = str(entry.get('state') or 'todo').strip().lower()
        if state not in _VALID_STATES:
            return 'refused', None, f'Invalid spam checklist state for {iid}: {state!r}'
        title = str(entry.get('title') or '').strip()
        if not title:
            return 'refused', None, f'Empty spam checklist title for {iid}'
        items.append({
            'id': iid,
            'section': sec,
            'section_title': str(entry.get('section_title') or (
                'Less spam coming in' if sec == 'inbound' else 'Your mail reaching inboxes'
            )).strip(),
            'title': title,
            'why': str(entry.get('why') or '').strip(),
            'how': str(entry.get('how') or '').strip(),
            'who': str(entry.get('who') or '').strip(),
            'state': state,
            'note': str(entry.get('note') or '').strip(),
        })

    payload: dict[str, Any] = {
        'schema': SLICE_SCHEMA,
        'tenant': store.tenant,
        'source': str(raw.get('source') or 'docs/jambot/client-spam-reduction-checklist.md'),
        'as_of': str(raw.get('as_of') or ''),
        'audit_date': raw.get('audit_date'),
        'measured': bool(raw.get('measured', False)),
        'items': items,
        'counts': {
            'total': len(items),
            'done': sum(1 for i in items if i['state'] == 'done'),
            'in_progress': sum(1 for i in items if i['state'] == 'in_progress'),
            'todo': sum(1 for i in items if i['state'] == 'todo'),
        },
    }
    return 'ok', payload, None

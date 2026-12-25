"""Read-only per-business support tickets slice reader (Batch 2, host 223).

Reads ONLY this container's own Anchored ``db/feed-inbound/support-tickets.json``
slice (written host-side per tenant from that tenant's own ``CLIENT-INBOX.md``).
Never reads any global blackboard file (``BLACKBOARD/client-tickets/current.md``).

Fail-closed invariants (mirroring ``services/biz/spam_checklist.py``):
  * Tenant comes strictly from ``store.tenant`` (never from caller query/body/headers).
  * Symlinks are refused via ``services.safe_open.Anchored`` (``O_NOFOLLOW``).
  * Cross-tenant slices (``raw['tenant'] != store.tenant``), foreign per-item tenant,
    unsupported schema, or malformed item rows are refused with ``('refused', None, reason)``.
  * Absent slice returns ``('missing', None, reason)`` (honest not-ready, never demo data).
  * Ticket text passes through ``redact_sensitive_text`` and total items are capped.
"""
from __future__ import annotations

import json
from typing import Any

from services.biz.ask_history import redact_sensitive_text
from services.safe_open import Anchored, UnsafePath

SLICE_REL_PATH = 'feed-inbound/support-tickets.json'
SLICE_SCHEMA = 'feed-inbound/1'
MAX_TICKETS = 100
_VALID_STATUSES = frozenset({'open', 'closed', 'delivered'})
_VALID_SECTIONS = frozenset({'urgent', 'ticket', 'update', 'delivered'})


def read_support_tickets(store) -> tuple[str, dict[str, Any] | None, str | None]:
    """Return ``(status, payload, error)`` where status is ``ok`` | ``missing`` | ``refused``."""
    try:
        anc = Anchored(store.db_dir, SLICE_REL_PATH)
        raw_text = anc.read_text(encoding='utf-8')
    except FileNotFoundError:
        return 'missing', None, 'Support tickets have not been published for this business yet'
    except UnicodeDecodeError:
        return 'refused', None, 'Support tickets slice is not readable text'
    except (UnsafePath, OSError) as exc:
        return 'refused', None, f'Support tickets slice refused: {exc}'

    try:
        raw = json.loads(raw_text)
    except (ValueError, RecursionError):
        return 'refused', None, 'Support tickets slice is not valid JSON'
    if not isinstance(raw, dict):
        return 'refused', None, 'Support tickets slice must be a JSON object'
    if raw.get('schema') != SLICE_SCHEMA:
        return 'refused', None, f"Unsupported support tickets slice schema: {raw.get('schema')!r}"
    if raw.get('tenant') != store.tenant:
        return 'refused', None, 'Support tickets slice tenant mismatch'

    raw_items = raw.get('items')
    if not isinstance(raw_items, list):
        return 'refused', None, 'Support tickets slice items must be a list'

    items: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_items[:MAX_TICKETS]):
        if not isinstance(entry, dict):
            return 'refused', None, 'Support ticket item must be an object'
        item_tenant = entry.get('tenant')
        if item_tenant not in (None, '', store.tenant):
            return 'refused', None, 'Support ticket item tenant mismatch'
        tid = str(entry.get('id') or f'T-{idx + 1:03d}').strip()[:40]
        title = redact_sensitive_text(str(entry.get('title') or entry.get('message') or ''), 240)
        if not title:
            continue
        status = str(entry.get('status') or 'open').strip().lower()
        if status not in _VALID_STATUSES:
            status = 'open'
        section = str(entry.get('section') or 'ticket').strip().lower()
        if section not in _VALID_SECTIONS:
            section = 'ticket'
        tag = str(entry.get('tag') or entry.get('type') or 'TICKET').strip().upper()[:32]
        added = str(entry.get('added') or '').strip()[:32]
        items.append({
            'id': tid,
            'tag': tag,
            'section': section,
            'status': status,
            'title': title,
            'added': added,
            'urgent': section == 'urgent' or tag == 'URGENT',
        })

    open_items = [i for i in items if i['status'] == 'open']
    closed_items = [i for i in items if i['status'] != 'open']
    urgent_items = [i for i in open_items if i['urgent']]

    payload: dict[str, Any] = {
        'schema': SLICE_SCHEMA,
        'tenant': store.tenant,
        'source': str(raw.get('source') or 'CLIENT-INBOX.md'),
        'as_of': str(raw.get('as_of') or ''),
        'items': items,
        'capped': len(raw_items) > MAX_TICKETS,
        'counts': {
            'total': len(items),
            'open': len(open_items),
            'urgent': len(urgent_items),
            'closed': len(closed_items),
        },
    }
    return 'ok', payload, None

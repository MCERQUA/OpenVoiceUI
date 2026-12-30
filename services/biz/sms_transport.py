"""services/biz/sms_transport.py — read-only carrier SMS transport record reader.

Mirrors services/biz/verified_owner.py's read-only mount pattern:
  - Fixed path `/run/jambot-sms-transport/sms.jsonl` (per-tenant folder mounted `:ro` into this container only,
    never the parent directory, never writable by the container or its agent).
  - Fails closed if the path or parent is a symlink, not a regular file, not on a read-only mount,
    too large, not UTF-8, or contains any row naming another tenant.
  - Excludes admin-line traffic (`via` containing `admin`, case-insensitive) and empty or `local-` delivery IDs.
  - Deduplicates true mirrors for the same `(dir, delivery_id)` (same from, to, text, time; masked/unmasked copies
    of the same message stay one and count as masked). Any conflicting row for a delivery_id spoils ONLY that
    delivery_id (`conflicted_ids`), never the whole file and never "first row wins".
  - Records broken/unparseable line numbers (`broken_lines`, without line text) instead of killing the whole file,
    so callers can refuse proof if any broken line appears after a read-back row while ignoring earlier broken lines.
  - Tracks `dir == "delivery_failed"` records written by the delivery reconciler so a yes after a carrier-failed
    read-back is refused and late failures revoke already-filed answers back to `needs-read-back`.
"""
from __future__ import annotations

import json
import logging
import os
import stat
from datetime import datetime, timezone

from services.biz import verified_owner as _vo

logger = logging.getLogger(__name__)

PATH = '/run/jambot-sms-transport/sms.jsonl'
MAX_BYTES = 16 * 1024 * 1024


class _Bad(ValueError):
    """Why the transport record is refused. Carries no message content or phone numbers."""


def _on_read_only_mount(fd) -> bool:
    return bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY)


def _parse_iso(val) -> datetime | None:
    if not val or not isinstance(val, str):
        return None
    try:
        dt = datetime.fromisoformat(val.strip().replace('Z', '+00:00'))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _is_admin_via(via) -> bool:
    if not isinstance(via, str):
        return False
    return 'admin' in via.strip().lower()


def _valid_delivery_id(did) -> str:
    if not isinstance(did, str):
        return ''
    s = did.strip()
    sl = s.lower()
    if not s or sl.startswith('local-') or sl == '(local)' or len(s) > 128:
        return ''
    return s


def _read_raw() -> str | None:
    folder = os.path.dirname(PATH)
    if os.path.realpath(folder) != folder:
        raise _Bad('a folder of the transport record path is a link')
    try:
        fd = os.open(PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        raise _Bad('the transport record cannot be opened') from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _Bad('the transport record is not a regular file')
        if not _on_read_only_mount(fd):
            raise _Bad('the transport record is not on a read-only mount')
        if st.st_size > MAX_BYTES:
            raise _Bad('the transport record exceeds size limit')
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BYTES:
                raise _Bad('the transport record exceeds size limit')
            chunks.append(chunk)
        raw = b''.join(chunks)
    except OSError:
        raise _Bad('the transport record cannot be read') from None
    finally:
        os.close(fd)
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        raise _Bad('the transport record is not UTF-8') from None


def load(expected_tenant: str | None = None) -> tuple[dict | None, str]:
    """Load and validate the per-tenant read-only SMS transport record.

    Returns (data, 'ok') or (None, why_not), where data is:
      {'messages': [...sorted deduplicated in/out rows...],
       'failed_delivery_ids': frozenset[str],
       'conflicted_ids': frozenset[str],
       'broken_lines': tuple[int, ...]}
    """
    tenant = (expected_tenant or os.getenv('JAMBOT_TENANT') or '').strip()
    if not tenant:
        return None, 'tenant is not configured'
    try:
        raw = _read_raw()
        if raw is None:
            return None, 'there is no transport record mounted'
        dedup: dict[tuple[str, str], dict] = {}
        order: list[tuple[str, str]] = []
        seen_dir_by_id: dict[str, str] = {}
        failed_ids: set[str] = set()
        conflicted_ids: set[str] = set()
        broken_lines: list[int] = []

        for line_no, line in enumerate(raw.splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            try:
                row = json.loads(s)
            except ValueError:
                broken_lines.append(line_no)
                continue
            if not isinstance(row, dict):
                broken_lines.append(line_no)
                continue
            if row.get('tenant') != tenant:
                raise _Bad('transport record contains a row for another business')

            direction = row.get('dir')
            did = _valid_delivery_id(row.get('delivery_id'))
            if not did:
                continue  # ignore rows without a real provider delivery id (e.g. local- fallback)

            if direction == 'delivery_failed':
                failed_ids.add(did)
                continue
            if direction not in ('in', 'out'):
                continue
            via = row.get('via') or ''
            if _is_admin_via(via):
                continue  # admin-line traffic never proves a tenant value

            dt = _parse_iso(row.get('at'))
            if dt is None:
                broken_lines.append(line_no)
                continue
            frm = _vo.normalise_phone(row.get('from')) if str(row.get('from') or '').strip().startswith('+') else ''
            to = _vo.normalise_phone(row.get('to')) if str(row.get('to') or '').strip().startswith('+') else ''
            if not frm or not to:
                continue
            text = str(row.get('text') or '')
            masked = bool(row.get('masked', False))

            prev_dir = seen_dir_by_id.get(did)
            if prev_dir is not None and prev_dir != direction:
                conflicted_ids.add(did)
                continue
            seen_dir_by_id[did] = direction

            key = (direction, did)
            if key in dedup:
                prev = dedup[key]
                same_envelope = (prev['from'] == frm and prev['to'] == to and prev['_dt'] == dt)
                if same_envelope and prev['text'] == text:
                    # True mirror (same from, to, text, time): keep one, promote masked if either flagged
                    if masked:
                        prev['masked'] = True
                elif same_envelope and (prev['masked'] != masked):
                    # Masked/unmasked copies of the same message: keep one and count as masked
                    prev['masked'] = True
                else:
                    # Conflicting rows for the same delivery_id: spoil ONLY this delivery_id
                    conflicted_ids.add(did)
                continue
            rec = {
                'tenant': tenant,
                'dir': direction,
                'delivery_id': did,
                'from': frm,
                'to': to,
                'text': text,
                'masked': masked,
                'at': row.get('at'),
                'via': str(via),
                '_dt': dt,
                '_line': line_no,
            }
            dedup[key] = rec
            order.append(key)

        messages = [dedup[k] for k in order]
        messages.sort(key=lambda m: (m['_dt'], m['_line']))
        return {
            'messages': messages,
            'failed_delivery_ids': frozenset(failed_ids),
            'conflicted_ids': frozenset(conflicted_ids),
            'broken_lines': tuple(broken_lines),
        }, 'ok'
    except _Bad as exc:
        logger.error('The SMS transport record is refused: %s', exc)
        return None, str(exc)

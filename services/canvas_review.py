"""
Server-side review gate for agent-initiated canvas page changes.

When CANVAS_AGENT_REVIEW_ENABLED=true (off by default):
  - A page write marked initiated_by="agent" ("my own idea") is stored as a
    waiting version under canvas-pages/.pending/ while the live page stays
    untouched for everyone until an authenticated person presses Keep.
  - Throw away moves the waiting version aside (never deletes it).
  - A page write marked initiated_by="user" (or omitted — "asked for") applies
    live at once, saves exact pre-edit bytes synchronously (independent of the
    15s canvas_versioning watcher), and exposes one-step Undo.
  - Every stage, apply, keep, discard, undo, supersede, trash-clear, and every
    refusal is appended to canvas-pages/.review-history/events.jsonl.

All file I/O under canvas-pages/ uses Anchored (no-follow) from services.safe_open.
Nothing is ever deleted and nothing is stored in the browser.
"""

from __future__ import annotations

import hashlib
import html as _html
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from services.safe_open import Anchored, UnsafePath

logger = logging.getLogger(__name__)

PENDING_DIRNAME = '.pending'
HISTORY_DIRNAME = '.review-history'
HISTORY_FILENAME = 'events.jsonl'
UNDO_BAR_TTL_SECONDS = 3600  # show Undo bar for 1 hour; server-side Undo API stays available
MAX_DECIDED_PER_PAGE = 20    # match canvas_versioning.MAX_VERSIONS_PER_PAGE; active waiting version never touched
MAX_HISTORY_BYTES = 1_048_576  # rotate events.jsonl at 1 MB, keeping all old files

_PAGE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')

_locks_guard = threading.Lock()
_page_locks: dict[str, threading.RLock] = {}
_history_lock = threading.Lock()
_seq_lock = threading.Lock()
_seq_counter = 0


def is_enabled() -> bool:
    """Feature flag: off by default so existing clients notice nothing."""
    return os.getenv('CANVAS_AGENT_REVIEW_ENABLED', '').strip().lower() in ('1', 'true', 'yes', 'on')


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _next_seq() -> int:
    global _seq_counter
    with _seq_lock:
        _seq_counter += 1
        return _seq_counter


def _lock_for(page_id: str) -> threading.RLock:
    with _locks_guard:
        lk = _page_locks.get(page_id)
        if lk is None:
            lk = threading.RLock()
            _page_locks[page_id] = lk
        return lk


def page_lock(raw_page_id: str) -> threading.RLock:
    """Return the per-page re-entrant lock for serializing read-old + write-live + review state."""
    return _lock_for(normalize_page_id(raw_page_id))


def normalize_page_id(raw: str) -> str:
    """Return canonical page_id (without .html) or raise ValueError."""
    if not isinstance(raw, str):
        raise ValueError('invalid page_id')
    s = raw.strip()
    if s.endswith('.html') and len(s) > 5:
        s = s[:-5]
    if not _PAGE_ID_RE.fullmatch(s) or '..' in s:
        raise ValueError(f'invalid page_id: {raw!r}')
    return s


def fingerprint_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean_reason(reason: Any) -> str:
    if reason is None:
        return ''
    if not isinstance(reason, str):
        return ''
    return reason.strip()[:1000]


def _read_json(root: Path, rel: str) -> dict[str, Any] | None:
    try:
        raw = Anchored(root, rel).read_bytes()
    except (FileNotFoundError, UnsafePath, OSError):
        return None
    try:
        obj = json.loads(raw.decode('utf-8'))
        return obj if isinstance(obj, dict) else None
    except (ValueError, UnicodeDecodeError):
        return None


def _write_json(root: Path, rel: str, obj: dict[str, Any]) -> None:
    payload = json.dumps(obj, ensure_ascii=False, indent=2).encode('utf-8')
    Anchored(root, rel).atomic_write_bytes(payload, mode=0o644, create_dirs=True)


def _read_live_bytes(root: Path, filename: str) -> bytes | None:
    try:
        return Anchored(root, filename).read_bytes()
    except FileNotFoundError:
        return None
    except (UnsafePath, OSError):
        return None


def _append_history(
    root: Path,
    *,
    page_id: str,
    action: str,
    outcome: str,
    who: str,
    actor_type: str,
    fingerprint: str = '',
    reason: str = '',
    detail: str = '',
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        'ts': _now_iso(),
        'who': who or 'unknown',
        'actor_type': actor_type or 'unknown',
        'page_id': page_id,
        'fingerprint': fingerprint or '',
        'action': action,
        'outcome': outcome,
        'reason': _clean_reason(reason),
        'detail': (detail or '')[:500],
    }
    if extra:
        event['extra'] = extra
    line = (json.dumps(event, ensure_ascii=False) + '\n').encode('utf-8')
    rel = f'{HISTORY_DIRNAME}/{HISTORY_FILENAME}'
    with _history_lock:
        try:
            anchor = Anchored(root, rel)
            try:
                st = anchor.stat()
                if st.st_size >= MAX_HISTORY_BYTES:
                    rot_rel = f'{HISTORY_DIRNAME}/events.{int(time.time())}.{_next_seq()}.jsonl'
                    anchor.rename(rot_rel)
            except (FileNotFoundError, UnsafePath, OSError):
                pass
            Anchored(root, rel).append_bytes(line, mode=0o644, create_dirs=True)
        except Exception as exc:
            logger.warning('[canvas-review] history append failed for %s: %s', page_id, exc)
    return event


def record_refusal(
    root: Path,
    *,
    page_id: str,
    action: str,
    who: str,
    actor_type: str,
    detail: str,
    fingerprint: str = '',
    reason: str = '',
) -> dict[str, Any]:
    """Record a refused review/undo action in the shared server history."""
    try:
        pid = normalize_page_id(page_id)
    except ValueError:
        pid = str(page_id or '')[:128]
    return _append_history(
        root,
        page_id=pid,
        action=action,
        outcome='refused',
        who=who,
        actor_type=actor_type,
        fingerprint=fingerprint,
        reason=reason,
        detail=detail,
    )


def list_history(root: Path, page_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Return history events newest-first (optionally filtered to one page_id)."""
    want_pid = normalize_page_id(page_id) if page_id else None
    rel = f'{HISTORY_DIRNAME}/{HISTORY_FILENAME}'
    try:
        raw = Anchored(root, rel).read_bytes()
    except (FileNotFoundError, UnsafePath, OSError):
        return []
    events: list[dict[str, Any]] = []
    for line in raw.decode('utf-8', errors='replace').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if want_pid and ev.get('page_id') != want_pid:
            continue
        events.append(ev)
    events.reverse()
    return events[: max(1, min(int(limit), 500))]


def _pending_meta_rel(page_id: str) -> str:
    return f'{PENDING_DIRNAME}/{page_id}.json'


def _undo_meta_rel(page_id: str) -> str:
    return f'{PENDING_DIRNAME}/undo/{page_id}.json'


def _has_history_archives(root: Path) -> bool:
    """True if rotated events.*.jsonl archive files exist alongside events.jsonl."""
    try:
        for ent in Anchored(root, HISTORY_DIRNAME).iterdir():
            if ent.name.startswith('events.') and ent.name.endswith('.jsonl') and ent.name != HISTORY_FILENAME:
                return True
    except (FileNotFoundError, UnsafePath, OSError):
        pass
    return False


def _decided_name_re(page_id: str, kind: str) -> re.Pattern[str]:
    esc = re.escape(page_id)
    if kind == 'html':
        return re.compile(rf'^{esc}\.[0-9a-f]{{12}}\.\d+\.html$')
    return re.compile(rf'^{esc}\.\d+\.\d+\.(?:[0-9a-f]{{12}}|none)\.json$')


def _prune_decided(
    root: Path,
    bucket_rel: str,
    page_id: str,
    keep_names: set[str] | None = None,
    kind: str = 'json',
) -> None:
    """Keep the newest MAX_DECIDED_PER_PAGE decided artifacts for exact page_id; never touch keep_names."""
    pat = _decided_name_re(page_id, kind)
    protected = keep_names or set()
    try:
        entries = list(Anchored(root, bucket_rel).iterdir())
    except (FileNotFoundError, UnsafePath, OSError):
        return
    mine: list[tuple[float, str, Anchored]] = []
    for ent in entries:
        name = ent.name
        if not pat.fullmatch(name) or name in protected:
            continue
        try:
            st = ent.lstat()
        except (FileNotFoundError, UnsafePath, OSError):
            continue
        mine.append((st.st_mtime, name, ent))
    if len(mine) <= MAX_DECIDED_PER_PAGE:
        return
    mine.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for _mtime, name, _ent in mine[MAX_DECIDED_PER_PAGE:]:
        try:
            Anchored(root, f'{bucket_rel}/{name}').unlink(missing_ok=True)
        except (UnsafePath, OSError):
            pass


def _active_protected_names(root: Path, page_id: str) -> tuple[set[str], set[str]]:
    """Return (protected_version_names, protected_undo_names) for active pointers so pruning never touches them."""
    prot_ver: set[str] = set()
    prot_undo: set[str] = set()
    rec = _read_json(root, _pending_meta_rel(page_id))
    if rec and rec.get('active') and isinstance(rec.get('content_rel'), str):
        prot_ver.add(Path(rec['content_rel']).name)
    urec = _read_json(root, _undo_meta_rel(page_id))
    if urec and urec.get('active') and isinstance(urec.get('prev_content_rel'), str):
        prot_undo.add(Path(urec['prev_content_rel']).name)
    return prot_ver, prot_undo


def _archive_record(root: Path, bucket: str, page_id: str, rec: dict[str, Any], extra: dict[str, Any]) -> str:
    ts = int(time.time())
    seq = _next_seq()
    fp12 = (rec.get('fingerprint') or 'none')[:12]
    arch_rel = f'{PENDING_DIRNAME}/{bucket}/{page_id}.{ts}.{seq}.{fp12}.json'
    archived = dict(rec)
    archived.update(extra)
    archived['active'] = False
    archived['archived_at'] = _now_iso()
    _write_json(root, arch_rel, archived)
    _prune_decided(root, f'{PENDING_DIRNAME}/{bucket}', page_id, kind='json')
    prot_ver, _ = _active_protected_names(root, page_id)
    if isinstance(rec.get('content_rel'), str):
        prot_ver.discard(Path(rec['content_rel']).name)
    _prune_decided(root, f'{PENDING_DIRNAME}/versions', page_id, keep_names=prot_ver, kind='html')
    return arch_rel


def stage_agent_change(
    root: Path,
    filename: str,
    html_content: str,
    title: str,
    staged_by: str = 'agent',
) -> dict[str, Any]:
    """Store an agent-initiated page edit as a waiting version without touching live HTML."""
    page_id = normalize_page_id(filename)
    clean_filename = f'{page_id}.html'
    html_bytes = html_content.encode('utf-8') if isinstance(html_content, str) else bytes(html_content)
    fp = fingerprint_bytes(html_bytes)

    with _lock_for(page_id):
        live_bytes = _read_live_bytes(root, clean_filename)
        base_fp = fingerprint_bytes(live_bytes) if live_bytes is not None else None
        is_new_page = live_bytes is None

        # If a waiting version already exists, archive it (never delete!) before replacing active pointer.
        prev = _read_json(root, _pending_meta_rel(page_id))
        superseded_fp = None
        if prev and prev.get('active'):
            superseded_fp = prev.get('fingerprint') or ''
            _archive_record(
                root,
                'superseded',
                page_id,
                prev,
                {'status': 'superseded', 'superseded_by_fingerprint': fp},
            )
            _append_history(
                root,
                page_id=page_id,
                action='superseded',
                outcome='ok',
                who=staged_by,
                actor_type='agent',
                fingerprint=superseded_fp,
                detail=f'superseded by {fp[:12]}',
            )

        seq = _next_seq()
        content_rel = f'{PENDING_DIRNAME}/versions/{page_id}.{fp[:12]}.{seq}.html'
        Anchored(root, content_rel).atomic_write_bytes(html_bytes, mode=0o644, create_dirs=True)

        rec: dict[str, Any] = {
            'active': True,
            'status': 'pending',
            'page_id': page_id,
            'filename': clean_filename,
            'title': title or page_id,
            'fingerprint': fp,
            'base_fingerprint': base_fp,
            'is_new_page': is_new_page,
            'content_rel': content_rel,
            'staged_by': staged_by or 'agent',
            'created_at': _now_iso(),
            'byte_length': len(html_bytes),
        }
        if superseded_fp:
            rec['previous_pending_fingerprint'] = superseded_fp
        _write_json(root, _pending_meta_rel(page_id), rec)

        _append_history(
            root,
            page_id=page_id,
            action='staged',
            outcome='ok',
            who=staged_by,
            actor_type='agent',
            fingerprint=fp,
            detail=f'base={base_fp[:12] if base_fp else "new"} bytes={len(html_bytes)}',
        )
        return rec


def record_asked_change(
    root: Path,
    filename: str,
    prev_bytes: bytes | None,
    new_bytes: bytes,
    title: str,
    who: str,
    actor_type: str,
    action: str = 'applied_asked',
) -> dict[str, Any]:
    """Record an immediately-applied change (asked-for or brand-new page) and save exact pre-edit bytes for 1-step Undo."""
    page_id = normalize_page_id(filename)
    clean_filename = f'{page_id}.html'
    after_fp = fingerprint_bytes(new_bytes)
    prev_fp = fingerprint_bytes(prev_bytes) if prev_bytes is not None else None

    with _lock_for(page_id):
        prev_rel = None
        if prev_bytes is not None:
            seq = _next_seq()
            prev_rel = f'{PENDING_DIRNAME}/undo/{page_id}.{prev_fp[:12]}.{seq}.html'
            Anchored(root, prev_rel).atomic_write_bytes(prev_bytes, mode=0o644, create_dirs=True)

        undo_rec: dict[str, Any] = {
            'active': prev_bytes is not None,
            'status': 'available' if prev_bytes is not None else 'new_page',
            'page_id': page_id,
            'filename': clean_filename,
            'title': title or page_id,
            'after_fingerprint': after_fp,
            'prev_fingerprint': prev_fp,
            'prev_content_rel': prev_rel,
            'applied_by': who or 'unknown',
            'actor_type': actor_type or 'unknown',
            'applied_at': _now_iso(),
        }
        _write_json(root, _undo_meta_rel(page_id), undo_rec)
        _, prot_undo = _active_protected_names(root, page_id)
        prot_undo.add(f'{page_id}.json')
        _prune_decided(root, f'{PENDING_DIRNAME}/undo', page_id, keep_names=prot_undo, kind='html')

        _append_history(
            root,
            page_id=page_id,
            action=action,
            outcome='ok',
            who=who,
            actor_type=actor_type,
            fingerprint=after_fp,
            detail=f'prev={prev_fp[:12] if prev_fp else "new"}',
        )
        return undo_rec


def get_pending(root: Path, page_id: str) -> dict[str, Any] | None:
    """Return active waiting version metadata (plus live_changed flag) or None."""
    pid = normalize_page_id(page_id)
    rec = _read_json(root, _pending_meta_rel(pid))
    if not rec or not rec.get('active'):
        return None
    live_bytes = _read_live_bytes(root, f'{pid}.html')
    current_live_fp = fingerprint_bytes(live_bytes) if live_bytes is not None else None
    base_fp = rec.get('base_fingerprint')
    live_trashed = (not rec.get('is_new_page')) and (live_bytes is None)
    live_changed = (not live_trashed) and (current_live_fp != base_fp)
    out = dict(rec)
    out['current_live_fingerprint'] = current_live_fp
    out['live_changed'] = live_changed
    out['live_trashed'] = live_trashed
    return out


def get_pending_html(root: Path, page_id: str) -> bytes | None:
    """Return waiting version HTML bytes or None."""
    pid = normalize_page_id(page_id)
    rec = _read_json(root, _pending_meta_rel(pid))
    if not rec or not rec.get('active'):
        return None
    content_rel = rec.get('content_rel')
    if not isinstance(content_rel, str) or not content_rel:
        return None
    try:
        return Anchored(root, content_rel).read_bytes()
    except (FileNotFoundError, UnsafePath, OSError):
        return None


def get_undo_state(root: Path, page_id: str) -> dict[str, Any] | None:
    """Return active undo info if a 1-step Undo is still valid for the current live page."""
    pid = normalize_page_id(page_id)
    rec = _read_json(root, _undo_meta_rel(pid))
    if not rec or not rec.get('active') or not rec.get('prev_content_rel'):
        return None
    live_bytes = _read_live_bytes(root, f'{pid}.html')
    if live_bytes is None:
        return None
    if fingerprint_bytes(live_bytes) != rec.get('after_fingerprint'):
        return None
    return dict(rec)


def keep_pending(
    root: Path,
    page_id: str,
    fingerprint: str,
    who: str,
    reason: str = '',
    force: bool = False,
    write_live_fn: Callable[[Path, str], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """Promote the waiting version to live if fingerprint and base_fingerprint match."""
    pid = normalize_page_id(page_id)
    clean_filename = f'{pid}.html'
    fp_req = (fingerprint or '').strip()
    clean_reason = _clean_reason(reason)

    with _lock_for(pid):
        rec = _read_json(root, _pending_meta_rel(pid))
        if not rec or not rec.get('active'):
            status_hint = (rec or {}).get('status') or 'none'
            code = 'page_trashed' if status_hint == 'page_trashed' else 'no_pending_version'
            http_status = 409 if status_hint == 'page_trashed' else 404
            record_refusal(
                root,
                page_id=pid,
                action='keep',
                who=who,
                actor_type='human',
                fingerprint=fp_req,
                reason=clean_reason,
                detail=f'{code} (last_status={status_hint})',
            )
            return {'error': f'No waiting version for this page ({code})', 'code': code}, http_status

        actual_fp = rec.get('fingerprint') or ''
        if not fp_req or fp_req != actual_fp:
            record_refusal(
                root,
                page_id=pid,
                action='keep',
                who=who,
                actor_type='human',
                fingerprint=fp_req,
                reason=clean_reason,
                detail=f'fingerprint_mismatch expected={actual_fp[:12]}',
            )
            return {
                'error': 'Waiting version changed since you viewed it; reload and review the latest version',
                'code': 'fingerprint_mismatch',
                'expected_fingerprint': actual_fp,
            }, 409

        live_bytes = _read_live_bytes(root, clean_filename)
        if (not rec.get('is_new_page')) and live_bytes is None:
            _archive_record(root, 'discarded', pid, rec, {'status': 'page_trashed', 'reason': 'page_trashed'})
            _write_json(root, _pending_meta_rel(pid), {
                'active': False, 'status': 'page_trashed', 'page_id': pid, 'fingerprint': actual_fp, 'updated_at': _now_iso(),
            })
            record_refusal(
                root,
                page_id=pid,
                action='keep',
                who=who,
                actor_type='human',
                fingerprint=actual_fp,
                reason=clean_reason,
                detail='page_trashed',
            )
            return {'error': 'This page was moved to the bin; waiting version cannot be applied', 'code': 'page_trashed'}, 409

        current_live_fp = fingerprint_bytes(live_bytes) if live_bytes is not None else None
        base_fp = rec.get('base_fingerprint')
        if (not force) and (current_live_fp != base_fp):
            record_refusal(
                root,
                page_id=pid,
                action='keep',
                who=who,
                actor_type='human',
                fingerprint=actual_fp,
                reason=clean_reason,
                detail=f'owner_edited_since_staged base={str(base_fp)[:12]} live={str(current_live_fp)[:12]}',
            )
            return {
                'error': 'The live page was edited after this waiting version was made; refusing to overwrite your edit',
                'code': 'owner_edited_since_staged',
                'base_fingerprint': base_fp,
                'current_live_fingerprint': current_live_fp,
            }, 409

        content_rel = rec.get('content_rel') or ''
        try:
            waiting_bytes = Anchored(root, content_rel).read_bytes()
        except (FileNotFoundError, UnsafePath, OSError):
            record_refusal(
                root,
                page_id=pid,
                action='keep',
                who=who,
                actor_type='human',
                fingerprint=actual_fp,
                reason=clean_reason,
                detail='waiting_content_missing',
            )
            return {'error': 'Waiting version file is missing', 'code': 'waiting_content_missing'}, 500

        # Save exact pre-keep bytes for 1-step Undo before touching live page.
        prev_rel = None
        if live_bytes is not None:
            seq = _next_seq()
            prev_rel = f'{PENDING_DIRNAME}/undo/{pid}.{current_live_fp[:12]}.{seq}.html'
            Anchored(root, prev_rel).atomic_write_bytes(live_bytes, mode=0o644, create_dirs=True)

        if write_live_fn is not None:
            write_live_fn(root / clean_filename, waiting_bytes.decode('utf-8'))
        else:
            Anchored(root, clean_filename).atomic_write_bytes(waiting_bytes, mode=0o666)

        _write_json(root, _undo_meta_rel(pid), {
            'active': live_bytes is not None,
            'status': 'available' if live_bytes is not None else 'new_page',
            'page_id': pid,
            'filename': clean_filename,
            'title': rec.get('title') or pid,
            'after_fingerprint': actual_fp,
            'prev_fingerprint': current_live_fp,
            'prev_content_rel': prev_rel,
            'applied_by': who,
            'actor_type': 'human',
            'applied_at': _now_iso(),
        })

        _archive_record(root, 'kept', pid, rec, {'status': 'kept', 'kept_by': who, 'reason': clean_reason})
        _write_json(root, _pending_meta_rel(pid), {
            'active': False, 'status': 'kept', 'page_id': pid, 'fingerprint': actual_fp, 'kept_by': who, 'updated_at': _now_iso(),
        })
        _append_history(
            root,
            page_id=pid,
            action='keep',
            outcome='ok',
            who=who,
            actor_type='human',
            fingerprint=actual_fp,
            reason=clean_reason,
            detail=f'forced={bool(force)}',
        )
        return {
            'status': 'kept',
            'page_id': pid,
            'filename': clean_filename,
            'fingerprint': actual_fp,
            'title': rec.get('title') or pid,
            'undo_available': live_bytes is not None,
        }, 200


def discard_pending(
    root: Path,
    page_id: str,
    fingerprint: str,
    who: str,
    reason: str = '',
) -> tuple[dict[str, Any], int]:
    """Set the waiting version aside (never delete it) and record the decision."""
    pid = normalize_page_id(page_id)
    fp_req = (fingerprint or '').strip()
    clean_reason = _clean_reason(reason)

    with _lock_for(pid):
        rec = _read_json(root, _pending_meta_rel(pid))
        if not rec or not rec.get('active'):
            record_refusal(
                root,
                page_id=pid,
                action='discard',
                who=who,
                actor_type='human',
                fingerprint=fp_req,
                reason=clean_reason,
                detail='no_pending_version',
            )
            return {'error': 'No waiting version for this page', 'code': 'no_pending_version'}, 404

        actual_fp = rec.get('fingerprint') or ''
        if not fp_req or fp_req != actual_fp:
            record_refusal(
                root,
                page_id=pid,
                action='discard',
                who=who,
                actor_type='human',
                fingerprint=fp_req,
                reason=clean_reason,
                detail=f'fingerprint_mismatch expected={actual_fp[:12]}',
            )
            return {
                'error': 'Waiting version changed since you viewed it',
                'code': 'fingerprint_mismatch',
                'expected_fingerprint': actual_fp,
            }, 409

        arch_rel = _archive_record(
            root, 'discarded', pid, rec, {'status': 'discarded', 'discarded_by': who, 'reason': clean_reason},
        )
        _write_json(root, _pending_meta_rel(pid), {
            'active': False, 'status': 'discarded', 'page_id': pid, 'fingerprint': actual_fp,
            'discarded_by': who, 'archived_meta': arch_rel, 'updated_at': _now_iso(),
        })
        _append_history(
            root,
            page_id=pid,
            action='discard',
            outcome='ok',
            who=who,
            actor_type='human',
            fingerprint=actual_fp,
            reason=clean_reason,
            detail=f'archived={arch_rel}',
        )
        return {
            'status': 'discarded',
            'page_id': pid,
            'fingerprint': actual_fp,
            'archived_meta': arch_rel,
        }, 200


def clear_pending_on_trash(root: Path, page_id: str, who: str, actor_type: str) -> bool:
    """When a page is moved to the bin, set aside any waiting version (never delete)."""
    try:
        pid = normalize_page_id(page_id)
    except ValueError:
        return False
    with _lock_for(pid):
        rec = _read_json(root, _pending_meta_rel(pid))
        if not rec or not rec.get('active'):
            return False
        actual_fp = rec.get('fingerprint') or ''
        arch_rel = _archive_record(
            root, 'discarded', pid, rec, {'status': 'page_trashed', 'discarded_by': who, 'reason': 'page_trashed'},
        )
        _write_json(root, _pending_meta_rel(pid), {
            'active': False, 'status': 'page_trashed', 'page_id': pid, 'fingerprint': actual_fp,
            'archived_meta': arch_rel, 'updated_at': _now_iso(),
        })
        _append_history(
            root,
            page_id=pid,
            action='trashed_cleared',
            outcome='ok',
            who=who,
            actor_type=actor_type,
            fingerprint=actual_fp,
            reason='page_trashed',
            detail=f'archived={arch_rel}',
        )
        return True


def undo_last_change(
    root: Path,
    page_id: str,
    who: str,
    fingerprint: str | None = None,
    reason: str = '',
    write_live_fn: Callable[[Path, str], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """One-step Undo for the most recent asked-for (or kept) change on this page."""
    pid = normalize_page_id(page_id)
    clean_filename = f'{pid}.html'
    clean_reason = _clean_reason(reason)

    with _lock_for(pid):
        rec = _read_json(root, _undo_meta_rel(pid))
        if not rec or not rec.get('active') or not rec.get('prev_content_rel'):
            record_refusal(
                root,
                page_id=pid,
                action='undo',
                who=who,
                actor_type='human',
                fingerprint=fingerprint or '',
                reason=clean_reason,
                detail='nothing_to_undo',
            )
            return {'error': 'Nothing to undo for this page', 'code': 'nothing_to_undo'}, 404

        after_fp = rec.get('after_fingerprint') or ''
        if fingerprint and fingerprint.strip() != after_fp:
            record_refusal(
                root,
                page_id=pid,
                action='undo',
                who=who,
                actor_type='human',
                fingerprint=fingerprint,
                reason=clean_reason,
                detail=f'fingerprint_mismatch expected={after_fp[:12]}',
            )
            return {'error': 'Page changed since this undo was offered', 'code': 'fingerprint_mismatch'}, 409

        live_bytes = _read_live_bytes(root, clean_filename)
        if live_bytes is None:
            record_refusal(
                root,
                page_id=pid,
                action='undo',
                who=who,
                actor_type='human',
                fingerprint=after_fp,
                reason=clean_reason,
                detail='page_trashed',
            )
            return {'error': 'Page no longer exists on disk', 'code': 'page_trashed'}, 409

        if fingerprint_bytes(live_bytes) != after_fp:
            record_refusal(
                root,
                page_id=pid,
                action='undo',
                who=who,
                actor_type='human',
                fingerprint=after_fp,
                reason=clean_reason,
                detail='page_modified_since_edit',
            )
            return {'error': 'Page was edited again after that change; refusing to overwrite', 'code': 'page_modified_since_edit'}, 409

        try:
            prev_bytes = Anchored(root, rec['prev_content_rel']).read_bytes()
        except (FileNotFoundError, UnsafePath, OSError):
            record_refusal(
                root,
                page_id=pid,
                action='undo',
                who=who,
                actor_type='human',
                fingerprint=after_fp,
                reason=clean_reason,
                detail='undo_snapshot_missing',
            )
            return {'error': 'Undo snapshot missing', 'code': 'undo_snapshot_missing'}, 500

        if write_live_fn is not None:
            write_live_fn(root / clean_filename, prev_bytes.decode('utf-8'))
        else:
            Anchored(root, clean_filename).atomic_write_bytes(prev_bytes, mode=0o666)

        _write_json(root, _undo_meta_rel(pid), {
            'active': False,
            'status': 'undone',
            'page_id': pid,
            'undone_from_fingerprint': after_fp,
            'restored_fingerprint': rec.get('prev_fingerprint'),
            'undone_by': who,
            'updated_at': _now_iso(),
        })
        _append_history(
            root,
            page_id=pid,
            action='undo',
            outcome='ok',
            who=who,
            actor_type='human',
            fingerprint=rec.get('prev_fingerprint') or '',
            reason=clean_reason,
            detail=f'reverted_from={after_fp[:12]}',
        )
        return {
            'status': 'undone',
            'page_id': pid,
            'restored_fingerprint': rec.get('prev_fingerprint'),
            'reverted_from_fingerprint': after_fp,
        }, 200


def _undo_bar_within_ttl(undo_rec: dict[str, Any], now: datetime | None = None) -> bool:
    """True if the Undo bar should still be shown (within UNDO_BAR_TTL_SECONDS of applied_at)."""
    applied = undo_rec.get('applied_at')
    if not isinstance(applied, str) or not applied:
        return False
    try:
        dt = datetime.fromisoformat(applied.replace('Z', '+00:00'))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    cur = now if now is not None else datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    age = (cur - dt).total_seconds()
    return 0 <= age <= UNDO_BAR_TTL_SECONDS


def review_bar_injection(
    root: Path,
    page_id: str,
    viewer_is_human: bool = False,
    now: datetime | None = None,
) -> bytes:
    """Return an HTML/CSS/JS bar snippet for the page's own top bar, or b'' when inactive.

    Never injected when CANVAS_AGENT_REVIEW_ENABLED is off, never for unauthenticated
    visitors or agents, and uses zero browser storage (no localStorage/sessionStorage/cookies).
    """
    if not is_enabled() or not viewer_is_human:
        return b''
    try:
        pid = normalize_page_id(page_id)
    except ValueError:
        return b''

    pending = get_pending(root, pid)
    undo = None if pending else get_undo_state(root, pid)
    if undo is not None and not _undo_bar_within_ttl(undo, now=now):
        undo = None
    if not pending and not undo:
        return b''

    pid_esc = _html.escape(pid, quote=True)
    if pending:
        fp = _html.escape(pending.get('fingerprint', ''), quote=True)
        live_changed = bool(pending.get('live_changed'))
        conflict_html = (
            '<span class="ovui-rb-badge">Edited since draft</span>' if live_changed else ''
        )
        snippet = f"""
<style id="ovui-agent-review-style">
#ovui-agent-review-bar{{position:sticky;top:0;z-index:2147483000;box-sizing:border-box;width:100%;background:#0f172a;color:#f8fafc;border-bottom:2px solid #d97706;padding:10px 14px;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:14px;line-height:1.35;box-shadow:0 4px 16px rgba(15,23,42,.28)}}
#ovui-agent-review-bar .ovui-rb-row{{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;max-width:1280px;margin:0 auto}}
#ovui-agent-review-bar .ovui-rb-left{{display:flex;align-items:center;gap:8px;min-width:0;flex:1 1 220px}}
#ovui-agent-review-bar .ovui-rb-dot{{width:10px;height:10px;border-radius:50%;background:#f59e0b;flex:0 0 auto}}
#ovui-agent-review-bar .ovui-rb-title{{font-weight:600;color:#ffffff}}
#ovui-agent-review-bar .ovui-rb-badge{{background:#b45309;color:#fffbeb;font-size:12px;font-weight:600;padding:2px 8px;border-radius:999px;white-space:nowrap}}
#ovui-agent-review-bar .ovui-rb-actions{{display:flex;flex-wrap:wrap;align-items:center;gap:8px}}
#ovui-agent-review-bar .ovui-rb-reason{{background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:6px;padding:7px 10px;font-size:13px;min-width:160px;flex:1 1 160px}}
#ovui-agent-review-bar .ovui-rb-reason::placeholder{{color:#94a3b8}}
#ovui-agent-review-bar .ovui-rb-btn{{appearance:none;border:0;border-radius:6px;padding:8px 14px;min-height:38px;font-size:13px;font-weight:600;cursor:pointer;white-space:nowrap}}
#ovui-agent-review-bar .ovui-rb-preview{{background:#334155;color:#f8fafc;border:1px solid #64748b}}
#ovui-agent-review-bar .ovui-rb-keep{{background:#059669;color:#ffffff}}
#ovui-agent-review-bar .ovui-rb-discard{{background:#1e293b;color:#fca5a5;border:1px solid #ef4444}}
#ovui-agent-review-bar .ovui-rb-btn:disabled{{opacity:.55;cursor:wait}}
#ovui-agent-review-bar .ovui-rb-msg{{width:100%;font-size:12px;color:#fde68a;margin-top:4px;display:none}}
#ovui-agent-review-preview-wrap{{display:none;max-width:1280px;margin:10px auto 0;border:1px solid #475569;border-radius:8px;overflow:hidden;background:#ffffff}}
#ovui-agent-review-preview-wrap iframe{{display:block;width:100%;height:55vh;border:0;background:#ffffff}}
@media (max-width:640px){{#ovui-agent-review-bar{{padding:10px 12px}}#ovui-agent-review-bar .ovui-rb-actions{{width:100%}}#ovui-agent-review-bar .ovui-rb-reason{{flex:1 1 100%;min-width:0}}#ovui-agent-review-bar .ovui-rb-btn{{flex:1 1 auto;min-height:44px;text-align:center}}}}
</style>
<div id="ovui-agent-review-bar" data-mode="pending" data-page-id="{pid_esc}" data-fingerprint="{fp}">
  <div class="ovui-rb-row">
    <div class="ovui-rb-left">
      <span class="ovui-rb-dot" aria-hidden="true"></span>
      <span class="ovui-rb-title">Your agent suggests a change to this page</span>
      {conflict_html}
    </div>
    <div class="ovui-rb-actions">
      <input type="text" class="ovui-rb-reason" id="ovui-rb-reason" placeholder="Reason (optional)" maxlength="400" aria-label="Optional reason">
      <button type="button" class="ovui-rb-btn ovui-rb-preview" id="ovui-rb-preview">Preview</button>
      <button type="button" class="ovui-rb-btn ovui-rb-keep" id="ovui-rb-keep">Keep</button>
      <button type="button" class="ovui-rb-btn ovui-rb-discard" id="ovui-rb-discard">Throw away</button>
    </div>
  </div>
  <div class="ovui-rb-msg" id="ovui-rb-msg" role="status"></div>
  <div id="ovui-agent-review-preview-wrap">
    <iframe id="ovui-rb-iframe" title="Waiting version preview" sandbox="allow-same-origin"></iframe>
  </div>
</div>
<script id="ovui-agent-review-script">
(function(){{
  var bar=document.getElementById('ovui-agent-review-bar');
  if(!bar)return;
  if(document.body&&document.body.firstChild!==bar){{document.body.insertBefore(bar,document.body.firstChild);}}
  var pid=bar.getAttribute('data-page-id');
  var fp=bar.getAttribute('data-fingerprint');
  var msg=document.getElementById('ovui-rb-msg');
  var reasonEl=document.getElementById('ovui-rb-reason');
  var keepBtn=document.getElementById('ovui-rb-keep');
  var discBtn=document.getElementById('ovui-rb-discard');
  var prevBtn=document.getElementById('ovui-rb-preview');
  var wrap=document.getElementById('ovui-agent-review-preview-wrap');
  var frame=document.getElementById('ovui-rb-iframe');
  function showMsg(t){{msg.textContent=t;msg.style.display='block';}}
  function busy(b){{keepBtn.disabled=b;discBtn.disabled=b;}}
  prevBtn.addEventListener('click',function(){{
    var open=wrap.style.display==='block';
    if(open){{wrap.style.display='none';prevBtn.textContent='Preview';return;}}
    if(!frame.getAttribute('src')){{frame.setAttribute('src','/api/canvas/pages/'+encodeURIComponent(pid)+'/pending/preview');}}
    wrap.style.display='block';
    prevBtn.textContent='Hide preview';
  }});
  function act(action){{
    busy(true);
    fetch('/api/canvas/pages/'+encodeURIComponent(pid)+'/pending/'+action,{{
      method:'POST',
      headers:{{'Content-Type':'application/json'}},
      credentials:'same-origin',
      body:JSON.stringify({{fingerprint:fp,reason:(reasonEl.value||'').trim()}})
    }}).then(function(r){{return r.json().then(function(d){{return{{ok:r.ok,status:r.status,data:d}};}});}})
    .then(function(res){{
      if(res.ok){{window.location.reload();return;}}
      busy(false);
      showMsg((res.data&&res.data.error)||('Request refused ('+res.status+')'));
    }}).catch(function(){{busy(false);showMsg('Could not reach server');}});
  }}
  keepBtn.addEventListener('click',function(){{act('keep');}});
  discBtn.addEventListener('click',function(){{act('discard');}});
}})();
</script>
"""
        return snippet.encode('utf-8')

    # Asked-for change with 1-step Undo available
    after_fp = _html.escape(undo.get('after_fingerprint', ''), quote=True)
    snippet = f"""
<style id="ovui-agent-review-style">
#ovui-agent-review-bar{{position:sticky;top:0;z-index:2147483000;box-sizing:border-box;width:100%;background:#0f172a;color:#f8fafc;border-bottom:2px solid #0284c7;padding:8px 14px;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:14px;line-height:1.35}}
#ovui-agent-review-bar .ovui-rb-row{{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;max-width:1280px;margin:0 auto}}
#ovui-agent-review-bar .ovui-rb-left{{display:flex;align-items:center;gap:8px}}
#ovui-agent-review-bar .ovui-rb-dot{{width:9px;height:9px;border-radius:50%;background:#38bdf8;flex:0 0 auto}}
#ovui-agent-review-bar .ovui-rb-btn{{appearance:none;border:0;border-radius:6px;padding:7px 14px;min-height:36px;font-size:13px;font-weight:600;cursor:pointer;background:#0284c7;color:#ffffff}}
#ovui-agent-review-bar .ovui-rb-btn:disabled{{opacity:.55;cursor:wait}}
#ovui-agent-review-bar .ovui-rb-msg{{width:100%;font-size:12px;color:#fde68a;margin-top:4px;display:none}}
@media (max-width:640px){{#ovui-agent-review-bar .ovui-rb-btn{{min-height:44px;width:100%}}}}
</style>
<div id="ovui-agent-review-bar" data-mode="undo" data-page-id="{pid_esc}" data-fingerprint="{after_fp}">
  <div class="ovui-rb-row">
    <div class="ovui-rb-left">
      <span class="ovui-rb-dot" aria-hidden="true"></span>
      <span>Updated as requested</span>
    </div>
    <button type="button" class="ovui-rb-btn" id="ovui-rb-undo">Undo</button>
  </div>
  <div class="ovui-rb-msg" id="ovui-rb-msg" role="status"></div>
</div>
<script id="ovui-agent-review-script">
(function(){{
  var bar=document.getElementById('ovui-agent-review-bar');
  if(!bar)return;
  if(document.body&&document.body.firstChild!==bar){{document.body.insertBefore(bar,document.body.firstChild);}}
  var pid=bar.getAttribute('data-page-id');
  var fp=bar.getAttribute('data-fingerprint');
  var btn=document.getElementById('ovui-rb-undo');
  var msg=document.getElementById('ovui-rb-msg');
  btn.addEventListener('click',function(){{
    btn.disabled=true;
    fetch('/api/canvas/pages/'+encodeURIComponent(pid)+'/undo',{{
      method:'POST',
      headers:{{'Content-Type':'application/json'}},
      credentials:'same-origin',
      body:JSON.stringify({{fingerprint:fp}})
    }}).then(function(r){{return r.json().then(function(d){{return{{ok:r.ok,status:r.status,data:d}};}});}})
    .then(function(res){{
      if(res.ok){{window.location.reload();return;}}
      btn.disabled=false;
      msg.textContent=(res.data&&res.data.error)||('Undo refused ('+res.status+')');
      msg.style.display='block';
    }}).catch(function(){{btn.disabled=false;msg.textContent='Could not reach server';msg.style.display='block';}});
  }});
}})();
</script>
"""
    return snippet.encode('utf-8')

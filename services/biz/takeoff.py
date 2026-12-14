"""services/biz/takeoff.py — Per-tenant Takeoff service layer (P2 read + view-state + state routes).

Implements docs/jambot/jamdash-takeoff-contract.md (P0 rev4 — G1-G14, N1-N7, C1-C8, R1-R5)
and host ruling 480 (G3 Option b: <db_dir>/takeoff -> /app/runtime/db/takeoff).

Security & honesty guarantees:
  * Tenant identity comes ONLY from the server container's verified tenant (JAMBOT_TENANT /
    store.tenant). Every loaded projection document is cross-checked for tenant match
    (mismatch -> 403 tenant_mismatch).
  * Strict identifier regexes (job_id, rev, proof_id) + realpath containment + symlink refusal
    keep every file read/write strictly inside <TAKEOFF_ROOT>.
  * Fail-closed price scrubber (G10/N6, host ruling 468): any projection/state carrying pricing
    keys or currency symbols ('$') is rejected 422 price_content_refused (only quote_handoff_url
    and quote_engine_configured are allowlisted).
  * Multi-tier revision_hash consistency (host-clone 464 #3): public.json and rev-<rev>/detail.json
    (or brief.json) with mismatched revision_hash return HTTP 409 revision_hash_mismatch.
  * Owner-facing status vocabulary (host ruling 463): only queued, processing, needs_review,
    done, failed, previous ("Previous - ready to process": an earlier job kept on file), or
    honest unknown ("Checking") — internal lane states like "foggy" never leak.
  * View-state filenames are ALWAYS sha256(session_key).json — never raw session/user IDs (G6/N5).
  * R1 provenance on state.json writes: via in {'touch', 'voice', 'agent'}; agent-entered writes
    without an owner voice_turn_id are forced confirmed=False ("entered by your assistant, not
    confirmed") and owner_answer_eligible=False.
  * Missing/empty takeoff folder returns a clean empty 200 list (is_sample_fixture=False) — never
    silent fallback to sample/fixture data (G7).
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import math
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from services.safe_open import Anchored

logger = logging.getLogger(__name__)

TENANT_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
JOB_ID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{2,63}$')
REV_PARAM_RE = re.compile(r'^(?:rev-)?[a-z0-9][a-z0-9._-]{0,31}$')
REV_DIR_RE = re.compile(r'^rev-[a-z0-9][a-z0-9._-]{0,31}$')
PROOF_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
ID_TOKEN_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$')

MAX_JSON_BYTES = 16 * 1024 * 1024  # 16 MB upper bound for detail.json (with optional additive viewer data)
MAX_STATE_BODY_BYTES = 256 * 1024
MAX_ANSWER_VALUE_CHARS = 1000  # owner free-text answer; mirrors the hub client's slice(0, 1000)

# Proof image types allowed from rev-<rev>/proofs/
PROOF_MIME_BY_EXT = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
}
PROOF_FALLBACK_EXTS = ('.png', '.jpg', '.jpeg', '.webp')

# Binding owner-facing status mapping (Contract §3, Host Ruling 463)
_LANE_TO_CANONICAL_STATUS = {
    # Canonical values map to themselves
    'queued': 'queued',
    'processing': 'processing',
    'needs_review': 'needs_review',
    'done': 'done',
    'failed': 'failed',
    # Lane job.json.state mappings
    'draft': 'queued',
    'submitted': 'queued',
    'accepted_not_processing': 'queued',
    'intake': 'processing',
    'scale_lock': 'processing',
    'measuring': 'processing',
    'validating': 'processing',
    'witness': 'processing',
    'needs_answer': 'needs_review',
    'review': 'needs_review',
    'ready_for_review': 'needs_review',
    'foggy': 'needs_review',  # Internal only — NEVER shown as "foggy"
    'delivered': 'done',
    'approved': 'done',
    'complete': 'done',
    'blocked': 'failed',
    'error': 'failed',
    # Earlier job kept on file by the lane (never run through the new system yet). The owner
    # can press Process, which starts it from that job's own listed source files.
    'previous': 'previous',
}

STATUS_LABELS = {
    'queued': 'Queued',
    'processing': 'Processing',
    'needs_review': 'Needs review',
    'done': 'Done',
    'failed': 'Failed',
    'previous': 'Previous - ready to process',
    'unknown': 'Checking',
}

# Fail-closed price scrubber (Contract §1.5 #7, §1 #5, G10/N6, Host Ruling 468)
PRICE_ALLOWLIST_KEYS = frozenset({'quote_handoff_url', 'quote_engine_configured'})
FORBIDDEN_PRICE_KEYS = frozenset({
    'price',
    'unit_price',
    'cost',
    'total_cost',
    'quote',
    'estimate_dollars',
    'total_price',
    'line_price',
    'extended_price',
    'subtotal',
    'grand_total_dollars',
    'dollar_amount',
    'usd',
    'price_usd',
    'cost_usd',
})
_CURRENCY_RE = re.compile(
    r'(?:\$'
    r'|\b(?:USD|CAD)\s*\d{1,3}(?:,\d{3})+(?:\.\d{2})?\b'
    r'|\b(?:USD|CAD)\s*\d+\.\d{2}\b'
    r'|\b\d{1,3}(?:,\d{3})+(?:\.\d{2})?\s*(?:USD|CAD)\b'
    r'|\b\d+\.\d{2}\s*(?:USD|CAD)\b)',
    re.IGNORECASE,
)

ALLOWED_VIA = frozenset({'touch', 'voice', 'agent'})
AGENT_UNCONFIRMED_LABEL = 'entered by your assistant, not confirmed'
VOICE_UNCONFIRMED_LABEL = 'voice turn not server-verified yet'
MAX_VIEW_STATE_UI_BYTES = 2048


class TakeoffError(Exception):
    """Structured HTTP error for takeoff routes."""

    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {'error': self.code, 'message': self.message}
        out.update(self.extra)
        return out


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def normalize_status(raw: Any) -> tuple[str, str]:
    """Map raw lane or canonical status to (canonical_status, owner_label).

    Unknown values degrade honestly to ('unknown', 'Checking'). Never emits 'foggy'.
    """
    if not isinstance(raw, str):
        return 'unknown', STATUS_LABELS['unknown']
    key = raw.strip().lower()
    canon = _LANE_TO_CANONICAL_STATUS.get(key)
    if canon is None:
        return 'unknown', STATUS_LABELS['unknown']
    return canon, STATUS_LABELS[canon]


def validate_job_id(job_id: str) -> str:
    if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
        raise TakeoffError(400, 'invalid_job_id', 'Invalid takeoff job identifier')
    return job_id


def normalize_rev_dir(rev: str) -> tuple[str, str]:
    """Normalize a revision path param to (rev_dir_name, raw_rev).

    Accepts 'rev-2' or '2' -> ('rev-2', 'rev-2'). Rejects traversal or bad chars.
    """
    if not isinstance(rev, str) or not REV_PARAM_RE.fullmatch(rev):
        raise TakeoffError(400, 'invalid_revision', 'Invalid takeoff revision identifier')
    rev_dir = rev if rev.startswith('rev-') else f'rev-{rev}'
    if not REV_DIR_RE.fullmatch(rev_dir):
        raise TakeoffError(400, 'invalid_revision', 'Invalid takeoff revision identifier')
    return rev_dir, rev_dir


def validate_proof_id(proof_id: str) -> str:
    if not isinstance(proof_id, str) or not PROOF_ID_RE.fullmatch(proof_id) or '..' in proof_id:
        raise TakeoffError(400, 'invalid_proof_id', 'Invalid proof identifier')
    return proof_id


def resolve_takeoff_root(store: Any, app_config: dict[str, Any] | None = None) -> Path:
    """Resolve `<TAKEOFF_ROOT>` = `<db_dir>/takeoff` (host ruling 480 G3 Option b)."""
    cfg = app_config or {}
    override = cfg.get('TAKEOFF_ROOT') or os.environ.get('TAKEOFF_ROOT_OVERRIDE')
    if override:
        return Path(str(override))
    return Path(store.db_dir) / 'takeoff'


def _safe_path_under(root: Path, *parts: str, must_exist: bool = True) -> Path:
    """Resolve `root / parts` enforcing no '..', no null bytes, no symlinks, and realpath containment."""
    for p in parts:
        if not isinstance(p, str) or not p or '\x00' in p or '/' in p or '\\' in p or p in ('.', '..'):
            raise TakeoffError(400, 'invalid_path', 'Invalid takeoff path component')
    root_real = os.path.realpath(str(root))
    cur = root
    for p in parts:
        cur = cur / p
        if cur.is_symlink():
            raise TakeoffError(403, 'path_refused', 'Symlink path refused inside takeoff root')
    cand_real = os.path.realpath(str(cur))
    try:
        common = os.path.commonpath([root_real, cand_real])
    except ValueError:
        raise TakeoffError(403, 'path_refused', 'Path outside takeoff root refused')
    if common != root_real or cand_real == root_real:
        raise TakeoffError(403, 'path_refused', 'Path escapes takeoff root')
    if must_exist and not cur.exists():
        raise TakeoffError(404, 'not_found', 'Requested takeoff resource was not found')
    return cur


def _read_json_file(root: Path, path: Path) -> dict[str, Any]:
    """Read a JSON object strictly inside `root` with size cap and Anchored open."""
    if path.is_symlink() or not path.is_file():
        raise TakeoffError(404, 'not_found', 'Requested takeoff file was not found')
    st = path.stat()
    if st.st_size > MAX_JSON_BYTES:
        raise TakeoffError(422, 'projection_too_large', 'Takeoff projection exceeds maximum allowed size')
    try:
        with Anchored(root, path).open('r', encoding='utf-8') as f:
            data = json.load(f)
    except TakeoffError:
        raise
    except Exception as exc:
        logger.warning('takeoff: unreadable JSON %s: %s', path.name, exc)
        raise TakeoffError(502, 'corrupt_projection', 'Takeoff data could not be read')
    if not isinstance(data, dict):
        raise TakeoffError(502, 'corrupt_projection', 'Takeoff projection must be a JSON object')
    return data


def _atomic_write_json(root: Path, target: Path, data: dict[str, Any]) -> None:
    """Atomically write JSON strictly inside `root` (temp file in parent + os.replace)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    # Re-verify parent containment & no symlink on target
    root_real = os.path.realpath(str(root))
    parent_real = os.path.realpath(str(target.parent))
    if os.path.commonpath([root_real, parent_real]) != root_real:
        raise TakeoffError(403, 'path_refused', 'Write target escapes takeoff root')
    if target.is_symlink():
        raise TakeoffError(403, 'path_refused', 'Refusing to write through symlink')
    blob = json.dumps(data, indent=2, sort_keys=True) + '\n'
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{target.name}.', suffix='.tmp', dir=str(target.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_name, 0o640)
        os.replace(tmp_name, str(target))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


MAX_SCRUB_DEPTH = 64


def scrub_prices(obj: Any, *, path: str = '$', _depth: int = 0) -> Any:
    """Fail-closed recursive price scrubber (G10/N6, Host Ruling 468).

    Rejects any forbidden pricing key or any string containing '$' or currency amounts.
    Allowlists ONLY `quote_handoff_url` and `quote_engine_configured`.
    """
    if _depth > MAX_SCRUB_DEPTH:
        raise TakeoffError(
            422,
            'payload_too_deep',
            'Request payload exceeds maximum nesting depth.',
            offending_path=path,
        )
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).strip().lower()
            if kl in PRICE_ALLOWLIST_KEYS:
                # Allowlisted key must still never hold a dollar sign
                if isinstance(v, str) and _CURRENCY_RE.search(v):
                    raise TakeoffError(
                        422,
                        'price_content_refused',
                        'This takeoff contains pricing data, which is not allowed.',
                        offending_path=f'{path}.{k}',
                    )
                continue
            if kl in FORBIDDEN_PRICE_KEYS:
                # Citation excerpt `source.quote` (e.g. scope_rows[].source.quote) quotes printed
                # drawing text, not a dollar quote; allow string values only and still scan for currency.
                if kl == 'quote' and isinstance(v, str) and (path.endswith('.source') or path.endswith('].source')):
                    scrub_prices(v, path=f'{path}.{k}', _depth=_depth + 1)
                    continue
                raise TakeoffError(
                    422,
                    'price_content_refused',
                    'This takeoff contains pricing data, which is not allowed.',
                    offending_path=f'{path}.{k}',
                )
            scrub_prices(v, path=f'{path}.{k}', _depth=_depth + 1)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            scrub_prices(item, path=f'{path}[{idx}]', _depth=_depth + 1)
    elif isinstance(obj, str):
        if _CURRENCY_RE.search(obj):
            raise TakeoffError(
                422,
                'price_content_refused',
                'This takeoff contains currency or pricing data, which is not allowed.',
                offending_path=path,
            )
    return obj


def _verify_tenant(doc: dict[str, Any], tenant: str, *, where: str = 'projection') -> None:
    """Refuse any projection whose declared tenant does not match this container's tenant."""
    doc_tenant = doc.get('tenant')
    if doc_tenant is not None and doc_tenant != tenant:
        logger.warning('takeoff: tenant mismatch in %s (expected=%s got=%s)', where, tenant, doc_tenant)
        raise TakeoffError(403, 'tenant_mismatch', 'This takeoff record does not belong to this business')


def _normalize_job_row(row: dict[str, Any], tenant: str) -> dict[str, Any]:
    out = dict(row)
    _verify_tenant(out, tenant, where='index.jobs[]')
    canon, label = normalize_status(out.get('status'))
    out['status'] = canon
    out['status_label'] = label
    return out


def _normalize_rev_key(rev: Any) -> str:
    if not isinstance(rev, str) or not rev.strip():
        return ''
    r = rev.strip()
    return r if r.startswith('rev-') else f'rev-{r}'


def _find_declared_rev_hash(public_doc: dict[str, Any], rev_dir: str) -> str | None:
    """Return expected revision_hash for `rev_dir` from `public.json`, if declared."""
    pub_rev = _normalize_rev_key(public_doc.get('rev'))
    if pub_rev and pub_rev == rev_dir:
        h = public_doc.get('revision_hash')
        if isinstance(h, str) and h.strip():
            return h.strip()
    for entry in public_doc.get('revisions') or []:
        if isinstance(entry, dict):
            er = _normalize_rev_key(entry.get('rev') or entry.get('id'))
            if er == rev_dir:
                h = entry.get('revision_hash')
                if isinstance(h, str) and h.strip():
                    return h.strip()
    return None


def list_jobs(root: Path, tenant: str) -> dict[str, Any]:
    """GET /api/biz/v1/takeoff/jobs — reads index.json or returns clean empty live state."""
    if not root.exists():
        return {
            'schema_version': 'jamdash_takeoff_index_v1',
            'tenant': tenant,
            'generated_at': None,
            'lane_paused': False,
            'is_sample_fixture': False,
            'jobs': [],
        }
    idx_path = _safe_path_under(root, 'index.json', must_exist=False)
    if not idx_path.exists():
        return {
            'schema_version': 'jamdash_takeoff_index_v1',
            'tenant': tenant,
            'generated_at': None,
            'lane_paused': False,
            'is_sample_fixture': False,
            'jobs': [],
        }
    doc = _read_json_file(root, idx_path)
    _verify_tenant(doc, tenant, where='index.json')
    scrub_prices(doc)
    raw_jobs = doc.get('jobs')
    if not isinstance(raw_jobs, list):
        raw_jobs = []
    jobs = [_normalize_job_row(r, tenant) for r in raw_jobs if isinstance(r, dict)]
    out = dict(doc)
    out['schema_version'] = out.get('schema_version') or 'jamdash_takeoff_index_v1'
    out['tenant'] = tenant
    out['is_sample_fixture'] = bool(out.get('is_sample_fixture', False))
    out['jobs'] = jobs
    return out


def _read_public(root: Path, tenant: str, job_id: str) -> dict[str, Any]:
    job_id = validate_job_id(job_id)
    pub_path = _safe_path_under(root, 'jobs', job_id, 'public.json', must_exist=True)
    doc = _read_json_file(root, pub_path)
    _verify_tenant(doc, tenant, where=f'jobs/{job_id}/public.json')
    if doc.get('job') and doc.get('job') != job_id:
        raise TakeoffError(409, 'job_id_mismatch', 'Projection job identifier does not match requested job')
    scrub_prices(doc)
    canon, label = normalize_status(doc.get('status'))
    doc['status'] = canon
    doc['status_label'] = label
    doc['tenant'] = tenant
    doc['job'] = job_id
    doc.setdefault('viewer_canvas_id', 'takeoff-viewer')
    return doc


def get_job(root: Path, tenant: str, job_id: str) -> dict[str, Any]:
    """GET /api/biz/v1/takeoff/jobs/<job> — reads public.json + feedback-status.json + state.json."""
    doc = _read_public(root, tenant, job_id)
    # Merge feedback-status.json if present
    fb_path = _safe_path_under(root, 'jobs', job_id, 'feedback-status.json', must_exist=False)
    if fb_path.exists():
        fb_doc = _read_json_file(root, fb_path)
        _verify_tenant(fb_doc, tenant, where=f'jobs/{job_id}/feedback-status.json')
        scrub_prices(fb_doc)
        items = fb_doc.get('feedback_items') if isinstance(fb_doc.get('feedback_items'), list) else fb_doc.get('items')
        if isinstance(items, list):
            doc['feedback_items'] = items
    # Merge pending_changes from state.json if present
    st_path = _safe_path_under(root, 'jobs', job_id, 'state.json', must_exist=False)
    if st_path.exists():
        st_doc = _read_json_file(root, st_path)
        _verify_tenant(st_doc, tenant, where=f'jobs/{job_id}/state.json')
        scrub_prices(st_doc)
        if isinstance(st_doc.get('pending_changes'), list):
            doc['pending_changes'] = st_doc['pending_changes']
    return doc


def get_revision_detail(
    root: Path,
    tenant: str,
    job_id: str,
    rev: str,
    *,
    expected_revision_hash: str | None = None,
) -> dict[str, Any]:
    """GET /api/biz/v1/takeoff/jobs/<job>/rev/<rev> — atomic revision_hash check + price scrub."""
    job_id = validate_job_id(job_id)
    rev_dir, _ = normalize_rev_dir(rev)
    pub = _read_public(root, tenant, job_id)
    detail_path = _safe_path_under(root, 'jobs', job_id, rev_dir, 'detail.json', must_exist=True)
    detail = _read_json_file(root, detail_path)
    _verify_tenant(detail, tenant, where=f'jobs/{job_id}/{rev_dir}/detail.json')
    scrub_prices(detail)

    detail_hash = (detail.get('revision_hash') or '').strip() if isinstance(detail.get('revision_hash'), str) else ''
    declared_hash = _find_declared_rev_hash(pub, rev_dir)

    if declared_hash and detail_hash != declared_hash:
        raise TakeoffError(
            409,
            'revision_hash_mismatch',
            'This takeoff was just updated — refresh to load the matching revision.',
            public_revision_hash=declared_hash,
            detail_revision_hash=detail_hash or None,
        )
    if expected_revision_hash:
        exp = expected_revision_hash.strip()
        if exp and detail_hash != exp:
            raise TakeoffError(
                409,
                'revision_hash_mismatch',
                'This takeoff revision changed — refresh to see the latest numbers.',
                expected_revision_hash=exp,
                detail_revision_hash=detail_hash or None,
            )
    detail['tenant'] = tenant
    detail['job'] = job_id
    detail.setdefault('rev', rev_dir)
    return detail


def resolve_proof_file(root: Path, tenant: str, job_id: str, rev: str, proof_id: str) -> tuple[Path, str]:
    """GET /api/biz/v1/takeoff/jobs/<job>/rev/<rev>/proof/<proof_id> — authenticated proof crop."""
    job_id = validate_job_id(job_id)
    rev_dir, _ = normalize_rev_dir(rev)
    proof_id = validate_proof_id(proof_id)
    # Verify job belongs to this tenant before streaming any binary proof
    _read_public(root, tenant, job_id)

    ext = Path(proof_id).suffix.lower()
    candidates: list[tuple[str, str]] = []
    if ext:
        mime = PROOF_MIME_BY_EXT.get(ext)
        if not mime:
            raise TakeoffError(400, 'unsupported_proof_type', 'Proof file type is not supported')
        candidates.append((proof_id, mime))
    else:
        for e in PROOF_FALLBACK_EXTS:
            candidates.append((f'{proof_id}{e}', PROOF_MIME_BY_EXT[e]))

    for filename, mime in candidates:
        cand = _safe_path_under(root, 'jobs', job_id, rev_dir, 'proofs', filename, must_exist=False)
        if cand.exists() and cand.is_file() and not cand.is_symlink():
            return cand, mime
    raise TakeoffError(404, 'proof_not_found', 'Proof image was not found for this revision')


def resolve_model_file(root: Path, tenant: str, job_id: str, rev: str | None = None) -> Path:
    """GET /api/biz/v1/takeoff/jobs/<job>/model — authenticated 3D GLB model."""
    job_id = validate_job_id(job_id)
    pub = _read_public(root, tenant, job_id)
    target_rev = rev or pub.get('rev')
    if not target_rev:
        raise TakeoffError(404, 'model_not_found', 'No revision available for 3D model')
    rev_dir, _ = normalize_rev_dir(str(target_rev))
    model_path = _safe_path_under(root, 'jobs', job_id, rev_dir, 'model.glb', must_exist=True)
    if not model_path.is_file() or model_path.is_symlink():
        raise TakeoffError(404, 'model_not_found', '3D model was not found for this revision')
    return model_path


def session_hash_for(actor_id: str, session_key: str | None = None) -> str:
    """Derive 64-hex sha256 session hash (filename is NEVER a raw user/session id — G6/N5)."""
    raw = f'{actor_id}:{session_key or "default"}'
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _latest_active_view_state(root: Path, tenant: str) -> tuple[str | None, dict[str, Any] | None, int]:
    """Scan view-state/<session_hash>.json and return (active_session_hash, state_dict, count)."""
    vs_dir = _safe_path_under(root, 'view-state', must_exist=False)
    if not vs_dir.exists() or not vs_dir.is_dir():
        return None, None, 0
    best_hash: str | None = None
    best_state: dict[str, Any] | None = None
    best_ts = ''
    count = 0
    for entry in sorted(vs_dir.iterdir()):
        if entry.is_symlink() or not entry.is_file() or not entry.name.endswith('.json'):
            continue
        stem = entry.name[:-5]
        if not SHA256_RE.fullmatch(stem):
            continue
        try:
            doc = _read_json_file(root, entry)
        except TakeoffError:
            continue
        if doc.get('tenant') not in (None, tenant):
            continue
        count += 1
        ts = str(doc.get('last_seen_at') or '')
        if best_state is None or ts >= best_ts:
            best_ts = ts
            best_hash = stem
            best_state = doc
    return best_hash, best_state, count


def get_view_state(
    root: Path,
    tenant: str,
    *,
    own_session_hash: str | None = None,
    strict_own: bool = False,
) -> dict[str, Any]:
    """GET /api/biz/v1/takeoff/view-state — returns per-user state for owners; newest active session for agents."""
    active_hash, active_state, count = _latest_active_view_state(root, tenant)
    if strict_own:
        chosen_hash = own_session_hash if (own_session_hash and SHA256_RE.fullmatch(own_session_hash)) else None
        chosen_state = None
        if chosen_hash:
            own_path = _safe_path_under(root, 'view-state', f'{chosen_hash}.json', must_exist=False)
            if own_path.exists() and own_path.is_file() and not own_path.is_symlink():
                doc = _read_json_file(root, own_path)
                _verify_tenant(doc, tenant, where='view-state')
                scrub_prices(doc)
                chosen_state = doc
        return {
            'tenant': tenant,
            'active_session_hash': chosen_hash if chosen_state is not None else None,
            'session_hash': chosen_hash,
            'sessions_count': count,
            'state': chosen_state or {},
        }

    chosen_hash = active_hash
    chosen_state = active_state
    if own_session_hash and SHA256_RE.fullmatch(own_session_hash):
        own_path = _safe_path_under(root, 'view-state', f'{own_session_hash}.json', must_exist=False)
        if own_path.exists() and own_path.is_file() and not own_path.is_symlink():
            doc = _read_json_file(root, own_path)
            _verify_tenant(doc, tenant, where='view-state')
            scrub_prices(doc)
            chosen_hash = own_session_hash
            chosen_state = doc
    if chosen_state is not None:
        scrub_prices(chosen_state)
    return {
        'tenant': tenant,
        'active_session_hash': active_hash,
        'session_hash': chosen_hash,
        'sessions_count': count,
        'state': chosen_state or {},
    }


def save_view_state(
    root: Path,
    tenant: str,
    *,
    session_hash: str,
    payload: dict[str, Any],
    author: str,
) -> dict[str, Any]:
    """POST /api/biz/v1/takeoff/view-state — human-only session heartbeat + viewer state."""
    if not SHA256_RE.fullmatch(session_hash):
        raise TakeoffError(400, 'invalid_session', 'Invalid session hash')
    if not isinstance(payload, dict):
        raise TakeoffError(400, 'bad_body', 'Expected JSON object')
    scrub_prices(payload)

    allowed_fields = {
        'job', 'rev', 'revision_hash', 'view', 'item_id', 'node_id',
        'line_anchor', 'proof_id', 'filter_status', 'tv_mode',
        'last_action_result', 'session_key', 'ui',
    }
    extra = set(payload.keys()) - allowed_fields
    if extra:
        raise TakeoffError(400, 'unknown_fields', 'Unexpected fields in view-state payload', keys=sorted(extra))

    if 'ui' in payload and payload['ui'] is not None:
        if not isinstance(payload['ui'], dict):
            raise TakeoffError(422, 'invalid_ui', 'ui must be a JSON object')
        if len(json.dumps(payload['ui'], separators=(',', ':')).encode('utf-8')) > MAX_VIEW_STATE_UI_BYTES:
            raise TakeoffError(422, 'ui_too_large', f'ui object must be at most {MAX_VIEW_STATE_UI_BYTES} bytes')

    job = payload.get('job')
    if job is not None:
        validate_job_id(str(job))
    rev = payload.get('rev')
    if rev is not None:
        rev, _ = normalize_rev_dir(str(rev))
    rev_hash = payload.get('revision_hash')
    if rev_hash is not None and (not isinstance(rev_hash, str) or not SHA256_RE.fullmatch(rev_hash)):
        raise TakeoffError(422, 'invalid_revision_hash', 'revision_hash must be 64 lowercase hex characters')

    now = utcnow()
    root.mkdir(parents=True, exist_ok=True)
    target = _safe_path_under(root, 'view-state', f'{session_hash}.json', must_exist=False)

    existing: dict[str, Any] = {}
    if target.exists() and target.is_file() and not target.is_symlink():
        try:
            prev = _read_json_file(root, target)
            _verify_tenant(prev, tenant, where='view-state')
            existing = prev
        except TakeoffError:
            existing = {}

    record: dict[str, Any] = {
        'schema_version': 'jamdash_takeoff_view_state_v1',
        'tenant': tenant,
        'session_hash': session_hash,
        'last_seen_at': now,
        'updated_by': author,
    }
    merge_keys = (
        'job', 'rev', 'revision_hash', 'view', 'item_id', 'node_id',
        'line_anchor', 'proof_id', 'filter_status', 'tv_mode',
        'last_action_result', 'ui',
    )
    for k in merge_keys:
        if k in existing and existing[k] is not None:
            record[k] = existing[k]

    for k in ('job', 'view', 'item_id', 'node_id', 'line_anchor', 'proof_id', 'filter_status', 'tv_mode', 'last_action_result'):
        if k in payload:
            if payload[k] is None:
                record.pop(k, None)
            else:
                record[k] = payload[k]
    if 'ui' in payload:
        if payload['ui'] is None:
            record.pop('ui', None)
        else:
            prev_ui = record.get('ui') if isinstance(record.get('ui'), dict) else {}
            merged_ui = {**prev_ui, **payload['ui']}
            if len(json.dumps(merged_ui, separators=(',', ':')).encode('utf-8')) > MAX_VIEW_STATE_UI_BYTES:
                raise TakeoffError(422, 'ui_too_large', f'ui object must be at most {MAX_VIEW_STATE_UI_BYTES} bytes')
            record['ui'] = merged_ui
    if 'rev' in payload:
        if rev is None:
            record.pop('rev', None)
        else:
            record['rev'] = rev
    if 'revision_hash' in payload:
        if rev_hash is None:
            record.pop('revision_hash', None)
        else:
            record['revision_hash'] = rev_hash

    _atomic_write_json(root, target, record)
    return {
        'tenant': tenant,
        'active_session_hash': session_hash,
        'session_hash': session_hash,
        'last_seen_at': now,
        'state': record,
    }


def get_brief(root: Path, tenant: str, job_id: str, rev: str | None = None) -> dict[str, Any]:
    """GET /api/biz/v1/takeoff/jobs/<job>/brief — structured agent brief bound to revision_hash + active_session_hash."""
    job_id = validate_job_id(job_id)
    pub = _read_public(root, tenant, job_id)
    target_rev = rev or pub.get('rev')
    if not target_rev:
        raise TakeoffError(404, 'brief_not_found', 'No revision available for brief')
    rev_dir, _ = normalize_rev_dir(str(target_rev))
    brief_path = _safe_path_under(root, 'jobs', job_id, rev_dir, 'brief.json', must_exist=True)
    brief = _read_json_file(root, brief_path)
    _verify_tenant(brief, tenant, where=f'jobs/{job_id}/{rev_dir}/brief.json')
    scrub_prices(brief)

    declared_hash = _find_declared_rev_hash(pub, rev_dir)
    brief_hash = (brief.get('revision_hash') or '').strip() if isinstance(brief.get('revision_hash'), str) else ''
    if declared_hash and brief_hash != declared_hash:
        raise TakeoffError(
            409,
            'revision_hash_mismatch',
            'This takeoff brief does not match the current revision — refresh and retry.',
            public_revision_hash=declared_hash,
            brief_revision_hash=brief_hash or None,
        )

    active_hash, active_state, _ = _latest_active_view_state(root, tenant)
    out = dict(brief)
    out['tenant'] = tenant
    out['job'] = job_id
    out.setdefault('rev', rev_dir)
    out['active_session_hash'] = active_hash
    if active_state is not None:
        out['active_view_state'] = {
            'job': active_state.get('job'),
            'rev': active_state.get('rev'),
            'item_id': active_state.get('item_id'),
            'node_id': active_state.get('node_id'),
            'last_seen_at': active_state.get('last_seen_at'),
        }
    return out


def get_status(root: Path, tenant: str, job_id: str) -> dict[str, Any]:
    """GET /api/biz/v1/takeoff/jobs/<job>/status — server-reported stages + status."""
    pub = _read_public(root, tenant, job_id)
    return {
        'tenant': tenant,
        'job': job_id,
        'status': pub['status'],
        'status_label': pub['status_label'],
        'next_step_plain': pub.get('next_step_plain'),
        'rev': pub.get('rev'),
        'revision_hash': pub.get('revision_hash'),
        'updated': pub.get('updated'),
        'stages': pub.get('stages') if isinstance(pub.get('stages'), list) else [],
        'trust_summary': pub.get('trust_summary'),
        'test_data': bool(pub.get('test_data', False)),
    }


def get_job_state(root: Path, tenant: str, job_id: str) -> dict[str, Any]:
    """GET /api/biz/v1/takeoff/jobs/<job>/state — stamped answers, assumptions, options, pending_changes."""
    job_id = validate_job_id(job_id)
    pub = _read_public(root, tenant, job_id)
    st_path = _safe_path_under(root, 'jobs', job_id, 'state.json', must_exist=False)
    if not st_path.exists():
        return {
            'schema_version': 'jamdash_takeoff_state_v1',
            'tenant': tenant,
            'job': job_id,
            'revision_hash': pub.get('revision_hash'),
            'answers': [],
            'assumptions': [],
            'options': {},
            'pending_changes': [],
        }
    doc = _read_json_file(root, st_path)
    _verify_tenant(doc, tenant, where=f'jobs/{job_id}/state.json')
    scrub_prices(doc)
    out = dict(doc)
    out['tenant'] = tenant
    out['job'] = job_id
    out.setdefault('answers', [])
    out.setdefault('assumptions', [])
    out.setdefault('options', {})
    out.setdefault('pending_changes', [])
    return out


def save_job_state(
    root: Path,
    tenant: str,
    job_id: str,
    *,
    payload: dict[str, Any],
    author: str,
) -> dict[str, Any]:
    """POST /api/biz/v1/takeoff/jobs/<job>/state — save stamped answer/assumption/option/pending change.

    Enforces Contract R1 & C3:
      * Never mutates public.json / detail.json numbers in place.
      * `via` MUST be in {'touch', 'voice', 'agent'}.
      * When `via == 'agent'`, `agent_action_id` is REQUIRED, and if `voice_turn_id` is absent,
        the entry is forced `confirmed = False`, `owner_answer_eligible = False`, and
        `confirmation_label = 'entered by your assistant, not confirmed'` (even if caller sent
        confirmed=True).
    """
    job_id = validate_job_id(job_id)
    pub = _read_public(root, tenant, job_id)
    if not isinstance(payload, dict):
        raise TakeoffError(400, 'bad_body', 'Expected JSON object')
    scrub_prices(payload)

    allowed_fields = {
        'kind', 'target_id', 'value', 'note', 'via',
        'voice_turn_id', 'agent_action_id', 'revision_hash', 'confirmed',
    }
    extra = set(payload.keys()) - allowed_fields
    if extra:
        raise TakeoffError(400, 'unknown_fields', 'Unexpected fields in state update', keys=sorted(extra))

    kind = payload.get('kind')
    if kind not in ('answer', 'assumption', 'option', 'correction'):
        raise TakeoffError(422, 'invalid_kind', 'kind must be one of: answer, assumption, option, correction')

    target_id = payload.get('target_id')
    if not isinstance(target_id, str) or not ID_TOKEN_RE.fullmatch(target_id):
        raise TakeoffError(422, 'invalid_target_id', 'target_id is required and must be a valid identifier')

    if 'value' not in payload or payload['value'] is None:
        raise TakeoffError(422, 'missing_value', 'value is required')
    if kind == 'answer' and isinstance(payload['value'], str) and len(payload['value']) > MAX_ANSWER_VALUE_CHARS:
        raise TakeoffError(422, 'value_too_long', f'answer value must be at most {MAX_ANSWER_VALUE_CHARS} characters')

    via = payload.get('via')
    if not isinstance(via, str) or via not in ALLOWED_VIA:
        raise TakeoffError(422, 'invalid_via', 'via must be one of: touch, voice, agent')

    voice_turn_id = payload.get('voice_turn_id')
    if voice_turn_id is not None and (not isinstance(voice_turn_id, str) or not ID_TOKEN_RE.fullmatch(voice_turn_id)):
        raise TakeoffError(422, 'invalid_voice_turn_id', 'voice_turn_id must be a valid identifier')

    agent_action_id = payload.get('agent_action_id')
    if via == 'agent':
        if not isinstance(agent_action_id, str) or not ID_TOKEN_RE.fullmatch(agent_action_id):
            raise TakeoffError(422, 'missing_agent_action_id', 'via=agent requires a valid agent_action_id')
    elif agent_action_id is not None and (not isinstance(agent_action_id, str) or not ID_TOKEN_RE.fullmatch(agent_action_id)):
        raise TakeoffError(422, 'invalid_agent_action_id', 'agent_action_id must be a valid identifier')

    pub_hash = pub.get('revision_hash')
    req_hash = payload.get('revision_hash')
    if req_hash is not None:
        if not isinstance(req_hash, str) or not SHA256_RE.fullmatch(req_hash):
            raise TakeoffError(422, 'invalid_revision_hash', 'revision_hash must be 64 lowercase hex characters')
        if pub_hash and req_hash != pub_hash:
            raise TakeoffError(
                409,
                'revision_hash_mismatch',
                'This takeoff revision changed — refresh before saving changes.',
                public_revision_hash=pub_hash,
                requested_revision_hash=req_hash,
            )
    bound_hash = req_hash or pub_hash

    # R1 invariant: until the server-minted voice turn log exists (P4), ONLY direct human touch
    # (`via == 'touch'`) is confirmed / owner_answer_eligible. Any `via == 'agent'` (with or without
    # a client-supplied voice_turn_id) and any `via == 'voice'` MUST stay unconfirmed.
    if via == 'agent':
        confirmed = False
        owner_answer_eligible = False
        confirmation_label = AGENT_UNCONFIRMED_LABEL
    elif via == 'voice':
        if not voice_turn_id:
            raise TakeoffError(422, 'missing_voice_turn_id', 'via=voice requires voice_turn_id')
        confirmed = False
        owner_answer_eligible = False
        confirmation_label = VOICE_UNCONFIRMED_LABEL
    else:
        # via == 'touch'
        confirmed = True
        owner_answer_eligible = True
        confirmation_label = None

    now = utcnow()
    entry: dict[str, Any] = {
        'id': f'chg-{hashlib.sha256(f"{job_id}:{kind}:{target_id}:{now}:{author}".encode()).hexdigest()[:12]}',
        'at': now,
        'kind': kind,
        'target_id': target_id,
        'value': payload['value'],
        'note': str(payload.get('note') or '')[:1000],
        'author': author,
        'via': via,
        'voice_turn_id': voice_turn_id,
        'agent_action_id': agent_action_id,
        'confirmed': confirmed,
        'owner_answer_eligible': owner_answer_eligible,
        'confirmation_label': confirmation_label,
        'revision_hash': bound_hash,
        'status': 'pending_change',
    }

    current = get_job_state(root, tenant, job_id)
    current['updated_at'] = now
    current['revision_hash'] = bound_hash
    current.setdefault('pending_changes', []).append(entry)
    if kind == 'answer':
        current.setdefault('answers', []).append(entry)
    elif kind == 'assumption':
        current.setdefault('assumptions', []).append(entry)
    elif kind == 'option':
        opts = current.setdefault('options', {})
        if not isinstance(opts, dict):
            opts = {}
            current['options'] = opts
        opts[target_id] = entry

    st_path = _safe_path_under(root, 'jobs', job_id, 'state.json', must_exist=False)
    _atomic_write_json(root, st_path, current)
    return {'saved': entry, 'state': current}


# ── P3: Draft job creation, chunked uploads (N3), and intake/start (G12, N7) ──

UPLOAD_ID_RE = re.compile(r'^up-[0-9a-f]{24}$')
SAFE_FILENAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 _-]{0,160}\.[A-Za-z0-9]{1,8}$')
MAX_CHUNK_BYTES = 16 * 1024 * 1024
MIN_CHUNK_BYTES = 1024 * 1024
DEFAULT_MAX_FILE_BYTES = 500 * 1024 * 1024
DEFAULT_MAX_JOB_BYTES = 1024 * 1024 * 1024
DEFAULT_MAX_OPEN_UPLOADS_PER_JOB = 10
INGEST_HEARTBEAT_TTL_S = 600

CAD_EXTS = frozenset({'.dwg', '.dxf'})
UPLOAD_ALLOWED_TYPES: dict[str, tuple[bytes, str]] = {
    '.pdf': (b'%PDF-', 'application/pdf'),
    '.png': (b'\x89PNG\r\n\x1a\n', 'image/png'),
    '.jpg': (b'\xff\xd8\xff', 'image/jpeg'),
    '.jpeg': (b'\xff\xd8\xff', 'image/jpeg'),
}

CAD_REFUSAL_MSG = "We can't read DWG/DXF files directly yet — please export a PDF sheet set."
OVERSIZE_REFUSAL_MSG = (
    'This file is over our 500 MB limit — split the plan set into two PDFs '
    '(for example Architectural and Structural) and upload both.'
)
PAUSED_NEXT_STEP_PLAIN = "Received — we'll start as soon as we can."


@contextmanager
def _file_lock(root: Path, lock_path: Path):
    """Advisory exclusive lock strictly inside `root` (safe across threaded handlers)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    root_real = os.path.realpath(str(root))
    parent_real = os.path.realpath(str(lock_path.parent))
    if os.path.commonpath([root_real, parent_real]) != root_real or lock_path.is_symlink():
        raise TakeoffError(403, 'path_refused', 'Lock path escapes takeoff root')
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o640)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


@contextmanager
def _job_files_lock(root: Path, job_id: str):
    lock_path = _safe_path_under(root, 'jobs', job_id, 'files', '.manifest.lock', must_exist=False)
    with _file_lock(root, lock_path):
        yield


@contextmanager
def _index_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    lock_path = _safe_path_under(root, '.index.lock', must_exist=False)
    with _file_lock(root, lock_path):
        yield


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


OPEN_UPLOAD_TTL_S = 6 * 3600  # 6 hours before an abandoned open upload stops holding a slot/cap


def _has_fresh_ingest_signal(root: Path, *, max_age_s: int = INGEST_HEARTBEAT_TTL_S) -> bool:
    """Return True ONLY when a positive, fresh lane `ingest-heartbeat.json` exists inside `<TAKEOFF_ROOT>`.

    Server API routes can never write `ingest-heartbeat.json`, so an owner create/start can never
    refresh or spoof lane liveness (fixes #707 R2 review finding).
    """
    now = datetime.now(timezone.utc)
    hb_path = _safe_path_under(root, 'ingest-heartbeat.json', must_exist=False)
    if hb_path.exists() and hb_path.is_file() and not hb_path.is_symlink():
        try:
            hb = _read_json_file(root, hb_path)
            if hb.get('status') == 'running' and hb.get('paused') is not True:
                dt = _parse_iso_utc(hb.get('updated_at') or hb.get('at'))
                if dt is not None:
                    age = (now - dt).total_seconds()
                    if -60 <= age <= max_age_s:
                        return True
        except TakeoffError:
            pass
    return False


def _scan_open_uploads(root: Path, tenant: str, job_id: str) -> list[dict[str, Any]]:
    """Return currently active open upload metadata dicts for `job_id`, expiring stale ones (>6h)."""
    up_root = _safe_path_under(root, 'jobs', job_id, 'files', '.uploads', must_exist=False)
    if not up_root.exists() or not up_root.is_dir():
        return []
    now = datetime.now(timezone.utc)
    open_list: list[dict[str, Any]] = []
    for entry in sorted(up_root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        meta_p = entry / 'meta.json'
        if meta_p.is_symlink() or not meta_p.is_file():
            continue
        try:
            meta = _read_json_file(root, meta_p)
        except TakeoffError:
            continue
        if meta.get('tenant') == tenant and meta.get('status') == 'open':
            created_dt = _parse_iso_utc(meta.get('created_at'))
            if created_dt is not None and (now - created_dt).total_seconds() > OPEN_UPLOAD_TTL_S:
                meta['status'] = 'expired'
                meta['expired_at'] = utcnow()
                try:
                    _atomic_write_json(root, meta_p, meta)
                except TakeoffError:
                    pass
                continue
            open_list.append(meta)
    return open_list


def _slugify_job_id(title: str) -> str:
    base = re.sub(r'[^a-z0-9]+', '-', (title or '').lower()).strip('-')
    base = base[:36].strip('-') or 'takeoff'
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d')
    suffix = uuid.uuid4().hex[:6]
    cand = f'{base}-{stamp}-{suffix}'
    if not JOB_ID_RE.fullmatch(cand):
        cand = f'job-{stamp}-{suffix}'
    return cand


def _validate_upload_filename(raw_name: Any) -> tuple[str, str]:
    """Validate single-extension upload filename (no traversal, no double extension)."""
    if not isinstance(raw_name, str):
        raise TakeoffError(400, 'invalid_filename', 'filename is required')
    name = raw_name.strip()
    if not name or '/' in name or '\\' in name or '\x00' in name or '..' in name:
        raise TakeoffError(400, 'invalid_filename', 'filename contains forbidden path characters')
    if name.startswith('.'):
        raise TakeoffError(400, 'invalid_filename', 'Hidden filenames are not allowed')
    dot_count = name.count('.')
    if dot_count == 0:
        raise TakeoffError(400, 'missing_extension', 'File must include an extension (for example .pdf)')
    if dot_count > 1:
        raise TakeoffError(400, 'double_extension_refused', 'Double file extensions are not allowed')
    if not SAFE_FILENAME_RE.fullmatch(name):
        raise TakeoffError(400, 'invalid_filename', 'Filename contains unsupported characters')
    ext = '.' + name.rsplit('.', 1)[1].lower()
    if ext in CAD_EXTS:
        raise TakeoffError(415, 'unsupported_cad_format', CAD_REFUSAL_MSG)
    if ext not in UPLOAD_ALLOWED_TYPES:
        raise TakeoffError(415, 'unsupported_file_type', 'Only PDF, PNG, and JPEG plan files are supported')
    safe_name = re.sub(r'\s+', '-', name)
    return safe_name, ext


def _upsert_index_row(root: Path, tenant: str, row: dict[str, Any]) -> None:
    """Upsert one job row into `index.json` under an exclusive lock without fabricating `lane_paused` or touching lane `generated_at`."""
    with _index_lock(root):
        idx_path = _safe_path_under(root, 'index.json', must_exist=False)
        if idx_path.exists():
            idx = _read_json_file(root, idx_path)
            _verify_tenant(idx, tenant, where='index.json')
        else:
            idx = {
                'schema_version': 'jamdash_takeoff_index_v1',
                'tenant': tenant,
                'generated_at': utcnow(),
                'is_sample_fixture': False,
                'jobs': [],
            }
        jobs = [r for r in (idx.get('jobs') or []) if isinstance(r, dict) and r.get('job') != row['job']]
        jobs.insert(0, row)
        idx['jobs'] = jobs
        idx['server_updated_at'] = utcnow()
        idx['tenant'] = tenant
        _atomic_write_json(root, idx_path, idx)


def create_draft_job(
    root: Path,
    tenant: str,
    *,
    payload: dict[str, Any],
    author: str,
) -> dict[str, Any]:
    """POST /api/biz/v1/takeoff/jobs — create draft job dir; zero lane side effect (P3)."""
    if not isinstance(payload, dict):
        raise TakeoffError(400, 'bad_body', 'Expected JSON object')
    scrub_prices(payload)
    extra = set(payload.keys()) - {'title', 'job'}
    if extra:
        raise TakeoffError(400, 'unknown_fields', 'Only title and optional job are accepted', keys=sorted(extra))

    title = payload.get('title')
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 160:
        raise TakeoffError(422, 'invalid_title', 'title must be 1..160 characters')
    title = title.strip()

    req_job = payload.get('job')
    job_id = validate_job_id(req_job) if req_job is not None else _slugify_job_id(title)

    root.mkdir(parents=True, exist_ok=True)
    job_dir = _safe_path_under(root, 'jobs', job_id, must_exist=False)
    pub_path = _safe_path_under(root, 'jobs', job_id, 'public.json', must_exist=False)
    if pub_path.exists():
        raise TakeoffError(409, 'job_exists', 'A takeoff with that job identifier already exists')

    (job_dir / 'files').mkdir(parents=True, exist_ok=True)
    now = utcnow()
    pub = {
        'schema_version': 'jamdash_takeoff_public_v1',
        'tenant': tenant,
        'job': job_id,
        'title': title,
        'created': now,
        'updated': now,
        'created_by': author,
        'status': 'queued',
        'status_label': STATUS_LABELS['queued'],
        'next_step_plain': 'Add your plan files to begin.',
        'rev': None,
        'revision_hash': None,
        'parent_revision_hashes': [],
        'revisions': [],
        'stages': [],
        'viewer_canvas_id': 'takeoff-viewer',
        'questions': [],
        'assumptions': [],
        'options': [],
        'pending_changes': [],
        'feedback_items': [],
        'trust_summary': {'verified': 0, 'needs_review': 0, 'total': 0},
        'checks': [],
        'test_data': False,
    }
    _atomic_write_json(root, pub_path, pub)
    _upsert_index_row(root, tenant, {
        'tenant': tenant,
        'job': job_id,
        'title': title,
        'created': now,
        'updated': now,
        'status': 'queued',
        'status_label': STATUS_LABELS['queued'],
        'next_step_plain': pub['next_step_plain'],
        'rev': None,
        'revision_hash': None,
        'parent_revision_hashes': [],
        'trust_summary': pub['trust_summary'],
        'test_data': False,
    })
    return pub


def _load_files_manifest(root: Path, tenant: str, job_id: str) -> dict[str, Any]:
    man_path = _safe_path_under(root, 'jobs', job_id, 'files', 'manifest.json', must_exist=False)
    if not man_path.exists():
        return {'tenant': tenant, 'job': job_id, 'files': []}
    doc = _read_json_file(root, man_path)
    _verify_tenant(doc, tenant, where=f'jobs/{job_id}/files/manifest.json')
    if not isinstance(doc.get('files'), list):
        doc['files'] = []
    return doc


def init_chunked_upload(
    root: Path,
    tenant: str,
    job_id: str,
    *,
    payload: dict[str, Any],
    author: str,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_job_bytes: int = DEFAULT_MAX_JOB_BYTES,
    max_open_uploads: int = DEFAULT_MAX_OPEN_UPLOADS_PER_JOB,
) -> dict[str, Any]:
    """POST /api/biz/v1/takeoff/jobs/<job>/files/init — start chunked upload (<= 16 MB parts, N3)."""
    job_id = validate_job_id(job_id)
    _read_public(root, tenant, job_id)
    if not isinstance(payload, dict):
        raise TakeoffError(400, 'bad_body', 'Expected JSON object')
    scrub_prices(payload)

    extra = set(payload.keys()) - {'filename', 'total_bytes', 'sha256', 'chunk_bytes', 'mime'}
    if extra:
        raise TakeoffError(400, 'unknown_fields', 'Unexpected fields in upload init', keys=sorted(extra))

    safe_name, ext = _validate_upload_filename(payload.get('filename'))

    total_bytes = payload.get('total_bytes')
    if not isinstance(total_bytes, int) or isinstance(total_bytes, bool) or total_bytes <= 0:
        raise TakeoffError(422, 'empty_file_refused', 'File size must be greater than zero bytes')
    if total_bytes > max_file_bytes:
        raise TakeoffError(413, 'file_too_large', OVERSIZE_REFUSAL_MSG, max_file_bytes=max_file_bytes)

    sha256_hex = payload.get('sha256')
    if not isinstance(sha256_hex, str) or not SHA256_RE.fullmatch(sha256_hex):
        raise TakeoffError(422, 'invalid_sha256', 'sha256 must be 64 lowercase hex characters')

    chunk_bytes = payload.get('chunk_bytes', MAX_CHUNK_BYTES)
    if not isinstance(chunk_bytes, int) or isinstance(chunk_bytes, bool) or chunk_bytes <= 0:
        raise TakeoffError(422, 'invalid_chunk_bytes', 'chunk_bytes must be a positive integer')
    if chunk_bytes > MAX_CHUNK_BYTES:
        raise TakeoffError(
            422,
            'chunk_too_large',
            f'chunk_bytes must be <= {MAX_CHUNK_BYTES} (16 MB)',
            max_chunk_bytes=MAX_CHUNK_BYTES,
        )
    if total_bytes >= MIN_CHUNK_BYTES and chunk_bytes < MIN_CHUNK_BYTES:
        raise TakeoffError(
            422,
            'chunk_too_small',
            f'chunk_bytes must be at least {MIN_CHUNK_BYTES} (1 MiB) for files >= 1 MiB',
            min_chunk_bytes=MIN_CHUNK_BYTES,
        )

    expected_parts = max(1, math.ceil(total_bytes / chunk_bytes))
    upload_id = f'up-{uuid.uuid4().hex[:24]}'

    with _job_files_lock(root, job_id):
        manifest = _load_files_manifest(root, tenant, job_id)
        completed_bytes = sum(int(f.get('bytes') or 0) for f in manifest['files'] if isinstance(f, dict))
        open_uploads = _scan_open_uploads(root, tenant, job_id)
        if len(open_uploads) >= max_open_uploads:
            raise TakeoffError(
                429,
                'too_many_open_uploads',
                'Too many open uploads for this takeoff — complete existing uploads before starting more.',
                max_open_uploads=max_open_uploads,
                open_uploads=len(open_uploads),
            )
        open_bytes = sum(int(u.get('total_bytes') or 0) for u in open_uploads)
        existing_bytes = completed_bytes + open_bytes
        if existing_bytes + total_bytes > max_job_bytes:
            raise TakeoffError(
                413,
                'job_size_limit_exceeded',
                'This takeoff exceeds the 1 GB total file limit across all uploaded and open files.',
                max_job_bytes=max_job_bytes,
                existing_bytes=existing_bytes,
            )

        meta = {
            'upload_id': upload_id,
            'tenant': tenant,
            'job': job_id,
            'filename': safe_name,
            'ext': ext,
            'mime': UPLOAD_ALLOWED_TYPES[ext][1],
            'total_bytes': total_bytes,
            'chunk_bytes': chunk_bytes,
            'expected_parts': expected_parts,
            'sha256': sha256_hex,
            'author': author,
            'created_at': utcnow(),
            'status': 'open',
        }
        meta_path = _safe_path_under(
            root, 'jobs', job_id, 'files', '.uploads', upload_id, 'meta.json', must_exist=False
        )
        _atomic_write_json(root, meta_path, meta)

    return {
        'upload_id': upload_id,
        'job': job_id,
        'filename': safe_name,
        'total_bytes': total_bytes,
        'chunk_bytes': chunk_bytes,
        'expected_parts': expected_parts,
        'sha256': sha256_hex,
    }


def _validate_upload_id(upload_id: str) -> str:
    if not isinstance(upload_id, str) or not UPLOAD_ID_RE.fullmatch(upload_id):
        raise TakeoffError(400, 'invalid_upload_id', 'Invalid upload identifier')
    return upload_id


def upload_chunk_part(
    root: Path,
    tenant: str,
    job_id: str,
    upload_id: str,
    part_num: int,
    *,
    chunk_data: bytes,
    part_sha256: str | None = None,
) -> dict[str, Any]:
    """PUT /api/biz/v1/takeoff/jobs/<job>/files/<upload_id>/part/<n> — store one <=16 MB chunk."""
    job_id = validate_job_id(job_id)
    upload_id = _validate_upload_id(upload_id)
    _read_public(root, tenant, job_id)
    meta_path = _safe_path_under(
        root, 'jobs', job_id, 'files', '.uploads', upload_id, 'meta.json', must_exist=True
    )
    meta = _read_json_file(root, meta_path)
    _verify_tenant(meta, tenant, where=f'uploads/{upload_id}/meta.json')
    if meta.get('status') != 'open':
        raise TakeoffError(409, 'upload_not_open', 'This upload session is already closed')

    expected_parts = int(meta['expected_parts'])
    chunk_bytes = int(meta['chunk_bytes'])
    if not isinstance(part_num, int) or part_num < 1 or part_num > expected_parts:
        raise TakeoffError(400, 'invalid_part_number', f'part must be between 1 and {expected_parts}')

    if not chunk_data:
        raise TakeoffError(422, 'empty_part', 'Chunk body must not be empty')
    if len(chunk_data) > chunk_bytes or len(chunk_data) > MAX_CHUNK_BYTES:
        raise TakeoffError(413, 'chunk_too_large', 'Chunk exceeds declared chunk_bytes / 16 MB limit')

    digest = hashlib.sha256(chunk_data).hexdigest()
    if part_sha256 is not None:
        exp = part_sha256.strip().lower()
        if not SHA256_RE.fullmatch(exp) or exp != digest:
            raise TakeoffError(422, 'part_sha256_mismatch', 'Chunk sha256 did not match X-Part-Sha256 header')

    part_path = _safe_path_under(
        root, 'jobs', job_id, 'files', '.uploads', upload_id, f'part-{part_num:06d}.bin', must_exist=False
    )
    part_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.part.', suffix='.tmp', dir=str(part_path.parent))
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(chunk_data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_name, 0o640)
        os.replace(tmp_name, str(part_path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    return {
        'upload_id': upload_id,
        'job': job_id,
        'part': part_num,
        'bytes': len(chunk_data),
        'sha256': digest,
    }


def complete_chunked_upload(
    root: Path,
    tenant: str,
    job_id: str,
    upload_id: str,
    *,
    author: str,
) -> dict[str, Any]:
    """POST /api/biz/v1/takeoff/jobs/<job>/files/<upload_id>/complete — assemble, verify sha256 & magic bytes."""
    job_id = validate_job_id(job_id)
    upload_id = _validate_upload_id(upload_id)
    _read_public(root, tenant, job_id)
    meta_path = _safe_path_under(
        root, 'jobs', job_id, 'files', '.uploads', upload_id, 'meta.json', must_exist=True
    )
    meta = _read_json_file(root, meta_path)
    _verify_tenant(meta, tenant, where=f'uploads/{upload_id}/meta.json')
    if meta.get('status') == 'completed' and isinstance(meta.get('completed_file'), dict):
        return {'file': meta['completed_file'], 'already_completed': True}
    if meta.get('status') != 'open':
        raise TakeoffError(409, 'upload_not_open', 'This upload session cannot be completed')

    expected_parts = int(meta['expected_parts'])
    expected_bytes = int(meta['total_bytes'])
    expected_sha = str(meta['sha256'])
    ext = str(meta['ext'])
    magic, mime = UPLOAD_ALLOWED_TYPES[ext]
    safe_name = str(meta['filename'])

    part_paths: list[Path] = []
    missing_parts: list[int] = []
    for n in range(1, expected_parts + 1):
        pp = _safe_path_under(
            root, 'jobs', job_id, 'files', '.uploads', upload_id, f'part-{n:06d}.bin', must_exist=False
        )
        if not pp.exists() or not pp.is_file():
            missing_parts.append(n)
        else:
            part_paths.append(pp)
    if missing_parts:
        raise TakeoffError(
            422,
            'missing_parts',
            'One or more upload parts are missing before completion',
            missing_parts=missing_parts[:20],
        )

    files_dir = _safe_path_under(root, 'jobs', job_id, 'files', must_exist=False)
    files_dir.mkdir(parents=True, exist_ok=True)
    target_path = _safe_path_under(root, 'jobs', job_id, 'files', safe_name, must_exist=False)

    hasher = hashlib.sha256()
    total_written = 0
    header_buf = bytearray()
    fd, tmp_name = tempfile.mkstemp(prefix='.assemble.', suffix='.tmp', dir=str(files_dir))
    try:
        with os.fdopen(fd, 'wb') as out_f:
            for pp in part_paths:
                with Anchored(root, pp).open('rb') as in_f:
                    while True:
                        block = in_f.read(65536)
                        if not block:
                            break
                        if len(header_buf) < 16:
                            need = 16 - len(header_buf)
                            header_buf.extend(block[:need])
                        hasher.update(block)
                        out_f.write(block)
                        total_written += len(block)
                        if total_written > expected_bytes:
                            raise TakeoffError(
                                422,
                                'size_mismatch',
                                'Assembled upload exceeded declared total_bytes',
                            )
            out_f.flush()
            os.fsync(out_f.fileno())

        if total_written != expected_bytes:
            raise TakeoffError(
                422,
                'size_mismatch',
                f'Assembled upload size ({total_written}) did not match declared total_bytes ({expected_bytes})',
            )
        if not bytes(header_buf).startswith(magic):
            raise TakeoffError(
                422,
                'magic_bytes_mismatch',
                'File contents do not match the declared file type signature',
            )
        actual_sha = hasher.hexdigest()
        if actual_sha != expected_sha:
            raise TakeoffError(
                422,
                'sha256_mismatch',
                'Assembled file sha256 did not match declared whole-file sha256',
                expected_sha256=expected_sha,
                actual_sha256=actual_sha,
            )
        os.chmod(tmp_name, 0o640)
        os.replace(tmp_name, str(target_path))
    except TakeoffError as exc:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        if exc.code in ('size_mismatch', 'magic_bytes_mismatch', 'sha256_mismatch'):
            with _job_files_lock(root, job_id):
                meta['status'] = 'failed'
                meta['failed_at'] = utcnow()
                meta['failed_reason'] = exc.code
                try:
                    _atomic_write_json(root, meta_path, meta)
                except TakeoffError:
                    pass
        raise
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    file_rec = {
        'name': safe_name,
        'rel_path': f'jobs/{job_id}/files/{safe_name}',
        'sha256': actual_sha,
        'bytes': total_written,
        'mime': mime,
        'uploaded_at': utcnow(),
        'uploaded_by': author,
    }
    with _job_files_lock(root, job_id):
        manifest = _load_files_manifest(root, tenant, job_id)
        manifest['files'] = [f for f in manifest['files'] if isinstance(f, dict) and f.get('name') != safe_name]
        manifest['files'].append(file_rec)
        man_path = _safe_path_under(root, 'jobs', job_id, 'files', 'manifest.json', must_exist=False)
        _atomic_write_json(root, man_path, manifest)

        meta['status'] = 'completed'
        meta['completed_at'] = utcnow()
        meta['completed_file'] = file_rec
        _atomic_write_json(root, meta_path, meta)

    # Release server-staged temporary chunk files now that the assembled file passed sha256 & magic checks
    for pp in part_paths:
        try:
            if pp.is_file() and not pp.is_symlink():
                os.unlink(str(pp))
        except OSError:
            pass
    return {'file': file_rec, 'already_completed': False}


def _bundle_sha256(files: list[dict[str, Any]]) -> str:
    joined = '\n'.join(sorted(str(f['sha256']) for f in files))
    return hashlib.sha256(joined.encode('utf-8')).hexdigest()


def _owner_words_sha256(words: str) -> str:
    norm = ' '.join((words or '').strip().lower().split())
    return hashlib.sha256(norm.encode('utf-8')).hexdigest()


def _scan_existing_requests(root: Path, tenant: str) -> list[dict[str, Any]]:
    req_dir = _safe_path_under(root, 'requests', must_exist=False)
    if not req_dir.exists() or not req_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for entry in sorted(req_dir.iterdir()):
        if entry.is_symlink() or not entry.is_file() or not entry.name.endswith('.json'):
            continue
        try:
            doc = _read_json_file(root, entry)
        except TakeoffError:
            continue
        if doc.get('tenant') == tenant:
            out.append(doc)
    return out


# ---------------------------------------------------------------------------------------------
# "previous" jobs: earlier work the lane kept on file. Process builds the start manifest from the
# job's OWN listed sources. Sources are named relative to the TENANT ROOT (never a host path):
#   openvoiceui/uploads/<...>                    -> this tenant's uploads dir (uploads_root)
#   openvoiceui/db/takeoff/jobs/<job>/<...>      -> this job's own dir in this tenant's takeoff root
#   jobs/<job>/<...>                             -> same, takeoff-root relative
#   (old shape, no rel_path)  name               -> jobs/<job>/files/<name>
# Anything else, any '..', any symlink on the way, or anything resolving outside its base (or into
# another job's dir) is refused 422. Only this container's own tenant dirs are ever consulted.
# ---------------------------------------------------------------------------------------------
PREVIOUS_RECORD_KINDS = frozenset({'job_record'})  # metadata only, never an uploadable file
MAX_PREVIOUS_SOURCES = 50
MAX_PREVIOUS_TOTAL_BYTES = 2 * 1024 * 1024 * 1024  # all listed files of one start, checked by stat before any hashing
PREV_NAME_MAX_BYTES = 255  # NAME_MAX: a longer path component can never exist on disk
_PREV_UPLOADS_PREFIX = ['openvoiceui', 'uploads']
_PREV_TAKEOFF_PREFIX = ['openvoiceui', 'db', 'takeoff']


def _prev_refuse(code: str, message: str, name: str | None = None) -> TakeoffError:
    extra: dict[str, Any] = {}
    if name:
        extra['file'] = os.path.basename(str(name))[:200]
    return TakeoffError(422, code, message, **extra)


def _split_prev_rel(rel: Any, name: str | None) -> list[str]:
    if (not isinstance(rel, str) or not rel or len(rel) > 1024 or '\x00' in rel or '\\' in rel
            or rel.startswith('/')):
        raise _prev_refuse('previous_file_outside', 'A listed file is not inside this business\'s own files', name)
    parts = rel.split('/')
    for p in parts:
        if not p or p in ('.', '..') or len(p.encode('utf-8', 'surrogatepass')) > PREV_NAME_MAX_BYTES:
            raise _prev_refuse('previous_file_outside', 'A listed file is not inside this business\'s own files', name)
    return parts


def _resolve_prev_inside(base: Path, parts: list[str], name: str | None) -> tuple[str, str]:
    """Return (base_real, cand_real) with no symlink on the way and cand strictly below base."""
    try:
        base_real = os.path.realpath(str(base))
        cur = Path(base_real)
        for p in parts:
            cur = cur / p
            if cur.is_symlink():
                raise _prev_refuse('previous_file_outside', 'A listed file is a link, which is refused', name)
        cand_real = os.path.realpath(str(cur))
    except OSError:
        raise _prev_refuse('previous_file_missing', 'A file listed for this earlier job is missing', name)
    if not cand_real.startswith(base_real + os.sep):
        raise _prev_refuse('previous_file_outside', 'A listed file is not inside this business\'s own files', name)
    return base_real, cand_real


def _locate_previous_source(
    root: Path, job_id: str, entry: dict[str, Any], uploads_root: Path | None
) -> tuple[str, str, str, str | None]:
    """Return (anchor_base_real, file_real, rel_path_for_request, rel_base)."""
    name = entry.get('name') if isinstance(entry.get('name'), str) else None
    rel = entry.get('rel_path')
    job_dir_real = os.path.realpath(str(root / 'jobs' / job_id))
    rel_base: str | None = None
    if rel is None:
        # Old public.json shape: name only -> this job's own files/ dir.
        if (not name or '/' in name or '\\' in name or '\x00' in name or name in ('.', '..')
                or len(name.encode('utf-8', 'surrogatepass')) > PREV_NAME_MAX_BYTES):
            raise _prev_refuse('previous_file_outside', 'A listed file has no usable location', name)
        parts = ['jobs', job_id, 'files', name]
    else:
        parts = _split_prev_rel(rel, name)
        if parts[:2] == _PREV_UPLOADS_PREFIX and len(parts) > 2:
            if uploads_root is None:
                raise _prev_refuse('previous_file_outside', 'This business\'s uploads are not available here', name)
            base_real, real = _resolve_prev_inside(uploads_root, parts[2:], name)
            return base_real, real, '/'.join(parts), 'tenant_root'
        if parts[:3] == _PREV_TAKEOFF_PREFIX:
            parts = parts[3:]
        if len(parts) < 3 or parts[0] != 'jobs':
            raise _prev_refuse('previous_file_outside', 'A listed file is not inside this business\'s own files', name)
    base_real, real = _resolve_prev_inside(root, parts, name)
    # Separator-aware: jobs/<job>2/... must never pass as jobs/<job>/...
    if not real.startswith(job_dir_real + os.sep):
        raise _prev_refuse('previous_file_outside', 'A listed file belongs to a different job', name)
    return base_real, real, '/'.join(parts), rel_base


def _hash_previous_source(base_real: str, real: str, name: str) -> tuple[str, int, str]:
    ext = os.path.splitext(name)[1].lower()
    if ext not in UPLOAD_ALLOWED_TYPES:
        raise _prev_refuse('previous_file_type_refused', 'Only PDF, PNG and JPG files can be processed', name)
    magic, mime = UPLOAD_ALLOWED_TYPES[ext]
    if not os.path.isfile(real) or os.path.islink(real):
        raise _prev_refuse('previous_file_missing', 'A file listed for this earlier job is missing', name)
    hasher = hashlib.sha256()
    total = 0
    header = b''
    try:
        with Anchored(base_real, real).open('rb') as fh:
            while True:
                block = fh.read(1024 * 1024)
                if not block:
                    break
                if len(header) < 16:
                    header += block[:16 - len(header)]
                hasher.update(block)
                total += len(block)
                if total > DEFAULT_MAX_FILE_BYTES:
                    raise _prev_refuse('previous_file_too_large', 'A file listed for this earlier job is too large', name)
    except TakeoffError:
        raise
    except OSError:
        raise _prev_refuse('previous_file_missing', 'A file listed for this earlier job could not be read', name)
    if total == 0 or not header.startswith(magic):
        raise _prev_refuse('previous_file_type_mismatch', 'A listed file is not the type its name says', name)
    return hasher.hexdigest(), total, mime


def _previous_source_entries(root: Path, tenant: str, job_id: str, pub: dict[str, Any]) -> list[Any]:
    files = pub.get('files')
    if isinstance(files, list) and files:
        return files
    jj_path = _safe_path_under(root, 'jobs', job_id, 'job.json', must_exist=False)
    if jj_path.exists():
        jj = _read_json_file(root, jj_path)
        _verify_tenant(jj, tenant, where=f'jobs/{job_id}/job.json')
        if isinstance(jj.get('sources'), list):
            return jj['sources']
    return []


def _build_previous_manifest(
    root: Path, tenant: str, job_id: str, pub: dict[str, Any], *, uploads_root: Path | None, author: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build manifest file records for a `previous` job from its own listed sources (see block above)."""
    entries = [e for e in _previous_source_entries(root, tenant, job_id, pub) if isinstance(e, dict)]
    if len(entries) > MAX_PREVIOUS_SOURCES:
        raise _prev_refuse('previous_too_many_files', 'This earlier job lists too many files to process at once')
    now = utcnow()
    files: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    located: list[tuple[dict[str, Any], str | None, str, str, str, str | None]] = []
    stat_total = 0
    for e in entries:
        kind = e.get('kind') if isinstance(e.get('kind'), str) else None
        if kind in PREVIOUS_RECORD_KINDS:
            rec = {'kind': kind}
            for k in ('name', 'record_id', 'sha256'):
                if isinstance(e.get(k), str) and e[k].strip():
                    rec[k] = e[k].strip()[:200]
            records.append(rec)
            continue
        base_real, real, rel_out, rel_base = _locate_previous_source(root, job_id, e, uploads_root)
        # Size by stat only, before anything is read or hashed (the job lock is held by the caller).
        try:
            size = os.stat(real).st_size if os.path.isfile(real) else 0
        except OSError:
            size = 0
        if size > DEFAULT_MAX_FILE_BYTES:
            raise _prev_refuse('previous_file_too_large', 'A file listed for this earlier job is too large', os.path.basename(rel_out))
        stat_total += size
        if stat_total > MAX_PREVIOUS_TOTAL_BYTES:
            raise _prev_refuse('previous_files_too_large', 'The files listed for this earlier job are too large to process together')
        located.append((e, kind, base_real, real, rel_out, rel_base))
    for e, kind, base_real, real, rel_out, rel_base in located:
        name = os.path.basename(rel_out)
        sha, nbytes, mime = _hash_previous_source(base_real, real, name)
        declared_sha = e.get('sha256')
        declared_bytes = e.get('bytes')
        if (isinstance(declared_sha, str) and declared_sha and declared_sha.lower() != sha) or (
            isinstance(declared_bytes, int) and not isinstance(declared_bytes, bool) and declared_bytes != nbytes
        ):
            raise _prev_refuse('previous_file_changed', 'A file listed for this earlier job has changed since it was filed', name)
        if sha in seen:
            continue
        seen.add(sha)
        rec_f: dict[str, Any] = {
            'name': name,
            'rel_path': rel_out,
            'sha256': sha,
            'bytes': nbytes,
            'mime': mime,
            'uploaded_at': now,
            'uploaded_by': author,
            'source': 'previous',
        }
        if kind:
            rec_f['source_kind'] = kind[:40]
        if rel_base:
            rec_f['rel_base'] = rel_base
        files.append(rec_f)
    if not files:
        raise _prev_refuse('previous_no_files', 'This earlier job has no plan or image files to process')
    return files, records


def start_job(
    root: Path,
    tenant: str,
    job_id: str,
    *,
    payload: dict[str, Any],
    author: str,
    lane_paused: bool | None = None,
    uploads_root: Path | None = None,
) -> tuple[dict[str, Any], int]:
    """POST /api/biz/v1/takeoff/jobs/<job>/start — write requests/<job>.json with N7 dedupe & new-rev rule.

    `uploads_root` is this tenant's own uploads dir (only used to resolve the source files of a
    `previous` job whose public.json lists `openvoiceui/uploads/...` paths).
    """
    job_id = validate_job_id(job_id)
    pub = _read_public(root, tenant, job_id)
    if not isinstance(payload, dict):
        raise TakeoffError(400, 'bad_body', 'Expected JSON object')
    scrub_prices(payload)

    extra = set(payload.keys()) - {'owner_words', 'title'}
    if extra:
        raise TakeoffError(400, 'unknown_fields', 'Only owner_words and optional title are accepted', keys=sorted(extra))

    owner_words = payload.get('owner_words')
    if not isinstance(owner_words, str) or not owner_words.strip() or len(owner_words) > 4000:
        raise TakeoffError(422, 'invalid_owner_words', 'owner_words must be 1..4000 characters')
    owner_words = owner_words.strip()

    title = payload.get('title')
    if title is not None:
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 160:
            raise TakeoffError(422, 'invalid_title', 'title must be 1..160 characters')
        title = title.strip()
    else:
        title = str(pub.get('title') or job_id)

    previous_records: list[dict[str, Any]] = []
    with _job_files_lock(root, job_id):
        manifest = _load_files_manifest(root, tenant, job_id)
        files = [f for f in manifest.get('files', []) if isinstance(f, dict) and f.get('sha256')]
        if not files and pub.get('status') == 'previous':
            # An earlier job kept on file: build the start manifest from that job's OWN listed
            # sources (public.json files[] / job.json sources[]), each resolved inside this
            # tenant's own cell, hashed from the real bytes. Persist it so a repeat Process
            # dedupes instead of failing.
            files, previous_records = _build_previous_manifest(
                root, tenant, job_id, pub, uploads_root=uploads_root, author=author
            )
            manifest['tenant'] = tenant
            manifest['job'] = job_id
            manifest['files'] = files
            man_path = _safe_path_under(root, 'jobs', job_id, 'files', 'manifest.json', must_exist=False)
            _atomic_write_json(root, man_path, manifest)
    if not files:
        raise TakeoffError(422, 'no_files_uploaded', 'Upload at least one plan file before starting a takeoff')

    bundle_sha = _bundle_sha256(files)
    words_sha = _owner_words_sha256(owner_words)

    # Honest default (Contract §3): ALWAYS report accepted_not_processing unless a positive,
    # fresh ingest signal exists (or explicitly overridden in test/config).
    env_paused = (os.environ.get('TAKEOFF_LANE_PAUSED') or '').strip().lower()
    if lane_paused is True or env_paused in ('1', 'true', 'yes'):
        ingest_active = False
    else:
        ingest_active = _has_fresh_ingest_signal(root)

    start_state = 'queued' if ingest_active else 'accepted_not_processing'
    next_step_plain = 'Queued — we will begin processing shortly.' if ingest_active else PAUSED_NEXT_STEP_PLAIN

    # N7 dedupe & new-revision check across tenant requests
    existing = _scan_existing_requests(root, tenant)
    same_bundle: dict[str, Any] | None = None
    for req in existing:
        if req.get('files_bundle_sha256') == bundle_sha:
            if req.get('owner_words_sha256') == words_sha:
                return (
                    {
                        'deduped': True,
                        'tenant': tenant,
                        'job': req['job'],
                        'request_kind': req.get('request_kind', 'new_job'),
                        'start_state': start_state,
                        'status': 'queued',
                        'status_label': STATUS_LABELS['queued'],
                        'next_step_plain': next_step_plain,
                        'files': req.get('files') if isinstance(req.get('files'), list) else [],
                        'files_bundle_sha256': bundle_sha,
                        'owner_words_sha256': words_sha,
                    },
                    200,
                )
            same_bundle = req

    now = utcnow()
    if same_bundle is not None:
        target_job = str(same_bundle['job'])
        request_kind = 'new_revision'
    else:
        target_job = job_id
        request_kind = 'new_job'

    req_files = []
    for f in files:
        rf = {
            'name': f['name'],
            'rel_path': f['rel_path'],
            'sha256': f['sha256'],
            'bytes': f['bytes'],
            'mime': f['mime'],
        }
        if f.get('rel_base') == 'tenant_root':
            rf['rel_base'] = 'tenant_root'
        req_files.append(rf)
    req_doc = {
        'schema_version': 'jamdash_takeoff_request_v1',
        'tenant': tenant,
        'job': target_job,
        'request_kind': request_kind,
        'title': title,
        'owner_words': owner_words,
        'owner_words_sha256': words_sha,
        'author': author,
        'created': now,
        'files': req_files,
        'files_bundle_sha256': bundle_sha,
    }
    if previous_records or any(f.get('source') == 'previous' for f in files):
        req_doc['source'] = 'previous'
    if previous_records:
        req_doc['previous_records'] = previous_records
    req_path = _safe_path_under(root, 'requests', f'{target_job}.json', must_exist=False)
    _atomic_write_json(root, req_path, req_doc)

    # Update target job's public.json and index.json status honestly
    target_pub = _read_public(root, tenant, target_job)
    target_pub['status'] = 'queued'
    target_pub['status_label'] = STATUS_LABELS['queued']
    target_pub['next_step_plain'] = next_step_plain
    target_pub['updated'] = now
    target_pub_path = _safe_path_under(root, 'jobs', target_job, 'public.json', must_exist=False)
    _atomic_write_json(root, target_pub_path, target_pub)
    _upsert_index_row(root, tenant, {
        'tenant': tenant,
        'job': target_job,
        'title': target_pub.get('title') or title,
        'created': target_pub.get('created') or now,
        'updated': now,
        'status': 'queued',
        'status_label': STATUS_LABELS['queued'],
        'next_step_plain': next_step_plain,
        'rev': target_pub.get('rev'),
        'revision_hash': target_pub.get('revision_hash'),
        'parent_revision_hashes': target_pub.get('parent_revision_hashes') or [],
        'trust_summary': target_pub.get('trust_summary') or {'verified': 0, 'needs_review': 0, 'total': 0},
        'test_data': bool(target_pub.get('test_data', False)),
    })

    return (
        {
            'deduped': False,
            'tenant': tenant,
            'job': target_job,
            'request_kind': request_kind,
            'start_state': start_state,
            'status': 'queued',
            'status_label': STATUS_LABELS['queued'],
            'next_step_plain': next_step_plain,
            'files': req_files,
            'files_bundle_sha256': bundle_sha,
            'owner_words_sha256': words_sha,
        },
        202,
    )

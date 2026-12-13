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
    done, failed, or honest unknown ("Checking") — internal lane states like "foggy" never leak.
  * View-state filenames are ALWAYS sha256(session_key).json — never raw session/user IDs (G6/N5).
  * R1 provenance on state.json writes: via in {'touch', 'voice', 'agent'}; agent-entered writes
    without an owner voice_turn_id are forced confirmed=False ("entered by your assistant, not
    confirmed") and owner_answer_eligible=False.
  * Missing/empty takeoff folder returns a clean empty 200 list (is_sample_fixture=False) — never
    silent fallback to sample/fixture data (G7).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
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
}

STATUS_LABELS = {
    'queued': 'Queued',
    'processing': 'Processing',
    'needs_review': 'Needs review',
    'done': 'Done',
    'failed': 'Failed',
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


def scrub_prices(obj: Any, *, path: str = '$') -> Any:
    """Fail-closed recursive price scrubber (G10/N6, Host Ruling 468).

    Rejects any forbidden pricing key or any string containing '$' or currency amounts.
    Allowlists ONLY `quote_handoff_url` and `quote_engine_configured`.
    """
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
                raise TakeoffError(
                    422,
                    'price_content_refused',
                    'This takeoff contains pricing data, which is not allowed.',
                    offending_path=f'{path}.{k}',
                )
            scrub_prices(v, path=f'{path}.{k}')
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            scrub_prices(item, path=f'{path}[{idx}]')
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


def get_view_state(root: Path, tenant: str, *, own_session_hash: str | None = None) -> dict[str, Any]:
    """GET /api/biz/v1/takeoff/view-state — returns active session state & active_session_hash."""
    active_hash, active_state, count = _latest_active_view_state(root, tenant)
    chosen_hash = active_hash
    chosen_state = active_state
    if own_session_hash and SHA256_RE.fullmatch(own_session_hash):
        own_path = _safe_path_under(root, 'view-state', f'{own_session_hash}.json', must_exist=False)
        if own_path.exists() and own_path.is_file():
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
    record: dict[str, Any] = {
        'schema_version': 'jamdash_takeoff_view_state_v1',
        'tenant': tenant,
        'session_hash': session_hash,
        'last_seen_at': now,
        'updated_by': author,
    }
    for k in ('job', 'view', 'item_id', 'node_id', 'line_anchor', 'proof_id', 'filter_status', 'tv_mode', 'last_action_result', 'ui'):
        if k in payload:
            record[k] = payload[k]
    if rev is not None:
        record['rev'] = rev
    if rev_hash is not None:
        record['revision_hash'] = rev_hash

    root.mkdir(parents=True, exist_ok=True)
    target = _safe_path_under(root, 'view-state', f'{session_hash}.json', must_exist=False)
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

    via = payload.get('via')
    if via not in ALLOWED_VIA:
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

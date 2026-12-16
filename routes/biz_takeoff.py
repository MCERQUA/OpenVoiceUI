"""routes/biz_takeoff.py — Per-tenant Takeoff API (/api/biz/v1/takeoff/...).

Registered on `biz_bp` via `register(bp, api, ctx)` in `routes/biz.py` so the
common backend's `_authenticate` gate runs first on every request.

P2 routes implemented here (docs/jambot/jamdash-takeoff-contract.md §5):
  GET  /api/biz/v1/takeoff/jobs
  GET  /api/biz/v1/takeoff/jobs/<job>
  GET  /api/biz/v1/takeoff/jobs/<job>/rev/<rev>
  GET  /api/biz/v1/takeoff/jobs/<job>/rev/<rev>/proof/<proof_id>
  GET  /api/biz/v1/takeoff/jobs/<job>/model
  GET  /api/biz/v1/takeoff/jobs/<job>/brief
  GET  /api/biz/v1/takeoff/jobs/<job>/status
  GET  /api/biz/v1/takeoff/view-state
  POST /api/biz/v1/takeoff/view-state        (human owner session only; agent key -> 403)
  GET  /api/biz/v1/takeoff/jobs/<job>/state
  POST /api/biz/v1/takeoff/jobs/<job>/state  (human owner session only; agent key -> 403)
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from flask import current_app, g, jsonify, request, send_file

from services.biz import metering as _metering
from services.biz import takeoff as _takeoff

logger = logging.getLogger(__name__)


def _meter(tool: str, *, tenant: str | None, outcome: str, rc: int, t0: float) -> None:
    caller = getattr(g, 'biz_role', None) or 'unknown'
    _metering.record_api_usage(
        api='takeoff',
        tool=tool,
        tenant=tenant,
        caller=caller,
        outcome=outcome,
        rc=rc,
        dur_ms=int((time.monotonic() - t0) * 1000),
        uploads_dir=current_app.config.get('TAKEOFF_UPLOADS_DIR') or current_app.config.get('BRAND_KIT_UPLOADS_DIR'),
        usage_log_path=current_app.config.get('TAKEOFF_USAGE_LOG') or current_app.config.get('BRAND_KIT_USAGE_LOG'),
    )


def _has_tenant_param(body: Any) -> bool:
    if any(k.lower() == 'tenant' for k in request.args.keys()):
        return True
    if any(k.lower() == 'tenant' for k in request.form.keys()):
        return True
    if isinstance(body, dict) and any(str(k).lower() == 'tenant' for k in body.keys()):
        return True
    return False


def _actor_id(ctx: Any) -> str:
    uid = getattr(g, 'clerk_user_id', None)
    if isinstance(uid, str) and uid.strip():
        return uid.strip()
    by = ctx.by() if hasattr(ctx, 'by') else getattr(g, 'biz_by', None)
    if isinstance(by, str) and by.startswith('clerk:'):
        return by[len('clerk:'):]
    return str(by or 'local:owner')


def _session_key_from_request(body: dict[str, Any] | None = None) -> str | None:
    key = (
        request.headers.get('X-Takeoff-Session')
        or request.args.get('session_key')
        or (body.get('session_key') if isinstance(body, dict) else None)
    )
    if isinstance(key, str) and key.strip():
        return key.strip()[:128]
    return None


def register(bp, api, ctx):
    """Register P2 takeoff routes on `biz_bp`."""

    def _preflight(tool: str, *, owner_only: bool = False, read_body: bool = False):
        t0 = time.monotonic()
        store = ctx.store()
        tenant = store.tenant
        body = request.get_json(silent=True) if read_body else None

        if _has_tenant_param(body):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return None, None, None, None, (
                jsonify({
                    'error': 'tenant_param_refused',
                    'message': "The takeoff API serves only this container's tenant; it never takes a tenant parameter",
                }),
                400,
            )

        if getattr(g, 'biz_sandbox', None):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return None, None, None, None, (
                jsonify({'error': 'sandbox_refused', 'message': 'A sandbox cannot access takeoff endpoints'}),
                400,
            )

        if owner_only and getattr(g, 'biz_role', None) != 'owner':
            _meter(tool, tenant=tenant, outcome='denied', rc=403, t0=t0)
            return None, None, None, None, (
                jsonify({
                    'error': 'owner_only',
                    'message': 'Only a signed-in human owner session may perform this takeoff action',
                }),
                403,
            )

        root = _takeoff.resolve_takeoff_root(store, current_app.config)
        return t0, tenant, root, body, None

    def _handle_error(tool: str, tenant: str | None, t0: float, exc: _takeoff.TakeoffError):
        outcome = 'denied' if exc.status in (400, 401, 403, 409, 422) else 'error'
        _meter(tool, tenant=tenant, outcome=outcome, rc=exc.status, t0=t0)
        return jsonify(exc.to_dict()), exc.status

    @bp.get(f'{api}/takeoff/jobs')
    def takeoff_list():
        tool = f'GET {api}/takeoff/jobs'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        try:
            data = _takeoff.list_jobs(root, tenant)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/archive')
    def takeoff_archive():
        tool = f'GET {api}/takeoff/archive'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        from services.biz import quoting_view as _qv
        from services.paths import CANVAS_PAGES_DIR as _DEFAULT_CANVAS_DIR
        ws_cfg = current_app.config.get('TAKEOFF_QUOTING_WORKSPACE')
        ws_dir = Path(ws_cfg) if ws_cfg else _qv.resolve_workspace()
        cv_cfg = current_app.config.get('TAKEOFF_CANVAS_PAGES_DIR')
        cv_dir = Path(cv_cfg) if cv_cfg else Path(_DEFAULT_CANVAS_DIR)
        try:
            data = _takeoff.list_archive(root, tenant, workspace_dir=ws_dir, canvas_pages_dir=cv_dir)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/jobs/<job>')
    def takeoff_get(job):
        tool = f'GET {api}/takeoff/jobs/<job>'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        try:
            data = _takeoff.get_job(root, tenant, job)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/jobs/<job>/rev/<rev>')
    def takeoff_rev_detail(job, rev):
        tool = f'GET {api}/takeoff/jobs/<job>/rev/<rev>'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        raw_if_match = (request.headers.get('If-Match') or '').strip()
        if raw_if_match.startswith('W/'):
            raw_if_match = raw_if_match[2:].strip()
        expected_hash = (
            request.args.get('expected_revision_hash')
            or raw_if_match
            or ''
        ).strip().strip('"') or None
        try:
            data = _takeoff.get_revision_detail(
                root, tenant, job, rev, expected_revision_hash=expected_hash
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/jobs/<job>/rev/<rev>/proof/<proof_id>')
    def takeoff_proof(job, rev, proof_id):
        tool = f'GET {api}/takeoff/jobs/<job>/rev/<rev>/proof/<proof_id>'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        try:
            path, mime = _takeoff.resolve_proof_file(root, tenant, job, rev, proof_id)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            resp = send_file(path, mimetype=mime, max_age=0, conditional=False, etag=False)
            resp.headers['X-Content-Type-Options'] = 'nosniff'
            resp.headers['Cache-Control'] = 'private, no-store'
            resp.headers['Content-Security-Policy'] = "default-src 'none'; sandbox"
            return resp
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/jobs/<job>/rev/<rev>/sheet/<sheet_id>')
    def takeoff_sheet(job, rev, sheet_id):
        tool = f'GET {api}/takeoff/jobs/<job>/rev/<rev>/sheet/<sheet_id>'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        try:
            path, mime = _takeoff.resolve_sheet_file(root, tenant, job, rev, sheet_id)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            resp = send_file(path, mimetype=mime, max_age=0, conditional=False, etag=False)
            resp.headers['X-Content-Type-Options'] = 'nosniff'
            resp.headers['Cache-Control'] = 'private, no-store'
            resp.headers['Content-Security-Policy'] = "default-src 'none'; sandbox"
            return resp
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/jobs/<job>/model')
    def takeoff_model(job):
        tool = f'GET {api}/takeoff/jobs/<job>/model'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        rev = (request.args.get('rev') or '').strip() or None
        try:
            path = _takeoff.resolve_model_file(root, tenant, job, rev=rev)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            resp = send_file(path, mimetype='model/gltf-binary', max_age=0, conditional=False, etag=False)
            resp.headers['X-Content-Type-Options'] = 'nosniff'
            resp.headers['Cache-Control'] = 'private, no-store'
            return resp
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/jobs/<job>/brief')
    def takeoff_brief(job):
        tool = f'GET {api}/takeoff/jobs/<job>/brief'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        rev = (request.args.get('rev') or '').strip() or None
        try:
            data = _takeoff.get_brief(root, tenant, job, rev=rev)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/jobs/<job>/status')
    def takeoff_status(job):
        tool = f'GET {api}/takeoff/jobs/<job>/status'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        try:
            data = _takeoff.get_status(root, tenant, job)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/view-state')
    def takeoff_view_state_get():
        tool = f'GET {api}/takeoff/view-state'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        own_hash = None
        strict_own = False
        if getattr(g, 'biz_role', None) == 'owner':
            strict_own = True
            own_hash = _takeoff.session_hash_for(_actor_id(ctx), _session_key_from_request())
        try:
            data = _takeoff.get_view_state(
                root, tenant, own_session_hash=own_hash, strict_own=strict_own
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/view-state')
    def takeoff_view_state_post():
        tool = f'POST {api}/takeoff/view-state'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_body', 'message': 'JSON object body required'}), 400
        actor = _actor_id(ctx)
        shash = _takeoff.session_hash_for(actor, _session_key_from_request(body))
        try:
            data = _takeoff.save_view_state(
                root, tenant, session_hash=shash, payload=body, author=actor
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/jobs/<job>/state')
    def takeoff_state_get(job):
        tool = f'GET {api}/takeoff/jobs/<job>/state'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        try:
            data = _takeoff.get_job_state(root, tenant, job)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/jobs/<job>/state')
    def takeoff_state_post(job):
        tool = f'POST {api}/takeoff/jobs/<job>/state'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_body', 'message': 'JSON object body required'}), 400
        actor = _actor_id(ctx)
        try:
            data = _takeoff.save_job_state(
                root, tenant, job, payload=body, author=actor
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=201, t0=t0)
            return jsonify(data), 201
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    # ── P3 routes: draft job creation, chunked upload (N3), and intake/start (G12, N7) ──

    @bp.post(f'{api}/takeoff/jobs')
    def takeoff_create():
        tool = f'POST {api}/takeoff/jobs'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_body', 'message': 'JSON object body required'}), 400
        actor = _actor_id(ctx)
        try:
            data = _takeoff.create_draft_job(root, tenant, payload=body, author=actor)
            _meter(tool, tenant=tenant, outcome='ok', rc=201, t0=t0)
            return jsonify(data), 201
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/jobs/<job>/files/init')
    def takeoff_upload_init(job):
        tool = f'POST {api}/takeoff/jobs/<job>/files/init'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_body', 'message': 'JSON object body required'}), 400
        actor = _actor_id(ctx)
        max_file = int(current_app.config.get('TAKEOFF_MAX_FILE_BYTES', _takeoff.DEFAULT_MAX_FILE_BYTES))
        max_job = int(current_app.config.get('TAKEOFF_MAX_JOB_BYTES', _takeoff.DEFAULT_MAX_JOB_BYTES))
        max_open = int(current_app.config.get('TAKEOFF_MAX_OPEN_UPLOADS_PER_JOB', _takeoff.DEFAULT_MAX_OPEN_UPLOADS_PER_JOB))
        try:
            data = _takeoff.init_chunked_upload(
                root, tenant, job, payload=body, author=actor,
                max_file_bytes=max_file, max_job_bytes=max_job, max_open_uploads=max_open,
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=201, t0=t0)
            return jsonify(data), 201
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.put(f'{api}/takeoff/jobs/<job>/files/<upload_id>/part/<int:part_num>')
    def takeoff_upload_part(job, upload_id, part_num):
        tool = f'PUT {api}/takeoff/jobs/<job>/files/<upload_id>/part/<n>'
        t0, tenant, root, _, err = _preflight(tool, owner_only=True, read_body=False)
        if err:
            return err
        chunk_data = request.get_data(cache=False, as_text=False)
        part_sha = request.headers.get('X-Part-Sha256')
        try:
            data = _takeoff.upload_chunk_part(
                root, tenant, job, upload_id, part_num,
                chunk_data=chunk_data, part_sha256=part_sha,
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/jobs/<job>/files/<upload_id>/complete')
    def takeoff_upload_complete(job, upload_id):
        tool = f'POST {api}/takeoff/jobs/<job>/files/<upload_id>/complete'
        t0, tenant, root, _, err = _preflight(tool, owner_only=True, read_body=False)
        if err:
            return err
        actor = _actor_id(ctx)
        try:
            data = _takeoff.complete_chunked_upload(root, tenant, job, upload_id, author=actor)
            rc = 200 if data.get('already_completed') else 201
            _meter(tool, tenant=tenant, outcome='ok', rc=rc, t0=t0)
            return jsonify(data), rc
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/jobs/<job>/start')
    def takeoff_start(job):
        tool = f'POST {api}/takeoff/jobs/<job>/start'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_body', 'message': 'JSON object body required'}), 400
        actor = _actor_id(ctx)
        paused_cfg = current_app.config.get('TAKEOFF_LANE_PAUSED')
        # This container's own uploads dir: only used to resolve a `previous` job's listed sources.
        uploads_cfg = current_app.config.get('TAKEOFF_UPLOADS_ROOT')
        if uploads_cfg:
            uploads_root = Path(str(uploads_cfg))
        else:
            from services.paths import UPLOADS_DIR as uploads_root
        try:
            data, rc = _takeoff.start_job(
                root, tenant, job, payload=body, author=actor,
                lane_paused=paused_cfg, uploads_root=uploads_root,
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=rc, t0=t0)
            return jsonify(data), rc
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    # ── P4 routes: proposals (N2/R4), human-only marks (G4/N1/N2/R2), feedback (C3/C4), quote handoff (§5.2) ──

    @bp.get(f'{api}/takeoff/jobs/<job>/proposals')
    def takeoff_proposals_get(job):
        tool = f'GET {api}/takeoff/jobs/<job>/proposals'
        t0, tenant, root, _, err = _preflight(tool, owner_only=True)
        if err:
            return err
        shash = _takeoff.session_hash_for(_actor_id(ctx), _session_key_from_request())
        try:
            data = _takeoff.get_proposal(root, tenant, job, session_hash=shash)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/jobs/<job>/proposals')
    def takeoff_proposals_post(job):
        tool = f'POST {api}/takeoff/jobs/<job>/proposals'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_body', 'message': 'JSON object body required'}), 400
        actor = _actor_id(ctx)
        shash = _takeoff.session_hash_for(actor, _session_key_from_request(body))
        try:
            data = _takeoff.create_proposal(
                root, tenant, job, session_hash=shash, payload=body, author=actor,
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=201, t0=t0)
            return jsonify(data), 201
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.get(f'{api}/takeoff/jobs/<job>/marks')
    def takeoff_marks_get(job):
        tool = f'GET {api}/takeoff/jobs/<job>/marks'
        t0, tenant, root, _, err = _preflight(tool)
        if err:
            return err
        try:
            data = _takeoff.list_marks(root, tenant, job)
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/jobs/<job>/marks')
    def takeoff_marks_post(job):
        tool = f'POST {api}/takeoff/jobs/<job>/marks'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_body', 'message': 'JSON object body required'}), 400
        actor = _actor_id(ctx)
        shash = _takeoff.session_hash_for(actor, _session_key_from_request(body))
        ref_raw = request.headers.get('Referer') or ''
        ref_path = urlparse(ref_raw).path if ref_raw else ''
        try:
            data = _takeoff.record_mark(
                root, tenant, job,
                session_hash=shash,
                payload=body,
                author=actor,
                sec_fetch_site=request.headers.get('Sec-Fetch-Site'),
                referer_path=ref_path,
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=201, t0=t0)
            return jsonify(data), 201
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/jobs/<job>/feedback')
    def takeoff_feedback_post(job):
        tool = f'POST {api}/takeoff/jobs/<job>/feedback'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_body', 'message': 'JSON object body required'}), 400
        actor = _actor_id(ctx)
        try:
            data = _takeoff.submit_feedback(root, tenant, job, payload=body, author=actor)
            _meter(tool, tenant=tenant, outcome='ok', rc=201, t0=t0)
            return jsonify(data), 201
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/jobs/<job>/quote-handoff/prepare')
    def takeoff_quote_prepare(job):
        tool = f'POST {api}/takeoff/jobs/<job>/quote-handoff/prepare'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            body = {}
        actor = _actor_id(ctx)
        shash = _takeoff.session_hash_for(actor, _session_key_from_request(body))
        try:
            data = _takeoff.prepare_quote_handoff(
                root, tenant, job,
                session_hash=shash,
                payload=body,
                author=actor,
                app_config=current_app.config,
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    @bp.post(f'{api}/takeoff/jobs/<job>/quote-handoff/commit')
    def takeoff_quote_commit(job):
        tool = f'POST {api}/takeoff/jobs/<job>/quote-handoff/commit'
        t0, tenant, root, body, err = _preflight(tool, owner_only=True, read_body=True)
        if err:
            return err
        if not isinstance(body, dict):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_body', 'message': 'JSON object body required'}), 400
        actor = _actor_id(ctx)
        shash = _takeoff.session_hash_for(actor, _session_key_from_request(body))
        try:
            data = _takeoff.commit_quote_handoff(
                root, tenant, job,
                session_hash=shash,
                payload=body,
                author=actor,
                app_config=current_app.config,
            )
            _meter(tool, tenant=tenant, outcome='ok', rc=200, t0=t0)
            return jsonify(data), 200
        except _takeoff.TakeoffError as exc:
            return _handle_error(tool, tenant, t0, exc)

    return [
        'takeoff_list',
        'takeoff_get',
        'takeoff_rev_detail',
        'takeoff_proof',
        'takeoff_sheet',
        'takeoff_model',
        'takeoff_brief',
        'takeoff_status',
        'takeoff_view_state_get',
        'takeoff_view_state_post',
        'takeoff_state_get',
        'takeoff_state_post',
        'takeoff_create',
        'takeoff_upload_init',
        'takeoff_upload_part',
        'takeoff_upload_complete',
        'takeoff_start',
        'takeoff_proposals_get',
        'takeoff_proposals_post',
        'takeoff_marks_get',
        'takeoff_marks_post',
        'takeoff_feedback_post',
        'takeoff_quote_prepare',
        'takeoff_quote_commit',
    ]

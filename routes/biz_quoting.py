"""routes/biz_quoting.py — read-only per-tenant Quoting API (/api/biz/v1/quoting/...).

Registered on `biz_bp` via `register(bp, api, ctx)` in `routes/biz.py`, so the common backend's
`_authenticate` gate runs first on every request (tenant fixed by the container, tenant params refused,
Clerk allowlist, agent key).

  GET /api/biz/v1/quoting/jobs?limit=&sort=-updated_at     the job board
  GET /api/biz/v1/quoting/jobs/<id>                        one job: stages, gaps, lines, totals, crew
  GET /api/biz/v1/quoting/jobs/<id>/estimate.png?w=&h=&mono=   B&W estimate image of the ISSUED quote

READ-ONLY: every other verb on /quoting/... is 405. Nothing here prices, issues, writes or sends.
Who may read: the business OWNER (a signed-in login in the owner set: BIZ_OWNER_CLERK_IDS, else the
allowlist minus platform operators) and this business's own agent key. A platform operator or admin
login that is on the allowlist but is not an owner gets 403: estimates are owner-only.
Data: services/biz/quoting_view.py (dollar figures only from the engine's issued quote snapshots).
"""
from __future__ import annotations

import time

from flask import Response, current_app, g, jsonify, request

from services.biz import metering as _metering
from services.biz import quoting_view as _qv

SORTS = {'-updated_at': True, 'updated_at': False}
LIMIT_DEFAULT, LIMIT_MAX = 50, 200
W_RANGE, H_RANGE = (270, 2160), (337, 2700)


def _meter(tool: str, *, tenant, outcome: str, rc: int, t0: float) -> None:
    _metering.record_api_usage(
        api='quoting', tool=tool, tenant=tenant, caller=getattr(g, 'biz_role', None) or 'unknown',
        outcome=outcome, rc=rc, dur_ms=int((time.monotonic() - t0) * 1000),
        uploads_dir=current_app.config.get('QUOTING_UPLOADS_DIR'),
        usage_log_path=current_app.config.get('QUOTING_USAGE_LOG'),
    )


def _is_owner_login() -> bool:
    """The caller is this business's owner (never an operator/admin login that is merely allowlisted)."""
    if getattr(g, 'biz_admin', False):
        return False
    try:
        from services.biz.packs.social import owner_logins
        owners, _src = owner_logins()
    except Exception:                                   # cannot tell who owns: nobody does
        return False
    return getattr(g, 'biz_by', None) in owners


def register(bp, api, ctx):
    base = f'{api}/quoting'

    def _preflight(tool: str):
        t0 = time.monotonic()
        store = ctx.store()
        tenant = store.tenant
        if any(k.lower() == 'tenant' for k in request.args.keys()):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return t0, tenant, (jsonify({'error': 'tenant_param_refused',
                                         'message': "The quoting API serves only this container's business; "
                                                    'it never takes a tenant parameter'}), 400)
        if getattr(g, 'biz_sandbox', None):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return t0, tenant, (jsonify({'error': 'sandbox_refused',
                                         'message': 'A sandbox cannot read quoting records'}), 400)
        role = getattr(g, 'biz_role', None)
        if role == 'agent' or (role == 'owner' and _is_owner_login()):
            return t0, tenant, None
        _meter(tool, tenant=tenant, outcome='denied', rc=403, t0=t0)
        return t0, tenant, (jsonify({'error': 'owner_only',
                                     'message': "Quoting records are visible to this business's owner only"}), 403)

    def _job_or_404(src, job_id, tool, tenant, t0):
        if not _qv.JOB_ID_RE.match(job_id or ''):
            _meter(tool, tenant=tenant, outcome='denied', rc=400, t0=t0)
            return None, (jsonify({'error': 'bad_job_id', 'message': 'Not a job id'}), 400)
        if src.jobs is None:
            _meter(tool, tenant=tenant, outcome='unknown', rc=404, t0=t0)
            return None, (jsonify({'error': 'job_not_found', 'status': 'unknown', 'reason': src.jobs_reason}), 404)
        job = src.find(job_id)
        if job is None:
            _meter(tool, tenant=tenant, outcome='error', rc=404, t0=t0)
            return None, (jsonify({'error': 'job_not_found', 'status': 'unknown',
                                   'reason': 'no job with this id in the job record'}), 404)
        return job, None

    @bp.get(f'{base}/jobs')
    def quoting_jobs():
        t0, tenant, refused = _preflight('jobs')
        if refused:
            return refused
        sort = request.args.get('sort', '-updated_at')
        if sort not in SORTS:
            _meter('jobs', tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_sort', 'message': 'sort must be -updated_at or updated_at'}), 400
        try:
            limit = int(request.args.get('limit', LIMIT_DEFAULT))
        except ValueError:
            limit = -1
        if not 1 <= limit <= LIMIT_MAX:
            _meter('jobs', tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_limit', 'message': f'limit must be 1..{LIMIT_MAX}'}), 400
        src = _qv.Sources.load(_qv.resolve_workspace())
        items = [_qv.list_item(j, src) for j in (src.jobs or [])]
        items.sort(key=lambda it: it['updated_at'] or '', reverse=SORTS[sort])
        status, reason = _qv.overall(src, items)
        _meter('jobs', tenant=tenant, outcome='ok', rc=200, t0=t0)
        return jsonify({'items': items[:limit], 'total': len(items), 'status': status, 'reason': reason})

    @bp.get(f'{base}/jobs/<job_id>')
    def quoting_job(job_id):
        t0, tenant, refused = _preflight('job')
        if refused:
            return refused
        src = _qv.Sources.load(_qv.resolve_workspace())
        job, err = _job_or_404(src, job_id, 'job', tenant, t0)
        if err:
            return err
        d = _qv.detail(job, src)
        d['status'], d['reason'] = _qv.detail_status(d)
        _meter('job', tenant=tenant, outcome='ok', rc=200, t0=t0)
        return jsonify(d)

    @bp.get(f'{base}/jobs/<job_id>/estimate.png')
    def quoting_estimate_png(job_id):
        t0, tenant, refused = _preflight('estimate_png')
        if refused:
            return refused
        try:
            w = int(request.args.get('w', 1080))
            h = int(request.args.get('h', 1350))
        except ValueError:
            w = h = -1
        mono = request.args.get('mono', '1')
        if not (W_RANGE[0] <= w <= W_RANGE[1] and H_RANGE[0] <= h <= H_RANGE[1]) or mono not in ('0', '1'):
            _meter('estimate_png', tenant=tenant, outcome='denied', rc=400, t0=t0)
            return jsonify({'error': 'bad_params',
                            'message': f'w {W_RANGE[0]}..{W_RANGE[1]}, h {H_RANGE[0]}..{H_RANGE[1]}, mono 0|1'}), 400
        src = _qv.Sources.load(_qv.resolve_workspace())
        job, err = _job_or_404(src, job_id, 'estimate_png', tenant, t0)
        if err:
            return err
        d = _qv.detail(job, src)
        if d.get('line_items') is None or (d.get('totals') or {}).get('amount') is None:
            _meter('estimate_png', tenant=tenant, outcome='unknown', rc=409, t0=t0)
            return jsonify({'error': 'no_issued_quote', 'status': 'unknown',
                            'reason': d['reasons'].get('totals') or d['reasons'].get('totals.amount')}), 409
        png = _qv.render_estimate_png(d, src, w=w, h=h, mono=mono == '1')
        _meter('estimate_png', tenant=tenant, outcome='ok', rc=200, t0=t0)
        resp = Response(png, mimetype='image/png')
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        resp.headers['Content-Disposition'] = f'inline; filename="estimate-{job["id"]}.png"'
        return resp

    @bp.route(base, methods=['POST', 'PUT', 'PATCH', 'DELETE'], endpoint='quoting_read_only_root')
    @bp.route(f'{base}/<path:rest>', methods=['POST', 'PUT', 'PATCH', 'DELETE'])
    def quoting_read_only(rest=''):
        return jsonify({'error': 'read_only',
                        'message': 'The quoting API is read-only: no create, edit, delete or send'}), 405, \
            {'Allow': 'GET, HEAD, OPTIONS'}

    return ['quoting_jobs', 'quoting_job', 'quoting_estimate_png', 'quoting_read_only']

"""routes/biz_hub_ask.py — POST /api/biz/v1/hub-ask: the hub's Ask box, for every section (ads, content, anything).

Body {text, view?}.  text 1..2000 chars; view = the hub section it came from ([a-z0-9._-], <= 40, optional).

Rules (platform ruling 2026-12-08, jamhub-ops PR B):
  * The lane that receives it is derived SERVER-SIDE from this container's own tenant (<tenant>-sms@<OVU_MESH_DOMAIN>, tenant =
    the store's, verified against the container env when the store opened). No request field names a lane or a
    tenant (the blueprint gate already refuses `tenant` anywhere). One tenant can never mail another.
  * Owner only (Clerk session / local owner). An agent key is refused: an agent does not ask itself.
  * Rate-limited per business from the store itself (so it holds across gunicorn workers): 3 per minute, 20 per hour.
  * It writes ONE task record (status=asked, hub_ask=true) and sends ONE mesh mail. Nothing else: no pack enable,
    no spend, no write to any other collection.
  * Honest outcome: 201 {delivered: true} only when the broker reported the mail queued; otherwise 502 with the
    record id and delivered:false (the record stays, status=asked), 504-style outcome_unknown is said as unknown.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from flask import g, jsonify, request

logger = logging.getLogger(__name__)

TEXT_MAX = 2000
PER_MINUTE = 3
PER_HOUR = 20
_VIEW_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,39}$')
_TENANT_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
# Serialises count-then-create inside one worker process. Across gunicorn workers the count is read from the store,
# so a burst split over N workers can overshoot the limit by at most N-1 asks; accepted (owner-only, one record
# + one mail each, and the next request sees the true count).
_ASK_LOCK = threading.Lock()


def lane_for(tenant: str) -> str:
    """The one lane a tenant's asks go to. Pure function of the tenant; nothing from a request."""
    if not _TENANT_RE.match(tenant or ''):
        raise ValueError('unsafe tenant')
    from services.host_broker import lane_uri
    lane = lane_uri(f'{tenant}-sms')
    if not lane:
        raise ValueError('no agent mesh configured')
    return lane


def _iso(dt):
    return dt.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _recent(store, since):
    with store._read() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM records WHERE collection = 'task' AND created_at > ? "
            "AND json_extract(data, '$.hub_ask') = 1", (since,)).fetchone()[0]


def register(bp, api, ctx):
    @bp.post(f'{api}/hub-ask')
    def hub_ask():
        if g.biz_role != 'owner':
            return jsonify({'error': 'owner_only', 'message': 'Asks come from the business owner'}), 403
        if getattr(g, 'biz_sandbox', None):
            return jsonify({'error': 'sandbox_refused', 'message': 'A sandbox cannot send asks'}), 400
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        extra = set(body) - {'text', 'view'}
        if extra:
            return jsonify({'error': 'unknown_fields', 'message': 'Only text and view are accepted',
                            'keys': sorted(extra)}), 400
        text = body.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX:
            return jsonify({'error': 'bad_text', 'message': f'text: 1..{TEXT_MAX} characters'}), 422
        view = body.get('view')
        if view is not None and (not isinstance(view, str) or not _VIEW_RE.match(view)):
            return jsonify({'error': 'bad_view', 'message': 'view: a hub section name, e.g. ads.requests'}), 422
        store = ctx.store()
        try:
            to = lane_for(store.tenant)
        except ValueError as exc:
            if str(exc) == 'no agent mesh configured':
                return jsonify({'error': 'mesh_not_configured',
                                'message': 'Asks are unavailable: OVU_MESH_DOMAIN is not set (or invalid) on this install'}), 503
            return jsonify({'error': 'tenant_unsafe', 'message': 'This business cannot send asks'}), 503
        with _ASK_LOCK:
            now = datetime.now(timezone.utc)
            if _recent(store, _iso(now - timedelta(minutes=1))) >= PER_MINUTE or \
                    _recent(store, _iso(now - timedelta(hours=1))) >= PER_HOUR:
                resp = jsonify({'error': 'rate_limited', 'message': 'Too many asks just now; try again shortly'})
                resp.headers['Retry-After'] = '60'
                return resp, 429
            text = text.strip()
            rec = store.create('task', {'title': text[:80], 'notes': text, 'status': 'asked', 'hub_ask': True,
                                        'assignee': 'agent', **({'hub_view': view} if view else {})},
                               by=ctx.by(), agent=False)
        rid = rec['id'] if isinstance(rec, dict) and 'id' in rec else None
        subject = f'hub-ask-{(view or "general")}'.replace('.', '-')[:100]
        mail = (f'ask_id: {rid}\nview: {view or "general"}\n\nThe owner asked from the hub:\n\n{text}\n\n'
                'Reply to the owner in your own voice. Record id is in the business task list (status=asked).')
        from services import host_broker as hb
        try:
            if hb.via_broker():
                hb.queue_mesh_task(store.tenant, to, subject, mail)
                ok = True
            else:
                ok = hb.queue_mesh_task_legacy(store.tenant, to, subject, mail)
        except hb.BrokerError as exc:
            logger.error('biz hub-ask: not delivered tenant=%s id=%s: %s', store.tenant, rid, exc)
            if exc.outcome_unknown:
                return jsonify({'id': rid, 'delivered': None, 'error': 'delivery_unknown',
                                'message': 'Your ask is saved; we could not confirm it reached your agent'}), 202
            ok = False
        if not ok:
            return jsonify({'id': rid, 'delivered': False, 'error': 'not_delivered',
                            'message': 'Your ask is saved but did not reach your agent yet'}), 502
        return jsonify({'id': rid, 'delivered': True, 'status': 'asked'}), 201

    return ['hub_ask']

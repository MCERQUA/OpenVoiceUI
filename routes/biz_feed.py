"""routes/biz_feed.py — the client feed on the common backend: /api/biz/v1/feed (feed app phase 2).

GET    /api/biz/v1/feed                    ?view=needs|recent|favorites|done|all&limit=&cursor=
GET    /api/biz/v1/feed/<card id>
POST   /api/biz/v1/feed/<card id>/actions  If-Match: <state_version>; {verb, idem, folders?}
       verb = favorite | unfavorite | read | archive | unarchive | folder | approve | comment ({text})
       (edit / withdraw are not owner verbs here: 501 says so). No DELETE: "archive" = done, kept.
POST   /api/biz/v1/feed/posts              agent key only: {kind, title, body?, url?, media?, topic?, reply_to?,
                                           supersedes?, claim_check?, idem, source} -> 201 {post, card_id}
POST   /api/biz/v1/feed/posts/<post id>/withdraw   agent key only, If-Match: <post version>; {reason, source}
GET    /api/biz/v1/feed/responses          ?since=<iso>&unanswered=1   what the owner said back (comments,
                                           approvals of posts): the agent's inbox from its owner
(services/biz/feed_posts.py is the contract for posts.)

These routes are added to the biz blueprint itself (routes/biz.py calls register() at import), so the
backend's one gate runs first: Clerk session or this tenant's agent key, the tenant fixed by the
container (a request naming a tenant is 400), the store opened only if its meta.tenant is this
container's. The projection and the actions are services/biz/feed.py (its docstring is the contract).

Agents may READ the feed (it is their business's); only a person acts on a card (owner_only, and
feed_state is a staff_only collection, so the generic record routes refuse an agent key too).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from flask import g, jsonify, request

from services.biz import feed as _feed
from services.biz import feed_posts as _posts

logger = logging.getLogger(__name__)


def register(bp, api, ctx):
    """Add the feed routes to the biz blueprint. ctx = routes.biz.PackContext (store, role, body)."""

    def _err(exc: _feed.FeedError):
        return jsonify(exc.to_dict()), exc.status

    def _if_match():
        raw = (request.headers.get('If-Match') or '').strip()
        if raw.startswith('W/'):
            raw = raw[2:]
        raw = raw.strip('"')
        try:
            return int(raw)
        except ValueError:
            return None

    def _admin_read(what):
        """Platform admin reads a client's feed: allowed, and recorded (who, which tenant, when) as a
        feed_admin_read activity row (collection NULL, so it never becomes a card). One per admin per 10 min.
        Fails closed: no trace, no read."""
        if not getattr(g, 'biz_admin', False):
            return None
        try:
            store = ctx.store()
            with store._read() as conn:
                recent = conn.execute(
                    "SELECT 1 FROM activity WHERE tenant = ? AND type = 'feed_admin_read' AND by = ? "
                    "AND at > ? LIMIT 1",
                    (store.tenant, ctx.by(),
                     (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec='milliseconds').replace('+00:00', 'Z'))).fetchone()
            if not recent:
                store.note_activity(collection=None, record_id=None, type_='feed_admin_read', by=ctx.by(),
                                    diff={'tenant': store.tenant, 'what': what})
            logger.info('biz feed: admin read by=%s tenant=%s what=%s', ctx.by(), store.tenant, what)
        except Exception:
            logger.exception('biz feed: admin read could not be recorded; read refused')
            return jsonify({'error': 'The admin read could not be recorded, so it was not served',
                            'code': 'audit_unavailable'}), 503
        return None

    @bp.get(f'{api}/feed')
    def feed_list():
        refused = _admin_read('list')
        if refused:
            return refused
        try:
            company = request.args.get('source') == 'company'
            result = _feed.view(ctx.store(), view_name=request.args.get('view', 'needs'),
                                limit=request.args.get('limit', 50), cursor=request.args.get('cursor'),
                                sandbox=g.biz_sandbox, company_only=company)
            return jsonify(result)
        except _feed.FeedError as exc:
            return _err(exc)

    @bp.post(f'{api}/feed/posts')
    def feed_post_create():
        if getattr(g, 'biz_admin', False):
            return jsonify({'error': 'An admin session may read a business feed, never post to it',
                            'code': 'admin_read_only'}), 403
        try:
            out = _posts.create_post(ctx.store(), request.get_json(silent=True), by=ctx.by(), agent=ctx.is_agent())
        except _feed.FeedError as exc:
            return _err(exc)
        return jsonify(out), (200 if out['replayed'] else 201)

    @bp.post(f'{api}/feed/posts/<pid>/withdraw')
    def feed_post_withdraw(pid):
        if getattr(g, 'biz_admin', False):
            return jsonify({'error': 'An admin session may read a business feed, never act on it',
                            'code': 'admin_read_only'}), 403
        try:
            return jsonify(_posts.withdraw_post(ctx.store(), pid, request.get_json(silent=True), by=ctx.by(),
                                                agent=ctx.is_agent(), if_match=_if_match()))
        except _feed.FeedError as exc:
            return _err(exc)

    @bp.get(f'{api}/feed/responses')
    def feed_responses():
        refused = _admin_read('responses')
        if refused:
            return refused
        try:
            return jsonify(_posts.responses(ctx.store(), since=request.args.get('since'),
                                            unanswered=request.args.get('unanswered') == '1'))
        except _feed.FeedError as exc:
            return _err(exc)

    @bp.get(f'{api}/feed/<cid>')
    def feed_card(cid):
        refused = _admin_read('card')
        if refused:
            return refused
        try:
            return jsonify(_feed.get_card(ctx.store(), cid, sandbox=g.biz_sandbox))
        except _feed.FeedError as exc:
            return _err(exc)

    @bp.post(f'{api}/feed/<cid>/actions')
    def feed_card_action(cid):
        if getattr(g, 'biz_admin', False):
            return jsonify({'error': 'An admin session may read a business feed, never act on it',
                            'code': 'admin_read_only'}), 403
        token = None
        if not ctx.is_agent():
            from services import auth
            token = auth.get_token_from_request()
        try:
            return jsonify(_feed.act(ctx.store(), cid, request.get_json(silent=True), if_match=_if_match(),
                                     by=ctx.by(), agent=ctx.is_agent(), token=token, sandbox=g.biz_sandbox))
        except _feed.FeedError as exc:
            return _err(exc)

    return ['feed_list', 'feed_card', 'feed_card_action', 'feed_post_create', 'feed_post_withdraw', 'feed_responses']

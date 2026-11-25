"""routes/biz_feed.py — the client feed on the common backend: /api/biz/v1/feed (feed app phase 2).

GET    /api/biz/v1/feed                    ?view=needs|recent|favorites|done|all&limit=&cursor=
GET    /api/biz/v1/feed/<card id>
POST   /api/biz/v1/feed/<card id>/actions  If-Match: <state_version>; {verb, idem, folders?}
       verb = favorite | unfavorite | read | archive | unarchive | folder | approve
       (comment / edit / withdraw answer 501 until their step ships). No DELETE: "archive" = done, kept.

These routes are added to the biz blueprint itself (routes/biz.py calls register() at import), so the
backend's one gate runs first: Clerk session or this tenant's agent key, the tenant fixed by the
container (a request naming a tenant is 400), the store opened only if its meta.tenant is this
container's. The projection and the actions are services/biz/feed.py (its docstring is the contract).

Agents may READ the feed (it is their business's); only a person acts on a card (owner_only, and
feed_state is a staff_only collection, so the generic record routes refuse an agent key too).
"""
from __future__ import annotations

from flask import g, jsonify, request

from services.biz import feed as _feed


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

    @bp.get(f'{api}/feed')
    def feed_list():
        try:
            return jsonify(_feed.view(ctx.store(), view_name=request.args.get('view', 'needs'),
                                      limit=request.args.get('limit', 50), cursor=request.args.get('cursor'),
                                      sandbox=g.biz_sandbox))
        except _feed.FeedError as exc:
            return _err(exc)

    @bp.get(f'{api}/feed/<cid>')
    def feed_card(cid):
        try:
            return jsonify(_feed.get_card(ctx.store(), cid, sandbox=g.biz_sandbox))
        except _feed.FeedError as exc:
            return _err(exc)

    @bp.post(f'{api}/feed/<cid>/actions')
    def feed_card_action(cid):
        token = None
        if not ctx.is_agent():
            from services import auth
            token = auth.get_token_from_request()
        try:
            return jsonify(_feed.act(ctx.store(), cid, request.get_json(silent=True), if_match=_if_match(),
                                     by=ctx.by(), agent=ctx.is_agent(), token=token, sandbox=g.biz_sandbox))
        except _feed.FeedError as exc:
            return _err(exc)

    return ['feed_list', 'feed_card', 'feed_card_action']

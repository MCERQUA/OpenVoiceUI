"""Private management under the business gate, three exact visitor paths."""
import secrets
from functools import wraps

from flask import g, jsonify, make_response, render_template, request

from routes.biz_quoting import _is_owner_login
from services.biz import quote_approval as links
from services.biz.schema import SchemaError


def register(bp, api):
    from routes.biz import _site_refusal

    def guarded(fn):
        @wraps(fn)
        def checked(**kwargs):
            private = request.path.startswith(api + '/')
            if request.args or 'X-Tenant' in request.headers or 'X-Jambot-Tenant' in request.headers:
                return jsonify(message='No selectors are allowed.'), 400
            if _site_refusal(request.host_url.rstrip('/').lower()):
                return jsonify(message='Please use the original link.'), 403
            if private and (g.biz_sandbox or getattr(g, 'biz_admin', False) or not (
                    g.biz_role == 'agent' or (g.biz_role == 'owner' and g.biz_session == 'clerk' and _is_owner_login()))):
                return jsonify(message='Only the owner or business agent can manage quote links.'), 403
            body = None
            if request.method == 'POST':
                if request.content_length is None or request.content_length > 4096:
                    return jsonify(message='A small JSON request is required.'), 413
                body = request.get_json(silent=True)
                if not isinstance(body, dict):
                    return jsonify(message='Send a JSON object.'), 400
            try:
                return fn(g.biz_store, body, **kwargs)
            except links.Refused as exc:
                return jsonify(message=str(exc)), exc.status
            except SchemaError as exc:
                return jsonify(message='Quote unavailable. Please contact the business.'), exc.status
        return checked

    base = api + '/quoting'

    @bp.post(base + '/estimates/<rid>/approval-links')
    @guarded
    def create_approval(store, body, rid):
        if set(body) - {'expires_in'}:
            return jsonify(message='Only expires_in is supported.'), 400
        return jsonify(links.issue(store, rid, g.biz_by, body.get('expires_in', 604800))), 201

    @bp.get(base + '/approval-links/<lid>')
    @guarded
    def approval_receipt(store, body, lid):
        return jsonify(links.manage(store, lid))

    @bp.post(base + '/approval-links/<lid>/revoke')
    @guarded
    def revoke_approval(store, body, lid):
        if body:
            return jsonify(message='Send an empty JSON object.'), 400
        return jsonify(links.manage(store, lid, revoke=True))

    @bp.get('/quote-approval')
    def approval_page():
        nonce = secrets.token_urlsafe(24)
        resp = make_response(render_template('quote_approval.html', nonce=nonce))
        resp.headers['Content-Security-Policy'] = (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        resp.headers['Referrer-Policy'] = 'no-referrer'
        resp.headers['X-Frame-Options'] = 'DENY'
        resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
        return resp

    @bp.get('/api/quote-approval/v1/quote')
    @guarded
    def visitor_quote(store, body):
        return jsonify(links.visit(store, request.headers.get('X-Quote-Token', '')))

    @bp.post('/api/quote-approval/v1/decision')
    @guarded
    def submit_approval(store, body):
        return jsonify(links.visit(store, request.headers.get('X-Quote-Token', ''), body))

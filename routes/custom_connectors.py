"""routes/custom_connectors.py: "Create a connector", the two sides of it.

Agent side (same gate as the connector proxy: internal network, X-Agent-Key, no tenant parameter):
  GET  /mcp/connectors/drafts   state of each created connector, the test verdict, and the how-to
  POST /mcp/connectors/drafts   save a draft. Cannot confirm, switch on, or carry a key.

Owner side (signed-in owner session; a request with X-Agent-Key is refused):
  POST /api/vault/connectors/custom/<id>/confirm     {digest, key[, username, share]}: test, save, connect
  POST /api/vault/connectors/custom/<id>/share       {share}: may how this app connects be offered to others
  POST /api/vault/connectors/custom/<id>/test        run the test again with the saved key
  POST /api/vault/connectors/custom/<id>/remove      hide it (kept, can be undone)
  POST /api/vault/connectors/custom/<id>/restore     undo that

On/off and "may change things" use the existing /api/vault/connectors/<id>/enabled and /policy.
With OWNER_KEY_ORIGIN set, confirm and {share: true} are refused here: keys are typed, and more is allowed,
on their own page (routes/key_page.py).
"""
from __future__ import annotations

import logging

from urllib.parse import urlparse

from flask import Blueprint, current_app, g, jsonify, request

from routes.mcp_connectors import _gate, _has_tenant_param, _no_store
from services import custom_connectors as _custom
from services import mcp_connectors_proxy as _proxy
from services.vault_crypto import VaultCryptoError

logger = logging.getLogger(__name__)

custom_agent_bp = Blueprint('custom_connectors_agent', __name__)
custom_owner_bp = Blueprint('custom_connectors_owner', __name__, url_prefix='/api/vault/connectors/custom')
custom_agent_bp.before_request(_gate)
custom_owner_bp.before_request(_proxy.refuse_other_spellings)
custom_agent_bp.after_request(_no_store)
custom_owner_bp.after_request(_no_store)

_MAX_REQUEST_BYTES = 64 * 1024


def _refuse(status: int, code: str, message: str):
    return jsonify({'ok': False, 'code': code, 'error': message}), status


def _not_writable(exc: OSError):
    logger.error('custom_connectors: vault folder not writable (%s)', exc.__class__.__name__)
    return _refuse(503, 'not_writable', 'This server cannot save connectors at the moment, so nothing was changed.')


def _too_large():
    if (request.content_length or 0) > _MAX_REQUEST_BYTES:
        return _refuse(413, 'too_large', 'That is too much text for one connector.')
    return None


def _http_override():
    override = current_app.config.get('MCP_CONNECTORS_HTTP_CLIENT')
    return override if callable(override) else None


# ---------------------------------------------------------------------------
# Agent side
# ---------------------------------------------------------------------------

custom_agent_bp.before_request(_too_large)


def _not_on_this_account():
    """A draft the owner could never finish is not started."""
    from routes.key_page import keys_can_be_entered
    if keys_can_be_entered(g.mcp_connector_tenant):
        return None
    return _refuse(503, 'not_available', 'Connectors cannot be created on this account yet. Nothing was saved. Do not '
                                         'offer it, and do not ask for a key.')


@custom_agent_bp.route('/mcp/connectors/drafts', methods=['GET'])
def drafts_get():
    view = _custom.agent_view(g.mcp_connector_tenant, request.host_url.rstrip('/'))
    refused = _not_on_this_account()
    if refused and not view['connectors']:
        return refused
    if refused:              # there are some: their state can be read, a new one cannot be made
        view.pop('guide')
        view['note'] = refused[0].get_json()['error']
    return jsonify(view)


@custom_agent_bp.route('/mcp/connectors/drafts', methods=['POST'])
def drafts_post():
    refused = _not_on_this_account()
    if refused:
        return refused
    try:
        saved = _custom.save_draft(g.mcp_connector_tenant, request.get_json(silent=True))
    except _custom.DraftError as exc:
        return _refuse(400, 'draft_refused', str(exc))
    except _custom.ConnectorActionError as exc:
        return _refuse(exc.status, exc.code, exc.message)
    except _custom.StoreCorruptError:
        return _refuse(503, 'store_corrupt', 'The saved connectors could not be read, so nothing was changed.')
    except OSError as exc:
        return _not_writable(exc)
    return jsonify({'ok': True, **saved, 'show_card': f'[CONNECTOR:{saved["id"]}]',
                    'next': 'Tell the owner in words that the card is ready and which host receives the key, and put '
                            'the show_card tag in that reply. The owner confirms; you cannot.'})


# ---------------------------------------------------------------------------
# Owner side
# ---------------------------------------------------------------------------

def session_token_missing():
    """A cookie alone is not enough: the app sends its session token in the Authorization header, a forged
    form or link cannot."""
    import services.auth as _auth
    if current_app.config.get('CLERK_AUTH_ENABLED', _auth._CLERK_CONFIGURED):
        if not getattr(g, 'clerk_user_id', None) or not request.headers.get('Authorization', '').startswith('Bearer '):
            return _refuse(403, 'owner_only', 'Please sign in again, then try once more.')
    return None


@custom_owner_bp.before_request
def owner_only():
    """app.py already keeps /api/vault/ to the signed-in owner. Checked again here because these
    routes take a key: the agent key is never accepted, nor a cookie alone, nor another site. Also used by
    routes/vault.py for on/off and permissions of a connector the owner created."""
    if request.headers.get('X-Agent-Key') is not None:
        return _refuse(403, 'owner_only', 'Only the signed-in owner can do this, not the agent.')
    refused = session_token_missing()
    if refused:
        return refused
    # Plain http and older browsers send no Sec-Fetch-Site; every browser names the origin of a POST.
    site = request.headers.get('Sec-Fetch-Site')
    if site != 'same-origin' and (site is not None or urlparse(request.headers.get('Origin', '')).netloc != request.host):
        return _refuse(403, 'owner_only', 'This can only be done from the app itself.')
    if _has_tenant_param():
        return _refuse(403, 'tenant_param_refused', 'A tenant parameter is never accepted.')
    return _too_large()


def _tenant() -> str:
    from services.vault import resolve_vault_tenant
    return resolve_vault_tenant(allow_default=True) or 'default'


def _run(fn, *args):
    try:
        result = fn(_tenant(), *args)
    except _custom.ConnectorActionError as exc:
        return _refuse(exc.status, exc.code, exc.message)
    except _custom.StoreCorruptError:
        return _refuse(503, 'store_corrupt', 'The saved connectors could not be read, so nothing was changed.')
    except _proxy.PolicyCorruptError:
        return _refuse(503, 'policy_corrupt', 'The saved permissions could not be read, so nothing was changed.')
    except VaultCryptoError as exc:
        logger.error('custom_connectors: key not saved (%s)', exc.__class__.__name__)
        return _refuse(503, 'vault_not_encrypted', 'The key could not be stored encrypted, so it was not saved.')
    except OSError as exc:
        return _not_writable(exc)
    return jsonify(result), (422 if result.get('saved') is False else 200)


@custom_owner_bp.route('/<cid>/confirm', methods=['POST'])
def confirm(cid):
    from routes.key_page import needs_key_page
    if needs_key_page():
        return _refuse(403, 'key_page_only', 'Keys are entered on their own page. Open it from the connector.')
    body = request.get_json(silent=True)
    return _run(_custom.confirm, cid, body if isinstance(body, dict) else {}, _http_override())


@custom_owner_bp.route('/<cid>/test', methods=['POST'])
def test_again(cid):
    return _run(_custom.retest, cid, _http_override())


@custom_owner_bp.route('/<cid>/share', methods=['POST'])
def share(cid):
    from routes.key_page import needs_key_page
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    # As with "may change things": saying no is fine from here, saying yes takes the owner's own page.
    if body.get('share') is True and needs_key_page():
        return _refuse(403, 'key_page_only', 'This is allowed on the page where the key is entered. Open it from the connector.')
    return _run(_custom.set_share, cid, body)


@custom_owner_bp.route('/<cid>/remove', methods=['POST'])
def remove(cid):
    return _run(_custom.remove, cid)


@custom_owner_bp.route('/<cid>/restore', methods=['POST'])
def restore(cid):
    return _run(_custom.restore, cid)

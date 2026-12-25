"""routes/app_directory.py: "Search apps" in the connectors menu. Owner only, like the rest of /api/vault/.

  GET  /api/vault/apps                  the list, and which apps this account asked to be told about
  POST /api/vault/apps/<id>/start       a `ready` app: its filled-in draft (no key). Returns the connector id
  POST /api/vault/apps/<id>/wish        "Tell me when it is ready"
"""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify

from routes.custom_connectors import _not_writable, _refuse, _tenant, owner_only
from routes.mcp_connectors import _no_store
from services import app_directory as _directory
from services import custom_connectors as _custom
from services import mcp_connectors_proxy as _proxy

logger = logging.getLogger(__name__)

app_directory_bp = Blueprint('app_directory', __name__, url_prefix='/api/vault/apps')
app_directory_bp.before_request(_proxy.refuse_other_spellings)
app_directory_bp.after_request(_no_store)


@app_directory_bp.route('', methods=['GET'])
def directory():
    try:
        wished = [w['app'] for w in _directory.wishes(_tenant()) if w['kind'] == 'wish']
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.error('app_directory: wish file not readable (%s)', exc.__class__.__name__)
        wished = []
    return jsonify({**_directory.load(), 'wished': wished})


@app_directory_bp.route('/<app_id>/start', methods=['POST'])
def start(app_id):
    refused = owner_only()
    if refused:
        return refused
    app = _directory.get(app_id)
    if not app or app['state'] != 'ready':
        return _refuse(404, 'not_ready', 'This app cannot be set up from the list.')
    from routes.key_page import keys_can_be_entered
    tenant = _tenant()
    if not keys_can_be_entered(tenant):
        return _refuse(503, 'not_available', 'Connectors cannot be created on this account yet. Nothing was saved.')
    body, listed = _directory.draft(app)
    try:
        saved = _custom.save_draft(tenant, body, listed=listed)
    except _custom.DraftError:
        return _refuse(409, 'draft_refused', 'This could not be set up. If several connectors are waiting for '
                                             'their key, finish or remove one first.')
    except _custom.StoreCorruptError:
        return _refuse(503, 'store_corrupt', 'The saved connectors could not be read, so nothing was changed.')
    except OSError as exc:
        return _not_writable(exc)
    return jsonify({'ok': True, 'id': saved['id']})


@app_directory_bp.route('/<app_id>/wish', methods=['POST'])
def wish(app_id):
    refused = owner_only()
    if refused:
        return refused
    app = _directory.get(app_id)
    if not app or app['state'] != 'signin':
        return _refuse(404, 'unknown_app', 'There is nothing to wait for with this app.')
    try:
        _directory.add_wish(_tenant(), app_id)
    except (ValueError, KeyError, TypeError):
        return _refuse(503, 'store_corrupt', 'The saved list could not be read, so nothing was changed.')
    except OSError as exc:
        return _not_writable(exc)
    return jsonify({'ok': True, 'app': app_id})

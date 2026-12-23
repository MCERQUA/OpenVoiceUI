"""routes/hub_connectors.py — per-tenant Hub Connector Card endpoints (host 083 / 086).

Serves the server-side contract consumed by JamDash's two-state Connector Card
(``connector-card.js`` / ``scripts/test-connect-contract.mjs``):

  GET  /connect/v1/connectors
  GET  /connect/v1/connectors/<connector_id>
  POST /connect/v1/connectors/<connector_id>/invite-sent

Security & honesty guarantees:
  * ZERO tenant parameter accepted: any ``tenant`` key in query string, headers
    (``X-Tenant`` / ``X-Jambot-Tenant``), JSON body, or form body is refused
    with HTTP 403 — even when it matches the server's own tenant.
  * Tenant identity comes ONLY from server-side ``JAMBOT_TENANT`` (or a
    server-side resolver configured in app.config for multi-tenant harnesses).
  * Fail-closed PER CONNECTOR: missing, empty, unreadable, or malformed Postiz
    owner map refuses the ``social`` connector (``status: 'refused'`` + error
    in the list response; HTTP 403 on ``GET /connect/v1/connectors/social``)
    WITHOUT taking down ``google_business``, ``google_ads``, or ``ga4_gsc``.
  * ``invite_address`` comes strictly from ``HUB_CONNECTOR_INVITE_EMAIL`` env;
    unset -> ``null`` (card shows not-configured); zero hardcoded addresses.
  * Honest ``not_connected``: never invents fake LIVE numbers when unconnected.
  * ``invite-sent`` delivers a structured task ONLY to this tenant's own agent
    lane (``<tenant>-sms@<OVU_MESH_DOMAIN>``) via ``services/host_broker.py``.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from flask import Blueprint, current_app, g, jsonify, request

from services import host_broker as _hb
from services.postiz_proxy import PostizProxy, Refused, Upstream, load_owner_map

logger = logging.getLogger(__name__)

hub_connectors_bp = Blueprint('hub_connectors', __name__)

CONNECTOR_IDS = (
    'google_business',
    'google_ads',
    'ga4_gsc',
    'social',
    'meta_ads',
    'payments_processor',
    'accounting',
    'booking_calendar',
)
GOOGLE_INVITE_CONNECTORS = frozenset({'google_business', 'google_ads', 'ga4_gsc'})
GENERIC_CONNECTOR_META: dict[str, dict[str, str]] = {
    'meta_ads': {'label': 'Meta Ads (Facebook & Instagram)', 'url_env': 'HUB_META_ADS_CONNECT_URL'},
    'payments_processor': {'label': 'Payment processor', 'url_env': 'HUB_PAYMENTS_PROCESSOR_CONNECT_URL'},
    'accounting': {'label': 'Accounting', 'url_env': 'HUB_ACCOUNTING_CONNECT_URL'},
    'booking_calendar': {'label': 'Booking calendar', 'url_env': 'HUB_BOOKING_CALENDAR_CONNECT_URL'},
}
CONNECTOR_LABELS: dict[str, str] = {
    'google_business': 'Google Business Profile',
    'google_ads': 'Google Ads',
    'ga4_gsc': 'Website traffic and Google Search',
    'social': 'Social accounts',
    **{cid: meta['label'] for cid, meta in GENERIC_CONNECTOR_META.items()},
}
_TENANT_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
_CONNECTOR_RE = re.compile(r'^[a-z0-9_]{1,32}$')
_PLATFORM_PORT = 6350
_PLATFORM_TIMEOUT_S = 3.0


def _fail(status: int, code: str, message: str, **extra: Any):
    payload = {'error': message, 'code': code}
    payload.update(extra)
    return jsonify(payload), status


@hub_connectors_bp.after_request
def _no_store(resp):
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['CDN-Cache-Control'] = 'no-store'
    return resp


def _auth_enabled() -> bool:
    return bool(current_app.config.get('CLERK_AUTH_ENABLED')) or \
        os.getenv('CANVAS_REQUIRE_AUTH', '').strip().lower() == 'true'


def _has_tenant_param() -> bool:
    """True if the caller tried to pass a tenant anywhere in the request."""
    if any(k.lower() == 'tenant' for k in request.args.keys()):
        return True
    if request.headers.get('X-Tenant') is not None or request.headers.get('X-Jambot-Tenant') is not None:
        return True
    if any(k.lower() == 'tenant' for k in request.form.keys()):
        return True
    if request.is_json or request.data:
        body = request.get_json(silent=True)
        if isinstance(body, dict) and any(str(k).lower() == 'tenant' for k in body.keys()):
            return True
    return False


def _authenticate_caller():
    """Return (role, principal, error_response).

    role: 'owner' | 'agent' | 'local' | None
    """
    if not _auth_enabled():
        return 'local', 'local:owner', None

    presented = request.headers.get('X-Agent-Key')
    if presented is not None:
        own = (os.getenv('AGENT_API_KEY') or '').strip()
        if own and hmac.compare_digest(presented.encode(), own.encode()):
            return 'agent', 'agent', None
        return None, None, _fail(403, 'agent_key_invalid', 'This agent key is not valid for this business')

    uid = getattr(g, 'clerk_user_id', None)
    if not uid:
        try:
            from services import auth as _auth
            token = _auth.get_token_from_request()
            uid = _auth.verify_clerk_token(token) if token else None
            if not uid and token and _auth.token_failure_reason(token) == _auth.TOKEN_NOT_ALLOWED:
                return None, None, _fail(
                    403,
                    'not_this_business',
                    'This session belongs to someone who is not a user of this business',
                )
        except Exception as exc:  # noqa: BLE001 -- fail closed
            logger.warning('hub_connectors: auth failed closed: %s', exc)
            uid = None

    if not uid:
        return None, None, _fail(401, 'auth_required', 'Unauthorized')
    return 'owner', f'clerk:{uid}', None


def _resolve_tenant() -> str | None:
    """Resolve bound tenant strictly from server-side identity, never request params."""
    resolver = current_app.config.get('HUB_CONNECTOR_TENANT_RESOLVER')
    if callable(resolver):
        raw = resolver()
    else:
        raw = os.getenv('JAMBOT_TENANT') or ''
    t = str(raw or '').strip()
    return t if _TENANT_RE.fullmatch(t) else None


@hub_connectors_bp.before_request
def _gate():
    role, principal, err = _authenticate_caller()
    if err is not None:
        return err

    if _has_tenant_param():
        return _fail(
            403,
            'tenant_param_refused',
            'Tenant is derived server-side only; a tenant parameter is never accepted',
        )

    tenant = _resolve_tenant()
    if not tenant:
        return _fail(403, 'tenant_unbound', 'Server tenant identity is not configured')

    g.hub_connector_role = role
    g.hub_connector_principal = principal
    g.hub_connector_tenant = tenant
    return None


def _invite_address() -> str | None:
    """Read invite email strictly from env; unset -> None (never a literal default)."""
    val = (os.getenv('HUB_CONNECTOR_INVITE_EMAIL') or '').strip()
    return val or None


def _safe_https_url(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    val = raw.strip()
    try:
        parsed = urlparse(val)
    except ValueError:
        return None
    if parsed.scheme != 'https' or not parsed.netloc:
        return None
    return val


def _platform_base() -> str | None:
    raw = (os.getenv('BIZ_PLATFORM_API_URL') or '').strip()
    if raw.lower() in ('off', 'none', '0'):
        return None
    if raw:
        return raw.rstrip('/')
    gw = _hb.default_gateway()
    return f'http://{gw}:{_PLATFORM_PORT}' if gw else None


def _platform_get(base: str, path: str, tenant: str) -> tuple[int, Any]:
    req = urllib.request.Request(
        base + path,
        headers={
            'X-Tenant': tenant,
            'User-Agent': 'jambot-hub-connectors/1',
            'Accept': 'application/json',
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=_PLATFORM_TIMEOUT_S) as resp:  # noqa: S310
            body = resp.read(2 * 1024 * 1024)
            return resp.status, json.loads(body or b'null')
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, OSError, ValueError):
        return 0, None


def _not_connected_google(cid: str, invite_email: str | None) -> dict[str, Any]:
    return {
        'id': cid,
        'connected': False,
        'status': 'not_connected',
        'invite_address': invite_email,
    }


def _state_google_ads(tenant: str, invite_email: str | None) -> dict[str, Any]:
    base = _platform_base()
    if not base:
        return _not_connected_google('google_ads', invite_email)

    status, meta = _platform_get(base, '/api/ads/v1/meta', tenant)
    if status == 404:
        return _not_connected_google('google_ads', invite_email)
    if status != 200 or not isinstance(meta, dict) or not isinstance(meta.get('tables'), list):
        return {
            'id': 'google_ads',
            'connected': False,
            'status': 'unknown',
            'error': 'ads store unreachable',
            'invite_address': invite_email,
        }
    if meta.get('tenant') != tenant:
        return {
            'id': 'google_ads',
            'connected': False,
            'status': 'refused',
            'error': 'ads store tenant mismatch',
            'invite_address': invite_email,
        }

    tables = {t.get('table'): t for t in meta['tables'] if isinstance(t, dict)}
    rows_now = sum(
        int(t.get('rows_current') or 0)
        for t in tables.values()
        if isinstance(t.get('rows_current'), int)
    )
    run = meta.get('last_run') if isinstance(meta.get('last_run'), dict) else None
    if not rows_now and not run:
        return _not_connected_google('google_ads', invite_email)

    stats: list[dict[str, Any]] = []
    camp = tables.get('campaigns') or {}
    as_of = (run or {}).get('window_to') or camp.get('newest_as_of')
    if isinstance(camp.get('rows_current'), int):
        item: dict[str, Any] = {'label': 'Campaigns', 'value': camp['rows_current']}
        if as_of:
            item['as_of'] = as_of
        stats.append(item)

    entry: dict[str, Any] = {
        'id': 'google_ads',
        'connected': True,
        'status': 'connected',
        'invite_address': invite_email,
    }
    if stats:
        entry['stats'] = stats
    if run and run.get('status') == 'ok' and run.get('finished_at'):
        entry['checked_at'] = run['finished_at']     # when the collector last read Google
    elif run and run.get('status') != 'running':
        entry['check_failed'] = True
    account = meta.get('account') or meta.get('customer_name')
    if isinstance(account, str) and account.strip():
        entry['account'] = account.strip()
    return entry


def _state_google_business(tenant: str, invite_email: str | None) -> dict[str, Any]:
    base = _platform_base()
    if not base:
        return _not_connected_google('google_business', invite_email)

    status, data = _platform_get(base, '/api/seo/accumulated/local', tenant)
    if status == 404:
        return _not_connected_google('google_business', invite_email)
    if status != 200 or not isinstance(data, dict):
        return {
            'id': 'google_business',
            'connected': False,
            'status': 'unknown',
            'error': 'local profile store unreachable',
            'invite_address': invite_email,
        }
    if data.get('tenant') and data.get('tenant') != tenant:
        return {
            'id': 'google_business',
            'connected': False,
            'status': 'refused',
            'error': 'local profile tenant mismatch',
            'invite_address': invite_email,
        }

    listing = data.get('listing') if isinstance(data.get('listing'), dict) else {}
    reviews = data.get('reviews') if isinstance(data.get('reviews'), list) else []
    review_count = data.get('reviewCount')
    if not isinstance(review_count, int):
        review_count = len(reviews) if reviews else None
    avg_rating = data.get('averageRating')
    name = listing.get('name') or listing.get('businessName') or data.get('businessName')
    has_signal = bool(name or listing.get('placeId') or (review_count and review_count > 0))
    if not has_signal:
        return _not_connected_google('google_business', invite_email)

    stats: list[dict[str, Any]] = []
    if isinstance(review_count, int) and review_count > 0:
        stats.append({'label': 'Reviews', 'value': review_count})
    if isinstance(avg_rating, (int, float)) and not isinstance(avg_rating, bool) and avg_rating > 0:
        stats.append({'label': 'Rating', 'value': round(float(avg_rating), 1)})

    entry: dict[str, Any] = {
        'id': 'google_business',
        'connected': True,
        'status': 'connected',
        'invite_address': invite_email,
    }
    if isinstance(name, str) and name.strip():
        entry['account'] = name.strip()
    if stats:
        entry['stats'] = stats
    return entry


def _state_ga4_gsc(tenant: str, invite_email: str | None) -> dict[str, Any]:
    base = _platform_base()
    if not base:
        return _not_connected_google('ga4_gsc', invite_email)

    status, data = _platform_get(base, '/api/analytics/v1/status', tenant)
    if status in (404, 501):
        return _not_connected_google('ga4_gsc', invite_email)
    if status != 200 or not isinstance(data, dict):
        return {
            'id': 'ga4_gsc',
            'connected': False,
            'status': 'unknown',
            'error': 'analytics store unreachable',
            'invite_address': invite_email,
        }
    if data.get('tenant') and data.get('tenant') != tenant:
        return {
            'id': 'ga4_gsc',
            'connected': False,
            'status': 'refused',
            'error': 'analytics store tenant mismatch',
            'invite_address': invite_email,
        }
    if data.get('connected') is not True:
        return _not_connected_google('ga4_gsc', invite_email)

    entry: dict[str, Any] = {
        'id': 'ga4_gsc',
        'connected': True,
        'status': 'connected',
        'invite_address': invite_email,
    }
    # Only a live read carries a check time; the account map is a list someone wrote.
    if data.get('source') == 'google-ops-broker' and data.get('as_of'):
        entry['checked_at'] = data['as_of']
    account = data.get('account') or data.get('property')
    if isinstance(account, str) and account.strip():
        entry['account'] = account.strip()
    stats = data.get('stats')
    if isinstance(stats, list) and stats:
        clean = [
            s for s in stats
            if isinstance(s, dict) and isinstance(s.get('label'), str)
            and s.get('value') is not None and str(s.get('value')) != ''
        ]
        if clean:
            entry['stats'] = clean
    return entry


def _state_social(tenant: str) -> dict[str, Any]:
    """Postiz/social connector state: STRICTLY fail-closed on missing/malformed/stale owner map.

    Inside a tenant container (where POSTIZ_OWNER_MAP and platform keys never live),
    reads the tenant's own Anchored ``db/feed-inbound/social-channels.json`` slice via
    the read-only ``social_channels_slice`` helper.
    """
    from routes.biz import social_channels_checked_at, social_channels_slice, social_connect_url

    map_path = current_app.config.get('POSTIZ_OWNER_MAP') or os.getenv('POSTIZ_OWNER_MAP') or None
    # 2026-12-19: this business's own minted Postiz connect link (platform OAuth URL, its own workspace) wins over
    # the static env URL; both pass the same https check.
    connect_url = (_safe_https_url(social_connect_url(tenant))
                   or _safe_https_url(os.getenv('HUB_SOCIAL_CONNECT_URL')))
    try:
        owner_map = load_owner_map(map_path)
    except Refused as exc:
        if map_path is None:
            slice_status, slice_channels, slice_err = social_channels_slice(tenant)
            if slice_status == 'ok':
                if not slice_channels:
                    entry: dict[str, Any] = {
                        'id': 'social',
                        'connected': False,
                        'status': 'not_connected',
                    }
                    if connect_url:
                        entry['connect_url'] = connect_url
                    return entry
                names = [str(c.get('name') or 'Social account') for c in slice_channels]
                entry = {
                    'id': 'social',
                    'connected': True,
                    'status': 'connected',
                    'account': ', '.join(names[:3]) + (f' (+{len(names) - 3})' if len(names) > 3 else ''),
                    'stats': [{'label': 'Connected channels', 'value': len(slice_channels)}],
                }
                checked_at = social_channels_checked_at(tenant)
                if checked_at:
                    entry['checked_at'] = checked_at
                if connect_url:
                    entry['connect_url'] = connect_url   # add another page
                return entry
            if slice_status == 'missing':
                entry = {
                    'id': 'social',
                    'connected': False,
                    'status': 'not_connected',
                }
                if connect_url:
                    entry['connect_url'] = connect_url
                return entry
            if slice_status == 'refused':
                return {
                    'id': 'social',
                    'connected': False,
                    'status': 'refused',
                    'code': 'postiz_owner_map_refused',
                    'error': slice_err or str(exc),
                }
        return {
            'id': 'social',
            'connected': False,
            'status': 'refused',
            'code': 'postiz_owner_map_refused',
            'error': str(exc),
        }

    chans = owner_map.get(tenant)
    if not chans:
        entry: dict[str, Any] = {
            'id': 'social',
            'connected': False,
            'status': 'not_connected',
        }
        if connect_url:
            entry['connect_url'] = connect_url
        return entry

    postiz_url = (os.getenv('POSTIZ_API_URL') or '').strip()
    postiz_key = (os.getenv('POSTIZ_API_KEY') or '').strip()
    if postiz_url and postiz_key:
        proxy = PostizProxy(postiz_url, postiz_key, owner_map_path=map_path)
        try:
            live_channels = proxy.list_channels(tenant)
        except Refused as exc:
            return {
                'id': 'social',
                'connected': False,
                'status': 'refused',
                'code': 'postiz_owner_map_refused',
                'error': str(exc),
            }
        except Upstream as exc:
            return {
                'id': 'social',
                'connected': False,
                'status': 'unknown',
                'error': str(exc),
            }
        if not live_channels:
            entry = {'id': 'social', 'connected': False, 'status': 'not_connected'}
            if connect_url:
                entry['connect_url'] = connect_url
            return entry
        names = [str(c.get('name') or c.get('id')) for c in live_channels if isinstance(c, dict)]
        return {
            'id': 'social',
            'connected': True,
            'status': 'connected',
            'account': ', '.join(names[:3]) + (f' (+{len(names) - 3})' if len(names) > 3 else ''),
            'stats': [{'label': 'Connected channels', 'value': len(live_channels)}],
            'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        }

    # Tenant container has no Postiz API key (Hard Stop); owner map alone proves mapped channels.
    return {
        'id': 'social',
        'connected': True,
        'status': 'connected',
        'account': f'{len(chans)} Postiz channel{"s" if len(chans) != 1 else ""}',
        'stats': [{'label': 'Connected channels', 'value': len(chans)}],
    }


def _state_generic(cid: str, tenant: str) -> dict[str, Any]:
    """Honest server-measured state for owner-Connect integrations without a live provider store yet.

    Returns not_connected (+ safe https connect_url only if configured via env). Never invents
    connected numbers, never includes invite_address, never leaks platform keys.
    """
    _ = tenant  # reserved for future per-tenant provider store lookups
    meta = GENERIC_CONNECTOR_META[cid]
    connect_url = _safe_https_url(os.getenv(meta['url_env']))
    entry: dict[str, Any] = {
        'id': cid,
        'connected': False,
        'status': 'not_connected',
    }
    if connect_url:
        entry['connect_url'] = connect_url
    return entry


def _connector_state(cid: str, tenant: str, invite_email: str | None) -> dict[str, Any]:
    providers = current_app.config.get('HUB_CONNECTOR_PROVIDERS')
    if isinstance(providers, dict) and callable(providers.get(cid)):
        res = providers[cid](tenant)
        out = dict(res)
        out['id'] = cid
        if cid in GOOGLE_INVITE_CONNECTORS and 'invite_address' not in out:
            out['invite_address'] = invite_email
        return out
    if cid == 'google_business':
        return _state_google_business(tenant, invite_email)
    if cid == 'google_ads':
        return _state_google_ads(tenant, invite_email)
    if cid == 'ga4_gsc':
        return _state_ga4_gsc(tenant, invite_email)
    if cid == 'social':
        return _state_social(tenant)
    if cid in GENERIC_CONNECTOR_META:
        return _state_generic(cid, tenant)
    raise ValueError(f'unknown connector: {cid}')


@hub_connectors_bp.get('/connect/v1/connectors')
@hub_connectors_bp.get('/api/connect/v1/connectors')
def list_connectors():
    tenant = g.hub_connector_tenant
    invite_email = _invite_address()
    connectors = [_connector_state(cid, tenant, invite_email) for cid in CONNECTOR_IDS]
    return jsonify({
        'connectors': connectors,
        'invite_address': invite_email,
    }), 200


@hub_connectors_bp.get('/connect/v1/connectors/<connector_id>')
@hub_connectors_bp.get('/api/connect/v1/connectors/<connector_id>')
def get_connector(connector_id: str):
    if not _CONNECTOR_RE.fullmatch(connector_id or '') or connector_id not in CONNECTOR_IDS:
        return _fail(404, 'unknown_connector', 'Unknown connector id')
    tenant = g.hub_connector_tenant
    invite_email = _invite_address()
    state = _connector_state(connector_id, tenant, invite_email)
    if state.get('status') == 'refused':
        return jsonify(state), 403
    return jsonify(state), 200


def _build_connector_mail(
    *,
    connector_id: str,
    prefix: str,
    subject_slug: str,
    body_note: str,
) -> tuple[str, str, str, str, str]:
    tenant = g.hub_connector_tenant
    lane = _hb.lane_uri(f'{tenant}-sms')
    event_id = f'{prefix}-{tenant}-{connector_id}-{secrets.token_hex(6)}'
    subject = _hb.safe_subject(subject_slug, prefix='')
    ts = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    mail = (
        f'event_id: {event_id}\n'
        f'connector_id: {connector_id}\n'
        f'reported_at: {ts}\n\n'
        f'{body_note}'
    )
    return tenant, lane, event_id, subject, mail


@hub_connectors_bp.post('/connect/v1/connectors/<connector_id>/invite-sent')
@hub_connectors_bp.post('/api/connect/v1/connectors/<connector_id>/invite-sent')
def invite_sent(connector_id: str):
    if g.hub_connector_role not in ('owner', 'local'):
        return _fail(403, 'owner_only', 'Only the business owner can report an invite sent')
    if not _CONNECTOR_RE.fullmatch(connector_id or '') or connector_id not in CONNECTOR_IDS:
        return _fail(400, 'invalid_connector', 'Unknown connector id')

    tenant, lane, event_id, subject, mail = _build_connector_mail(
        connector_id=connector_id,
        prefix='inv',
        subject_slug=f'connector-invite-{connector_id}',
        body_note=(
            f'The business owner clicked "I sent the invite" for connector "{connector_id}" in JamBot Hub.\n'
            'Please verify access and confirm in the Hub.'
        ),
    )

    if not lane:
        return _fail(503, 'mesh_not_configured',
                     'Agent mesh is not configured on this install (OVU_MESH_DOMAIN); nothing was sent')

    dispatcher = current_app.config.get('HUB_CONNECTOR_DISPATCHER')
    if callable(dispatcher):
        dispatcher(
            tenant=tenant,
            lane=lane,
            connector_id=connector_id,
            event_id=event_id,
            subject=subject,
            body=mail,
        )
        return jsonify({'ok': True, 'event_id': event_id, 'connector_id': connector_id}), 200

    try:
        if _hb.via_broker():
            _hb.queue_mesh_task(tenant, lane, subject, mail)
            delivered = True
        else:
            delivered = _hb.queue_mesh_task_legacy(tenant, lane, subject, mail)
    except _hb.BrokerError as exc:
        logger.error('hub_connectors invite-sent: tenant=%s id=%s err=%s', tenant, event_id, exc)
        if exc.outcome_unknown:
            return jsonify({
                'ok': False,
                'delivered': None,
                'event_id': event_id,
                'error': 'delivery_unknown',
            }), 202
        delivered = False

    if not delivered:
        return jsonify({
            'ok': False,
            'delivered': False,
            'event_id': event_id,
            'error': 'not_delivered',
        }), 502

    return jsonify({'ok': True, 'event_id': event_id, 'connector_id': connector_id}), 200


@hub_connectors_bp.post('/connect/v1/connectors/<connector_id>/request')
@hub_connectors_bp.post('/api/connect/v1/connectors/<connector_id>/request')
def request_connect(connector_id: str):
    """Generic owner Connect request: hands a structured setup task to THIS business's own agent."""
    if g.hub_connector_role not in ('owner', 'local'):
        return _fail(403, 'owner_only', 'Only the business owner can request a connection')
    if not _CONNECTOR_RE.fullmatch(connector_id or '') or connector_id not in CONNECTOR_IDS:
        return _fail(400, 'invalid_connector', 'Unknown connector id')

    label = CONNECTOR_LABELS.get(connector_id, connector_id)
    tenant, lane, event_id, subject, mail = _build_connector_mail(
        connector_id=connector_id,
        prefix='req',
        subject_slug=f'connector-request-{connector_id}',
        body_note=(
            f'The business owner clicked "Connect" for "{label}" (connector_id: {connector_id}) in JamBot Hub.\n'
            'Please guide the owner through connecting this integration and confirm once active.'
        ),
    )

    if not lane:
        return _fail(503, 'mesh_not_configured',
                     'Agent mesh is not configured on this install (OVU_MESH_DOMAIN); nothing was sent')

    dispatcher = current_app.config.get('HUB_CONNECTOR_DISPATCHER')
    if callable(dispatcher):
        dispatcher(
            tenant=tenant,
            lane=lane,
            connector_id=connector_id,
            event_id=event_id,
            subject=subject,
            body=mail,
        )
        return jsonify({'ok': True, 'event_id': event_id, 'connector_id': connector_id}), 200

    try:
        if _hb.via_broker():
            _hb.queue_mesh_task(tenant, lane, subject, mail)
            delivered = True
        else:
            delivered = _hb.queue_mesh_task_legacy(tenant, lane, subject, mail)
    except _hb.BrokerError as exc:
        logger.error('hub_connectors request: tenant=%s id=%s err=%s', tenant, event_id, exc)
        if exc.outcome_unknown:
            return jsonify({
                'ok': False,
                'delivered': None,
                'event_id': event_id,
                'error': 'delivery_unknown',
            }), 202
        delivered = False

    if not delivered:
        return jsonify({
            'ok': False,
            'delivered': False,
            'event_id': event_id,
            'error': 'not_delivered',
        }), 502

    return jsonify({'ok': True, 'event_id': event_id, 'connector_id': connector_id}), 200

"""
Clerk JWT authentication middleware for OpenVoiceUI.

Verifies Clerk session tokens from:
  1. Authorization: Bearer <token> header
  2. __session cookie (set automatically by Clerk for browser requests)

Usage:
    from services.auth import verify_clerk_token, get_token_from_request

    token = get_token_from_request()
    user_id = verify_clerk_token(token)   # returns str or None
"""
import logging
import os
import time
from functools import lru_cache
from typing import Optional

import jwt
import requests

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _derive_clerk_domain(key: str) -> str:
    """Derive the Clerk frontend domain from a publishable key (pk_live_/pk_test_)."""
    import base64
    try:
        suffix = key.split('_', 2)[-1]
        padding = (4 - len(suffix) % 4) % 4
        decoded = base64.b64decode(suffix + '=' * padding).decode('utf-8').rstrip('$')
        return decoded
    except Exception:
        return ''

_raw_clerk_key = (os.getenv('CLERK_PUBLISHABLE_KEY') or os.getenv('VITE_CLERK_PUBLISHABLE_KEY', '')).strip()
_CLERK_FRONTEND_DOMAIN = os.getenv('CLERK_FRONTEND_API') or (_derive_clerk_domain(_raw_clerk_key) if _raw_clerk_key else '')
_JWKS_URL = f'https://{_CLERK_FRONTEND_DOMAIN}/.well-known/jwks.json'
_JWKS_CACHE_TTL = 3600  # refresh keys every 60 minutes

# Allowlist of Clerk user IDs permitted to access this deployment.
# Set ALLOWED_USER_IDS=user_abc123,user_xyz789 in .env
# FAIL-CLOSED (SEC-11): when Clerk auth is configured but this allowlist is
# empty, NO users are permitted (previously it failed OPEN — any Clerk account
# on the instance was allowed). The fleet .env template always populates
# ALLOWED_USER_IDS (jambot-create-user.sh sets it to the client + admin, or
# admin-only), so fail-closed is safe here; a tenant with an empty value is
# misconfigured and must be locked, not opened.
_raw_allowed = os.getenv('ALLOWED_USER_IDS', '')
_ALLOWED_USER_IDS: set[str] = {uid.strip() for uid in _raw_allowed.split(',') if uid.strip()}
_CLERK_CONFIGURED = bool(_raw_clerk_key)
if _CLERK_CONFIGURED and not _ALLOWED_USER_IDS:
    logger.error(
        'SECURITY: ALLOWED_USER_IDS is EMPTY while Clerk auth is configured — '
        'FAILING CLOSED: no users will be permitted. Set ALLOWED_USER_IDS in .env.'
    )


def _parse_ids(raw: Optional[str]) -> set[str]:
    return {uid.strip() for uid in (raw or '').split(',') if uid.strip()}


# Platform admins — a STRICTLY SMALLER set than tenant admins (SEC-069).
# ADMIN_USER_IDS is written into every tenant's own .env and grants the tenant
# OWNER the admin dashboard. A few surfaces are not the tenant's to touch at all:
# /api/vault/platform-setup reads/writes .platform-oauth.env, the PLATFORM's
# shared OAuth app client_id/client_secret used by every tenant's OpenVoiceUI.
# Those surfaces gate on this set instead. It is NEVER derived from
# ADMIN_USER_IDS: it comes only from the host-controlled PLATFORM_ADMIN_USER_IDS
# env var (comma-separated Clerk user ids). No id is built into the source:
# unset means NO platform admin (fail closed), never a default operator.
def _parse_platform_admin_ids(raw: Optional[str]) -> set[str]:
    return _parse_ids(raw)


_PLATFORM_ADMIN_USER_IDS: set[str] = _parse_platform_admin_ids(os.getenv('PLATFORM_ADMIN_USER_IDS', ''))

# Admin users — server-side authorization for the admin dashboard and privileged
# APIs (/admin, /api/admin/*, /api/vault/*, /api/workspace/*, /api/plugins/*, ...).
# Set ADMIN_USER_IDS=user_abc,user_xyz in .env to grant tenant owners access.
# Defaults to the platform admins so multi-user tenants never expose the dashboard
# to every allowlisted voice user (ALLOWED_USER_IDS gates the app, not admin ops).
_ADMIN_USER_IDS: set[str] = _parse_ids(os.getenv('ADMIN_USER_IDS', '')) or set(_PLATFORM_ADMIN_USER_IDS)


def is_admin_user(user_id: Optional[str]) -> bool:
    """True if this Clerk user may use the admin dashboard + privileged APIs."""
    return bool(user_id) and user_id in _ADMIN_USER_IDS


def is_platform_admin(user_id: Optional[str]) -> bool:
    """True only for the platform operator — never for a tenant admin as such.

    Tenant admin (ADMIN_USER_IDS) and platform admin are independent sets; a
    user may be in both (the platform admin usually is) but membership in one
    never implies the other.
    """
    return bool(user_id) and user_id in _PLATFORM_ADMIN_USER_IDS

# ---------------------------------------------------------------------------
# WebSocket Origin check
# ---------------------------------------------------------------------------

def websocket_origin_allowed(origin: Optional[str], host: Optional[str]) -> bool:
    """May a WebSocket upgrade carrying this Origin header reach this Host?

    A browser WebSocket sends the __session cookie, and the cookie is
    SameSite=Lax with every *.jam-bot.com tenant counting as the same SITE, so
    a page on another tenant (or any page that can reach the host) could open
    the socket as the signed-in user. require_auth's CSRF guard covers only
    POST/PUT/DELETE/PATCH; a WebSocket upgrade is a GET.

    - No Origin header: allowed. Browsers always send Origin on a WebSocket
      handshake (RFC 6455 section 4.1, Fetch), so its absence means a
      non-browser client (an agent with X-Agent-Key, an internal tool). Those
      carry their own credential and no victim's cookie, and require_auth's
      CSRF guard treats them the same way.
    - Origin present: its host[:port] must equal the request Host, compared
      case-insensitively. "null" (sandboxed iframe, file://) and anything that
      does not parse to a host are refused.
    """
    if origin is None or origin == '':
        return True
    from urllib.parse import urlparse
    try:
        netloc = urlparse(origin.strip()).netloc
    except ValueError:
        return False
    if not netloc or not host:
        return False
    return netloc.lower() == host.strip().lower()


# ---------------------------------------------------------------------------
# JWKS cache
# ---------------------------------------------------------------------------

_jwks_cache: dict = {'keys': None, 'fetched_at': 0}


def _get_jwks() -> list:
    """Return cached JWKS key list, refreshing if stale."""
    now = time.time()
    if _jwks_cache['keys'] is None or (now - _jwks_cache['fetched_at']) > _JWKS_CACHE_TTL:
        try:
            resp = requests.get(_JWKS_URL, timeout=10)
            resp.raise_for_status()
            _jwks_cache['keys'] = resp.json().get('keys', [])
            _jwks_cache['fetched_at'] = now
            logger.debug('JWKS refreshed (%d keys)', len(_jwks_cache['keys']))
        except Exception as exc:
            logger.error('Failed to fetch JWKS from %s: %s', _JWKS_URL, exc)
            # Return stale keys if available
            if _jwks_cache['keys']:
                return _jwks_cache['keys']
            return []
    return _jwks_cache['keys']


# ---------------------------------------------------------------------------
# Token verification
# ---------------------------------------------------------------------------

def verify_clerk_token(token: str) -> Optional[str]:
    """
    Verify a Clerk JWT and return the user_id (sub claim) if valid.

    Returns None if the token is missing, malformed, or invalid.
    """
    claims = verify_clerk_claims(token)
    return claims.get('sub') if claims else None


def verify_clerk_claims(token: str) -> Optional[dict]:
    """Verify a Clerk JWT exactly as verify_clerk_token does and return its whole payload, or None.

    For a caller that must also read `azp` (the authorized party): Clerk sets it to the Origin header of
    the browser request to its Frontend API that minted the token, and minting needs the httpOnly
    `__client` cookie on the FAPI domain, which no page script can read. So `azp` says which ORIGIN's
    page asked for this token (routes/biz.py binds the staff surface to its own origin with it).
    """
    if not token:
        return None

    keys = _get_jwks()
    if not keys:
        logger.warning('No JWKS keys available — cannot verify token')
        return None

    for key_data in keys:
        try:
            public_key = jwt.algorithms.RSAAlgorithm.from_jwk(key_data)
            payload = jwt.decode(
                token,
                public_key,
                algorithms=['RS256'],
                options={'verify_aud': False},  # Clerk tokens don't use aud in all configs
            )
            user_id = payload.get('sub')
            if not user_id:
                return None
            # Log user_id on every successful auth so it can be captured for ALLOWED_USER_IDS
            logger.info('Clerk auth: user_id=%s', user_id)
            # Enforce allowlist. FAIL-CLOSED: an empty allowlist while Clerk is
            # configured permits NO ONE (SEC-11) — a valid token is not enough.
            if _CLERK_CONFIGURED and not _ALLOWED_USER_IDS:
                logger.warning(
                    'Clerk auth: user_id=%s denied — ALLOWED_USER_IDS is empty (fail-closed)',
                    user_id,
                )
                return None
            if _ALLOWED_USER_IDS and user_id not in _ALLOWED_USER_IDS:
                logger.warning('Clerk auth: user_id=%s not in ALLOWED_USER_IDS — access denied', user_id)
                return None
            return payload
        except jwt.ExpiredSignatureError:
            logger.info('Token expired')
            return None
        except jwt.InvalidTokenError:
            continue  # try next key

    logger.info('Token did not validate against any JWKS key')
    return None


# Why a token was NOT accepted, for diagnostics only. verify_clerk_token() stays the one grant
# decision; this is asked only after it returned None, so a caller can tell a stale session from a
# forged one. Clerk session tokens live about 60 s and the app shell re-writes the __session cookie
# every 50 s while it is open (src/app.js _syncSessionCookie), but the cookie itself lives 30 days.
# A browser that left the shell (a top-level canvas page, a texted link) keeps sending the last
# token after it expired. PyJWT checks the signature BEFORE exp, so TOKEN_EXPIRED means a token this
# Clerk instance really signed; a forged or foreign token is TOKEN_INVALID, never TOKEN_EXPIRED.
TOKEN_OK = 'ok'                    # verifies now (it raced a refresh)
TOKEN_ABSENT = 'absent'            # nothing presented
TOKEN_EXPIRED = 'expired'          # genuine signature, exp in the past: a stale session cookie
TOKEN_NOT_ALLOWED = 'not-allowed'  # genuine and current, but the user is not in ALLOWED_USER_IDS
TOKEN_ALLOWLIST_EMPTY = 'allowlist-empty'  # misconfigured instance (Clerk on, ALLOWED_USER_IDS empty): fails closed, NOT "another business"
TOKEN_NO_KEYS = 'no-keys'          # this instance could not load its JWKS
TOKEN_INVALID = 'invalid'          # malformed, forged, or signed by another Clerk instance


def token_failure_reason(token: Optional[str]) -> str:
    """Classify a token for logs. Never a grant: callers decide with verify_clerk_token()."""
    if not token:
        return TOKEN_ABSENT
    try:
        keys = _get_jwks()
    except Exception:
        return TOKEN_NO_KEYS
    if not keys:
        return TOKEN_NO_KEYS
    for key_data in keys:
        try:
            public_key = jwt.algorithms.RSAAlgorithm.from_jwk(key_data)
            payload = jwt.decode(token, public_key, algorithms=['RS256'],
                                 options={'verify_aud': False})
        except jwt.ExpiredSignatureError:
            return TOKEN_EXPIRED
        except Exception:
            continue  # wrong key, malformed, forged: try the next key
        user_id = payload.get('sub')
        if not user_id:
            return TOKEN_INVALID
        if _CLERK_CONFIGURED and not _ALLOWED_USER_IDS:
            return TOKEN_ALLOWLIST_EMPTY   # everyone is refused, so it says nothing about "another business" (401, fail closed)
        if _ALLOWED_USER_IDS and user_id not in _ALLOWED_USER_IDS:
            return TOKEN_NOT_ALLOWED
        return TOKEN_OK
    return TOKEN_INVALID


def get_token_from_request() -> Optional[str]:
    """
    Extract Clerk session token from the current Flask request.

    Checks in order:
      1. Authorization: Bearer <token>
      2. __session cookie
    """
    from flask import request

    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        return auth_header[7:].strip()

    cookie_token = request.cookies.get('__session')
    if cookie_token:
        return cookie_token

    return None

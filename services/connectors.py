"""
One-click connectors: the provider-specific half of the OAuth vault.

services/vault.py owns the generic OAuth plumbing (catalog, authorize URL, CSRF
nonce, token exchange, refresh, storage). This module owns what happens AFTER a
connection for providers that do more than store a token:

  - Supabase: list the organizations and projects the user granted, let them
    pick the project their app uses, and fill the existing `supabase`
    credential (url / anon_key / service_role_key) from the Management API.
    Nobody pastes a key.
  - Supabase key validation for the paste path, which stays as the fallback.
    Three verdicts, never two: pass / fail / cannot_tell.
  - The single-callback OAuth relay: providers that accept one (or a few)
    redirect URIs send every tenant's user back to one platform URL, which
    forwards the browser to the tenant named in `state`. The tenant still
    verifies its own single-use CSRF nonce (F-6); the relay touches nothing.

Why this exists (2026-09-27): a client spent a day pasting Supabase keys that
were all "rejected". His keys were valid, for his own project; his app ran on a
different project that another tool owned. Nothing in the UI could tell him
that. The validator below names that case in plain words, and the connector
removes the need to paste at all.

Docs this is built against (verified 2026-09-27):
  https://supabase.com/docs/guides/integrations/build-a-supabase-oauth-integration
  https://supabase.com/docs/guides/integrations/build-a-supabase-oauth-integration/oauth-scopes
  https://api.supabase.com/api/v1-json  (Management API OpenAPI spec)
"""
import base64
import fcntl
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import socket
import tempfile
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode, urlparse

import requests

logger = logging.getLogger(__name__)

SUPABASE_API = 'https://api.supabase.com'
SUPABASE_CONNECTOR_ID = 'supabase_connect'
SUPABASE_CREDENTIAL_ID = 'supabase'

_REF_RE = re.compile(r'^[a-z]{20}$')
_SUPABASE_HOST_RE = re.compile(r'^([a-z]{20})\.supabase\.(co|in)$')
_DASHBOARD_RE = re.compile(r'supabase\.com/dashboard/project/([a-z]{20})')
_HOST_RE = re.compile(r'^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$')
_PROVIDER_RE = re.compile(r'^[a-z0-9_-]{1,40}$')

PASS, FAIL, CANNOT_TELL = 'pass', 'fail', 'cannot_tell'

_HTTP_TIMEOUT = 10


# ---------------------------------------------------------------------------
# Supabase key validation (paste path + after an OAuth fill)
# ---------------------------------------------------------------------------
def normalize_supabase_url(raw: str) -> tuple[str, str, str]:
    """Return (base_url, project_ref, note).

    Accepts what people actually paste: the API URL with or without a trailing
    /rest/v1, a bare host, or the dashboard link. project_ref is '' when the URL
    is not a <ref>.supabase.co host (custom domain, self-hosted); the key/URL
    project comparison is then skipped rather than guessed.
    """
    s = (raw or '').strip()
    if not s:
        return '', '', ''
    m = _DASHBOARD_RE.search(s)
    if m:
        ref = m.group(1)
        return (f'https://{ref}.supabase.co', ref,
                'That was a dashboard link, so it was changed to the project API URL.')
    if '://' not in s:
        s = 'https://' + s
    try:
        p = urlparse(s)
        host = (p.hostname or '').lower()
        port = p.port          # raises ValueError for 'host:99999' / 'host:abc'
    except ValueError:         # also 'https://[::1' (unbalanced bracket)
        return '', '', ''
    if not host:
        return '', '', ''
    netloc = f'[{host}]' if ':' in host else host
    base = f'{p.scheme or "https"}://{netloc}' + (f':{port}' if port else '')
    note = ''
    if p.path.strip('/'):
        note = 'The part after the domain was removed; the Project URL is just the address of the project.'
    hm = _SUPABASE_HOST_RE.match(host)
    return base, (hm.group(1) if hm else ''), note


INVALID_URL_MESSAGE = ('That is not a valid Project URL. Use the https:// address of your Supabase '
                       'project, like https://<project-ref>.supabase.co (Settings > API).')


def _resolve_addresses(host: str, port: int) -> list:
    """Every address `host` resolves to. A module-level seam so tests never
    touch real DNS."""
    return [info[4][0] for info in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)]


def _is_public_address(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split('%', 1)[0])   # drop an IPv6 zone id
    except ValueError:
        return False
    mapped = getattr(ip, 'ipv4_mapped', None)
    if mapped is not None:      # judge ::ffff:a.b.c.d by its IPv4 half
        ip = mapped
    # is_global is False for loopback, RFC1918, link-local (incl. the cloud
    # metadata address), unspecified, reserved AND 100.64.0.0/10 (CGNAT /
    # Tailscale), which is_private does not cover. Multicast and a few
    # reserved v6 ranges (64:ff9b::/96 can embed 127.0.0.1) still read as
    # global, hence the two extra checks.
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _fetch_refusal(base_url: str) -> Optional[tuple[str, str]]:
    """SSRF guard for the Project URL, which the user types and this server
    fetches. None = safe to fetch. Otherwise (verdict, message), and the URL
    is never fetched:
      - not https, or no parsable host      -> FAIL, invalid Project URL
      - any resolved address is not public  -> FAIL, invalid Project URL
      - the name does not resolve           -> CANNOT_TELL (nothing answered);
        the offline key checks still run, only the probe is skipped
    Pairs with allow_redirects=False on the probe itself: a public host
    cannot bounce the request somewhere internal. Resolving here and again in
    `requests` leaves a DNS-rebinding window; with redirects off and no body
    echoed, a rebind learns a status code at most."""
    try:
        p = urlparse(base_url)
        host = p.hostname or ''
        port = p.port or 443
    except ValueError:
        return FAIL, INVALID_URL_MESSAGE
    if p.scheme != 'https' or not host:
        return FAIL, INVALID_URL_MESSAGE
    try:
        addrs = _resolve_addresses(host, port)
    except (OSError, UnicodeError, ValueError):   # socket.gaierror is an OSError
        addrs = []
    if not addrs:
        return CANNOT_TELL, f'Could not check the keys: nothing answered at {base_url}. Check the Project URL.'
    bad = [a for a in addrs if not _is_public_address(a)]
    if bad:
        logger.warning('[connectors] Project URL refused: %s resolves to non-public %s', host, bad)
        return FAIL, INVALID_URL_MESSAGE
    return None


def _jwt_claims(key: str) -> Optional[dict]:
    """Decode (NOT verify) a JWT's payload. Legacy Supabase keys are JWTs that
    carry the project `ref` and the `role` (anon / service_role)."""
    parts = (key or '').split('.')
    if len(parts) != 3:
        return None
    try:
        seg = parts[1] + '=' * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(seg.encode()).decode())
        return claims if isinstance(claims, dict) else None
    except Exception:
        return None


def _key_kind(key: str) -> tuple[str, Optional[dict]]:
    """('publishable'|'secret'|'anon'|'service_role'|'unknown', jwt_claims)"""
    k = (key or '').strip()
    if k.startswith('sb_publishable_'):
        return 'publishable', None
    if k.startswith('sb_secret_'):
        return 'secret', None
    claims = _jwt_claims(k)
    if claims:
        role = str(claims.get('role', ''))
        if role in ('anon', 'service_role'):
            return role, claims
    return 'unknown', claims


_FIELD_WANTS = {
    # field id -> (kinds accepted, plain name, probe path)
    'anon_key': ({'anon', 'publishable', 'unknown'}, 'anon / publishable key', '/auth/v1/settings'),
    'service_role_key': ({'service_role', 'secret', 'unknown'}, 'service role / secret key', '/rest/v1/'),
}


def _short(ref: str) -> str:
    return ref or 'unknown'


# What Supabase says on a 401 / 403 when it refuses the key itself. An answer that only means the key may not do this
# one thing ("permission denied", "secret API key required") is not in here: such a key is not refused.
_KEY_REFUSED = ('invalid api key', 'unregistered api key', 'legacy api keys are disabled',
                'pgrst301', 'jwserror', 'bad_jwt', 'jwt expired')


def _check_one_key(field: str, key: str, base_url: str, url_ref: str, http,
                   reachable: bool = True) -> dict:
    wants, plain, path = _FIELD_WANTS[field]
    kind, claims = _key_kind(key)
    out = {'field': field, 'kind': kind, 'verdict': CANNOT_TELL, 'message': '', 'status': None}

    # 1. Offline checks — definitive, no network needed.
    if kind not in wants:
        if field == 'anon_key':
            out.update(verdict=FAIL, message=(
                'The anon / publishable box has a secret key in it. Put the secret key in the '
                'service role box, and the anon / publishable key here.'))
        else:
            out.update(verdict=FAIL, message=(
                'The service role box has the public anon / publishable key in it. The service '
                'role key is the secret one, shown under "service_role" or "Secret keys".'))
        return out
    if claims:
        key_ref = str(claims.get('ref', ''))
        out['key_ref'] = key_ref
        if key_ref and url_ref and key_ref != url_ref:
            out.update(verdict=FAIL, message=(
                f'This {plain} belongs to Supabase project {key_ref}, but the Project URL points '
                f'to project {url_ref}. They have to come from the same project. If your app runs '
                f'on project {url_ref}, the keys must be copied from that project, which may be '
                f'owned by a different account (for example one a site builder created for you).'))
            return out
        exp = claims.get('exp')
        if isinstance(exp, (int, float)) and exp < time.time():
            out.update(verdict=FAIL, message=f'This {plain} has expired. Copy a current one from the project.')
            return out

    # 2. Ask the project itself — only a host _fetch_refusal cleared.
    unreachable = (f'Could not check the {plain}: nothing answered at {base_url}. '
                   'Check the Project URL.')
    if not reachable:
        out['message'] = unreachable
        return out
    headers = {'apikey': key, 'Accept': 'application/json'}
    if claims:
        headers['Authorization'] = f'Bearer {key}'
    target = base_url.rstrip('/') + path
    try:
        # Never follow a redirect: the URL was typed by the user and has already
        # been vetted by _fetch_refusal; a redirect would go somewhere that was not.
        resp = http.get(target, headers=headers, timeout=_HTTP_TIMEOUT, allow_redirects=False)
    except requests.Timeout:
        out['message'] = f'Could not check the {plain}: the project did not answer in time.'
        return out
    except requests.RequestException:
        out['message'] = unreachable
        return out

    out['status'] = resp.status_code
    body = (resp.text or '')[:400]
    if resp.status_code == 200:
        out.update(verdict=PASS, message=f'Supabase accepted the {plain}.')
    elif resp.status_code in (401, 403) and any(said in body.lower() for said in _KEY_REFUSED):
        key_ref = out.get('key_ref', '')
        if key_ref and url_ref and key_ref == url_ref:
            msg = (f'Supabase rejected the {plain}. It is for the right project ({url_ref}) but is no '
                   'longer accepted: it was probably rotated, or legacy keys were turned off.')
        else:
            msg = (f'Supabase rejected the {plain} for the project at {base_url}. Either the key is '
                   'from a different project, or it was deleted or rotated.')
        out.update(verdict=FAIL, message=msg)
    elif resp.status_code >= 500:
        out['message'] = (f'Could not check the {plain}: the project answered {resp.status_code}. '
                          'It may be paused or restarting.')
    else:
        # Status code only. The body is never echoed: it is whatever the URL the
        # user typed chose to send, and it goes back into the save response.
        out['message'] = (f'Could not tell whether the {plain} works: the project answered '
                          f'{resp.status_code}.')
    return out


def validate_supabase_fields(fields: dict, http=None) -> dict:
    """Validate a supabase credential's url + keys. Returns
    {verdict, message, checks[], url, ref, note}. verdict is pass / fail / cannot_tell.
    """
    http = http or requests
    fields = fields or {}
    raw_url = str(fields.get('url') or '').strip()
    base_url, url_ref, note = normalize_supabase_url(raw_url)
    result = {'verdict': CANNOT_TELL, 'message': '', 'checks': [], 'url': base_url,
              'ref': url_ref, 'note': note, 'checked_at': time.time()}
    if not base_url:
        if raw_url:
            result.update(verdict=FAIL, message=INVALID_URL_MESSAGE)
        else:
            result['message'] = 'Add the Project URL (box 1) so the keys can be checked against it.'
        return result
    refusal = _fetch_refusal(base_url)
    if refusal and refusal[0] == FAIL:
        result['verdict'], result['message'] = refusal
        return result
    keys = [(f, (fields.get(f) or '').strip()) for f in ('anon_key', 'service_role_key')]
    keys = [(f, k) for f, k in keys if k]
    if not keys:
        result['message'] = 'No keys to check yet.'
        return result
    checks = [_check_one_key(f, k, base_url, url_ref, http, reachable=refusal is None)
              for f, k in keys]
    result['checks'] = checks
    fails = [c for c in checks if c['verdict'] == FAIL]
    unknown = [c for c in checks if c['verdict'] == CANNOT_TELL]
    if fails:
        result['verdict'] = FAIL
        result['message'] = fails[0]['message']
    elif unknown:
        result['verdict'] = CANNOT_TELL
        result['message'] = unknown[0]['message']
    else:
        result['verdict'] = PASS
        n = 'Both keys work' if len(checks) == 2 else 'The key works'
        result['message'] = f'{n} with project {_short(url_ref) if url_ref else base_url}.'
    return result


def fields_fingerprint(fields: dict) -> str:
    """Fingerprint of the values a verdict was computed for. A verdict whose
    fingerprint no longer matches the stored values is stale and must not be
    shown as the current state."""
    raw = json.dumps([(fields or {}).get(k, '') for k in ('url', 'anon_key', 'service_role_key')])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Supabase Management API (after "Connect Supabase")
# ---------------------------------------------------------------------------
class ConnectorError(Exception):
    def __init__(self, message: str, code: str = 'error', status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def _mgmt_get(token: str, path: str, params: dict = None, http=None):
    http = http or requests
    try:
        resp = http.get(SUPABASE_API + path, params=params or None, timeout=15, headers={
            'Authorization': f'Bearer {token}', 'Accept': 'application/json'})
    except requests.RequestException as exc:
        raise ConnectorError(f'Could not reach Supabase ({exc.__class__.__name__}). Try again.',
                             'unreachable', 502)
    if resp.status_code == 401:
        raise ConnectorError('Supabase no longer accepts this connection. Disconnect and connect Supabase again.',
                             'reconnect', 401)
    if resp.status_code == 403:
        raise ConnectorError('The Supabase app was not given permission for this. Disconnect, connect '
                             'again and approve access.', 'forbidden', 403)
    if resp.status_code != 200:
        raise ConnectorError(f'Supabase answered {resp.status_code} for {path}.', 'upstream', 502)
    try:
        return resp.json()
    except ValueError:
        raise ConnectorError(f'Supabase sent something that is not JSON for {path}.', 'upstream', 502)


def supabase_account_info(token: str, http=None) -> dict:
    """{'email': str, 'orgs': [{'slug','name'}]} — best effort, never raises."""
    info = {'email': '', 'orgs': []}
    try:
        prof = _mgmt_get(token, '/v1/profile', http=http)
        if isinstance(prof, dict):
            info['email'] = prof.get('primary_email', '') or prof.get('username', '') or ''
    except ConnectorError:
        pass  # /v1/profile carries no OAuth scope in the spec; it may be closed to app tokens
    try:
        orgs = _mgmt_get(token, '/v1/organizations', http=http)
        if isinstance(orgs, list):
            info['orgs'] = [{'slug': o.get('slug') or o.get('id', ''), 'name': o.get('name', '')}
                            for o in orgs if isinstance(o, dict)]
    except ConnectorError:
        pass
    return info


def _saved_supabase_ref(username: str) -> tuple[str, str]:
    from services.vault import get_credential_fields, get_catalog_credential
    fields = get_credential_fields(username, SUPABASE_CREDENTIAL_ID) or {}
    url = fields.get('url', '')
    if not url:
        entry = get_catalog_credential(SUPABASE_CREDENTIAL_ID) or {}
        for f in entry.get('fields', []) or []:
            if f.get('id') == 'url' and f.get('env_var'):
                url = os.environ.get(f['env_var'], '')
    base, ref, _ = normalize_supabase_url(url)
    return base, ref


def _supabase_token(username: str) -> Optional[str]:
    from services.vault import get_fresh_oauth_token
    from services.vault_crypto import VaultCryptoError
    try:
        return get_fresh_oauth_token(username, SUPABASE_CONNECTOR_ID)
    except VaultCryptoError as exc:
        logger.error('[connectors] Supabase sign-in for %s not stored: %s', username, exc)
        raise ConnectorError('The sign-in could not be stored safely, so nothing was saved. '
                             'Please try again later.', 'vault_unavailable', 503) from exc


def supabase_list_projects(username: str, http=None) -> dict:
    """Account, organizations and projects the connection can see, plus how the
    currently saved Project URL relates to them."""
    from services.vault import read_vault
    token = _supabase_token(username)
    if not token:
        raise ConnectorError('Connect Supabase first.', 'not_connected', 409)
    info = supabase_account_info(token, http=http)
    projects = _mgmt_get(token, '/v1/projects', http=http)
    if not isinstance(projects, list):
        raise ConnectorError('Supabase sent an unexpected project list.', 'upstream', 502)
    org_names = {o['slug']: o['name'] for o in info['orgs']}
    out = []
    for p in projects:
        if not isinstance(p, dict):
            continue
        ref = p.get('ref') or p.get('id') or ''
        if not _REF_RE.match(ref):
            continue
        org = p.get('organization_slug') or p.get('organization_id') or ''
        out.append({
            'ref': ref,
            'name': p.get('name', ref),
            'organization_slug': org,
            'organization_name': org_names.get(org, ''),
            'region': p.get('region', ''),
            'status': p.get('status', ''),
            'url': f'https://{ref}.supabase.co',
        })
    out.sort(key=lambda x: (x['organization_name'].lower(), x['name'].lower()))
    saved_url, saved_ref = _saved_supabase_ref(username)
    vault_entry = read_vault(username).get('credentials', {}).get(SUPABASE_CREDENTIAL_ID, {}) or {}
    selected = (vault_entry.get('oauth_project') or {}).get('ref', '')
    return {
        'ok': True,
        'account': info,
        'projects': out,
        'current': {
            'url': saved_url,
            'ref': saved_ref,
            'in_list': bool(saved_ref) and any(p['ref'] == saved_ref for p in out),
        },
        'selected_ref': selected,
    }


def _pick_key_pairs(keys: list) -> list[tuple[str, str, str]]:
    """Candidate (label, public_key, secret_key) pairs in preference order.
    Legacy JWT keys first: they work in every client and in the Authorization
    header; the newer publishable/secret keys are the fallback when a project
    has legacy keys turned off."""
    legacy = {k.get('name'): k.get('api_key') for k in keys
              if isinstance(k, dict) and (k.get('type') in ('legacy', None)) and k.get('api_key')}
    new_pub = [k.get('api_key') for k in keys if isinstance(k, dict) and k.get('type') == 'publishable' and k.get('api_key')]
    new_sec = [k.get('api_key') for k in keys if isinstance(k, dict) and k.get('type') == 'secret' and k.get('api_key')]
    pairs = []
    if legacy.get('anon') and legacy.get('service_role'):
        pairs.append(('legacy', legacy['anon'], legacy['service_role']))
    if new_pub and new_sec:
        pairs.append(('new', new_pub[0], new_sec[0]))
    return pairs


def supabase_select_project(username: str, ref: str, http=None) -> dict:
    """Fill the `supabase` credential from the picked project. The ref must be
    one the connection can see — never trust the browser's list."""
    from services.vault import set_credential, save_state, read_vault, NotOneSetting
    ref = (ref or '').strip()
    if not _REF_RE.match(ref):
        raise ConnectorError('That is not a Supabase project reference.', 'bad_ref', 400)
    listing = supabase_list_projects(username, http=http)
    project = next((p for p in listing['projects'] if p['ref'] == ref), None)
    if not project:
        raise ConnectorError('That project is not in the Supabase organization you connected.', 'not_found', 404)
    token = _supabase_token(username)
    if not token:
        raise ConnectorError('Connect Supabase first.', 'not_connected', 409)
    keys = _mgmt_get(token, f'/v1/projects/{ref}/api-keys', params={'reveal': 'true'}, http=http)
    if not isinstance(keys, list):
        raise ConnectorError('Supabase sent an unexpected key list.', 'upstream', 502)
    pairs = _pick_key_pairs(keys)
    if not pairs:
        raise ConnectorError('Supabase did not return usable keys for this project. The connection may '
                             'be missing the "Secrets: read" permission.', 'no_keys', 502)

    url = project['url']
    chosen = None
    verdict = None
    for label, pub, sec in pairs:
        v = validate_supabase_fields({'url': url, 'anon_key': pub, 'service_role_key': sec}, http=http)
        if v['verdict'] != FAIL:
            chosen, verdict = (label, pub, sec), v
            break
        verdict = v
    if not chosen:
        raise ConnectorError('Supabase handed over keys for this project, but the project itself rejected '
                             'them: ' + (verdict or {}).get('message', ''), 'keys_rejected', 502)

    fields = {'url': url, 'anon_key': chosen[1], 'service_role_key': chosen[2]}
    validation = validation_record(verdict, fields)
    try:
        to_restart = set_credential(
            username, SUPABASE_CREDENTIAL_ID, fields=fields, source='oauth',
            validation=validation,
            meta={'oauth_project': {'ref': ref, 'name': project['name'],
                                    'organization': project['organization_name'] or project['organization_slug'],
                                    'key_type': chosen[0], 'filled_at': time.time()}},
        )
    except NotOneSetting:
        raise ConnectorError('Supabase handed over a value with a line break in it or a quote mark at its start, '
                             'so nothing was saved.', 'bad_value', 502)
    result = {
        'ok': True,
        'project': project,
        'key_type': chosen[0],
        'verdict': verdict['verdict'],
        'message': verdict['message'],
        'restarting': sorted(to_restart),
    }
    pending = save_state(SUPABASE_CREDENTIAL_ID,
                         read_vault(username).get('credentials', {}).get(SUPABASE_CREDENTIAL_ID), to_restart)
    if pending:
        result.update(pending)
    return result


def validation_record(v: dict, fields: dict) -> dict:
    """What gets persisted next to the credential: the verdict, the plain-words
    message and the fingerprint of the values it was computed for. Never the keys."""
    return {
        'verdict': v.get('verdict', CANNOT_TELL),
        'message': v.get('message', ''),
        'checked_at': v.get('checked_at', time.time()),
        'fingerprint': fields_fingerprint(fields),
        'checks': [{'field': c.get('field'), 'verdict': c.get('verdict'), 'status': c.get('status'),
                    'message': c.get('message')} for c in v.get('checks', [])],
    }


# ---------------------------------------------------------------------------
# PKCE helpers
# ---------------------------------------------------------------------------
def pkce_pair() -> tuple[str, str]:
    """(code_verifier, S256 code_challenge). Verifier is 64 url-safe chars,
    inside RFC 7636's 43..128; challenge is 43 chars (GitHub requires that)."""
    import secrets
    verifier = secrets.token_urlsafe(48)[:64]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    return verifier, challenge


# ---------------------------------------------------------------------------
# Single-callback relay (HMAC-signed, expiring, single-use state — PR 1 / 538)
# ---------------------------------------------------------------------------
RELAY_STATE_PREFIX = 'v1.'
RELAY_STATE_DEFAULT_TTL_SEC = 600
_RELAY_MAX_CLOCK_SKEW_SEC = 60


def relay_base_url() -> str:
    """OAUTH_RELAY_BASE_URL, e.g. https://connect.jam-bot.com. Empty = relay off."""
    v = os.environ.get('OAUTH_RELAY_BASE_URL', '').strip().rstrip('/')
    if v and not v.startswith('https://') and not v.startswith('http://localhost') \
            and not v.startswith('http://127.0.0.1'):
        logger.warning('[connectors] OAUTH_RELAY_BASE_URL must be https — relay disabled')
        return ''
    return v


def relay_redirect_uri(provider: str) -> str:
    base = relay_base_url()
    return f'{base}/api/vault/oauth/relay/{provider}' if base else ''


def load_relay_signing_key() -> Optional[bytes]:
    """Load the HMAC-SHA256 relay signing key (host-only file preferred).

    Holds ONLY the signing key — never reads vault keys or OAuth client secrets.
    """
    key_file = os.environ.get('OAUTH_RELAY_SIGNING_KEY_FILE', '').strip()
    if key_file:
        p = Path(key_file)
        if not p.is_file():
            logger.warning('[connectors] OAUTH_RELAY_SIGNING_KEY_FILE does not exist: %s', p)
            return None
        try:
            raw = p.read_bytes().strip()
        except OSError as exc:
            logger.warning('[connectors] Cannot read OAUTH_RELAY_SIGNING_KEY_FILE: %s', exc)
            return None
        return raw if len(raw) >= 16 else None
    env_val = os.environ.get('OAUTH_RELAY_SIGNING_KEY', '').strip()
    if env_val:
        raw = env_val.encode('utf-8')
        return raw if len(raw) >= 16 else None
    return None


def _relay_allowed(domain: str) -> bool:
    """OAUTH_RELAY_ALLOWED_DOMAINS: comma list. '.jam-bot.com' allows any
    subdomain of jam-bot.com; 'foo.example.com' allows that exact host.
    Empty list = allow nothing (fail closed)."""
    raw = os.environ.get('OAUTH_RELAY_ALLOWED_DOMAINS', '')
    rules = [r.strip().lower() for r in raw.split(',') if r.strip()]
    for r in rules:
        if r.startswith('.'):
            if domain.endswith(r) and len(domain) > len(r):
                return True
        elif domain == r:
            return True
    return False


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _b64u_decode(text: str) -> Optional[bytes]:
    if not text or not isinstance(text, str):
        return None
    pad = '=' * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + pad)
    except Exception:
        return None


def _default_relay_nonce_store_path() -> Path:
    override = os.environ.get('OAUTH_RELAY_NONCE_STORE', '').strip()
    if override:
        return Path(override)
    from services.private_dir import private_subdir
    return private_subdir('oauth-relay-nonces') / 'used-nonces.json'


class RelayNonceStore:
    """Server-side single-use nonce store (flock-protected JSON) preventing state replay."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else _default_relay_nonce_store_path()

    def consume_once(self, nonce: str, exp: int, now: Optional[float] = None) -> bool:
        """Record `sha256(nonce)` once. Returns True on first use, False on replay."""
        if not nonce or not isinstance(nonce, str):
            return False
        now_ts = time.time() if now is None else float(now)
        digest = hashlib.sha256(nonce.encode('utf-8')).hexdigest()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix('.lock')
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            store = {}
            if self.path.is_file():
                try:
                    loaded = json.loads(self.path.read_text(encoding='utf-8'))
                except Exception as exc:
                    logger.error('[connectors] Corrupt/unreadable relay nonce store %s — failing closed: %s', self.path, exc)
                    return False
                if not isinstance(loaded, dict):
                    logger.error('[connectors] Non-dict relay nonce store %s — failing closed', self.path)
                    return False
                store = loaded
            # Prune expired entries
            store = {k: v for k, v in store.items() if isinstance(v, (int, float)) and v >= now_ts}
            if digest in store:
                return False
            store[digest] = int(exp)
            tmp_fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), prefix='.nonces.', suffix='.tmp')
            try:
                os.fchmod(tmp_fd, 0o600)
                with os.fdopen(tmp_fd, 'w', encoding='utf-8') as f:
                    json.dump(store, f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_name, str(self.path))
            except Exception:
                raise
            return True
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def sign_relay_state(
    domain: str,
    cred_id: str,
    username: str,
    nonce: str,
    *,
    ttl_s: Optional[int] = None,
    now: Optional[float] = None,
    signing_key: Optional[bytes] = None,
) -> str:
    """Create an HMAC-SHA256 signed, expiring, single-use OAuth relay state token."""
    key = signing_key if signing_key is not None else load_relay_signing_key()
    if not key:
        raise ValueError('OAUTH_RELAY_SIGNING_KEY(_FILE) is required to sign relay state')
    clean_domain = (domain or '').strip().lower()
    if not clean_domain or not _HOST_RE.match(clean_domain):
        raise ValueError(f'Invalid tenant domain for relay state: {domain!r}')
    if not nonce:
        raise ValueError('Single-use nonce is required for relay state')
    now_ts = int(time.time() if now is None else now)
    if ttl_s is None:
        try:
            ttl_s = int(os.environ.get('OAUTH_RELAY_STATE_TTL_SEC', str(RELAY_STATE_DEFAULT_TTL_SEC)))
        except ValueError:
            ttl_s = RELAY_STATE_DEFAULT_TTL_SEC
    payload = {
        'v': 1,
        'd': clean_domain,
        'cred_id': cred_id,
        'username': username,
        'nonce': nonce,
        'iat': now_ts,
        'exp': now_ts + max(1, int(ttl_s)),
    }
    payload_b64 = _b64u_encode(json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('utf-8'))
    sig = hmac.new(key, f'v1.{payload_b64}'.encode('ascii'), hashlib.sha256).digest()
    return f'{RELAY_STATE_PREFIX}{payload_b64}.{_b64u_encode(sig)}'


def verify_relay_state(
    state_raw: str,
    *,
    now: Optional[float] = None,
    signing_key: Optional[bytes] = None,
    nonce_store: Optional[RelayNonceStore] = None,
    consume_nonce: bool = True,
    check_domain_allowlist: bool = True,
) -> tuple[Optional[dict], str]:
    """Verify HMAC signature, expiry, host allowlist, and (optionally) single-use replay."""
    key = signing_key if signing_key is not None else load_relay_signing_key()
    if not key:
        return None, 'OAuth relay signing key is not configured.'
    if not isinstance(state_raw, str) or not state_raw.startswith(RELAY_STATE_PREFIX):
        return None, 'Unsigned or malformed OAuth state rejected.'
    parts = state_raw.split('.')
    if len(parts) != 3 or parts[0] != 'v1' or not parts[1] or not parts[2]:
        return None, 'Malformed signed OAuth state rejected.'

    payload_b64, sig_b64 = parts[1], parts[2]
    expected_sig = hmac.new(key, f'v1.{payload_b64}'.encode('ascii'), hashlib.sha256).digest()
    presented_sig = _b64u_decode(sig_b64)
    if presented_sig is None or not hmac.compare_digest(expected_sig, presented_sig):
        return None, 'Invalid OAuth state signature.'

    raw_payload = _b64u_decode(payload_b64)
    if raw_payload is None:
        return None, 'Corrupted OAuth state payload.'
    try:
        payload = json.loads(raw_payload.decode('utf-8'))
    except Exception:
        return None, 'Unparseable OAuth state payload.'
    if not isinstance(payload, dict) or payload.get('v') != 1:
        return None, 'Unsupported OAuth state version.'

    now_ts = time.time() if now is None else float(now)
    iat = payload.get('iat')
    exp = payload.get('exp')
    if not isinstance(iat, (int, float)) or not isinstance(exp, (int, float)):
        return None, 'OAuth state missing expiry timestamps.'
    if now_ts > exp:
        return None, 'OAuth state has expired. Start the connection again.'
    if iat > now_ts + _RELAY_MAX_CLOCK_SKEW_SEC:
        return None, 'OAuth state timestamp is invalid.'

    nonce = str(payload.get('nonce', '') or '').strip()
    if not nonce:
        return None, 'OAuth state missing single-use nonce.'

    domain = str(payload.get('d', '') or '').strip().lower()
    if not domain or not _HOST_RE.match(domain):
        return None, 'The sign-in came back without a valid return address. Start the connection again.'
    if check_domain_allowlist and not _relay_allowed(domain):
        return None, 'That return address is not one of ours. Start the connection again from your own admin page.'

    if consume_nonce:
        store = nonce_store if nonce_store is not None else RelayNonceStore()
        if not store.consume_once(nonce, int(exp), now=now_ts):
            return None, 'OAuth state has already been used (replay rejected).'

    return payload, ''


def relay_target(
    provider: str,
    args,
    *,
    now: Optional[float] = None,
    signing_key: Optional[bytes] = None,
    nonce_store: Optional[RelayNonceStore] = None,
) -> tuple[Optional[str], str]:
    """Where the relay sends the browser: (url, '') or (None, reason).

    Fail-closed: requires valid provider, HMAC-signed non-expired single-use
    state, and an allowlisted tenant return host. Unsigned/expired/replayed
    state returns (None, reason) so the HTTP layer responds 403 with 0 redirects.
    """
    if not _PROVIDER_RE.match(provider or ''):
        return None, 'Unknown provider.'
    state_raw = args.get('state', '') or ''
    payload, why = verify_relay_state(
        state_raw,
        now=now,
        signing_key=signing_key,
        nonce_store=nonce_store,
        consume_nonce=True,
        check_domain_allowlist=True,
    )
    if not payload:
        return None, why
    domain = payload['d']
    qs = {k: args.get(k) for k in ('code', 'state', 'error', 'error_description') if args.get(k)}
    return f'https://{domain}/api/vault/oauth/callback/{provider}?' + urlencode(qs), ''

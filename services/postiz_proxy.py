"""Fail-closed Postiz proxy: tenant_slug -> allowed Postiz channel ids.

Isolation is a jail cell. One host-managed Postiz org holds every client's
channels, so Postiz itself is NOT the wall; this module is. Rules:

* The owner map (host-owned JSON, path from POSTIZ_OWNER_MAP, default
  data/postiz/owner-map.json on the VPS, never inside a client container)
  is {"<tenant_slug>": ["<channel_id>", ...]}. Missing / unreadable /
  malformed map = every call refused.
* ``tenant`` is supplied by the caller's TRUSTED server-side binding (the hub
  host + agent key already verified), never by request JSON.
* Every read, publish, delete and upload asserts channel_id in allowed[tenant].
  Unknown tenant, unmapped channel, or a post whose channel cannot be
  determined = Refused. Lists are filtered to the tenant's channels.
* Publishing is approval-gated: only type 'draft'/'schedule' pass unless the
  approval bridge passes approved=True.
* The Postiz API key lives only in this (host-side) process env
  (POSTIZ_API_KEY); it is never returned or logged.
"""
import json
import os
import urllib.error
import urllib.request

OWNER_MAP_DEFAULT = 'data/postiz/owner-map.json'
_SAFE_TYPES = ('draft', 'schedule')


class Refused(Exception):
    """Request denied by the isolation wall (maps to HTTP 403)."""


class Upstream(Exception):
    """Postiz failed (maps to HTTP 502); message carries no credentials."""


def load_owner_map(path=None):
    path = path or os.environ.get('POSTIZ_OWNER_MAP') or OWNER_MAP_DEFAULT
    try:
        with open(path, 'r', encoding='utf-8') as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raise Refused('owner map missing or unparseable')
    if not isinstance(raw, dict) or not raw:
        raise Refused('owner map empty or wrong shape')
    out = {}
    for t, chans in raw.items():
        if not isinstance(t, str) or not isinstance(chans, list) \
                or not all(isinstance(c, str) and c for c in chans):
            raise Refused('owner map malformed')
        out[t] = frozenset(chans)
    seen = {}
    for t, chans in out.items():  # one channel, one owner
        for c in chans:
            if c in seen and seen[c] != t:
                raise Refused('owner map: channel mapped to two tenants')
            seen[c] = t
    return out


class PostizProxy:
    def __init__(self, base_url, api_key, owner_map_path=None, timeout=15):
        self.base = base_url.rstrip('/')
        self._key = api_key
        self._map_path = owner_map_path
        self.timeout = timeout

    # --- wall -----------------------------------------------------------
    def _allowed(self, tenant):
        m = load_owner_map(self._map_path)  # re-read each call: fail closed
        if not isinstance(tenant, str) or tenant not in m:
            raise Refused('unknown tenant')
        return m[tenant]

    def _assert(self, tenant, channel_id):
        if channel_id not in self._allowed(tenant):
            raise Refused('channel not owned by tenant')

    # --- upstream -------------------------------------------------------
    def _call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={'Authorization': self._key,
                                              'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read() or b'null')
        except urllib.error.HTTPError as e:
            raise Upstream('postiz HTTP %d' % e.code)
        except (OSError, ValueError):
            raise Upstream('postiz unreachable or bad reply')

    # --- operations -----------------------------------------------------
    def list_channels(self, tenant):
        allowed = self._allowed(tenant)
        rows = self._call('GET', '/integrations')
        return [r for r in (rows or []) if isinstance(r, dict) and r.get('id') in allowed]

    def list_posts(self, tenant, query=''):
        allowed = self._allowed(tenant)
        res = self._call('GET', '/posts' + (('?' + query) if query else ''))
        posts = res.get('posts') if isinstance(res, dict) else None
        return [p for p in (posts or [])
                if isinstance(p, dict) and (p.get('integration') or {}).get('id') in allowed]

    def create_post(self, tenant, payload, approved=False):
        allowed = self._allowed(tenant)
        posts = payload.get('posts') if isinstance(payload, dict) else None
        if not posts or not isinstance(posts, list):
            raise Refused('no posts in payload')
        for p in posts:
            cid = (p.get('integration') or {}).get('id') if isinstance(p, dict) else None
            if cid not in allowed:
                raise Refused('channel not owned by tenant')
        if payload.get('type') not in _SAFE_TYPES and not approved:
            raise Refused('publish needs an approval record')
        return self._call('POST', '/posts', payload)

    def delete_post(self, tenant, group):
        allowed = self._allowed(tenant)
        res = self._call('GET', '/posts')
        owners = []
        for p in (res.get('posts') if isinstance(res, dict) else None) or []:
            if isinstance(p, dict) and p.get('group') == group:
                owners.append((p.get('integration') or {}).get('id'))
        # unknown post = refuse, not 404; a group spanning channels needs ALL owned
        if not owners or any(o not in allowed for o in owners):
            raise Refused('post not owned by tenant')
        return self._call('DELETE', '/posts/%s' % urllib.request.quote(group, safe=''))

    def upload(self, tenant, channel_id, filename, data_b64):
        self._assert(tenant, channel_id)
        return self._call('POST', '/upload', {'filename': filename, 'data': data_b64})


def scan_for_token(roots, token, max_bytes=2_000_000):
    """Return paths under ``roots`` whose content contains ``token`` (test e).
    Walks without following symlinks; skips unreadable files (listed in the
    second return value so an unreadable tree is not reported clean)."""
    if not token or len(token) < 8:
        raise ValueError('token too short to scan for safely')
    needle = token.encode()
    hits, unreadable = [], []
    for root in roots:
        for d, _dirs, files in os.walk(root, followlinks=False):
            for n in files:
                p = os.path.join(d, n)
                try:
                    if os.path.islink(p):
                        continue
                    with open(p, 'rb') as f:
                        if needle in f.read(max_bytes):
                            hits.append(p)
                except OSError:
                    unreadable.append(p)
    return hits, unreadable

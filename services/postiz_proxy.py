"""Fail-closed Postiz proxy: tenant_slug -> allowed Postiz channel ids.

Isolation is a jail cell. One host-managed Postiz org holds every client's
channels, so Postiz itself is NOT the wall; this module is. Rules (host 435/437):

* The owner map (host-owned JSON, path from POSTIZ_OWNER_MAP, default
  data/postiz/owner-map.json on the VPS, never inside a client container)
  is {"<tenant_slug>": ["<channel_id>", ...]}. Missing / symlink / unreadable /
  malformed / stale (> POSTIZ_OWNER_MAP_MAX_AGE_S, default 24h) map = every
  call refused.
* ``tenant`` is supplied by the caller's TRUSTED server-side binding (the hub
  host + agent key already verified), never by request JSON.
* Every read, publish, delete and upload asserts channel_id in allowed[tenant].
  Unknown tenant, unmapped channel, or a post whose channel cannot be
  determined = Refused. Lists are filtered to the tenant's channels.
* Default DRAFT only: ``_SAFE_TYPES = ('draft',)`` until the approval bridge
  passes ``approved=True`` (both ``schedule`` and ``now`` are refused without
  an explicit approval record).
* Kill switches checked in ``_call`` for all POST and DELETE requests:
  - Global: ``data/postiz/proxy.off`` (or ``POSTIZ_PROXY_OFF_PATH``) OR
    ``POSTIZ_PROXY_OFF=1``.
  - Per-tenant: ``<off_dir>/<tenant>.off`` (default ``data/postiz/<tenant>.off``)
    OR ``POSTIZ_PROXY_OFF_<TENANT_UPPER>=1``.
* Content-provenance guard: if ``content_tenant`` or any payload stamp
  (``tenant`` / ``content_tenant`` / ``source_tenant`` / ``provenance.tenant``)
  disagrees with the authenticated caller ``tenant``, refused loudly.
* Audit log: when ``audit_log_path`` (or ``POSTIZ_AUDIT_LOG``) is configured,
  every mutating call appends a JSONL row (ts, op, tenant, channel_ids,
  content_hash, post_type, approved, result, reason) without logging keys or
  raw body text.
* The Postiz API key lives only in this (host-side) process env
  (POSTIZ_API_KEY); it is never returned or logged.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request

OWNER_MAP_DEFAULT = 'data/postiz/owner-map.json'
GLOBAL_OFF_DEFAULT = 'data/postiz/proxy.off'
DEFAULT_MAX_AGE_S = 86400  # 24 hours; fail closed when owner-map is stale
_SAFE_TYPES = ('draft',)
_TRUTHY = frozenset({'1', 'true', 'yes', 'on'})
_TENANT_SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
_INTERNAL_STAMP_KEYS = ('tenant', 'content_tenant', 'source_tenant', 'provenance')


class Refused(Exception):
    """Request denied by the isolation wall (maps to HTTP 403)."""


class Upstream(Exception):
    """Postiz failed (maps to HTTP 502); message carries no credentials."""


def _is_truthy(val):
    return str(val or '').strip().lower() in _TRUTHY


def _utcnow_iso():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _parse_iso_utc(raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _effective_max_age_s(max_age_s):
    if max_age_s is not None:
        return float(max_age_s)
    raw = os.environ.get('POSTIZ_OWNER_MAP_MAX_AGE_S')
    if raw is None or not str(raw).strip():
        return float(DEFAULT_MAX_AGE_S)
    try:
        return float(raw)
    except ValueError:
        raise Refused('invalid POSTIZ_OWNER_MAP_MAX_AGE_S')


def _check_freshness(path, max_age_s, now_ts=None):
    if max_age_s <= 0:
        return
    now = time.time() if now_ts is None else float(now_ts)
    try:
        st = os.stat(path)
    except OSError:
        raise Refused('owner map stat failed')
    age_s = now - st.st_mtime
    if age_s > max_age_s:
        raise Refused('owner map stale (mtime age %.0fs > %.0fs)' % (age_s, max_age_s))
    # If sibling owner-map.meta.json exists next to owner-map.json, also verify its as_of
    if os.path.basename(path) == 'owner-map.json':
        meta_path = os.path.join(os.path.dirname(path), 'owner-map.meta.json')
        if os.path.islink(meta_path):
            raise Refused('owner map meta symlink refused')
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, 'r', encoding='utf-8') as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                raise Refused('owner map meta unparseable')
            as_of = _parse_iso_utc((meta or {}).get('as_of') if isinstance(meta, dict) else None)
            if as_of is None:
                raise Refused('owner map meta missing valid as_of')
            meta_age = now - as_of.timestamp()
            if meta_age > max_age_s:
                raise Refused('owner map meta stale (as_of age %.0fs > %.0fs)' % (meta_age, max_age_s))


def load_owner_map(path=None, max_age_s=None, now_ts=None):
    path = path or os.environ.get('POSTIZ_OWNER_MAP') or OWNER_MAP_DEFAULT
    if os.path.islink(path):
        raise Refused('owner map symlink refused')
    eff_max_age = _effective_max_age_s(max_age_s)
    try:
        with open(path, 'r', encoding='utf-8') as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raise Refused('owner map missing or unparseable')
    _check_freshness(path, eff_max_age, now_ts=now_ts)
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


def _content_hash(payload):
    blob = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()


def _extract_provenance_stamps(payload, content_tenant=None):
    stamps = []
    if content_tenant is not None:
        stamps.append(('content_tenant', content_tenant))
    if isinstance(payload, dict):
        for k in ('tenant', 'content_tenant', 'source_tenant'):
            if k in payload and payload[k] is not None:
                stamps.append((k, payload[k]))
        prov = payload.get('provenance')
        if isinstance(prov, dict) and prov.get('tenant') is not None:
            stamps.append(('provenance.tenant', prov.get('tenant')))
        posts = payload.get('posts')
        if isinstance(posts, list):
            for idx, p in enumerate(posts):
                if isinstance(p, dict):
                    for k in ('tenant', 'content_tenant', 'source_tenant'):
                        if k in p and p[k] is not None:
                            stamps.append((f'posts[{idx}].{k}', p[k]))
                    pprov = p.get('provenance')
                    if isinstance(pprov, dict) and pprov.get('tenant') is not None:
                        stamps.append((f'posts[{idx}].provenance.tenant', pprov.get('tenant')))
    return stamps


def _strip_internal_stamps(payload):
    if not isinstance(payload, dict):
        return payload
    cleaned = {k: v for k, v in payload.items() if k not in _INTERNAL_STAMP_KEYS}
    if isinstance(cleaned.get('posts'), list):
        new_posts = []
        for p in cleaned['posts']:
            if isinstance(p, dict):
                new_posts.append({k: v for k, v in p.items() if k not in _INTERNAL_STAMP_KEYS})
            else:
                new_posts.append(p)
        cleaned['posts'] = new_posts
    return cleaned


class PostizProxy:
    def __init__(
        self,
        base_url,
        api_key,
        owner_map_path=None,
        timeout=15,
        *,
        global_off_path=None,
        tenant_off_dir=None,
        audit_log_path=None,
        max_age_s=None,
        require_provenance=None,
    ):
        self.base = base_url.rstrip('/')
        self._key = api_key
        self._map_path = owner_map_path
        self.timeout = timeout
        self._global_off_path = global_off_path
        self._tenant_off_dir = tenant_off_dir
        self._audit_log_path = audit_log_path
        self._max_age_s = max_age_s
        self._require_provenance = require_provenance

    # --- kill switches --------------------------------------------------
    def _effective_global_off_path(self):
        return self._global_off_path or os.environ.get('POSTIZ_PROXY_OFF_PATH') or GLOBAL_OFF_DEFAULT

    def _effective_tenant_off_dir(self):
        if self._tenant_off_dir:
            return self._tenant_off_dir
        env_dir = os.environ.get('POSTIZ_OFF_DIR')
        if env_dir:
            return env_dir
        return os.path.dirname(self._effective_global_off_path()) or 'data/postiz'

    def _check_kill_switches(self, tenant=None):
        if _is_truthy(os.environ.get('POSTIZ_PROXY_OFF')):
            raise Refused('postiz proxy disabled by env POSTIZ_PROXY_OFF')
        gpath = self._effective_global_off_path()
        if gpath and os.path.exists(gpath):
            raise Refused('postiz proxy disabled by global kill switch (%s)' % gpath)
        if isinstance(tenant, str) and tenant:
            env_key = 'POSTIZ_PROXY_OFF_' + re.sub(r'[^A-Za-z0-9]+', '_', tenant).upper()
            if _is_truthy(os.environ.get(env_key)):
                raise Refused('postiz proxy disabled for tenant %s by env %s' % (tenant, env_key))
            if _TENANT_SLUG_RE.match(tenant):
                tpath = os.path.join(self._effective_tenant_off_dir(), '%s.off' % tenant)
                if os.path.exists(tpath):
                    raise Refused('postiz proxy disabled for tenant %s by kill switch (%s)' % (tenant, tpath))

    # --- audit log ------------------------------------------------------
    def _audit(self, *, op, tenant, channel_ids, content_hash, result, reason='', post_type='', approved=False):
        path = self._audit_log_path or os.environ.get('POSTIZ_AUDIT_LOG') or ''
        if not path:
            return
        row = {
            'ts': _utcnow_iso(),
            'op': op,
            'tenant': tenant if isinstance(tenant, str) else '',
            'channel_ids': list(channel_ids or []),
            'content_hash': content_hash or '',
            'post_type': str(post_type or ''),
            'approved': bool(approved),
            'result': result,
            'reason': str(reason or '')[:240],
        }
        try:
            parent = os.path.dirname(os.path.abspath(path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(row, sort_keys=True) + '\n')
        except OSError:
            pass

    # --- wall -----------------------------------------------------------
    def _allowed(self, tenant):
        m = load_owner_map(self._map_path, max_age_s=self._max_age_s)  # re-read each call: fail closed
        if not isinstance(tenant, str) or tenant not in m:
            raise Refused('unknown tenant')
        return m[tenant]

    def _assert(self, tenant, channel_id):
        if channel_id not in self._allowed(tenant):
            raise Refused('channel not owned by tenant')

    # --- upstream -------------------------------------------------------
    def _call(self, method, path, body=None, *, tenant=None):
        m_upper = str(method or '').upper()
        if m_upper in ('POST', 'DELETE'):
            self._check_kill_switches(tenant=tenant)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=m_upper,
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
        rows = self._call('GET', '/integrations', tenant=tenant)
        return [r for r in (rows or []) if isinstance(r, dict) and r.get('id') in allowed]

    def list_posts(self, tenant, query=''):
        allowed = self._allowed(tenant)
        res = self._call('GET', '/posts' + (('?' + query) if query else ''), tenant=tenant)
        posts = res.get('posts') if isinstance(res, dict) else None
        return [p for p in (posts or [])
                if isinstance(p, dict) and (p.get('integration') or {}).get('id') in allowed]

    def create_post(self, tenant, payload, approved=False, *, content_tenant=None, require_provenance=None):
        chash = _content_hash(payload) if isinstance(payload, dict) else ''
        ptype = str((payload or {}).get('type') or '') if isinstance(payload, dict) else ''
        req_cids = []
        if isinstance(payload, dict) and isinstance(payload.get('posts'), list):
            for p in payload['posts']:
                cid = (p.get('integration') or {}).get('id') if isinstance(p, dict) else None
                if isinstance(cid, str) and cid:
                    req_cids.append(cid)
        try:
            allowed = self._allowed(tenant)
            posts = payload.get('posts') if isinstance(payload, dict) else None
            if not posts or not isinstance(posts, list):
                raise Refused('no posts in payload')

            # Content-provenance guard (host 435 d): server-bound tenant must match every stamp
            stamps = _extract_provenance_stamps(payload, content_tenant=content_tenant)
            need_prov = (
                bool(require_provenance)
                if require_provenance is not None
                else (
                    bool(self._require_provenance)
                    if self._require_provenance is not None
                    else _is_truthy(os.environ.get('POSTIZ_REQUIRE_PROVENANCE'))
                )
            )
            if need_prov and not stamps:
                raise Refused('missing content provenance tenant stamp')
            for field_name, stamp_val in stamps:
                if not isinstance(stamp_val, str) or stamp_val.strip() != tenant:
                    raise Refused('content provenance tenant mismatch (%s)' % field_name)

            # Post-time channel binding after resolution (host 435 b)
            for p in posts:
                cid = (p.get('integration') or {}).get('id') if isinstance(p, dict) else None
                if not isinstance(cid, str) or cid not in allowed:
                    raise Refused('channel not owned by tenant')

            # Draft-only unless explicit approval bridge record (host 435 c / 437 i)
            if payload.get('type') not in _SAFE_TYPES and not approved:
                raise Refused('publish needs an approval record')

            clean_payload = _strip_internal_stamps(payload)
            res = self._call('POST', '/posts', clean_payload, tenant=tenant)
        except Refused as exc:
            self._audit(
                op='create_post', tenant=tenant, channel_ids=req_cids,
                content_hash=chash, post_type=ptype, approved=approved,
                result='refused', reason=str(exc),
            )
            raise
        except Upstream as exc:
            self._audit(
                op='create_post', tenant=tenant, channel_ids=req_cids,
                content_hash=chash, post_type=ptype, approved=approved,
                result='upstream_error', reason=str(exc),
            )
            raise
        self._audit(
            op='create_post', tenant=tenant, channel_ids=req_cids,
            content_hash=chash, post_type=ptype, approved=approved,
            result='ok', reason='created',
        )
        return res

    def delete_post(self, tenant, group):
        chash = _content_hash({'group': group})
        owners = []
        try:
            allowed = self._allowed(tenant)
            res = self._call('GET', '/posts', tenant=tenant)
            for p in (res.get('posts') if isinstance(res, dict) else None) or []:
                if isinstance(p, dict) and p.get('group') == group:
                    owners.append((p.get('integration') or {}).get('id'))
            # unknown post = refuse, not 404; a group spanning channels needs ALL owned
            if not owners or any(o not in allowed for o in owners):
                raise Refused('post not owned by tenant')
            out = self._call('DELETE', '/posts/%s' % urllib.request.quote(group, safe=''), tenant=tenant)
        except Refused as exc:
            self._audit(
                op='delete_post', tenant=tenant, channel_ids=[o for o in owners if o],
                content_hash=chash, result='refused', reason=str(exc),
            )
            raise
        except Upstream as exc:
            self._audit(
                op='delete_post', tenant=tenant, channel_ids=[o for o in owners if o],
                content_hash=chash, result='upstream_error', reason=str(exc),
            )
            raise
        self._audit(
            op='delete_post', tenant=tenant, channel_ids=[o for o in owners if o],
            content_hash=chash, result='ok', reason='deleted',
        )
        return out

    def upload(self, tenant, channel_id, filename, data_b64):
        chash = _content_hash({'channel_id': channel_id, 'filename': filename, 'len': len(data_b64 or '')})
        try:
            self._assert(tenant, channel_id)
            out = self._call('POST', '/upload', {'filename': filename, 'data': data_b64}, tenant=tenant)
        except Refused as exc:
            self._audit(
                op='upload', tenant=tenant, channel_ids=[channel_id] if channel_id else [],
                content_hash=chash, result='refused', reason=str(exc),
            )
            raise
        except Upstream as exc:
            self._audit(
                op='upload', tenant=tenant, channel_ids=[channel_id] if channel_id else [],
                content_hash=chash, result='upstream_error', reason=str(exc),
            )
            raise
        self._audit(
            op='upload', tenant=tenant, channel_ids=[channel_id] if channel_id else [],
            content_hash=chash, result='ok', reason='uploaded',
        )
        return out


def load_social_channels_slice(db_dir, tenant, *, max_age_s=None):
    """Read a tenant's db/feed-inbound/social-channels.json via Anchored (O_NOFOLLOW).

    Returns (status, channels, error) where status is:
      - 'ok'      valid, fresh feed-inbound/1 slice for ``tenant`` (channels may be empty)
      - 'missing' slice file does not exist
      - 'refused' symlink, unreadable, invalid JSON/schema, stale, or cross-tenant mismatch
    """
    from services.safe_open import Anchored, UnsafePath

    try:
        anc = Anchored(db_dir, 'feed-inbound/social-channels.json')
        raw_text = anc.read_text(encoding='utf-8')
        st_mtime = os.lstat(anc.path).st_mtime
    except FileNotFoundError:
        return 'missing', [], None
    except (UnsafePath, OSError) as exc:
        return 'refused', [], f'social channels slice refused: {exc}'

    if max_age_s is None:
        raw_age = os.getenv('POSTIZ_SLICE_MAX_AGE_S')
        if raw_age is None or not str(raw_age).strip():
            eff_max_age = float(DEFAULT_MAX_AGE_S)
        else:
            try:
                eff_max_age = float(raw_age)
            except ValueError:
                return 'refused', [], 'invalid POSTIZ_SLICE_MAX_AGE_S'
    else:
        eff_max_age = float(max_age_s)

    now_ts = time.time()
    if eff_max_age > 0 and (now_ts - st_mtime) > eff_max_age:
        return 'refused', [], 'social channels slice stale (mtime exceeded max age)'

    try:
        raw = json.loads(raw_text)
    except ValueError:
        return 'refused', [], 'social channels slice is not valid JSON'
    if not isinstance(raw, dict):
        return 'refused', [], 'social channels slice must be a JSON object'
    if raw.get('schema') != 'feed-inbound/1':
        return 'refused', [], f"unsupported social channels slice schema: {raw.get('schema')!r}"
    if raw.get('tenant') != tenant:
        return 'refused', [], 'social channels slice tenant mismatch'

    as_of_raw = raw.get('as_of')
    if as_of_raw is not None and eff_max_age > 0:
        as_of_dt = _parse_iso_utc(as_of_raw)
        if as_of_dt is None:
            return 'refused', [], 'social channels slice unparseable as_of'
        if (now_ts - as_of_dt.timestamp()) > eff_max_age:
            return 'refused', [], 'social channels slice stale (as_of exceeded max age)'

    entries = raw.get('channels')
    if not isinstance(entries, list):
        return 'refused', [], 'social channels slice channels must be a list'

    channels = []
    seen = set()
    for entry in entries:
        if isinstance(entry, str):
            cid = entry.strip()
            if not cid or cid in seen:
                continue
            seen.add(cid)
            channels.append({
                'id': cid,
                'name': 'Social account',
                'platform': 'social',
                'handle': '',
                'status': 'connected',
            })
        elif isinstance(entry, dict):
            raw_id = entry.get('id')
            if not isinstance(raw_id, str) or not raw_id.strip():
                continue
            cid = raw_id.strip()
            if cid in seen:
                continue
            seen.add(cid)
            platform = str(entry.get('platform') or entry.get('providerIdentifier') or entry.get('type') or 'social').strip() or 'social'
            handle = str(entry.get('handle') or entry.get('profile') or '').strip()
            raw_name = str(entry.get('name') or '').strip()
            fallback_name = f'{platform.replace("_", " ").capitalize()} account' if platform else 'Social account'
            channels.append({
                'id': cid,
                'name': raw_name or handle or fallback_name,
                'platform': platform,
                'handle': handle,
                'status': str(entry.get('status') or ('disconnected' if entry.get('disabled') else 'connected')),
            })
    return 'ok', channels, None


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

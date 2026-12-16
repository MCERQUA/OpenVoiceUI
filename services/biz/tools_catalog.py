"""services/biz/tools_catalog.py — unified per-tenant Tools & Canvas Pages catalog + owner-only mutations.

Merges three live sources for THIS container's tenant only:
  1. Live no-follow scan of the tenant's canvas-pages directory (services.safe_open.scandir_beneath)
     so newly written pages and dot-filenames (e.g. report.v2.html) are never missed.
  2. Live canvas-manifest.json metadata (display_name, description, category, tags, starred,
     is_public, is_locked, created, modified, access_count, icon).
  3. Live non-archived app_pages rows in business.db (label, section, kind, order, icon, updated_at).

Security invariants:
  * Tenant-scoped only (uses this container's CANVAS_PAGES_DIR / CANVAS_MANIFEST_PATH / BizStore).
  * Every filesystem access goes through services.safe_open (O_NOFOLLOW; symlinks and traversal refused).
  * Mutations (visibility, star, archive) are owner-only (enforced by routes/biz.py; never X-Agent-Key).
  * Locked pages (is_locked != False; absent key fails closed as locked) return 403 on visibility & archive.
  * 30-second public-toggle cooldown (both post-creation and post-visibility-change) returns 429 + retry_after.
  * Archive is ALWAYS non-destructive (.html -> .bak[.N] via Anchored.rename; never unlink/delete).
"""
from __future__ import annotations

import json
import logging
import math
import re
import stat as _stat
from datetime import datetime, timezone
from pathlib import Path

from services.biz.pages import FILE_RE
from services.biz.schema import SchemaError
from services.safe_open import Anchored, UnsafePath, lstat_beneath, scandir_beneath

logger = logging.getLogger(__name__)

PUBLIC_TOGGLE_COOLDOWN_S = 30.0
_SLUG_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,140}$')


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _parse_iso(raw: str | None) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    try:
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _newest_iso(*vals: str | None) -> str | None:
    best_dt = None
    for v in vals:
        dt = _parse_iso(v)
        if dt is not None and (best_dt is None or dt > best_dt):
            best_dt = dt
    return _iso_utc(best_dt) if best_dt is not None else None


def normalize_slug(raw: str) -> tuple[str, str]:
    """Validate and normalize a tool slug into (slug, filename).

    Allows dots inside the stem (e.g. 'report.v2') while rejecting traversal ('..'),
    path separators, NUL bytes, and leading dots.
    """
    if not isinstance(raw, str):
        raise SchemaError(400, 'invalid_slug', 'Tool slug must be a string')
    s = raw.strip()
    if s.endswith('.html') and len(s) > 5:
        s = s[:-5]
    if not s or '..' in s or '/' in s or '\\' in s or '\x00' in s or not _SLUG_RE.match(s):
        raise SchemaError(400, 'invalid_slug', 'Invalid tool slug: use letters, digits, ".", "-" or "_" only')
    return s, f'{s}.html'


def _humanize_slug(slug: str) -> str:
    return re.sub(r'[-_]+', ' ', slug).strip().title() or slug


def _scan_canvas_html(canvas_dir: Path, rel_dir: str = '') -> dict[str, dict]:
    """No-follow scan of regular .html files inside this tenant's canvas pages dir."""
    try:
        entries = scandir_beneath(canvas_dir, rel_dir)
    except (OSError, UnsafePath):
        return {}
    found: dict[str, dict] = {}
    for name, st in entries:
        if not _stat.S_ISREG(st.st_mode):
            continue
        if not name.endswith('.html') or name.startswith('.'):
            continue
        slug = name[:-5]
        if '..' in slug or not _SLUG_RE.match(slug):
            continue
        mtime_iso = _iso_utc(datetime.fromtimestamp(st.st_mtime, tz=timezone.utc))
        ctime_iso = _iso_utc(datetime.fromtimestamp(st.st_ctime, tz=timezone.utc))
        found[slug] = {
            'slug': slug,
            'filename': name,
            'mtime': mtime_iso,
            'ctime': ctime_iso,
            'size': st.st_size,
        }
    return found


def _read_manifest_safe(manifest_path: Path) -> dict:
    """Read canvas-manifest.json without following symlinks."""
    if manifest_path.is_symlink():
        raise SchemaError(500, 'manifest_unsafe', 'Canvas manifest is a symlink and cannot be read')
    if not manifest_path.exists():
        return {'version': 1, 'categories': {}, 'pages': {}, 'uncategorized': [], 'recently_viewed': []}
    try:
        raw = Anchored(manifest_path.parent, manifest_path.name).read_text(
            encoding='utf-8', max_bytes=16 * 1024 * 1024
        )
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {'version': 1, 'categories': {}, 'pages': {}, 'uncategorized': [], 'recently_viewed': []}
        data.setdefault('pages', {})
        data.setdefault('categories', {})
        data.setdefault('uncategorized', [])
        data.setdefault('recently_viewed', [])
        return data
    except UnsafePath:
        raise SchemaError(500, 'manifest_unsafe', 'Canvas manifest path is unsafe')
    except (OSError, ValueError) as exc:
        logger.warning('tools_catalog: could not parse manifest: %s', exc)
        return {'version': 1, 'categories': {}, 'pages': {}, 'uncategorized': [], 'recently_viewed': []}


def _save_manifest_safe(canvas_mod, manifest: dict) -> None:
    """Persist manifest through canvas.save_canvas_manifest (symlink-checked, lock held by caller)."""
    mpath = Path(canvas_mod.CANVAS_MANIFEST_PATH)
    if mpath.is_symlink():
        raise SchemaError(500, 'manifest_unsafe', 'Canvas manifest is a symlink and cannot be written')
    mpath.parent.mkdir(parents=True, exist_ok=True)
    if not canvas_mod.save_canvas_manifest(manifest):
        raise SchemaError(500, 'manifest_write_failed', 'Failed to save canvas manifest')


def _manifest_pages_by_slug(manifest: dict) -> dict[str, dict]:
    """Index manifest pages by stem, preserving stem-first precedence over legacy '<stem>.html' keys."""
    raw_pages = manifest.get('pages') if isinstance(manifest.get('pages'), dict) else {}
    by_slug: dict[str, dict] = {}
    for key, val in raw_pages.items():
        if not isinstance(key, str) or not isinstance(val, dict):
            continue
        stem = key[:-5] if key.endswith('.html') and len(key) > 5 else key
        if stem in by_slug and key.endswith('.html'):
            continue
        by_slug[stem] = val
    return by_slug


def _is_entry_locked(mf_entry: dict | None) -> bool:
    """Fail-closed lock check matching routes/canvas.py:
    - Existing manifest entry with absent is_locked -> True (fail closed).
    - Existing manifest entry with is_locked is False -> False.
    - Newly discovered file not yet in manifest (mf_entry is None) -> False.
    """
    if mf_entry is None:
        return False
    return mf_entry.get('is_locked', True) is not False


def _merge_entry(slug: str, disk: dict, mf: dict | None, app_page: dict | None, *, url_prefix: str) -> dict:
    filename = disk['filename']
    mf_name = (mf or {}).get('display_name') or (mf or {}).get('title')
    ap_name = (app_page or {}).get('label')
    raw_display = (
        mf_name.strip() if isinstance(mf_name, str) and mf_name.strip()
        else (ap_name.strip() if isinstance(ap_name, str) and ap_name.strip() else '')
    )
    has_display_name = bool(raw_display)
    display_name = raw_display or _humanize_slug(slug)

    desc = (mf or {}).get('description')
    description = desc.strip() if isinstance(desc, str) else ''

    mf_cat = (mf or {}).get('category')
    ap_sec = (app_page or {}).get('section')
    category = (
        mf_cat.strip() if isinstance(mf_cat, str) and mf_cat.strip()
        else (ap_sec.strip() if isinstance(ap_sec, str) and ap_sec.strip() else 'uncategorized')
    )
    section = ap_sec if isinstance(ap_sec, str) and ap_sec.strip() else category
    kind = (app_page or {}).get('kind') or 'page'

    tags_raw = (mf or {}).get('tags')
    tags = [str(t).strip() for t in tags_raw if isinstance(t, str) and t.strip()] if isinstance(tags_raw, list) else []

    is_public = bool((mf or {}).get('is_public') is True)
    is_locked = _is_entry_locked(mf)
    starred = bool((mf or {}).get('starred') is True)

    updated_at = _newest_iso(
        (mf or {}).get('modified'),
        (app_page or {}).get('updated_at'),
        disk.get('mtime'),
    ) or disk['mtime']
    created_at = (
        (mf or {}).get('created')
        or (app_page or {}).get('created_at')
        or disk.get('ctime')
        or disk['mtime']
    )

    if mf is not None and app_page is not None:
        source = 'both'
    elif mf is not None:
        source = 'manifest'
    elif app_page is not None:
        source = 'app_pages'
    else:
        source = 'disk'

    raw_access = (mf or {}).get('access_count')
    access_count = int(raw_access) if isinstance(raw_access, int) and not isinstance(raw_access, bool) and raw_access >= 0 else 0

    raw_icon = (app_page or {}).get('icon') or (mf or {}).get('icon')
    icon = raw_icon if isinstance(raw_icon, str) and raw_icon.strip() else None

    order = (app_page or {}).get('order')
    if not isinstance(order, int) or isinstance(order, bool):
        order = 100

    return {
        'id': slug,
        'slug': slug,
        'file': filename,
        'filename': filename,
        'url': f'{url_prefix}{filename}',
        'display_name': display_name,
        'label': display_name[:60],
        'has_display_name': has_display_name,
        'description': description,
        'category': category,
        'section': section,
        'kind': kind,
        'tags': tags,
        'is_public': is_public,
        'is_locked': is_locked,
        'starred': starred,
        'updated_at': updated_at,
        'modified': updated_at,
        'created_at': created_at,
        'created': created_at,
        'access_count': access_count,
        'icon': icon,
        'order': order,
        'exists': True,
        'registered': app_page is not None,
        'source': source,
    }


def build_catalog(store, *, canvas_dir: Path, manifest_path: Path | None, sandbox: str | None = None) -> dict:
    """Build the merged live catalog of tools & canvas pages for this tenant (or sandbox)."""
    rel_dir = f'sandbox/{sandbox}' if sandbox else ''
    url_prefix = f'/pages/sandbox/{sandbox}/' if sandbox else '/pages/'

    disk_files = _scan_canvas_html(canvas_dir, rel_dir)
    manifest = _read_manifest_safe(manifest_path) if (manifest_path is not None and not sandbox) else {'pages': {}, 'categories': {}}
    mf_by_slug = _manifest_pages_by_slug(manifest)

    app_pages_list = store.pages_list(archived=False)
    ap_by_slug = {p['id']: p for p in app_pages_list if isinstance(p, dict) and isinstance(p.get('id'), str)}

    items: list[dict] = []
    for slug, disk in disk_files.items():
        items.append(_merge_entry(slug, disk, mf_by_slug.get(slug), ap_by_slug.get(slug), url_prefix=url_prefix))

    items.sort(key=lambda x: (not x['starred'], x['order'], x['display_name'].lower(), x['slug']))

    cat_counts: dict[str, int] = {}
    public_count = 0
    starred_count = 0
    registered_count = 0
    for it in items:
        cat_counts[it['category']] = cat_counts.get(it['category'], 0) + 1
        if it['is_public']:
            public_count += 1
        if it['starred']:
            starred_count += 1
        if it['registered']:
            registered_count += 1

    categories = [
        {'id': cid, 'label': cid.replace('-', ' ').replace('_', ' ').title(), 'count': cnt}
        for cid, cnt in sorted(cat_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    return {
        'pages': items,
        'count': len(items),
        'categories': categories,
        'counts': {
            'total': len(items),
            'public_count': public_count,
            'starred': starred_count,
            'registered': registered_count,
        },
    }


def _ensure_manifest_entry_locked(manifest: dict, slug: str, filename: str, canvas_dir: Path) -> tuple[dict, str, dict]:
    """Locate or discover a regular .html page under canvas_dir. Caller holds canvas._manifest_lock."""
    st = lstat_beneath(canvas_dir, filename)
    if st is None:
        raise SchemaError(404, 'not_found', 'No such canvas page on disk', slug=slug)
    if not _stat.S_ISREG(st.st_mode):
        raise SchemaError(409, 'unsafe_path', 'Page path is not a regular file (symlink or directory refused)', slug=slug)

    pages = manifest.setdefault('pages', {})
    # Stem-first resolution (matches routes/canvas.py)
    key = slug if slug in pages else (filename if filename in pages else None)
    if key is not None:
        entry = pages[key]
        if key != slug:
            pages[slug] = entry
            pages.pop(key, None)
            key = slug
        entry.setdefault('filename', filename)
        return entry, key, {
            'slug': slug, 'filename': filename,
            'mtime': _iso_utc(datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)),
            'ctime': _iso_utc(datetime.fromtimestamp(st.st_ctime, tz=timezone.utc)),
            'size': st.st_size,
        }

    # Newly written file not yet in manifest: discover as private + unlocked (matching canvas sync)
    mtime_iso = _iso_utc(datetime.fromtimestamp(st.st_mtime, tz=timezone.utc))
    ctime_iso = _iso_utc(datetime.fromtimestamp(st.st_ctime, tz=timezone.utc))
    entry = {
        'filename': filename,
        'display_name': _humanize_slug(slug),
        'description': '',
        'category': 'uncategorized',
        'tags': [],
        'created': ctime_iso,
        'modified': mtime_iso,
        'starred': False,
        'is_public': False,
        'is_locked': False,
        'access_count': 0,
    }
    pages[slug] = entry
    return entry, slug, {'slug': slug, 'filename': filename, 'mtime': mtime_iso, 'ctime': ctime_iso, 'size': st.st_size}


def _check_public_cooldown(entry: dict, now: datetime) -> tuple[float, float] | None:
    """Return (age_seconds, retry_after_seconds) if within the 30s cooldown, else None.

    Checks both page creation age and last visibility-toggle timestamp.
    Fails closed (409) if an existing timestamp cannot be parsed.
    """
    for field, err_code in (('created', 'created_unverifiable'), ('visibility_changed_at', 'cooldown_unverifiable')):
        raw = entry.get(field)
        if not raw:
            continue
        dt = _parse_iso(raw)
        if dt is None:
            raise SchemaError(409, err_code, f'Cannot verify {field} timestamp; refusing to make public')
        age = (now - dt).total_seconds()
        if age < PUBLIC_TOGGLE_COOLDOWN_S:
            retry = max(1, int(math.ceil(PUBLIC_TOGGLE_COOLDOWN_S - age)))
            return round(max(0.0, age), 1), float(retry)
    return None


def set_tool_visibility(store, slug_raw: str, is_public, *, by: str, now: datetime | None = None) -> tuple[dict, int, dict]:
    """Toggle a page's is_public flag (owner-only). Returns (payload, status_code, extra_headers)."""
    if not isinstance(is_public, bool):
        raise SchemaError(400, 'invalid_type', 'is_public must be a JSON boolean (true/false)', field='is_public')
    slug, filename = normalize_slug(slug_raw)
    import routes.canvas as canvas
    canvas_dir = Path(canvas.CANVAS_PAGES_DIR)
    manifest_path = Path(canvas.CANVAS_MANIFEST_PATH)
    now = now or _now_utc()

    with canvas._manifest_lock:
        manifest = _read_manifest_safe(manifest_path)
        entry, key, disk = _ensure_manifest_entry_locked(manifest, slug, filename, canvas_dir)
        if _is_entry_locked(entry):
            raise SchemaError(
                403,
                'page_locked',
                'This page is locked and its visibility cannot be changed here.',
                slug=slug,
                is_locked=True,
            )
        if is_public is True:
            hit = _check_public_cooldown(entry, now)
            if hit is not None:
                age_s, retry_s = hit
                return (
                    {
                        'error': 'Cannot make a page public within 30 seconds of creation or a recent visibility change. Wait a moment and try again.',
                        'code': 'publish_cooldown',
                        'slug': slug,
                        'age_seconds': age_s,
                        'retry_after': int(retry_s),
                        'retry_after_seconds': retry_s,
                    },
                    429,
                    {'Retry-After': str(int(retry_s))},
                )
        prev = bool(entry.get('is_public') is True)
        entry['is_public'] = is_public
        if prev != is_public or is_public is True:
            entry['visibility_changed_at'] = _iso_utc(now)
        _save_manifest_safe(canvas, manifest)

    ap = None
    try:
        if FILE_RE.match(filename):
            ap = store.page_get(slug)
            if ap.get('archived_at'):
                ap = None
    except SchemaError:
        ap = None

    merged = _merge_entry(slug, disk, entry, ap, url_prefix='/pages/')
    return (
        {
            'ok': True,
            'slug': slug,
            'is_public': merged['is_public'],
            'is_locked': merged['is_locked'],
            'updated_by': by,
            'page': merged,
        },
        200,
        {},
    )


def set_tool_star(store, slug_raw: str, starred, *, by: str) -> dict:
    """Toggle a page's starred flag (owner-only)."""
    if not isinstance(starred, bool):
        raise SchemaError(400, 'invalid_type', 'starred must be a JSON boolean (true/false)', field='starred')
    slug, filename = normalize_slug(slug_raw)
    import routes.canvas as canvas
    canvas_dir = Path(canvas.CANVAS_PAGES_DIR)
    manifest_path = Path(canvas.CANVAS_MANIFEST_PATH)

    with canvas._manifest_lock:
        manifest = _read_manifest_safe(manifest_path)
        entry, _key, disk = _ensure_manifest_entry_locked(manifest, slug, filename, canvas_dir)
        entry['starred'] = starred
        _save_manifest_safe(canvas, manifest)

    ap = None
    try:
        if FILE_RE.match(filename):
            ap = store.page_get(slug)
            if ap.get('archived_at'):
                ap = None
    except SchemaError:
        ap = None

    merged = _merge_entry(slug, disk, entry, ap, url_prefix='/pages/')
    return {
        'ok': True,
        'slug': slug,
        'starred': merged['starred'],
        'updated_by': by,
        'page': merged,
    }


def archive_tool(store, slug_raw: str, *, by: str) -> dict:
    """Non-destructively archive a canvas page (renames .html to .bak[.N] on disk) and remove it from active catalog.

    NEVER hard-deletes a file; there is no in-app restore route (recovery is a manual .bak rename on disk).
    Locked pages return 403.
    """
    slug, filename = normalize_slug(slug_raw)
    import routes.canvas as canvas
    canvas_dir = Path(canvas.CANVAS_PAGES_DIR)
    manifest_path = Path(canvas.CANVAS_MANIFEST_PATH)

    with canvas._manifest_lock:
        manifest = _read_manifest_safe(manifest_path)
        entry, key, _disk = _ensure_manifest_entry_locked(manifest, slug, filename, canvas_dir)
        if _is_entry_locked(entry):
            raise SchemaError(
                403,
                'page_locked',
                'This page is locked and cannot be archived.',
                slug=slug,
                is_locked=True,
            )

        # Non-destructive .html -> .bak[.N] rename (no-follow via Anchored.rename)
        bak_name = f'{slug}.bak'
        counter = 1
        while lstat_beneath(canvas_dir, bak_name) is not None:
            bak_name = f'{slug}.bak.{counter}'
            counter += 1
        try:
            Anchored(canvas_dir, filename).rename(bak_name)
        except UnsafePath:
            raise SchemaError(409, 'unsafe_path', 'Refusing to archive non-regular or symlinked page file', slug=slug)
        except OSError as exc:
            raise SchemaError(500, 'archive_failed', f'Could not archive page file: {exc}', slug=slug)

        # Remove from manifest active lists
        pages = manifest.setdefault('pages', {})
        pages.pop(key, None)
        pages.pop(filename, None)
        for cat in (manifest.get('categories') or {}).values():
            if isinstance(cat, dict) and isinstance(cat.get('pages'), list):
                cat['pages'] = [p for p in cat['pages'] if p not in (slug, filename)]
        for list_name in ('uncategorized', 'recently_viewed'):
            lst = manifest.get(list_name)
            if isinstance(lst, list):
                manifest[list_name] = [p for p in lst if p not in (slug, filename)]

        _save_manifest_safe(canvas, manifest)

    # Also mark archived in app_pages if registered (never deletes the row)
    app_archived = False
    if FILE_RE.match(filename):
        try:
            store.page_set_archived(slug, True, by=by, agent=False)
            app_archived = True
        except SchemaError as exc:
            if exc.code != 'not_found':
                logger.warning('tools_catalog: app_pages archive skipped for %s: %s', slug, exc.message)

    return {
        'ok': True,
        'status': 'archived',
        'slug': slug,
        'file': filename,
        'archived_as': bak_name,
        'archived_bak': True,
        'note': 'Renamed to .bak on disk; not deleted.',
        'app_page_archived': app_archived,
        'archived_by': by,
    }

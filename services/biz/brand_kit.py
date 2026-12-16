"""services/biz/brand_kit.py — read-only per-tenant Brand Kit reader & classifier.

Serves GET /api/biz/v1/brand-kit (host ruling 2026-12-09-763, PR 2).

Security & honesty guarantees:
  * Read-only: never mutates files in uploads/ (except optional best-effort
    metering append to .api-usage.jsonl, which never breaks requests).
  * Tenant identity comes ONLY from server-side JAMBOT_TENANT. Never accepts a
    caller-supplied tenant parameter.
  * Path-traversal & symlink guard: every directory and file visited has its
    os.path.realpath() verified to stay strictly inside the canonical uploads/
    root. Any '..', null byte, or symlink pointing outside uploads/ is blocked.
  * Hidden dotfiles/dirs (e.g. .metered-spend.jsonl, .api-usage.jsonl,
    .booking-secrets, .booking-config.json) and secret-shaped config files are
    never listed.
  * All classification (logos, colors/palette, docs, other, completeness,
    checklist, empty state) lives here in the common backend — the UI only
    renders.
  * Empty or missing uploads/ returns HTTP 200 with connected=True, empty=True,
    and clean empty arrays — never 404 or 500.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from services.paths import UPLOADS_DIR
from services.safe_open import Anchored

logger = logging.getLogger(__name__)

_TENANT_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
_HEX_RE = re.compile(r'^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$')

_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.svg', '.gif', '.avif', '.ico'}
_VECTOR_EXTS = {'.svg', '.eps', '.ai'}
_DOC_EXTS = {'.pdf', '.md', '.markdown', '.txt', '.doc', '.docx', '.rtf', '.odt', '.pptx', '.key', '.pages'}

_LOGO_NAME_RE = re.compile(
    r'(?:^|[^a-z0-9])(logo|logos|wordmark|brandmark|logomark|favicon|emblem|monogram)(?:[^a-z0-9]|$)',
    re.IGNORECASE,
)
_LOGO_DIR_NAMES = {'logo', 'logos', 'brand-logos', 'brand_logos'}

# Filenames that must never be surfaced in a brand-kit listing.
_BLOCKED_FILENAMES = {
    'booking-config.json',
    '.booking-config.json',
    '.booking-webhook-secret',
    '.metered-spend.jsonl',
    '.api-usage.jsonl',
}
_SECRET_NAME_RE = re.compile(
    r'(?:secret|credential|password|passwd|private[_-]?key|api[_-]?key|token|\.env)',
    re.IGNORECASE,
)
_METADATA_FILENAMES = {'brand-kit.json', 'colors.json', 'palette.json'}
_INTERNAL_BACKUP_RE = re.compile(
    r'(?:\.original|\.bak(?:[-_.][a-z0-9]+)?|\.old(?:[-_.][a-z0-9]+)?|\.tmp|\.swp)$',
    re.IGNORECASE,
)
_SIDECAR_SUFFIX = '.social.json'
_RAW_UUID_RE = re.compile(
    r'^[0-9a-f]{8}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{12}(?:[\s_-]+[0-9a-f]{6,12})?$',
    re.IGNORECASE,
)
_RAW_HEX_RE = re.compile(r'^[0-9a-f]{16,64}$', re.IGNORECASE)
_RAW_NUMERIC_OR_TS_RE = re.compile(
    r'^(?:\d+(?:[\s_t:-]+\d+)*(?:[\s_-]+[a-z])?|20\d{6}t\d{6}|(?:img|dsc|pxl|vid|mov)[\s_-]*\d+)$',
    re.IGNORECASE,
)
_LEADING_UUID_RE = re.compile(
    r'^[0-9a-f]{8}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{4}[\s_-]?[0-9a-f]{12}[\s_-]*',
    re.IGNORECASE,
)
_MEDIA_EXT_STRIP_RE = re.compile(
    r'\.(?:png|jpe?g|webp|gif|svg|avif|ico|heic|heif|mov|mp4|webm|m4v|avi|mkv|mp3|wav|m4a|pdf|docx?|txt|md|original)$',
    re.IGNORECASE,
)

MAX_WALK_DEPTH = 6
MAX_FILES_SCANNED = 500
MAX_ITEMS_PER_BUCKET = 200
MAX_METADATA_BYTES = 256 * 1024

EMPTY_MESSAGE = (
    'Nothing uploaded yet. Add logos, brand colours, or brand guidelines to your '
    'uploads folder to build your brand kit.'
)


def resolve_server_tenant() -> str | None:
    """Return validated server-side JAMBOT_TENANT, or None if missing/invalid."""
    raw = (os.environ.get('JAMBOT_TENANT') or '').strip()
    if not raw or not _TENANT_RE.fullmatch(raw):
        return None
    return raw


def _is_within_root(root_real: str, candidate_path: str) -> tuple[bool, str]:
    """Verify os.path.realpath(candidate_path) stays strictly inside root_real."""
    if '\x00' in candidate_path:
        return False, ''
    # Reject explicit '..' segments in the un-normalized path as defense in depth.
    parts = Path(candidate_path).parts
    if '..' in parts:
        return False, ''
    try:
        real = os.path.realpath(candidate_path)
    except OSError:
        return False, ''
    if '\x00' in real:
        return False, ''
    try:
        common = os.path.commonpath([root_real, real])
    except ValueError:
        return False, ''
    if common != root_real:
        return False, ''
    return True, real


def _human_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f'{num_bytes} B'
    kb = num_bytes / 1024.0
    if kb < 1024:
        return f'{kb:.1f} KB'
    mb = kb / 1024.0
    if mb < 1024:
        return f'{mb:.1f} MB'
    return f'{mb / 1024.0:.1f} GB'


def _pretty_name(filename: str) -> str:
    stem = Path(filename).stem
    # Strip trailing __<6-12 hex> upload hash suffix if present
    stem = re.sub(r'__[0-9a-fA-F]{6,12}$', '', stem)
    # Strip leading UUID prefix if glued onto a human name (e.g. "<uuid>segment_video_2")
    stripped = _LEADING_UUID_RE.sub('', stem)
    if stripped.strip():
        stem = stripped
    cleaned = re.sub(r'[_-]+', ' ', stem).strip()
    return cleaned or filename


def _is_internal_backup(name: str) -> bool:
    return bool(name and _INTERNAL_BACKUP_RE.search(name))


def _is_raw_hash_stem(raw: str) -> bool:
    s = (raw or '').strip()
    if not s:
        return True
    no_ext = _MEDIA_EXT_STRIP_RE.sub('', _MEDIA_EXT_STRIP_RE.sub('', s)).strip()
    if not no_ext:
        return True
    compact = re.sub(r'[\s_-]+', '', no_ext)
    if _RAW_HEX_RE.fullmatch(compact):
        return True
    if _RAW_UUID_RE.fullmatch(no_ext):
        return True
    if _RAW_NUMERIC_OR_TS_RE.fullmatch(no_ext):
        return True
    tokens = [t for t in re.split(r'[\s_-]+', no_ext) if t]
    if len(tokens) >= 2:
        hex_tokens = [t for t in tokens if re.fullmatch(r'[0-9a-f]{4,}', t, re.IGNORECASE)]
        if len(hex_tokens) == len(tokens) and sum(len(t) for t in hex_tokens) >= 16:
            return True
    return False


def _read_social_sidecar(root_real: str, dirpath: str, fname: str, tenant: str) -> dict[str, Any] | None:
    """Read optional sibling .social.json metadata strictly inside root_real for THIS tenant."""
    candidates = [
        os.path.join(dirpath, f'.{fname}{_SIDECAR_SUFFIX}'),
        os.path.join(dirpath, f'{fname}{_SIDECAR_SUFFIX}'),
        os.path.join(dirpath, f'{Path(fname).stem}{_SIDECAR_SUFFIX}'),
    ]
    for cand in candidates:
        if not os.path.exists(cand) or os.path.islink(cand):
            continue
        ok, real = _is_within_root(root_real, cand)
        if not ok or real == root_real or not os.path.isfile(real):
            continue
        try:
            if os.stat(real).st_size > MAX_METADATA_BYTES:
                continue
            with Anchored(Path(root_real), Path(real)).open('r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        sidecar_tenant = data.get('tenant')
        if isinstance(sidecar_tenant, str) and sidecar_tenant.strip() and sidecar_tenant.strip() != tenant:
            continue
        return data
    return None


def _human_asset_name(
    filename: str,
    *,
    category: str,
    kind: str,
    ext: str,
    mtime: float,
    sidecar: dict[str, Any] | None,
) -> tuple[str, bool]:
    """Return (owner-friendly title, has_human_name). Never returns raw hex/UUID hashes."""
    if isinstance(sidecar, dict):
        for key in ('title', 'headline', 'label'):
            val = sidecar.get(key)
            if isinstance(val, str) and val.strip() and not _is_raw_hash_stem(val.strip()):
                return val.strip()[:80], True
        cap = sidecar.get('caption')
        if isinstance(cap, str) and cap.strip():
            first_line = cap.strip().splitlines()[0].strip()
            if first_line and not _is_raw_hash_stem(first_line):
                return first_line[:80], True

    pretty = _pretty_name(filename)
    if pretty and not _is_raw_hash_stem(pretty):
        return pretty, True

    e = (ext or '').lower()
    k = (kind or '').lower()
    if category == 'logo':
        base = 'Brand logo'
    elif k == 'video' or e in ('.mp4', '.mov', '.webm', '.m4v', '.avi', '.mkv'):
        base = 'Uploaded video'
    elif k == 'image' or e in _IMAGE_EXTS or e in ('.heic', '.heif'):
        base = 'Uploaded photo'
    elif k == 'audio' or e in ('.mp3', '.wav', '.ogg', '.m4a', '.flac'):
        base = 'Audio track'
    elif category == 'doc':
        base = 'Uploaded document'
    else:
        base = 'Uploaded file'

    try:
        dt = datetime.fromtimestamp(mtime, tz=timezone.utc)
        date_str = f"{dt.strftime('%b')} {dt.day}"
        return f'{base} · {date_str}', False
    except (OSError, OverflowError, ValueError):
        return base, False


def _doc_icon_and_kind(ext: str) -> tuple[str, str]:
    e = ext.lower()
    if e == '.pdf':
        return 'picture_as_pdf', 'PDF'
    if e in ('.md', '.markdown', '.txt', '.rtf'):
        return 'description', e.lstrip('.').upper()
    if e in ('.doc', '.docx', '.odt', '.pages'):
        return 'article', e.lstrip('.').upper()
    if e in ('.pptx', '.key'):
        return 'slideshow', e.lstrip('.').upper()
    return 'description', e.lstrip('.').upper() or 'DOC'


def _other_kind(ext: str) -> str:
    e = ext.lower()
    if e in _IMAGE_EXTS:
        return 'image'
    if e in ('.mp4', '.mov', '.webm', '.avi', '.mkv'):
        return 'video'
    if e in ('.mp3', '.wav', '.ogg', '.m4a', '.flac'):
        return 'audio'
    if e in ('.zip', '.tar', '.gz', '.7z'):
        return 'archive'
    return e.lstrip('.') or 'file'


def _is_hidden_or_secret(name: str) -> bool:
    if not name or name.startswith('.'):
        return True
    low = name.lower()
    if low in _BLOCKED_FILENAMES:
        return True
    if _SECRET_NAME_RE.search(low):
        return True
    return False


def _normalize_color(item: Any) -> dict[str, str] | None:
    if isinstance(item, str):
        hx = item.strip()
        if _HEX_RE.fullmatch(hx):
            return {'name': hx.upper(), 'hex': hx.upper(), 'role': 'brand', 'usage': ''}
        return None
    if not isinstance(item, dict):
        return None
    hx = str(item.get('hex') or item.get('value') or item.get('color') or '').strip()
    if not _HEX_RE.fullmatch(hx):
        return None
    name = str(item.get('name') or item.get('label') or hx.upper()).strip()[:80]
    role = str(item.get('role') or 'brand').strip()[:40]
    usage = str(item.get('usage') or item.get('note') or '').strip()[:160]
    return {'name': name, 'hex': hx.upper(), 'role': role, 'usage': usage}


def _load_metadata(root_real: str) -> dict[str, Any]:
    """Read optional brand-kit.json / colors.json / palette.json strictly inside root_real."""
    merged: dict[str, Any] = {'colors': [], 'fonts': [], 'voice': {}, 'logo_paths': set()}
    candidates = [
        os.path.join(root_real, 'brand-kit.json'),
        os.path.join(root_real, 'brand', 'brand-kit.json'),
        os.path.join(root_real, 'colors.json'),
        os.path.join(root_real, 'palette.json'),
    ]
    seen_hex: set[str] = set()
    for cand in candidates:
        if not os.path.exists(cand) or os.path.islink(cand):
            continue
        ok, real = _is_within_root(root_real, cand)
        if not ok or real == root_real or not os.path.isfile(real):
            continue
        try:
            st = os.stat(real)
            if st.st_size > MAX_METADATA_BYTES:
                continue
            with Anchored(Path(root_real), Path(real)).open('r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            continue

        raw_colors: list[Any] = []
        if isinstance(data, list):
            raw_colors = data
        elif isinstance(data, dict):
            if isinstance(data.get('colors'), list):
                raw_colors.extend(data['colors'])
            if isinstance(data.get('palette'), list):
                raw_colors.extend(data['palette'])
            if isinstance(data.get('fonts'), list) and not merged['fonts']:
                for ft in data['fonts'][:20]:
                    if isinstance(ft, dict) and ft.get('name'):
                        merged['fonts'].append({
                            'role': str(ft.get('role') or 'Body')[:40],
                            'name': str(ft.get('name'))[:80],
                            'stack': str(ft.get('stack') or ft.get('name'))[:120],
                            'weight': int(ft.get('weight') or 400),
                            'specimen': str(ft.get('specimen') or 'Aa Bb Cc 123')[:120],
                            'note': str(ft.get('note') or '')[:160],
                        })
            if isinstance(data.get('voice'), dict) and not merged['voice']:
                v = data['voice']
                merged['voice'] = {
                    'traits': [str(t)[:40] for t in (v.get('traits') or [])[:12] if isinstance(t, str)],
                    'like': str(v.get('like') or '')[:400],
                    'avoid': str(v.get('avoid') or '')[:400],
                    'messaging': [
                        {'label': str(m.get('label') or 'Message')[:60], 'text': str(m.get('text') or '')[:500]}
                        for m in (v.get('messaging') or [])[:12]
                        if isinstance(m, dict) and m.get('text')
                    ],
                }
            if isinstance(data.get('logos'), list):
                for lp in data['logos']:
                    if isinstance(lp, str) and lp.strip():
                        merged['logo_paths'].add(lp.strip().lstrip('/'))
                    elif isinstance(lp, dict) and isinstance(lp.get('path'), str):
                        merged['logo_paths'].add(lp['path'].strip().lstrip('/'))

        for item in raw_colors:
            c = _normalize_color(item)
            if c and c['hex'] not in seen_hex:
                seen_hex.add(c['hex'])
                merged['colors'].append(c)

    return merged


def _load_company_brand(store: Any, tenant: str) -> dict[str, Any]:
    """Read brand colors, fonts, and voice from THIS tenant's business.db company record (read-only)."""
    out: dict[str, Any] = {'colors': [], 'fonts': [], 'voice': {}}
    if store is None or getattr(store, 'tenant', None) != tenant:
        return out
    try:
        page = store.list('company', limit=1)
    except Exception:
        return out
    recs = page.get('records') if isinstance(page, dict) else None
    if not recs or not isinstance(recs, list):
        return out
    data = recs[0].get('data') if isinstance(recs[0], dict) else None
    if not isinstance(data, dict):
        return out
    brand = data.get('brand') if isinstance(data.get('brand'), dict) else {}

    seen_hex: set[str] = set()
    raw_colors: list[Any] = []
    for key in ('colors', 'palette'):
        if isinstance(brand.get(key), list):
            raw_colors.extend(brand[key])
    for role_key, label in (('primary', 'Primary'), ('secondary', 'Secondary'), ('accent', 'Accent')):
        val = brand.get(role_key)
        if isinstance(val, str) and _HEX_RE.fullmatch(val.strip()):
            raw_colors.append({'name': label, 'hex': val.strip(), 'role': role_key, 'usage': ''})
    for item in raw_colors:
        c = _normalize_color(item)
        if c and c['hex'] not in seen_hex:
            seen_hex.add(c['hex'])
            out['colors'].append(c)

    if isinstance(brand.get('fonts'), list):
        for ft in brand['fonts'][:20]:
            if isinstance(ft, dict) and ft.get('name'):
                out['fonts'].append({
                    'role': str(ft.get('role') or 'Body')[:40],
                    'name': str(ft.get('name'))[:80],
                    'stack': str(ft.get('stack') or ft.get('name'))[:120],
                    'weight': int(ft.get('weight') or 400),
                    'specimen': str(ft.get('specimen') or 'Aa Bb Cc 123')[:120],
                    'note': str(ft.get('note') or '')[:160],
                })

    v = brand.get('voice') if isinstance(brand.get('voice'), dict) else {}
    voice_out: dict[str, Any] = {}
    traits = [str(t)[:40] for t in (v.get('traits') or [])[:12] if isinstance(t, str) and t.strip()]
    like_txt = str(v.get('like') or v.get('tone') or '').strip()[:400]
    avoid_txt = str(v.get('avoid') or '').strip()[:400]
    messaging: list[dict[str, str]] = [
        {'label': str(m.get('label') or 'Message')[:60], 'text': str(m.get('text') or '')[:500]}
        for m in (v.get('messaging') or [])[:12]
        if isinstance(m, dict) and str(m.get('text') or '').strip()
    ]
    tagline = str(brand.get('tagline') or v.get('tagline') or '').strip()[:300]
    story = str(brand.get('story') or v.get('story') or '').strip()[:500]
    if tagline and not any(m['label'].lower() == 'tagline' for m in messaging):
        messaging.insert(0, {'label': 'Tagline', 'text': tagline})
    if story and not any(m['label'].lower() == 'story' for m in messaging):
        messaging.append({'label': 'Brand story', 'text': story})
    if traits or like_txt or avoid_txt or messaging:
        voice_out = {
            'traits': traits,
            'like': like_txt,
            'avoid': avoid_txt,
            'messaging': messaging,
        }
    out['voice'] = voice_out
    return out


def build_brand_kit(
    tenant: str,
    uploads_dir: Path | str | None = None,
    store: Any = None,
) -> dict[str, Any]:
    """Scan tenant's uploads/ root and business.db company.brand (read-only) and return structured brand-kit payload."""
    base_dir = Path(uploads_dir) if uploads_dir is not None else UPLOADS_DIR
    logos: list[dict[str, Any]] = []
    docs: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    colors: list[dict[str, str]] = []
    fonts: list[dict[str, Any]] = []
    voice: dict[str, Any] = {}
    blocked_unsafe = 0
    truncated = False

    if base_dir.exists() and base_dir.is_dir():
        root_real = os.path.realpath(str(base_dir))
        meta = _load_metadata(root_real)
        colors = meta['colors']
        fonts = meta['fonts']
        voice = meta['voice']
        explicit_logos: set[str] = meta['logo_paths']

        scanned = 0
        for dirpath, dirnames, filenames in os.walk(root_real, topdown=True, followlinks=False):
            # Depth & root containment check on current dir
            ok_dir, real_dir = _is_within_root(root_real, dirpath)
            if not ok_dir:
                dirnames[:] = []
                blocked_unsafe += 1
                continue

            rel_dir = os.path.relpath(real_dir, root_real)
            depth = 0 if rel_dir == '.' else len(Path(rel_dir).parts)
            if depth >= MAX_WALK_DEPTH:
                dirnames[:] = []
            else:
                safe_dirs: list[str] = []
                for d in sorted(dirnames):
                    if _is_hidden_or_secret(d):
                        continue
                    full_d = os.path.join(dirpath, d)
                    if os.path.islink(full_d):
                        ok_sub, _ = _is_within_root(root_real, full_d)
                        if not ok_sub:
                            blocked_unsafe += 1
                        # Never descend into symlinks (prevents cycles and escapes)
                        continue
                    ok_sub, _ = _is_within_root(root_real, full_d)
                    if not ok_sub:
                        blocked_unsafe += 1
                        continue
                    safe_dirs.append(d)
                dirnames[:] = safe_dirs

            dir_parts_lower = {p.lower() for p in Path(rel_dir).parts} if rel_dir != '.' else set()
            in_logo_dir = bool(dir_parts_lower & _LOGO_DIR_NAMES)

            ordered_files = sorted(
                filenames,
                key=lambda fn: (_is_raw_hash_stem(_pretty_name(fn)), fn),
            )
            for fname in ordered_files:
                if scanned >= MAX_FILES_SCANNED:
                    truncated = True
                    break
                if _is_hidden_or_secret(fname):
                    continue
                if fname.lower() in _METADATA_FILENAMES or fname.lower().endswith(_SIDECAR_SUFFIX):
                    continue
                if _is_internal_backup(fname):
                    continue

                full_f = os.path.join(dirpath, fname)
                ok_f, real_f = _is_within_root(root_real, full_f)
                if not ok_f or real_f == root_real:
                    blocked_unsafe += 1
                    continue
                # Even for symlinks, if target is outside root_real it was already blocked above;
                # skip symlinks whose target does not exist or is not a regular file.
                if not os.path.isfile(real_f):
                    continue

                try:
                    st = os.stat(real_f)
                except OSError:
                    continue

                rel_path = os.path.relpath(real_f, root_real).replace(os.sep, '/')
                if rel_path.startswith('..') or '\x00' in rel_path:
                    blocked_unsafe += 1
                    continue

                scanned += 1
                ext = Path(fname).suffix.lower()
                mod_iso = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                url = f'/uploads/{rel_path}'

                is_logo = (
                    rel_path in explicit_logos
                    or fname in explicit_logos
                    or (in_logo_dir and (ext in _IMAGE_EXTS or ext in _VECTOR_EXTS))
                    or ((ext in _IMAGE_EXTS or ext in _VECTOR_EXTS) and bool(_LOGO_NAME_RE.search(fname)))
                )
                sidecar = _read_social_sidecar(root_real, dirpath, fname, tenant)

                if is_logo:
                    if len(logos) < MAX_ITEMS_PER_BUCKET:
                        fmt = ext.lstrip('.').upper() or 'IMAGE'
                        display_name, has_human = _human_asset_name(
                            fname, category='logo', kind='image', ext=ext, mtime=st.st_mtime, sidecar=sidecar
                        )
                        logos.append({
                            'id': rel_path,
                            'name': display_name,
                            'has_human_name': has_human,
                            'filename': fname,
                            'path': rel_path,
                            'format': fmt,
                            'formats': [fmt],
                            'ext': ext,
                            'size_bytes': st.st_size,
                            'size_label': _human_size(st.st_size),
                            'modified_at': mod_iso,
                            'url': url,
                        })
                elif ext in _DOC_EXTS:
                    if len(docs) < MAX_ITEMS_PER_BUCKET:
                        icon_name, kind_label = _doc_icon_and_kind(ext)
                        display_name, has_human = _human_asset_name(
                            fname, category='doc', kind=kind_label, ext=ext, mtime=st.st_mtime, sidecar=sidecar
                        )
                        docs.append({
                            'id': rel_path,
                            'name': display_name,
                            'has_human_name': has_human,
                            'filename': fname,
                            'path': rel_path,
                            'kind': kind_label,
                            'ext': ext,
                            'icon': icon_name,
                            'size_bytes': st.st_size,
                            'size_label': _human_size(st.st_size),
                            'modified_at': mod_iso,
                            'url': url,
                        })
                else:
                    if len(other) < MAX_ITEMS_PER_BUCKET:
                        kind_val = _other_kind(ext)
                        display_name, has_human = _human_asset_name(
                            fname, category='other', kind=kind_val, ext=ext, mtime=st.st_mtime, sidecar=sidecar
                        )
                        other.append({
                            'id': rel_path,
                            'name': display_name,
                            'has_human_name': has_human,
                            'filename': fname,
                            'path': rel_path,
                            'kind': kind_val,
                            'ext': ext,
                            'size_bytes': st.st_size,
                            'size_label': _human_size(st.st_size),
                            'modified_at': mod_iso,
                            'url': url,
                        })

            if truncated:
                break

        logos.sort(key=lambda item: (not item.get('has_human_name', True), item['path']))
        docs.sort(key=lambda item: (not item.get('has_human_name', True), item['path']))
        other.sort(key=lambda item: (not item.get('has_human_name', True), item['path']))

    if store is not None:
        db_brand = _load_company_brand(store, tenant)
        seen_hex = {c['hex'] for c in colors if isinstance(c, dict) and c.get('hex')}
        for c in db_brand['colors']:
            if c['hex'] not in seen_hex:
                seen_hex.add(c['hex'])
                colors.append(c)
        if not fonts and db_brand['fonts']:
            fonts = db_brand['fonts']
        if db_brand['voice']:
            if not voice:
                voice = db_brand['voice']
            else:
                if not voice.get('traits') and db_brand['voice'].get('traits'):
                    voice['traits'] = db_brand['voice']['traits']
                if not voice.get('like') and db_brand['voice'].get('like'):
                    voice['like'] = db_brand['voice']['like']
                if not voice.get('avoid') and db_brand['voice'].get('avoid'):
                    voice['avoid'] = db_brand['voice']['avoid']
                if db_brand['voice'].get('messaging'):
                    existing_labels = {
                        str(m.get('label') or '').lower()
                        for m in (voice.get('messaging') or [])
                        if isinstance(m, dict)
                    }
                    voice.setdefault('messaging', [])
                    for m in db_brand['voice']['messaging']:
                        if m['label'].lower() not in existing_labels:
                            voice['messaging'].append(m)

    checklist = [
        {
            'key': 'logos',
            'label': 'Logos',
            'ok': len(logos) > 0,
            'note': f'{len(logos)} logo file{"s" if len(logos) != 1 else ""}' if logos else 'No logos uploaded yet',
        },
        {
            'key': 'colors',
            'label': 'Brand colours',
            'ok': len(colors) > 0,
            'note': f'{len(colors)} colour{"s" if len(colors) != 1 else ""} defined' if colors else 'No colour palette set yet',
        },
        {
            'key': 'docs',
            'label': 'Brand documents',
            'ok': len(docs) > 0,
            'note': f'{len(docs)} document{"s" if len(docs) != 1 else ""}' if docs else 'No guidelines or docs uploaded yet',
        },
        {
            'key': 'other',
            'label': 'Other assets',
            'ok': len(other) > 0,
            'note': f'{len(other)} asset{"s" if len(other) != 1 else ""}' if other else 'No other assets uploaded yet',
        },
    ]
    completeness = round(100 * sum(1 for c in checklist if c['ok']) / len(checklist))
    total_assets = len(logos) + len(docs) + len(other)
    is_empty = (total_assets == 0 and len(colors) == 0 and len(fonts) == 0 and not voice)

    return {
        'tenant': tenant,
        'connected': True,
        'empty': is_empty,
        'empty_message': EMPTY_MESSAGE if is_empty else None,
        'completeness': completeness,
        'checklist': checklist,
        'summary': {
            'logos': len(logos),
            'colors': len(colors),
            'docs': len(docs),
            'other': len(other),
            'total_assets': total_assets,
            'truncated': truncated,
        },
        'logos': logos,
        'colors': colors,
        'palette': colors,
        'docs': docs,
        'other': other,
        'fonts': fonts,
        'voice': voice,
    }


def record_brand_kit_usage(
    *,
    tenant: str | None,
    caller: str,
    outcome: str,
    rc: int,
    dur_ms: int,
    uploads_dir: Path | str | None = None,
    usage_log_path: Path | str | None = None,
    ref: str | None = None,
) -> None:
    """Append one per-tenant metering record (api-menu-catalog.md contract).

    Never raises: a broken logger must never break the request.
    Never logs request bodies, keys, or PII.
    """
    try:
        base_dir = Path(uploads_dir) if uploads_dir is not None else UPLOADS_DIR
        if usage_log_path is not None:
            log_path = Path(usage_log_path)
            log_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            if not base_dir.exists() or not base_dir.is_dir():
                return
            log_path = base_dir / '.api-usage.jsonl'

        # Verify target log path is not a symlink escaping its parent directory
        if log_path.is_symlink():
            logger.warning('brand_kit metering: refusing to append to symlink %s', log_path)
            return

        row = {
            'ts': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'api': 'brand-kit',
            'tool': 'GET /api/biz/v1/brand-kit',
            'caller': caller or 'unknown',
            'account': 'internal',
            'units': 1,
            'unit': 'call',
            'cost_est_usd': None,
            'outcome': outcome,
            'rc': int(rc),
            'dur_ms': max(0, int(dur_ms)),
            'tenant': tenant,
            'ref': ref or uuid.uuid4().hex[:12],
        }
        with Anchored(log_path.parent, log_path).open('a', encoding='utf-8') as f:
            f.write(json.dumps(row, separators=(',', ':')) + '\n')
    except Exception:  # noqa: BLE001 — metering must never break the endpoint
        logger.warning('brand_kit: failed to record usage row', exc_info=True)

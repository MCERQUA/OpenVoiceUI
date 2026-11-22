"""
Icon library & AI icon generation.

Static icons (shared system set — public read):
  GET /api/icons/library                        → list all Lucide icon names
  GET /api/icons/library/search?q=<term>        → search Lucide icons by name
  GET /api/icons/library/<name>.svg             → serve a Lucide SVG icon

Curated global icon library (shared system set ONLY — zero tenant data):
  GET /api/icons/global-library                 → list/search curated system icons,
                                                  built-in bare-key desktop icons, and Lucide SVGs
  GET /api/icons/global-library/image/<file>    → serve a curated or bare-key system SVG
                                                  (refuses per-tenant paths & traversals)

Generated icons (per-tenant, behind this tenant's own auth):
  POST /api/icons/generate                      → generate icon (FLUX.1-schnell; Gemini never generates images)
  GET  /api/icons/generated                     → list this tenant's generated icons
  GET  /api/icons/generated/<filename>          → serve this tenant's generated icon
"""

import os
import re
import io
import json
import base64
import hashlib
import mimetypes
import stat
import time
from pathlib import Path

import requests
from flask import Blueprint, jsonify, request, Response
from PIL import Image

from services.paths import RUNTIME_DIR
from services.safe_open import UnsafePath, read_beneath, open_beneath, write_beneath, lstat_beneath
from services.gemini_guard import GeminiGenerationBlocked, check_gemini_request, gemini_api_base

icons_bp = Blueprint('icons', __name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent

# ── Static icon library (Lucide SVGs, shared across all clients) ──
# LUCIDE_ICONS_DIR overrides; else <PLATFORM_CONFIG_DIR>/icons/lucide; unset = no library.
def _lucide_dir():
    v = os.getenv('LUCIDE_ICONS_DIR', '').strip()
    if v:
        return Path(v)
    from services.paths import platform_root
    root = platform_root()
    return (root / 'icons' / 'lucide') if root else Path('/nonexistent-ovu-lucide')


LUCIDE_DIR = _lucide_dir()

# ── Curated shared system icon set (NEVER scans the clients root or tenant dirs) ──
# Operator master copy (CURATED_ICONS_DIR env, else <PLATFORM_CONFIG_DIR>/templates/canvas-icons,
# used only when that dir is mounted) plus the copy bundled inside the OpenVoiceUI image, so
# every container serves the same curated set with no extra mount.
def _curated_master_dir():
    v = os.getenv('CURATED_ICONS_DIR', '').strip()
    if v:
        return Path(v)
    from services.paths import platform_root
    root = platform_root()
    return (root / 'templates' / 'canvas-icons') if root else Path('/nonexistent-ovu-curated-icons')


CURATED_ICONS_DIR = _curated_master_dir()
BUNDLED_CURATED_ICONS_DIR = _REPO_ROOT / 'static' / 'curated-icons'
DEFAULT_DESKTOP_HTML = _REPO_ROOT / 'default-pages' / 'desktop.html'

# ── Per-tenant generated icons (scoped strictly to THIS tenant's RUNTIME_DIR) ──
GENERATED_DIR = RUNTIME_DIR / 'icons' / 'generated'

_CURATED_FILENAME_RE = re.compile(r'^curated-[a-z0-9][a-z0-9-]{0,80}\.svg$')
_BARE_KEY_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')
_LUCIDE_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,80}$')
_GLOBAL_IMAGE_FILENAME_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,80}\.svg$')
_GENERATED_FILENAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.(png|jpg|jpeg|webp|svg)$')
_DESKTOP_ICONS_BLOCK_RE = re.compile(r'const\s+ICONS\s*=\s*\{(.*?)\n\};', re.S)
_DESKTOP_ICON_ENTRY_RE = re.compile(
    r"^\s*(?:'([a-z0-9][a-z0-9-]{0,63})'|([a-z0-9][a-z0-9-]{0,63}))\s*:\s*`(<svg\b.*?</svg>)`",
    re.M,
)

_global_icon_cache = {'built_at': 0.0, 'items': []}
_GLOBAL_ICON_CACHE_TTL = 60  # seconds
_bare_key_svg_cache = None


def _invalidate_icon_caches():
    """Clear in-memory icon caches (primarily for tests)."""
    global _icon_list_cache, _bare_key_svg_cache
    _icon_list_cache = None
    _bare_key_svg_cache = None
    _global_icon_cache['built_at'] = 0.0
    _global_icon_cache['items'] = []


def _curated_icon_dirs():
    """Return existing, non-symlink curated shared system icon directories in priority order."""
    dirs = []
    for d in (CURATED_ICONS_DIR, BUNDLED_CURATED_ICONS_DIR):
        try:
            if d and d.exists() and d.is_dir() and not d.is_symlink():
                dirs.append(d)
        except OSError:
            continue
    return dirs


def _read_curated_system_svg(filename: str):
    """Read a curated shared system SVG strictly from _curated_icon_dirs() (no-follow).

    Returns bytes if `filename` exists in the curated shared system set, None if absent.
    Raises UnsafePath if a symlink or non-regular file is encountered.
    Never touches any tenant's GENERATED_DIR.
    """
    if not filename or not _CURATED_FILENAME_RE.match(filename):
        return None
    for cdir in _curated_icon_dirs():
        try:
            return read_beneath(cdir, filename)
        except FileNotFoundError:
            continue
    return None


def is_curated_system_icon(filename: str) -> bool:
    """True iff `filename` is a regular non-symlink SVG in the curated shared system set."""
    if not filename or not _CURATED_FILENAME_RE.match(filename):
        return False
    for cdir in _curated_icon_dirs():
        st = lstat_beneath(cdir, filename)
        if st is not None and stat.S_ISREG(st.st_mode):
            return True
    return False


def _ensure_svg_xmlns(svg_text: str) -> str:
    """Standalone SVG files served as image/svg+xml need the SVG XML namespace."""
    if 'xmlns=' in svg_text[:120]:
        return svg_text
    return svg_text.replace('<svg', '<svg xmlns="http://www.w3.org/2000/svg"', 1)


def _load_bare_key_svgs():
    """Parse built-in bare-key SVGs from the read-only image copy of default-pages/desktop.html.

    Never reads any tenant's runtime canvas-pages/desktop.html.
    """
    global _bare_key_svg_cache
    if _bare_key_svg_cache is not None:
        return _bare_key_svg_cache

    svgs = {}
    try:
        if DEFAULT_DESKTOP_HTML.exists() and DEFAULT_DESKTOP_HTML.is_file() and not DEFAULT_DESKTOP_HTML.is_symlink():
            html = DEFAULT_DESKTOP_HTML.read_text(encoding='utf-8')
            block = _DESKTOP_ICONS_BLOCK_RE.search(html)
            if block:
                for m in _DESKTOP_ICON_ENTRY_RE.finditer(block.group(1)):
                    key = m.group(1) or m.group(2)
                    svg = m.group(3)
                    if key and _BARE_KEY_RE.match(key) and svg:
                        svgs[key] = _ensure_svg_xmlns(svg)
    except OSError:
        pass

    _bare_key_svg_cache = svgs
    return svgs


def _scan_global_icons():
    """Build the curated shared system icon catalog:
    1. Curated canvas-icons SVGs (CURATED_ICONS_DIR / bundled static/curated-icons)
    2. Built-in bare-key desktop SVGs (default-pages/desktop.html ICONS map)
    3. Shared Lucide SVGs (LUCIDE_DIR)

    NEVER scans the clients root or any tenant's generated-icons directory.
    """
    now = time.time()
    if now - _global_icon_cache['built_at'] < _GLOBAL_ICON_CACHE_TTL and _global_icon_cache['items']:
        return _global_icon_cache['items']

    curated_items = []
    seen_curated_keys = set()
    for cdir in _curated_icon_dirs():
        try:
            entries = sorted(cdir.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for svg_path in entries:
            fname = svg_path.name
            if not _CURATED_FILENAME_RE.match(fname):
                continue
            try:
                if svg_path.is_symlink() or not svg_path.is_file():
                    continue
            except OSError:
                continue
            key = fname[len('curated-'):-len('.svg')]
            if key in seen_curated_keys:
                continue
            seen_curated_keys.add(key)
            label = key.replace('-', ' ')
            curated_items.append({
                'tenant': 'system',
                'source': 'curated',
                'bare_key': key,
                'filename': fname,
                'name': key,
                'prompt': f'Curated system icon: {label}',
                'generated_at': '',
                'url': f'/api/icons/global-library/image/{fname}',
            })
    curated_items.sort(key=lambda i: i['name'])

    bare_items = []
    for key in sorted(_load_bare_key_svgs().keys()):
        if key in seen_curated_keys:
            continue
        label = key.replace('-', ' ')
        bare_items.append({
            'tenant': 'system',
            'source': 'bare',
            'bare_key': key,
            'filename': f'{key}.svg',
            'name': key,
            'prompt': f'Built-in desktop icon: {label}',
            'generated_at': '',
            'url': f'/api/icons/global-library/image/{key}.svg',
        })

    lucide_items = []
    for stem in _get_icon_list():
        label = stem.replace('-', ' ')
        lucide_items.append({
            'tenant': 'lucide',
            'source': 'lucide',
            'bare_key': '',
            'filename': f'{stem}.svg',
            'name': stem,
            'prompt': f'Lucide icon: {label}',
            'generated_at': '',
            'url': f'/api/icons/library/{stem}.svg',
        })

    items = curated_items + bare_items + lucide_items
    _global_icon_cache['items'] = items
    _global_icon_cache['built_at'] = now
    return items


def _score_icon_match(query, item):
    """Lightweight substring/word scoring over shared system icon names and descriptions."""
    q = query.lower().strip()
    name = (item.get('name') or '').lower().replace('-', ' ').replace('_', ' ')
    prompt = (item.get('prompt') or '').lower()

    if q == name or q == prompt:
        return 100
    score = 0
    if name and (q in name or name in q):
        score = max(score, 70 + min(len(name), 25))
    if prompt and (q in prompt or prompt in q):
        score = max(score, 65 + min(len(prompt), 25))
    for word in q.split():
        if len(word) > 3 and (word in name or word in prompt):
            score = max(score, 45 + len(word))
    return score


_SOURCE_PRIORITY = {'curated': 0, 'bare': 1, 'lucide': 2}


def search_global_icons(query, limit=10, min_score=0, source=None):
    """Search the curated shared system icon library (curated + bare keys + Lucide).

    Never reads or returns per-tenant generated icons.
    """
    items = _scan_global_icons()
    if source in _SOURCE_PRIORITY:
        items = [i for i in items if i.get('source') == source]
    if not query:
        return items[:limit]
    scored = []
    for item in items:
        s = _score_icon_match(query, item)
        if s >= min_score and (min_score > 0 or s > 0):
            scored.append({**item, 'score': s})
    scored.sort(key=lambda i: (-i['score'], _SOURCE_PRIORITY.get(i.get('source'), 9), i.get('name', '')))
    return scored[:limit]

# ── Provider config ──
# Icon provider = FLUX.1-schnell via HF/nscale (routes/image_gen.py _generate_huggingface).
# Gemini never generates images (operator rule 2026-11-22; services/gemini_guard.py), so
# the Gemini helper below is kept but unreachable.
ICON_HF_MODEL = 'black-forest-labs/FLUX.1-schnell'
GEMINI_API_KEY = os.getenv('GEMINI_API_KEY', '')
GEMINI_MODEL = 'gemini-2.5-flash-image'
GEMINI_URL = f'{gemini_api_base()}/models/{GEMINI_MODEL}:generateContent'

# Cache icon list (rebuilt on first request)
_icon_list_cache = None


def _get_icon_list():
    """Get sorted list of all Lucide icon names (regular non-symlink SVGs only)."""
    global _icon_list_cache
    if _icon_list_cache is None:
        if LUCIDE_DIR.exists() and LUCIDE_DIR.is_dir() and not LUCIDE_DIR.is_symlink():
            names = []
            for p in LUCIDE_DIR.glob('*.svg'):
                try:
                    if not p.is_symlink() and p.is_file() and _LUCIDE_NAME_RE.match(p.stem):
                        names.append(p.stem)
                except OSError:
                    continue
            _icon_list_cache = sorted(names)
        else:
            _icon_list_cache = []
    return _icon_list_cache


def _ensure_generated_dir():
    """Create per-user generated icons directory."""
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    return GENERATED_DIR


def _remove_background(image_bytes: bytes, tolerance: int = 60) -> bytes:
    """
    Remove solid-color background from a generated icon.

    Samples the entire border perimeter to find the dominant background color,
    then walks every pixel — any pixel within `tolerance` Euclidean distance
    (in RGB space) of the background color becomes fully transparent.
    Anti-aliased edge pixels get partial alpha.

    Returns PNG bytes with real alpha channel.
    """
    from collections import Counter

    img = Image.open(io.BytesIO(image_bytes)).convert('RGBA')
    pixels = img.load()
    w, h = img.size

    # Sample the entire border perimeter (inset 5px to avoid edge artifacts)
    inset = min(5, w // 20, h // 20)
    border_pixels = []
    # Top and bottom rows
    for x in range(inset, w - inset, max(1, w // 50)):
        border_pixels.append(pixels[x, inset])
        border_pixels.append(pixels[x, h - 1 - inset])
    # Left and right columns
    for y in range(inset, h - inset, max(1, h // 50)):
        border_pixels.append(pixels[inset, y])
        border_pixels.append(pixels[w - 1 - inset, y])

    # Bucket colors (round to nearest 20) and find the most common
    def _bucket(c):
        return (c[0] // 20 * 20, c[1] // 20 * 20, c[2] // 20 * 20)

    counts = Counter(_bucket(c) for c in border_pixels)
    bg_bucket = counts.most_common(1)[0][0]

    # Average the actual border values that fall in the winning bucket
    matching = [c for c in border_pixels if _bucket(c) == bg_bucket]
    bg_r = sum(c[0] for c in matching) // len(matching)
    bg_g = sum(c[1] for c in matching) // len(matching)
    bg_b = sum(c[2] for c in matching) // len(matching)

    # Walk every pixel and adjust alpha
    for y in range(h):
        for x in range(w):
            r, g, b, a = pixels[x, y]
            dist = ((r - bg_r) ** 2 + (g - bg_g) ** 2 + (b - bg_b) ** 2) ** 0.5
            if dist < tolerance * 0.5:
                # Clearly background — fully transparent
                pixels[x, y] = (r, g, b, 0)
            elif dist < tolerance:
                # Anti-alias zone — partial transparency
                alpha_ratio = (dist - tolerance * 0.5) / (tolerance * 0.5)
                new_alpha = int(a * alpha_ratio)
                pixels[x, y] = (r, g, b, new_alpha)
            # else: keep pixel as-is (part of the icon)

    buf = io.BytesIO()
    img.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════
#  STATIC ICON LIBRARY
# ══════════════════════════════════════════════════════════════

@icons_bp.route('/api/icons/library')
def list_icons():
    """List all available icon names."""
    icons = _get_icon_list()
    return jsonify({
        'count': len(icons),
        'icons': icons,
    })


@icons_bp.route('/api/icons/library/search')
def search_icons():
    """Search icons by name. ?q=folder&limit=20"""
    q = request.args.get('q', '').lower().strip()
    limit = min(int(request.args.get('limit', 50)), 200)

    if not q:
        return jsonify({'error': 'Missing ?q= parameter'}), 400

    icons = _get_icon_list()
    # Exact prefix matches first, then contains
    prefix = [n for n in icons if n.startswith(q)]
    contains = [n for n in icons if q in n and n not in prefix]
    results = (prefix + contains)[:limit]

    return jsonify({
        'query': q,
        'count': len(results),
        'icons': results,
    })


@icons_bp.route('/api/icons/library/<name>.svg')
def serve_icon(name):
    """Serve a Lucide SVG icon by name.

    NO-CACHE: see docs/jambot/no-cache-policy.md. Icons are user-visible
    surfaces that agents may swap or redirect. No browser cache anywhere on
    icons in this system, even for the "static" Lucide set.
    """
    safe = (name or '').lower()
    if not _LUCIDE_NAME_RE.match(safe):
        return Response('<!-- icon not found -->', status=404, mimetype='image/svg+xml')

    try:
        svg_bytes = read_beneath(LUCIDE_DIR, f'{safe}.svg')
    except UnsafePath:
        return Response('<!-- icon forbidden -->', status=403, mimetype='image/svg+xml')
    except FileNotFoundError:
        return Response('<!-- icon not found -->', status=404, mimetype='image/svg+xml')

    resp = Response(svg_bytes, mimetype='image/svg+xml')
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


# ══════════════════════════════════════════════════════════════
#  AI ICON GENERATION (Gemini)
# ══════════════════════════════════════════════════════════════

# Default style for generated icons — modern glassmorphic 3D, matching the
# rest of the desktop's move away from flat/retro toward an Apple-style look.
# Override per-call with the `style` param (e.g. retro/pixel-art for games).
DEFAULT_ICON_STYLE = (
    'modern 3D glassmorphic app icon, frosted translucent glass material, '
    'soft rounded squircle shape, subtle depth and drop shadow, vibrant '
    'gradient accent color, macOS Big Sur / visionOS app icon style'
)


class IconGenerationError(Exception):
    """Raised by generate_icon_image() on any failure — callers (HTTP route
    or internal auto-gen hook) decide how to surface it."""
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


# A fresh generation costs a real Gemini API call (and, per today's live
# testing, can hit per-minute rate limits) — reusing a close-enough existing
# icon from any tenant is free and instant. 78 is a deliberately high bar:
# icons are usually specific to one page's purpose, so only a near-identical
# prompt/name match should be reused rather than a loosely-related one.
ICON_REUSE_MIN_SCORE = 78


def _icon_provider():
    """Always 'hf'. There is deliberately no setting that selects Gemini."""
    return 'hf'


def _generate_icon_hf(full_prompt):
    """FLUX.1-schnell via HF/nscale. Returns (image_bytes, mime). The shared
    generator asserts the bytes are a real image before returning."""
    from routes import image_gen as _ig   # lazy: avoid an import cycle at blueprint load
    if not _ig.HF_TOKEN:
        raise IconGenerationError('HF_TOKEN not configured', status=500)
    try:
        imgs, _ = _ig._generate_huggingface(ICON_HF_MODEL, full_prompt, 'standard', '1:1')
    except requests.RequestException as e:
        raise IconGenerationError(f'HF image API error: {str(e)}', status=502)
    except ValueError as e:   # non-image body (see image_gen._assert_image_bytes)
        raise IconGenerationError(str(e), status=502)
    if not imgs:
        raise IconGenerationError('HF did not return an image', status=502)
    from services.metered_spend import log_spend
    log_spend('icons/generate', 'hf:' + ICON_HF_MODEL, cost_key='hf-inference')
    return base64.b64decode(imgs[0]['data']), imgs[0].get('mime_type', 'image/png')


def _generate_icon_gemini(full_prompt):
    """Old Gemini generateContent icon path — kept (never delete) but UNREACHABLE:
    gemini_guard refuses the image model and the IMAGE modality before any request."""
    payload = {
        'contents': [{'parts': [{'text': full_prompt}]}],
        'generationConfig': {
            'responseModalities': ['IMAGE', 'TEXT'],
        },
    }
    try:
        check_gemini_request(GEMINI_URL, payload)
    except GeminiGenerationBlocked as e:
        raise IconGenerationError(str(e), status=403)
    if not GEMINI_API_KEY:
        raise IconGenerationError('GEMINI_API_KEY not configured', status=500)

    # Call Gemini API
    try:
        resp = requests.post(
            f'{GEMINI_URL}?key={GEMINI_API_KEY}',
            json=payload,
            timeout=60,
        )
        resp.raise_for_status()
        result = resp.json()
        # Bill ONLY a successful (2xx) call. Logging before the POST counted every
        # 429 rejection as spend (Google does not bill 429s) — inflated the tally
        # ~35x during the auto-icon 429-storm (0 successes / 874 attempts, 2026-07-29).
        from services.metered_spend import log_spend
        log_spend('icons/generate', GEMINI_MODEL)
    except requests.RequestException as e:
        raise IconGenerationError(f'Gemini API error: {str(e)}', status=502)

    # Extract image from response
    image_data = None
    mime_type = 'image/png'
    try:
        for candidate in result.get('candidates', []):
            for part in candidate.get('content', {}).get('parts', []):
                if 'inlineData' in part:
                    image_data = base64.b64decode(part['inlineData']['data'])
                    mime_type = part['inlineData'].get('mimeType', 'image/png')
                    break
            if image_data:
                break
    except (KeyError, TypeError):
        pass

    if not image_data:
        raise IconGenerationError('Gemini did not return an image', status=502)
    return image_data, mime_type


def generate_icon_image(prompt, name=None, style=None, allow_reuse=True):
    """
    Core icon-generation logic — callable directly (used by the auto-gen
    hook in routes/canvas.py) or via the /api/icons/generate HTTP route.

    Checks the curated shared system icon library for a close-enough existing
    match BEFORE calling Gemini (see ICON_REUSE_MIN_SCORE) unless
    allow_reuse=False. Never reads or reuses another tenant's generated icons.
    Returns a dict: {url, name, filename, prompt, size, reused (bool),
    source_tenant (if reused)}.
    Raises IconGenerationError on any failure.
    """
    user_prompt = (prompt or '').strip()
    if not user_prompt:
        raise IconGenerationError('Missing prompt', status=400)

    if allow_reuse:
        matches = search_global_icons(user_prompt, limit=1, min_score=ICON_REUSE_MIN_SCORE)
        if matches:
            m = matches[0]
            return {
                'url': m['url'],
                'name': m['name'],
                'filename': m['filename'],
                'prompt': user_prompt,
                'size': 0,
                'reused': True,
                'source_tenant': m['tenant'],
                'matched_prompt': m.get('prompt', ''),
            }

    provider = _icon_provider()

    name_slug = (name or '').strip()
    style = (style or '').strip()

    # Build the generation prompt
    # NOTE: NEVER say "transparent background" — AI models render checkerboard patterns
    # instead of real alpha. Use a solid chroma-key color that we remove in post-processing.
    # The green bg is ALWAYS appended regardless of custom style — background removal depends on it.
    base_style = style or DEFAULT_ICON_STYLE
    # Strip any "transparent" from custom styles — it causes checkerboard
    base_style = base_style.replace('transparent background', 'solid background')
    style_instruction = f'{base_style}, solid bright green (#00FF00) background'

    full_prompt = (
        f'Generate a single app icon: {user_prompt}. '
        f'Style: {style_instruction}. '
        f'The icon should be simple, recognizable at 48x48 pixels, centered on the canvas, '
        f'with no text or labels. Square aspect ratio. Professional quality. '
        f'The background MUST be a flat solid bright green (#00FF00) with no gradients or patterns.'
    )

    # Generate filename
    if not name_slug:
        # Derive from prompt
        name_slug = re.sub(r'[^a-z0-9]+', '-', user_prompt.lower())[:40].strip('-')
    safe_name = re.sub(r'[^a-z0-9\-]', '', name_slug)
    if not safe_name:
        safe_name = 'icon-' + hashlib.md5(user_prompt.encode()).hexdigest()[:8]

    if provider == 'gemini':
        image_data, mime_type = _generate_icon_gemini(full_prompt)
    else:
        image_data, mime_type = _generate_icon_hf(full_prompt)

    # Remove background → real PNG alpha transparency
    # Save original as backup first, then process
    try:
        image_data = _remove_background(image_data)
        mime_type = 'image/png'  # always PNG after background removal
    except Exception:
        pass  # if removal fails, keep the original image

    # Always PNG after processing (background removal outputs PNG)
    ext = '.png'

    # Save to server immediately (NEVER lose generated content)
    out_dir = _ensure_generated_dir()
    filename = f'{safe_name}{ext}'
    out_path = out_dir / filename

    # Don't overwrite — add timestamp suffix
    if out_path.exists():
        filename = f'{safe_name}-{int(time.time())}{ext}'
        out_path = out_dir / filename

    out_path.write_bytes(image_data)

    # Save metadata alongside
    meta_path = out_dir / f'{filename}.meta.json'
    meta_path.write_text(json.dumps({
        'prompt': user_prompt,
        'full_prompt': full_prompt,
        'style': style_instruction,
        'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'size': len(image_data),
        'mime': mime_type,
    }, indent=2))

    return {
        'url': f'/api/icons/generated/{filename}',
        'name': safe_name,
        'filename': filename,
        'prompt': user_prompt,
        'size': len(image_data),
    }


@icons_bp.route('/api/icons/generate', methods=['POST'])
def generate_icon():
    """
    Generate a custom icon (FLUX.1-schnell on HF by default; see _icon_provider).

    POST body:
      { "prompt": "description of icon",
        "name": "optional-filename-slug",
        "style": "optional style override" }

    Returns:
      { "url": "/api/icons/generated/my-icon.png",
        "name": "my-icon",
        "prompt": "..." }
    """
    data = request.get_json(silent=True) or {}
    try:
        result = generate_icon_image(
            data.get('prompt', ''), name=data.get('name', ''), style=data.get('style', ''),
        )
    except IconGenerationError as e:
        return jsonify({'error': str(e)}), e.status
    return jsonify(result)


# ══════════════════════════════════════════════════════════════
#  GENERATED ICONS — LIST & SERVE
# ══════════════════════════════════════════════════════════════

@icons_bp.route('/api/icons/generated')
def list_generated():
    """List user's generated icons."""
    out_dir = _ensure_generated_dir()
    icons = []
    for p in sorted(out_dir.iterdir(), key=lambda x: x.lstat().st_mtime, reverse=True):
        if p.is_symlink() or not p.is_file():
            continue
        if p.suffix in ('.png', '.jpg', '.jpeg', '.webp') and not p.name.endswith('.meta.json'):
            meta = {}
            meta_path = out_dir / f'{p.name}.meta.json'
            if meta_path.exists():
                try:
                    meta = json.loads(meta_path.read_text())
                except Exception:
                    pass
            icons.append({
                'name': p.stem,
                'filename': p.name,
                'url': f'/api/icons/generated/{p.name}',
                'size': p.stat().st_size,
                'prompt': meta.get('prompt', ''),
                'generated_at': meta.get('generated_at', ''),
            })
    return jsonify({'count': len(icons), 'icons': icons})


@icons_bp.route('/api/icons/generated/<filename>')
def serve_generated(filename):
    """Serve one of THIS tenant's generated icons — desktop-size THUMBNAIL by default.

    Behind this tenant's own auth (not in _PUBLIC_READ_PREFIXES). Strictly confined
    to GENERATED_DIR via no-follow safe_open (refuses symlinks, '..' and non-regular
    files). NO-CACHE stays (see docs/jambot/no-cache-policy.md). ?full=1 → original.
    """
    if (
        not filename
        or '..' in filename
        or '/' in filename
        or '\\' in filename
        or not _GENERATED_FILENAME_RE.match(filename)
    ):
        return jsonify({'error': 'Not found'}), 404

    # Legacy tenant desktop manifests reference curated shared system icons as
    # /api/icons/generated/curated-<slug>.svg. Serve verified curated system icons
    # strictly from _curated_icon_dirs() (never tenant GENERATED_DIR).
    if _CURATED_FILENAME_RE.match(filename):
        try:
            curated_bytes = _read_curated_system_svg(filename)
        except UnsafePath:
            return jsonify({'error': 'Forbidden'}), 403
        if curated_bytes is not None:
            resp = Response(curated_bytes, mimetype='image/svg+xml')
            resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
            resp.headers['Pragma'] = 'no-cache'
            resp.headers['Expires'] = '0'
            return resp

    gen_dir = _ensure_generated_dir()
    try:
        src_fd = open_beneath(gen_dir, filename)
    except UnsafePath:
        return jsonify({'error': 'Forbidden'}), 403
    except FileNotFoundError:
        return jsonify({'error': 'Not found'}), 404

    try:
        src_stat = os.fstat(src_fd)
        with os.fdopen(src_fd, 'rb') as fh:
            data = fh.read()
    except OSError:
        return jsonify({'error': 'Not found'}), 404

    ext = os.path.splitext(filename)[1].lower()
    if ext != '.svg' and request.args.get('full') not in ('1', 'true'):
        try:
            thumb_rel = f'.thumbs/{filename}'
            thumb_st = lstat_beneath(gen_dir, thumb_rel)
            if thumb_st is None or thumb_st.st_mtime < src_stat.st_mtime:
                img = Image.open(io.BytesIO(data))
                img.thumbnail((192, 192))
                fmt = img.format or {'png': 'PNG', 'jpg': 'JPEG', 'jpeg': 'JPEG', 'webp': 'WEBP'}.get(ext.lstrip('.'), 'PNG')
                buf = io.BytesIO()
                img.save(buf, format=fmt, optimize=True)
                write_beneath(gen_dir, thumb_rel, buf.getvalue(), create_dirs=True)
            thumb_bytes = read_beneath(gen_dir, thumb_rel)
            if thumb_bytes:
                data = thumb_bytes
        except Exception:
            # fail-soft: SVGs / odd formats / PIL errors → serve the original bytes
            pass

    mime = 'image/svg+xml' if ext == '.svg' else (mimetypes.guess_type(filename)[0] or 'application/octet-stream')
    resp = Response(data, mimetype=mime)
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


# ══════════════════════════════════════════════════════════════
#  CURATED SHARED SYSTEM ICON LIBRARY (ZERO TENANT DATA)
# ══════════════════════════════════════════════════════════════

@icons_bp.route('/api/icons/global-library')
def global_library():
    """List/search the curated shared system icon library. ?q=<term>&limit=60&source=curated|bare|lucide

    Exposes ONLY curated shared system icons (canvas-icons + built-in bare-key
    desktop SVGs + Lucide SVGs). Never scans the clients root or exposes any
    per-tenant generated icons, tenant slugs, or tenant prompts.
    """
    q = request.args.get('q', '').strip()
    source = request.args.get('source', '').strip().lower() or None
    try:
        limit = max(1, min(int(request.args.get('limit', 60)), 200))
    except (TypeError, ValueError):
        limit = 60
    results = search_global_icons(q, limit=limit, min_score=0, source=source)
    return jsonify({
        'query': q,
        'count': len(results),
        'icons': results,
    })


@icons_bp.route('/api/icons/global-library/image/<path:icon_path>')
def serve_global_library_image(icon_path):
    """Serve ONLY curated shared system icons (curated-*.svg) or built-in bare-key SVGs.

    Refuses any per-tenant path (e.g. /api/icons/global-library/image/<tenant>/<filename>),
    any path traversal ('..', '/', '\\'), and any symlink escape.
    """
    if (
        not icon_path
        or '/' in icon_path
        or '\\' in icon_path
        or '..' in icon_path
        or '\x00' in icon_path
    ):
        return jsonify({'error': 'Per-tenant icons are not served by the global library'}), 403

    if not _GLOBAL_IMAGE_FILENAME_RE.match(icon_path):
        return jsonify({'error': 'Not found'}), 404

    svg_bytes = None
    if icon_path.startswith('curated-'):
        try:
            svg_bytes = _read_curated_system_svg(icon_path)
        except UnsafePath:
            return jsonify({'error': 'Forbidden'}), 403
    else:
        bare_key = icon_path[:-4]
        svg_text = _load_bare_key_svgs().get(bare_key)
        if svg_text is not None:
            svg_bytes = svg_text.encode('utf-8')

    if svg_bytes is None:
        return jsonify({'error': 'Not found'}), 404

    resp = Response(svg_bytes, mimetype='image/svg+xml')
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp

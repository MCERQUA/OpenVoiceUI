"""
Canvas routes blueprint — extracted from server.py (P2-T5).

Provides all canvas-related HTTP endpoints plus the canvas context tracking
and manifest management helpers that other modules (e.g. server.py's
conversation handler) need via direct import.
"""

import fcntl
import hashlib
import html as html_module
import json
import logging
import os
import re
import shutil
import stat
import threading
import time
from datetime import datetime, timezone
import mimetypes
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests as http_requests
from flask import Blueprint, Response, g, jsonify, redirect, request, send_file

# 3D asset MIME types — without these, send_file falls back to
# application/octet-stream which (combined with X-Content-Type-Options:nosniff)
# makes browsers download .glb instead of letting <model-viewer> load it inline.
mimetypes.add_type('model/gltf-binary', '.glb')
mimetypes.add_type('model/gltf+json', '.gltf')
mimetypes.add_type('model/vnd.usdz+zip', '.usdz')
mimetypes.add_type('model/obj', '.obj')
mimetypes.add_type('model/stl', '.stl')
mimetypes.add_type('image/webp', '.webp')      # missing in some systems' own list
mimetypes.add_type('application/octet-stream', '.fbx')  # no registered model/* for FBX

from services.canvas_versioning import (
    list_versions,
    restore_version,
    get_version_content,
    start_version_watcher,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

from services.paths import APP_ROOT as _APP_ROOT, CANVAS_MANIFEST_PATH, CANVAS_PAGES_DIR, WORKSPACE_DIR, CODE_WORKSPACE_DIR
from services.safe_open import Anchored  # noqa: E402
from services import canvas_review as _canvas_review  # noqa: E402
# Module-level (not a local import in the route) so the CRT route classifier follows the calls and
# sees the route's real file I/O (tests/test_biz_crt_matrix.py follows module globals only).
import services.canvas_storage_findings as _storage_findings  # noqa: E402
from services.safe_open import (
    UnsafePath, atomic_write_beneath, open_beneath as safe_open_beneath, open_dir_beneath as safe_open_dir_beneath,
    read_fd as safe_read_fd, split_rel as safe_split_rel, write_beneath as safe_write_beneath)
CANVAS_SSE_PORT = int(os.getenv('CANVAS_SSE_PORT', '3030'))
CANVAS_SESSION_PORT = int(os.getenv('CANVAS_SESSION_PORT', '3002'))
from services.waiting_page import signed_out_page
from services.events_file import EVENTS_PATH as _EVENTS_PATH  # server-private, not /tmp
BRAIN_EVENTS_PATH = Path(_EVENTS_PATH)
# Self-hosted installs: auth is disabled by default. Set CANVAS_REQUIRE_AUTH=true to enable Clerk JWT checks.
CANVAS_REQUIRE_AUTH = os.getenv('CANVAS_REQUIRE_AUTH', 'false').lower() == 'true'

# Embedded-resource types under /pages/. DEFAULT-DENY (2026-11-21, mesh SEC-094): with CANVAS_REQUIRE_AUTH on, a file
# of one of these types is served WITHOUT a session only when a PUBLIC page references it -- the asset follows
# its page's is_public. Anything else needs the same session as a
# private page. Until 2026-11-21 every file of these types was open to anyone with the URL, so a private page's
# images were readable signed-out (measured: 200 for png/jpg/webp/svg/js/css/mp4 on test-dev and :latest).
# Every OTHER non-.html file under /pages/ (page backups, .htm, .json/.md/.txt/.pdf, no extension) needs a session
# even when a public page names it -- see canvas_pages_proxy.
_CANVAS_OPEN_ASSET_EXTS = frozenset({
    'png', 'jpg', 'jpeg', 'gif', 'webp', 'avif', 'svg', 'ico', 'bmp',
    'css', 'js', 'mjs', 'woff', 'woff2', 'ttf', 'otf', 'eot',
    'mp3', 'wav', 'ogg', 'oga', 'm4a', 'aac', 'flac', 'opus', 'mp4', 'webm', 'mov', 'm4v', 'vtt',
    'glb', 'gltf', 'wasm', 'webmanifest',
})
# The app's own screens, shown in its canvas frame. They need the same sign-in as a private page; without one they,
# like any private page asked for in a frame, get the small waiting page of services/waiting_page.py.
_CANVAS_OS_PAGES = frozenset({'desktop.html', 'file-explorer.html', 'terminal.html'})

CATEGORY_KEYWORDS = {
    'dashboards': ['dashboard', 'monitor', 'status', 'overview', 'control panel', 'panel'],
    'weather': ['weather', 'temperature', 'forecast', 'climate', 'rain', 'sunny', 'humidity'],
    'research': ['research', 'analysis', 'study', 'compare', 'investigate', 'explore'],
    'social': ['twitter', 'x.com', 'social', 'post', 'tweet', 'follower', 'engagement'],
    'finance': ['price', 'cost', 'budget', 'money', 'crypto', 'stock', 'market'],
    'tasks': ['todo', 'task', 'project', 'plan', 'roadmap', 'checklist'],
    'reference': ['guide', 'reference', 'documentation', 'help', 'how to', 'tutorial'],
    'entertainment': ['music', 'radio', 'playlist', 'dj', 'audio', 'song'],
    'video': ['video', 'remotion', 'render', 'animation', 'movie', 'clip', 'recording'],
}

_KEYWORD_RE = {
    kw: re.compile(r'\b' + re.escape(kw) + r'(?:s|es)?\b')
    for _kws in CATEGORY_KEYWORDS.values() for kw in _kws
}

CATEGORY_ICONS = {
    'dashboards': '📊',
    'weather': '🌤️',
    'research': '🔬',
    'social': '🐦',
    'finance': '💰',
    'tasks': '✅',
    'reference': '📖',
    'entertainment': '🎵',
    'video': '🎬',
    'uncategorized': '📁',
}

CATEGORY_COLORS = {
    'dashboards': '#4a9eff',
    'weather': '#ffb347',
    'research': '#9b59b6',
    'social': '#1da1f2',
    'finance': '#2ecc71',
    'tasks': '#e74c3c',
    'reference': '#95a5a6',
    'entertainment': '#e91e63',
    'video': '#ff6b35',
    'uncategorized': '#6e7681',
}

# ---------------------------------------------------------------------------
# Canvas context state (module-level so other modules can import it)
# ---------------------------------------------------------------------------

_canvas_context_lock = threading.Lock()

canvas_context = {
    'current_page': None,    # filename of current page
    'current_title': None,   # title of current page
    'page_content': None,    # brief content summary
    'updated_at': None,      # when context was last updated
    'all_pages': [],         # list of all known canvas pages
}

# ---------------------------------------------------------------------------
# Manifest cache
# ---------------------------------------------------------------------------

_manifest_cache: dict = {'data': None, 'mtime': 0}
_last_sync_time: float = 0
_SYNC_THROTTLE_SECONDS: int = 60  # auto-sync at most once per minute

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _notify_brain(event_type: str, **data) -> None:
    """Append a canvas event to the Brain event log (non-critical)."""
    try:
        event = {'type': event_type, 'timestamp': datetime.now().isoformat()}
        event.update(data)
        # owner-checked, no-follow append (services/events_file.py): /tmp is
        # shared with the terminal sandbox user
        from services.events_file import append_event
        append_event(event, BRAIN_EVENTS_PATH)
    except Exception as exc:
        logging.getLogger(__name__).debug(f'Brain notification failed (non-critical): {exc}')


# ---------------------------------------------------------------------------
# Page icon extraction — canonical icon lives in the HTML via meta tag
# ---------------------------------------------------------------------------

_PAGE_ICON_RE = re.compile(
    r'<meta\s+name=["\']page-icon["\']\s+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)

def extract_page_icon(html_content: str) -> str | None:
    """Extract icon type from <meta name="page-icon" content="..."> in page HTML.

    Returns the content value (an icon type name like 'dashboard', 'game', etc.)
    or None if no meta tag is found.  Only reads the first 2KB for speed.
    """
    m = _PAGE_ICON_RE.search(html_content[:2048])
    return m.group(1).strip() if m else None


def extract_page_icon_from_file(filepath: Path) -> str | None:
    """Read a canvas page HTML file and extract its icon meta tag."""
    try:
        with Anchored(CANVAS_PAGES_DIR, filepath).open('r', errors='ignore') as f:  # no-follow
            head = f.read(2048)
        return extract_page_icon(head)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Canvas context helpers (imported by server.py conversation handler)
# ---------------------------------------------------------------------------

def update_canvas_context(page_path: str, title: str = None, content_summary: str = None) -> None:
    """Update the current canvas context (called by frontend)."""
    global canvas_context
    canvas_context['current_page'] = page_path
    canvas_context['current_title'] = title
    canvas_context['page_content'] = content_summary
    canvas_context['updated_at'] = datetime.now().isoformat()

    _notify_brain('canvas_display', page=page_path, title=title)

    try:
        if CANVAS_PAGES_DIR.exists():
            pages = sorted(
                CANVAS_PAGES_DIR.glob('*.html'),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:30]
            canvas_context['all_pages'] = [
                {'name': p.name, 'title': p.stem.replace('-', ' '), 'mtime': p.stat().st_mtime}
                for p in pages
            ]
    except Exception:
        pass


def extract_canvas_page_content(page_path: str, max_chars: int = 1000) -> str:
    """Extract readable text content from a canvas HTML page."""
    try:
        if page_path.startswith('/pages/'):
            page_path = page_path[7:]
        full_path = Anchored(CANVAS_PAGES_DIR, page_path)   # no-follow (agent-writable dir)
        if not full_path.is_file():
            return ''
        html_raw = full_path.read_text(errors='ignore', max_bytes=8 * 1024 * 1024)
        html_raw = re.sub(r'<script[^>]*>.*?</script>', '', html_raw, flags=re.DOTALL | re.IGNORECASE)
        html_raw = re.sub(r'<style[^>]*>.*?</style>', '', html_raw, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<[^>]+>', ' ', html_raw)
        text = re.sub(r'\s+', ' ', text).strip()
        text = html_module.unescape(text)
        return text[:max_chars]
    except Exception as exc:
        logging.getLogger(__name__).debug(f'Failed to extract canvas content: {exc}')
        return ''


def get_canvas_context() -> str:
    """Return canvas context string for the agent's system prompt with full page catalog."""
    manifest = load_canvas_manifest()
    parts = ['\n--- CANVAS CONTEXT ---']

    if canvas_context.get('current_page'):
        page_name = canvas_context['current_title'] or canvas_context['current_page']
        parts.append(f"Currently viewing: {page_name}")
        page_content = extract_canvas_page_content(canvas_context['current_page'], max_chars=800)
        if page_content:
            parts.append('\nPage content summary:')
            parts.append(page_content[:800])

    starred = [p for p in manifest.get('pages', {}).values() if p.get('starred')]
    if starred:
        parts.append('\nStarred pages (user favorites, say name to open):')
        for p in starred[:5]:
            aliases = p.get('voice_aliases', [])[:2]
            alias_str = f" (say: {', '.join(aliases)})" if aliases else ''
            parts.append(f"  - {p['display_name']}{alias_str}")

    categories = manifest.get('categories', {})
    all_pages = manifest.get('pages', {})
    if categories:
        parts.append('\nAvailable pages (use [CANVAS:page-id] to open):')
        for cat_id, cat in categories.items():
            cat_pages = cat.get('pages', [])
            if cat_pages:
                parts.append(f"  {cat.get('icon', '📄')} {cat['name']}:")
                for pid in cat_pages:
                    display = all_pages.get(pid, {}).get('display_name', pid)
                    parts.append(f"    - {display} → [CANVAS:{pid}]")

    recent = manifest.get('recently_viewed', [])[:5]
    if recent:
        recent_names = []
        for pid in recent:
            if pid in manifest.get('pages', {}):
                recent_names.append(manifest['pages'][pid].get('display_name', pid))
        if recent_names:
            parts.append(f"\nRecently viewed: {', '.join(recent_names[:3])}")

    parts.append('\nVOICE COMMANDS:')
    parts.append('- "Show [page name]" - Open a specific canvas page')
    parts.append('- "Show [category] pages" - Show category overview')
    parts.append('- "What pages do we have?" - List available pages')
    parts.append('- "Update this page" - Modify the current page')
    parts.append('\nAGENT CANVAS CONTROL:')
    parts.append('- To open a canvas page, include: [CANVAS:page-name]')
    parts.append('- Example: [CANVAS:dashboard] or [CANVAS:weather]')
    parts.append('- To open the canvas menu, include: [CANVAS_MENU]')
    parts.append('- The canvas will open automatically when user sees your response')
    parts.append('\nAGENT SONG GENERATION (Suno AI):')
    parts.append('- To generate a new song, include: [SUNO_GENERATE:describe the song here]')
    parts.append('- Example: [SUNO_GENERATE:upbeat track about a sunny day]')
    parts.append('- The frontend will call /api/suno, poll for completion (~45s), then auto-play the new song')
    parts.append('- Songs are saved to generated_music/ and appear in the music player')
    parts.append('- Costs ~12 Suno credits per song (2 tracks generated per request)')
    parts.append('\nAGENT MUSIC CONTROL:')
    parts.append('- To play music/radio, include: [MUSIC_PLAY]')
    parts.append('- To play a specific track, include: [MUSIC_PLAY:track name]')
    parts.append('- To stop music, include: [MUSIC_STOP]')
    parts.append('- To skip to next track, include: [MUSIC_NEXT]')
    parts.append('- Available tracks are loaded dynamically from the music library')
    parts.append('- The music player will open/close automatically when user sees your response')
    parts.append('--- END CANVAS CONTEXT ---')

    return '\n'.join(parts)


def get_current_canvas_page_for_worker() -> str | None:
    """Return current canvas page filename for workers to update."""
    if canvas_context.get('current_page'):
        page = canvas_context['current_page']
        if page.startswith('/pages/'):
            page = page[7:]
        return page
    return None


# ---------------------------------------------------------------------------
# Manifest helpers
# ---------------------------------------------------------------------------

import copy

_manifest_lock = threading.Lock()
# Held only while the file itself is read or written. The file is written in place (a single bind-mounted file cannot be
# replaced by rename), so a reader without this lock can meet half of it.
_manifest_io_lock = threading.Lock()
_UNREADABLE = '_unreadable'       # marks an empty list that stands for a file nobody could read
_MANIFEST_READ_TRIES = 5          # another program may be writing it too: wait and read again
_MANIFEST_READ_WAIT_S = 0.05


def _read_manifest_file() -> dict:
    """The file's content; raises when it stays unreadable."""
    for left in range(_MANIFEST_READ_TRIES - 1, -1, -1):
        try:
            with open(CANVAS_MANIFEST_PATH, 'r') as f:
                return json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError):
            if not left:
                raise
            time.sleep(_MANIFEST_READ_WAIT_S)


def load_canvas_manifest() -> dict:
    """Load manifest with mtime-based caching.

    Returns a deep copy so callers can mutate freely without corrupting the
    cache or racing with other threads.  The _manifest_lock MUST be held by
    the caller when load+modify+save must be atomic (use ``with _manifest_lock:``).
    """
    global _manifest_cache
    unreadable = False
    if CANVAS_MANIFEST_PATH.exists():
        with _manifest_io_lock:
            try:
                st = CANVAS_MANIFEST_PATH.stat()
                if st.st_mtime > _manifest_cache['mtime']:
                    _manifest_cache['data'] = _read_manifest_file()
                    _manifest_cache['mtime'] = st.st_mtime
            except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
                # The last good content is served. Without one the caller gets an empty list that save refuses to
                # write: an unreadable list is not an empty one.
                unreadable = st.st_size > 0 if isinstance(exc, ValueError) else True
                logging.getLogger(__name__).warning(f'Failed to load canvas manifest: {exc}')
            if _manifest_cache['data']:
                return copy.deepcopy(_manifest_cache['data'])

    return {
        'version': 1,
        'last_updated': datetime.now().isoformat(),
        'categories': {},
        'pages': {},
        'uncategorized': [],
        'recently_viewed': [],
        'user_custom_order': None,
        **({_UNREADABLE: True} if unreadable else {}),
    }


def save_canvas_manifest(manifest: dict) -> bool:
    """Save manifest directly (Docker bind-mounted files don't support atomic rename).

    Returns True on success, False on failure. Callers that turn this into an
    HTTP response MUST check the result — a swallowed write failure previously
    rendered as an HTTP 200 while the manifest silently failed to persist.
    """
    if manifest.get(_UNREADABLE):
        logging.getLogger(__name__).error('Canvas manifest not saved: the file could not be read before, it would be lost')
        return False
    manifest['last_updated'] = datetime.now().isoformat()
    try:
        data = json.dumps(manifest, indent=2)
        with _manifest_io_lock:
            with open(CANVAS_MANIFEST_PATH, 'w') as f:
                f.write(data)
            _manifest_cache['data'] = copy.deepcopy(manifest)
            _manifest_cache['mtime'] = CANVAS_MANIFEST_PATH.stat().st_mtime
        return True
    except Exception as exc:
        logging.getLogger(__name__).error(f'Failed to save canvas manifest: {exc}')
        return False


def suggest_category(title: str, content: str = '') -> str:
    """Suggest category based on title and content keywords.

    Keyword matching is word-boundary aware (\b...\b), not plain substring —
    a plain "in text" check let short ambiguous tokens match inside unrelated
    longer words, e.g. the finance keyword "market" matched inside "marketing"
    and forced every marketing-strategy page into 'finance' regardless of
    content (found 2026-09-18 by a shadow-classifier replay over the fleet).
    Fixed for the mechanism, not just that one word, so any other keyword with
    the same shape is covered too; a simple plural suffix (s/es) still matches
    so "charts"/"videos"/"songs" keep scoring as before.
    """
    text = (title + ' ' + (content or '')[:500]).lower()
    scores = {}
    for category, keywords in CATEGORY_KEYWORDS.items():
        score = sum(3 if _KEYWORD_RE[kw].search(text) else 0 for kw in keywords)
        if score > 0:
            scores[category] = score
    return max(scores, key=scores.get) if scores else 'uncategorized'


def generate_voice_aliases(title: str) -> list[str]:
    """Generate voice-friendly aliases for a page."""
    aliases = []
    name = title.lower()
    aliases.append(name)
    words = name.replace('-', ' ').split()
    if len(words) > 1:
        aliases.extend(words)
    if words:
        aliases.append(f'{words[0]} page')
    return list(set(aliases))[:5]


def sync_canvas_manifest() -> dict:
    """Full sync with pages directory."""
    with _manifest_lock:
        manifest = _sync_canvas_manifest_locked()
    _kick_off_pending_icon_generation(manifest)
    return manifest


# Pages still missing a custom icon after HTML-meta extraction get a real
# generated one automatically — the icon-generation skill tells agents to do
# this themselves, but nothing enforced it (grep found no call site besides
# the route), so pages silently fell back to the generic document icon
# whenever an agent skipped the step. This is the enforcement layer.
_ICON_GEN_RETRY_COOLDOWN = 6 * 3600  # seconds — backoff after a failed attempt
_icon_gen_lock = threading.Lock()  # single-flight guard — see _kick_off_pending_icon_generation


def _kick_off_pending_icon_generation(manifest: dict) -> None:
    """Fire-and-forget: spawn a background thread to generate icons for any
    page still missing one. Must never run inline here — this function is
    called on every /api/canvas/manifest sync (throttled to 60s, but still a
    request path polled by every open desktop), and Gemini calls take
    seconds.

    Single-flight: _kick_off_pending_icon_generation is called on every sync,
    and a large backlog takes many sync cycles (2s stagger per page) to work
    through. Without this lock, each cycle spawned its OWN thread over the
    SAME still-pending list — multiple overlapping threads generating the
    same pages concurrently. That burst blew through Gemini's rate limit
    (confirmed live: 429s across 139 pages) and none of them recovered until
    their independent 6h cooldowns expired. Only one batch may run at a time,
    fleet-wide within this process."""
    # GATED OFF by default (2026-07-29): auto-icon gen on Gemini was 100% 429-failing
    # (tenant-k 588/0, tenant-j 286/0 — zero icons produced, permanent retry storm because
    # failed pages stay pending and re-fire every sync). Mike confirmed pages show only
    # default icons. Re-enable ONLY once icon-gen is repointed off Gemini to the Mac's
    # ComfyUI (env AUTO_ICON_GEN=on). Root fix = the Mac creative node, not this path.
    # 2026-11-22: routes/icons.py now generates on HF FLUX.1-schnell; Gemini never
    # generates images (services/gemini_guard.py). This gate is unchanged: turning
    # auto-gen on is a separate spend decision (one metered HF call per pending page).
    import os
    if os.getenv('AUTO_ICON_GEN', '').strip().lower() not in ('1', 'true', 'yes', 'on'):
        return

    if not _icon_gen_lock.acquire(blocking=False):
        return  # a batch is already in flight — this sync cycle's backlog will be picked up next time
    now = time.time()
    pending = []
    for page_id, page_data in manifest.get('pages', {}).items():
        if page_id == 'desktop' or page_data.get('icon'):
            continue
        failed_at = page_data.get('icon_gen_failed_at')
        if failed_at and now - failed_at < _ICON_GEN_RETRY_COOLDOWN:
            continue
        pending.append(page_id)
    if not pending:
        _icon_gen_lock.release()
        return
    threading.Thread(target=_generate_pending_icons, args=(pending,), daemon=True).start()


def _generate_pending_icons(page_ids) -> None:
    """Background-thread worker — see _kick_off_pending_icon_generation()."""
    try:
        _generate_pending_icons_inner(page_ids)
    finally:
        _icon_gen_lock.release()


def _generate_pending_icons_inner(page_ids) -> None:
    from routes.icons import generate_icon_image, IconGenerationError
    logger = logging.getLogger(__name__)
    extra_backoff = 0  # seconds — grows on a 429, so the batch self-throttles instead of hammering a rate-limited API
    for i, page_id in enumerate(page_ids):
        if i > 0:
            time.sleep(2 + extra_backoff)  # stagger Gemini calls
        try:
            with _manifest_lock:
                manifest = load_canvas_manifest()
                page_data = manifest['pages'].get(page_id)
                if not page_data or page_data.get('icon'):
                    continue  # something else set an icon meanwhile
                title = page_data.get('display_name') or page_id.replace('-', ' ').title()
                category = page_data.get('category', 'uncategorized')
                description = page_data.get('description', '')

            prompt = f'A {category} icon for: {title}.' + (f' {description}' if description else '')
            try:
                result = generate_icon_image(prompt, name=f'{page_id}-icon')
                extra_backoff = 0  # reset once a call actually succeeds
            except IconGenerationError as e:
                logger.warning(f'Auto icon-gen failed for {page_id}: {e}')
                is_rate_limited = '429' in str(e)
                if is_rate_limited:
                    # Rate-limited, not actually broken — don't stamp the long
                    # cooldown (that would strand it for 6h over a transient
                    # limit). Back off harder for the rest of THIS batch instead.
                    extra_backoff = min(extra_backoff + 4, 20)
                else:
                    with _manifest_lock:
                        manifest = load_canvas_manifest()
                        if page_id in manifest['pages']:
                            manifest['pages'][page_id]['icon_gen_failed_at'] = time.time()
                            save_canvas_manifest(manifest)
                continue

            with _manifest_lock:
                manifest = load_canvas_manifest()
                if page_id in manifest['pages'] and not manifest['pages'][page_id].get('icon'):
                    manifest['pages'][page_id]['icon'] = result['url']
                    manifest['pages'][page_id].pop('icon_gen_failed_at', None)
                    save_canvas_manifest(manifest)
                    logger.info(f"Auto-generated icon for {page_id}: {result['url']}")
        except Exception as e:
            logger.warning(f'Auto icon-gen error for {page_id}: {e}')


def _normalize_manifest_page_keys(manifest: dict) -> list[str]:
    """Fold manifest page entries keyed '<id>.html' into '<id>' (#477 defect 3).

    The /pages/ gate and every API route key on ``Path(filename).stem``. An entry
    registered under the full filename (seen live 2026-09-04: a page under BOTH
    '<client>-songs' and '<client>-songs.html') renders a second tile whose link
    resolves to '/pages/<id>.html.html' -> 404, and is never consulted by the
    gate. When the stem entry also exists the duplicate is MERGED into it (the
    stem entry wins on every field it already has); otherwise the key is
    renamed. Category / uncategorized / recently_viewed references follow.
    Returns the keys that were fixed, so the caller can log them.
    """
    pages = manifest.get('pages') or {}
    fixed: list[str] = []
    for key in [k for k in list(pages) if k.endswith('.html') and len(k) > 5]:
        stem = key[:-5]
        dup = pages.pop(key)
        if stem in pages:
            canon = pages[stem]
            for k, v in dup.items():
                canon.setdefault(k, v)
            # Security flags merge to the MORE RESTRICTIVE value, never by
            # precedence: an admin lock held on the phantom tile must survive,
            # and a duplicate must not be able to publish the gated entry.
            if dup.get('is_locked') is True or canon.get('is_locked') is True:
                canon['is_locked'] = True
            if canon.get('is_public') is not True or dup.get('is_public') is not True:
                canon['is_public'] = False
            if canon.get('deliver_to_owner') is False or dup.get('deliver_to_owner') is False:
                canon['deliver_to_owner'] = False
        else:
            pages[stem] = dup
        for cat in (manifest.get('categories') or {}).values():
            cat_pages = cat.get('pages')
            if isinstance(cat_pages, list) and key in cat_pages:
                cat_pages.remove(key)
                if stem not in cat_pages:
                    cat_pages.append(stem)
        for list_name in ('uncategorized', 'recently_viewed'):
            lst = manifest.get(list_name)
            if isinstance(lst, list) and key in lst:
                seen: list[str] = []
                for item in lst:
                    item = stem if item == key else item
                    if item not in seen:
                        seen.append(item)
                lst[:] = seen
        fixed.append(key)
    return fixed


# A page held with deliver_to_owner=false stays held when its file is renamed. The
# manifest knows a page only by file name, so the entry remembers what the held
# file contained; a file with the same content under a new name is that page.
_HOLD_MARK = 'deliver_hold_sha256'


def _page_file_sha(filename) -> str | None:
    try:
        raw = Anchored(CANVAS_PAGES_DIR, CANVAS_PAGES_DIR / str(filename)).read_bytes(max_bytes=8 * 1024 * 1024)
    except (OSError, ValueError):
        return None
    return hashlib.sha256(raw).hexdigest()


def _mark_held_page(entry: dict) -> None:
    """Refresh (or drop) the content mark that follows a held page across a rename."""
    if entry.get('deliver_to_owner') is not False:
        entry.pop(_HOLD_MARK, None)
        return
    sha = _page_file_sha(entry.get('filename')) if entry.get('filename') else None
    if sha:
        entry[_HOLD_MARK] = sha


def _carry_hold_to_renamed(manifest: dict, gone_files: set, existing_files: set) -> None:
    """Before entries for vanished files are dropped: hand their hold to the same content."""
    held = {e.get(_HOLD_MARK) for e in manifest['pages'].values()
            if e.get('filename') in gone_files and e.get('deliver_to_owner') is False}
    held.discard(None)
    if not held:
        return
    for entry in manifest['pages'].values():
        # An entry with deliver_to_owner=true was released by an admin: leave it.
        if entry.get('filename') in existing_files and entry.get('deliver_to_owner') is not True:
            sha = _page_file_sha(entry['filename'])
            if sha in held:
                entry['deliver_to_owner'] = False
                entry[_HOLD_MARK] = sha


def _sync_canvas_manifest_locked() -> dict:
    """Inner implementation — caller must hold _manifest_lock."""
    global _last_sync_time
    _last_sync_time = time.time()
    manifest = load_canvas_manifest()
    logger = logging.getLogger(__name__)

    if not CANVAS_PAGES_DIR.exists():
        logger.warning(f'Canvas pages directory not found: {CANVAS_PAGES_DIR}')
        return manifest

    for _bad_key in _normalize_manifest_page_keys(manifest):
        logger.info(f'Canvas manifest: folded duplicate page key {_bad_key!r} into {_bad_key[:-5]!r}')

    existing_files = {p.name for p in CANVAS_PAGES_DIR.glob('*.html')}
    # Only consider pages that have a proper 'filename' field — entries using
    # non-standard keys (e.g. 'file') are treated as un-tracked and will be
    # re-synced below, which also standardises their format.
    manifest_files = {p.get('filename') for p in manifest['pages'].values() if p.get('filename')}

    for filename in existing_files - manifest_files:
        page_id = Path(filename).stem
        # Preserve any existing metadata (starred, display_name, etc.) but fix
        # non-standard entries that used 'file'/'title' instead of 'filename'/'display_name'.
        existing = manifest['pages'].get(page_id, {})
        filepath = CANVAS_PAGES_DIR / filename
        title = existing.get('display_name') or existing.get('title') or page_id.replace('-', ' ').title()
        try:
            content = Anchored(CANVAS_PAGES_DIR, filepath).read_text(
                errors='ignore', max_bytes=8 * 1024 * 1024)[:1000]
        except Exception:
            content = ''
        category = existing.get('category') or suggest_category(title, content)
        # Extract canonical icon from page HTML meta tag
        page_icon = extract_page_icon_from_file(filepath) or existing.get('icon')
        manifest['pages'][page_id] = {
            **{k: v for k, v in existing.items() if k not in ('file', 'title', 'created_at')},
            'filename': filename,
            'display_name': title,
            'description': existing.get('description', ''),
            'category': category,
            'tags': existing.get('tags', []),
            'created': existing.get('created') or existing.get('created_at') or datetime.fromtimestamp(filepath.stat().st_ctime).isoformat(),
            'modified': datetime.fromtimestamp(filepath.stat().st_mtime).isoformat(),
            'starred': existing.get('starred', False),
            'voice_aliases': existing.get('voice_aliases') or generate_voice_aliases(title),
            'access_count': existing.get('access_count', 0),
        }
        # is_locked / is_public are written EXPLICITLY, but ONLY for entries this
        # sync CREATES (#477). The PATCH visibility guard reads an ABSENT
        # is_locked key as LOCKED (fail closed), so a discovered page with no key
        # could never be published by the tenant agent — measured 2026-10-14 on
        # hr-blog-search-tuneup. Discovery is how every page an agent writes
        # straight to canvas-pages/ gets registered; those are the agent's own
        # deliverables: unlocked, private until published. An admin lock is an
        # explicit opt-in from the admin dashboard.
        #
        # An entry that ALREADY EXISTS (legacy 'file'/'title' keys being
        # normalised here) keeps exactly the flags it had — an absent key stays
        # absent. This sync runs on an UNAUTHENTICATED manifest GET (public-read
        # prefix), so if it wrote is_locked:false onto a pre-existing key-absent
        # entry, any anonymous GET would turn a fail-closed page into an
        # agent-publishable one (reviewer-measured on PR #540: 403 -> GET -> 200).
        if not existing:
            manifest['pages'][page_id]['is_public'] = False
            manifest['pages'][page_id]['is_locked'] = False
        if page_icon:
            manifest['pages'][page_id]['icon'] = page_icon
        # Agents write page files directly (not via the pages API), so newly
        # discovered files get stamped with the active canvas style here too.
        if not manifest['pages'][page_id].get('style'):
            try:
                from services.canvas_styles import get_active_style_id as _gas
                _active_style = _gas()
                if _active_style:
                    manifest['pages'][page_id]['style'] = _active_style
            except Exception:
                pass
        if category not in manifest['categories']:
            manifest['categories'][category] = {
                'name': category.title(),
                'icon': CATEGORY_ICONS.get(category, '📄'),
                'color': CATEGORY_COLORS.get(category, '#4a9eff'),
                'pages': [],
            }
        if page_id not in manifest['categories'][category]['pages']:
            manifest['categories'][category]['pages'].append(page_id)
        # Inject every newly-discovered page into the desktop icon list so it
        # appears immediately without requiring the desktop to be open first.
        _inject_page_into_desktop_state(manifest, page_id)

    # Extract icons from page HTML for any page missing an icon in the manifest.
    # The <meta name="page-icon"> tag in the HTML is the canonical source.
    for page_id, page_data in manifest['pages'].items():
        if page_id == 'desktop' or page_data.get('icon'):
            continue  # already has icon or is the desktop entry
        filepath = CANVAS_PAGES_DIR / page_data.get('filename', f'{page_id}.html')
        page_icon = extract_page_icon_from_file(filepath)
        if page_icon:
            page_data['icon'] = page_icon

    # Reconcile: pages registered in pages{} but missing from their category list
    for page_id, page_data in manifest['pages'].items():
        cat = page_data.get('category', 'uncategorized')
        if cat not in manifest['categories']:
            manifest['categories'][cat] = {
                'name': cat.title(),
                'icon': CATEGORY_ICONS.get(cat, '📄'),
                'color': CATEGORY_COLORS.get(cat, '#4a9eff'),
                'pages': [],
            }
        if page_id not in manifest['categories'][cat]['pages']:
            manifest['categories'][cat]['pages'].append(page_id)
            logger.info(f'Reconciled missing category entry: {page_id} → {cat}')

    deleted_files = manifest_files - existing_files
    _carry_hold_to_renamed(manifest, deleted_files, existing_files)
    for entry in manifest['pages'].values():
        if entry.get('filename') in existing_files and entry.get('deliver_to_owner') is False:
            _mark_held_page(entry)
    for filename in list(deleted_files):
        page_id = Path(filename).stem
        if page_id in manifest['pages']:
            old_cat = manifest['pages'][page_id].get('category')
            if old_cat and old_cat in manifest['categories']:
                if page_id in manifest['categories'][old_cat].get('pages', []):
                    manifest['categories'][old_cat]['pages'].remove(page_id)
            if page_id in manifest.get('uncategorized', []):
                manifest['uncategorized'].remove(page_id)
            del manifest['pages'][page_id]

    save_canvas_manifest(manifest)
    logger.info(f'Canvas manifest synced: {len(manifest["pages"])} pages')
    return manifest


def _write_page_replacing(filepath: Path, html_content: str) -> None:
    """Write a canvas page by temp-file + rename instead of overwriting in place.

    Pages are also written by other uids (the tenant's openclaw agent as uid 1000,
    host-side rollouts), usually mode 644. An in-place overwrite then fails with
    EACCES for this container's uid and the agent sees a bare 500, so a page it
    made last week can no longer be refreshed. The canvas-pages dir is writable
    by every writer, so a rename succeeds whoever owns the old file. It is also
    atomic: a reader never gets a half-written page.

    canvas-pages is agent-writable, so (review 2 of PR #597): the temp name is
    random and created O_EXCL|O_NOFOLLOW in a no-follow-pinned dir (it used to be
    a predictable `.<page>.<pid>.<tid>.tmp` the agent could pre-plant as a symlink
    to /app/*.py). The page itself is 0666 (review 3 of PR #597, host ruling):
    the openclaw agent (uid 1000, no group shared with this uid 1001) edits pages
    IN PLACE with fs.writeFile (O_WRONLY|O_TRUNC), not by rename, so a 0644 page
    the server wrote would be EACCES for it. The vulnerability was the
    predictable temp name, never the mode; fchmod sets the exact mode on the
    no-follow temp fd before the rename, whatever the umask.
    """
    filepath = Path(filepath)   # always CANVAS_PAGES_DIR/<name>: anchored at that mount
    Anchored(filepath.parent, filepath.name).atomic_write_text(html_content, mode=0o666)


def add_page_to_manifest(filename: str, title: str, description: str = '', content: str = '') -> dict:
    """Add or update a page in the manifest (called after page creation/update).
    When updating an existing page, all user-customised fields are preserved —
    only 'modified' and, if explicitly supplied, 'display_name' are touched.
    """
    with _manifest_lock:
        return _add_page_to_manifest_locked(filename, title, description, content)


def _add_page_to_manifest_locked(filename: str, title: str, description: str = '', content: str = '') -> dict:
    """Inner implementation — caller must hold _manifest_lock."""
    manifest = load_canvas_manifest()
    page_id = Path(filename).stem
    category = suggest_category(title, content)

    # Stamp the tenant's active canvas style — the serve-time base-CSS injection
    # follows the style the page was authored under (legacy pages keep dark).
    from services.canvas_styles import get_active_style_id
    active_style = get_active_style_id()

    # Extract canonical icon from the page HTML meta tag
    page_icon = extract_page_icon(content) if content else None
    if not page_icon:
        page_icon = extract_page_icon_from_file(CANVAS_PAGES_DIR / filename)

    is_new_page = False
    if page_id in manifest['pages']:
        # Page already exists — preserve user-customised state (description, starred, etc.)
        existing = manifest['pages'][page_id]
        manifest['pages'][page_id] = {
            **existing,
            'filename': filename,
            'modified': datetime.now().isoformat(),
            # Only update display_name if one is explicitly provided
            'display_name': title if title else existing.get('display_name', page_id),
            # Never clear description — it may hold serialised desktop state or notes
            'description': description[:200] if description else existing.get('description', ''),
        }
        # Update icon from page HTML if present (page is source of truth)
        if page_icon:
            manifest['pages'][page_id]['icon'] = page_icon
        # Rewritten pages are re-authored under the current active style
        if active_style:
            manifest['pages'][page_id]['style'] = active_style
    else:
        is_new_page = True
        manifest['pages'][page_id] = {
            'filename': filename,
            'display_name': title,
            'description': description[:200] if description else '',
            'category': category,
            'tags': [],
            'created': datetime.now().isoformat(),
            'modified': datetime.now().isoformat(),
            'starred': False,
            'is_public': False,
            # UNLOCKED, EXPLICITLY (#477, 2026-10-14). This reverses the 2026-08-29
            # lock-by-default (e3b9c5e): that made every page an agent created need
            # an admin click before the agent could deliver it, and a finished,
            # paid-for deliverable sat undeliverable for hours. Publishing a page
            # is the tenant agent's own self-service action: the page stays
            # PRIVATE until the agent flips is_public (30s cooldown below), and an
            # admin can still LOCK any page from the admin dashboard — the lock
            # is an explicit opt-in, not the default. The key is always written so
            # the guard never has to guess (an ABSENT key still reads as locked).
            'is_locked': False,
            'voice_aliases': generate_voice_aliases(title),
            'access_count': 0,
        }
        if active_style:
            manifest['pages'][page_id]['style'] = active_style
        if page_icon:
            manifest['pages'][page_id]['icon'] = page_icon
    if category not in manifest['categories']:
        manifest['categories'][category] = {
            'name': category.title(),
            'icon': CATEGORY_ICONS.get(category, '📄'),
            'color': CATEGORY_COLORS.get(category, '#4a9eff'),
            'pages': [],
        }
    if page_id not in manifest['categories'][category]['pages']:
        manifest['categories'][category]['pages'].append(page_id)
    if page_id in manifest.get('uncategorized', []):
        manifest['uncategorized'].remove(page_id)

    # Auto-inject new pages into the desktop state so they appear as icons
    # even when the desktop page isn't actively open in the browser
    if is_new_page and page_id != 'desktop':
        _inject_page_into_desktop_state(manifest, page_id)

    save_canvas_manifest(manifest)
    return manifest['pages'][page_id]


def _inject_page_into_desktop_state(manifest: dict, page_id: str) -> None:
    """Inject a newly created page into the desktop's serialised state.

    The desktop stores its icon layout in the 'description' field of the
    'desktop' page entry as a JSON blob with desktopPages, knownPages, etc.
    When a page is created while the desktop isn't open, it would never get
    added.  This ensures every new page appears as a desktop icon immediately.
    """
    desktop_entry = manifest.get('pages', {}).get('desktop')
    if not desktop_entry:
        return
    desc = desktop_entry.get('description', '')
    if not desc:
        return
    try:
        state = json.loads(desc)
    except (json.JSONDecodeError, TypeError):
        return

    changed = False
    known = state.get('knownPages', [])
    desktop_pages = state.get('desktopPages', [])
    hidden = state.get('hiddenPages', [])
    recycle = state.get('recycleBin', [])

    if page_id not in known:
        known.append(page_id)
        changed = True
    # Add to desktop unless user previously recycled/hid it
    if page_id not in desktop_pages and page_id not in hidden and page_id not in recycle:
        desktop_pages.append(page_id)
        changed = True

    if changed:
        state['knownPages'] = known
        state['desktopPages'] = desktop_pages
        desktop_entry['description'] = json.dumps(state)


def track_page_access(page_id: str) -> None:
    """Track when a page is accessed (for recently viewed)."""
    with _manifest_lock:
        manifest = load_canvas_manifest()
        if page_id in manifest['pages']:
            manifest['pages'][page_id]['access_count'] = manifest['pages'][page_id].get('access_count', 0) + 1
            recently = manifest.get('recently_viewed', [])
            if page_id in recently:
                recently.remove(page_id)
            recently.insert(0, page_id)
            manifest['recently_viewed'] = recently[:20]
            save_canvas_manifest(manifest)


# ---------------------------------------------------------------------------
# Blueprint
# ---------------------------------------------------------------------------

canvas_bp = Blueprint('canvas', __name__)
logger = logging.getLogger(__name__)


@canvas_bp.route('/api/canvas/update', methods=['POST'])
def canvas_update():
    """
    Canvas Display Proxy — forward display commands to Canvas SSE server.
    POST /api/canvas/update
    Body: {"displayOutput": {"type": "page|image|status", "path": "/pages/xyz.html", "title": "Title"}}
    """
    try:
        data = request.get_json()
        if not data or 'displayOutput' not in data:
            return jsonify({'error': 'Missing displayOutput'}), 400

        display_output = data['displayOutput']
        display_type = display_output.get('type')
        path = display_output.get('path', '')
        title = display_output.get('title', '')

        logger.info(f'Canvas update: {display_type} - {title}')

        if display_type == 'page' and path:
            update_canvas_context(path, title)
            logger.info(f'Canvas context updated: {path}')

        try:
            canvas_response = http_requests.post(
                f'http://localhost:{CANVAS_SSE_PORT}/update',
                json=data,
                headers={'Content-Type': 'application/json'},
                timeout=5,
            )
            if canvas_response.status_code != 200:
                logger.warning(f'Canvas SSE server error: {canvas_response.status_code}')
        except Exception as sse_exc:
            # SSE server not running — canvas context already updated above, non-fatal
            logger.debug(f'Canvas SSE not available (no live display): {sse_exc}')

        return jsonify({'success': True, 'message': 'Canvas updated successfully'})

    except Exception as exc:
        logger.error(f'Canvas update error: {exc}')
        return jsonify({'error': 'Canvas update failed'}), 500


@canvas_bp.route('/api/canvas/show', methods=['POST'])
def canvas_show_page():
    """
    Quick helper to show a page on canvas.
    POST /api/canvas/show
    Body: {"type": "page", "path": "/pages/test.html", "title": "My Page"}
    """
    try:
        data = request.get_json()
        path = data.get('path', '')
        if not path:
            return jsonify({'error': 'Missing path'}), 400
        # Delegate to canvas_update (same logic, wraps displayOutput format)
        return canvas_update()
    except Exception as exc:
        logger.error(f'Canvas show error: {exc}')
        return jsonify({'error': 'Canvas operation failed'}), 500


@canvas_bp.route('/canvas-proxy')
def canvas_proxy():
    """Proxy Canvas live.html to serve over HTTPS; rewrites SSE/session URLs."""
    try:
        canvas_path = '/var/www/canvas-display/canvas/live.html'
        with open(canvas_path, 'r') as f:
            html_content = f.read()
        html_content = html_content.replace(f'http://localhost:{CANVAS_SSE_PORT}/events', '/canvas-sse/events')
        html_content = html_content.replace('http://localhost:3030/events', '/canvas-sse/events')
        html_content = html_content.replace('/sse/events', '/canvas-sse/events')
        html_content = html_content.replace('/api/session/', '/canvas-session/')
        return Response(html_content, mimetype='text/html')
    except Exception as exc:
        logger.error(f'Canvas proxy error: {exc}')
        return '<html><body><h1>Canvas Error</h1><p>Internal server error</p></body></html>', 500


@canvas_bp.route('/canvas-sse/<path:path>')
def canvas_sse_proxy(path):
    """Proxy SSE events from Canvas server."""
    try:
        resp = http_requests.get(
            f'http://localhost:{CANVAS_SSE_PORT}/{path}',
            stream=True,
            headers={'Accept': 'text/event-stream'},
        )

        def generate():
            for chunk in resp.iter_content(chunk_size=1024):
                if chunk:
                    yield chunk

        return Response(
            generate(),
            mimetype='text/event-stream',
            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
        )
    except Exception as exc:
        logger.debug(f'Canvas SSE not available: {exc}')
        return jsonify({'error': 'Canvas SSE not available'}), 503


def _safe_canvas_path(base: str, user_path: str) -> Path | None:
    """Resolve user_path inside base, rejecting path traversal."""
    try:
        base_p = Path(base).resolve()
        resolved = (base_p / user_path).resolve()
        if base_p == resolved or base_p in resolved.parents:
            return resolved
    except Exception:
        pass
    return None


# ── Public-page asset references (default-deny for /pages/ assets) ──────────────────────────────────────────────
# A token in page text that names a file of an embeddable type: src="a.png", url(./b.webp), srcset="c.png 2x",
# content="https://x.jam-bot.com/pages/og.png", "/pages/sub/d.svg". Commas, quotes, parens, whitespace end a token.
_ASSET_REF_RE = re.compile(
    r'([^\s"\'()<>,`=]+?\.(?:' + '|'.join(sorted(_CANVAS_OPEN_ASSET_EXTS, key=len, reverse=True)) + r'))'
    r'(?=[?#"\'()\s<>,`;]|$)', re.IGNORECASE)
_ASSET_REF_SCAN_EXTS = frozenset({'html', 'css', 'svg', 'js', 'mjs', 'webmanifest'})   # text that can name more assets
_ASSET_REF_MAX_BYTES = 4 * 1024 * 1024
_ASSET_REF_MAX_DEPTH = 3
_ASSET_REF_MAX_AGE_S = 30   # CSS/JS a public page pulls in are not in the signature: rescan at least this often
_public_asset_cache = {'sig': None, 'refs': frozenset(), 'uploads': frozenset(), 'at': 0.0}
_public_asset_lock = threading.Lock()


def _resolve_upload_ref(token, base_dir):
    """UPLOADS_DIR-relative path a reference points at, or None if it is not under /uploads/.

    The /uploads/ sibling of _resolve_asset_ref: '/uploads/a.jpg', 'https://<any host>/uploads/a.jpg' (an og:image)
    and a page-relative '../uploads/a.jpg' all name 'a.jpg'. The host of an absolute URL is not checked: the page is
    this tenant's own content, and naming a file by host is no more a publication than naming it by path."""
    from urllib.parse import unquote
    import posixpath
    t = unquote(token.strip())
    m = re.match(r'^(?:[a-z][a-z0-9+.-]*:)?//[^/]+(/.*)$', t, re.IGNORECASE)   # absolute or protocol-relative URL
    if m:
        t = m.group(1)
    elif re.match(r'^[a-z][a-z0-9+.-]*:', t, re.IGNORECASE):                  # data:, blob:, mailto: ...
        return None
    if not t.startswith('/'):
        t = posixpath.join('/pages', base_dir, t) if base_dir else posixpath.join('/pages', t)
    t = posixpath.normpath(t)
    if not t.startswith('/uploads/'):
        return None
    rel = t[len('/uploads/'):]
    if not rel or rel.startswith('.') or '/.' in rel or '..' in rel.split('/'):
        return None
    return rel


def _resolve_asset_ref(token, base_dir):
    """Canvas-pages-relative path a reference points at, or None if it is not under /pages/."""
    from urllib.parse import unquote
    import posixpath
    t = unquote(token.strip())
    m = re.match(r'^(?:[a-z][a-z0-9+.-]*:)?//[^/]+(/.*)$', t, re.IGNORECASE)   # absolute or protocol-relative URL
    if m:
        t = m.group(1)
    elif re.match(r'^[a-z][a-z0-9+.-]*:', t, re.IGNORECASE):                  # data:, blob:, mailto: ...
        return None
    if t.startswith('/'):
        if not t.startswith('/pages/'):
            return None
        rel = t[len('/pages/'):]
    else:
        rel = posixpath.join(base_dir, t) if base_dir else t
    rel = posixpath.normpath(rel)
    if rel in ('.', '') or rel.startswith('../') or rel == '..' or rel.startswith('/'):
        return None
    return rel


def _public_page_files(manifest):
    """Canvas-pages-relative filenames of pages served WITHOUT a session (is_public pages).

    Same rule as the page gate in canvas_pages_proxy, which decides by the URL's stem: the public file is
    '<page_id>.html'. Never the manifest's 'filename' field -- the manifest is agent-writable, and a public entry
    whose filename named a PRIVATE page would open that page's assets while the page itself stayed private.
    """
    names = set()
    for page_id, meta in (manifest.get('pages') or {}).items():
        page_id = str(page_id)
        if not page_id or '/' in page_id or '\\' in page_id or page_id.startswith('.'):
            continue                                    # the gate's stem can never equal such an id
        if isinstance(meta, dict) and meta.get('is_public') is True:
            names.add(f'{page_id}.html')
    return sorted(names)


def _public_asset_refs():
    """Set of canvas-pages-relative asset paths referenced by a page that is served without a session.

    Recomputed whenever the manifest or any public page changes (and at least every _ASSET_REF_MAX_AGE_S, for the
    CSS/JS those pages pull in); files are read
    no-follow (canvas-pages is agent-writable). Fails CLOSED: an unreadable page contributes nothing.
    """
    manifest = load_canvas_manifest()
    roots = _public_page_files(manifest)
    sig_parts = []
    try:
        sig_parts.append(CANVAS_MANIFEST_PATH.stat().st_mtime_ns)
    except OSError:
        sig_parts.append(None)
    for name in roots:
        try:
            st = Anchored(CANVAS_PAGES_DIR, name).lstat()
            sig_parts.append((name, st.st_mtime_ns, st.st_size))
        except (OSError, UnsafePath, ValueError):
            sig_parts.append((name, None))
    sig = (str(CANVAS_PAGES_DIR), tuple(sig_parts))
    with _public_asset_lock:
        if _public_asset_cache['sig'] == sig and time.monotonic() - _public_asset_cache['at'] < _ASSET_REF_MAX_AGE_S:
            return _public_asset_cache['refs']
    import posixpath
    refs, uploads, seen = set(), set(), set()
    frontier = [(name, 0) for name in roots]
    while frontier:
        name, depth = frontier.pop()
        if name in seen:
            continue
        seen.add(name)
        try:
            text = Anchored(CANVAS_PAGES_DIR, name).read_bytes(max_bytes=_ASSET_REF_MAX_BYTES).decode('utf-8', 'replace')
        except Exception:                               # noqa: BLE001 -- missing / symlink / too big: contributes nothing
            continue
        base_dir = posixpath.dirname(name)
        for token in _ASSET_REF_RE.findall(text):
            up = _resolve_upload_ref(token, base_dir)
            if up:
                uploads.add(up)
                continue
            rel = _resolve_asset_ref(token, base_dir)
            if not rel:
                continue
            refs.add(rel)
            ext = rel.rsplit('.', 1)[-1].lower()
            if ext in _ASSET_REF_SCAN_EXTS and depth < _ASSET_REF_MAX_DEPTH:
                frontier.append((rel, depth + 1))
    frozen = frozenset(refs)
    with _public_asset_lock:
        _public_asset_cache['sig'] = sig
        _public_asset_cache['refs'] = frozen
        _public_asset_cache['uploads'] = frozenset(uploads)
        _public_asset_cache['at'] = time.monotonic()
    return frozen


def public_upload_refs():
    """Set of UPLOADS_DIR-relative files that a page served without a session embeds (<img>, <video>, poster,
    og:image ...). routes/static_files.py serves exactly these single files to an anonymous viewer: /uploads/ media
    follows its page's is_public, the same rule the /pages/ asset gate applies (SEC-094). Measured 2026-12-07 on
    a tenant: a public page opened from a shared link, signed out, would get 401 on all 11 of its photos and videos
    under UPLOADS_AUTH_MODE=enforce, and so would the link-preview fetchers reading its og:image.
    Same scan and cache as _public_asset_refs; fails closed (an unreadable page names nothing)."""
    _public_asset_refs()
    with _public_asset_lock:
        return _public_asset_cache['uploads']


_TRAILING_PUNCT_PAGE_RE = re.compile('(.+\\.html)[.,;:!)\\]}>\'"\u2019\u201d\u2026]+')


def _upload_grant_for_viewer(viewer_id):
    """A grant to START chunked uploads (routes/static_files.py), embedded in a page only when
    the viewer is signed in. A canvas page holds at best one pushed 60 s Clerk token and a page
    opened from a texted link holds none, so the authenticated page serve is the moment to
    hand over the credential. None when no login is configured (start needs none then) or the
    viewer is anonymous (a public page never hands an anonymous visitor an upload grant)."""
    from routes.static_files import _clerk_configured, mint_upload_grant
    if not _clerk_configured():
        return None
    if not viewer_id:
        from services.auth import get_token_from_request, verify_clerk_token
        token = get_token_from_request()
        viewer_id = verify_clerk_token(token) if token else None
    if not viewer_id:
        return None
    try:
        return mint_upload_grant()
    except Exception as exc:  # never fail a page serve over the grant
        logger.warning('[canvas] could not mint upload grant: %s', exc)
        return None


# ── Asset grant for a private page opened top-level (follow-up to SEC-094) ─────────────────────────────────────────
# A private page opened straight from a texted link runs top-level, outside the app shell. The shell rewrites the
# 60 s Clerk __session cookie every 50 s (src/app.js _syncSessionCookie); a top-level canvas page has nothing that
# does, so once the token it arrived with expires, every asset the browser fetches later (a lazy <img> below the
# fold, a video seek = a new Range request) would 401 under the default-deny asset gate. Measured 2026-11-21: the
# served page carries no Clerk script, and services/auth.verify_clerk_token has no leeway.
# Fix: when the private-page gate has verified a viewer, it also sets this signed, tenant-bound, HttpOnly cookie,
# scoped to /pages/. The asset-type gate accepts it; nothing else does (pages, _data/, json/pdf/md still need Clerk).
_ASSET_GRANT_COOKIE = 'ovu_canvas_assets'
_ASSET_GRANT_RE = re.compile(r'^a1\.([0-9]{1,12})\.([0-9a-f]{16})\.([0-9a-f]{64})$')


def _asset_grant_ttl_s() -> int:
    try:
        return max(60, int(float(os.getenv('OVU_CANVAS_ASSET_GRANT_TTL_H', '12')) * 3600))
    except ValueError:
        return 12 * 3600


def _mint_asset_grant() -> str:
    """Grant to load /pages/ ASSETS (not pages), minted only for a viewer the page gate verified.

    Same per-instance private key and tenant binding as the chunked-upload grant (routes/static_files.py),
    under its own purpose label, so neither grant can stand in for the other or verify on another tenant."""
    import secrets
    from routes.static_files import _chunk_sig, _chunk_tenant
    exp = int(time.time()) + _asset_grant_ttl_s()
    nonce = secrets.token_hex(8)
    return f'a1.{exp}.{nonce}.{_chunk_sig("canvas-assets", exp, nonce, _chunk_tenant())}'


def _asset_grant_ok(token) -> bool:
    """True only for an unexpired grant this instance minted for this tenant. Fails closed."""
    try:
        m = _ASSET_GRANT_RE.match((token or '').strip())
        if not m:
            return False
        exp, now = int(m.group(1)), time.time()
        if exp <= now or exp > now + _asset_grant_ttl_s() + 60:
            return False
        import hmac as _hmac
        from routes.static_files import _chunk_sig, _chunk_tenant
        return _hmac.compare_digest(_chunk_sig('canvas-assets', exp, m.group(2), _chunk_tenant()), m.group(3))
    except Exception as exc:                            # noqa: BLE001 -- fail closed
        logger.warning('[canvas] asset grant check failed: %s', exc)
        return False


_UPLOADS_MEDIA_RECOVER_JS = None


def _uploads_media_recover_script() -> bytes:
    """The inline <script> that brings an owner's /uploads/ media back after their session went stale (SEC-062).

    The owner-media cookie (ovu_upload_assets) lapses after its TTL and stops verifying when the instance's signing
    key changes (a recreated container), and a top-level canvas page never refreshes the ~60 s __session token. The
    server then answers the media 401, correctly, and nothing on the page used to notice. The script (one source,
    src/core/uploadsMediaRecover.js, also used by the shell) probes a failed /uploads/ URL, and only on a 401 asks
    POST /api/uploads/grant for a fresh grant with a fresh Clerk token, then reloads the element once; a top-level
    page whose grant is refused goes through the sign-in shell once. Auth is unchanged: the server still mints only
    for a session that verifies. Read once; b"" (no injection, page still served) while the file is unreadable."""
    global _UPLOADS_MEDIA_RECOVER_JS
    if _UPLOADS_MEDIA_RECOVER_JS is None:
        try:
            from services.paths import APP_ROOT
            src = (APP_ROOT / 'src' / 'core' / 'uploadsMediaRecover.js').read_bytes()
            if b'</script' in src.lower():
                raise ValueError('script body would close its own <script> tag')
            _UPLOADS_MEDIA_RECOVER_JS = (b'<script id="canvas-media-recover">' + src
                                         + b'\n;globalThis.ovuInstallUploadsMediaRecover'
                                           b'&&globalThis.ovuInstallUploadsMediaRecover(window);</script>')
        except Exception as exc:                        # noqa: BLE001 -- never fail a page serve over it
            logger.warning('[canvas] uploads media recovery script unavailable: %s', exc)
            return b''
    return _UPLOADS_MEDIA_RECOVER_JS


def canvas_asset_rate_exempt() -> bool:
    """True when this request is a canvas-page ASSET GET the viewer is already allowed to load.

    app.py registers it as the Flask-Limiter request_filter. The 200/minute default limit is one
    bucket per endpoint, and every /pages/ file is the same endpoint (canvas_pages_proxy): a
    scroll animation built from frame images (acme-3d-demo: ~1072 files) 429'd its own signed-in
    owner halfway through the first load (2026-12-02). Exempted ONLY when the asset gate in
    canvas_pages_proxy would let the request through (grant cookie, public-page reference, or a
    verified Clerk session), so an anonymous caller probing private assets keeps the limit, the
    view still runs its own gate, and HTML pages, _data/ and every /api/ route keep their limits.
    Fails closed (limited) on any error.
    """
    try:
        if request.method not in ('GET', 'HEAD'):
            return False
        req_path = request.path
        if not req_path.startswith('/pages/'):
            return False
        path = req_path[len('/pages/'):]
        if not path or path.startswith('_data/') or '/_data/' in path:
            return False
        name = Path(path).name
        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        if ext not in _CANVAS_OPEN_ASSET_EXTS:
            return False
        if not CANVAS_REQUIRE_AUTH:
            return True                                  # self-hosted: every asset is open anyway
        if _asset_grant_ok(request.cookies.get(_ASSET_GRANT_COOKIE)):
            return True
        import posixpath as _pp
        if _pp.normpath(path) in _public_asset_refs():
            return True
        from services.auth import get_token_from_request, verify_clerk_token
        token = get_token_from_request()
        return bool(token and verify_clerk_token(token))
    except Exception as exc:                            # noqa: BLE001 -- fail closed: keep the limit
        logger.warning('[canvas] asset rate-limit exemption check failed: %s', exc)
        return False


def _platform_page_reserved(name) -> bool:
    """True for a page file name a business-backend pack ships (served only from the image, on the staff origin)."""
    try:
        from routes.biz import platform_page_names
        return Path(str(name)).name.lower() in {n.lower() for n in platform_page_names()}
    except Exception:
        logger.warning('[canvas] platform page names unavailable', exc_info=True)
        return False


def _page_view_gate(path: str, redirect_html: bool = True):
    """THE is_public decision for one canvas page, as ``(denied_response_or_None, viewer_id_or_None)``.

    Single source of truth for "may this caller see this page's HTML": /pages/<page>.html AND every route that
    returns a page's content another way (its version history, 2026-11-27) call this, so the page and its
    history are refused or allowed together. CANVAS_REQUIRE_AUTH off (self-hosted default) -> open. A page
    whose manifest entry (keyed by stem) says is_public -> open. Anything else -- including an id with no
    manifest entry, and the app's own screens (_CANVAS_OS_PAGES) -- needs a verified Clerk session.
    """
    if not CANVAS_REQUIRE_AUTH:
        return None, None
    page_id = Path(path).stem
    manifest = load_canvas_manifest()
    page_meta = manifest.get('pages', {}).get(page_id, {})
    if page_meta.get('is_public', False):
        return None, None
    from services.auth import get_token_from_request, verify_clerk_token
    token = get_token_from_request()
    has_cookie = bool(request.cookies.get('__session'))
    has_header = bool(request.headers.get('Authorization', '').startswith('Bearer '))
    logger.info('[canvas-auth] page=%s cookie=%s header=%s token=%s',
                path, has_cookie, has_header, bool(token))
    user_id = verify_clerk_token(token) if token else None
    if not user_id:
        logger.warning('[canvas-auth] DENIED page=%s (no valid token)', path)
        answer = signed_out_page(path.lower() in _CANVAS_OS_PAGES) if redirect_html else None
        return (('Unauthorized', 401) if answer is None else answer), None
    return None, user_id


def _agent_key_presented() -> bool:
    """The tenant's own agent key (X-Agent-Key == AGENT_API_KEY), compared in constant time. app.py's gate accepts
    it on every non-admin path; the canvas-pages skill tells the agent to list a page's versions with it."""
    import hmac as _hmac
    expected = os.getenv('AGENT_API_KEY', '').strip()
    presented = request.headers.get('X-Agent-Key', '')
    return bool(expected and presented
                and _hmac.compare_digest(presented.encode('utf-8'), expected.encode('utf-8')))


def _page_history_denied(page_id: str):
    """401 when the caller may not see ``page_id``'s HTML via /pages/ (same _page_view_gate), else None.

    Version history IS page content (every saved version's full HTML), so it follows the page's is_public. An API
    caller gets a plain 401, never the sign-in redirect /pages/ gives a browser navigation.
    """
    if CANVAS_REQUIRE_AUTH and _agent_key_presented():
        return None
    stem = page_id[:-5] if page_id.endswith('.html') and len(page_id) > 5 else page_id
    denied, _viewer = _page_view_gate(stem + '.html', redirect_html=False)
    return denied


# Shown in the app's page frame when a page is not there. The two buttons talk to the app around it, so somebody who
# opened the link outside the app does not get them.
_PAGE_MISSING = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Page not found</title>
<style>
body{margin:0;min-height:100vh;box-sizing:border-box;padding:24px;display:flex;align-items:center;justify-content:center;
background:#0d0f1a;color:#e5e7eb;font:17px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:420px;width:100%}
h1{margin:0 0 12px;font-size:24px;line-height:1.25}
p{margin:0 0 24px;overflow-wrap:anywhere}
div{display:flex;flex-wrap:wrap;gap:12px}
div[hidden]{display:none}
button{flex:1 1 170px;min-height:48px;padding:8px 18px;border:1px solid #6b7280;border-radius:10px;background:none;color:inherit;font:inherit;cursor:pointer}
button.first{background:#0a6ed1;border-color:#0a6ed1;color:#fff;font-weight:600}
button:focus-visible{outline:2px solid #4aa3ff;outline-offset:2px}
</style></head><body><main>
<h1>Page not found</h1>
<p>There is no page called &ldquo;<span id="name">%s</span>&rdquo;. It may have a new name, or it was removed.</p>
<div id="ways" hidden><button type="button" class="first" id="all">All pages</button><button type="button" id="ask">Ask the assistant</button></div>
</main><script>
(function () {
  var inApp = false;
  try { inApp = window.parent !== window && window.parent.location.origin === location.origin; } catch (e) { /* another site */ }
  if (!inApp) return;
  function tell(what) { what.type = 'canvas-action'; window.parent.postMessage(what, location.origin); }
  document.getElementById('all').onclick = function () { tell({ action: 'menu' }); };
  document.getElementById('ask').onclick = function () {
    var name = document.getElementById('name').textContent;
    tell({ action: 'speak', userInitiated: true, text: 'I wanted to open the page "' + name + '", but it is not there. Can you find it for me?' });
    tell({ action: 'close' });
  };
  document.getElementById('ways').hidden = false;
}());
</script></body></html>"""


def _page_missing(path: str):
    """404 for something under /pages/. A page says which one is missing and offers two ways on; other files stay plain."""
    name = Path(path).name
    if Path(name).suffix.lower() not in ('', '.html', '.htm'):
        return 'Page not found', 404
    words = re.sub(r'[-_\s]+', ' ', re.sub(r'\.html?$', '', name, flags=re.I)).strip()[:80] or 'this one'
    resp = Response(_PAGE_MISSING.replace('%s', html_module.escape(words), 1), status=404, mimetype='text/html')
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'       # the page can be there a minute later
    resp.headers['CDN-Cache-Control'] = 'no-store'
    resp.headers['Cloudflare-CDN-Cache-Control'] = 'no-store'
    return resp


@canvas_bp.route('/pages/<path:path>')
def canvas_pages_proxy(path):
    """Serve files from Canvas pages directory.

    Access control:
    - If CANVAS_REQUIRE_AUTH=true: pages with is_public=False require a valid Clerk session token.
    - Default (self-hosted): all pages served without auth.
    """
    # Trailing punctuation glued to a page link (2026-11-07). Agents end sentences with the URL, so the
    # owner copies "…/pages/x.html." and gets a 404 forever. Measured on one tenant 2026-11-03 22:00-22:04Z:
    # three 404s on "brand-post-checklist.html." for a page that had served 200 since 21:42:33; the agent
    # then invented an "index registration delay" to explain it. Normalise to the clean URL BEFORE any gate,
    # and unconditionally (not only when the page exists), so the redirect reveals nothing about which
    # pages exist; the clean URL then gets the normal auth / 404 handling.
    _m = _TRAILING_PUNCT_PAGE_RE.fullmatch(path)
    if _m:
        _qs = request.query_string.decode('utf-8', errors='replace')
        return redirect('/pages/' + _m.group(1) + ('?' + _qs if _qs else ''), code=301)
    if _platform_page_reserved(path):
        # A file the agent dropped under a platform staff page's name is never served as a canvas page
        # (review M4): the real one lives on the staff origin only.
        return jsonify({'error': 'Not found', 'code': 'platform_page_reserved'}), 404
    _parts_check = [p for p in path.replace('\\', '/').split('/') if p]
    if any(p in ('.pending', '.review-history') for p in _parts_check):
        return jsonify({'error': 'Not found'}), 404
    from services import extensions as _extensions
    _ext_redirect = _extensions.match_legacy_redirect('/pages/' + path, request.args)
    if _ext_redirect is not None:
        return redirect(_ext_redirect[0], code=_ext_redirect[1])
    try:
        # Auth check — only when explicitly enabled (opt-in for self-hosted deployments)
        # Non-HTML assets (images, icons, CSS) are open ONLY when a public page references them (below)
        _is_html = path.endswith('.html')
        _viewer_id = None   # set when the private-page gate below verified a session
        _closed = False     # a file without an extension, asked for without a session
        # _data/ under /pages/ bypasses the *.html gate entirely -- gate it here too.
        if CANVAS_REQUIRE_AUTH and (path.startswith('_data/') or '/_data/' in path):
            denied = _canvas_data_denied(path)
            if denied:
                return denied
        # NON-ASSET FILES under /pages/ (2026-09-15). The *.html gate below used to wave every other type through
        # as an "embedded resource". Measured on the fleet, that served to anyone with the URL: 900 page BACKUPS
        # (*.html.bak-* as octet-stream = full old page HTML), 116 .htm pages, and plans/data such as seo-plan.json,
        # website-plan.md, email-data.json and a brand-plan .pdf. Only real asset types stay open. Measured before
        # this change: 0 of 45 public pages reference an existing non-asset file outside _data/.
        if CANVAS_REQUIRE_AUTH and not _is_html and not (path.startswith('_data/') or '/_data/' in path):
            _name = Path(path).name
            _ext = _name.rsplit('.', 1)[-1].lower() if '.' in _name else ''
            if _ext in _CANVAS_OPEN_ASSET_EXTS:
                # Embeddable asset: open only if a page served without a session references it (the asset
                # follows its page's is_public); otherwise it needs a session, exactly like a private page.
                # Nonexistent names get the same 401, so the gate does not reveal which assets exist.
                import posixpath as _pp
                if (_pp.normpath(path) not in _public_asset_refs()
                        and not _asset_grant_ok(request.cookies.get(_ASSET_GRANT_COOKIE))):
                    denied = _canvas_data_denied(path)
                    if denied:
                        # A texted direct link to an image is a browser navigation: send it to sign-in like a
                        # private page does; an embedded <img>/<script> fetch gets the plain 401.
                        if request.headers.get('Accept', '').startswith('text/html'):
                            return redirect('/?redirect=/pages/' + path)
                        return denied
            elif '.' not in _name:
                # A short page address or a file without an extension. Without a session such a file is not served,
                # and the address is answered below by the page's own rule, whether the file is there or not.
                _closed = _canvas_data_denied(path) is not None
            else:
                _target = _safe_canvas_path(str(CANVAS_PAGES_DIR), path)
                if _ext or (_target is not None and _target.is_file()):
                    denied = _canvas_data_denied(path)
                    if denied:
                        return denied
        if CANVAS_REQUIRE_AUTH and _is_html:
            # The page's is_public decision lives in _page_view_gate, shared with its version history.
            denied, _viewer_id = _page_view_gate(path)
            if denied is not None:
                return denied

        # P7-T3 security: prevent path traversal
        resolved = _safe_canvas_path(str(CANVAS_PAGES_DIR), path)
        if resolved is None:
            return 'Invalid path', 400
        # Slug-only URLs (no extension): redirect to .html so shared client links work.
        # is_file(), not exists(): a DIRECTORY with the same name as a page (pages/foo/ beside foo.html) used to
        # block this redirect and then 500 on open() ('Is a directory'). Measured on one tenant 2026-10-26.
        if (_closed or not resolved.is_file()) and not path.endswith('.html') and '.' not in Path(path).name:
            # The page's own rule first: without a sign-in only a public page's address is answered differently.
            denied, _ = _page_view_gate(path + '.html')
            if denied is not None:
                return denied
            html_resolved = _safe_canvas_path(str(CANVAS_PAGES_DIR), path + '.html')
            if html_resolved and html_resolved.is_file():   # same rule as the outer checks (review, PR #561)
                return redirect('/pages/' + path + '.html', code=301)
            if _closed:
                return 'Page not found', 404
        if resolved.is_file():
            # HTML files need custom processing (script stripping, CSS/error injection)
            # canvas-pages is agent-writable: read/serve from ONE no-follow open of
            # the requested path (review 2 of PR #597, H-C); a symlink is a 404.
            try:
                _page = Anchored(CANVAS_PAGES_DIR, path)
            except UnsafePath:
                return _page_missing(path)
            if path.endswith('.html'):
                try:
                    content = _page.read_bytes(max_bytes=32 * 1024 * 1024)
                    _page_st = _page.lstat()
                except (OSError, UnsafePath):
                    return _page_missing(path)
                # Tailwind CDN is allowed through — CSP controls script loading.
                import re as _re
                content_str = content.decode('utf-8', errors='replace')
                content = content_str.encode('utf-8')

                # Inject base-theme fallback + padding for UI chrome clearance.
                # Edge tabs are 44px wide on left+right — safe area is 52px each side.
                # CSS custom props let fixed/absolute elements also honour the safe area.
                # Colors come from the style the page was authored under (canvas
                # style system); pages with no style stamp get the legacy dark base.
                # Color rules are :where()-wrapped (zero specificity) so page-authored
                # CSS always wins — see services/canvas_styles.py.
                from services.canvas_styles import base_css_for
                _page_style = None
                try:
                    _style_manifest = load_canvas_manifest()
                    _page_style = _style_manifest.get('pages', {}).get(
                        Path(path).stem, {}).get('style')
                except Exception:
                    pass
                _base_css = base_css_for(_page_style)
                # Inject error bridge — posts JS errors back to parent for debugging
                _error_bridge = (
                    b'<script id="canvas-error-bridge">'
                    b"window.onerror=function(msg,src,line,col,err){"
                    b"window.parent.postMessage({type:'canvas-error',"
                    b"error:msg,source:src,line:line,col:col},location.origin);"
                    b"};"
                    b"window.addEventListener('unhandledrejection',function(e){"
                    b"window.parent.postMessage({type:'canvas-error',"
                    b"error:'Unhandled promise: '+e.reason},location.origin);"
                    b"});"
                    b'</script>'
                )
                # Inject nav() and speak() helpers into every page.
                # speak() marks the message userInitiated when it runs during a real user
                # gesture in this frame (transient user activation, or a trusted input event
                # where the browser lacks navigator.userActivation). The shell drops untagged
                # speaks within 15 s of a page load and allows one per minute after that, so
                # without the flag a button calling speak() was throttled like a page that
                # announces itself on open. Calls with no gesture (page load, timers that
                # outlive the activation) stay untagged and keep that throttle.
                # Everything these scripts send goes to location.origin: the app around the page has
                # the page's own address, and nobody else is meant to read it.
                _nav_helpers = (
                    b'<script id="canvas-nav-helpers">'
                    b'if(!window.nav){window.nav=function(p){'
                    b'window.parent.postMessage({type:"canvas-action",action:"navigate",page:p},location.origin);};}'
                    b'if(!window.speak){window.speak=function(t){'
                    b'var a=navigator.userActivation,e=window.event;'
                    b'var u=!!((a&&a.isActive)||(!a&&e&&e.isTrusted&&'
                    b'/^(click|pointerup|mouseup|touchend|keydown|keyup|submit|change)$/.test(e.type)));'
                    b'window.parent.postMessage({type:"canvas-action",action:"speak",text:t,userInitiated:u},location.origin);};}'
                    b'</script>'
                )
                # Inject auth token bridge — parent pushes fresh Clerk JWT,
                # canvas pages use it via authFetch() or _canvasAuthToken.
                # Taken only from the app: the window directly around this page, at this address. Not
                # from a website shown inside this page, the window that opened it, or another site.
                _auth_bridge = (
                    b'<script id="canvas-auth-bridge">'
                    b'window._canvasAuthToken=null;'
                    b'window.addEventListener("message",function(e){'
                    b'if(e.origin===location.origin&&e.source===window.parent&&e.data&&e.data.type==="auth-token"){'
                    b'window._canvasAuthToken=e.data.token;}});'
                    b'window.authFetch=function(url,opts){'
                    b'opts=opts||{};'
                    b'if(window._canvasAuthToken){'
                    b'opts.headers=Object.assign(opts.headers||{},{"Authorization":"Bearer "+window._canvasAuthToken});}'
                    b'return fetch(url,opts);};'
                    b'window.parent.postMessage({type:"canvas-action",action:"request-auth-token"},location.origin);'
                    b'</script>'
                )
                # Upload grant for a signed-in viewer: a cookie on every page (below), so any page's
                # plain fetch('/api/upload') keeps working after the 60 s token lapses; also a script
                # variable on the pages that do sliced uploads (bulk-image-uploader).
                _grant = _upload_grant_for_viewer(_viewer_id)
                _grant_js = b''
                if _grant and b'/api/upload/chunk' in content:
                    _grant_js = (b'<script id="canvas-upload-grant">window._canvasUploadGrant="'
                                 + _grant.encode('ascii') + b'";</script>')
                # Owner-media recovery (SEC-062): only for a viewer this serve verified, the same viewer the
                # /uploads/ grant cookie below is minted for. Never on an anonymous or public serve, so a public
                # page's visitor is never sent to sign-in. See src/core/uploadsMediaRecover.js.
                _recover_js = _uploads_media_recover_script() if _viewer_id else b''
                _inject = _base_css + _error_bridge + _grant_js + _recover_js
                if b'</head>' in content:
                    content = content.replace(b'</head>', _inject + b'</head>', 1)
                else:
                    content = _inject + content
                # Inject nav/speak helpers + auth bridge before </body>
                _body_inject = _nav_helpers + _auth_bridge
                # Company-system menu shell (JamBot client backend, phase 2): only for pages the
                # business registered (/api/biz/v1/registry/pages, shell != off). Injected here so
                # the page file never changes; returns b'' for every other page and on any error.
                try:
                    from routes.biz import shell_injection
                    _body_inject += shell_injection(path, content)
                except Exception:
                    logger.warning('[canvas] biz shell injection unavailable', exc_info=True)
                # Agent-change review bar (off by default via CANVAS_AGENT_REVIEW_ENABLED).
                # Shown only inside this page's own bar, never on OS pages and never to outsiders/agents.
                if path not in _CANVAS_OS_PAGES:
                    try:
                        if _canvas_review.is_enabled():
                            _viewer_is_human = False
                            if not _agent_key_presented():
                                if CANVAS_REQUIRE_AUTH:
                                    if _viewer_id:
                                        _viewer_is_human = True
                                    else:
                                        from services.auth import get_token_from_request, verify_clerk_token
                                        _tok = get_token_from_request()
                                        _viewer_is_human = bool(_tok and verify_clerk_token(_tok))
                                else:
                                    _viewer_is_human = True
                            if _viewer_is_human:
                                _body_inject += _canvas_review.review_bar_injection(
                                    CANVAS_PAGES_DIR, path, viewer_is_human=True,
                                )
                    except Exception:
                        logger.warning('[canvas] review bar injection unavailable', exc_info=True)
                if b'</body>' in content:
                    content = content.replace(b'</body>', _body_inject + b'</body>', 1)
                else:
                    content += _body_inject
                resp = Response(content, mimetype='text/html')
                if _grant:
                    try:
                        from routes.static_files import set_upload_grant_cookie
                        set_upload_grant_cookie(resp, _grant)
                    except Exception as exc:  # never fail a page serve over the grant
                        logger.warning('[canvas] could not set upload grant cookie: %s', exc)
                if _viewer_id:
                    # Verified viewer of a private page: let its assets keep loading after the 60 s Clerk
                    # token expires (see _ASSET_GRANT_COOKIE). Never set for an anonymous or public serve.
                    try:
                        resp.set_cookie(_ASSET_GRANT_COOKIE, _mint_asset_grant(), max_age=_asset_grant_ttl_s(),
                                        path='/pages/', secure=True, httponly=True, samesite='Strict')
                    except Exception as exc:  # never fail a page serve over the grant
                        logger.warning('[canvas] could not mint asset grant: %s', exc)
                    # Same, for the /uploads/ media the page embeds (SEC-062 owner-media grant, see
                    # routes/static_files.py UPLOAD_ASSET_COOKIE): its own cookie, scoped to /uploads/.
                    try:
                        from routes.static_files import (UPLOAD_ASSET_COOKIE, mint_upload_asset_grant,
                                                         upload_asset_grant_ttl_s)
                        resp.set_cookie(UPLOAD_ASSET_COOKIE, mint_upload_asset_grant(),
                                        max_age=upload_asset_grant_ttl_s(), path='/uploads/',
                                        secure=True, httponly=True, samesite='Strict')
                    except Exception as exc:  # never fail a page serve over the grant
                        logger.warning('[canvas] could not mint upload asset grant: %s', exc)
                resp.headers['Cache-Control'] = 'private, no-cache, no-store, must-revalidate, max-age=0'
                resp.headers['Pragma'] = 'no-cache'
                resp.headers['Expires'] = '0'
                resp.headers['CDN-Cache-Control'] = 'no-store'
                resp.headers['Cloudflare-CDN-Cache-Control'] = 'no-store'
                # ETag based on file mtime to force revalidation
                import os as _os
                _mtime = str(int(_page_st.st_mtime))
                resp.headers['ETag'] = '"canvas-' + _mtime + '"'
                # Canvas-specific CSP: allow inline scripts (interactive pages)
                # Canvas CSP: allow scripts and styles inline, allow API connections
                # for interactive apps (Awesome App Library etc.) that call AI APIs
                # directly from the browser with user's own API keys.
                # Deployment hosts come from CSP_TRUSTED_HOSTS (services/csp.py); a stock
                # install trusts none. Never hard-code a deployment's domain here.
                from services import csp as _csp
                _trusted = _csp.sources()
                _trusted_ws = _csp.sources(websockets=True)
                resp.headers['Content-Security-Policy'] = (
                    "default-src 'none'; "
                    # maps.googleapis.com + maps.gstatic.com: required by the `maps` skill's
                    # Google Maps JS canvas pages. Omitting them silently blanks every map
                    # (console-only CSP violation). Found 2026-07-24. Do NOT re-strip.
                    # cdn.jsdelivr.net in style-src: Monaco/xterm stylesheets (Code Blocks).
                    "script-src 'self' 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval' https://cdn.jsdelivr.net https://cdn.tailwindcss.com https://maps.googleapis.com https://maps.gstatic.com blob:" + _trusted + "; "
                    "style-src 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net" + _trusted + "; "
                    "img-src 'self' data: blob: https:; "
                    "media-src 'self' blob: https:; "
                    "font-src 'self' https://fonts.gstatic.com https://cdn.jsdelivr.net; "
                    "connect-src 'self' blob: "
                        "https://api.openai.com https://generativelanguage.googleapis.com "
                        "https://api.x.ai https://api.groq.com "
                        "https://api.together.xyz https://openrouter.ai "
                        "https://api.anthropic.com https://api.cohere.ai "
                        "https://api.dataforseo.com https://sandbox.dataforseo.com "
                        "https://maps.googleapis.com" + _trusted_ws + "; "
                    "worker-src blob:; "
                    "frame-src 'self' https://*.netlify.app https://midiviz.com "
                        "https://w.soundcloud.com https://bandcamp.com https://*.bandcamp.com" + _trusted
                )
                return resp
            else:
                # Non-HTML files served from canvas-pages/ — icons, JSON state,
                # backing images, generated audio, etc. Agents update these live
                # via the API, so caching breaks the "live updates" guarantee.
                # See docs/jambot/no-cache-policy.md.
                # NOTE: conditional=True is kept so range requests still work for
                # audio/video streaming playback; only the cache headers change.
                resp = _page.send(conditional=True)
                if resp is None:
                    return _page_missing(path)
                resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
                resp.headers['Pragma'] = 'no-cache'
                resp.headers['Expires'] = '0'
                resp.headers['CDN-Cache-Control'] = 'no-store'
                resp.headers['Cloudflare-CDN-Cache-Control'] = 'no-store'
                resp.headers['Accept-Ranges'] = 'bytes'
                return resp
        return _page_missing(path)
    except Exception as exc:
        logger.error(f'Canvas pages proxy error: {exc}')
        return 'Internal server error', 500


@canvas_bp.route('/images/<path:path>')
def canvas_images_proxy(path):
    """Serve files from Canvas images directory.

    NO-CACHE: see docs/jambot/no-cache-policy.md. Canvas images are
    agent-updatable surfaces.
    """
    try:
        # P7-T3 security: prevent path traversal
        resolved = _safe_canvas_path('/var/www/canvas-display/images', path)
        if resolved is None:
            return 'Invalid path', 400
        if resolved.exists():
            resp = send_file(resolved)
            resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
            resp.headers['Pragma'] = 'no-cache'
            resp.headers['Expires'] = '0'
            return resp
        return 'Image not found', 404
    except Exception as exc:
        logger.error(f'Canvas images proxy error: {exc}')
        return 'Internal server error', 500


# Dev server proxy for website preview in canvas
WEBSITE_DEV_PORT = int(os.getenv('WEBSITE_DEV_PORT', '15050'))


def _website_dev_location(dev_url, location):
    """The dev server's redirect as an address below /website-dev, or None to drop it.

    Kept: a path, a relative address, or a full address of the dev server itself.
    Dropped: any other host, port or scheme: the preview stays on the dev server.
    """
    value = (location or '').strip()
    if not value or any(ord(c) < 0x20 or ord(c) == 0x7f for c in value):
        return None
    try:
        target = urlsplit(urljoin(dev_url, value))
        local = (target.scheme in ('http', 'https')
                 and target.hostname in ('localhost', '127.0.0.1', '0.0.0.0', '::1')
                 and target.port == WEBSITE_DEV_PORT)
    except ValueError:
        return None
    if not local:
        return None
    path = target.path or '/'
    if path != '/website-dev' and not path.startswith('/website-dev/'):
        path = '/website-dev' + path
    query = f'?{target.query}' if target.query else ''
    fragment = f'#{target.fragment}' if target.fragment else ''
    return path + query + fragment


@canvas_bp.route('/website-dev', methods=['GET', 'POST', 'PUT', 'DELETE'], strict_slashes=False)
@canvas_bp.route('/website-dev/<path:path>', methods=['GET', 'POST', 'PUT', 'DELETE'])
def website_dev_proxy(path=''):
    """Proxy requests to the local website dev server (for HTTPS canvas compatibility).

    Auth: the normal app-wide gate (Clerk session or agent key).
    Redirects are passed back to the browser: one to the dev server's own pages is kept below
    /website-dev, any other is dropped.
    """
    import re as re_module
    try:
        dev_url = f'http://localhost:{WEBSITE_DEV_PORT}/{path}'
        if request.method == 'GET':
            resp = http_requests.get(dev_url, params=request.args, timeout=30, stream=True, allow_redirects=False)
        elif request.method == 'POST':
            resp = http_requests.post(dev_url, json=request.get_json(silent=True), data=request.get_data(), timeout=30, stream=True, allow_redirects=False)
        elif request.method == 'PUT':
            resp = http_requests.put(dev_url, json=request.get_json(silent=True), data=request.get_data(), timeout=30, stream=True, allow_redirects=False)
        elif request.method == 'DELETE':
            resp = http_requests.delete(dev_url, timeout=30, stream=True, allow_redirects=False)
        else:
            return 'Method not allowed', 405

        content_type = resp.headers.get('content-type', '')
        location = _website_dev_location(dev_url, resp.headers.get('location'))

        # For HTML responses, rewrite absolute URLs to go through proxy
        if 'text/html' in content_type:
            content = resp.content.decode('utf-8', errors='replace')
            # Rewrite absolute URLs: src="/..." -> src="/website-dev/..."
            content = re_module.sub(r'(src|href|action)=("|\')/(?!website-dev)', r'\1=\2/website-dev/', content)
            page = Response(content.encode('utf-8'), status=resp.status_code, content_type=content_type)
            if location:
                page.headers['Location'] = location
            return page

        def generate():
            for chunk in resp.iter_content(chunk_size=8192):
                if chunk:
                    yield chunk

        # Forward content type and other relevant headers
        excluded_headers = ['content-encoding', 'content-length', 'transfer-encoding', 'connection', 'location']
        headers = [(k, v) for k, v in resp.headers.items() if k.lower() not in excluded_headers]
        if location:
            headers.append(('Location', location))

        return Response(generate(), status=resp.status_code, headers=headers)
    except Exception as exc:
        logger.error(f'Website dev proxy error: {exc}')
        return 'Dev server unavailable', 503


# ---------------------------------------------------------------------------
# OpenClaw Control UI proxy — serves the built-in dashboard behind Clerk auth
# ---------------------------------------------------------------------------

# The proxy needs a Clerk session or the agent key like every other route, and everything it
# relays is served on the tenant's own origin. The gateway behind it runs
# agent-controllable code (plugins register HTTP routes; the agent can rewrite
# its own openclaw.json), so the proxy must (1) never reach a gateway path
# outside /openclaw-ui/, (2) never let the gateway set origin-wide browser state
# (cookies, service-worker scope, site-data wipes, isolation/CSP policy) on the
# tenant origin, and (3) never register a service worker other than the Control
# UI's own ./sw.js, whose scope then stays inside /openclaw-ui/.
_OPENCLAW_UI_UPSTREAM = 'http://openclaw:18789'
_OPENCLAW_UI_PREFIX = '/openclaw-ui/'

# Response headers relayed from the gateway. Everything else is dropped, so a
# new dangerous header (Set-Cookie, Service-Worker-Allowed, Clear-Site-Data,
# Content-Security-Policy[-Report-Only], Cross-Origin-*, Origin-Agent-Cluster,
# Refresh, Link, Access-Control-*, ...) can never reach the browser by default.
# app.py's add_security_headers then supplies OVU's own CSP / XFO / nosniff.
_OPENCLAW_UI_RESPONSE_HEADERS = frozenset({
    'content-type',
    'cache-control',
    'etag',
    'last-modified',
    'expires',
    'pragma',
    'vary',
    'accept-ranges',
    'content-range',
    'content-language',
    'location',          # validated by _openclaw_ui_safe_location
    'retry-after',
})

# The one script the Control UI registers as a service worker
# (dist/control-ui/assets/index-*.js: navigator.serviceWorker.register('./sw.js')).
_OPENCLAW_UI_SW_SCRIPT = 'sw.js'

_OPENCLAW_UI_PATH_SAFE = "/-._~!$&'()*+,;=:@"


def _openclaw_ui_target(path: str) -> str | None:
    """Return the gateway URL for a proxied Control UI path, or None to refuse.

    ``path`` is what Flask's ``<path:path>`` captured, so one layer of
    percent-decoding has already happened (``..%2F`` arrives as ``../``).
    Refused: dot segments, backslashes (WHATWG URL parsers read them as '/'),
    control characters (WHATWG strips tab/CR/LF, so ``.\\t.`` becomes ``..``),
    and any remaining percent-escape (a double-encoded ``%252e%252e`` would be
    decoded by the gateway). The accepted path is re-quoted so what the gateway
    receives is exactly what was checked, and ``?``/``#`` cannot be smuggled in.
    """
    from urllib.parse import quote, unquote, urlsplit
    import posixpath

    if not isinstance(path, str):
        return None
    if '\\' in path or any(ord(c) < 0x20 or ord(c) == 0x7f for c in path):
        return None
    if unquote(path) != path:
        return None
    if any(seg in ('.', '..') for seg in path.split('/')):
        return None

    target = _OPENCLAW_UI_UPSTREAM + _OPENCLAW_UI_PREFIX + quote(path, safe=_OPENCLAW_UI_PATH_SAFE)

    # Belt and braces: the URL as an HTTP client will normalise it must still
    # sit under the prefix on the gateway host.
    parts = urlsplit(target)
    if parts.netloc != urlsplit(_OPENCLAW_UI_UPSTREAM).netloc or parts.query or parts.fragment:
        return None
    norm = posixpath.normpath(unquote(parts.path))
    if not (norm + '/').startswith(_OPENCLAW_UI_PREFIX):
        return None
    return target


def _openclaw_ui_safe_location(value: str) -> str | None:
    """Keep a gateway redirect only if it stays inside /openclaw-ui on this origin."""
    from urllib.parse import unquote, urljoin, urlsplit
    import posixpath

    if not value or '\\' in value or any(ord(c) < 0x20 or ord(c) == 0x7f for c in value):
        return None
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return None
    # Resolve relative redirects against the request path, as a browser would.
    resolved = urlsplit(urljoin(request.path, value)).path
    decoded = unquote(resolved)
    if decoded != resolved and unquote(decoded) != decoded:
        return None
    norm = posixpath.normpath(decoded)
    if norm != '/openclaw-ui' and not norm.startswith(_OPENCLAW_UI_PREFIX):
        return None
    return value


def _openclaw_ui_response_headers(upstream_headers) -> list:
    """Allowlisted upstream response headers (see _OPENCLAW_UI_RESPONSE_HEADERS)."""
    out = []
    for k, v in upstream_headers.items():
        lk = k.lower()
        if lk not in _OPENCLAW_UI_RESPONSE_HEADERS:
            continue
        if lk == 'location':
            v = _openclaw_ui_safe_location(v)
            if v is None:
                logger.warning('OpenClaw UI proxy: dropped off-prefix redirect Location')
                continue
        out.append((k, v))
    return out


@canvas_bp.route('/openclaw-ui/')
@canvas_bp.route('/openclaw-ui/<path:path>', methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH'])
def openclaw_ui_proxy(path=''):
    """Proxy the OpenClaw Control UI (SPA shell + assets) from the gateway.

    Routes HTTP requests to the internal openclaw gateway container, which
    serves the built-in dashboard SPA at its basePath (/openclaw-ui). The
    operator-scope part (gateway RPC) is the /openclaw-ui WebSocket in
    server.py, which is admin-gated; this HTTP path takes the normal auth gate.
    The gateway runs agent-controllable code (see the block comment above
    _OPENCLAW_UI_UPSTREAM), so the proxy is also confined to the prefix, relays
    only allowlisted headers, and never follows upstream redirects.
    """
    target_url = _openclaw_ui_target(path)
    if target_url is None:
        logger.warning('OpenClaw UI proxy: refused path %r', path[:200] if isinstance(path, str) else path)
        return 'Bad request', 400

    # A service-worker script fetch carries `Service-Worker: script`. Only the
    # Control UI's own ./sw.js may be registered; anything else could be an
    # agent-served script trying to claim a scope on the tenant origin.
    if request.headers.get('Service-Worker') is not None and (
        request.method != 'GET' or path != _OPENCLAW_UI_SW_SCRIPT
    ):
        logger.warning('OpenClaw UI proxy: refused service-worker fetch for %r', path[:200])
        return 'Forbidden', 403

    try:
        kwargs = dict(params=request.args, timeout=30, stream=True, allow_redirects=False)
        if request.method in ('POST', 'PUT', 'PATCH'):
            kwargs['data'] = request.get_data()
            if request.content_type:
                kwargs['headers'] = {'Content-Type': request.content_type}

        resp = getattr(http_requests, request.method.lower())(target_url, **kwargs)

        def generate():
            for chunk in resp.iter_content(chunk_size=8192):
                if chunk:
                    yield chunk

        headers = _openclaw_ui_response_headers(resp.headers)
        return Response(generate(), status=resp.status_code, headers=headers)
    except Exception as exc:
        logger.error(f'OpenClaw UI proxy error: {exc}')
        return 'OpenClaw Control UI unavailable', 503


@canvas_bp.route('/canvas-session/<path:path>', methods=['GET', 'POST'])
def canvas_session_proxy(path):
    """Proxy Canvas session API requests."""
    _default_session = {
        'id': 'default',
        'stats': {'imageCount': 0, 'pageCount': 0, 'dataCount': 0, 'commandCount': 0},
        'outputs': {'images': [], 'pages': [], 'data': [], 'commands': []},
        'timestamp': '',
    }
    try:
        if request.method == 'GET':
            resp = http_requests.get(f'http://localhost:{CANVAS_SESSION_PORT}/api/session/{path}', timeout=5)
        else:
            resp = http_requests.post(
                f'http://localhost:{CANVAS_SESSION_PORT}/api/session/{path}',
                json=request.get_json(),
                headers={'Content-Type': 'application/json'},
                timeout=5,
            )
        try:
            return jsonify(resp.json()), resp.status_code
        except Exception:
            return jsonify(_default_session), 200
    except Exception as exc:
        logger.error(f'Canvas session proxy error: {exc}')
        return jsonify(_default_session), 200


_DOMAIN_RE = re.compile(r'[A-Za-z0-9.-]{1,253}')


@canvas_bp.route('/api/canvas/context', methods=['POST'])
def update_canvas_route():
    """Receive canvas context from frontend — what page is being displayed."""
    data = request.get_json() or {}
    if 'outside' in data:
        # An outside website is shown. Only counted, in the events file next to our own pages
        # ('canvas_display'), with its domain at most. The agent's context stays as it is.
        domain = data['outside']
        known = isinstance(domain, str) and _DOMAIN_RE.fullmatch(domain)
        _notify_brain('canvas_outside_page', domain=domain if known else 'unknown')
        return jsonify({'status': 'ok'})
    page_path = data.get('page', '')
    title = data.get('title', '')
    content_summary = data.get('content_summary', '')
    update_canvas_context(page_path, title, content_summary)
    return jsonify({'status': 'ok', 'current_page': page_path})


@canvas_bp.route('/api/canvas/context', methods=['GET'])
def get_canvas_route():
    """Get current canvas context.

    PRIVATE: the open page's name/title, the ``page_content`` summary the UI posted, and recent page names. Gated
    (2026-11-27, logged-out 200 on test-dev). Its callers are the tenant agent (skills send X-Agent-Key); the UI only
    POSTs here."""
    denied = _private_canvas_api_denied('canvas/context')
    if denied:
        return denied
    return jsonify(canvas_context)


@canvas_bp.route('/api/canvas/manifest', methods=['GET'])
def get_canvas_manifest():
    """Get full canvas manifest with all pages and categories.

    Auto-syncs with the filesystem (throttled to once per 60s) so that
    pages written directly by agents appear without a manual sync call.
    Pass ?sync=1 to force an immediate sync (bypasses throttle).

    PRIVATE (2026-12-19): the manifest is the tenant's whole page inventory (names, display names, descriptions,
    tags, the desktop layout). It sat under app.py's public-read /api/canvas/ prefix with no gate of its own, so a
    logged-out GET returned all of it and also triggered a manifest sync write. Callers are the signed-in app,
    desktop.html inside the app iframe (same-origin __session cookie), admin.html, and the tenant agent
    (X-Agent-Key). No public page reads it.
    """
    denied = _private_canvas_api_denied('canvas/manifest')
    if denied:
        return denied
    global _last_sync_time
    force_sync = request.args.get('sync') == '1'
    now = time.time()
    if force_sync or now - _last_sync_time >= _SYNC_THROTTLE_SECONDS:
        _last_sync_time = now
        manifest = sync_canvas_manifest()
    else:
        manifest = load_canvas_manifest()
    # Content-hash ETag so 30s pollers (desktop.html) can skip re-downloading
    # and re-parsing an unchanged manifest. `last_updated` is excluded: the 60s
    # auto-sync re-stamps it on every save even when nothing changed, and no
    # client renders it — including it would mean the ETag never matches.
    # Clients send If-None-Match manually (Cache-Control stays no-store so no
    # proxy/browser HTTP cache is involved).
    _hashable = {k: v for k, v in manifest.items() if k != 'last_updated'}
    etag = '"' + hashlib.md5(
        json.dumps(_hashable, sort_keys=True, separators=(',', ':')).encode()
    ).hexdigest() + '"'
    if request.headers.get('If-None-Match') == etag:
        response = Response(status=304)
    else:
        response = jsonify(manifest)
    response.headers['ETag'] = etag
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response


@canvas_bp.route('/api/canvas/manifest/sync', methods=['POST'])
def sync_manifest():
    """Sync manifest with pages directory — adds new pages, removes deleted."""
    manifest = sync_canvas_manifest()
    return jsonify({
        'status': 'ok',
        'pages_count': len(manifest['pages']),
        'categories_count': len(manifest['categories']),
    })


def _page_stem(page_id: str) -> str:
    return page_id[:-5] if page_id.endswith('.html') and len(page_id) > 5 else page_id


def _resolve_page_entry_locked(page_id: str, discover: bool = True) -> tuple[dict, str | None, bool]:
    """Find the manifest entry for ``page_id`` — caller must hold _manifest_lock.

    Returns ``(manifest, resolved_key_or_None, file_on_disk)``.

    - '<id>.html' is accepted as well as '<id>' (#477 defect 3 — keys are stems).
    - If there is no entry yet but '<id>.html' exists in canvas-pages/, the
      discovery sync runs FIRST and the lookup is retried. Before this, a page
      written straight to disk was only registered by the next throttled
      ``GET /api/canvas/manifest``, so the agent's first PATCH after writing the
      file returned "Page not found" (measured on test-dev 2026-10-14:
      PATCH -> 404, GET manifest, PATCH -> 200). Discovery must happen before
      the request is judged, not after a poller happens to run.
    - ``discover=False`` looks only. PATCH uses it so that a refused request
      never registers a page that was not listed.
    """
    manifest = load_canvas_manifest()
    stem = _page_stem(page_id)
    # page_id comes from a non-path URL segment (no '/'), so it cannot escape the
    # pages dir; a NUL byte would make is_file() raise, and '.'/'..'/'' are not
    # page ids. All of those are simply "no file".
    if not stem or stem in ('.', '..') or any(c in stem for c in '/\\\0'):
        file_on_disk = False
    else:
        try:
            file_on_disk = (CANVAS_PAGES_DIR / Path(f'{stem}.html').name).is_file()
        except (OSError, ValueError):
            file_on_disk = False
    # STEM FIRST, always. The /pages/ gate keys on Path(path).stem and consults
    # ONLY that entry, so when a pre-normalisation manifest holds both 'foo'
    # (locked) and 'foo.html' (unlocked), resolving 'foo.html' to the phantom
    # would tell the agent "published" (200) while the gate kept serving 401 and
    # the next sync's merge discarded the flag — a lie, not a publish. The
    # phantom key is only consulted when no stem entry exists at all.
    for key in (stem, page_id):
        if key in manifest['pages']:
            return manifest, key, file_on_disk
    if file_on_disk and discover:
        manifest = _sync_canvas_manifest_locked()
        for key in (stem, page_id):
            if key in manifest['pages']:
                return manifest, key, file_on_disk
    return manifest, None, file_on_disk


def _page_not_found(page_id: str, file_on_disk: bool):
    """404 that says WHY (#477: the error must name the real cause)."""
    if file_on_disk:
        hint = ('The file exists in canvas-pages/ but could not be registered in the manifest '
                '(manifest write failed — see server log).')
    else:
        hint = ('No such file in canvas-pages/. Write the page first (POST /api/canvas/pages or '
                'write <page_id>.html into canvas-pages/), then retry.')
    return jsonify({
        'error': 'Page not found',
        'code': 'page_not_found',
        'page_id': page_id,
        'file_on_disk': file_on_disk,
        'hint': hint,
    }), 404


# What PATCH on a page saves.
_PATCHABLE_PAGE_FIELDS = (
    'display_name', 'description', 'category', 'tags', 'starred', 'is_public', 'is_locked',
    'icon', 'style', 'deliver_to_owner', 'voice_aliases',
)
# Names a manifest entry carries that PATCH does not set (a caller that sends a
# record back, or a legacy script, includes them). Skipped and named in `ignored`.
# Any name in neither list is a typo and is refused.
_UNSAVED_PAGE_FIELDS = (
    'filename', 'title', 'file', 'id', 'created', 'created_at', 'added', 'modified',
    'last_modified', 'access_count', 'icon_gen_failed_at', 'visibility_changed_at',
    'visibility_note', _HOLD_MARK,
)
_TEXT_PAGE_FIELDS = ('display_name', 'description', 'category', 'icon', 'style')
_ECHO_MAX_NAMES = 20
_ECHO_MAX_NAME_LEN = 64


def _page_patch_refusal(data, page: dict) -> tuple[dict, int] | None:
    """Why this PATCH must be refused, as ``(body, status)``, or None. Writes nothing."""
    # A body that did not parse (bad JSON, or no JSON Content-Type) is None
    # here and is refused: answering "ok" would drop every field in it.
    if not isinstance(data, dict):
        return {'error': 'Request body must be a JSON object.', 'code': 'bad_request'}, 400

    unknown = sorted(set(data) - set(_PATCHABLE_PAGE_FIELDS) - set(_UNSAVED_PAGE_FIELDS))
    if unknown:
        # Caller-supplied names: bound what is echoed back.
        shown = [n if len(n) <= _ECHO_MAX_NAME_LEN else n[:_ECHO_MAX_NAME_LEN] + '...'
                 for n in unknown[:_ECHO_MAX_NAMES]]
        more = f' (and {len(unknown) - len(shown)} more)' if len(unknown) > len(shown) else ''
        return {
            'error': f'Unknown field(s): {", ".join(shown)}{more}. '
                     f'Accepted fields: {", ".join(_PATCHABLE_PAGE_FIELDS)}.',
            'code': 'unknown_field',
            'field': shown[0],
            'fields': shown,
            'fields_total': len(unknown),
        }, 400

    # TYPE GATE, before any guard (#477 review, pre-existing on main). The
    # lock and cooldown guards below test `data.get('is_public') is True`,
    # but the field loop stored ANY value and the /pages/ gate reads it
    # truthy — so {"is_public": 1}, "true", "no" or [1] from the agent key
    # PUBLISHED A LOCKED PAGE with no cooldown. Security flags are booleans
    # or the request is rejected; nothing below may see a non-bool.
    for _flag in ('is_public', 'is_locked', 'deliver_to_owner'):
        if _flag in data and not isinstance(data[_flag], bool):
            return {
                'error': f'{_flag} must be a JSON boolean (true/false), got {type(data[_flag]).__name__}.',
                'code': 'invalid_type',
                'field': _flag,
            }, 400
    for _name in _TEXT_PAGE_FIELDS:
        if _name in data and not isinstance(data[_name], str):
            return {
                'error': f'{_name} must be a string, got {type(data[_name]).__name__}.',
                'code': 'invalid_type',
                'field': _name,
            }, 400
    if 'voice_aliases' in data:
        aliases = data['voice_aliases']
        if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
            return {
                'error': 'voice_aliases must be a list of strings.',
                'code': 'invalid_type',
                'field': 'voice_aliases',
            }, 400

    # Admin identity — only a Clerk-authenticated admin may lock/unlock pages
    # or flip visibility on a locked page. Resolve from g.clerk_user_id (set
    # by require_auth) — never trust the agent key for these mutations.
    from services.auth import is_admin_user
    is_admin = is_admin_user(getattr(g, 'clerk_user_id', None))

    # Guard: locked pages — visibility can only be changed by an admin.
    # The unauthenticated path is already 401'd by require_auth (SEC-2 fix in
    # app.py); this guard is defense-in-depth and blocks the agent key too.
    # Only the UNSAFE direction is blocked: making a page PUBLIC needs an admin.
    # Making a page PRIVATE is always allowed — an agent that realises it exposed
    # something must never be prevented from closing it.
    #
    # ABSENT KEY = LOCKED (fail closed) — kept from e3b9c5e (2026-08-29), on
    # purpose. Every path in THIS app now writes is_locked explicitly
    # (creation + discovery, #477), so an absent key can only come from an
    # entry registered by something outside the app (a host-side script, a
    # hand edit) or from before the key existed; those are not this
    # container's agent's deliverables and no admin ever chose to unlock
    # them. Flipping the default would silently unlock every such entry
    # (measured 2026-10-14 across 24 tenants: 196 key-absent of 2131, 0 of
    # them lacking a filename). What #477 DOES require is that the refusal
    # names the real cause — lock vs absent key, never "auth" — and how to
    # clear it.
    if data.get('is_public') is True and page.get('is_locked', True) and not is_admin:
        lock_recorded = page.get('is_locked')  # True, or None when absent
        if 'is_locked' in page:
            return {
                'error': 'This page is admin-locked. It can only be made public by an admin '
                         '(admin dashboard → Canvas → unlock). This is an authorization '
                         'state, not a credential problem — no token or key will open it; '
                         'ask the admin to unlock the page.',
                'code': 'page_locked',
                'is_locked': lock_recorded,
                'lock_source': 'explicit',
                'how_to_unlock': 'admin: PATCH {"is_locked": false} with a Clerk admin session, '
                                 'or toggle the lock in the admin dashboard',
            }, 403
        return {
            'error': 'This page has no is_locked key in the manifest (it was registered '
                     'outside the app) and is treated as LOCKED until an admin sets it. '
                     'This is an authorization state, not a credential problem — no token '
                     'or key will open it; ask the admin to unlock the page.',
            'code': 'page_lock_unset',
            'is_locked': None,
            'lock_source': 'absent_key',
            'how_to_unlock': 'admin: PATCH {"is_locked": false} with a Clerk admin session, '
                             'or set "is_locked": false on the manifest entry',
        }, 403

    # Guard: only an admin may lock/unlock pages (never the agent).
    if 'is_locked' in data and not is_admin:
        return {
            'error': 'Page lock status can only be changed from the admin dashboard.',
            'code': 'admin_only',
        }, 403

    # Guard: the owner-delivery hold. The agent may set it (false); releasing a
    # held page is an admin action, whoever set the hold.
    if data.get('deliver_to_owner') is True and not is_admin:
        return {
            'error': 'deliver_to_owner can only be set to true from the admin dashboard. '
                     'The agent may set false.',
            'code': 'admin_only',
            'field': 'deliver_to_owner',
        }, 403

    # Guard: reject is_public=True if page was created less than 30 seconds ago.
    # Prevents agents from making pages public immediately on creation.
    if data.get('is_public') is True:
        created_str = page.get('created', '')
        if created_str:
            try:
                created_dt = datetime.fromisoformat(created_str.replace('Z', '+00:00'))
                # Compare like with like: naive values come from datetime.now() on this
                # same clock; tz-aware ones (meshy, custom faces) against aware UTC.
                now = datetime.now(timezone.utc) if created_dt.tzinfo else datetime.now()
                age_seconds = (now - created_dt).total_seconds()
                if age_seconds < 30:
                    return {
                        'error': 'Cannot make a page public within 30 seconds of creation. '
                                 'Wait a moment and try again.',
                        'code': 'publish_cooldown',
                        'age_seconds': round(age_seconds, 1),
                        'retry_after_seconds': round(30 - age_seconds, 1),
                    }, 429
            except (ValueError, TypeError):
                # FAIL CLOSED: an unparseable 'created' must not become a free pass
                # past the cooldown. Previously this allowed the change through.
                return {
                    'error': 'Cannot verify page age; refusing to make public.',
                    'code': 'created_unverifiable',
                    'created': created_str,
                }, 409

    return None


def _unlisted_page_preview(manifest: dict, stem: str) -> dict:
    """The flags discovery would give a page with no entry yet, to judge a PATCH without writing."""
    phantom = manifest['pages'].get(f'{stem}.html')
    if phantom is not None:
        return phantom
    try:
        created = datetime.fromtimestamp((CANVAS_PAGES_DIR / f'{stem}.html').stat().st_ctime).isoformat()
    except OSError:
        created = ''
    return {'is_locked': False, 'created': created}


@canvas_bp.route('/api/canvas/manifest/page/<page_id>', methods=['GET', 'PATCH', 'DELETE'])
def handle_page_metadata(page_id):
    """Get, update, or delete page metadata.

    GET is PRIVATE (2026-12-19): an entry carries the page's description and, for the ``desktop`` /
    ``desktop-tablet`` / ``desktop-phone`` pseudo-entries, the whole desktop layout (folders, recycle bin, custom
    page ids). PATCH/DELETE were already gated by app.py; the GET rode the public-read prefix.
    """
    if request.method == 'GET':
        denied = _private_canvas_api_denied('canvas/manifest/page')
        if denied:
            return denied
        with _manifest_lock:
            manifest, key, file_on_disk = _resolve_page_entry_locked(page_id)
        if key is None:
            return _page_not_found(page_id, file_on_disk)
        return jsonify(manifest['pages'][key])

    # PATCH/DELETE — hold lock to prevent concurrent manifest clobbering
    with _manifest_lock:
        patching = request.method == 'PATCH'
        manifest, key, file_on_disk = _resolve_page_entry_locked(page_id, discover=not patching)
        if key is None and not (patching and file_on_disk):
            return _page_not_found(page_id, file_on_disk)

        if request.method == 'DELETE':
            page_id = key
            page = manifest['pages'][page_id]
            filename = page.get('filename')
            page_title = page.get('display_name', page_id)
            logger.info(f'Deleting canvas page: {page_title} ({filename})')

            old_category = page.get('category')
            if old_category and old_category in manifest['categories']:
                if page_id in manifest['categories'][old_category].get('pages', []):
                    manifest['categories'][old_category]['pages'].remove(page_id)
            if page_id in manifest.get('uncategorized', []):
                manifest['uncategorized'].remove(page_id)
            if page_id in manifest.get('recently_viewed', []):
                manifest['recently_viewed'].remove(page_id)

            del manifest['pages'][page_id]

            # Clear canvas_context if this was the current page
            global canvas_context
            current_page = canvas_context.get('current_page') or ''
            if filename and current_page.endswith(filename):
                canvas_context['current_page'] = None
                canvas_context['current_title'] = None
                canvas_context['page_content'] = None
                logger.info('Cleared canvas context (deleted page was current)')

            # Refresh all_pages list
            try:
                if CANVAS_PAGES_DIR.exists():
                    pages = sorted(CANVAS_PAGES_DIR.glob('*.html'), key=lambda p: p.stat().st_mtime, reverse=True)[:30]
                    canvas_context['all_pages'] = [
                        {'name': p.name, 'title': p.stem.replace('-', ' '), 'mtime': p.stat().st_mtime}
                        for p in pages
                    ]
            except Exception as exc:
                logger.warning(f'Failed to refresh all_pages: {exc}')

            # Archive the file (rename to .bak) and clear any waiting agent version under the page lock
            try:
                _trash_lk = _canvas_review.page_lock(page_id)
            except ValueError:
                _trash_lk = None
            if _trash_lk is not None:
                _trash_lk.acquire()
            try:
                if filename:
                    filepath = CANVAS_PAGES_DIR / filename
                    try:
                        if filepath.exists():
                            bak_path = filepath.with_suffix('.bak')
                            counter = 1
                            while bak_path.exists():
                                bak_path = filepath.with_name(f'{filepath.stem}.bak.{counter}')
                                counter += 1
                            Anchored(CANVAS_PAGES_DIR, filepath).rename(bak_path.name)  # no-follow
                            logger.info(f'Archived canvas page: {filename} -> {bak_path.name}')
                    except Exception as exc:
                        logger.warning(f'Failed to archive file {filename}: {exc}')

                # Archive any waiting agent version for this page so a stale Keep cannot resurrect it.
                try:
                    _who, _atype = _review_actor_identity()
                    _canvas_review.clear_pending_on_trash(CANVAS_PAGES_DIR, page_id, who=_who, actor_type=_atype)
                except Exception as exc:
                    logger.warning('[canvas-review] trash clear failed for %s: %s', page_id, exc)
            finally:
                if _trash_lk is not None:
                    _trash_lk.release()

            if not save_canvas_manifest(manifest):
                return jsonify({'status': 'error', 'error': 'manifest write failed — see server log'}), 500
            _notify_brain('canvas_page_deleted', page_id=page_id, title=page_title, filename=filename)

            try:
                http_requests.post(
                    f'http://localhost:{CANVAS_SSE_PORT}/clear-display',
                    json={'path': f'/pages/{filename}'},
                    timeout=2,
                )
            except Exception as exc:
                logger.debug(f'Could not clear canvas display: {exc}')

            return jsonify({'status': 'ok', 'message': 'Page archived', 'page_id': page_id, 'title': page_title})

        # PATCH — update metadata
        data = request.get_json(silent=True)
        if data is None and not (request.content_length or request.get_data()):
            data = {}

        # MAKING A PAGE PRIVATE IS NEVER REFUSED. is_public=false is saved before
        # anything else in the request is judged: a typo, a wrong type, a field
        # that needs an admin or a missing Content-Type must not leave it public.
        sent = data if isinstance(data, dict) else request.get_json(force=True, silent=True)
        made_private = isinstance(sent, dict) and sent.get('is_public') is False
        if made_private:
            stem = _page_stem(page_id)
            entries = [manifest['pages'][k] for k in (stem, f'{stem}.html') if k in manifest['pages']]
            for entry in entries:
                entry['is_public'] = False
            # No entry at all = already private to the /pages/ gate; nothing to write.
            if entries and not save_canvas_manifest(manifest):
                return jsonify({'status': 'error', 'error': 'manifest write failed — see server log'}), 500

        def refused(refusal):
            body, status = refusal
            if made_private:
                body['applied'] = ['is_public']
                body['error'] += ' Only is_public=false was applied: the page is private.'
            else:
                body['error'] += ' Nothing was saved.'
            return jsonify(body), status

        if key is None:
            # On disk but not listed: judge first, register only an accepted request.
            refusal = _page_patch_refusal(data, _unlisted_page_preview(manifest, _page_stem(page_id)))
            if refusal:
                return refused(refusal)
            manifest, key, file_on_disk = _resolve_page_entry_locked(page_id)
            if key is None:
                return _page_not_found(page_id, file_on_disk)
        page_id = key
        page = manifest['pages'][page_id]
        refusal = _page_patch_refusal(data, page)
        if refusal:
            return refused(refusal)

        for field in _PATCHABLE_PAGE_FIELDS:
            if field in data:
                old_category = page.get('category')
                page[field] = data[field]

                if field == 'category' and old_category != data[field]:
                    if old_category and old_category in manifest['categories']:
                        if page_id in manifest['categories'][old_category].get('pages', []):
                            manifest['categories'][old_category]['pages'].remove(page_id)
                    if old_category == 'uncategorized' and page_id in manifest.get('uncategorized', []):
                        manifest['uncategorized'].remove(page_id)

                    new_cat = data[field]
                    if new_cat not in manifest['categories']:
                        manifest['categories'][new_cat] = {
                            'name': new_cat.title(),
                            'icon': CATEGORY_ICONS.get(new_cat, '📄'),
                            'color': CATEGORY_COLORS.get(new_cat, '#4a9eff'),
                            'pages': [],
                        }
                    if page_id not in manifest['categories'][new_cat]['pages']:
                        manifest['categories'][new_cat]['pages'].append(page_id)

        if 'deliver_to_owner' in data:
            _mark_held_page(page)
        if not save_canvas_manifest(manifest):
            return jsonify({'status': 'error', 'error': 'manifest write failed — see server log'}), 500
        answer = {'status': 'ok', 'page': page}
        ignored = sorted(set(data) & set(_UNSAVED_PAGE_FIELDS))
        if ignored:
            answer['ignored'] = ignored
        return jsonify(answer)


@canvas_bp.route('/api/canvas/manifest/category', methods=['GET', 'POST', 'PATCH'])
def handle_category():
    """List, create, or update categories."""
    if request.method == 'GET':
        # PRIVATE (2026-12-19): each category lists its page ids, i.e. the same inventory as the manifest.
        denied = _private_canvas_api_denied('canvas/manifest/category')
        if denied:
            return denied
        manifest = load_canvas_manifest()
        return jsonify(manifest.get('categories', {}))

    # POST/PATCH — hold lock to prevent concurrent manifest clobbering
    with _manifest_lock:
        manifest = load_canvas_manifest()

        if request.method == 'POST':
            data = request.get_json() or {}
            cat_id = data.get('id', '').lower().replace(' ', '-')
            if not cat_id:
                return jsonify({'error': 'Category ID required'}), 400
            manifest['categories'][cat_id] = {
                'name': data.get('name', cat_id.title()),
                'icon': data.get('icon', '📄'),
                'color': data.get('color', '#4a9eff'),
                'pages': [],
            }
            if not save_canvas_manifest(manifest):
                return jsonify({'status': 'error', 'error': 'manifest write failed — see server log'}), 500
            return jsonify({'status': 'ok', 'category': manifest['categories'][cat_id]})

        # PATCH
        data = request.get_json() or {}
        cat_id = data.get('id')
        if not cat_id or cat_id not in manifest['categories']:
            return jsonify({'error': 'Category not found'}), 404
        for field in ['name', 'icon', 'color']:
            if field in data:
                manifest['categories'][cat_id][field] = data[field]
        if not save_canvas_manifest(manifest):
            return jsonify({'status': 'error', 'error': 'manifest write failed — see server log'}), 500
        return jsonify({'status': 'ok', 'category': manifest['categories'][cat_id]})


@canvas_bp.route('/api/canvas/manifest/access/<page_id>', methods=['POST'])
def track_access(page_id):
    """Track page access (for recently viewed and access count)."""
    track_page_access(page_id)
    return jsonify({'status': 'ok'})


_BIZ_STORE_STORAGE_RE = re.compile(
    r'\b(?:localStorage|sessionStorage)\s*\.\s*setItem\s*\(|\bindexedDB\s*\.\s*open\s*\(',
    re.I,
)
_BIZ_STORE_CANVAS_DATA_RE = re.compile(r'/api/canvas/data\b', re.I)
_BIZ_STORE_WORKSPACE_WRITE_RE = re.compile(
    r'fetch\s*\([^)]*/api/workspace/file[^)]*\)|/api/workspace/file[^"\']*\.json',
    re.I,
)
_BIZ_STORE_BIZ_FILENAME_RE = re.compile(
    r'(?:estimat|invoice|inventor|job|customer|lead|crm|cost|profit|quote|takeoff|'
    r'crew|material|payroll|expense|pipeline|intake|booking|calendar|schedule|order)',
    re.I,
)
_BIZ_STORE_SDK_RE = re.compile(r'/jb/v1/jb\.js\b|/api/biz/v1\b', re.I)


def lint_company_storage(html: str, filename: str = '', *, is_new_page: bool = True) -> list[str]:
    """Advisory BIZ-STORE lint (client-backend-design.md §12, host 250).

    Returns advisory warning strings ONLY; callers MUST NEVER block a canvas save on these.
    - localStorage/sessionStorage/IndexedDB state: flagged (forbidden by platform rule).
    - /api/canvas/data persistence: flagged on NEW pages only (existing pages are not warned).
    - Business-shaped new page writing via /api/workspace/file or submitting data without
      /jb/v1/jb.js: flagged on NEW pages only.
    """
    if not html:
        return []
    warnings: list[str] = []
    if _BIZ_STORE_STORAGE_RE.search(html):
        warnings.append(
            'BIZ-STORE: browser storage (localStorage/sessionStorage/IndexedDB) is forbidden for state '
            '— persist business data via /jb/v1/jb.js and /api/biz/v1 instead.'
        )
    if is_new_page and _BIZ_STORE_CANVAS_DATA_RE.search(html):
        warnings.append(
            'BIZ-STORE: new page references /api/canvas/data — new business/app pages should use '
            '/jb/v1/jb.js + /api/biz/v1 instead of /api/canvas/data.'
        )
    if is_new_page and filename and _BIZ_STORE_BIZ_FILENAME_RE.search(filename):
        if _BIZ_STORE_WORKSPACE_WRITE_RE.search(html):
            warnings.append(
                'BIZ-STORE: new business page references /api/workspace/file JSON — store records '
                'in the company database via /jb/v1/jb.js + /api/biz/v1 instead.'
            )
        elif not _BIZ_STORE_SDK_RE.search(html) and (
            '<form' in html.lower() or re.search(r"method\s*:\s*['\"](?:POST|PUT|PATCH)['\"]", html, re.I)
        ):
            warnings.append(
                'BIZ-STORE: new business-shaped page submits data without /jb/v1/jb.js — load '
                '/jb/v1/jb.js and persist through /api/biz/v1.'
            )
    return warnings


@canvas_bp.route('/api/canvas/pages', methods=['POST'])
def create_canvas_page():
    """
    Save a new canvas page from HTML content.
    POST /api/canvas/pages
    Body: {"filename": "my-page.html", "html": "<html>...</html>", "title": "My Page"}
    Returns: {"filename": "my-page.html", "page_id": "my-page", "url": "/pages/my-page.html"}
    """
    try:
        data = request.get_json()
        if not data or 'html' not in data:
            return jsonify({'error': 'Missing html content'}), 400

        html_content = data['html']
        title = data.get('title', 'Canvas Page')

        # Derive filename from title if not provided
        raw_filename = data.get('filename', '')
        if not raw_filename:
            slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')
            raw_filename = f'{slug}.html'

        # Guard: protected system pages cannot be overwritten via this API.
        # desktop.html and file-explorer.html are OS infrastructure — their HTML
        # is maintained by admins, not agents. State is in the manifest description.
        _PROTECTED_PAGES = {'desktop.html', 'file-explorer.html'}
        if Path(raw_filename).name in _PROTECTED_PAGES:
            return jsonify({
                'error': f'{Path(raw_filename).name} is a protected system page and cannot be overwritten. '
                         'To update desktop icons or layout, use the desktop UI or ask the admin.',
            }), 403

        # Sanitize: strip directory traversal, ensure .html
        filename = Path(raw_filename).name
        if not filename.endswith('.html'):
            filename += '.html'

        # Platform staff page names (business backend packs) are served only from the image on the staff
        # origin; a canvas page under one of those names would be a look-alike staff page (review M4).
        if _platform_page_reserved(filename):
            return jsonify({
                'error': f'{filename} is the name of a platform staff page; publish your view under another name',
                'code': 'platform_page_reserved',
            }), 409

        # Canvas pages keep state on the server, never in the browser (CLAUDE.md rule; ~108
        # tenant pages were found violating it). Refuse the write - new page or update - and tell
        # the agent exactly what to use instead. Pages already on disk are still served.
        if isinstance(html_content, str):
            from services.canvas_storage_guard import find_browser_storage, rejection_payload
            _storage = find_browser_storage(html_content)
            if _storage:
                logger.warning('Canvas page %s rejected: %d browser-storage use(s)', filename, len(_storage))
                return jsonify(rejection_payload(_storage, filename)), 422

        CANVAS_PAGES_DIR.mkdir(parents=True, exist_ok=True)
        filepath = CANVAS_PAGES_DIR / filename

        _review_on = _canvas_review.is_enabled()

        # Optional initiator marker — parsed ONLY when CANVAS_AGENT_REVIEW_ENABLED is on
        # so flag-off responses stay 100% identical to before.
        _initiated_by = 'user'
        if _review_on:
            if 'initiated_by' in data and data['initiated_by'] is not None:
                _raw_init = str(data['initiated_by']).strip().lower()
                if _raw_init not in ('agent', 'user'):
                    return jsonify({'error': 'initiated_by must be "agent" or "user"', 'code': 'invalid_initiated_by'}), 400
                _initiated_by = _raw_init
            elif 'agent_initiated' in data and data['agent_initiated'] is not None:
                if not isinstance(data['agent_initiated'], bool):
                    return jsonify({'error': 'agent_initiated must be a boolean', 'code': 'invalid_initiated_by'}), 400
                _initiated_by = 'agent' if data['agent_initiated'] else 'user'

        _undo_rec = None
        if _review_on:
            with _canvas_review.page_lock(filename):
                _is_new_page = not filepath.exists()
                if _initiated_by == 'agent' and not _is_new_page:
                    _who, _atype = _review_actor_identity()
                    _rec = _canvas_review.stage_agent_change(
                        CANVAS_PAGES_DIR, filename, html_content, title, staged_by=_who or 'agent',
                    )
                    try:
                        from services.canvas_styles import lint_page_html
                        _warnings = list(lint_page_html(html_content))
                    except Exception:
                        _warnings = []
                    try:
                        _warnings.extend(lint_company_storage(html_content, filename=filename, is_new_page=_is_new_page))
                    except Exception:
                        pass
                    _resp = {
                        'status': 'pending_review',
                        'filename': filename,
                        'page_id': Path(filename).stem,
                        'url': f'/pages/{filename}',
                        'title': title,
                        'fingerprint': _rec['fingerprint'],
                        'base_fingerprint': _rec['base_fingerprint'],
                        'is_new_page': _rec['is_new_page'],
                    }
                    if _warnings:
                        _resp['warnings'] = _warnings
                        _resp['action_required'] = 'Fix the warnings and re-save this page.'
                    return jsonify(_resp), 202

                _prev_bytes = None
                try:
                    _prev_bytes = Anchored(CANVAS_PAGES_DIR, filename).read_bytes()
                except (FileNotFoundError, UnsafePath, OSError):
                    _prev_bytes = None

                _write_page_replacing(filepath, html_content)
                logger.info(f'Canvas page saved: {filename} ({len(html_content)} bytes)')

                _who, _atype = _review_actor_identity()
                _hist_action = 'created_new' if _is_new_page else 'applied_asked'
                _undo_rec = _canvas_review.record_asked_change(
                    CANVAS_PAGES_DIR,
                    filename,
                    _prev_bytes,
                    html_content.encode('utf-8') if isinstance(html_content, str) else bytes(html_content),
                    title,
                    who=_who,
                    actor_type=_atype,
                    action=_hist_action,
                )
        else:
            _is_new_page = not filepath.exists()
            _write_page_replacing(filepath, html_content)
            logger.info(f'Canvas page saved: {filename} ({len(html_content)} bytes)')

        page_meta = add_page_to_manifest(filename, title, content=html_content[:500])
        _notify_brain('canvas_page_created', filename=filename, title=title)

        # Deterministic QA — agents see warnings in the tool result and fix them.
        try:
            from services.canvas_styles import lint_page_html
            _warnings = list(lint_page_html(html_content))
        except Exception:
            _warnings = []
        # Advisory BIZ-STORE lint (client-backend-design.md §12, host 250):
        # warnings[] ONLY — NEVER blocks a canvas save.
        try:
            _warnings.extend(lint_company_storage(html_content, filename=filename, is_new_page=_is_new_page))
        except Exception:
            pass

        _resp = {
            'filename': filename,
            'page_id': Path(filename).stem,
            'url': f'/pages/{filename}',
            'title': title,
            'category': page_meta.get('category', 'uncategorized'),
        }
        if _undo_rec is not None:
            _resp['fingerprint'] = _undo_rec['after_fingerprint']
            _resp['undo_available'] = bool(_undo_rec['active'])
        if _warnings:
            _resp['warnings'] = _warnings
            _resp['action_required'] = 'Fix the warnings and re-save this page.'
        return jsonify(_resp)
    except Exception as exc:
        logger.error(f'Canvas page create error: {exc}')
        return jsonify({'error': 'Canvas page creation failed'}), 500


def _review_actor_identity() -> tuple[str, str]:
    """Return (who, actor_type) for review history recording."""
    if _agent_key_presented():
        return 'agent', 'agent'
    try:
        from services.auth import get_token_from_request, verify_clerk_token
        tok = get_token_from_request()
        uid = verify_clerk_token(tok) if tok else None
        if uid:
            return str(uid), 'human'
    except Exception:
        pass
    if not CANVAS_REQUIRE_AUTH:
        return 'local:owner', 'human'
    return 'anonymous', 'anonymous'


def _require_review_human(page_id: str, action: str, fingerprint: str = '', reason: str = ''):
    """Gate for Keep / Throw away / Undo / Pending preview / Review history.

    - Feature flag off -> 404.
    - Agent key -> ALWAYS 403 + refusal logged (an agent can never press Keep for itself).
    - CANVAS_REQUIRE_AUTH on -> requires verified Clerk human session (even for public/locked pages);
      missing/invalid token -> 401 + refusal logged.
    - CANVAS_REQUIRE_AUTH off -> allows non-agent caller as 'local:owner'.
    """
    if not _canvas_review.is_enabled():
        return None, (jsonify({'error': 'Canvas agent review is not enabled', 'code': 'review_disabled'}), 404)
    if _agent_key_presented():
        _canvas_review.record_refusal(
            CANVAS_PAGES_DIR,
            page_id=page_id,
            action=action,
            who='agent',
            actor_type='agent',
            fingerprint=fingerprint,
            reason=reason,
            detail='agent_key_not_allowed',
        )
        return None, (jsonify({
            'error': 'An agent cannot approve, discard, or undo page changes',
            'code': 'agent_forbidden',
        }), 403)
    from services.auth import get_token_from_request, verify_clerk_token
    tok = get_token_from_request()
    uid = verify_clerk_token(tok) if tok else None
    if CANVAS_REQUIRE_AUTH:
        if not uid:
            _canvas_review.record_refusal(
                CANVAS_PAGES_DIR,
                page_id=page_id,
                action=action,
                who='anonymous',
                actor_type='anonymous',
                fingerprint=fingerprint,
                reason=reason,
                detail='auth_required',
            )
            return None, (jsonify({'error': 'Sign in required', 'code': 'auth_required'}), 401)
        return str(uid), None
    return str(uid or 'local:owner'), None


@canvas_bp.route('/api/canvas/pages/<page_id>/pending', methods=['GET'])
def get_canvas_page_pending(page_id):
    """Return active waiting version metadata for a signed-in person (never visible to outsiders)."""
    _who, denied = _require_review_human(page_id, 'view_pending')
    if denied is not None:
        return denied
    try:
        pending = _canvas_review.get_pending(CANVAS_PAGES_DIR, page_id)
        undo = _canvas_review.get_undo_state(CANVAS_PAGES_DIR, page_id)
    except ValueError as exc:
        return jsonify({'error': str(exc), 'code': 'invalid_page_id'}), 400
    return jsonify({'page_id': _canvas_review.normalize_page_id(page_id), 'pending': pending, 'undo': undo})


@canvas_bp.route('/api/canvas/pages/<page_id>/pending/preview', methods=['GET'])
def preview_canvas_page_pending(page_id):
    """Serve the waiting version HTML to a signed-in person only (never visible to outsiders)."""
    _who, denied = _require_review_human(page_id, 'preview_pending')
    if denied is not None:
        return denied
    try:
        html_bytes = _canvas_review.get_pending_html(CANVAS_PAGES_DIR, page_id)
    except ValueError as exc:
        return jsonify({'error': str(exc), 'code': 'invalid_page_id'}), 400
    if html_bytes is None:
        return jsonify({'error': 'No waiting version for this page', 'code': 'no_pending_version'}), 404
    resp = Response(html_bytes, mimetype='text/html')
    resp.headers['Cache-Control'] = 'private, no-cache, no-store, must-revalidate, max-age=0'
    resp.headers['Content-Security-Policy'] = 'sandbox'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


@canvas_bp.route('/api/canvas/pages/<page_id>/pending/keep', methods=['POST'])
def keep_canvas_page_pending(page_id):
    """Promote the waiting version to live (human only; agent key refused and logged)."""
    data = request.get_json(silent=True) or {}
    fp = str(data.get('fingerprint') or '')
    reason = str(data.get('reason') or '')
    force = bool(data.get('force', False))
    who, denied = _require_review_human(page_id, 'keep', fingerprint=fp, reason=reason)
    if denied is not None:
        return denied
    try:
        body, status = _canvas_review.keep_pending(
            CANVAS_PAGES_DIR,
            page_id,
            fingerprint=fp,
            who=who,
            reason=reason,
            force=force,
            write_live_fn=_write_page_replacing,
        )
    except ValueError as exc:
        return jsonify({'error': str(exc), 'code': 'invalid_page_id'}), 400
    if status == 200:
        try:
            add_page_to_manifest(body['filename'], body.get('title') or body['page_id'])
        except Exception as exc:
            logger.warning('[canvas-review] manifest update after keep failed: %s', exc)
    return jsonify(body), status


@canvas_bp.route('/api/canvas/pages/<page_id>/pending/discard', methods=['POST'])
def discard_canvas_page_pending(page_id):
    """Set aside the waiting version without deleting it (human only; agent key refused and logged)."""
    data = request.get_json(silent=True) or {}
    fp = str(data.get('fingerprint') or '')
    reason = str(data.get('reason') or '')
    who, denied = _require_review_human(page_id, 'discard', fingerprint=fp, reason=reason)
    if denied is not None:
        return denied
    try:
        body, status = _canvas_review.discard_pending(
            CANVAS_PAGES_DIR,
            page_id,
            fingerprint=fp,
            who=who,
            reason=reason,
        )
    except ValueError as exc:
        return jsonify({'error': str(exc), 'code': 'invalid_page_id'}), 400
    return jsonify(body), status


@canvas_bp.route('/api/canvas/pages/<page_id>/undo', methods=['POST'])
def undo_canvas_page_change(page_id):
    """One-step Undo for the most recent asked-for (or kept) change (human only)."""
    data = request.get_json(silent=True) or {}
    fp = str(data.get('fingerprint') or '') or None
    reason = str(data.get('reason') or '')
    who, denied = _require_review_human(page_id, 'undo', fingerprint=fp or '', reason=reason)
    if denied is not None:
        return denied
    try:
        body, status = _canvas_review.undo_last_change(
            CANVAS_PAGES_DIR,
            page_id,
            who=who,
            fingerprint=fp,
            reason=reason,
            write_live_fn=_write_page_replacing,
        )
    except ValueError as exc:
        return jsonify({'error': str(exc), 'code': 'invalid_page_id'}), 400
    if status == 200:
        try:
            with _manifest_lock:
                manifest = load_canvas_manifest()
                pid = body['page_id']
                if pid in manifest.get('pages', {}):
                    manifest['pages'][pid]['modified'] = datetime.now().isoformat()
                    save_canvas_manifest(manifest)
        except Exception as exc:
            logger.warning('[canvas-review] manifest update after undo failed: %s', exc)
    return jsonify(body), status


@canvas_bp.route('/api/canvas/pages/<page_id>/review-history', methods=['GET'])
def get_canvas_page_review_history(page_id):
    """Return server-side review history (actions + refusals) for a signed-in person."""
    _who, denied = _require_review_human(page_id, 'view_history')
    if denied is not None:
        return denied
    try:
        pid = _canvas_review.normalize_page_id(page_id)
        limit = int(request.args.get('limit', 100))
        events = _canvas_review.list_history(CANVAS_PAGES_DIR, page_id=pid, limit=limit)
    except ValueError as exc:
        return jsonify({'error': str(exc), 'code': 'invalid_page_id'}), 400
    resp_body = {'page_id': pid, 'events': events, 'count': len(events)}
    if _canvas_review._has_history_archives(CANVAS_PAGES_DIR):
        resp_body['note'] = 'Older entries are in the archive files.'
    return jsonify(resp_body)


# ---------------------------------------------------------------------------
# System page data API — serves JSON from _data/ inside canvas-pages dir
# Both openclaw and openvoiceui containers mount canvas-pages, so _data/
# is the shared bridge for system page data (autopilot stats, inbox, etc.)
# ---------------------------------------------------------------------------
_CANVAS_DATA_DIR = CANVAS_PAGES_DIR / '_data'

# --------------------------------------------------------------------------
# _data/ AUTH GATE  (2026-08-23)
#
# canvas-pages/_data/*.json was readable with NO authentication by THREE routes,
# all returning identical bytes -- measured live, not inferred:
#     GET /api/canvas/data/<f>.json   -> 200
#     GET /pages/_data/<f>.json       -> 200
#     GET /canvas-data/<f>            -> 200   (ANY file type, not just json)
# On one tenant that was 785KB of a client's whole commercial domain portfolio
# (renewal_price, est_value, expires, days_to_expiry, auto_renew, locked,
# privacy, nameservers) -- effectively a domain-sniping target list -- while the
# page rendering it sat behind Clerk.
#
# ROOT CAUSE: app.py's require_auth() exempts GET under _PUBLIC_READ_PREFIXES,
# which contains '/api/canvas/' for "manifest/context/pages". That prefix also
# matches /api/canvas/data/. Separately the same gate waves /pages/ through
# entirely because "canvas pages have their own auth logic" -- and that logic
# gates only *.html, so _data/ under /pages/ was never checked by anyone.
#
# Fixing one route would have been a FALSE FIX that tests green. All three call
# this helper.
#
# Mike, 2026-08-23: "theres no need for anything to be public its a canvas page
# behind his clerk login."
#
# DEFAULT-DENY + narrow allowlist. The allowlist is load-bearing: the JamWall
# office display is unauthenticated BY DESIGN (wall-mounted monitor, nobody to
# log in) and fetches wallboard-layout.json. Gating it without this exemption
# takes a live client display down. Anything listed here is world-readable
# forever -- no PII, no commercial data, ever.
_PUBLIC_DATA_FILES = {
    'wallboard-layout.json',            # JamWall office display (no-login by design)
    'wallboard-theme-overrides.json',   # ditto -- styling only
}


def _canvas_data_denied(filename):
    """401 Response if this _data file needs auth and the caller lacks it, else None.

    Accepts a verified Clerk session or the tenant's own agent key (X-Agent-Key), the same
    grants as _private_canvas_api_denied. Fails CLOSED: any error while verifying denies rather than allows.

    This gate also guards /canvas-data/ and the gated files under /pages/ (_data/, page backups, plans, assets no
    public page references), so the key opens those too: this instance's own files, which its agent already has
    on the shared canvas-pages mount. A private page's live .html is decided by _page_view_gate, not here.
    """
    if not CANVAS_REQUIRE_AUTH:
        return None                                   # self-hosted default: open
    if Path(filename).name in _PUBLIC_DATA_FILES:
        return None                                   # explicit, audited exemption
    # The tenant's own agent key: app.py's gate already lets it POST the same file
    # (canvas_data_write), so refusing its GET only broke read-modify-write by the agent.
    if _agent_key_presented():
        return None
    return _clerk_session_denied('canvas-data-auth', filename)


def _clerk_session_denied(tag, what):
    """401 JSON Response unless the request carries a verified Clerk session, else None. Fails CLOSED.

    The session check _canvas_data_denied has always made, factored out (2026-11-27) so a private
    /api/canvas/ GET that is not a _data file reuses it instead of growing a second policy."""
    try:
        from services.auth import get_token_from_request, verify_clerk_token
        token = get_token_from_request()
        user_id = verify_clerk_token(token) if token else None
    except Exception as exc:                          # noqa: BLE001 -- fail closed
        logger.warning('[%s] verify error on %s: %s', tag, what, exc)
        user_id = None
    if user_id:
        return None
    logger.warning('[%s] DENIED %s (no valid token)', tag, what)
    return jsonify({'error': 'unauthorized'}), 401


def _private_canvas_api_denied(what):
    """Gate for an /api/canvas/ GET that returns tenant-private data and is not tied to one page.

    app.py waves every /api/canvas/ GET past its global check (_PUBLIC_READ_PREFIXES), so such a route must gate
    itself. Same acceptance as the page/history gates: CANVAS_REQUIRE_AUTH off -> open (as /pages/); else the
    tenant's own agent key (_agent_key_presented) or a verified Clerk session (_clerk_session_denied).
    """
    if not CANVAS_REQUIRE_AUTH:
        return None
    if _agent_key_presented():
        return None
    return _clerk_session_denied('canvas-private-api', what)

@canvas_bp.route('/api/canvas/data/<path:filename>', methods=['GET'])
def canvas_data(filename):
    """Serve JSON data files for system canvas pages.

    Reads from canvas-pages/_data/ directory.
    Returns empty {} if file doesn't exist yet (graceful empty state).
    """
    denied = _canvas_data_denied(filename)
    if denied:
        return denied
    if not filename.endswith('.json'):
        return jsonify({'error': 'only .json files'}), 400
    try:
        f = _canvas_data_file(filename)
        if f.is_file():
            return Response(f.read_bytes(max_bytes=32 * 1024 * 1024), mimetype='application/json',
                            headers={'Cache-Control': 'no-cache'})
    except UnsafePath:
        return jsonify({}), 200
    except Exception as exc:
        logger.error(f'canvas_data read error: {exc}')
        return jsonify({}), 200
    return jsonify({}), 200


@canvas_bp.route('/canvas-data/<path:filename>', methods=['GET'])
def canvas_data_static(filename):
    """Serve processed-song / canvas media assets (audio stems, json, etc.) from
    canvas-pages/_data/. Companion to /api/canvas/data/ (json-only) — this one serves
    ANY file type with a correct mimetype so the Suno Studio audio editor can load
    vocal/stem .mp3 files and processed-song fixtures from a stable /canvas-data/ path.
    The dir is mounted in both openclaw + openvoiceui, so it's the shared media bridge.
    Added 2026-06-25 for the suno-audio-editor Phase 1 bridge (tenant-n submesh)."""
    denied = _canvas_data_denied(filename)
    if denied:
        return denied
    try:
        resp = _canvas_data_file(filename).send(conditional=True, max_age=0)  # canvas no-cache rule
    except UnsafePath:
        resp = None
    except Exception as exc:
        logger.error(f'canvas_data_static read error: {exc}')
        return jsonify({'error': 'read error'}), 500
    if resp is None:
        return jsonify({'error': 'not found'}), 404
    return resp


def _canvas_data_file(filename) -> Anchored:
    """canvas-pages/_data/<filename>, anchored at the canvas-pages MOUNT (no-follow walk)."""
    return Anchored(_CANVAS_DATA_DIR.parent, f'{_CANVAS_DATA_DIR.name}/{filename}')


def _ovu_is_empty(v):
    return v is None or v == "" or v == [] or v == {}


def _ovu_merge_preserve(base, incoming):
    """Deep-merge `incoming` into `base` but NEVER overwrite a populated base value
    with an empty incoming one. Protects the website-setup record so a partial/fresh
    save (e.g. pushing new business data) can't blank already-set fields like the
    `stitch` design block. Scoped to website-setup.json — other keys keep replace."""
    if isinstance(base, dict) and isinstance(incoming, dict):
        merged = dict(base)
        for k, v in incoming.items():
            merged[k] = _ovu_merge_preserve(base[k], v) if k in base else v
        return merged
    if _ovu_is_empty(incoming) and not _ovu_is_empty(base):
        return base
    return incoming


def _merge_keys(base, incoming):
    """Objects merge key by key; anything else (an empty string too) replaces what was there."""
    if isinstance(base, dict) and isinstance(incoming, dict):
        out = dict(base)
        for k, v in incoming.items():
            out[k] = _merge_keys(base[k], v) if k in base else v
        return out
    return incoming


_MERGE_LOCK_WAIT_S = 5.0
# records with their own protection on the plain write (backups, never blanked): merge=1 must not go round it
_NO_MERGE_DATA_FILES = ('website-setup.json', 'website-creator.json')


def _stale_write(stored, incoming):
    """True when the sender numbers its requests ({"_seq": {sender: n}}) and this one is not
    newer than one already taken from it: a request given up on can still arrive late."""
    sent, seen = incoming.get('_seq'), stored.get('_seq')
    if not (isinstance(sent, dict) and isinstance(seen, dict)):
        return False
    return any(isinstance(n, int) and isinstance(seen.get(k), int) and seen[k] >= n for k, n in sent.items())


def _canvas_data_merge(target, data):
    """POST ...?merge=1: merge the sent object into the stored one and return the result.

    The read and the write happen under an flock on the file's folder, so two devices, or two
    worker processes, cannot each write over what the other just saved (a folder needs no lock
    file, so there is nothing whose owner or mode could shut a writer out). A stored file that
    cannot be read or parsed is left exactly as it is: treating it as empty would throw it away.
    A numbered request that is out of date (_stale_write) changes nothing, and a merge that
    leaves the object as it is writes nothing: pages merge {} to read and be told of a bad file.
    """
    if not isinstance(data, dict):
        return jsonify({'error': 'merge needs a JSON object'}), 400
    parent_rel = target.rel.rsplit('/', 1)[0]
    lock_fd = safe_open_dir_beneath(target.root, parent_rel)
    try:
        deadline = time.monotonic() + _MERGE_LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:      # never hang a worker on a held lock
                    return jsonify({'error': 'busy, try again'}), 503
                time.sleep(0.02)
        raw, stored = None, {}
        try:
            raw = target.read_bytes(max_bytes=32 * 1024 * 1024)
        except FileNotFoundError:
            pass
        except OSError as exc:                       # UnsafePath included
            logger.error(f'canvas_data merge: cannot read {target.name}: {exc}')
            return jsonify({'error': 'the stored file cannot be read; nothing was changed'}), 409
        if raw is not None:
            try:
                stored = json.loads(raw.decode('utf-8'))
            except ValueError:
                stored = None
            if not isinstance(stored, dict):
                logger.error(f'canvas_data merge: {target.name} is not a JSON object; left alone')
                return jsonify({'error': 'the stored file is damaged; nothing was changed'}), 409
        if _stale_write(stored, data):
            return jsonify(stored)
        merged = _merge_keys(stored, data)
        # compared as JSON text: to Python 1, 1.0 and True are equal, in the file they are not
        unchanged = json.dumps(merged, sort_keys=True) == json.dumps(stored, sort_keys=True)
        if unchanged and (raw is not None or not data):
            return jsonify(stored)
        if raw is not None:
            try:                                     # at most one copy an hour, none ever removed
                backup = Anchored(target.root, f'{parent_rel}/.backups/{target.stem}.merge-{datetime.now():%Y%m%dT%H}.json')
                if not backup.exists():
                    backup.atomic_write_bytes(raw, create_dirs=True)
            except OSError as exc:
                logger.warning(f'canvas_data merge backup failed (non-fatal): {exc}')
        # atomic (a reader never sees half a file) and 0666 like canvas pages, so the agent,
        # another uid, can still edit it in place
        atomic_write_beneath(target.root, target.rel, json.dumps(merged, indent=2).encode('utf-8'),
                             mode=0o666, fsync=True)
        return jsonify(merged)
    finally:
        os.close(lock_fd)                            # closing releases the lock


@canvas_bp.route('/api/canvas/data/<path:filename>', methods=['POST'])
def canvas_data_write(filename):
    """Write JSON data from canvas pages (e.g. approval actions).

    With ?merge=1 the sent object is merged into the stored one (_canvas_data_merge).
    With ?replace=1 the website record is written as sent (the owner cleared the form); the
    backup is still taken."""
    if not filename.endswith('.json'):
        return jsonify({'error': 'only .json files'}), 400
    data = request.get_json(silent=True)
    if data is None:
        return jsonify({'error': 'invalid json'}), 400
    try:
        target = _canvas_data_file(filename)
    except UnsafePath:
        return jsonify({'error': 'invalid path'}), 400
    try:
        # canvas-pages/_data is agent-writable: every read, backup copy and write is a
        # no-follow walk from the canvas-pages mount (a `.backups -> /anywhere` or a
        # swapped target symlink is refused; review 2 of PR #597, H-C).
        parent_rel = target.rel.rsplit('/', 1)[0]
        Anchored(target.root, parent_rel).mkdir(parents=True, exist_ok=True)
        if request.args.get('merge') == '1':
            if target.name in _NO_MERGE_DATA_FILES:
                return jsonify({'error': 'merge is not available for this file'}), 400
            return _canvas_data_merge(target, data)
        # Scoped protection for the website-setup record: timestamped backup + a merge
        # that never blanks already-populated fields (prevents a full-record save from
        # wiping the stitch design block). All other canvas data keys keep replace.
        replace = request.args.get('replace') == '1'
        if target.name in ('website-setup.json', 'website-creator.json'):
            existing = {}
            if target.is_file():
                try:
                    raw_existing = target.read_bytes(max_bytes=32 * 1024 * 1024)
                    existing = json.loads(raw_existing.decode('utf-8'))
                except Exception:
                    raw_existing, existing = None, {}
                try:
                    bdir = Anchored(target.root, f'{parent_rel}/.backups')
                    bdir.mkdir(parents=True, exist_ok=True)
                    ts = datetime.now().strftime('%Y%m%dT%H%M%S')
                    stem = target.stem  # website-setup | website-creator
                    if raw_existing is not None:
                        bdir.child(f'{stem}.{ts}.json').atomic_write_bytes(raw_existing)
                    baks = sorted((p for p in bdir.iterdir()
                                   if p.name.startswith(f'{stem}.') and p.name.endswith('.json')),
                                  key=lambda p: p.name)   # Anchored has no ordering of its own
                    for old in baks[:-30]:
                        try:
                            from services.safe_open import open_dir_beneath as _odb
                            _bfd = _odb(target.root, bdir.rel)
                            try:
                                os.unlink(old.name, dir_fd=_bfd)
                            finally:
                                os.close(_bfd)
                        except Exception:
                            pass
                except Exception as bexc:
                    logger.warning(f'website-setup backup failed (non-fatal): {bexc}')
            if not replace and isinstance(existing, dict) and isinstance(data, dict):
                data = _ovu_merge_preserve(existing, data)
        # in place (no-follow, O_TRUNC) like before: keeps the owner/mode of a file
        # the agent created, so the agent can still edit it
        target.write_text(json.dumps(data, indent=2))
        return jsonify({'ok': True, 'replaced': True} if replace else {'ok': True})
    except Exception as exc:
        logger.error(f'canvas_data write error: {exc}')
        return jsonify({'error': str(exc)}), 500


# ---------------------------------------------------------------------------
# Workspace file API — backs the Monaco code-editor canvas block.
# Scoped to CODE_WORKSPACE_DIR. NOT under the public /api/canvas/ prefix, so the
# global Clerk before_request gate protects every read/write when auth is
# enabled (it is in app.py _ADMIN_ONLY_PREFIXES).
#
# In the image this tree is shared with the terminal's `sandbox` user, who owns
# it and can rename/symlink anything in it at any moment. So the server NEVER
# resolves-then-opens by name here: every read, write, mkdir and listing walks
# the path with no-follow fds (services/safe_open.py). A symlink anywhere in the
# path is refused, and a directory swapped for a symlink mid-request cannot
# redirect the I/O (review of PR #597, M1).
# ---------------------------------------------------------------------------
_WORKSPACE_MAX_BYTES = 5 * 1024 * 1024  # 5MB per-file ceiling for the editor
_WORKSPACE_SKIP_SEGMENTS = {'.git', 'node_modules', '__pycache__', '.cache'}
_WORKSPACE_DIR_MODE = 0o2770   # setgid: new entries stay in the sandbox group
_WORKSPACE_FILE_MODE = 0o664   # editable from the terminal's sandbox user too


def _workspace_root() -> Path:
    CODE_WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    return CODE_WORKSPACE_DIR


def _workspace_rel(raw) -> str | None:
    """The caller's path as a plain relative path, or None (no '..', no absolute)."""
    try:
        return '/'.join(safe_split_rel((raw or '').strip()))
    except UnsafePath:
        return None


@canvas_bp.route('/api/workspace/tree', methods=['GET'])
def workspace_tree():
    """Return the workspace file tree (relative paths, dirs + files). Symlinks are not listed."""
    root = _workspace_root()
    entries = []
    try:
        for dirpath, dirnames, filenames, dirfd in os.fwalk(str(root), follow_symlinks=False):
            rel_dir = os.path.relpath(dirpath, str(root))
            rel_parts = () if rel_dir == '.' else tuple(rel_dir.split('/'))
            keep = []
            for name in sorted(dirnames):
                try:
                    st = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISDIR(st.st_mode) or name in _WORKSPACE_SKIP_SEGMENTS:
                    continue
                if len(rel_parts) + 1 > 12:  # avoid pathological deep trees
                    continue
                keep.append(name)
                entries.append({'path': '/'.join(rel_parts + (name,)), 'name': name,
                                'type': 'dir', 'size': 0})
            dirnames[:] = keep  # never descend into skipped dirs or symlinks
            for name in sorted(filenames):
                try:
                    st = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or len(rel_parts) + 1 > 12:
                    continue  # symlinks / fifos / sockets are not listed (no lstat-of-target leak)
                entries.append({'path': '/'.join(rel_parts + (name,)), 'name': name,
                                'type': 'file', 'size': st.st_size})
    except Exception as exc:
        logger.error(f'workspace_tree error: {exc}')
        return jsonify({'error': str(exc)}), 500
    entries.sort(key=lambda e: e['path'])
    return jsonify({'root': 'workspace', 'entries': entries})


@canvas_bp.route('/api/workspace/file', methods=['GET'])
def workspace_file_read():
    """Read a single workspace file as UTF-8 text for the editor."""
    raw = request.args.get('path', '').strip()
    if not raw:
        return jsonify({'error': 'path required'}), 400
    rel = _workspace_rel(raw)
    if rel is None:
        return jsonify({'error': 'not found'}), 404
    try:
        fd = safe_open_beneath(str(_workspace_root()), rel)
    except (OSError, UnsafePath):
        return jsonify({'error': 'not found'}), 404
    try:
        if os.fstat(fd).st_size > _WORKSPACE_MAX_BYTES:
            return jsonify({'error': 'file too large to edit'}), 413
        data = safe_read_fd(fd, _WORKSPACE_MAX_BYTES)
    except (OSError, UnsafePath):
        return jsonify({'error': 'file too large to edit'}), 413
    finally:
        os.close(fd)
    try:
        content = data.decode('utf-8')
    except UnicodeDecodeError:
        return jsonify({'error': 'binary file — not editable'}), 415
    return jsonify({'path': raw, 'content': content})


@canvas_bp.route('/api/workspace/file', methods=['POST'])
def workspace_file_write():
    """Create or overwrite a workspace file (also creates parent dirs)."""
    data = request.get_json(silent=True) or {}
    raw = (data.get('path') or '').strip()
    content = data.get('content')
    if not raw or content is None:
        return jsonify({'error': 'path and content required'}), 400
    if not isinstance(content, str):
        return jsonify({'error': 'content must be a string'}), 400
    encoded = content.encode('utf-8')
    if len(encoded) > _WORKSPACE_MAX_BYTES:
        return jsonify({'error': 'content too large'}), 413
    rel = _workspace_rel(raw)
    if rel is None:
        return jsonify({'error': 'invalid path'}), 400
    # Same browser-storage rule as PUT /api/workspace/file (routes/workspace.py) and
    # POST /api/canvas/pages: a Canvas/*.html page is refused before anything is written.
    _parts = rel.strip('/').split('/')
    if _parts[0] == 'Canvas' and _parts[-1].lower().endswith(('.html', '.htm')):
        from services.canvas_storage_guard import find_browser_storage, rejection_payload
        _storage = find_browser_storage(content)
        if _storage:
            logger.warning('Workspace page %s rejected: %d browser-storage use(s)', rel, len(_storage))
            return jsonify(rejection_payload(_storage, _parts[-1])), 422
    try:
        safe_write_beneath(str(_workspace_root()), rel, encoded, mode=_WORKSPACE_FILE_MODE,
                           create_dirs=True, dir_mode=_WORKSPACE_DIR_MODE)
        return jsonify({'ok': True, 'path': raw, 'bytes': len(encoded)})
    except IsADirectoryError:
        return jsonify({'error': 'path is a directory'}), 400
    except UnsafePath:
        return jsonify({'error': 'invalid path'}), 400
    except Exception as exc:
        logger.error(f'workspace_file_write error: {exc}')
        return jsonify({'error': str(exc)}), 500


@canvas_bp.route('/api/workspace/mkdir', methods=['POST'])
def workspace_mkdir():
    """Create a directory inside the workspace."""
    data = request.get_json(silent=True) or {}
    raw = (data.get('path') or '').strip()
    if not raw:
        return jsonify({'error': 'path required'}), 400
    rel = _workspace_rel(raw)
    if rel is None:
        return jsonify({'error': 'invalid path'}), 400
    try:
        os.close(safe_open_dir_beneath(str(_workspace_root()), rel, create=True,
                                       dir_mode=_WORKSPACE_DIR_MODE))
        return jsonify({'ok': True, 'path': raw})
    except UnsafePath:
        return jsonify({'error': 'invalid path'}), 400
    except Exception as exc:
        logger.error(f'workspace_mkdir error: {exc}')
        return jsonify({'error': str(exc)}), 500


@canvas_bp.route('/api/canvas/mtime/<path:filename>', methods=['GET'])
def canvas_mtime(filename):
    """Return last modified time of a canvas page (frontend uses to detect changes).

    PRIVATE (2026-12-19): a 200-vs-404 here told a logged-out caller which private page names exist, which /pages/
    deliberately does not (unknown and private names both 401 there). Its caller is the signed-in app (cookie).
    """
    denied = _private_canvas_api_denied('canvas/mtime')
    if denied:
        return denied
    resolved = _safe_canvas_path(str(CANVAS_PAGES_DIR), filename)
    if resolved is None or not resolved.exists() or not resolved.is_file():
        return jsonify({'error': 'not found'}), 404
    mtime = resolved.stat().st_mtime
    return jsonify({'mtime': mtime, 'filename': filename})


# ---------------------------------------------------------------------------
# Canvas Page Version History
# ---------------------------------------------------------------------------

@canvas_bp.route('/api/canvas/storage-findings', methods=['GET'])
def get_canvas_storage_findings():
    """[probation] advisory: canvas pages saved outside the API (direct file write, plugin
    copy) that keep state in browser storage. Read-only; pages are never blocked or changed.
    GET /api/canvas/storage-findings            -> every open finding
    GET /api/canvas/storage-findings?page=x.html -> that page's open finding (or none)
    PRIVATE (2026-12-19): findings name the tenant's pages.
    """
    denied = _private_canvas_api_denied('canvas/storage-findings')
    if denied:
        return denied
    label = _storage_findings.LABEL
    page = (request.args.get('page') or '').strip()
    if page:
        f = _storage_findings.finding_for(page)
        return jsonify({'label': label, 'page': page, 'finding': f, 'count': 1 if f else 0})
    items = _storage_findings.open_findings()
    return jsonify({'label': label, 'findings': items, 'count': len(items)})


@canvas_bp.route('/api/canvas/versions/<page_id>', methods=['GET'])
def get_page_versions(page_id):
    """List all saved versions of a canvas page.
    GET /api/canvas/versions/my-dashboard
    Returns: {"page_id": "my-dashboard", "versions": [...], "count": N}
    Same access as /pages/<page_id>.html (_page_history_denied): a private page's history needs a session.
    """
    denied = _page_history_denied(page_id)
    if denied is not None:
        return denied
    versions = list_versions(page_id)
    return jsonify({
        'page_id': page_id,
        'versions': versions,
        'count': len(versions),
    })


@canvas_bp.route('/api/canvas/versions/<page_id>/<int:timestamp>', methods=['GET'])
def preview_version(page_id, timestamp):
    """Preview a specific version's HTML content.
    GET /api/canvas/versions/my-dashboard/1709510400
    Returns the HTML content directly.
    Same access as /pages/<page_id>.html (_page_history_denied): this IS the page's (older) HTML.
    """
    denied = _page_history_denied(page_id)
    if denied is not None:
        return denied
    content = get_version_content(page_id, timestamp)
    if content is None:
        return jsonify({'error': 'Version not found'}), 404
    return Response(content, mimetype='text/html')


@canvas_bp.route('/api/canvas/versions/<page_id>/<int:timestamp>/restore', methods=['POST'])
def restore_page_version(page_id, timestamp):
    """Restore a canvas page to a previous version.
    POST /api/canvas/versions/my-dashboard/1709510400/restore
    Saves the current version before restoring.
    """
    success = restore_version(page_id, timestamp)
    if not success:
        return jsonify({'error': 'Version not found or restore failed'}), 404

    # Update manifest modified time
    manifest_save_ok = True
    with _manifest_lock:
        manifest = load_canvas_manifest()
        if page_id in manifest.get('pages', {}):
            manifest['pages'][page_id]['modified'] = datetime.now().isoformat()
            manifest_save_ok = save_canvas_manifest(manifest)

    if not manifest_save_ok:
        return jsonify({'status': 'error', 'error': 'manifest write failed — see server log'}), 500

    return jsonify({
        'status': 'ok',
        'page_id': page_id,
        'restored_from': timestamp,
        'message': f'Page restored to version from {time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp))}',
    })


# ---------------------------------------------------------------------------
# Build Log API — serves z-code session JSONL files parsed into human-readable lines
# The openclaw workspace is mounted into openvoiceui at /app/runtime/workspace/Agent
# JSONL session files are synced here: Agent/scripts/logs/zcode-sessions/*.jsonl
# ---------------------------------------------------------------------------

_BUILD_LOG_DIR = WORKSPACE_DIR / 'Agent' / 'scripts' / 'logs'
_ZCODE_SESSIONS_DIR = _BUILD_LOG_DIR / 'zcode-sessions'


def _parse_jsonl_to_lines(jsonl_path):
    """Parse a z-code JSONL session file into human-readable activity lines."""
    import json as _json
    results = []
    try:
        # the agent's own workspace: no-follow walk from the workspace mount
        with Anchored(WORKSPACE_DIR, jsonl_path).open('r', errors='replace') as _f:
            for raw in _f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = _json.loads(raw)
                except Exception:
                    continue
                if obj.get('type') != 'assistant':
                    continue
                ts_raw = obj.get('timestamp', '')
                ts = ts_raw[11:16] if len(ts_raw) >= 16 else '?'
                content = obj.get('message', {}).get('content', [])
                for c in content:
                    if not isinstance(c, dict):
                        continue
                    ct = c.get('type')
                    if ct == 'text':
                        text = c.get('text', '').strip()
                        if text:
                            short = text.replace('\n', ' ')[:160]
                            results.append((ts_raw, f'[{ts}] {short}'))
                    elif ct == 'tool_use':
                        name = c.get('name', '?')
                        inp = c.get('input', {})
                        _pfx = '/home/node/.openclaw/workspace/'
                        if name == 'Read':
                            fp = inp.get('file_path', '').replace(_pfx, '')
                            results.append((ts_raw, f'[{ts}] Reading: {fp}'))
                        elif name == 'WebSearch':
                            results.append((ts_raw, f'[{ts}] Searching: {inp.get("query", "")}'))
                        elif name == 'Bash':
                            cmd = inp.get('command', '').strip().replace('\n', ' ')[:100]
                            results.append((ts_raw, f'[{ts}] Running: {cmd}'))
                        elif name == 'Write':
                            fp = inp.get('file_path', '').replace(_pfx, '')
                            results.append((ts_raw, f'[{ts}] Writing: {fp}'))
                        elif name == 'Edit':
                            fp = inp.get('file_path', '').replace(_pfx, '')
                            results.append((ts_raw, f'[{ts}] Editing: {fp}'))
                        elif name == 'Glob':
                            results.append((ts_raw, f'[{ts}] Scanning: {inp.get("pattern", "")}'))
                        elif name == 'Grep':
                            results.append((ts_raw, f'[{ts}] Searching: {inp.get("pattern", "")}'))
                        elif name == 'TodoWrite':
                            todos = inp.get('todos', [])
                            in_prog = [
                                t['content'] for t in todos
                                if isinstance(t, dict) and t.get('status') == 'in_progress'
                            ]
                            if in_prog:
                                results.append((ts_raw, f'[{ts}] Starting: {in_prog[0][:80]}'))
                        elif name == 'Agent':
                            desc = inp.get('description', '')
                            if desc:
                                results.append((ts_raw, f'[{ts}] Spawning agent: {desc[:80]}'))
                        else:
                            results.append((ts_raw, f'[{ts}] {name}: {str(inp)[:80]}'))
    except Exception:
        pass
    return results


@canvas_bp.route('/api/canvas/build-log/<project>', methods=['GET'])
def canvas_build_log(project):
    """Return parsed z-code JSONL session activity as human-readable console lines.

    GET /api/canvas/build-log/<project>?lines=300&since=<iso-timestamp>
    Returns: {"lines": [...], "status": "ok", "sources": N, "updated_at": "..."}
    Returns: {"lines": [], "status": "no_log"} if no JSONL files found yet.

    PRIVATE: the tenant agent's own session lines (its text, the commands it ran, file paths), and an unknown
    project falls back to ALL session files. Gated (2026-11-27): test-dev served it logged-out, 200 / 24,875 B.
    The UI caller (default-pages/website-setup.html) sends Bearer + cookie via authGet.
    """
    import re as _re
    import json as _json
    if not _re.match(r'^[a-z0-9][a-z0-9\-_]{0,80}$', project):
        return jsonify({'error': 'Invalid project name'}), 400
    denied = _private_canvas_api_denied('build-log/' + project)   # name validated first: safe to log
    if denied:
        return denied

    try:
        n_lines = min(int(request.args.get('lines', 300)), 1000)
    except (ValueError, TypeError):
        n_lines = 300

    # Optional: only return lines after this ISO timestamp (for incremental polling)
    since_ts = request.args.get('since', '')

    try:
        sessions_dir = _ZCODE_SESSIONS_DIR
        if not sessions_dir.exists():
            return jsonify({'lines': [], 'status': 'no_log'})

        # Find JSONL files — use ALL of them sorted by mtime (single-tenant: newest = current build)
        all_jsonl = sorted(sessions_dir.glob('*.jsonl'), key=lambda p: p.stat().st_mtime)
        if not all_jsonl:
            return jsonify({'lines': [], 'status': 'no_log'})

        # Determine build start time from the project status file (if available)
        build_start_ts = ''
        status_path = CANVAS_PAGES_DIR / '_data' / 'builds' / f'{project}-status.json'
        if status_path.exists():
            try:
                with Anchored(CANVAS_PAGES_DIR, status_path).open('r') as _sf:  # no-follow
                    _sd = _json.load(_sf)
                build_start_ts = _sd.get('startedAt', '')
            except Exception:
                pass

        # Collect entries from all JSONL files, filtered to files updated after build start
        all_entries = []
        sources_used = 0
        for jf in all_jsonl:
            # Skip JSONL files older than build start (if we know it)
            if build_start_ts:
                import time as _time
                try:
                    # Compare file mtime to build start
                    file_mtime_iso = _time.strftime(
                        '%Y-%m-%dT%H:%M:%S', _time.gmtime(jf.stat().st_mtime)
                    )
                    if file_mtime_iso < build_start_ts[:19]:
                        continue
                except Exception:
                    pass
            entries = _parse_jsonl_to_lines(jf)
            if entries:
                all_entries.extend(entries)
                sources_used += 1

        if not all_entries:
            # Fall back: use ALL files if nothing matched the build-start filter
            for jf in all_jsonl:
                entries = _parse_jsonl_to_lines(jf)
                all_entries.extend(entries)
                sources_used += 1

        # Sort by timestamp string (ISO, sorts lexically), dedupe adjacent identical lines
        all_entries.sort(key=lambda x: x[0])

        # Filter by since_ts if provided
        if since_ts:
            all_entries = [(ts, line) for ts, line in all_entries if ts > since_ts]

        # Deduplicate: remove consecutive identical display lines
        deduped = []
        last_line = None
        for ts, line in all_entries:
            if line != last_line:
                deduped.append((ts, line))
                last_line = line

        # Return tail
        tail_entries = deduped[-n_lines:] if len(deduped) > n_lines else deduped
        lines_out = [line for _, line in tail_entries]
        last_ts = tail_entries[-1][0] if tail_entries else ''

        return jsonify({
            'lines': lines_out,
            'status': 'ok',
            'sources': sources_used,
            'total_lines': len(deduped),
            'updated_at': last_ts,
        })
    except Exception as exc:
        logger.error(f'Build log read error for {project}: {exc}')
        return jsonify({'lines': [], 'status': 'error', 'error': str(exc)}), 500


# ---------------------------------------------------------------------------
# DataForSEO: closed here
# ---------------------------------------------------------------------------
# These two sent any request with the one shared login. The SEO service of the platform does the same per
# account, with a record of who asked and which results are whose.

@canvas_bp.route('/api/dataforseo/balance', methods=['GET'])
@canvas_bp.route('/api/dataforseo/proxy', methods=['POST'])
def dataforseo_closed():
    logger.warning('DataForSEO: closed route called: %s %s', request.method, request.path)
    return jsonify({'error': 'This address is closed. Use the SEO service of the platform instead.'}), 410

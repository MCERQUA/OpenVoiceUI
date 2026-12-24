"""Canonical path constants for all runtime and asset directories."""
import os
from pathlib import Path

APP_ROOT = Path(__file__).parent.parent

# Runtime data (gitignored, docker-mounted)
RUNTIME_DIR = APP_ROOT / "runtime"
UPLOADS_DIR = RUNTIME_DIR / "uploads"
CANVAS_PAGES_DIR = Path(os.getenv("CANVAS_PAGES_DIR", str(RUNTIME_DIR / "canvas-pages")))
KNOWN_FACES_DIR = RUNTIME_DIR / "known_faces"
MUSIC_DIR = RUNTIME_DIR / "music"
GENERATED_MUSIC_DIR = RUNTIME_DIR / "generated_music"
FACES_DIR = RUNTIME_DIR / "faces"
FACE_MANIFEST_PATH = RUNTIME_DIR / "face-manifest.json"
TRANSCRIPTS_DIR = RUNTIME_DIR / "transcripts"
# usage.db holds conversation_log (the table the session-recovery prime reads on
# reconnect) + usage tracking. Default location lives in the container's writable
# layer, which is WIPED on a container *recreate* (compose up with a new image /
# --force-recreate) — that silently destroys conversation history and kills the
# graceful "[SESSION_RECOVERED]" pickup. OVUI_DB_PATH points it at a bind-mounted
# dir (/app/runtime/db) so history survives recreates. See docs/jambot.
DB_PATH = Path(os.getenv("OVUI_DB_PATH", str(RUNTIME_DIR / "usage.db")))
# Ready-made pages held back from an update (services/default_pages.py): beside the database, so it
# is on the server's own volume.
KEPT_PAGES_PATH = DB_PATH.parent / "default-pages-kept.json"
CANVAS_MANIFEST_PATH = RUNTIME_DIR / "canvas-manifest.json"
VOICE_CLONES_DIR = RUNTIME_DIR / "voice-clones"
# Voice-clone PROVIDER-SEAM state (policy.json now; codes/consent/audit/jobs
# later — docs/jambot/ovu-voice-clone-seam-spec.md). Lives INSIDE
# VOICE_CLONES_DIR because that is the bind-mounted, per-tenant volume
# (<clients-root>/<tenant>/openvoiceui/voice-clones); a plain runtime/ subdir
# is container-writable-layer only and is lost on recreate. The leading '_'
# keeps it out of every voice listing (voice ids are clone_*), and the
# workspace file API refuses writes under it.
VOICE_CLONE_SEAM_DIR = VOICE_CLONES_DIR / "_seam"
VOICE_SESSION_FILE = str(RUNTIME_DIR / ".voice-session-counter")
ACTIVE_PROFILE_FILE = RUNTIME_DIR / "profiles" / ".active-profile"
WORKSPACE_DIR = Path(os.getenv('WORKSPACE_DIR', str(RUNTIME_DIR / 'workspace')))
# Dedicated, isolated sandbox for the Monaco editor + terminal canvas blocks.
# Deliberately NOT the shared WORKSPACE_DIR (agent data tree) — kept separate so
# the code blocks have a clean, reversible root. Widen to the agent workspace later.
CODE_WORKSPACE_DIR = Path(os.getenv('CODE_WORKSPACE_DIR', str(RUNTIME_DIR / 'code-workspace')))

# Camera Capture — server-authoritative photo/album storage
CAPTURES_DIR = Path(os.getenv("CAPTURES_DIR", str(RUNTIME_DIR / "captures")))

# Installed plugins + the optional local plugin catalog. The Docker image sets
# PLUGIN_DIR=/app/plugins and PLUGIN_CATALOG_DIR=/app/plugin-catalog (the documented
# mounts); a bare install keeps installed plugins under runtime/ (writable, gitignored).
PLUGIN_DIR = Path(os.getenv("PLUGIN_DIR") or str(RUNTIME_DIR / "plugins"))
PLUGIN_CATALOG_DIR = Path(os.getenv("PLUGIN_CATALOG_DIR") or str(APP_ROOT / "plugin-catalog"))

# ── Multi-tenant host layout (operator deployments only) ──────────────────────
# A plain install sets none of these; every feature that needs one reports
# "not configured" instead of guessing a host path. Read per call so tests and
# a running operator can change them without a re-import.
#   OVU_CLIENTS_ROOT     per-tenant data root as seen by this process
#                        (one <tenant>/ dir per client; also the host path the
#                        operator's host-side agents use)
#   PLATFORM_CONFIG_DIR  shared platform config dir (credential catalog, tenant
#                        registry.json, shared icon library, platform key file)
def clients_root():
    """Per-tenant data root (Path) or None when this is not a multi-tenant host."""
    v = os.getenv("OVU_CLIENTS_ROOT", "").strip()
    return Path(v) if v else None


def platform_root():
    """Shared platform config dir (Path) or None when unset."""
    v = os.getenv("PLATFORM_CONFIG_DIR", "").strip()
    return Path(v) if v else None


# Bundled assets (git-tracked, stay at root)
SOUNDS_DIR = APP_ROOT / "sounds"
STATIC_DIR = APP_ROOT / "static"
DEFAULT_PAGES_DIR = APP_ROOT / "default-pages"
# Shared JS modules for canvas pages, seeded into <canvas-pages>/_shared/ on startup
CANVAS_SHARED_DIR = APP_ROOT / "canvas-shared"

# JamBot client backend (services/biz): core collection schemas + the shared
# field library ship in the image; the page SDK is served at /jb/v1/jb.js.
BIZ_SCHEMAS_DIR = APP_ROOT / "default-schemas"
JB_SDK_DIR = APP_ROOT / "jb"

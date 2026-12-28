"""
routes/music.py — Music System Blueprint (P2-T4)

Extracted from server.py during Phase 2 blueprint split.
Registers routes:
  GET  /music/<filename>
  GET  /generated_music/<filename>
  GET  /api/music                     (action: list|play|pause|resume|stop|skip|next|next_up|volume|status|shuffle|sync|confirm)
  POST /api/music/transition          (DJ transition pre-queue)
  GET  /api/music/transition          (check pending transition)
  POST /api/music/upload              (upload a track)
  GET  /api/music/playlists           (CRUD: list playlists with track counts)
  DELETE /api/music/track/<playlist>/<filename>  (CRUD: delete a track)
  PUT  /api/music/track/<playlist>/<filename>/metadata  (CRUD: update track metadata)
  GET/POST /api/music/manage, POST /api/music/manage/undo  (song manager)
  POST/PATCH/DELETE /api/music/playlists[/<id>], POST /api/music/playlists/<id>/order
"""

import html as _html
import json
import logging
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from flask import Blueprint, g, jsonify, request, send_file
from routes.static_files import _safe_path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

from services import song_cues
from services import quick_cues
from services.paths import DB_PATH, MUSIC_DIR, GENERATED_MUSIC_DIR
from services.safe_open import Anchored, UnsafePath  # no-follow I/O (agent-writable dirs)
from services.song_manager import ManagerError, SongManager

logger = logging.getLogger(__name__)

MUSIC_DIR.mkdir(parents=True, exist_ok=True)
GENERATED_MUSIC_DIR.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# Shared music state (in-process; single-worker deployments only)
# ---------------------------------------------------------------------------

_music_state_lock = threading.Lock()

current_music_state = {
    "playing": False,
    "current_track": None,
    "volume": 0.3,          # 0.0 – 1.0
    "queue": [],
    "shuffle": False,
    "track_started_at": None,
    "dj_transition_pending": False,
    "next_track": None,
    # Track reservation — prevents race conditions between tool calls and text detection
    "reserved_track": None,
    "reserved_at": None,
    "reservation_id": None,
    "current_playlist": "library",  # 'library' | 'generated'
}

# ---------------------------------------------------------------------------
# Reservation helpers
# ---------------------------------------------------------------------------

def reserve_track(track):
    """Reserve a track the agent has announced; expires after 30 s."""
    with _music_state_lock:
        current_music_state["reserved_track"] = track
        current_music_state["reserved_at"] = time.time()
        current_music_state["reservation_id"] = str(uuid.uuid4())[:8]
        rid = current_music_state["reservation_id"]
    print(f"🎵 Track reserved: {track.get('name', 'Unknown')} (ID: {rid})")
    return rid


def get_reserved_track():
    """Return the reserved track if still valid (30-second window)."""
    with _music_state_lock:
        if not current_music_state.get("reserved_track"):
            return None
        reserved_at = current_music_state.get("reserved_at", 0)
        if time.time() - reserved_at > 30:
            print(f"🎵 Track reservation expired (was {current_music_state['reserved_track'].get('name', 'Unknown')})")
            current_music_state["reserved_track"] = None
            current_music_state["reserved_at"] = None
            current_music_state["reservation_id"] = None
            return None
        return current_music_state["reserved_track"]


def clear_reservation():
    """Clear the active reservation (called when frontend confirms playback)."""
    with _music_state_lock:
        if current_music_state.get("reserved_track"):
            print(f"🎵 Reservation cleared: {current_music_state['reserved_track'].get('name', 'Unknown')}")
        current_music_state["reserved_track"] = None
        current_music_state["reserved_at"] = None
        current_music_state["reservation_id"] = None

# ---------------------------------------------------------------------------
# Shuffle bag — every track in a playlist plays once before any repeats
# ---------------------------------------------------------------------------
# Picking with random.choice() means some tracks come up again and again while
# others are never heard. Instead, remember which tracks have played in the
# current cycle (per playlist) and pick only from the rest; when every track has
# played, a new cycle starts. Kept on the server volume next to the usage DB so
# it survives restarts — never in the browser.

SHUFFLE_BAG_PATH = DB_PATH.parent / "music-shuffle-bags.json"
_shuffle_lock = threading.Lock()


def _load_shuffle_bags():
    try:
        data = json.loads(SHUFFLE_BAG_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_shuffle_bags(bags):
    try:
        SHUFFLE_BAG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SHUFFLE_BAG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(bags))
        tmp.replace(SHUFFLE_BAG_PATH)
    except OSError as e:
        print(f"🎵 Shuffle bag not saved: {e}")


def shuffle_pick(playlist, music_files, exclude_name=None, consume=True):
    """Pick the next track from the playlist's shuffle bag.

    exclude_name: the track playing now, never picked twice in a row unless it
    is the only track. consume=False peeks (next_up / DJ transition announce a
    track without playing it; the play that follows marks it).
    """
    if not music_files:
        return None
    with _shuffle_lock:
        bags = _load_shuffle_bags()
        def key(t):  # own playlists can hold the same name from both folders
            return t.get("id") or t["name"]

        names = {key(t) for t in music_files}
        played = set(bags.get(playlist, [])) & names   # deleted tracks drop out
        remaining = [t for t in music_files if key(t) not in played]
        if not remaining:                              # cycle complete
            played = set()
            remaining = list(music_files)
        choices = [t for t in remaining if t["name"] != exclude_name] or remaining
        selected = random.choice(choices)
        if consume:
            played.add(key(selected))
            bags[playlist] = sorted(played)
            _save_shuffle_bags(bags)
    return selected


def shuffle_mark_played(playlist, track):
    """Count a track asked for by name as played in the current cycle."""
    if not track:
        return
    with _shuffle_lock:
        bags = _load_shuffle_bags()
        played = set(bags.get(playlist, []))
        played.add(track.get("id") or track["name"])
        bags[playlist] = sorted(played)
        _save_shuffle_bags(bags)

# ---------------------------------------------------------------------------
# Metadata helpers
# ---------------------------------------------------------------------------


# Own playlists, Other and the kept details of deleted songs: server-only, on the same
# volume as the usage database (and the shuffle bags), never in a folder that is served.
SONG_STATE_DIR = DB_PATH.parent


def song_manager():
    """Built per call so the folders are read at call time."""
    return SongManager(MUSIC_DIR, GENERATED_MUSIC_DIR, SONG_STATE_DIR)


def forget_songs(gone):
    """Stop announcing songs that were deleted or put in Other. gone = [(source, filename)]."""
    gone = set(gone)

    def hit(track):
        return bool(track) and (track.get("playlist") in ("library", "generated")
                                and (track["playlist"], track.get("filename")) in gone)

    if hit(current_music_state.get("next_track")):
        current_music_state["next_track"] = None
        current_music_state["dj_transition_pending"] = False
    if hit(current_music_state.get("reserved_track")):
        clear_reservation()


def stop_deleted(gone):
    """A deleted file cannot keep playing."""
    current = current_music_state.get("current_track") or {}
    if (current.get("playlist"), current.get("filename")) in set(gone):
        current_music_state["current_track"] = None
        current_music_state["playing"] = False
    forget_songs(gone)

def load_music_metadata():
    """Load library playlist metadata from JSON file."""
    metadata_file = MUSIC_DIR / "music_metadata.json"
    if metadata_file.exists():
        try:
            with Anchored(MUSIC_DIR, metadata_file).open("r") as f:  # no-follow
                return json.load(f)
        except Exception as e:
            print(f"Error loading music metadata: {e}")
    return {}


def load_generated_music_metadata():
    """Load AI-generated playlist metadata from JSON file."""
    metadata_file = GENERATED_MUSIC_DIR / "generated_metadata.json"
    if metadata_file.exists():
        try:
            with Anchored(GENERATED_MUSIC_DIR, metadata_file).open("r") as f:  # no-follow
                return json.load(f)
        except Exception as e:
            print(f"Error loading generated music metadata: {e}")
    return {}


def save_music_metadata(metadata):
    """Persist library playlist metadata (atomic write — safe against mid-write crashes)."""
    # random O_EXCL temp + rename in a no-follow-pinned dir (music/ is agent-writable;
    # the old fixed '.tmp' name could be pre-planted as a symlink)
    Anchored(MUSIC_DIR, "music_metadata.json").atomic_write_text(json.dumps(metadata, indent=2))


def save_generated_music_metadata(metadata):
    """Persist AI-generated playlist metadata (atomic write — safe against mid-write crashes)."""
    Anchored(GENERATED_MUSIC_DIR, "generated_metadata.json").atomic_write_text(
        json.dumps(metadata, indent=2))


def load_playlist_order(playlist):
    """Load saved track order for the given playlist (list of filenames)."""
    music_dir = GENERATED_MUSIC_DIR if playlist == "generated" else MUSIC_DIR
    order_file = music_dir / "order.json"
    if order_file.exists():
        try:
            with Anchored(music_dir, "order.json").open("r") as f:  # no-follow
                return json.load(f)
        except Exception:
            pass
    return []


def save_playlist_order(playlist, order):
    """Persist track order for the given playlist (atomic write)."""
    music_dir = GENERATED_MUSIC_DIR if playlist == "generated" else MUSIC_DIR
    Anchored(music_dir, "order.json").atomic_write_text(json.dumps(order, indent=2))


def get_music_files(playlist="library"):
    """
    Return list of track dicts for the given playlist.
    playlist: 'library' | 'generated' | 'spotify' | 'all' (both folders) | 'other' | an own playlist id
    library / generated leave out the songs in Other, and respect order.json.
    """
    if playlist == "spotify":
        return []
    if playlist in ("all", "other") or playlist.startswith("pl_"):
        manager = song_manager()
        items = manager.all_items() if playlist == "all" else manager.playlist_items(playlist) or []
        by_key = {(source, t["filename"]): t
                  for source in {s for s, _ in items} for t in _folder_tracks(source)}
        tracks = [{**by_key[key], "id": f"{key[0]}/{key[1]}"} for key in items if key in by_key]
        if playlist == "all":
            tracks.sort(key=lambda t: (t["name"].lower(), t["id"]))
        return tracks
    source = "generated" if playlist == "generated" else "library"
    hidden = {name for folder, name in song_manager().hidden() if folder == source}
    return [t for t in _folder_tracks(source) if t["filename"] not in hidden]


def _folder_tracks(playlist):
    """Every song in one folder ('library' | 'generated'), Other included."""
    music_extensions = {".mp3", ".wav", ".ogg", ".m4a", ".webm"}

    if playlist == "generated":
        music_dir = GENERATED_MUSIC_DIR
        metadata = load_generated_music_metadata()
        url_prefix = "/generated_music/"
        default_artist = "Jam-Bot"
    else:
        music_dir = MUSIC_DIR
        metadata = load_music_metadata()
        url_prefix = "/music/"
        default_artist = "AI DJ"

    files = []
    # Per-song context for the reacting avatar. NO lyrics here: GET /api/music needs no login.
    cues_on_disk = song_cues.existing() if playlist == "generated" else {}
    for f in music_dir.iterdir():
        if f.is_file() and f.suffix.lower() in music_extensions:
            stat = f.stat()
            track_info = {
                "filename": f.name,
                "name": f.stem,
                "size_bytes": stat.st_size,
                "mtime": stat.st_mtime,
                "format": f.suffix.lower()[1:],
                "url_prefix": url_prefix,
                "playlist": playlist,
            }
            if f.name in metadata:
                meta = metadata[f.name]
                track_info.update({
                    "title": meta.get("title", f.stem),
                    "artist": meta.get("artist", default_artist),
                    "duration_seconds": meta.get("duration_seconds", 120),
                    "description": meta.get("description", ""),
                    "phone_number": meta.get("phone_number"),
                    "ad_copy": meta.get("ad_copy", ""),
                    "fun_facts": meta.get("fun_facts", []),
                    "genre": meta.get("genre", "Unknown"),
                    "energy": meta.get("energy", "medium"),
                    "dj_intro_hints": meta.get("dj_intro_hints", []),
                })
            else:
                track_info.update({
                    "title": f.stem,
                    "artist": default_artist,
                    "duration_seconds": 120,
                    "description": "A track from the music library!" if playlist == "library" else "An AI-generated original!",
                    "phone_number": None,
                    "ad_copy": "",
                    "fun_facts": [],
                    "genre": "Unknown",
                    "energy": "medium",
                    "dj_intro_hints": [],
                })
            if playlist == "generated":
                track_info["kind"] = (metadata.get(f.name) or {}).get("kind")
                track_info.update(song_cues.fields(f.name, track_info["size_bytes"], cues_on_disk))
            files.append(track_info)

    # Apply saved order if present; unordered tracks fall to end alphabetically
    saved_order = load_playlist_order(playlist)
    if saved_order:
        order_index = {name: i for i, name in enumerate(saved_order)}
        fallback = len(saved_order)
        files.sort(key=lambda x: (order_index.get(x["filename"], fallback), x["name"].lower()))
    else:
        files.sort(key=lambda x: x["name"].lower())
    return files


def get_latest_generated_track():
    """Return the most-recently-generated track dict (by file mtime), or None.
    Songs in Other are passed over (deleted ones are no longer audio files).

    'The last track you made' has no other authoritative source — metadata
    created_date is date-only, and the playlist is sorted alphabetically. File
    mtime is the only reliable recency signal. Adds 'url' + 'download_url'.
    """
    music_extensions = {".mp3", ".wav", ".ogg", ".m4a", ".webm"}
    other = {name for source, name in song_manager().hidden() if source == "generated"}
    try:
        candidates = [
            f for f in GENERATED_MUSIC_DIR.iterdir()
            if f.is_file() and f.suffix.lower() in music_extensions and f.name not in other
        ]
    except FileNotFoundError:
        return None
    if not candidates:
        return None
    newest = max(candidates, key=lambda f: f.stat().st_mtime)
    metadata = load_generated_music_metadata()
    meta = metadata.get(newest.name, {})
    return {
        "filename": newest.name,
        "title": meta.get("title", newest.stem),
        "artist": meta.get("artist", "Jam-Bot"),
        "url": f"/generated_music/{newest.name}",
        "download_url": f"/generated_music/{newest.name}?download=1",
        "created_date": meta.get("created_date", ""),
        "mtime": newest.stat().st_mtime,
        "kind": meta.get("kind"),
        **song_cues.fields(newest.name, newest.stat().st_size, song_cues.existing()),
    }


def _build_dj_hints(track):
    """Build a DJ hints string from track metadata."""
    title = track.get("title", track["name"])
    description = track.get("description", "")
    phone = track.get("phone_number")
    ad_copy = track.get("ad_copy", "")
    fun_facts = track.get("fun_facts", [])
    duration = track.get("duration_seconds", 120)
    duration_str = f"{int(duration // 60)}:{int(duration % 60):02d}"

    hints = f"Title: {title}. Duration: {duration_str}."
    if description:
        hints += f" About: {description}"
    if phone:
        hints += f" Call: {phone}"
    if ad_copy:
        hints += f" Ad: {ad_copy}"
    if fun_facts:
        hints += f" Fun fact: {random.choice(fun_facts)}"
    return hints

# ---------------------------------------------------------------------------
# Blueprint
# ---------------------------------------------------------------------------

music_bp = Blueprint("music", __name__)

# MIME type map shared by file-serving routes
_AUDIO_MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".webm": "audio/webm",
}


def _download_name_for(music_dir, music_path, metadata_loader):
    """Build a friendly download filename from track metadata title, else the stem."""
    try:
        meta = (metadata_loader() or {}).get(music_path.name, {})
        title = (meta.get("title") or "").strip()
    except Exception:
        title = ""
    base = title or music_path.stem
    # Keep it filesystem/HTTP-header safe
    safe = re.sub(r"[^\w\- ]+", "", base).strip().replace(" ", "-") or music_path.stem
    return f"{safe}{music_path.suffix.lower()}"


@music_bp.route("/music/<filename>")
def serve_music_file(filename):
    """Serve library music files. ?download=1 forces a save-to-disk download."""
    music_path = _safe_path(MUSIC_DIR, filename)
    if music_path is None or not music_path.exists():
        return jsonify({"error": "Track not found"}), 404
    mime_type = _AUDIO_MIME_TYPES.get(music_path.suffix.lower(), "audio/mpeg")
    # music/ is agent-writable and /music/ is public: serve from ONE no-follow open
    # of the requested name (review 2 of PR #597, H-C); a symlink is a 404.
    if request.args.get("download"):
        resp = Anchored(MUSIC_DIR, filename).send(
            mimetype=mime_type, as_attachment=True,
            download_name=_download_name_for(MUSIC_DIR, music_path, load_music_metadata),
        )
    else:
        resp = Anchored(MUSIC_DIR, filename).send(mimetype=mime_type)
    return resp if resp is not None else (jsonify({"error": "Track not found"}), 404)


@music_bp.route("/generated_music/<filename>")
def serve_generated_music_file(filename):
    """Serve AI-generated music files. ?download=1 forces a save-to-disk download."""
    music_path = _safe_path(GENERATED_MUSIC_DIR, filename)
    if music_path is None or not music_path.exists():
        return jsonify({"error": "Generated track not found"}), 404
    mime_type = _AUDIO_MIME_TYPES.get(music_path.suffix.lower(), "audio/mpeg")
    if request.args.get("download"):
        resp = Anchored(GENERATED_MUSIC_DIR, filename).send(
            mimetype=mime_type, as_attachment=True,
            download_name=_download_name_for(
                GENERATED_MUSIC_DIR, music_path, load_generated_music_metadata),
        )
    else:
        resp = Anchored(GENERATED_MUSIC_DIR, filename).send(mimetype=mime_type)
    return resp if resp is not None else (jsonify({"error": "Generated track not found"}), 404)


# Generated files that are not songs live in fixed subfolders of generated_music/
# (routes/suno.py): sfx/ sound effects, wav/ lossless conversions, video/ music
# videos. The route above takes a single path segment, so every link Suno's status
# and callback handed out for these (/generated_music/sfx/<file>, ...) was a 404.
_GENERATED_SUBDIRS = ("sfx", "wav", "video", "covers", "recovered", "removefx", "midi", "speech", "versions")
_GENERATED_SUBDIR_MIME_TYPES = {**_AUDIO_MIME_TYPES, ".mp4": "video/mp4", ".json": "application/json",
                                ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                                ".webp": "image/webp"}


@music_bp.route("/generated_music/<subdir>/<filename>")
def serve_generated_subdir_file(subdir, filename):
    """Serve a generated sound effect, WAV conversion or music video. ?download=1 saves it."""
    if subdir not in _GENERATED_SUBDIRS:
        return jsonify({"error": "Generated file not found"}), 404
    base = GENERATED_MUSIC_DIR / subdir
    file_path = _safe_path(base, filename)
    if file_path is None or not file_path.is_file():
        return jsonify({"error": "Generated file not found"}), 404
    mime_type = _GENERATED_SUBDIR_MIME_TYPES.get(file_path.suffix.lower(), "application/octet-stream")
    f = Anchored(GENERATED_MUSIC_DIR, f"{subdir}/{filename}")  # no-follow from the mount
    if request.args.get("download"):
        resp = f.send(mimetype=mime_type, as_attachment=True, download_name=f.name)
    else:
        resp = f.send(mimetype=mime_type)
    return resp if resp is not None else (jsonify({"error": "Generated file not found"}), 404)


def _is_named(track, query):
    """True when query is this song's exact title or file name (any case, smart quotes)."""
    quotes = str.maketrans({'\u2018': "'", '\u2019': "'", '\u201c': '"', '\u201d': '"'})
    wanted = query.lower().translate(quotes).strip()
    return wanted in {str(track.get(k) or "").lower().translate(quotes) for k in ("name", "filename", "title")}


def _made_at(track):
    folder = GENERATED_MUSIC_DIR if track["playlist"] == "generated" else MUSIC_DIR
    try:
        return (folder / track["filename"]).stat().st_mtime
    except OSError:
        return 0.0


def _named_song(query, music_files, folders):
    """The song with exactly this file name, name or title, in the open list or in either folder.

    -> (track or None, how many songs it could have meant). A file name means that file: the open list
    first. A name or title that fits several songs means the newest one. Songs in Other are taken only
    when the open list holds them or nothing else fits.
    """
    def key(t):
        return t["playlist"], t["filename"]

    songs = {}
    for t in [*music_files, *(t for folder in folders for t in _folder_tracks(folder))]:
        songs.setdefault(key(t), t)
    named = [t for t in songs.values() if _is_named(t, query)]
    if len(named) < 2:
        return (named[0], 1) if named else (None, 0)
    open_keys = {key(t) for t in music_files}
    hidden = song_manager().hidden()
    named = [t for t in named if key(t) in open_keys or key(t) not in hidden] or named
    by_file = [t for t in named if _is_named({"filename": t["filename"]}, query)]
    if by_file:
        return by_file[0], 1
    return max(named, key=_made_at), len(named)


def _track_url(track):
    # '%', '#' and '?' would change the address or cut it short: the file would be a 404, and silence
    name = track["filename"].replace("%", "%25").replace("#", "%23").replace("?", "%3F")
    return f"{track.get('url_prefix', '/music/')}{name}"


@music_bp.route("/api/music", methods=["GET"])
def handle_music():
    """
    All-in-one music endpoint.
    Query params:
      action   : list | play | pause | resume | stop | skip | next | next_up |
                 volume | status | shuffle | sync | confirm
      track    : track name or filename (for play)
      volume   : 0-100 (for volume action)
      playlist : 'library' | 'generated'
    """
    action = request.args.get("action", "list")
    track_param = request.args.get("track", "")
    volume_param = request.args.get("volume", "")
    requested = request.args.get("playlist")
    # Listening to one song (the popup, or a song named from Other) must not make
    # that list the one that next / autoplay carry on with.
    # Without a sign-in (app.py sets this; only "list" and "latest" get here then): the shared
    # lists only, and the player is not moved.
    signed_out = g.get("signed_out", False)
    if signed_out and requested and (requested == "other" or requested.startswith("pl_")):
        return jsonify({"error": "Unauthorized", "code": "auth_required"}), 401
    preview = signed_out or bool(request.args.get("preview")) or bool(
        action == "play" and track_param and requested == "other")
    playlist = requested or ("library" if signed_out else current_music_state.get("current_playlist", "library"))
    if playlist == "music":   # the player's own word for the library ("Playlist 1")
        playlist = "library"

    if playlist == "other" or playlist.startswith("pl_"):
        if song_manager().playlist_exists(playlist):
            if not preview:
                current_music_state["current_playlist"] = playlist
        elif requested:
            message = "That playlist is not here any more."
            return jsonify({"action": "error", "error": message, "response": message}), 404
        else:
            playlist = current_music_state["current_playlist"] = "library"
    elif playlist in ("all", "library", "generated", "spotify", "external") and not preview:
        current_music_state["current_playlist"] = playlist

    # ── EXTERNAL (SoundCloud / Bandcamp iframe embeds) ────────────────────
    # Handle before get_music_files — external tracks have no local files
    if action == "external":
        provider = request.args.get("provider", "unknown")
        url = request.args.get("url", "")
        title = request.args.get("title", url)
        artist = request.args.get("artist", provider)
        current_music_state["current_playlist"] = "external"
        current_music_state["playing"] = True
        current_music_state["track_started_at"] = time.time()
        external_track = {
            "title": title,
            "name": title,
            "artist": artist,
            "playlist": "external",
            "source": provider,
            "url": url,
            "filename": None,
        }
        current_music_state["current_track"] = external_track
        print(f"🎵 External mode ({provider}): '{title}' — {url}")
        return jsonify({
            "action": "external",
            "provider": provider,
            "track": external_track,
            "playlist": "external",
            "source": provider,
            "response": f"Now streaming '{title}' from {provider}.",
        })

    # ── LATEST ────────────────────────────────────────────────────────────
    # "The last track you made" — authoritative newest-by-mtime generated song.
    if action == "latest":
        latest = get_latest_generated_track()
        if not latest:
            return jsonify({"action": "latest", "track": None,
                            "response": "No generated tracks yet."})
        return jsonify({
            "action": "latest",
            "track": latest,
            "response": f"Latest generated track: '{latest['title']}'.",
        })

    # ── SPOTIFY ───────────────────────────────────────────────────────────
    # Handle before get_music_files — Spotify has no local files
    if action == "spotify":
        track = request.args.get("track", "Unknown Track")
        artist = request.args.get("artist", "Spotify")
        album = request.args.get("album", "")
        current_music_state["current_playlist"] = "spotify"
        current_music_state["playing"] = True
        current_music_state["track_started_at"] = time.time()
        spotify_track = {
            "title": track,
            "name": track,
            "artist": artist,
            "album": album,
            "playlist": "spotify",
            "source": "spotify",
            "filename": None,
        }
        current_music_state["current_track"] = spotify_track
        print(f"🎵 Spotify mode: '{track}' by {artist}")
        return jsonify({
            "action": "spotify",
            "track": spotify_track,
            "playlist": "spotify",
            "source": "spotify",
            "response": f"Now streaming '{track}' by {artist} from Spotify.",
        })

    try:
        music_files = get_music_files(playlist)

        # ── LIST ──────────────────────────────────────────────────────────
        if action == "list":
            if playlist == "spotify":
                return jsonify({
                    "tracks": [],
                    "count": 0,
                    "playlist": "spotify",
                    "available_playlists": ["library", "generated", "spotify"],
                    "source": "spotify",
                    "response": "Spotify streaming mode. Ask me to play any song, album, or playlist on Spotify.",
                })
            if not music_files:
                return jsonify({
                    "tracks": [],
                    "count": 0,
                    "playlist": playlist,
                    "available_playlists": ["library", "generated", "spotify"],
                    "response": ("That playlist is empty." if playlist == "other" or playlist.startswith("pl_") else
                                 "I don't have any music yet! Upload some MP3s to my music folder and I'll spin them for you."),
                })
            track_names = [t["name"] for t in music_files]
            return jsonify({
                "tracks": music_files,
                "count": len(music_files),
                "playlist": playlist,
                "available_playlists": ["library", "generated", "spotify"],
                "response": (
                    f"I've got {len(music_files)} track{'s' if len(music_files) != 1 else ''} ready to spin: "
                    f"{', '.join(track_names[:5])}{'...' if len(track_names) > 5 else ''}"
                ),
            })

        # ── PLAY ──────────────────────────────────────────────────────────
        elif action == "play":
            # A song named exactly plays from any list: also from the folder that is not open in the
            # player (a tag for a fresh song names its file), and from Other.
            named, choices = None, 0
            if track_param and playlist not in ("spotify", "external"):
                folders = ("library", "generated") if playlist == "library" else ("generated", "library")
                named, choices = _named_song(track_param, music_files, folders)
            if not music_files and not named:
                return jsonify({"action": "error", "response": "No music files! My DJ booth is empty. Get me some tunes!"})

            selected = named
            if track_param:
                track_lower = track_param.lower()
                # Normalize smart quotes to ASCII for matching
                _quote_map = str.maketrans({'\u2018': "'", '\u2019': "'", '\u201c': '"', '\u201d': '"'})
                track_norm = track_lower.translate(_quote_map)
                for t in ([] if selected else music_files):
                    t_name = t["name"].lower()
                    t_file = t["filename"].lower()
                    t_title = t.get("title", "").lower().translate(_quote_map)
                    if (track_norm in t_name
                            or track_norm in t_file
                            or track_norm in t_title):
                        selected = t
                        break
                if not selected:
                    return jsonify({
                        "action": "error",
                        "response": f"Can't find a track matching '{track_param}'. Try 'list music' to see what I have.",
                    })
                print(f"🎵 PLAY matched: query='{track_param}' → file='{selected['filename']}' title='{selected.get('title', '')}'")
                if selected in music_files:
                    shuffle_mark_played(playlist, selected)
            else:
                current_name = (current_music_state.get("current_track") or {}).get("name")
                selected = shuffle_pick(playlist, music_files, exclude_name=current_name)

            current_music_state["playing"] = True
            current_music_state["current_track"] = selected
            current_music_state["track_started_at"] = time.time()
            reservation_id = reserve_track(selected)

            title = selected.get("title", selected["name"])
            description = selected.get("description", "")
            duration = selected.get("duration_seconds", 120)

            answer = {
                "action": "play",
                "track": selected,
                "url": _track_url(selected),
                "playlist": playlist,
                "duration_seconds": duration,
                "dj_hints": _build_dj_hints(selected),
                "reservation_id": reservation_id,
                "response": f"Now playing '{title}'! {description if description else 'Lets gooo!'}",
            }
            if choices > 1:
                answer["choices"] = choices
                answer["note"] = (f"{choices} songs are called \"{track_param}\". "
                                  f"Playing the newest one, file {selected['filename']}.")
                answer["response"] = f"{answer['note']} {answer['response']}"
            return jsonify(answer)

        # ── PAUSE ─────────────────────────────────────────────────────────
        elif action == "pause":
            current_music_state["playing"] = False
            track_name = (current_music_state.get("current_track") or {}).get("name", "the music")
            return jsonify({"action": "pause", "response": f"Pausing {track_name}. Taking a breather."})

        # ── RESUME ────────────────────────────────────────────────────────
        elif action == "resume":
            current_music_state["playing"] = True
            track_name = (current_music_state.get("current_track") or {}).get("name", "the music")
            return jsonify({"action": "resume", "response": f"Resuming {track_name}. Back on the air!"})

        # ── STOP ──────────────────────────────────────────────────────────
        elif action == "stop":
            current_music_state["playing"] = False
            current_music_state["current_track"] = None
            return jsonify({"action": "stop", "response": "Music stopped. Silence... beautiful, terrible silence."})

        # ── SKIP / NEXT ───────────────────────────────────────────────────
        elif action in ("skip", "next"):
            if not music_files:
                return jsonify({"action": "error", "response": "No music to skip to!"})

            current_name = (current_music_state.get("current_track") or {}).get("name")
            selected = shuffle_pick(playlist, music_files, exclude_name=current_name)

            current_music_state["playing"] = True
            current_music_state["current_track"] = selected
            current_music_state["track_started_at"] = time.time()
            reservation_id = reserve_track(selected)

            title = selected.get("title", selected["name"])
            description = selected.get("description", "")
            duration = selected.get("duration_seconds", 120)

            return jsonify({
                "action": "play",
                "track": selected,
                "url": _track_url(selected),
                "playlist": playlist,
                "duration_seconds": duration,
                "dj_hints": _build_dj_hints(selected),
                "reservation_id": reservation_id,
                "response": f"Skipping! Next up: '{title}'! {description if description else ''}",
            })

        # ── NEXT_UP ───────────────────────────────────────────────────────
        elif action == "next_up":
            if not music_files:
                return jsonify({"action": "error", "response": "No tracks available!"})

            current_name = (current_music_state.get("current_track") or {}).get("name")
            selected = shuffle_pick(playlist, music_files, exclude_name=current_name, consume=False)
            current_music_state["next_track"] = selected

            title = selected.get("title", selected["name"])
            duration = selected.get("duration_seconds", 120)

            return jsonify({
                "action": "next_up",
                "track": selected,
                "duration_seconds": duration,
                "dj_hints": _build_dj_hints(selected),
                "response": f"Coming up next: '{title}'!",
            })

        # ── VOLUME ────────────────────────────────────────────────────────
        elif action == "volume":
            if not volume_param:
                current_vol = int(current_music_state["volume"] * 100)
                return jsonify({"action": "volume", "volume": current_vol, "response": f"Volume is at {current_vol}%."})

            try:
                new_vol = max(0, min(100, int(volume_param)))
                current_music_state["volume"] = new_vol / 100
                if new_vol >= 80:
                    comment = "Cranking it up! Let's make some noise!"
                elif new_vol >= 50:
                    comment = "Nice and loud. I like it."
                elif new_vol >= 20:
                    comment = "Background vibes. Got it."
                else:
                    comment = "Barely a whisper. You sure you want music?"
                return jsonify({"action": "volume", "volume": new_vol, "response": f"Volume set to {new_vol}%. {comment}"})
            except ValueError:
                return jsonify({"action": "error", "response": f"'{volume_param}' isn't a valid volume. Give me a number 0-100."})

        # ── STATUS ────────────────────────────────────────────────────────
        elif action == "status":
            track = current_music_state.get("current_track")
            playing = current_music_state.get("playing", False)
            vol = int(current_music_state["volume"] * 100)
            started_at = current_music_state.get("track_started_at")

            # Spotify mode — no local file, no timeline
            if track and track.get("source") == "spotify":
                title = track.get("title", "Unknown")
                artist = track.get("artist", "")
                artist_str = f" by {artist}" if artist else ""
                return jsonify({
                    "action": "status",
                    "playing": playing,
                    "track": track,
                    "source": "spotify",
                    "volume": vol,
                    "response": f"{'Streaming' if playing else 'Paused'}:'{title}'{artist_str} on Spotify.",
                })

            if track and playing:
                duration = track.get("duration_seconds", 120)
                elapsed = time.time() - started_at if started_at else 0
                remaining = max(0, duration - elapsed)
                title = track.get("title", track["name"])
                return jsonify({
                    "action": "status",
                    "playing": True,
                    "track": track,
                    "volume": vol,
                    "duration_seconds": duration,
                    "elapsed_seconds": int(elapsed),
                    "remaining_seconds": int(remaining),
                    "response": f"Now playing: '{title}' at {vol}% volume. About {int(remaining)}s remaining.",
                })
            elif track:
                title = track.get("title", track["name"])
                return jsonify({
                    "action": "status",
                    "playing": False,
                    "track": track,
                    "volume": vol,
                    "response": f"'{title}' is paused. Volume at {vol}%.",
                })
            else:
                return jsonify({
                    "action": "status",
                    "playing": False,
                    "track": None,
                    "volume": vol,
                    "response": "Nothing playing right now. Say 'play music' to get the party started!",
                })

        # ── SHUFFLE ───────────────────────────────────────────────────────
        elif action == "shuffle":
            current_music_state["shuffle"] = not current_music_state["shuffle"]
            state = "on" if current_music_state["shuffle"] else "off"
            return jsonify({
                "action": "shuffle",
                "shuffle": current_music_state["shuffle"],
                "response": f"Shuffle is {state}. {'Random chaos enabled!' if current_music_state['shuffle'] else 'Back to order.'}",
            })

        # ── SYNC ──────────────────────────────────────────────────────────
        elif action == "sync":
            reserved = get_reserved_track()
            if reserved:
                title = reserved.get("title", reserved["name"])
                duration = reserved.get("duration_seconds", 120)
                print(f"🎵 SYNC returning reserved track: {title}")
                return jsonify({
                    "action": "play",
                    "track": reserved,
                    "url": _track_url(reserved),
                    "duration_seconds": duration,
                    "reservation_id": current_music_state.get("reservation_id"),
                    "synced": True,
                    "response": f"Synced to '{title}'",
                })

            track = current_music_state.get("current_track")
            if track and current_music_state.get("playing"):
                title = track.get("title", track["name"])
                duration = track.get("duration_seconds", 120)
                print(f"🎵 SYNC returning current track: {title}")
                return jsonify({
                    "action": "play",
                    "track": track,
                    "url": _track_url(track),
                    "duration_seconds": duration,
                    "synced": True,
                    "response": f"Synced to '{title}'",
                })

            print("🎵 SYNC: No track to sync")
            return jsonify({"action": "none", "synced": True, "response": "No track to sync to"})

        # ── CONFIRM ───────────────────────────────────────────────────────
        elif action == "confirm":
            res_id = request.args.get("reservation_id", "")
            current_res_id = current_music_state.get("reservation_id", "")
            if res_id and res_id == current_res_id:
                track = current_music_state.get("reserved_track")
                title = track.get("title", track["name"]) if track else "Unknown"
                clear_reservation()
                print(f"🎵 Playback confirmed for: {title}")
                return jsonify({"action": "confirmed", "response": f"Playback confirmed: {title}"})
            else:
                return jsonify({"action": "error", "response": "Invalid or expired reservation"})

        else:
            return jsonify({
                "action": "error",
                "response": f"Unknown action '{action}'. Try: list, play, pause, stop, skip, volume, status, sync",
            })

    except Exception as e:
        print(f"Music error: {e}")
        return jsonify({"action": "error", "response": "Music playback error",
                        "error": "the music server had an error"})


@music_bp.route("/api/music/transition", methods=["POST", "GET"])
def handle_dj_transition():
    """
    DJ transition endpoint.
    POST: Frontend signals song is ending; pre-queue next track.
    GET : Agent polls for pending transition.
    """
    if request.method == "POST":
        data = request.get_json() or {}
        remaining = data.get("remaining_seconds", 10)

        # All songs, an own playlist or Other that was asked for carries on; else the library.
        source_list = current_music_state.get("current_playlist") or "library"
        if not (source_list in ("all", "other") or source_list.startswith("pl_")):
            source_list = "library"
        music_files = get_music_files(source_list)
        current_name = (current_music_state.get("current_track") or {}).get("name")
        selected = shuffle_pick(source_list, music_files, exclude_name=current_name, consume=False)

        if selected:
            current_music_state["next_track"] = selected
            current_music_state["dj_transition_pending"] = True

            title = selected.get("title", selected["name"])
            description = selected.get("description", "")
            fun_facts = selected.get("fun_facts", [])

            return jsonify({
                "status": "transition_queued",
                "next_track": selected,
                "remaining_seconds": remaining,
                "response": f"Coming up next: '{title}'! {random.choice(fun_facts) if fun_facts else description}",
            })
        else:
            return jsonify({"status": "no_tracks", "response": "No more tracks to play!"})

    else:  # GET
        if current_music_state.get("dj_transition_pending") and current_music_state.get("next_track"):
            track = current_music_state["next_track"]
            current_music_state["dj_transition_pending"] = False

            title = track.get("title", track["name"])
            duration = track.get("duration_seconds", 120)

            return jsonify({
                "transition_pending": True,
                "next_track": track,
                "dj_hints": _build_dj_hints(track),
                "response": f"Hey! Song's ending soon. Coming up next: '{title}'!",
            })
        else:
            return jsonify({"transition_pending": False, "response": "No transition pending."})


@music_bp.route("/api/music/upload", methods=["POST"])
def upload_music():
    """Upload a music file to the library playlist."""
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]
    if not file.filename:
        return jsonify({"error": "No filename"}), 400

    allowed_extensions = {".mp3", ".wav", ".ogg", ".m4a", ".webm"}
    ext = Path(file.filename).suffix.lower()
    if ext not in allowed_extensions:
        return jsonify({"error": f"Invalid format. Allowed: {', '.join(allowed_extensions)}"}), 400

    safe_name = "".join(c for c in Path(file.filename).stem if c.isalnum() or c in " _-")
    safe_name = (safe_name[:50] or "song") + ext

    try:
        # never over a song that is there (or a deleted one): the next free name is used
        safe_name = song_manager().add_file(MUSIC_DIR, safe_name, file.save, copy_ok=True)
    except (OSError, UnsafePath):
        return jsonify({"error": "Cannot save that file name"}), 400

    quick_cues.on_song_saved(MUSIC_DIR / safe_name)  # background; never raises
    return jsonify({
        "status": "success",
        "filename": safe_name,
        "response": f"Track '{safe_name}' uploaded! Ready to spin.",
    })


# ---------------------------------------------------------------------------
# Playlist CRUD endpoints (P2-T4 requirement)
# ---------------------------------------------------------------------------

@music_bp.route("/api/music/playlists", methods=["GET"])
def list_playlists():
    """List all available playlists with track counts and total sizes."""
    playlists = []
    for name, music_dir in (("library", MUSIC_DIR), ("generated", GENERATED_MUSIC_DIR)):
        music_extensions = {".mp3", ".wav", ".ogg", ".m4a", ".webm"}
        hidden = {n for folder, n in song_manager().hidden() if folder == name}
        tracks = [f for f in music_dir.iterdir() if f.is_file() and f.suffix.lower() in music_extensions
                  and f.name not in hidden]
        playlists.append({
            "name": name,
            "track_count": len(tracks),
            "total_size_bytes": sum(f.stat().st_size for f in tracks),
            "active": current_music_state.get("current_playlist") == name,
        })
    # Spotify is a virtual playlist — no local files
    playlists.append({
        "name": "spotify",
        "track_count": None,
        "total_size_bytes": None,
        "active": current_music_state.get("current_playlist") == "spotify",
        "source": "spotify",
        "description": "Stream any song, album, or playlist from Spotify",
    })
    for playlist_id, title, items in song_manager().user_playlists():
        folders = {"library": MUSIC_DIR, "generated": GENERATED_MUSIC_DIR}
        playlists.append({
            "name": playlist_id,
            "id": playlist_id,
            "title": title,
            "kind": "user",
            "track_count": len(items),
            "total_size_bytes": sum(Anchored(folders[s], n).lstat().st_size for s, n in items),
            "active": current_music_state.get("current_playlist") == playlist_id,
        })
    return jsonify({"playlists": playlists})


@music_bp.route("/api/music/track/<playlist>/<filename>", methods=["DELETE"])
def delete_track(playlist, filename):
    """Delete a track from a playlist. The file and its details are kept (Restore)."""
    if playlist not in ("library", "generated"):
        return jsonify({"error": f"Unknown playlist '{playlist}'"}), 400

    cleaned = "".join(c for c in filename if c.isalnum() or c in "._- ")
    try:
        # the name as asked if it is on disk, else the cleaned name this route always used
        for name in dict.fromkeys((filename, cleaned)):
            archived, gone = song_manager().trash(playlist, name)
            if archived:
                stop_deleted(gone)
                return jsonify({"status": "deleted", "filename": name, "playlist": playlist})
    except ManagerError as e:
        return jsonify({"error": e.message}), e.status
    except OSError as e:
        print(f"Error archiving track {cleaned}: {e}")
        return jsonify({"error": "Could not delete that track"}), 500
    return jsonify({"error": "Track not found"}), 404


# ---------------------------------------------------------------------------
# Song manager (the player's "manage songs" screen)
# ---------------------------------------------------------------------------

def _managed(work):
    try:
        return work()
    except ManagerError as e:
        return jsonify({"error": e.message}), e.status
    except (OSError, UnsafePath) as e:
        print(f"Song manager error: {e}")
        return jsonify({"error": "That did not work. Nothing else was changed."}), 409


def _sheets_for_returned(change):
    """Run one song change; a song it brought back (out of Other or Deleted) may need a cue sheet."""
    def listed():
        try:
            return set(song_manager().all_items())     # neither deleted nor in Other
        except Exception as exc:  # noqa: BLE001 -- never in the way of the change itself
            logger.warning("cannot list songs for the cue sheets: %s", exc)
            return None

    before = listed()
    result = change()
    after = listed() if before is not None else None
    for source, name in sorted((after or set()) - (before or set())):
        quick_cues.on_song_back((GENERATED_MUSIC_DIR if source == "generated" else MUSIC_DIR) / name)
    return result


def _changed(result, deleted=False):
    gone = result.pop("gone", [])
    if deleted:
        stop_deleted(gone)
    else:
        forget_songs(gone)
    return jsonify(result)


def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@music_bp.route("/api/music/manage", methods=["GET", "POST"])
def manage_songs():
    if request.method == "GET":
        return _managed(lambda: jsonify(song_manager().view()))
    data = _body()
    action = data.get("action")
    return _managed(lambda: _changed(_sheets_for_returned(lambda: song_manager().change(
        action, data.get("songs"), to=data.get("to"), source_list=data.get("from"),
        title=data.get("title"))), deleted=action == "delete"))


@music_bp.route("/api/music/manage/undo", methods=["POST"])
def undo_manage():
    undo = _body().get("undo")
    return _managed(lambda: _changed(_sheets_for_returned(lambda: song_manager().undo(undo)),
                                     deleted=isinstance(undo, dict) and "delete" in undo))


@music_bp.route("/api/music/playlists", methods=["POST"])
def create_user_playlist():
    return _managed(lambda: jsonify({"playlist": song_manager().create_playlist(_body().get("name"))}))


@music_bp.route("/api/music/playlists/<playlist_id>", methods=["PATCH", "DELETE"])
def change_user_playlist(playlist_id):
    if request.method == "DELETE":
        return _managed(lambda: _changed(song_manager().delete_playlist(playlist_id)))
    return _managed(lambda: jsonify(
        {"playlist": song_manager().rename_playlist(playlist_id, _body().get("name"))}))


@music_bp.route("/api/music/playlists/<playlist_id>/order", methods=["POST"])
def order_user_playlist(playlist_id):
    return _managed(lambda: _changed(song_manager().reorder(playlist_id, _body().get("songs"))))


@music_bp.route("/api/music/playlist/<playlist>/order", methods=["GET", "POST"])
def playlist_order(playlist):
    """
    GET : Return the saved track order for the playlist (list of filenames).
    POST: Save a new track order.  Body: {"order": ["file1.mp3", "file2.mp3", ...]}
    """
    if playlist not in ("library", "generated"):
        return jsonify({"error": f"Unknown playlist '{playlist}'"}), 400

    if request.method == "GET":
        return jsonify({"playlist": playlist, "order": load_playlist_order(playlist)})

    data = request.get_json()
    if not data or not isinstance(data.get("order"), list):
        return jsonify({"error": "Body must be JSON with 'order' array of filenames"}), 400

    order = [str(f) for f in data["order"]]
    save_playlist_order(playlist, order)
    return jsonify({"status": "saved", "playlist": playlist, "order": order})


@music_bp.route("/api/music/track/<playlist>/<filename>/metadata", methods=["PUT"])
def update_track_metadata(playlist, filename):
    """Update metadata for a track (title, artist, description, etc.)."""
    if playlist == "generated":
        music_dir, meta_name = GENERATED_MUSIC_DIR, "generated_metadata.json"
    elif playlist == "library":
        music_dir, meta_name = MUSIC_DIR, "music_metadata.json"
    else:
        return jsonify({"error": f"Unknown playlist '{playlist}'"}), 400

    safe_filename = "".join(c for c in filename if c.isalnum() or c in "._- ")
    if not (music_dir / safe_filename).exists():
        return jsonify({"error": "Track not found"}), 404

    data = request.get_json()
    if not data:
        return jsonify({"error": "No JSON body provided"}), 400

    allowed_fields = {"title", "artist", "description", "duration_seconds", "phone_number",
                      "ad_copy", "fun_facts", "genre", "energy", "dj_intro_hints"}
    entry = {}

    def mutate(metadata):
        entry.update(metadata.get(safe_filename, {}))
        entry.update({field: data[field] for field in allowed_fields if field in data})
        metadata[safe_filename] = dict(entry)

    try:
        song_manager().update_metadata(music_dir, meta_name, mutate)
    except ManagerError as e:
        return jsonify({"error": e.message}), e.status

    return jsonify({"status": "updated", "filename": safe_filename, "playlist": playlist, "metadata": entry})


# ---------------------------------------------------------------------------
# External track resolvers (SoundCloud oEmbed, Bandcamp OG-meta)
# ---------------------------------------------------------------------------

_BC_URL_RE = re.compile(
    r"^https?://([a-z0-9-]+)\.bandcamp\.com/(album|track)/([a-z0-9-]+)/?(?:\?.*)?$",
    re.IGNORECASE,
)
_META_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\']([^"\']+)["\'][^>]*content=["\']([^"\']*)["\']',
    re.IGNORECASE,
)
_BC_PROPS_RE = re.compile(
    r'<meta\s+name=["\']bc-page-properties["\']\s+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_BC_KIND_MAP = {"a": "album", "t": "track", "album": "album", "track": "track"}


def _fetch_bc_page(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (OpenVoiceUI music-resolver/1.0)",
    })
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.read(1_500_000).decode("utf-8", errors="replace")
    except (urllib.error.HTTPError, urllib.error.URLError):
        return None


def _parse_meta(page):
    out = {}
    for k, v in _META_RE.findall(page):
        out.setdefault(k.lower(), _html.unescape(v))
    return out


def _parse_bc_props(page):
    m = _BC_PROPS_RE.search(page)
    if not m:
        return None
    try:
        return json.loads(_html.unescape(m.group(1)))
    except json.JSONDecodeError:
        return None


def _bc_embed(item_id, kind):
    kind_key = _BC_KIND_MAP.get(kind, "track")
    embed_url = (
        f"https://bandcamp.com/EmbeddedPlayer/{kind_key}={item_id}/"
        "size=large/bgcol=ffffff/linkcol=0687f5/tracklist=false/"
        "artwork=small/transparent=true/"
    )
    iframe = (
        f'<iframe style="border:0;width:100%;height:120px;" '
        f'src="{embed_url}" seamless></iframe>'
    )
    return embed_url, iframe


@music_bp.route("/api/music/bandcamp/resolve", methods=["GET"])
def bandcamp_resolve():
    """Resolve metadata for a known Bandcamp album/track URL."""
    url = request.args.get("url", "").strip()
    m = _BC_URL_RE.match(url)
    if not m:
        return jsonify({"ok": False, "error": "not a bandcamp track/album url"}), 400

    kind = m.group(2).lower()
    page = _fetch_bc_page(url)
    if not page:
        return jsonify({"ok": False, "error": "page fetch failed"}), 502

    meta = _parse_meta(page)
    props = _parse_bc_props(page) or {}
    item_id = props.get("item_id")
    item_type = _BC_KIND_MAP.get(props.get("item_type") or kind, kind)

    result = {
        "ok": True,
        "url": url,
        "kind": item_type,
        "title": meta.get("og:title"),
        "artist": meta.get("og:site_name") or meta.get("twitter:app:name:iphone"),
        "artwork": meta.get("og:image"),
        "description": meta.get("og:description"),
        "provider": "Bandcamp",
    }
    if item_id:
        embed_url, iframe = _bc_embed(int(item_id), item_type)
        result["embed_url"] = embed_url
        result["embed_html"] = iframe
    return jsonify(result)


@music_bp.route("/api/music/soundcloud/resolve", methods=["GET"])
def soundcloud_resolve():
    """Resolve metadata for a SoundCloud track URL via public oEmbed endpoint."""
    url = request.args.get("url", "").strip()
    if not url.startswith(("http://soundcloud.com", "https://soundcloud.com",
                           "http://www.soundcloud.com", "https://www.soundcloud.com")):
        return jsonify({"ok": False, "error": "not a soundcloud url"}), 400

    params = urllib.parse.urlencode({"format": "json", "url": url})
    try:
        req = urllib.request.Request(
            f"https://soundcloud.com/oembed?{params}",
            headers={"User-Agent": "Mozilla/5.0 (OpenVoiceUI music-resolver/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return jsonify({"ok": False, "error": f"oembed returned {e.code}"}), 502
    except (urllib.error.URLError, json.JSONDecodeError) as e:
        return jsonify({"ok": False, "error": f"oembed failed: {e}"}), 502

    return jsonify({
        "ok": True,
        "url": url,
        "title": data.get("title"),
        "artist": data.get("author_name"),
        "author_url": data.get("author_url"),
        "artwork": data.get("thumbnail_url"),
        "embed_html": data.get("html"),
        "provider": "SoundCloud",
    })

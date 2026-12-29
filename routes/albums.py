"""
routes/albums.py — Job Photo Albums API

Provides CompanyCam-style photo album management:
  GET  /api/albums              — list all albums
  POST /api/albums              — create new album
  GET  /api/albums/<id>         — album detail + photos
  PUT  /api/albums/<id>         — update album name/description
  POST /api/albums/<id>/photos  — upload photo to album (multipart + GPS)
  GET  /api/albums/<id>/photos/<photo_id> — get single photo metadata
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file

from services.paths import UPLOADS_DIR
from services.public_address import public_base_url
from services.safe_open import Anchored, UnsafePath

logger = logging.getLogger(__name__)

albums_bp = Blueprint('albums', __name__)

ALBUMS_DIR = UPLOADS_DIR / 'albums'
ALBUMS_INDEX = ALBUMS_DIR / 'index.json'

ALLOWED_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.heic', '.heif', '.webp', '.gif'}


# uploads/ (and so uploads/albums/) is read-write in the tenant agent's container:
# every album file is reached by a no-follow walk from the uploads MOUNT POINT
# (ALBUMS_DIR.parent), so an `albums -> /app/runtime` or `<id> -> /anywhere`
# symlink is refused, never followed (review 2 of PR #597, H-B / H-C).
def _album(rel: str = '') -> Anchored:
    return Anchored(ALBUMS_DIR.parent, f'{ALBUMS_DIR.name}/{rel}' if rel else ALBUMS_DIR.name)


def _ensure_albums_dir():
    _album().mkdir(parents=True, exist_ok=True)


def _load_index() -> list:
    try:
        _ensure_albums_dir()
        return json.loads(_album('index.json').read_text(max_bytes=16 * 1024 * 1024))
    except Exception:
        return []


def _save_index(index: list) -> None:
    _ensure_albums_dir()
    idx = _album('index.json')
    idx.atomic_write_text(json.dumps(index, indent=2, ensure_ascii=False), mode=0o666)


def _load_album(album_id: str) -> dict | None:
    try:
        return json.loads(_album(f'{album_id}/album.json').read_text(max_bytes=16 * 1024 * 1024))
    except Exception:
        return None


def _save_album(album_id: str, data: dict) -> None:
    _album(album_id).mkdir(parents=True, exist_ok=True)
    _album(f'{album_id}/album.json').atomic_write_text(
        json.dumps(data, indent=2, ensure_ascii=False), mode=0o666)


def _update_index_entry(album_id: str, data: dict) -> None:
    """Sync album summary fields into the flat index."""
    index = _load_index()
    entry = {
        'id': album_id,
        'name': data.get('name', ''),
        'description': data.get('description', ''),
        'created_at': data.get('created_at', ''),
        'updated_at': data.get('updated_at', ''),
        'photo_count': len(data.get('photos', [])),
        'cover_url': data['photos'][0]['url'] if data.get('photos') else None,
    }
    for i, item in enumerate(index):
        if item.get('id') == album_id:
            index[i] = entry
            _save_index(index)
            return
    index.append(entry)
    _save_index(index)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@albums_bp.route('/api/albums', methods=['GET'])
def list_albums():
    """Return all albums, newest first."""
    index = _load_index()
    index_sorted = sorted(index, key=lambda x: x.get('created_at', ''), reverse=True)
    return jsonify({'albums': index_sorted})


@albums_bp.route('/api/albums', methods=['POST'])
def create_album():
    """Create a new album. Body: {name, description?}"""
    body = request.get_json(silent=True) or {}
    name = (body.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'name is required'}), 400

    album_id = uuid.uuid4().hex[:12]
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    data = {
        'id': album_id,
        'name': name,
        'description': body.get('description', '').strip(),
        'created_at': now,
        'updated_at': now,
        'photos': [],
    }
    _save_album(album_id, data)
    _update_index_entry(album_id, data)
    logger.info('album created: %s "%s"', album_id, name)
    return jsonify(data), 201


@albums_bp.route('/api/albums/<album_id>', methods=['GET'])
def get_album(album_id: str):
    """Return album detail including all photos."""
    data = _load_album(album_id)
    if not data:
        return jsonify({'error': 'album not found'}), 404
    return jsonify(data)


@albums_bp.route('/api/albums/<album_id>', methods=['PUT'])
def update_album(album_id: str):
    """Update album name/description."""
    data = _load_album(album_id)
    if not data:
        return jsonify({'error': 'album not found'}), 404
    body = request.get_json(silent=True) or {}
    if 'name' in body:
        data['name'] = (body['name'] or '').strip() or data['name']
    if 'description' in body:
        data['description'] = body.get('description', '').strip()
    data['updated_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    _save_album(album_id, data)
    _update_index_entry(album_id, data)
    return jsonify(data)


@albums_bp.route('/api/albums/<album_id>/photos', methods=['POST'])
def upload_photo(album_id: str):
    """Upload a photo to an album.

    Multipart form fields:
      file     — image file (required)
      lat      — GPS latitude (optional)
      lng      — GPS longitude (optional)
      note     — caption/note (optional)
    """
    import mimetypes
    import re as _re

    data = _load_album(album_id)
    if not data:
        return jsonify({'error': 'album not found'}), 404

    if 'file' not in request.files:
        return jsonify({'error': 'no file provided'}), 400

    f = request.files['file']
    if not f.filename:
        return jsonify({'error': 'empty filename'}), 400

    ext = Path(f.filename).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        return jsonify({'error': f'unsupported file type: {ext}'}), 415

    # Size check
    f.stream.seek(0, 2)
    file_size = f.stream.tell()
    f.stream.seek(0)
    if file_size > 100 * 1024 * 1024:
        return jsonify({'error': 'file too large (100 MB max)'}), 413

    photo_id = uuid.uuid4().hex[:12]
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    safe_name = f'photo-{photo_id}{ext}'
    try:
        _album(album_id).mkdir(parents=True, exist_ok=True)
        dest = _album(f'{album_id}/{safe_name}')
        with dest.open('wb', perm=0o666) as out:
            f.save(out)
        dest.chmod(0o666)
    except (OSError, UnsafePath):
        return jsonify({'error': 'album not writable'}), 400

    # HEIC → JPG conversion
    if ext in ('.heic', '.heif'):
        jpg_name = f'photo-{photo_id}.jpg'
        jpg_dest = _album(f'{album_id}/{jpg_name}')
        try:
            import pillow_heif
            from PIL import Image as _Image
            pillow_heif.register_heif_opener()
            with dest.open('rb') as _src, _Image.open(_src) as _img, jpg_dest.open('wb', perm=0o666) as _out:
                _img.convert('RGB').save(_out, 'JPEG', quality=90)
            dest = jpg_dest
            safe_name = jpg_name
            ext = '.jpg'
        except Exception as exc:
            logger.warning('HEIC→JPG failed for album photo: %s', exc)

    lat = request.form.get('lat', '').strip()
    lng = request.form.get('lng', '').strip()
    note = request.form.get('note', '').strip()

    photo_url = f'/uploads/albums/{album_id}/{safe_name}'
    photo_entry = {
        'id': photo_id,
        'filename': safe_name,
        'url': photo_url,
        'url_full': f'{public_base_url()}/uploads/albums/{album_id}/{safe_name}',
        'lat': lat or None,
        'lng': lng or None,
        'note': note,
        'size': file_size,
        'taken_at': now,
    }

    data['photos'].append(photo_entry)
    data['updated_at'] = now
    _save_album(album_id, data)
    _update_index_entry(album_id, data)

    logger.info('photo added to album %s: %s (gps=%s,%s)', album_id, safe_name, lat or '-', lng or '-')
    return jsonify({'photo': photo_entry, 'album_id': album_id}), 201


@albums_bp.route('/api/albums/<album_id>/photos/<photo_id>', methods=['GET'])
def get_photo(album_id: str, photo_id: str):
    """Get single photo metadata."""
    data = _load_album(album_id)
    if not data:
        return jsonify({'error': 'album not found'}), 404
    for p in data.get('photos', []):
        if p.get('id') == photo_id:
            return jsonify(p)
    return jsonify({'error': 'photo not found'}), 404


# Serve album photos directly (albums are subdirs of uploads)
@albums_bp.route('/uploads/albums/<album_id>/<filename>')
def serve_album_photo(album_id: str, filename: str):
    """Serve photo files from album directories.

    This rule is more specific than /uploads/<path:filename>, so it wins the route match and
    serve_upload never sees album requests. It therefore runs the uploads gate itself
    (uploads auth phase 3), BEFORE answering whether the file exists, with the path as requested so a
    signed link minted for '/uploads/albums/<id>/<file>' verifies here exactly as elsewhere.
    """
    from routes.static_files import _upload_access_denied, _upload_is_private, _upload_rel
    safe_id = ''.join(c for c in album_id if c.isalnum())
    safe_file = Path(filename).name
    dest = ALBUMS_DIR / safe_id / safe_file
    if safe_id != album_id or safe_file != filename:
        return 'Not found', 404   # the gate judges the name as asked; serve only that file
    exists = dest.exists() and dest.is_file()
    # Always-private areas and document extensions are judged on the RESOLVED path too: a symlink
    # in an album that points into uploads/field-dock/ or a .pdf must not serve publicly.
    resolved_rel = _upload_rel(dest)
    private = _upload_is_private(resolved_rel)
    denied = _upload_access_denied(f'albums/{album_id}/{filename}', exists, private=private,
                                   resolved_rel=resolved_rel)
    if denied is not None:
        return denied
    if not exists:
        return 'Not found', 404
    # One no-follow open (uploads/albums is agent-writable): a symlinked album
    # dir or photo is refused, never followed, and cannot be swapped in later.
    resp = _album(f'{safe_id}/{safe_file}').send() if safe_id and safe_file else None
    if resp is None:
        return 'Not found', 404
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp

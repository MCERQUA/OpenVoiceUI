"""
routes/teleprompter.py — Teleprompter tool backend (UI-only canvas page + common backend).

  POST /api/teleprompter         {topic, niche} -> {script, blogTitle, blogDraft, captions[]}
  POST /api/teleprompter/drafts  {script, blogTitle, blogDraft, captions} -> {ok: true, id}
  GET  /api/teleprompter/drafts  -> {drafts: [{id, createdAt, script, blogTitle, blogDraft, captions}]}

Auth: not on any public list in app.py, so require_auth (Clerk session or agent key) gates all three.
Generation uses the tenant's existing server-side LLM path (services.zai_direct.zai_messages_post, the
same call routes/chat.py makes); no new key. With no LLM key configured it answers 501 "not configured".
Drafts live in uploads/teleprompter/drafts.json on the tenant volume, written atomically.
"""

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

from services.paths import UPLOADS_DIR
from services.safe_open import Anchored

logger = logging.getLogger(__name__)

teleprompter_bp = Blueprint('teleprompter', __name__)

TP_DIR = UPLOADS_DIR / 'teleprompter'

MAX_TOPIC = 500
MAX_NICHE = 200
MAX_SCRIPT = 20000
MAX_TITLE = 300
MAX_BLOG = 40000
MAX_CAPTIONS = 30
MAX_CAPTION = 1000
MAX_DRAFTS = 500
MAX_BODY_BYTES = 256 * 1024
MAX_FILE_BYTES = 16 * 1024 * 1024

_lock = threading.Lock()

_SYSTEM = (
    "You write short-form video teleprompter scripts for small businesses. Return ONLY a JSON object "
    'with keys: "script" (spoken script, plain text, 30-90 seconds), "blogTitle" (string), '
    '"blogDraft" (a 300-600 word blog post draft, plain text), "captions" (array of 3-5 short social '
    "captions). Do not invent personal stories, statistics or quotes."
)


def _drafts_file() -> Anchored:
    return Anchored(TP_DIR.parent, f'{TP_DIR.name}/drafts.json')


def _load_drafts() -> list:
    try:
        data = json.loads(_drafts_file().read_text(max_bytes=MAX_FILE_BYTES))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_drafts(drafts: list) -> None:
    Anchored(TP_DIR.parent, TP_DIR.name).mkdir(parents=True, exist_ok=True)
    _drafts_file().atomic_write_text(json.dumps(drafts, indent=2, ensure_ascii=False), mode=0o666)


def _too_big():
    cl = request.content_length
    return cl is not None and cl > MAX_BODY_BYTES


def _str(data: dict, key: str, limit: int):
    """Return (value, error). Non-strings and over-limit strings are errors."""
    v = data.get(key, '')
    if v is None:
        v = ''
    if not isinstance(v, str):
        return None, f'{key} must be a string'
    if len(v) > limit:
        return None, f'{key} too long (max {limit})'
    return v.strip(), None


def _extract_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r'\{.*\}', text, re.S)
    return json.loads(m.group(0) if m else text)


@teleprompter_bp.route('/api/teleprompter', methods=['POST'])
def generate():
    if _too_big():
        return jsonify({'error': 'request too large'}), 413
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'JSON object body required'}), 400
    topic, err = _str(data, 'topic', MAX_TOPIC)
    if err:
        return jsonify({'error': err}), 400
    niche, err = _str(data, 'niche', MAX_NICHE)
    if err:
        return jsonify({'error': err}), 400
    if not topic:
        return jsonify({'error': 'topic is required'}), 400

    if not os.environ.get('ZAI_API_KEY') and not os.environ.get('ZAI_FALLBACK_API_KEY'):
        return jsonify({'error': 'not configured', 'detail': 'script generation is not configured'}), 501

    try:
        from services.zai_direct import zai_messages_post
        r = zai_messages_post(
            {
                'model': 'glm-5-turbo',
                'system': _SYSTEM,
                'messages': [{'role': 'user', 'content': f'Niche: {niche or "general"}\nTopic: {topic}'}],
                'max_tokens': 2500,
            },
            timeout=60,
        )
        r.raise_for_status()
        blocks = r.json().get('content') or []
        text = ''.join(b.get('text', '') for b in blocks if isinstance(b, dict) and b.get('type') == 'text')
        out = _extract_json(text)
        caps = out.get('captions') or []
        if not isinstance(caps, list):
            caps = [str(caps)]
        result = {
            'script': str(out.get('script', ''))[:MAX_SCRIPT],
            'blogTitle': str(out.get('blogTitle', ''))[:MAX_TITLE],
            'blogDraft': str(out.get('blogDraft', ''))[:MAX_BLOG],
            'captions': [str(c)[:MAX_CAPTION] for c in caps[:MAX_CAPTIONS]],
        }
        if not result['script']:
            raise ValueError('empty script')
        return jsonify(result)
    except Exception:
        logger.exception('teleprompter generation failed')
        return jsonify({'error': 'script generation failed'}), 502


@teleprompter_bp.route('/api/teleprompter/drafts', methods=['POST'])
def save_draft():
    if _too_big():
        return jsonify({'error': 'request too large'}), 413
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'JSON object body required'}), 400
    script, err = _str(data, 'script', MAX_SCRIPT)
    if err:
        return jsonify({'error': err}), 400
    title, err = _str(data, 'blogTitle', MAX_TITLE)
    if err:
        return jsonify({'error': err}), 400
    blog, err = _str(data, 'blogDraft', MAX_BLOG)
    if err:
        return jsonify({'error': err}), 400
    caps = data.get('captions') or []
    if not isinstance(caps, list) or len(caps) > MAX_CAPTIONS:
        return jsonify({'error': f'captions must be a list (max {MAX_CAPTIONS})'}), 400
    if any(not isinstance(c, str) or len(c) > MAX_CAPTION for c in caps):
        return jsonify({'error': f'each caption must be a string (max {MAX_CAPTION})'}), 400
    if not (script or title or blog or caps):
        return jsonify({'error': 'empty draft'}), 400

    draft = {
        'id': uuid.uuid4().hex[:16],
        'createdAt': datetime.now(timezone.utc).isoformat(),
        'script': script, 'blogTitle': title, 'blogDraft': blog, 'captions': caps,
    }
    with _lock:
        drafts = _load_drafts()
        drafts.append(draft)
        drafts = drafts[-MAX_DRAFTS:]
        try:
            _save_drafts(drafts)
        except Exception:
            logger.exception('teleprompter draft save failed')
            return jsonify({'error': 'could not save draft'}), 500
    return jsonify({'ok': True, 'id': draft['id']})


@teleprompter_bp.route('/api/teleprompter/drafts', methods=['GET'])
def list_drafts():
    with _lock:
        drafts = _load_drafts()
    return jsonify({'drafts': list(reversed(drafts))})

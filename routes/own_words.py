"""POST /api/own-words: one sentence in the assistant's own manner for a fact the page knows.

The sign-in gate protects /api/. The page can only name one of three facts and a short title, so the route cannot be
used as a general model. Agents have their own voice: a request with an agent key is refused. The answer is
{"text": <sentence or null>}; null means nothing is spoken.
"""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from services import own_words

PAGE_FACTS = ('song_ready', 'song_refused', 'track_ready')

own_words_bp = Blueprint('own_words', __name__)


def _refuse(why: str, status: int = 400):
    return jsonify({'error': why, 'text': None}), status


@own_words_bp.route('/api/own-words', methods=['POST'])
def own_words_view():
    if 'X-Agent-Key' in request.headers:
        return _refuse('not for agents', 403)
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict):
        return _refuse('body must be a JSON object')
    if set(data) - {'fact', 'title'}:
        return _refuse('unknown field')
    if data.get('fact') not in PAGE_FACTS:
        return _refuse('unknown fact')
    title = data.get('title')
    if title is not None and (not isinstance(title, str) or len(title) > own_words.TITLE_MAX):
        return _refuse('title must be text of at most 120 characters')
    return jsonify({'text': own_words.sentence(data['fact'], title=title)})

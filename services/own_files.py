"""The program files this image ships: the browser keeps them and asks each time whether they changed.

Only for files that are the same for every person and every business (the app's and the Hub's scripts,
styles, drawings and fonts). Pages, uploads and API answers never come through here.

The tag is made from the content of the file, so a changed file is always sent again, whatever its name,
size and date say. `private`: no store between the server and the browser keeps a copy. `no-cache`: the
browser asks before every use, so the sign-in check of the route runs before any "not changed".

Compressed copies are made once per content and held in memory, never more than CACHE_LIMIT bytes.
Importing this module needs the standard library only.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import threading
from collections import OrderedDict

CACHE_CONTROL = 'private, no-cache'
CACHE_LIMIT = 4 * 1024 * 1024
TEXT_SUFFIXES = frozenset({'.js', '.mjs', '.css', '.json', '.svg'})

_lock = threading.Lock()
_copies: OrderedDict = OrderedDict()      # content tag -> compressed bytes, oldest use first
_held = 0


def content_tag(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:32]


def compressed(data: bytes, tag: str) -> bytes:
    """The gzip copy of this content, made once and kept while there is room."""
    global _held
    with _lock:
        hit = _copies.get(tag)
        if hit is not None:
            _copies.move_to_end(tag)
            return hit
    out = gzip.compress(data, 9, mtime=0)
    if len(out) <= CACHE_LIMIT:
        with _lock:
            if tag not in _copies:
                _copies[tag] = out
                _held += len(out)
            while _held > CACHE_LIMIT:
                _, old = _copies.popitem(last=False)
                _held -= len(old)
    return out


def held_bytes() -> int:
    return _held


def answer(data: bytes, mimetype: str, suffix: str):
    """The answer for one of our own text or font files: 200 (gzip when the browser takes it) or 304.

    A Range header is not honoured here: the whole file is sent, which HTTP allows."""
    from flask import Response, request

    tag = content_tag(data)
    body, encoding = data, None
    if suffix in TEXT_SUFFIXES and request.accept_encodings['gzip'] > 0:
        small = compressed(data, tag)
        if len(small) < len(data):
            body, encoding, tag = small, 'gzip', tag + '-gz'     # a strong tag names one exact set of bytes
    if request.if_none_match.contains_weak(tag):
        resp = Response(status=304)
    else:
        resp = Response(body, mimetype=mimetype)
        if encoding:
            resp.headers['Content-Encoding'] = encoding
    resp.set_etag(tag)
    resp.headers['Cache-Control'] = CACHE_CONTROL
    if suffix in TEXT_SUFFIXES:
        resp.vary.add('Accept-Encoding')
    return resp


def send_kept(data: bytes, mimetype: str, name: str):
    """flask.send_file of exactly these bytes, tagged by content (304 and Range work), and no date:
    a date cannot say that the content is the same."""
    from flask import send_file

    resp = send_file(io.BytesIO(data), mimetype=mimetype, download_name=name, etag=content_tag(data))
    resp.headers['Cache-Control'] = CACHE_CONTROL
    return resp

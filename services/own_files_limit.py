"""Default rate limit, with a larger limit for the app's own files.

One page load asks for many files under /src/, /sounds/, /hub/ and
/takeoff/ at once, so those files get OWN_FILES_LIMIT instead of the
ordinary per-address default.
"""

import os

from flask import request

OWN_FILES_LIMIT = '3000 per minute'
OWN_FILE_PATHS = ('/src/', '/sounds/', '/hub/', '/takeoff/')
OWN_FILE_ENDINGS = (
    '.js', '.mjs', '.css', '.json', '.svg', '.woff2', '.glb',
    '.mp3', '.png', '.jpg', '.webp', '.ico',
)


def default_limit() -> str:
    """Return the default limit for the current request.

    Own files loaded by a page (GET or HEAD, a known path, a known
    ending, and not an API call) get OWN_FILES_LIMIT. Everything else
    gets RATELIMIT_DEFAULT from the environment, or '200 per minute'
    when it is not set or empty. The setting is read on every call.
    """
    if (
        request.method in ('GET', 'HEAD')
        and request.path.startswith(OWN_FILE_PATHS)
        and '/api/' not in request.path
        and request.path.lower().endswith(OWN_FILE_ENDINGS)
    ):
        return OWN_FILES_LIMIT
    return os.getenv('RATELIMIT_DEFAULT') or '200 per minute'

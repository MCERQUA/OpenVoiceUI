"""Werkzeug access-log redaction.

The Flask server logs every request line, query string included. Some routes carry
in the query what must not sit in container logs: a short-lived bearer-ish value (the
review-link media signature), or a street address or a place (the address lookups).
This filter rewrites the logged request line for those paths to path-only.
Fail-open: any error leaves the record untouched.
"""
import logging
import re

# Path prefixes whose query string is never logged.
REDACT_QUERY_PATHS = (
    '/uploads/',
    '/api/review/v1/media',
    '/api/geo/census',
    '/api/maps/geocode',
    '/api/maps/roof',
    '/api/maps/satellite',
)

# The server colours the line of every answer that is not 200, so colour codes may stand before the method and
# after the version. The query is everything up to the last " HTTP/x": decoded, it can hold odd spaces.
# Tried at the first quote only (^[^"]*): tried everywhere, a long malformed request line stalls the server.
_LINE = re.compile(r'^([^"]*"(?:\x1b\[\d+m)*[A-Z]+ )([^? ]+)\?.*( HTTP/[\d.]+)')


class _RedactQuery(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            m = _LINE.search(msg)
            if m and m.group(2).startswith(REDACT_QUERY_PATHS):
                record.msg = _LINE.sub(r'\1\2?[redacted]\3', msg, count=1)
                record.args = ()
        except Exception:  # noqa: BLE001 - logging must never break a request
            pass
        return True


def install() -> None:
    lg = logging.getLogger('werkzeug')
    if not any(isinstance(f, _RedactQuery) for f in lg.filters):
        lg.addFilter(_RedactQuery())

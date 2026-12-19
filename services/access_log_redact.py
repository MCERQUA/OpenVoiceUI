"""Werkzeug access-log redaction.

The Flask server logs every request line, query string included. Some routes carry
a short-lived bearer-ish value in the query (the review-link media signature), which
must not sit in container logs. This filter rewrites the logged request line for
those paths to path-only. Fail-open: any error leaves the record untouched.
"""
import logging
import re

# Path prefixes whose query string is never logged.
REDACT_QUERY_PATHS = ('/api/review/v1/media',)

_LINE = re.compile(r'("[A-Z]+ )(\S+?)\?\S*( HTTP/[\d.]+")')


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

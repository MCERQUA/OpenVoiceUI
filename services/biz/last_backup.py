"""Which backup is the newest, and is it good?

Read from the files themselves, so the answer is the same after a restart and in every worker.
"""

import datetime
import os
import re
import sqlite3
import threading
import urllib.parse

_MATCH = re.compile(r"^business-(\d{8})\.db$")
_cache = {}
_lock = threading.Lock()


def _is_day(text):
    try:
        datetime.datetime.strptime(text, "%Y%m%d")
        return True
    except ValueError:
        return False


def check_file(path):
    try:
        if os.path.getsize(path) == 0:
            return False
        con = sqlite3.connect(
            "file:" + urllib.parse.quote(path) + "?mode=ro&immutable=1", uri=True
        )
    except (sqlite3.Error, OSError):
        return False
    try:
        row = con.execute("PRAGMA integrity_check").fetchone()
        return row is not None and row[0] == "ok"
    except sqlite3.Error:
        return False
    finally:
        con.close()


def newest_backup(folder):
    if not os.path.isdir(folder):
        return None
    best = None
    best_day = None
    for entry in os.scandir(folder):
        if not entry.is_file(follow_symlinks=False):   # a link may lead to the live database
            continue
        m = _MATCH.fullmatch(entry.name)
        if m is None or not _is_day(m.group(1)):
            continue
        day = m.group(1)
        if best_day is None or day > best_day:
            best_day = day
            best = entry.path
    if best is None:
        return None
    try:
        st = os.stat(best)
    except OSError:
        return None
    key = (str(best), st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    with _lock:                       # one thread checks, the others wait for its answer
        if key not in _cache:
            _cache.clear()
            _cache[key] = check_file(best)
        verified = _cache[key]
    return {
        "day": best_day,
        "path": os.path.basename(best),
        "bytes": st.st_size,
        "verified": verified,
        "read_from_file": True,
    }

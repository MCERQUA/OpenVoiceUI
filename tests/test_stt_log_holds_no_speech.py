"""What people say never lands in the server log: the shared speech reader's log line carries the length only."""
import re
from pathlib import Path

SERVER = (Path(__file__).resolve().parents[1] / "server.py").read_text(encoding="utf-8")


def test_the_speech_reader_logs_only_the_length():
    lines = [l for l in SERVER.splitlines() if "logger." in l and "Local STT" in l]
    assert lines, "the log line of the speech reader is gone: look where the text is logged now"
    for line in lines:
        assert not re.search(r"%r|%s|\{(?!e\})", line), line       # {e} = the text of an error

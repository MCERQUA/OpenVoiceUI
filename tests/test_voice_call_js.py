"""The voice call, run in node on the real src/app.js with a stand-in microphone, loudspeaker and clock (tests/js/voice-room.js).

quick-answer        whoever answers at once is heard, and the app never takes its own voice for his
push-to-talk-call   push-to-talk during a call: the last words before letting go are sent, once
push-to-talk-off    switching push-to-talk off, and calls that begin or end around it
listen-mode         listen mode, calls and the wake word share one microphone
microphone-asked    what happens while the browser asks for the microphone, and when it is refused
"""
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent / "js"
NAMES = ["quick-answer", "push-to-talk-call", "push-to-talk-off", "listen-mode", "microphone-asked"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", NAMES)
def test_voice_call(name):
    run = subprocess.run(["node", str(JS / f"{name}.test.js")], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    assert " 0 failed" in run.stdout, run.stdout[-3000:]

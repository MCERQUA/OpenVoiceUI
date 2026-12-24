"""Runs the real-browser test for the camera page where a browser is available, and says so where not."""
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent / 'js' / 'camera-remove-undo.browser.test.js'


def test_removing_job_photos_can_be_undone_in_a_real_browser():
    node = shutil.which('node')
    if not node:
        pytest.skip('no node on this machine')
    run = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True, timeout=120)
    if run.stdout.startswith('SKIP'):
        pytest.skip(run.stdout.strip())
    assert run.returncode == 0, run.stdout + run.stderr

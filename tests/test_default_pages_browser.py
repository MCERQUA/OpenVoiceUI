"""Runs the node tests of the ready-made pages: a real browser where one is available, a stand-in page otherwise."""
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent / 'js'
SCRIPT = JS / 'camera-remove-undo.browser.test.js'


def test_pages_say_when_the_server_says_no_and_keep_names_as_text():
    node = shutil.which('node')
    if not node:
        pytest.skip('no node on this machine')
    run = subprocess.run([node, str(JS / 'default-pages-behaviour.test.js')], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr


def test_removing_job_photos_can_be_undone_in_a_real_browser():
    node = shutil.which('node')
    if not node:
        pytest.skip('no node on this machine')
    run = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True, timeout=120)
    if run.stdout.startswith('SKIP'):
        pytest.skip(run.stdout.strip())
    assert run.returncode == 0, run.stdout + run.stderr

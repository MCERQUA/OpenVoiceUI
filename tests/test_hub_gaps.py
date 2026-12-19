"""Hub gaps (post pop-up edit, social add-account, create requests): the node suite runs in CI.

tests/js/hub-gaps.test.mjs drives the vendored hub/assets/js code: the pop-up shows words above the picture and a
Save that POSTs the words + version to /api/biz/v1/soc/posts/<id>/edit; a posted post is read-only; a connected
social card keeps an Add another account action; Add a service / payment link / help are requests through the
existing hub-ask route (no record collection is invented). Skips visibly only without node."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_hub_gaps_suite_runs_in_ci():
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    proc = subprocess.run([node, str(Path(__file__).resolve().parent / 'js' / 'hub-gaps.test.mjs')],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert 'ALL PASS' in proc.stdout and 'FAIL ' not in proc.stdout

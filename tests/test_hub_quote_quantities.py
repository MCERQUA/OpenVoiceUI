"""Hub quote page: an estimate without line items shows the surfaces a takeoff measured (the node suite runs in CI).

tests/js/hub-quote-quantities.test.mjs drives the vendored hub/assets/js code through the real adapter and view: one row
per surface under "Quantities, not priced yet", no money, damaged entries said and not hidden, names as text, and an
estimate with line items exactly as before. Skips visibly only without node."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_hub_quote_quantities_suite_runs_in_ci():
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    proc = subprocess.run([node, str(Path(__file__).resolve().parent / 'js' / 'hub-quote-quantities.test.mjs')],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert 'ALL PASS' in proc.stdout and 'FAIL ' not in proc.stdout

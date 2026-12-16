"""Hub takeoff list: a job's own published next_step_plain is shown; per-status wording is the fallback."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ADAPTERS = Path(__file__).resolve().parent.parent / 'hub' / 'assets' / 'js' / 'adapters.js'
FALLBACK = "Received — we'll start as soon as we can."
PUBLISHED = 'Plans received; no measured numbers yet. Waiting on answers before measuring.'

pytestmark = pytest.mark.skipif(shutil.which('node') is None, reason='node not installed')


def _normalize(jobs):
    script = (
        "import(process.argv[1]).then(m => {"
        "const raw = JSON.parse(process.argv[2]);"
        "console.log(JSON.stringify(m.normalize('takeoff.list', raw).jobs.map(j => j.next_step_plain)));"
        "});"
    )
    raw = {'schema_version': 'jamdash_takeoff_index_v1', 'tenant': 't', 'jobs': jobs}
    out = subprocess.run(['node', '--input-type=commonjs', '-e', script, ADAPTERS.as_uri(), json.dumps(raw)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def _job(**kw):
    base = {'job': 'j1', 'status': 'processing', 'rev': None, 'revision_hash': None}
    base.update(kw)
    return base


def test_published_sentence_shown_for_processing_without_projection():
    assert _normalize([_job(next_step_plain=PUBLISHED)]) == [PUBLISHED]


def test_fallback_when_sentence_missing_or_blank():
    assert _normalize([_job(), _job(job='j2', next_step_plain='   ')]) == [FALLBACK, FALLBACK]


def test_active_measuring_claim_without_projection_still_replaced():
    assert _normalize([_job(next_step_plain='Measuring walls now.')]) == [FALLBACK]

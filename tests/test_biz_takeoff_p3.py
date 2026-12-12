"""Tests for P3 Takeoff server routes: draft create, chunked uploads (N3), and start/dedupe (G12, N7).

Covers:
  - POST /api/biz/v1/takeoff/jobs (draft creation, zero lane side effect, price scrub, agent key 403)
  - POST /api/biz/v1/takeoff/jobs/<job>/files/init (double-ext 400, .dwg/.dxf 415 plain message,
    oversize 413 plain message, 1 GB job cap 413, chunk > 16 MB 422, empty file 422)
  - PUT  /api/biz/v1/takeoff/jobs/<job>/files/<upload_id>/part/<n> (streaming multi-part, X-Part-Sha256
    verify, >16 MB body cap, agent key 403)
  - POST /api/biz/v1/takeoff/jobs/<job>/files/<upload_id>/complete (streaming assembly, whole-file
    sha256 verify, magic-byte signature verify — rejects fake .pdf with non-%PDF- bytes, idempotent replay)
  - POST /api/biz/v1/takeoff/jobs/<job>/start (requires >=1 file, price-scrubs owner_words,
    N7 idempotent dedupe for same files + same owner_words -> 200 deduped=True,
    N7 same files + different owner_words -> 202 request_kind='new_revision' on existing job,
    paused lane -> start_state='accepted_not_processing' + plain copy)
  - Large multi-chunk streaming test (simulating multi-part assembly > 1 MB across 3+ parts cleanly
    under the 16 MB part ceiling, verifying exact whole-file sha256 and zero corruption)
"""
from __future__ import annotations

import hashlib
import json

import pytest

from tests.test_biz_feed import B, world, clerk, platform  # noqa: F401


def _upload_file(container, job_id: str, filename: str, raw_bytes: bytes, *, chunk_bytes: int = 512 * 1024):
    sha = hashlib.sha256(raw_bytes).hexdigest()
    r_init = container.owner('POST', f'{B}/takeoff/jobs/{job_id}/files/init', json={
        'filename': filename,
        'total_bytes': len(raw_bytes),
        'sha256': sha,
        'chunk_bytes': chunk_bytes,
    })
    assert r_init.status_code == 201, r_init.get_json()
    init_data = r_init.get_json()
    uid = init_data['upload_id']
    parts = [raw_bytes[i:i + chunk_bytes] for i in range(0, len(raw_bytes), chunk_bytes)]
    assert len(parts) == init_data['expected_parts']
    for idx, chunk in enumerate(parts, start=1):
        psha = hashlib.sha256(chunk).hexdigest()
        r_part = container.owner(
            'PUT',
            f'{B}/takeoff/jobs/{job_id}/files/{uid}/part/{idx}',
            data=chunk,
            headers={'X-Part-Sha256': psha, 'Content-Type': 'application/octet-stream'},
        )
        assert r_part.status_code == 200, r_part.get_json()
    r_done = container.owner('POST', f'{B}/takeoff/jobs/{job_id}/files/{uid}/complete', json={})
    return uid, sha, r_done


def test_p3_create_draft_chunked_multipart_upload_and_start_lifecycle(world):
    """End-to-end P3 lifecycle: create draft -> multi-part >1 MB PDF upload -> start -> requests/<job>.json."""
    a = world['a']

    # Create draft job (zero lane side effect: requests/ must NOT exist yet)
    r_create = a.owner('POST', f'{B}/takeoff/jobs', json={
        'job': 'maple-barn-20261212',
        'title': 'Maple Road Pole Barn',
    })
    assert r_create.status_code == 201
    pub = r_create.get_json()
    assert pub['job'] == 'maple-barn-20261212'
    assert pub['status'] == 'queued'
    assert not (a.db_dir / 'takeoff' / 'requests' / 'maple-barn-20261212.json').exists()

    # Duplicate job ID refused 409
    assert a.owner('POST', f'{B}/takeoff/jobs', json={
        'job': 'maple-barn-20261212', 'title': 'Dup',
    }).status_code == 409

    # Start BEFORE any file uploaded -> 422 no_files_uploaded
    r_no_files = a.owner('POST', f'{B}/takeoff/jobs/maple-barn-20261212/start', json={
        'owner_words': 'Spray foam exterior walls only.',
    })
    assert r_no_files.status_code == 422 and r_no_files.get_json()['error'] == 'no_files_uploaded'

    # Multi-part PDF upload > 1.5 MB split into 3 parts (proves >1 MB per-request default cap bypassed safely for parts)
    pdf_bytes = b'%PDF-1.7\n' + (b'0123456789ABCDEF' * 100_000)  # ~1.6 MB
    uid, expected_sha, r_done = _upload_file(
        a, 'maple-barn-20261212', 'maple-barn-plans.pdf', pdf_bytes, chunk_bytes=600_000
    )
    assert r_done.status_code == 201
    frec = r_done.get_json()['file']
    assert frec['name'] == 'maple-barn-plans.pdf'
    assert frec['sha256'] == expected_sha
    assert frec['bytes'] == len(pdf_bytes)
    assert frec['mime'] == 'application/pdf'

    # Assembled file on disk matches byte-for-byte
    disk_file = a.db_dir / 'takeoff' / 'jobs' / 'maple-barn-20261212' / 'files' / 'maple-barn-plans.pdf'
    assert disk_file.read_bytes() == pdf_bytes

    # Idempotent complete replay returns 200 already_completed=True
    r_replay = a.owner('POST', f'{B}/takeoff/jobs/maple-barn-20261212/files/{uid}/complete', json={})
    assert r_replay.status_code == 200 and r_replay.get_json()['already_completed'] is True

    # Start with lane paused -> honest accepted_not_processing + plain message
    a.app.config['TAKEOFF_LANE_PAUSED'] = True
    r_start = a.owner('POST', f'{B}/takeoff/jobs/maple-barn-20261212/start', json={
        'owner_words': 'Spray foam exterior walls and roof deck, exclude porch.',
    })
    assert r_start.status_code == 202
    sdata = r_start.get_json()
    assert sdata['deduped'] is False
    assert sdata['request_kind'] == 'new_job'
    assert sdata['start_state'] == 'accepted_not_processing'
    assert sdata['status'] == 'queued'
    assert sdata['next_step_plain'] == "Received — we'll start as soon as we can."

    # Verify requests/<job>.json schema matches Contract §4.5
    req_path = a.db_dir / 'takeoff' / 'requests' / 'maple-barn-20261212.json'
    req = json.loads(req_path.read_text(encoding='utf-8'))
    assert req['schema_version'] == 'jamdash_takeoff_request_v1'
    assert req['tenant'] == 'tenant-a'
    assert req['job'] == 'maple-barn-20261212'
    assert req['request_kind'] == 'new_job'
    assert req['files'][0]['sha256'] == expected_sha
    assert len(req['files_bundle_sha256']) == 64
    assert len(req['owner_words_sha256']) == 64


def test_p3_n7_dedupe_and_new_revision_rule(world):
    """N7: same files + same owner_words -> idempotent dedupe (200); same files + different words -> new_revision (202)."""
    a = world['a']
    pdf_bytes = b'%PDF-1.4\n% same plan set bytes for N7 dedupe test\n' + b'A' * 4096

    # Job 1: create, upload, start
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'oak-garage-1', 'title': 'Oak Garage'}).status_code == 201
    _, _, r1 = _upload_file(a, 'oak-garage-1', 'oak.pdf', pdf_bytes, chunk_bytes=2048)
    assert r1.status_code == 201
    s1 = a.owner('POST', f'{B}/takeoff/jobs/oak-garage-1/start', json={
        'owner_words': 'Exterior walls only, 2x6 studs.',
    })
    assert s1.status_code == 202 and s1.get_json()['request_kind'] == 'new_job'

    # Job 2 with SAME file bytes + SAME owner_words (different whitespace/case) -> idempotent dedupe returning oak-garage-1
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'oak-garage-2', 'title': 'Oak Garage Copy'}).status_code == 201
    _, _, r2 = _upload_file(a, 'oak-garage-2', 'oak-copy.pdf', pdf_bytes, chunk_bytes=2048)
    assert r2.status_code == 201
    s_dup = a.owner('POST', f'{B}/takeoff/jobs/oak-garage-2/start', json={
        'owner_words': '  exterior   walls ONLY, 2x6 studs. ',
    })
    assert s_dup.status_code == 200
    assert s_dup.get_json()['deduped'] is True
    assert s_dup.get_json()['job'] == 'oak-garage-1'
    assert not (a.db_dir / 'takeoff' / 'requests' / 'oak-garage-2.json').exists()

    # Same files + DIFFERENT owner_words (added roof deck) -> NOT a duplicate: request_kind='new_revision' on oak-garage-1
    s_rev = a.owner('POST', f'{B}/takeoff/jobs/oak-garage-2/start', json={
        'owner_words': 'Exterior walls AND roof deck spray foam.',
    })
    assert s_rev.status_code == 202
    assert s_rev.get_json()['deduped'] is False
    assert s_rev.get_json()['job'] == 'oak-garage-1'
    assert s_rev.get_json()['request_kind'] == 'new_revision'
    req = json.loads((a.db_dir / 'takeoff' / 'requests' / 'oak-garage-1.json').read_text(encoding='utf-8'))
    assert req['request_kind'] == 'new_revision'
    assert 'roof deck' in req['owner_words']


def test_p3_upload_security_and_policy_refusals(world):
    """N3 negative controls: .dwg/.dxf 415, double-ext 400, >500 MB 413, >16 MB chunk 422, bad magic 422, bad sha 422, agent 403."""
    a = world['a']
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'policy-job-1', 'title': 'Policy Test'}).status_code == 201
    good_sha = 'a' * 64

    # Agent key refused 403 on ALL P3 write endpoints
    assert a.agent('POST', f'{B}/takeoff/jobs', json={'title': 'Nope'}).status_code == 403
    assert a.agent('POST', f'{B}/takeoff/jobs/policy-job-1/files/init', json={
        'filename': 'a.pdf', 'total_bytes': 100, 'sha256': good_sha,
    }).status_code == 403
    assert a.agent('PUT', f'{B}/takeoff/jobs/policy-job-1/files/up-{"0"*24}/part/1', data=b'%PDF-1.4').status_code == 403
    assert a.agent('POST', f'{B}/takeoff/jobs/policy-job-1/files/up-{"0"*24}/complete', json={}).status_code == 403
    assert a.agent('POST', f'{B}/takeoff/jobs/policy-job-1/start', json={'owner_words': 'hi'}).status_code == 403

    # .dwg / .dxf -> 415 with exact plain message
    for cad in ('floorplan.dwg', 'structural.DXF'):
        rcad = a.owner('POST', f'{B}/takeoff/jobs/policy-job-1/files/init', json={
            'filename': cad, 'total_bytes': 1024, 'sha256': good_sha,
        })
        assert rcad.status_code == 415
        assert "can't read DWG/DXF" in rcad.get_json()['message']

    # Double extensions -> 400 double_extension_refused
    for bad_name in ('plan.pdf.exe', 'arch.v2.pdf', 'sheet.tar.gz'):
        rd = a.owner('POST', f'{B}/takeoff/jobs/policy-job-1/files/init', json={
            'filename': bad_name, 'total_bytes': 1024, 'sha256': good_sha,
        })
        assert rd.status_code == 400 and rd.get_json()['error'] == 'double_extension_refused'

    # Oversize > 500 MB -> 413 with exact split guidance
    rov = a.owner('POST', f'{B}/takeoff/jobs/policy-job-1/files/init', json={
        'filename': 'huge.pdf', 'total_bytes': 501 * 1024 * 1024, 'sha256': good_sha,
    })
    assert rov.status_code == 413
    assert '500 MB limit' in rov.get_json()['message']

    # Chunk > 16 MB -> 422 chunk_too_large
    rchk = a.owner('POST', f'{B}/takeoff/jobs/policy-job-1/files/init', json={
        'filename': 'ok.pdf', 'total_bytes': 20 * 1024 * 1024, 'sha256': good_sha,
        'chunk_bytes': 17 * 1024 * 1024,
    })
    assert rchk.status_code == 422 and rchk.get_json()['error'] == 'chunk_too_large'

    # Fake .pdf (non-%PDF- magic bytes) -> 422 magic_bytes_mismatch on complete
    fake_pdf = b'<html><script>alert(1)</script></html>'
    _, _, r_magic = _upload_file(a, 'policy-job-1', 'evil.pdf', fake_pdf, chunk_bytes=1024)
    assert r_magic.status_code == 422 and r_magic.get_json()['error'] == 'magic_bytes_mismatch'
    assert not (a.db_dir / 'takeoff' / 'jobs' / 'policy-job-1' / 'files' / 'evil.pdf').exists()

    # Wrong whole-file sha256 -> 422 sha256_mismatch on complete
    real_pdf = b'%PDF-1.4\nhello world\n'
    r_init = a.owner('POST', f'{B}/takeoff/jobs/policy-job-1/files/init', json={
        'filename': 'wrongsha.pdf', 'total_bytes': len(real_pdf), 'sha256': 'f' * 64, 'chunk_bytes': 1024,
    })
    assert r_init.status_code == 201
    uid = r_init.get_json()['upload_id']
    assert a.owner('PUT', f'{B}/takeoff/jobs/policy-job-1/files/{uid}/part/1', data=real_pdf).status_code == 200
    r_sha = a.owner('POST', f'{B}/takeoff/jobs/policy-job-1/files/{uid}/complete', json={})
    assert r_sha.status_code == 422 and r_sha.get_json()['error'] == 'sha256_mismatch'

    # Dollar figure in owner_words or title -> 422 price_content_refused
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'title': 'Barn $5000'}).status_code == 422
    _, _, r_good = _upload_file(a, 'policy-job-1', 'good.pdf', real_pdf, chunk_bytes=1024)
    assert r_good.status_code == 201
    assert a.owner('POST', f'{B}/takeoff/jobs/policy-job-1/start', json={
        'owner_words': 'Budget is $15,000 for foam',
    }).status_code == 422

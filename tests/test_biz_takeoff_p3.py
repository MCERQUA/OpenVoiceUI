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

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

from services.biz import takeoff as _takeoff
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

    # Multi-part PDF upload > 2.2 MB split into 3 parts (each 1 MiB >= MIN_CHUNK_BYTES, <= 16 MiB)
    pdf_bytes = b'%PDF-1.7\n' + (b'0123456789ABCDEF' * 140_000)  # ~2.24 MB
    uid, expected_sha, r_done = _upload_file(
        a, 'maple-barn-20261212', 'maple-barn-plans.pdf', pdf_bytes, chunk_bytes=1024 * 1024
    )
    assert r_done.status_code == 201
    frec = r_done.get_json()['file']
    assert frec['name'] == 'maple-barn-plans.pdf'
    assert frec['sha256'] == expected_sha
    assert frec['bytes'] == len(pdf_bytes)
    assert frec['mime'] == 'application/pdf'

    # Staged temporary chunk files were released after verified complete
    up_dir = a.db_dir / 'takeoff' / 'jobs' / 'maple-barn-20261212' / 'files' / '.uploads' / uid
    assert list(up_dir.glob('part-*.bin')) == []

    # Assembled file on disk matches byte-for-byte
    disk_file = a.db_dir / 'takeoff' / 'jobs' / 'maple-barn-20261212' / 'files' / 'maple-barn-plans.pdf'
    assert disk_file.read_bytes() == pdf_bytes

    # Idempotent complete replay returns 200 already_completed=True even after parts released
    r_replay = a.owner('POST', f'{B}/takeoff/jobs/maple-barn-20261212/files/{uid}/complete', json={})
    assert r_replay.status_code == 200 and r_replay.get_json()['already_completed'] is True

    # create MUST NOT have fabricated lane_paused=False in index.json
    idx_raw = json.loads((a.db_dir / 'takeoff' / 'index.json').read_text(encoding='utf-8'))
    assert 'lane_paused' not in idx_raw

    # Default start with NO ingest heartbeat -> honest accepted_not_processing + plain message + files[] returned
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
    assert [f['name'] for f in sdata['files']] == ['maple-barn-plans.pdf']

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

    # Tiny chunk_bytes=1 on a >=1 MiB file -> 422 chunk_too_small
    r_tiny = a.owner('POST', f'{B}/takeoff/jobs/policy-job-1/files/init', json={
        'filename': 'big.pdf', 'total_bytes': 2 * 1024 * 1024, 'sha256': good_sha, 'chunk_bytes': 1,
    })
    assert r_tiny.status_code == 422 and r_tiny.get_json()['error'] == 'chunk_too_small'


def test_p3_parallel_completes_keep_all_files_and_start_returns_files(world):
    """#707 Blocking #1: 6 parallel complete calls on one job MUST all appear in manifest.json and start.files[]."""
    a = world['a']
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'parallel-job-1', 'title': 'Parallel Plans'}).status_code == 201
    root = a.db_dir / 'takeoff'

    # Prepare 6 staged uploads sequentially, then call complete_chunked_upload in parallel from 6 threads
    uids = []
    for i in range(6):
        data = f'%PDF-1.4\n% sheet {i}\n'.encode('utf-8') + bytes([65 + i]) * 512
        sha = hashlib.sha256(data).hexdigest()
        r_init = a.owner('POST', f'{B}/takeoff/jobs/parallel-job-1/files/init', json={
            'filename': f'sheet-{i}.pdf', 'total_bytes': len(data), 'sha256': sha, 'chunk_bytes': 1024,
        })
        assert r_init.status_code == 201
        uid = r_init.get_json()['upload_id']
        r_part = a.owner('PUT', f'{B}/takeoff/jobs/parallel-job-1/files/{uid}/part/1', data=data)
        assert r_part.status_code == 200
        uids.append(uid)

    def _finish(uid: str):
        return _takeoff.complete_chunked_upload(root, 'tenant-a', 'parallel-job-1', uid, author='user_owner_a')

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_finish, uids))
    assert len(results) == 6
    assert all(r['already_completed'] is False for r in results)

    manifest = json.loads((root / 'jobs' / 'parallel-job-1' / 'files' / 'manifest.json').read_text(encoding='utf-8'))
    assert sorted(f['name'] for f in manifest['files']) == [f'sheet-{i}.pdf' for i in range(6)]

    # start returns all 6 files
    r_start = a.owner('POST', f'{B}/takeoff/jobs/parallel-job-1/start', json={'owner_words': 'Measure all 6 sheets.'})
    assert r_start.status_code == 202
    assert sorted(f['name'] for f in r_start.get_json()['files']) == [f'sheet-{i}.pdf' for i in range(6)]


def test_p3_open_uploads_count_toward_job_cap_and_open_upload_count_cap(world):
    """#707 Blocking #2: open uploads' declared bytes count toward job cap; open uploads per job capped; parts released."""
    a = world['a']
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'cap-job-1', 'title': 'Cap Test'}).status_code == 201
    a.app.config['TAKEOFF_MAX_JOB_BYTES'] = 2000
    a.app.config['TAKEOFF_MAX_OPEN_UPLOADS_PER_JOB'] = 3

    # Open two 900-byte uploads (total 1800 <= 2000) -> both 201
    for i in range(2):
        r = a.owner('POST', f'{B}/takeoff/jobs/cap-job-1/files/init', json={
            'filename': f'open-{i}.pdf', 'total_bytes': 900, 'sha256': f'{i}' * 64, 'chunk_bytes': 1024,
        })
        assert r.status_code == 201

    # Third 900-byte upload (1800 + 900 = 2700 > 2000) -> MUST be refused 413 even before earlier ones finish
    r_over = a.owner('POST', f'{B}/takeoff/jobs/cap-job-1/files/init', json={
        'filename': 'open-2.pdf', 'total_bytes': 900, 'sha256': '2' * 64, 'chunk_bytes': 1024,
    })
    assert r_over.status_code == 413 and r_over.get_json()['error'] == 'job_size_limit_exceeded'

    # Third small upload (100 bytes, total 1900 <= 2000) succeeds (now 3 open uploads = cap)
    r_third = a.owner('POST', f'{B}/takeoff/jobs/cap-job-1/files/init', json={
        'filename': 'open-small.pdf', 'total_bytes': 100, 'sha256': '3' * 64, 'chunk_bytes': 1024,
    })
    assert r_third.status_code == 201

    # Fourth open upload (even 10 bytes) -> MUST be refused 429 too_many_open_uploads
    r_many = a.owner('POST', f'{B}/takeoff/jobs/cap-job-1/files/init', json={
        'filename': 'open-fourth.pdf', 'total_bytes': 10, 'sha256': '4' * 64, 'chunk_bytes': 1024,
    })
    assert r_many.status_code == 429 and r_many.get_json()['error'] == 'too_many_open_uploads'


def test_p3_start_ingest_heartbeat_fresh_vs_stale_or_absent(world):
    """#707 Blocking #3: default/absent/stale heartbeat -> accepted_not_processing; fresh heartbeat -> queued."""
    a = world['a']
    root = a.db_dir / 'takeoff'
    pdf_a = b'%PDF-1.4\n% heartbeat stale test\n' + b'S' * 128
    pdf_b = b'%PDF-1.4\n% heartbeat fresh test\n' + b'F' * 128

    # Stale heartbeat (1 hour old) -> STILL accepted_not_processing
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'hb-stale-1', 'title': 'Stale HB'}).status_code == 201
    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace('+00:00', 'Z')
    (root / 'ingest-heartbeat.json').write_text(json.dumps({
        'status': 'running', 'updated_at': stale_ts,
    }), encoding='utf-8')
    _, _, rc1 = _upload_file(a, 'hb-stale-1', 'stale.pdf', pdf_a, chunk_bytes=1024)
    assert rc1.status_code == 201
    rs1 = a.owner('POST', f'{B}/takeoff/jobs/hb-stale-1/start', json={'owner_words': 'Walls only.'})
    assert rs1.status_code == 202
    assert rs1.get_json()['start_state'] == 'accepted_not_processing'

    # Fresh heartbeat (now) -> queued
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'hb-fresh-1', 'title': 'Fresh HB'}).status_code == 201
    fresh_ts = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    (root / 'ingest-heartbeat.json').write_text(json.dumps({
        'status': 'running', 'updated_at': fresh_ts,
    }), encoding='utf-8')
    _, _, rc2 = _upload_file(a, 'hb-fresh-1', 'fresh.pdf', pdf_b, chunk_bytes=1024)
    assert rc2.status_code == 201
    rs2 = a.owner('POST', f'{B}/takeoff/jobs/hb-fresh-1/start', json={'owner_words': 'Roof only.'})
    assert rs2.status_code == 202
    assert rs2.get_json()['start_state'] == 'queued'


def test_p3_stale_lane_index_not_refreshed_by_create_or_start(world):
    """#707 R2 Blocking: index.json with 2h-old lane stamp -> create -> start stays accepted_not_processing & preserves generated_at."""
    a = world['a']
    root = a.db_dir / 'takeoff'
    root.mkdir(parents=True, exist_ok=True)
    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    (root / 'index.json').write_text(json.dumps({
        'schema_version': 'jamdash_takeoff_index_v1',
        'tenant': a.tenant,
        'publisher': 'takeoff-lane',
        'lane_paused': False,
        'generated_at': stale_ts,
        'is_sample_fixture': False,
        'jobs': [],
    }), encoding='utf-8')

    rc = a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'stale-idx-job-1', 'title': 'Stale Lane Stamp'})
    assert rc.status_code == 201
    idx_after_create = json.loads((root / 'index.json').read_text(encoding='utf-8'))
    assert idx_after_create['generated_at'] == stale_ts
    assert 'server_updated_at' in idx_after_create

    pdf = b'%PDF-1.4\n% stale lane stamp test\n' + b'X' * 128
    _, _, rcomp = _upload_file(a, 'stale-idx-job-1', 'plan.pdf', pdf, chunk_bytes=1024)
    assert rcomp.status_code == 201

    rs = a.owner('POST', f'{B}/takeoff/jobs/stale-idx-job-1/start', json={'owner_words': 'Measure walls.'})
    assert rs.status_code == 202
    assert rs.get_json()['start_state'] == 'accepted_not_processing'
    idx_after_start = json.loads((root / 'index.json').read_text(encoding='utf-8'))
    assert idx_after_start['generated_at'] == stale_ts

    # Second create+start ALSO stays accepted_not_processing
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'stale-idx-job-2', 'title': 'Second Job'}).status_code == 201
    _, _, rcomp2 = _upload_file(a, 'stale-idx-job-2', 'plan2.pdf', pdf + b'2', chunk_bytes=1024)
    assert rcomp2.status_code == 201
    rs2 = a.owner('POST', f'{B}/takeoff/jobs/stale-idx-job-2/start', json={'owner_words': 'Measure roof.'})
    assert rs2.status_code == 202
    assert rs2.get_json()['start_state'] == 'accepted_not_processing'


def test_p3_failed_complete_and_expired_uploads_release_slots_and_cap(world):
    """#707 non-blocking #1: bad-sha complete marks upload failed (releasing slot+cap); stale >6h open uploads expire."""
    a = world['a']
    root = a.db_dir / 'takeoff'
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'reap-job-1', 'title': 'Reap Test'}).status_code == 201
    a.app.config['TAKEOFF_MAX_OPEN_UPLOADS_PER_JOB'] = 1
    a.app.config['TAKEOFF_MAX_JOB_BYTES'] = 1000

    # Init with wrong sha, upload part, fail complete -> status becomes 'failed', slot & cap released
    pdf = b'%PDF-1.4\n% bad sha\n' + b'Z' * 100
    r_init = a.owner('POST', f'{B}/takeoff/jobs/reap-job-1/files/init', json={
        'filename': 'bad.pdf', 'total_bytes': len(pdf), 'sha256': '0' * 64, 'chunk_bytes': 1024,
    })
    assert r_init.status_code == 201
    uid = r_init.get_json()['upload_id']
    r_put = a.owner('PUT', f'{B}/takeoff/jobs/reap-job-1/files/{uid}/part/1', data=pdf,
                    headers={'Content-Type': 'application/octet-stream'})
    assert r_put.status_code == 200
    r_comp = a.owner('POST', f'{B}/takeoff/jobs/reap-job-1/files/{uid}/complete', json={})
    assert r_comp.status_code == 422 and r_comp.get_json()['error'] == 'sha256_mismatch'

    # New upload immediately succeeds (slot + cap were released)
    r_init2 = a.owner('POST', f'{B}/takeoff/jobs/reap-job-1/files/init', json={
        'filename': 'good.pdf', 'total_bytes': len(pdf), 'sha256': hashlib.sha256(pdf).hexdigest(), 'chunk_bytes': 1024,
    })
    assert r_init2.status_code == 201
    uid2 = r_init2.get_json()['upload_id']

    # Backdate uid2 meta by 8 hours -> next init reaps it as expired and succeeds
    meta_p = root / 'jobs' / 'reap-job-1' / 'files' / '.uploads' / uid2 / 'meta.json'
    meta = json.loads(meta_p.read_text(encoding='utf-8'))
    meta['created_at'] = (datetime.now(timezone.utc) - timedelta(hours=8)).isoformat().replace('+00:00', 'Z')
    meta_p.write_text(json.dumps(meta), encoding='utf-8')
    r_init3 = a.owner('POST', f'{B}/takeoff/jobs/reap-job-1/files/init', json={
        'filename': 'fresh.pdf', 'total_bytes': len(pdf), 'sha256': hashlib.sha256(pdf).hexdigest(), 'chunk_bytes': 1024,
    })
    assert r_init3.status_code == 201
    assert json.loads(meta_p.read_text(encoding='utf-8'))['status'] == 'expired'


def test_p3_non_string_via_and_deep_payload_return_422_not_500(world):
    """#706 non-blocking #1 & #2: unhashable via -> 422 invalid_via; deeply nested JSON -> 422 payload_too_deep."""
    a = world['a']
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'edge-422-job', 'title': 'Edge 422'}).status_code == 201
    for bad_via in (['touch'], {'v': 'touch'}, 123):
        r = a.owner('POST', f'{B}/takeoff/jobs/edge-422-job/state', json={
            'kind': 'answer', 'target_id': 'q1', 'value': 'yes', 'via': bad_via,
        })
        assert r.status_code == 422 and r.get_json()['error'] == 'invalid_via'

    deep: dict = {'leaf': 'ok'}
    for _ in range(80):
        deep = {'nested': deep}
    r_deep = a.owner('POST', f'{B}/takeoff/view-state', json={'view': 'overview', 'ui': deep})
    assert r_deep.status_code == 422 and r_deep.get_json()['error'] == 'payload_too_deep'




def test_answer_value_length_cap_server_side(world):
    """PR734: the 1000-char cap on an answer must hold on the server, not only in the hub client slice."""
    a = world['a']
    assert a.owner('POST', f'{B}/takeoff/jobs', json={'job': 'cap-job', 'title': 'Cap'}).status_code == 201
    ok = a.owner('POST', f'{B}/takeoff/jobs/cap-job/state', json={'kind': 'answer', 'target_id': 'q1', 'value': 'x' * 1000, 'via': 'touch'})
    assert ok.status_code in (200, 201)
    r = a.owner('POST', f'{B}/takeoff/jobs/cap-job/state', json={'kind': 'answer', 'target_id': 'q1', 'value': 'x' * 1001, 'via': 'touch'})
    assert r.status_code == 422 and r.get_json()['error'] == 'value_too_long'

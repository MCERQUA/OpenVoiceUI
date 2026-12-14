"""Tests for starting a `previous` takeoff (an earlier job kept on file) from its own listed sources.

Covers services/biz/takeoff.py start_job's previous branch + normalize_status('previous'):
  - new public.json files[] shape (rel_path relative to the tenant root) and the old name-only shape
  - job_record entries are carried as metadata only, never read as files
  - missing file -> 422 previous_file_missing; changed file -> 422 previous_file_changed
  - path escapes refused 422 previous_file_outside: '..', absolute paths, symlinked file, symlinked
    directory, a sibling job whose id shares a prefix, other tenant-root areas, another tenant's dir
  - non-previous jobs are unchanged (still need an uploaded manifest)
All tenants here are fake.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from services.biz import takeoff as _takeoff
from tests.test_biz_feed import B, world, clerk, platform  # noqa: F401

PDF = b'%PDF-1.4\n% fake plan set\n' + b'x' * 300
PNG = b'\x89PNG\r\n\x1a\n' + b'y' * 200
WORDS = 'Process this earlier job with the new system.'


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def cells(tmp_path):
    """Two fake tenant roots laid out like a tenant root: acme and acme2 (shares a prefix)."""
    out = {}
    for t in ('acme', 'acme2'):
        base = tmp_path / t
        (base / 'openvoiceui' / 'db' / 'takeoff' / 'jobs').mkdir(parents=True)
        (base / 'openvoiceui' / 'uploads' / 'estimates').mkdir(parents=True)
        (base / 'openclaw' / 'workspace' / 'business').mkdir(parents=True)
        out[t] = {
            'base': base,
            'root': base / 'openvoiceui' / 'db' / 'takeoff',
            'uploads': base / 'openvoiceui' / 'uploads',
        }
    return out


def _write(p: Path, data: bytes) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _make_job(root: Path, tenant: str, job: str, files: list, *, status: str = 'previous') -> Path:
    jd = root / 'jobs' / job
    jd.mkdir(parents=True, exist_ok=True)
    (jd / 'public.json').write_text(json.dumps({
        'schema_version': 'jamdash_takeoff_public_v1',
        'tenant': tenant,
        'job': job,
        'title': 'Earlier shop job',
        'status': status,
        'status_label': 'Previous - ready to process',
        'previous': True,
        'files': files,
    }))
    return jd


def _start(c, job, **kw):
    return _takeoff.start_job(
        c['root'], 'acme', job, payload={'owner_words': WORDS}, author='owner-1',
        lane_paused=True, uploads_root=c['uploads'], **kw,
    )


def _refused(c, job, code):
    with pytest.raises(_takeoff.TakeoffError) as ei:
        _start(c, job)
    assert ei.value.status == 422, ei.value.to_dict()
    assert ei.value.code == code, ei.value.to_dict()
    # Refusal leaves no side effect: no request, no manifest
    assert not (c['root'] / 'requests' / f'{job}.json').exists()
    assert not (c['root'] / 'jobs' / job / 'files' / 'manifest.json').exists()
    return ei.value


# ---------------------------------------------------------------- status


def test_normalize_status_knows_previous():
    assert _takeoff.normalize_status('previous') == ('previous', 'Previous - ready to process')
    assert _takeoff.normalize_status('  PREVIOUS ') == ('previous', 'Previous - ready to process')
    assert _takeoff.normalize_status('nonsense') == ('unknown', 'Checking')


def test_list_jobs_shows_previous_row_label(cells):
    c = cells['acme']
    (c['root'] / 'index.json').write_text(json.dumps({
        'tenant': 'acme', 'jobs': [{'tenant': 'acme', 'job': 'old-shop-20261130', 'status': 'previous', 'file_count': 2}],
    }))
    row = _takeoff.list_jobs(c['root'], 'acme')['jobs'][0]
    assert row['status'] == 'previous'
    assert row['status_label'] == 'Previous - ready to process'


# ---------------------------------------------------------------- happy paths


def test_previous_new_shape_from_tenant_uploads_starts_and_dedupes(cells):
    c = cells['acme']
    _write(c['uploads'] / 'estimates' / 'plan-a.pdf', PDF)
    _write(c['uploads'] / 'estimates' / 'photo-b.png', PNG)
    job = 'old-shop-20261130'
    _make_job(c['root'], 'acme', job, [
        {'name': 'plan-a.pdf', 'rel_path': 'openvoiceui/uploads/estimates/plan-a.pdf', 'kind': 'plan_set',
         'bytes': len(PDF), 'sha256': _sha(PDF), 'mime': 'application/pdf'},
        {'name': 'photo-b.png', 'rel_path': 'openvoiceui/uploads/estimates/photo-b.png', 'kind': 'estimate_image',
         'bytes': len(PNG), 'sha256': _sha(PNG), 'mime': 'image/png'},
        {'name': 'job record JOB-0013', 'rel_path': 'openclaw/workspace/business/jobs.json', 'kind': 'job_record',
         'record_id': 'JOB-0013', 'sha256': 'a' * 64, 'bytes': None},
    ])
    data, rc = _start(c, job)
    assert rc == 202, data
    assert data['request_kind'] == 'new_job'
    assert sorted(f['sha256'] for f in data['files']) == sorted([_sha(PDF), _sha(PNG)])
    assert all(f['rel_base'] == 'tenant_root' for f in data['files'])
    req = json.loads((c['root'] / 'requests' / f'{job}.json').read_text())
    assert req['source'] == 'previous'
    assert req['previous_records'] == [
        {'kind': 'job_record', 'name': 'job record JOB-0013', 'record_id': 'JOB-0013', 'sha256': 'a' * 64}
    ]
    assert {f['rel_path'] for f in req['files']} == {
        'openvoiceui/uploads/estimates/plan-a.pdf', 'openvoiceui/uploads/estimates/photo-b.png'}
    man = json.loads((c['root'] / 'jobs' / job / 'files' / 'manifest.json').read_text())
    assert man['tenant'] == 'acme' and len(man['files']) == 2
    pub = json.loads((c['root'] / 'jobs' / job / 'public.json').read_text())
    assert pub['status'] == 'queued'
    # Repeat press: the persisted manifest makes it an N7 dedupe, not a 422
    data2, rc2 = _start(c, job)
    assert rc2 == 200 and data2['deduped'] is True


def test_previous_old_shape_name_only_in_job_files_dir(cells):
    c = cells['acme']
    job = 'old-barn-20261124'
    jd = _make_job(c['root'], 'acme', job, [
        {'name': 'barn.png', 'kind': 'estimate_image', 'bytes': len(PNG), 'sha256': _sha(PNG)},
        {'name': 'job record JOB-0007', 'kind': 'job_record', 'bytes': None, 'sha256': 'b' * 64},
    ])
    _write(jd / 'files' / 'barn.png', PNG)
    data, rc = _start(c, job)
    assert rc == 202
    assert [f['rel_path'] for f in data['files']] == [f'jobs/{job}/files/barn.png']
    assert 'rel_base' not in data['files'][0]


def test_previous_job_dir_rel_path_tenant_root_form(cells):
    c = cells['acme']
    job = 'old-house-20261001'
    jd = _make_job(c['root'], 'acme', job, [
        {'name': 'set.pdf', 'rel_path': f'openvoiceui/db/takeoff/jobs/{job}/sources/set.pdf', 'kind': 'plan_set'},
    ])
    _write(jd / 'sources' / 'set.pdf', PDF)
    data, rc = _start(c, job)
    assert rc == 202
    assert data['files'][0]['rel_path'] == f'jobs/{job}/sources/set.pdf'
    assert data['files'][0]['sha256'] == _sha(PDF) and data['files'][0]['bytes'] == len(PDF)
    assert data['files'][0]['mime'] == 'application/pdf'


def test_previous_falls_back_to_job_json_sources(cells):
    c = cells['acme']
    job = 'old-garage-20261016'
    jd = _make_job(c['root'], 'acme', job, [])
    _write(c['uploads'] / 'estimates' / 'g.pdf', PDF)
    (jd / 'job.json').write_text(json.dumps({'tenant': 'acme', 'job': job, 'state': 'previous', 'sources': [
        {'id': 'S1', 'kind': 'plan_set', 'rel_path': 'openvoiceui/uploads/estimates/g.pdf', 'name': 'g.pdf'}]}))
    data, rc = _start(c, job)
    assert rc == 202 and data['files'][0]['sha256'] == _sha(PDF)


# ---------------------------------------------------------------- refusals


def test_previous_missing_file_is_422(cells):
    c = cells['acme']
    job = 'old-gone-20261125'
    _make_job(c['root'], 'acme', job, [
        {'name': 'gone.pdf', 'rel_path': 'openvoiceui/uploads/estimates/gone.pdf', 'kind': 'plan_set'}])
    err = _refused(c, job, 'previous_file_missing')
    assert err.to_dict()['file'] == 'gone.pdf'


def test_previous_only_records_is_422(cells):
    c = cells['acme']
    job = 'old-recs-20261125'
    _make_job(c['root'], 'acme', job, [{'name': 'job record J1', 'kind': 'job_record', 'record_id': 'J1'}])
    _refused(c, job, 'previous_no_files')


def test_previous_changed_file_is_422(cells):
    c = cells['acme']
    _write(c['uploads'] / 'estimates' / 'p.pdf', PDF)
    job = 'old-chg-20261125'
    _make_job(c['root'], 'acme', job, [
        {'name': 'p.pdf', 'rel_path': 'openvoiceui/uploads/estimates/p.pdf', 'sha256': 'c' * 64, 'bytes': len(PDF)}])
    _refused(c, job, 'previous_file_changed')


def test_previous_wrong_type_and_fake_pdf_refused(cells):
    c = cells['acme']
    _write(c['uploads'] / 'estimates' / 'notes.docx', b'PK\x03\x04 docx')
    _write(c['uploads'] / 'estimates' / 'fake.pdf', b'not a pdf at all')
    _make_job(c['root'], 'acme', 'old-docx-20261125', [
        {'name': 'notes.docx', 'rel_path': 'openvoiceui/uploads/estimates/notes.docx'}])
    _refused(c, 'old-docx-20261125', 'previous_file_type_refused')
    _make_job(c['root'], 'acme', 'old-fake-20261125', [
        {'name': 'fake.pdf', 'rel_path': 'openvoiceui/uploads/estimates/fake.pdf'}])
    _refused(c, 'old-fake-20261125', 'previous_file_type_mismatch')


@pytest.mark.parametrize('rel', [
    'openvoiceui/uploads/../../../acme2/openvoiceui/uploads/estimates/x.pdf',
    'openvoiceui/uploads/estimates/../../../../acme2/openvoiceui/uploads/estimates/x.pdf',
    'jobs/old-esc-20261125/../../../../../acme2/openvoiceui/uploads/estimates/x.pdf',
    './openvoiceui/uploads/estimates/x.pdf',
])
def test_previous_dotdot_escape_refused(cells, rel):
    c = cells['acme']
    _write(cells['acme2']['uploads'] / 'estimates' / 'x.pdf', PDF)
    _write(c['uploads'] / 'estimates' / 'x.pdf', PDF)
    _make_job(c['root'], 'acme', 'old-esc-20261125', [{'name': 'x.pdf', 'rel_path': rel}])
    _refused(c, 'old-esc-20261125', 'previous_file_outside')


def test_previous_old_shape_name_with_dotdot_refused(cells):
    c = cells['acme']
    _make_job(c['root'], 'acme', 'old-esc2-20261125', [{'name': '../public.json'}])
    _refused(c, 'old-esc2-20261125', 'previous_file_outside')


def test_previous_absolute_host_path_refused(cells):
    c = cells['acme']
    other = _write(cells['acme2']['uploads'] / 'estimates' / 'x.pdf', PDF)
    _make_job(c['root'], 'acme', 'old-abs-20261125', [{'name': 'x.pdf', 'rel_path': str(other)}])
    _refused(c, 'old-abs-20261125', 'previous_file_outside')


def test_previous_symlinked_file_refused(cells):
    c = cells['acme']
    other = _write(cells['acme2']['uploads'] / 'estimates' / 'x.pdf', PDF)
    os.symlink(other, c['uploads'] / 'estimates' / 'link.pdf')
    _make_job(c['root'], 'acme', 'old-lnk-20261125', [
        {'name': 'link.pdf', 'rel_path': 'openvoiceui/uploads/estimates/link.pdf'}])
    _refused(c, 'old-lnk-20261125', 'previous_file_outside')


def test_previous_symlinked_directory_refused(cells):
    c = cells['acme']
    _write(cells['acme2']['uploads'] / 'estimates' / 'x.pdf', PDF)
    os.symlink(cells['acme2']['uploads'], c['uploads'] / 'shared')
    _make_job(c['root'], 'acme', 'old-lnkd-20261125', [
        {'name': 'x.pdf', 'rel_path': 'openvoiceui/uploads/shared/estimates/x.pdf'}])
    _refused(c, 'old-lnkd-20261125', 'previous_file_outside')


def test_previous_symlinked_file_in_job_dir_refused(cells):
    c = cells['acme']
    other = _write(cells['acme2']['uploads'] / 'estimates' / 'x.pdf', PDF)
    job = 'old-lnkj-20261125'
    jd = _make_job(c['root'], 'acme', job, [{'name': 'x.pdf'}])
    (jd / 'files').mkdir()
    os.symlink(other, jd / 'files' / 'x.pdf')
    _refused(c, job, 'previous_file_outside')


def test_previous_sibling_prefix_job_refused(cells):
    """jobs/job-acme2/... must never pass as inside jobs/job-acme/ (separator-aware check)."""
    c = cells['acme']
    _write(c['root'] / 'jobs' / 'job-acme2' / 'files' / 'x.pdf', PDF)
    _make_job(c['root'], 'acme', 'job-acme', [{'name': 'x.pdf', 'rel_path': 'jobs/job-acme2/files/x.pdf'}])
    _refused(c, 'job-acme', 'previous_file_outside')
    _make_job(c['root'], 'acme', 'job-acme', [
        {'name': 'x.pdf', 'rel_path': 'openvoiceui/db/takeoff/jobs/job-acme2/files/x.pdf'}])
    _refused(c, 'job-acme', 'previous_file_outside')


@pytest.mark.parametrize('rel', [
    'openclaw/workspace/business/plan.pdf',   # other tenant-root areas are never a source
    'openvoiceui/canvas-pages/plan.pdf',
    'openvoiceui/uploads',                    # the dir itself
    'requests/x.pdf',                         # takeoff root outside jobs/
])
def test_previous_other_areas_refused(cells, rel):
    c = cells['acme']
    _write(c['base'] / 'openclaw' / 'workspace' / 'business' / 'plan.pdf', PDF)
    _make_job(c['root'], 'acme', 'old-area-20261125', [{'name': 'plan.pdf', 'rel_path': rel}])
    _refused(c, 'old-area-20261125', 'previous_file_outside')


def test_previous_uploads_unavailable_refused(cells):
    c = cells['acme']
    _write(c['uploads'] / 'estimates' / 'p.pdf', PDF)
    _make_job(c['root'], 'acme', 'old-noup-20261125', [
        {'name': 'p.pdf', 'rel_path': 'openvoiceui/uploads/estimates/p.pdf'}])
    with pytest.raises(_takeoff.TakeoffError) as ei:
        _takeoff.start_job(c['root'], 'acme', 'old-noup-20261125', payload={'owner_words': WORDS},
                           author='o', lane_paused=True, uploads_root=None)
    assert ei.value.code == 'previous_file_outside'


def test_previous_job_of_other_tenant_refused(cells):
    c = cells['acme']
    _write(c['uploads'] / 'estimates' / 'p.pdf', PDF)
    jd = _make_job(c['root'], 'acme', 'old-other-20261125', [
        {'name': 'p.pdf', 'rel_path': 'openvoiceui/uploads/estimates/p.pdf'}])
    doc = json.loads((jd / 'public.json').read_text())
    doc['tenant'] = 'acme2'
    (jd / 'public.json').write_text(json.dumps(doc))
    with pytest.raises(_takeoff.TakeoffError) as ei:
        _start(c, 'old-other-20261125')
    assert ei.value.code == 'tenant_mismatch'


# ---------------------------------------------------------------- non-previous unchanged


def test_non_previous_job_still_needs_uploaded_manifest(cells):
    c = cells['acme']
    _write(c['uploads'] / 'estimates' / 'p.pdf', PDF)
    _make_job(c['root'], 'acme', 'draft-job-20261125', [
        {'name': 'p.pdf', 'rel_path': 'openvoiceui/uploads/estimates/p.pdf'}], status='queued')
    with pytest.raises(_takeoff.TakeoffError) as ei:
        _start(c, 'draft-job-20261125')
    assert ei.value.code == 'no_files_uploaded'
    assert not (c['root'] / 'jobs' / 'draft-job-20261125' / 'files' / 'manifest.json').exists()


def test_previous_with_existing_manifest_uses_manifest(cells):
    c = cells['acme']
    job = 'old-man-20261125'
    jd = _make_job(c['root'], 'acme', job, [{'name': 'gone.pdf', 'rel_path': 'openvoiceui/uploads/gone.pdf'}])
    _write(jd / 'files' / 'up.pdf', PDF)
    (jd / 'files' / 'manifest.json').write_text(json.dumps({'tenant': 'acme', 'job': job, 'files': [
        {'name': 'up.pdf', 'rel_path': f'jobs/{job}/files/up.pdf', 'sha256': _sha(PDF), 'bytes': len(PDF),
         'mime': 'application/pdf'}]}))
    data, rc = _start(c, job)
    assert rc == 202 and data['files'][0]['rel_path'] == f'jobs/{job}/files/up.pdf'
    assert 'source' not in json.loads((c['root'] / 'requests' / f'{job}.json').read_text())


# ---------------------------------------------------------------- through the HTTP route


def test_route_process_previous_job_from_uploads(world, tmp_path):
    a, b = world['a'], world['b']
    up_a = tmp_path / 'uploads-a'
    up_b = tmp_path / 'uploads-b'
    _write(up_a / 'estimates' / 'plan.pdf', PDF)
    _write(up_b / 'estimates' / 'theirs.pdf', PDF)
    a.app.config['TAKEOFF_UPLOADS_ROOT'] = str(up_a)
    root = a.db_dir / 'takeoff'
    _make_job(root, a.tenant, 'old-route-20261130', [
        {'name': 'plan.pdf', 'rel_path': 'openvoiceui/uploads/estimates/plan.pdf', 'kind': 'plan_set'},
        {'name': 'job record JOB-1', 'kind': 'job_record', 'record_id': 'JOB-1'}])
    r = a.owner('POST', f'{B}/takeoff/jobs/old-route-20261130/start', json={'owner_words': WORDS})
    assert r.status_code == 202, r.get_json()
    assert r.get_json()['files'][0]['sha256'] == _sha(PDF)
    # Listing the other tenant's file through a link is refused at the route too
    os.symlink(up_b / 'estimates' / 'theirs.pdf', up_a / 'estimates' / 'theirs.pdf')
    _make_job(root, a.tenant, 'old-route2-20261130', [
        {'name': 'theirs.pdf', 'rel_path': 'openvoiceui/uploads/estimates/theirs.pdf'}])
    r2 = a.owner('POST', f'{B}/takeoff/jobs/old-route2-20261130/start', json={'owner_words': WORDS})
    assert r2.status_code == 422 and r2.get_json()['error'] == 'previous_file_outside', r2.get_json()


def test_previous_symlink_refused_even_when_target_inside_cell(cells):
    """Links are refused as a policy, not only when they point outside."""
    c = cells['acme']
    real = _write(c['uploads'] / 'estimates' / 'real.pdf', PDF)
    os.symlink(real, c['uploads'] / 'estimates' / 'alias.pdf')
    _make_job(c['root'], 'acme', 'old-alias-20261125', [
        {'name': 'alias.pdf', 'rel_path': 'openvoiceui/uploads/estimates/alias.pdf'}])
    _refused(c, 'old-alias-20261125', 'previous_file_outside')


# ---------------------------------------------------------------- each guard layer on its own


@pytest.mark.parametrize('rel', ['a/../b.pdf', '../b.pdf', 'a/./b.pdf', 'a//b.pdf', '/abs/b.pdf', 'a\\b.pdf', ''])
def test_split_rel_refuses_dot_segments_and_absolute(rel):
    with pytest.raises(_takeoff.TakeoffError) as ei:
        _takeoff._split_prev_rel(rel, 'b.pdf')
    assert ei.value.code == 'previous_file_outside'


def test_resolve_inside_is_separator_aware(tmp_path):
    """A sibling dir sharing the base's name as a prefix (uploads2 vs uploads) is outside."""
    base = tmp_path / 'acme' / 'uploads'
    _write(tmp_path / 'acme' / 'uploads2' / 'x.pdf', PDF)
    base.mkdir(parents=True)
    with pytest.raises(_takeoff.TakeoffError) as ei:
        _takeoff._resolve_prev_inside(base, ['..', 'uploads2', 'x.pdf'], 'x.pdf')
    assert ei.value.code == 'previous_file_outside'


# ---------------------------------------------------------------- hardening: long names, total size cap

@pytest.mark.parametrize('shape', ['rel', 'name_only'])
def test_previous_overlong_name_component_is_422_not_500(cells, shape):
    c = cells['acme']
    long = 'a' * 300 + '.pdf'
    e = ({'name': long, 'rel_path': 'openvoiceui/uploads/estimates/' + long} if shape == 'rel'
         else {'name': long})
    _make_job(c['root'], 'acme', 'old-long-20261125', [e])
    _refused(c, 'old-long-20261125', 'previous_file_outside')


def test_previous_oserror_while_resolving_is_422(cells, monkeypatch):
    c = cells['acme']
    _write(c['uploads'] / 'estimates' / 'x.pdf', PDF)
    _make_job(c['root'], 'acme', 'old-oserr-20261125',
              [{'name': 'x.pdf', 'rel_path': 'openvoiceui/uploads/estimates/x.pdf'}])

    real_is_symlink = Path.is_symlink

    def boom(self):
        if self.name == 'x.pdf':
            raise OSError(36, 'File name too long')
        return real_is_symlink(self)
    monkeypatch.setattr(Path, 'is_symlink', boom)
    _refused(c, 'old-oserr-20261125', 'previous_file_missing')


def test_previous_total_size_cap_refused_before_any_hashing(cells, monkeypatch):
    c = cells['acme']
    _write(c['uploads'] / 'estimates' / 'a.pdf', PDF)
    _write(c['uploads'] / 'estimates' / 'b.pdf', PDF + b'b')
    monkeypatch.setattr(_takeoff, 'MAX_PREVIOUS_TOTAL_BYTES', len(PDF) + 1)

    def no_hash(*a, **k):
        raise AssertionError('hashed before the size cap was checked')
    monkeypatch.setattr(_takeoff, '_hash_previous_source', no_hash)
    _make_job(c['root'], 'acme', 'old-cap-20261125', [
        {'name': 'a.pdf', 'rel_path': 'openvoiceui/uploads/estimates/a.pdf'},
        {'name': 'b.pdf', 'rel_path': 'openvoiceui/uploads/estimates/b.pdf'}])
    _refused(c, 'old-cap-20261125', 'previous_files_too_large')


def test_route_overlong_name_is_422(world, tmp_path):
    a = world['a']
    up = tmp_path / 'uploads-a'
    (up / 'estimates').mkdir(parents=True)
    a.app.config['TAKEOFF_UPLOADS_ROOT'] = str(up)
    a.app.config['PROPAGATE_EXCEPTIONS'] = False
    a.app.testing = False
    long = 'a' * 300 + '.pdf'
    _make_job(a.db_dir / 'takeoff', a.tenant, 'old-rlong-20261130',
              [{'name': long, 'rel_path': 'openvoiceui/uploads/estimates/' + long}])
    r = a.owner('POST', f'{B}/takeoff/jobs/old-rlong-20261130/start', json={'owner_words': WORDS})
    assert r.status_code == 422, r.data[:200]
    assert r.get_json()['error'] == 'previous_file_outside'

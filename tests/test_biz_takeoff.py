"""Tests for P2 per-tenant Takeoff API (/api/biz/v1/takeoff/..., routes/biz_takeoff.py, services/biz/takeoff.py).

Implements the P2 named acceptance tests from docs/jambot/jamdash-takeoff-contract.md (P0 rev4):
  * test_takeoff_two_tenant_projection_isolation
  * test_takeoff_no_dollar_figures_in_brief_or_projection_and_no_inline_quote
  * test_takeoff_live_mode_never_falls_back_to_fixtures_and_all_fixtures_marked_test_data
  * test_takeoff_agent_entered_state_unconfirmed_until_owner_confirms
Plus positive + negative controls for every P2 route:
  - GET /jobs, GET /jobs/<job>, GET /jobs/<job>/rev/<rev> (409 on revision_hash mismatch + additive viewer),
  - GET /jobs/<job>/rev/<rev>/proof/<proof_id> (authenticated, nosniff, sandbox CSP, traversal/symlink refused),
  - GET /jobs/<job>/model (same-origin GLB stream),
  - GET /jobs/<job>/brief (bound to revision_hash + active_session_hash),
  - GET /jobs/<job>/status (owner-facing status vocabulary, zero 'foggy' leak, honest 'unknown' -> 'Checking'),
  - GET/POST /view-state (sha256 filename never raw session ID, agent RO vs 403 on POST),
  - GET/POST /jobs/<job>/state (R1 provenance, agent key 403, never mutates public/detail numbers),
  - Generalised per-tenant .api-usage.jsonl metering (ok + denied rows, zero secrets/PII).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests.test_biz_feed import B, KEY, OWNER, world, clerk, platform  # noqa: F401

HASH_A1 = 'a' * 64
HASH_A2 = 'b' * 64
HASH_B1 = 'c' * 64
PNG_BYTES = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde'
GLB_BYTES = b'glTF\x02\x00\x00\x00\x14\x00\x00\x00\x00\x00\x00\x00JSON'


def _seed_job(
    db_dir: Path,
    tenant: str,
    job_id: str,
    *,
    rev: str = 'rev-2',
    rev_hash: str = HASH_A2,
    status: str = 'foggy',
    extra_detail: dict | None = None,
    extra_public: dict | None = None,
    extra_brief: dict | None = None,
    with_proof: bool = True,
    with_model: bool = True,
) -> Path:
    root = db_dir / 'takeoff'
    rev_dir = root / 'jobs' / job_id / rev
    (rev_dir / 'proofs').mkdir(parents=True, exist_ok=True)

    index_path = root / 'index.json'
    if index_path.exists():
        idx = json.loads(index_path.read_text(encoding='utf-8'))
    else:
        idx = {
            'schema_version': 'jamdash_takeoff_index_v1',
            'tenant': tenant,
            'generated_at': '2026-12-12T00:00:00Z',
            'lane_paused': False,
            'is_sample_fixture': False,
            'jobs': [],
        }
    idx['jobs'] = [r for r in idx['jobs'] if r.get('job') != job_id]
    idx['jobs'].append({
        'tenant': tenant,
        'job': job_id,
        'title': f'Job {job_id}',
        'created': '2026-12-11T12:00:00Z',
        'updated': '2026-12-12T00:00:00Z',
        'status': status,
        'next_step_plain': 'Review the highlighted wall area.',
        'rev': rev,
        'revision_hash': rev_hash,
        'parent_revision_hashes': [HASH_A1],
        'trust_summary': {'verified': 1, 'needs_review': 1, 'total': 2},
        'test_data': False,
    })
    index_path.write_text(json.dumps(idx, indent=1), encoding='utf-8')

    pub = {
        'schema_version': 'jamdash_takeoff_public_v1',
        'tenant': tenant,
        'job': job_id,
        'title': f'Job {job_id}',
        'created': '2026-12-11T12:00:00Z',
        'updated': '2026-12-12T00:00:00Z',
        'status': status,
        'next_step_plain': 'Review the highlighted wall area.',
        'rev': rev,
        'revision_hash': rev_hash,
        'parent_revision_hashes': [HASH_A1],
        'revisions': [
            {'rev': 'rev-1', 'revision_hash': HASH_A1},
            {'rev': rev, 'revision_hash': rev_hash},
        ],
        'stages': [{'name': 'scale_lock', 'state': 'done'}, {'name': 'review', 'state': 'active'}],
        'viewer_canvas_id': 'takeoff-viewer',
        'questions': [{'id': 'q-wall-height', 'text': 'Confirm plate height on north wall.'}],
        'assumptions': [{'id': 'asm-1', 'text': '2x6 exterior framing'}],
        'options': [],
        'pending_changes': [],
        'feedback_items': [],
        'trust_summary': {'verified': 1, 'needs_review': 1, 'total': 2},
        'checks': [],
        'test_data': False,
    }
    if extra_public:
        pub.update(extra_public)
    (root / 'jobs' / job_id / 'public.json').write_text(json.dumps(pub, indent=1), encoding='utf-8')

    detail = {
        'schema_version': 'jamdash_takeoff_detail_v1',
        'tenant': tenant,
        'job': job_id,
        'rev': rev,
        'revision_hash': rev_hash,
        'band_source': 'takeoff_pkg.engine.calc:band',
        'items': [
            {
                'item_id': 'wall-ext-main',
                'label': 'Exterior walls — net area',
                'quantity': 2480,
                'unit': 'sq ft',
                'line_anchor': 'line-wall-ext-main',
                'aspects': [
                    {
                        'node_id': 'n-wall-ext-qty',
                        'aspect_group': 'qty',
                        'aspect_kind': 'wall_trace',
                        'confidence_pct': 94,
                        'band': 'green',
                        'confidence_basis': 'witness_agreement',
                        'mark_status': 'verified',
                        'verified_by': 'user_owner_a',
                        'verified_display': 'You',
                        'evidence': [
                            {
                                'proof_id': 'pf-a1-wall-ext',
                                'sheet_id': 'A1',
                                'page': 1,
                                'region': [112.0, 204.5, 488.0, 392.0],
                                'as_printed': 'EXT WALL PERIMETER 248 FT x 10 FT',
                            }
                        ],
                    }
                ],
            }
        ],
    }
    if extra_detail:
        detail.update(extra_detail)
    (rev_dir / 'detail.json').write_text(json.dumps(detail, indent=1), encoding='utf-8')

    brief = {
        'schema_version': 'jamdash_takeoff_brief_v1',
        'tenant': tenant,
        'job': job_id,
        'rev': rev,
        'revision_hash': rev_hash,
        'summary': 'Exterior walls 2480 sq ft net.',
        'items_needing_review': ['wall-ext-main'],
    }
    if extra_brief:
        brief.update(extra_brief)
    (rev_dir / 'brief.json').write_text(json.dumps(brief, indent=1), encoding='utf-8')

    if with_proof:
        (rev_dir / 'proofs' / 'pf-a1-wall-ext.png').write_bytes(PNG_BYTES)
    if with_model:
        (rev_dir / 'model.glb').write_bytes(GLB_BYTES)
    return root


def test_takeoff_live_mode_never_falls_back_to_fixtures_and_all_fixtures_marked_test_data(world):
    """G7: missing/empty takeoff folder returns clean empty live state (never silent fixture fallback)."""
    a = world['a']
    r = a.owner('GET', f'{B}/takeoff/jobs')
    assert r.status_code == 200
    body = r.get_json()
    assert body['tenant'] == 'tenant-a'
    assert body['is_sample_fixture'] is False
    assert body['jobs'] == []


def test_takeoff_two_tenant_projection_isolation(world, tmp_path):
    """Host 468: Tenant A can never read Tenant B jobs via params, headers, tampered projections, or symlinks."""
    a, b = world['a'], world['b']
    root_a = _seed_job(a.db_dir, 'tenant-a', 'alpha-shop-20261212', rev_hash=HASH_A2)
    root_b = _seed_job(b.db_dir, 'tenant-b', 'bravo-barn-20261212', rev_hash=HASH_B1)

    # Tenant A sees only alpha; Tenant B sees only bravo
    ra = a.owner('GET', f'{B}/takeoff/jobs')
    rb = b.owner('GET', f'{B}/takeoff/jobs')
    assert ra.status_code == 200 and [j['job'] for j in ra.get_json()['jobs']] == ['alpha-shop-20261212']
    assert rb.status_code == 200 and [j['job'] for j in rb.get_json()['jobs']] == ['bravo-barn-20261212']

    # Tenant A requesting Tenant B's job gets 404
    assert a.owner('GET', f'{B}/takeoff/jobs/bravo-barn-20261212').status_code == 404

    # Any tenant parameter (query, case-insensitive query, headers, JSON body) is refused 400
    assert a.owner('GET', f'{B}/takeoff/jobs?tenant=tenant-b').status_code == 400
    assert a.owner('GET', f'{B}/takeoff/jobs?TENANT=tenant-b').status_code == 400
    assert a.owner('GET', f'{B}/takeoff/jobs', headers={'X-Tenant': 'tenant-b'}).status_code == 400
    assert a.owner('GET', f'{B}/takeoff/jobs', headers={'X-Jambot-Tenant': 'tenant-b'}).status_code == 400
    assert a.owner('POST', f'{B}/takeoff/view-state', json={'tenant': 'tenant-b', 'job': 'alpha-shop-20261212'}).status_code == 400

    # Symlink inside Tenant A's takeoff folder pointing to Tenant B's job -> refused 403
    evil_link = root_a / 'jobs' / 'evil-link-job'
    evil_link.symlink_to(root_b / 'jobs' / 'bravo-barn-20261212')
    r_sym = a.owner('GET', f'{B}/takeoff/jobs/evil-link-job')
    assert r_sym.status_code == 403 and r_sym.get_json()['error'] == 'path_refused'

    # Symlink proof inside Tenant A pointing to Tenant B's proof -> refused 403
    proof_sym = root_a / 'jobs' / 'alpha-shop-20261212' / 'rev-2' / 'proofs' / 'stolen.png'
    proof_sym.symlink_to(root_b / 'jobs' / 'bravo-barn-20261212' / 'rev-2' / 'proofs' / 'pf-a1-wall-ext.png')
    r_psym = a.owner('GET', f'{B}/takeoff/jobs/alpha-shop-20261212/rev/rev-2/proof/stolen.png')
    assert r_psym.status_code == 403 and r_psym.get_json()['error'] == 'path_refused'

    # Tampered projection with tenant-b marker copied into Tenant A -> refused 403 tenant_mismatch
    tampered_dir = root_a / 'jobs' / 'copied-job-123'
    tampered_dir.mkdir(parents=True)
    (tampered_dir / 'public.json').write_text(
        (root_b / 'jobs' / 'bravo-barn-20261212' / 'public.json').read_text(encoding='utf-8'),
        encoding='utf-8',
    )
    r_tamper = a.owner('GET', f'{B}/takeoff/jobs/copied-job-123')
    assert r_tamper.status_code == 403 and r_tamper.get_json()['error'] == 'tenant_mismatch'


def test_takeoff_no_dollar_figures_in_brief_or_projection_and_no_inline_quote(world):
    """Host 468 / G10 / N6: Fail-closed price scrubber rejects price keys & '$' everywhere, allowlists quote_handoff_url."""
    a = world['a']

    # Clean job with allowlisted quote_handoff_url AND normal plan text like 'CAD 5 sheets' passes
    _seed_job(
        a.db_dir,
        'tenant-a',
        'clean-shop-1',
        extra_public={'quote_handoff_url': '/pages/quote.html?ref=abc', 'quote_engine_configured': True},
        extra_detail={'viewer': {'meta': {'title': 'CAD 5 sheets architectural set'}, 'items': [{'qty': 2480}]}},
    )
    r_ok = a.owner('GET', f'{B}/takeoff/jobs/clean-shop-1')
    assert r_ok.status_code == 200 and r_ok.get_json()['quote_handoff_url'] == '/pages/quote.html?ref=abc'
    r_det = a.owner('GET', f'{B}/takeoff/jobs/clean-shop-1/rev/rev-2')
    assert r_det.status_code == 200 and r_det.get_json()['viewer']['meta']['title'] == 'CAD 5 sheets architectural set'

    # Currency-formatted CAD/USD amount in brief -> 422 price_content_refused
    _seed_job(a.db_dir, 'tenant-a', 'bad-cad-1', extra_brief={'summary': 'Budget CAD 1,200.00 total'})
    r_bc = a.owner('GET', f'{B}/takeoff/jobs/bad-cad-1/brief')
    assert r_bc.status_code == 422 and r_bc.get_json()['error'] == 'price_content_refused'

    # Dollar sign in brief -> 422 price_content_refused
    _seed_job(a.db_dir, 'tenant-a', 'bad-brief-1', extra_brief={'summary': 'Estimated $12,400 for foam'})
    r_bb = a.owner('GET', f'{B}/takeoff/jobs/bad-brief-1/brief')
    assert r_bb.status_code == 422 and r_bb.get_json()['error'] == 'price_content_refused'

    # Pricing key inside additive viewer section of detail.json -> 422 price_content_refused
    _seed_job(a.db_dir, 'tenant-a', 'bad-viewer-1', extra_detail={'viewer': {'lines': [{'unit_price': 4.5}]}})
    r_bv = a.owner('GET', f'{B}/takeoff/jobs/bad-viewer-1/rev/rev-2')
    assert r_bv.status_code == 422 and r_bv.get_json()['error'] == 'price_content_refused'

    # Dollar figure in POST /state -> 422 price_content_refused
    r_st = a.owner('POST', f'{B}/takeoff/jobs/clean-shop-1/state', json={
        'kind': 'answer',
        'target_id': 'q-wall-height',
        'value': '$500 extra',
        'via': 'touch',
    })
    assert r_st.status_code == 422 and r_st.get_json()['error'] == 'price_content_refused'


def test_takeoff_read_routes_status_mapping_hash_409_proof_and_model(world):
    """Verifies status vocabulary (no 'foggy'), 409 revision_hash_mismatch, proof/model headers, and agent RO."""
    a = world['a']
    root = _seed_job(a.db_dir, 'tenant-a', 'smith-shop-20261212', rev='rev-2', rev_hash=HASH_A2, status='foggy')
    # Also seed feedback-status.json
    (root / 'jobs' / 'smith-shop-20261212' / 'feedback-status.json').write_text(json.dumps({
        'tenant': 'tenant-a',
        'feedback_items': [{'id': 'fb-1', 'status': 'applied', 'applied_in_rev': 'rev-2'}],
    }), encoding='utf-8')

    # List & Get map 'foggy' -> 'needs_review' / 'Needs review' (never leaks 'foggy')
    r_list = a.agent('GET', f'{B}/takeoff/jobs')
    assert r_list.status_code == 200
    row = r_list.get_json()['jobs'][0]
    assert row['status'] == 'needs_review' and row['status_label'] == 'Needs review'
    assert 'foggy' not in json.dumps(r_list.get_json()).lower()

    r_get = a.agent('GET', f'{B}/takeoff/jobs/smith-shop-20261212')
    assert r_get.status_code == 200
    gbody = r_get.get_json()
    assert gbody['status'] == 'needs_review'
    assert gbody['feedback_items'] == [{'id': 'fb-1', 'status': 'applied', 'applied_in_rev': 'rev-2'}]

    # Status route returns lightweight stages + status
    r_st = a.agent('GET', f'{B}/takeoff/jobs/smith-shop-20261212/status')
    assert r_st.status_code == 200
    assert r_st.get_json()['status'] == 'needs_review'
    assert len(r_st.get_json()['stages']) == 2

    # Unknown lane state degrades honestly to 'unknown' / 'Checking'
    _seed_job(a.db_dir, 'tenant-a', 'unknown-state-job', status='mystery_internal_phase')
    r_unk = a.owner('GET', f'{B}/takeoff/jobs/unknown-state-job/status')
    assert r_unk.status_code == 200
    assert r_unk.get_json()['status'] == 'unknown' and r_unk.get_json()['status_label'] == 'Checking'

    # Rev detail works with both /rev/rev-2 and /rev/2
    assert a.owner('GET', f'{B}/takeoff/jobs/smith-shop-20261212/rev/rev-2').status_code == 200
    assert a.agent('GET', f'{B}/takeoff/jobs/smith-shop-20261212/rev/2').status_code == 200

    # Expected hash mismatch -> 409 revision_hash_mismatch
    r_409_hdr = a.owner('GET', f'{B}/takeoff/jobs/smith-shop-20261212/rev/rev-2?expected_revision_hash={HASH_A1}')
    assert r_409_hdr.status_code == 409 and r_409_hdr.get_json()['error'] == 'revision_hash_mismatch'

    # Proof crop (stem and .png) streams with nosniff + private, no-store + sandbox CSP
    for pid in ('pf-a1-wall-ext', 'pf-a1-wall-ext.png'):
        rp = a.agent('GET', f'{B}/takeoff/jobs/smith-shop-20261212/rev/rev-2/proof/{pid}')
        assert rp.status_code == 200
        assert rp.data == PNG_BYTES
        assert rp.mimetype == 'image/png'
        assert rp.headers['X-Content-Type-Options'] == 'nosniff'
        assert 'no-store' in rp.headers['Cache-Control']
        assert 'sandbox' in rp.headers['Content-Security-Policy']

    # Proof path traversal / bad proof_id refused
    assert a.owner('GET', f'{B}/takeoff/jobs/smith-shop-20261212/rev/rev-2/proof/..bad').status_code == 400
    assert a.owner('GET', f'{B}/takeoff/jobs/smith-shop-20261212/rev/rev-2/proof/nonexistent').status_code == 404

    # 3D GLB model streams with model/gltf-binary + nosniff
    rm = a.owner('GET', f'{B}/takeoff/jobs/smith-shop-20261212/model')
    assert rm.status_code == 200 and rm.data == GLB_BYTES
    assert rm.mimetype == 'model/gltf-binary'
    assert rm.headers['X-Content-Type-Options'] == 'nosniff'

    # Multi-tier hash mismatch between public.json and detail.json -> 409
    det_p = root / 'jobs' / 'smith-shop-20261212' / 'rev-2' / 'detail.json'
    det = json.loads(det_p.read_text(encoding='utf-8'))
    det['revision_hash'] = HASH_A1
    det_p.write_text(json.dumps(det), encoding='utf-8')
    r_409_tier = a.owner('GET', f'{B}/takeoff/jobs/smith-shop-20261212/rev/rev-2')
    assert r_409_tier.status_code == 409 and r_409_tier.get_json()['error'] == 'revision_hash_mismatch'


def test_takeoff_view_state_and_brief_active_session_binding(world):
    """G6/N5: view-state filenames are sha256 hashes (never raw session IDs); agent RO reads active session; agent POST -> 403."""
    a = world['a']
    root = _seed_job(a.db_dir, 'tenant-a', 'view-job-01', rev_hash=HASH_A2)

    # Agent key cannot POST view-state (403 owner_only)
    r_agent_post = a.agent('POST', f'{B}/takeoff/view-state', json={'job': 'view-job-01'})
    assert r_agent_post.status_code == 403 and r_agent_post.get_json()['error'] == 'owner_only'

    # Owner saves view-state with a sensitive raw session key AND additive `ui` object (<= 2 KB)
    raw_session_key = 'raw-secret-tab-id-999'
    r_post = a.owner('POST', f'{B}/takeoff/view-state', json={
        'job': 'view-job-01',
        'rev': 'rev-2',
        'revision_hash': HASH_A2,
        'item_id': 'wall-ext-main',
        'node_id': 'n-wall-ext-qty',
        'session_key': raw_session_key,
        'ui': {'theme': 'dark', 'trade': 'insulation', 'tab': 'viewer'},
        'last_action_result': {'action': 'takeoff.focus_line', 'ok': True},
    })
    assert r_post.status_code == 200
    assert r_post.get_json()['state']['ui']['theme'] == 'dark'
    # Oversize ui (> 2 KB) refused 422
    r_big_ui = a.owner('POST', f'{B}/takeoff/view-state', json={
        'job': 'view-job-01',
        'ui': {'blob': 'x' * 2500},
    })
    assert r_big_ui.status_code == 422 and r_big_ui.get_json()['error'] == 'ui_too_large'
    shash = r_post.get_json()['active_session_hash']
    assert len(shash) == 64

    # Verify filename on disk is 64-hex sha256, NEVER the raw session key or user ID
    vs_files = list((root / 'view-state').iterdir())
    assert [f.name for f in vs_files] == [f'{shash}.json']
    assert raw_session_key not in vs_files[0].name
    assert 'user_owner_a' not in vs_files[0].name

    # Agent RO reads active view-state + GET /brief binds active_session_hash
    r_vs = a.agent('GET', f'{B}/takeoff/view-state')
    assert r_vs.status_code == 200
    assert r_vs.get_json()['active_session_hash'] == shash
    assert r_vs.get_json()['state']['item_id'] == 'wall-ext-main'

    r_brief = a.agent('GET', f'{B}/takeoff/jobs/view-job-01/brief')
    assert r_brief.status_code == 200
    bbody = r_brief.get_json()
    assert bbody['revision_hash'] == HASH_A2
    assert bbody['active_session_hash'] == shash
    assert bbody['active_view_state']['item_id'] == 'wall-ext-main'


def test_takeoff_agent_entered_state_unconfirmed_until_owner_confirms(world):
    """R1: agent-entered state records via='agent'+agent_action_id, forced unconfirmed until owner confirms; agent key POST -> 403."""
    a = world['a']
    root = _seed_job(a.db_dir, 'tenant-a', 'state-job-01', rev_hash=HASH_A2)
    pub_before = (root / 'jobs' / 'state-job-01' / 'public.json').read_bytes()
    det_before = (root / 'jobs' / 'state-job-01' / 'rev-2' / 'detail.json').read_bytes()

    # Negative: agent key cannot POST state (403)
    assert a.agent('POST', f'{B}/takeoff/jobs/state-job-01/state', json={
        'kind': 'answer', 'target_id': 'q-wall-height', 'value': '10 ft', 'via': 'touch',
    }).status_code == 403

    # Negative: via='agent' without agent_action_id -> 422
    assert a.owner('POST', f'{B}/takeoff/jobs/state-job-01/state', json={
        'kind': 'answer', 'target_id': 'q-wall-height', 'value': '10 ft', 'via': 'agent',
    }).status_code == 422

    # Positive + R1 negative: via='agent' with no voice_turn_id (even trying to send confirmed=True!)
    # MUST be stored as confirmed=False, owner_answer_eligible=False, label='entered by your assistant, not confirmed'
    r_ag = a.owner('POST', f'{B}/takeoff/jobs/state-job-01/state', json={
        'kind': 'answer',
        'target_id': 'q-wall-height',
        'value': '10 ft',
        'via': 'agent',
        'agent_action_id': 'act-001',
        'confirmed': True,
        'revision_hash': HASH_A2,
    })
    assert r_ag.status_code == 201
    saved = r_ag.get_json()['saved']
    assert saved['via'] == 'agent'
    assert saved['agent_action_id'] == 'act-001'
    assert saved['voice_turn_id'] is None
    assert saved['confirmed'] is False
    assert saved['owner_answer_eligible'] is False
    assert saved['confirmation_label'] == 'entered by your assistant, not confirmed'

    # R1 negative (PR #706 review fix): via='agent' WITH a client-supplied voice_turn_id MUST STILL stay unconfirmed
    r_ag_v = a.owner('POST', f'{B}/takeoff/jobs/state-job-01/state', json={
        'kind': 'answer',
        'target_id': 'q-wall-height',
        'value': '10 ft',
        'via': 'agent',
        'agent_action_id': 'act-002',
        'voice_turn_id': 'made-up-by-agent',
        'revision_hash': HASH_A2,
    })
    assert r_ag_v.status_code == 201
    saved_av = r_ag_v.get_json()['saved']
    assert saved_av['confirmed'] is False
    assert saved_av['owner_answer_eligible'] is False
    assert saved_av['confirmation_label'] == 'entered by your assistant, not confirmed'

    # R1 negative (PR #706 review fix): via='voice' with unverified voice_turn_id MUST stay unconfirmed until P4 turn log exists
    r_voice = a.owner('POST', f'{B}/takeoff/jobs/state-job-01/state', json={
        'kind': 'answer',
        'target_id': 'q-wall-height',
        'value': '10 ft',
        'via': 'voice',
        'voice_turn_id': 'anything',
        'revision_hash': HASH_A2,
    })
    assert r_voice.status_code == 201
    saved_v = r_voice.get_json()['saved']
    assert saved_v['confirmed'] is False
    assert saved_v['owner_answer_eligible'] is False
    assert saved_v['confirmation_label'] == 'voice turn not server-verified yet'

    # Positive: direct touch confirmation records confirmed=True, owner_answer_eligible=True
    r_touch = a.owner('POST', f'{B}/takeoff/jobs/state-job-01/state', json={
        'kind': 'answer',
        'target_id': 'q-wall-height',
        'value': '10 ft',
        'via': 'touch',
        'revision_hash': HASH_A2,
    })
    assert r_touch.status_code == 201
    saved_t = r_touch.get_json()['saved']
    assert saved_t['via'] == 'touch'
    assert saved_t['confirmed'] is True
    assert saved_t['owner_answer_eligible'] is True
    assert saved_t['confirmation_label'] is None

    # public.json and detail.json were NEVER mutated in place
    assert (root / 'jobs' / 'state-job-01' / 'public.json').read_bytes() == pub_before
    assert (root / 'jobs' / 'state-job-01' / 'rev-2' / 'detail.json').read_bytes() == det_before


def test_takeoff_per_tenant_metering_records_ok_and_denied_without_secrets(world, tmp_path):
    """Generalised metering writes ok & denied rows to .api-usage.jsonl with zero secrets/PII."""
    a = world['a']
    usage_log = tmp_path / 'tenant-a-usage.jsonl'
    a.app.config['TAKEOFF_USAGE_LOG'] = str(usage_log)
    _seed_job(a.db_dir, 'tenant-a', 'meter-job-01', rev_hash=HASH_A2)

    assert a.owner('GET', f'{B}/takeoff/jobs').status_code == 200
    assert a.agent('POST', f'{B}/takeoff/view-state', json={'job': 'meter-job-01'}).status_code == 403
    assert a.owner('GET', f'{B}/takeoff/jobs?tenant=tenant-b').status_code == 400

    rows = [json.loads(line) for line in usage_log.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(rows) >= 3
    assert all(r['api'] == 'takeoff' for r in rows)
    outcomes = [(r['outcome'], r['rc']) for r in rows]
    assert ('ok', 200) in outcomes
    assert ('denied', 403) in outcomes
    assert ('denied', 400) in outcomes
    raw_text = usage_log.read_text(encoding='utf-8')
    assert 'agent-key-tenant-a' not in raw_text
    assert 'Bearer ' not in raw_text


def test_takeoff_auth_gates_and_historical_revision_consistency(world):
    """Unauthenticated -> 401, wrong agent key -> 403, cross-tenant Clerk JWT -> 403; historical rev hash verified."""
    a, b = world['a'], world['b']
    root = _seed_job(a.db_dir, 'tenant-a', 'hist-job-01', rev='rev-2', rev_hash=HASH_A2)

    # Seed rev-1 historical detail matching public.json.revisions[0] (HASH_A1)
    rev1_dir = root / 'jobs' / 'hist-job-01' / 'rev-1'
    rev1_dir.mkdir(parents=True, exist_ok=True)
    (rev1_dir / 'detail.json').write_text(json.dumps({
        'schema_version': 'jamdash_takeoff_detail_v1',
        'tenant': 'tenant-a',
        'job': 'hist-job-01',
        'rev': 'rev-1',
        'revision_hash': HASH_A1,
        'items': [],
    }), encoding='utf-8')

    # Unauthenticated request -> 401
    r_unauth = a.call('GET', f'{B}/takeoff/jobs')
    assert r_unauth.status_code == 401

    # Wrong agent key (Tenant B's key presented to Tenant A) -> 403
    r_bad_key = a.call('GET', f'{B}/takeoff/jobs', agent_key=KEY['tenant-b'])
    assert r_bad_key.status_code == 403

    # Cross-tenant Clerk JWT (Tenant B's owner token presented to Tenant A) -> 403
    r_cross_jwt = a.call('GET', f'{B}/takeoff/jobs', as_user=OWNER['tenant-b'])
    assert r_cross_jwt.status_code == 403

    # Historical revision matching declared hash succeeds
    r_h1 = a.owner('GET', f'{B}/takeoff/jobs/hist-job-01/rev/rev-1')
    assert r_h1.status_code == 200 and r_h1.get_json()['revision_hash'] == HASH_A1

    # Historical revision with drifted hash -> 409 revision_hash_mismatch
    (rev1_dir / 'detail.json').write_text(json.dumps({
        'schema_version': 'jamdash_takeoff_detail_v1',
        'tenant': 'tenant-a',
        'job': 'hist-job-01',
        'rev': 'rev-1',
        'revision_hash': HASH_B1,
        'items': [],
    }), encoding='utf-8')
    r_h1_bad = a.owner('GET', f'{B}/takeoff/jobs/hist-job-01/rev/rev-1')
    assert r_h1_bad.status_code == 409 and r_h1_bad.get_json()['error'] == 'revision_hash_mismatch'


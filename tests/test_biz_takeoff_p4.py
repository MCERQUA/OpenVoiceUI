"""Tests for P4 takeoff API routes: sheet renders, calibration/measurement state,
proposals, server-stamped human-only marks + voice confirmation state machine,
feedback closure, and two-step quote handoff (Contract §4.4, §5, §5.2)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from tests.test_biz_feed import B, OWNER, world, clerk, platform  # noqa: F401
from tests.test_biz_takeoff import HASH_A2, PNG_BYTES, _seed_job

SAME_ORIGIN_MARK_HEADERS = {
    'Sec-Fetch-Site': 'same-origin',
    'Referer': 'https://test-dev.jam-bot.com/takeoff/?job=shop-p4',
}


def _seed_p4_job(db_dir: Path, tenant: str, job_id: str = 'shop-p4') -> Path:
    root = _seed_job(
        db_dir,
        tenant,
        job_id,
        rev='rev-2',
        rev_hash=HASH_A2,
        status='needs_review',
        extra_detail={
            'items': [
                {
                    'item_id': 'wall-ext-main',
                    'label': 'Exterior walls',
                    'quantity': 2480.0,
                    'unit': 'sq ft',
                    'line_anchor': 'line-wall-ext-main',
                    'what': {
                        'surface_kind': 'wall',
                        'assembly': '2x6 stud wall',
                        'material': 'closed_cell',
                        'thickness_in': 2.0,
                        'thickness_status': 'specified',
                        'r_value': 14,
                    },
                    'aspects': [
                        {
                            'node_id': 'n-wall-qty',
                            'aspect_group': 'qty',
                            'aspect_kind': 'wall_trace',
                            'confidence_pct': 92,
                            'band': 'green',
                            'confidence_basis': 'witness_agreement',
                            'mark_status': None,
                            'verified_by': None,
                            'verified_display': None,
                            'evidence': [],
                        },
                    ],
                },
                {
                    'item_id': 'roof-deck-main',
                    'label': 'Main roof deck',
                    'quantity': 1900.0,
                    'unit': 'sq ft',
                    'line_anchor': 'line-roof-deck-main',
                    'what': {
                        'surface_kind': 'roof',
                        'assembly': 'Roof deck',
                        'material': 'open_cell',
                        'thickness_in': None,
                        'thickness_status': 'pending',
                        'r_value': None,
                    },
                    'aspects': [
                        {
                            'node_id': 'n-roof-qty',
                            'aspect_group': 'qty',
                            'aspect_kind': 'pitch',
                            'confidence_pct': 45,
                            'band': 'red',
                            'confidence_basis': 'self_reported',
                            'mark_status': None,
                            'verified_by': None,
                            'verified_display': None,
                            'evidence': [],
                        },
                    ],
                },
            ],
            'pending': [
                {'item_id': 'attic-lid', 'label': 'Attic lid', 'reason': 'Waiting on owner thickness choice'},
            ],
            'sheets': [
                {
                    'sheet_id': 'A1.1',
                    'page': 1,
                    'title': 'Floor Plan',
                    'image_id': 'A1.1.png',
                    'width_px': 2400,
                    'height_px': 1600,
                    'width_pt': 2592.0,
                    'height_pt': 1728.0,
                    'scale_locked': True,
                    'scale_pt_per_ft': 9.0,
                    'scale_note': '1/8"=1\'-0"',
                },
            ],
        },
    )
    sheets_dir = root / 'jobs' / job_id / 'rev-2' / 'sheets'
    sheets_dir.mkdir(parents=True, exist_ok=True)
    (sheets_dir / 'A1.1.png').write_bytes(PNG_BYTES)
    return root


def test_takeoff_sheet_route_positive_and_negatives(world, tmp_path):
    a, b = world['a'], world['b']
    root_a = _seed_p4_job(a.db_dir, 'tenant-a', 'shop-sheet')
    _seed_p4_job(b.db_dir, 'tenant-b', 'bravo-sheet')

    outside = tmp_path / 'escape.png'
    outside.write_bytes(PNG_BYTES)
    (root_a / 'jobs' / 'shop-sheet' / 'rev-2' / 'sheets' / 'sym.png').symlink_to(outside)

    # Positive: authenticated plan sheet PNG streams cleanly with sandbox CSP
    r = a.owner('GET', f'{B}/takeoff/jobs/shop-sheet/rev/rev-2/sheet/A1.1.png')
    assert r.status_code == 200
    assert r.data == PNG_BYTES
    assert r.headers['X-Content-Type-Options'] == 'nosniff'
    assert 'no-store' in r.headers['Cache-Control']
    assert 'sandbox' in r.headers['Content-Security-Policy']

    # Positive: extensionless fallback resolves A1.1 -> A1.1.png
    assert a.owner('GET', f'{B}/takeoff/jobs/shop-sheet/rev/rev-2/sheet/A1.1').status_code == 200

    # Agent key can read sheet images RO
    assert a.agent('GET', f'{B}/takeoff/jobs/shop-sheet/rev/rev-2/sheet/A1.1.png').status_code == 200

    # Negatives: other-tenant job -> 404, symlink -> 403, unsupported ext -> 400, missing -> 404, tenant param -> 400
    assert a.owner('GET', f'{B}/takeoff/jobs/bravo-sheet/rev/rev-2/sheet/A1.1.png').status_code == 404
    assert a.owner('GET', f'{B}/takeoff/jobs/shop-sheet/rev/rev-2/sheet/sym.png').status_code == 403
    assert a.owner('GET', f'{B}/takeoff/jobs/shop-sheet/rev/rev-2/sheet/A1.1.svg').status_code == 400
    assert a.owner('GET', f'{B}/takeoff/jobs/shop-sheet/rev/rev-2/sheet/missing.png').status_code == 404
    assert a.owner('GET', f'{B}/takeoff/jobs/shop-sheet/rev/rev-2/sheet/A1.1.png?tenant=tenant-b').status_code == 400


def test_takeoff_state_calibration_and_measurement_persistence(world):
    a = world['a']
    _seed_p4_job(a.db_dir, 'tenant-a', 'shop-meas')

    # Save 2-point calibration for sheet A1.1
    r_cal = a.owner('POST', f'{B}/takeoff/jobs/shop-meas/state', json={
        'kind': 'calibration',
        'target_id': 'A1.1',
        'value': {'sheet_id': 'A1.1', 'p1': [100, 200], 'p2': [820, 200], 'feet': 60.0, 'px_per_ft': 12.0},
        'via': 'touch',
        'revision_hash': HASH_A2,
    })
    assert r_cal.status_code == 201
    assert 'A1.1' in r_cal.get_json()['state']['calibrations']

    # Save linear measurement on A1.1
    r_m = a.owner('POST', f'{B}/takeoff/jobs/shop-meas/state', json={
        'kind': 'measurement',
        'target_id': 'm-south-wall',
        'value': {'sheet_id': 'A1.1', 'mode': 'line', 'points': [[100, 300], [460, 300]], 'ft': 30.0, 'label': 'South wall'},
        'via': 'touch',
        'revision_hash': HASH_A2,
    })
    assert r_m.status_code == 201
    st = a.owner('GET', f'{B}/takeoff/jobs/shop-meas/state').get_json()
    assert len(st['measurements']) == 1
    assert st['calibrations']['A1.1']['value']['px_per_ft'] == 12.0

    # Negative: agent key cannot write calibration/measurement
    assert a.agent('POST', f'{B}/takeoff/jobs/shop-meas/state', json={
        'kind': 'measurement', 'target_id': 'm-2', 'value': {'ft': 10}, 'via': 'touch',
    }).status_code == 403

    # Negative: dollar sign in measurement note is rejected 422
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-meas/state', json={
        'kind': 'measurement', 'target_id': 'm-price', 'value': {'ft': 10}, 'note': '$1,200 estimate', 'via': 'touch',
    }).status_code == 422

    # Negative: stale revision_hash rejected 409
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-meas/state', json={
        'kind': 'measurement', 'target_id': 'm-stale', 'value': {'ft': 10}, 'via': 'touch', 'revision_hash': 'f' * 64,
    }).status_code == 409


def test_takeoff_voice_mark_confirmation_state_machine(world):
    """Named acceptance test (Contract §1.5 #5): touch + voice proposal/confirm positive & negatives."""
    a = world['a']
    _seed_p4_job(a.db_dir, 'tenant-a', 'shop-marks')

    # Record view-state first so mark captures view_state_snapshot (R2b)
    a.owner('POST', f'{B}/takeoff/view-state', json={
        'job': 'shop-marks', 'rev': 'rev-2', 'item_id': 'wall-ext-main', 'node_id': 'n-wall-qty',
    })

    # Negative: agent key ALWAYS gets 403 on marks and proposals
    touch_body = {
        'item_id': 'wall-ext-main', 'node_id': 'n-wall-qty', 'aspect_group': 'qty',
        'aspect_kind': 'wall_trace', 'predicted_confidence': 92, 'user_verdict': 'verified',
        'via': 'touch', 'revision_hash': HASH_A2,
    }
    assert a.agent(
        'POST', f'{B}/takeoff/jobs/shop-marks/marks', json=touch_body, headers=SAME_ORIGIN_MARK_HEADERS,
    ).status_code == 403

    # Negative: missing Sec-Fetch-Site or wrong Referer gets 403
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-marks/marks', json=touch_body).status_code == 403
    assert a.owner(
        'POST', f'{B}/takeoff/jobs/shop-marks/marks', json=touch_body,
        headers={'Sec-Fetch-Site': 'same-origin', 'Referer': 'https://test-dev.jam-bot.com/pages/evil.html'},
    ).status_code == 403

    # Negative: author_email refused (G14); overridden missing corrected_value refused; bad aspect_group refused
    assert a.owner(
        'POST', f'{B}/takeoff/jobs/shop-marks/marks', json={**touch_body, 'author_email': 'x@example.com'},
        headers=SAME_ORIGIN_MARK_HEADERS,
    ).status_code == 422
    assert a.owner(
        'POST', f'{B}/takeoff/jobs/shop-marks/marks', json={**touch_body, 'user_verdict': 'overridden'},
        headers=SAME_ORIGIN_MARK_HEADERS,
    ).status_code == 422
    assert a.owner(
        'POST', f'{B}/takeoff/jobs/shop-marks/marks', json={**touch_body, 'aspect_group': 'bogus'},
        headers=SAME_ORIGIN_MARK_HEADERS,
    ).status_code == 422

    # Positive: touch mark saves server-stamped row with referrer_page + view_state_snapshot
    r_touch = a.owner(
        'POST', f'{B}/takeoff/jobs/shop-marks/marks', json=touch_body, headers=SAME_ORIGIN_MARK_HEADERS,
    )
    assert r_touch.status_code == 201
    mk = r_touch.get_json()['mark']
    assert mk['author'] == OWNER['tenant-a']
    assert 'author_email' not in mk
    assert mk['referrer_page'] == '/takeoff/'
    assert mk['view_state_snapshot']['item_id'] == 'wall-ext-main'

    # Propose #1, then propose #2 (batch of 2 items) -> #2 replaces #1 (R4)
    p1 = a.owner('POST', f'{B}/takeoff/jobs/shop-marks/proposals', json={
        'revision_hash': HASH_A2,
        'items': [{'item_id': 'wall-ext-main', 'node_id': 'n-wall-qty', 'aspect_group': 'qty',
                   'aspect_kind': 'wall_trace', 'proposed_verdict': 'verified'}],
    })
    assert p1.status_code == 201 and p1.get_json()['replaced_previous'] is False
    p1_id = p1.get_json()['proposal']['proposal_id']

    p2 = a.owner('POST', f'{B}/takeoff/jobs/shop-marks/proposals', json={
        'revision_hash': HASH_A2,
        'items': [
            {'item_id': 'wall-ext-main', 'node_id': 'n-wall-qty', 'aspect_group': 'qty',
             'aspect_kind': 'wall_trace', 'proposed_verdict': 'verified', 'predicted_confidence': 92},
            {'item_id': 'roof-deck-main', 'node_id': 'n-roof-qty', 'aspect_group': 'qty',
             'aspect_kind': 'pitch', 'proposed_verdict': 'verified', 'predicted_confidence': 45},
        ],
    })
    assert p2.status_code == 201 and p2.get_json()['replaced_previous'] is True
    p2_doc = p2.get_json()['proposal']
    p2_id = p2_doc['proposal_id']
    shown_dt = datetime.fromisoformat(p2_doc['shown_at'].replace('Z', '+00:00'))
    after_iso = (shown_dt + timedelta(seconds=2)).isoformat().replace('+00:00', 'Z')
    before_iso = (shown_dt - timedelta(seconds=2)).isoformat().replace('+00:00', 'Z')

    # Negatives on spoken confirmation:
    # (1) Superseded proposal p1 rejected 409
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-marks/marks', json={
        'via': 'voice', 'proposal_id': p1_id, 'voice_turn_id': 'vt-1',
        'voice_turn_started_at': after_iso, 'utterance': 'confirm', 'revision_hash': HASH_A2,
    }, headers=SAME_ORIGIN_MARK_HEADERS).status_code == 409

    # (2) Substring utterance & "no" rejected 422 (R4 whole-utterance exact equality)
    for bad_utt in ('can you confirm that?', 'no', 'maybe confirm later', ''):
        assert a.owner('POST', f'{B}/takeoff/jobs/shop-marks/marks', json={
            'via': 'voice', 'proposal_id': p2_id, 'voice_turn_id': 'vt-bad',
            'voice_turn_started_at': after_iso, 'utterance': bad_utt, 'revision_hash': HASH_A2,
        }, headers=SAME_ORIGIN_MARK_HEADERS).status_code == 422

    # (3) Speech turn started BEFORE shown_at rejected 409
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-marks/marks', json={
        'via': 'voice', 'proposal_id': p2_id, 'voice_turn_id': 'vt-early',
        'voice_turn_started_at': before_iso, 'utterance': 'looks right', 'revision_hash': HASH_A2,
    }, headers=SAME_ORIGIN_MARK_HEADERS).status_code == 409

    # (4) Wrong revision_hash rejected 409
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-marks/marks', json={
        'via': 'voice', 'proposal_id': p2_id, 'voice_turn_id': 'vt-hash',
        'voice_turn_started_at': after_iso, 'utterance': 'looks right', 'revision_hash': 'f' * 64,
    }, headers=SAME_ORIGIN_MARK_HEADERS).status_code == 409

    # Positive: valid spoken batch confirmation commits BOTH marks and consumes vt-good
    r_v = a.owner('POST', f'{B}/takeoff/jobs/shop-marks/marks', json={
        'via': 'voice', 'proposal_id': p2_id, 'voice_turn_id': 'vt-good',
        'voice_turn_started_at': after_iso, 'utterance': 'Looks right.', 'revision_hash': HASH_A2,
    }, headers=SAME_ORIGIN_MARK_HEADERS)
    assert r_v.status_code == 201
    assert len(r_v.get_json()['saved']) == 2

    # Negative: reusing vt-good on a brand-new proposal rejected 409
    p3 = a.owner('POST', f'{B}/takeoff/jobs/shop-marks/proposals', json={
        'revision_hash': HASH_A2,
        'items': [{'item_id': 'wall-ext-main', 'node_id': 'n-wall-qty', 'aspect_group': 'qty',
                   'aspect_kind': 'wall_trace', 'proposed_verdict': 'flagged'}],
    }).get_json()['proposal']
    p3_after = (datetime.fromisoformat(p3['shown_at'].replace('Z', '+00:00')) + timedelta(seconds=1)).isoformat().replace('+00:00', 'Z')
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-marks/marks', json={
        'via': 'voice', 'proposal_id': p3['proposal_id'], 'voice_turn_id': 'vt-good',
        'voice_turn_started_at': p3_after, 'utterance': 'confirm', 'revision_hash': HASH_A2,
    }, headers=SAME_ORIGIN_MARK_HEADERS).status_code == 409

    # GET /marks lists all 3 rows and effective latest per aspect
    gm = a.owner('GET', f'{B}/takeoff/jobs/shop-marks/marks').get_json()
    assert len(gm['marks']) == 3
    assert 'roof-deck-main:n-roof-qty:qty' in gm['effective']


def test_takeoff_feedback_and_two_step_quote_handoff(world):
    a = world['a']
    _seed_p4_job(a.db_dir, 'tenant-a', 'shop-quote')

    # Feedback writes both state.json correction and feedback-status.json 'received'
    r_fb = a.owner('POST', f'{B}/takeoff/jobs/shop-quote/feedback', json={
        'item_id': 'roof-deck-main', 'aspect_group': 'qty', 'aspect_kind': 'pitch',
        'corrected_value': 2050, 'error_reason': 'pitch_read_6_12_not_4_12', 'via': 'touch',
    })
    assert r_fb.status_code == 201
    assert r_fb.get_json()['feedback']['status'] == 'received'
    job_doc = a.owner('GET', f'{B}/takeoff/jobs/shop-quote').get_json()
    assert len(job_doc['feedback_items']) == 1 and job_doc['feedback_items'][0]['status'] == 'received'

    # Quote handoff Step 1 when quoting is NOT configured -> plain copy, no confirm_token, no empty link
    a.app.config['TAKEOFF_QUOTE_ENGINE_CONFIGURED'] = False
    rp0 = a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/prepare', json={})
    assert rp0.status_code == 200
    d0 = rp0.get_json()
    assert d0['quote_engine_configured'] is False
    assert d0['confirm_token'] is None
    assert 'not set up' in d0['message'].lower()
    excl_ids = {e['item_id'] for e in d0['excluded']}
    assert 'roof-deck-main' in excl_ids and 'attic-lid' in excl_ids
    assert d0['included_item_ids'] == ['wall-ext-main']
    assert '$' not in json.dumps(d0)

    # Commit refused when quote engine unconfigured
    assert a.owner(
        'POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit',
        json={'confirm_token': 'qht-' + '1' * 32},
    ).status_code == 409

    # Quote handoff when configured: prepare -> commit once -> replay 409 / mismatch 409 / wrong session 403
    a.app.config['TAKEOFF_QUOTE_ENGINE_CONFIGURED'] = True
    rp1 = a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/prepare', json={'session_key': 'sess-1'})
    assert rp1.status_code == 200
    d1 = rp1.get_json()
    tok = d1['confirm_token']
    assert tok and tok.startswith('qht-')
    assert d1['included_item_ids'] == ['wall-ext-main']
    assert '$' not in json.dumps(d1)

    # Negative: wrong session_key gets 403
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit', json={
        'confirm_token': tok, 'session_key': 'sess-other', 'included_item_ids': ['wall-ext-main'],
    }).status_code == 403

    # Negative: altered included_item_ids gets 409
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit', json={
        'confirm_token': tok, 'session_key': 'sess-1', 'included_item_ids': ['wall-ext-main', 'roof-deck-main'],
    }).status_code == 409

    # Negative: agent key gets 403
    assert a.agent('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit', json={
        'confirm_token': tok, 'session_key': 'sess-1',
    }).status_code == 403

    # Positive: commit succeeds once and returns relative quote_handoff_url with zero dollar figures
    rc = a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit', json={
        'confirm_token': tok, 'session_key': 'sess-1',
        'revision_hash': HASH_A2, 'included_item_ids': ['wall-ext-main'],
    })
    assert rc.status_code == 200
    cd = rc.get_json()
    assert cd['ok'] is True
    assert cd['quote_handoff_url'].startswith('/hub/#/quotes?from_takeoff=shop-quote')
    assert '$' not in json.dumps(cd)

    # Negative: single-use replay returns 409
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit', json={
        'confirm_token': tok, 'session_key': 'sess-1',
    }).status_code == 409

    # Negative: price scrubber blocks any handler emitting a '$' in quote_handoff_url,
    # leaving ZERO new committed records on disk and keeping the confirm_token usable for retry.
    qh_dir = a.db_dir / 'takeoff' / 'quote-handoffs'
    committed_before = sorted(p.name for p in qh_dir.glob('*.committed.json'))
    a.app.config['TAKEOFF_QUOTE_HANDOFF_HANDLER'] = lambda doc: '/hub/#/quotes?total=$999'
    tok2 = a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/prepare', json={}).get_json()['confirm_token']
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit', json={'confirm_token': tok2}).status_code == 422
    assert sorted(p.name for p in qh_dir.glob('*.committed.json')) == committed_before

    # Negative: handler exception also leaves tok2 unconsumed and writes no committed record
    def _boom(_doc):
        raise RuntimeError('quote backend unreachable')
    a.app.config['TAKEOFF_QUOTE_HANDOFF_HANDLER'] = _boom
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit', json={'confirm_token': tok2}).status_code == 502
    assert sorted(p.name for p in qh_dir.glob('*.committed.json')) == committed_before

    # Positive: clean retry with the SAME tok2 succeeds 200, writes committed record, and burns tok2
    a.app.config.pop('TAKEOFF_QUOTE_HANDOFF_HANDLER', None)
    r_retry = a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit', json={'confirm_token': tok2})
    assert r_retry.status_code == 200 and r_retry.get_json()['ok'] is True
    assert len(list(qh_dir.glob('*.committed.json'))) == len(committed_before) + 1
    assert a.owner('POST', f'{B}/takeoff/jobs/shop-quote/quote-handoff/commit', json={'confirm_token': tok2}).status_code == 409

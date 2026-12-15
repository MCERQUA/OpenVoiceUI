#!/usr/bin/env python3
"""Deterministic Playwright end-to-end verification for the standalone Takeoff System (/takeoff/).

Supports two modes:
  1. --self-test: boots an in-process OpenVoiceUI Flask server against a temp takeoff root
     seeded with realistic non-zero measurements, a true 12 px/ft 1200x800 synthetic plan sheet
     (with a drawn 40x30 ft rectangle), proofs, revisions, and JamDash hub, then runs every
     positive and negative control in headless Chromium.
  2. Live tenant mode (for logged-in tenant acceptance):
       TAKEOFF_SESSION_COOKIE="<clerk __session JWT>" python3 tools/takeoff/verify_takeoff_e2e.py \
         --base-url https://acme.example.com --job sample-job-001 --out-dir /tmp/takeoff-proof

Every run writes screenshots (light + dark + plans-measured + mobile) and a JSON report with
PASS/FAIL per check. Never reads secret files; reads an optional session token ONLY from the
caller-chosen environment variable (--cookie-env).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _make_plan_png(width: int = 1200, height: int = 800) -> bytes:
    """Draw a crisp synthetic 12 px/ft floor plan with a 40x30 ft box (480x360 px)."""
    im = Image.new('RGB', (width, height), (250, 247, 242))
    draw = ImageDraw.Draw(im)
    # 40 ft x 30 ft shop at 12 px/ft => 480 px x 360 px from (200, 180) to (680, 540)
    draw.rectangle([200, 180, 680, 540], outline=(29, 24, 16), width=4)
    draw.line([200, 590, 680, 590], fill=(90, 80, 70), width=2)
    draw.text((400, 600), "40'-0\" (480 px @ 12 px/ft)", fill=(29, 24, 16))
    draw.line([150, 180, 150, 540], fill=(90, 80, 70), width=2)
    draw.text((40, 350), "30'-0\"", fill=(29, 24, 16))
    buf = io.BytesIO()
    im.save(buf, format='PNG')
    return buf.getvalue()


def _seed_self_test_world(tmp_dir: Path) -> tuple[str, str]:
    """Seed a clean non-zero takeoff job in `tmp_dir/db/takeoff` and return (job_id, rev_hash)."""
    root = tmp_dir / 'db' / 'takeoff'
    job_id = 'synth-shop-e2e'
    rev_a_hash = hashlib.sha256(b'synth-shop-e2e-rev-a').hexdigest()
    rev_b_hash = hashlib.sha256(b'synth-shop-e2e-rev-b').hexdigest()
    for rev in ('rev-a', 'rev-b'):
        (root / 'jobs' / job_id / rev / 'sheets').mkdir(parents=True, exist_ok=True)
        (root / 'jobs' / job_id / rev / 'proofs').mkdir(parents=True, exist_ok=True)

    png_bytes = _make_plan_png(1200, 800)
    (root / 'jobs' / job_id / 'rev-b' / 'sheets' / 'T1.png').write_bytes(png_bytes)
    (root / 'jobs' / job_id / 'rev-b' / 'proofs' / 'pf-wall-1.png').write_bytes(png_bytes)

    idx = {
        'schema_version': 'jamdash_takeoff_index_v1',
        'tenant': 'test-dev',
        'generated_at': '2026-12-15T00:00:00Z',
        'lane_paused': False,
        'is_sample_fixture': False,
        'jobs': [{
            'tenant': 'test-dev',
            'job': job_id,
            'title': 'Synthetic Shop E2E',
            'created': '2026-12-14T12:00:00Z',
            'updated': '2026-12-15T00:00:00Z',
            'status': 'needs_review',
            'status_label': 'Needs review',
            'next_step_plain': 'Verify wall height and measure south wall.',
            'rev': 'rev-b',
            'revision_hash': rev_b_hash,
            'parent_revision_hashes': [rev_a_hash],
            'measured': {'total_sqft': 2600.0, 'by_surface_kind': {'wall': 1400.0, 'roof': 1200.0}, 'items_measured': 2, 'priced': False},
            'trust_summary': {'verified': 1, 'needs_review': 1, 'total': 2},
            'test_data': True,
        }],
    }
    (root / 'index.json').write_text(json.dumps(idx, indent=1), encoding='utf-8')

    pub = {
        'schema_version': 'jamdash_takeoff_public_v1',
        'tenant': 'test-dev',
        'job': job_id,
        'title': 'Synthetic Shop E2E',
        'created': '2026-12-14T12:00:00Z',
        'updated': '2026-12-15T00:00:00Z',
        'status': 'needs_review',
        'status_label': 'Needs review',
        'next_step_plain': 'Verify wall height and measure south wall.',
        'rev': 'rev-b',
        'revision_hash': rev_b_hash,
        'parent_revision_hashes': [rev_a_hash],
        'revisions': [
            {'rev': 'rev-a', 'revision_hash': rev_a_hash, 'created': '2026-12-14T12:00:00Z', 'items': 2, 'current': False, 'superseded': True},
            {'rev': 'rev-b', 'revision_hash': rev_b_hash, 'created': '2026-12-15T00:00:00Z', 'items': 2, 'current': True, 'superseded': False},
        ],
        'stages': [
            {'id': 'received', 'label': 'Plans received', 'state': 'done'},
            {'id': 'measuring', 'label': 'Measuring', 'state': 'done'},
            {'id': 'review', 'label': 'Ready for you to check', 'state': 'active'},
        ],
        'questions': [{'question_id': 'Q1', 'text': 'Confirm exterior wall foam thickness (2 in or 3 in)?', 'answer': None}],
        'assumptions': [{'id': 'asm-1', 'text': '10 ft plate height throughout shop', 'band': 'amber', 'confidence_pct': 74}],
        'options': [],
        'pending_changes': [],
        'feedback_items': [],
        'trust_summary': {'verified': 1, 'needs_review': 1, 'total': 2},
        'test_data': True,
    }
    (root / 'jobs' / job_id / 'public.json').write_text(json.dumps(pub, indent=1), encoding='utf-8')

    def _detail(rev: str, rhash: str, wall_qty: float):
        return {
            'schema_version': 'jamdash_takeoff_detail_v1',
            'tenant': 'test-dev',
            'job': job_id,
            'rev': rev,
            'revision_hash': rhash,
            'band_source': 'takeoff_pkg.engine.calc:band',
            'has_model': False,
            'test_data': True,
            'whole': {'shown': 82, 'band': 'amber', 'counts': {'green': 1, 'amber': 1, 'red': 0}},
            'sheets': [{
                'sheet_id': 'T1',
                'page': 1,
                'title': 'Floor Plan (40x30 Shop)',
                'image_id': 'T1.png',
                'width_px': 1200,
                'height_px': 800,
                'width_pt': 1200.0,
                'height_pt': 800.0,
                'scale_locked': True,
                'scale_pt_per_ft': 12.0,
                'scale_note': '12 px/ft synthetic',
            }],
            'proof_ids': ['pf-wall-1.png'],
            'openings': [{
                'tag': 'D1', 'type': 'overhead_door', 'wall': 'South wall', 'count': 1,
                'w_ft': 12.0, 'h_ft': 10.0, 'area_sqft': 120.0, 'deducted': True,
                'sheet': 'T1', 'deduct_rule': 'Deduct openings >= 100 sq ft',
            }],
            'assumptions': [{'item_id': 'wall-ext', 'text': '10 ft wall plate height', 'band': 'amber', 'confidence_pct': 74}],
            'pending': [],
            'revision_list': pub['revisions'],
            'items': [
                {
                    'item_id': 'wall-ext',
                    'label': 'Exterior walls (net)',
                    'quantity': wall_qty,
                    'unit': 'sq ft',
                    'line_anchor': 'line-wall-ext',
                    'basis': '140 lf perimeter x 10 ft height - 120 sq ft door',
                    'what': {
                        'surface_kind': 'wall', 'assembly': '2x6 stud wall',
                        'material': 'closed_cell', 'thickness_in': 2.0,
                        'thickness_status': 'specified', 'r_value': 14,
                    },
                    'proofs': [{'proof_id': 'pf-wall-1.png', 'caption': 'South wall crop'}],
                    'aspects': [{
                        'node_id': 'n-wall-qty', 'aspect_group': 'qty', 'aspect_kind': 'wall_trace',
                        'confidence_pct': 92, 'band': 'green', 'confidence_basis': 'witness_agreement',
                        'mark_status': None, 'verified_by': None, 'verified_display': None,
                        'why': 'Direct dimension trace on sheet T1',
                        'evidence': [{'evidence_id': 'E1', 'sheet_id': 'T1', 'page': 1, 'proof_id': 'pf-wall-1.png',
                                      'region': [200.0, 180.0, 680.0, 540.0], 'as_printed': "40'-0\" x 30'-0\""}],
                    }],
                },
                {
                    'item_id': 'roof-deck',
                    'label': 'Main roof deck',
                    'quantity': 1200.0,
                    'unit': 'sq ft',
                    'line_anchor': 'line-roof-deck',
                    'basis': '40 ft x 30 ft flat projection',
                    'what': {
                        'surface_kind': 'roof', 'assembly': 'Roof deck',
                        'material': 'open_cell', 'thickness_in': None,
                        'thickness_status': 'pending', 'r_value': None,
                    },
                    'proofs': [],
                    'aspects': [{
                        'node_id': 'n-roof-qty', 'aspect_group': 'qty', 'aspect_kind': 'pitch',
                        'confidence_pct': 68, 'band': 'amber', 'confidence_basis': 'self_reported',
                        'mark_status': None, 'verified_by': None, 'verified_display': None,
                        'why': 'Pitch not explicitly called out on sheet T1',
                        'evidence': [],
                    }],
                },
            ],
        }

    (root / 'jobs' / job_id / 'rev-a' / 'detail.json').write_text(json.dumps(_detail('rev-a', rev_a_hash, 1280.0), indent=1))
    (root / 'jobs' / job_id / 'rev-b' / 'detail.json').write_text(json.dumps(_detail('rev-b', rev_b_hash, 1400.0), indent=1))
    return job_id, rev_b_hash


def _start_local_server(tmp_dir: Path) -> tuple[str, object]:
    """Boot OpenVoiceUI Flask app on an ephemeral localhost port (auth off for self-test)."""
    from werkzeug.serving import make_server
    os.environ.pop('CLERK_PUBLISHABLE_KEY', None)
    os.environ.pop('VITE_CLERK_PUBLISHABLE_KEY', None)
    os.environ.pop('CANVAS_REQUIRE_AUTH', None)
    os.environ['JAMBOT_TENANT'] = 'test-dev'

    from app import create_app
    from routes.hub import hub_bp
    from routes.takeoff_app import takeoff_app_bp
    from routes.biz import biz_bp

    app, _ = create_app(config_override={
        'TESTING': True,
        'RATELIMIT_ENABLED': False,
        'TAKEOFF_ROOT': str(tmp_dir / 'db' / 'takeoff'),
        'TAKEOFF_QUOTE_ENGINE_CONFIGURED': True,
    })
    for bp in (biz_bp, hub_bp, takeoff_app_bp):
        if bp.name not in app.blueprints:
            app.register_blueprint(bp)

    srv = make_server('127.0.0.1', 0, app)
    port = srv.server_port
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return f'http://127.0.0.1:{port}', srv


def run_verification(
    base_url: str,
    job_id: str | None,
    out_dir: Path,
    session_cookie: str | None = None,
    self_test: bool = False,
    read_only: bool = False,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    parsed = urlparse(base_url)
    origin = f'{parsed.scheme}://{parsed.netloc}'
    results: dict[str, dict] = {}
    expected_checks = [
        'nonzero_measurements_displayed',
        'back_to_jamdash_link',
        'jambot_corner_character',
        'zero_browser_storage',
        'zero_dollar_figures',
        'zero_console_errors',
        'negative_other_tenant_job_404',
        'negative_forbidden_verb_confirm_mark',
        'phone_375_no_horizontal_overflow',
        'zero_third_party_requests',
    ]
    if not read_only:
        expected_checks.extend([
            'dark_theme_persists_server_side',
            'negative_price_scrubber_422',
        ])

    def record(name: str, passed: bool, detail: str):
        results[name] = {'status': 'PASS' if passed else 'FAIL', 'detail': detail}
        print(f"[{'PASS' if passed else 'FAIL'}] {name}: {detail}")

    fatal_error: str | None = None
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            context = browser.new_context(viewport={'width': 1280, 'height': 800})
            if session_cookie:
                context.add_cookies([{
                    'name': '__session',
                    'value': session_cookie,
                    'domain': parsed.hostname,
                    'path': '/',
                    'secure': parsed.scheme == 'https',
                }])

            page = context.new_page()
            console_errors: list[str] = []
            external_requests: list[str] = []
            page.on('pageerror', lambda e: console_errors.append(str(e)))
            page.on('console', lambda m: console_errors.append(m.text) if m.type == 'error' else None)

            def on_req(req):
                u = req.url
                if u.startswith('http://') or u.startswith('https://'):
                    if not u.startswith(origin) and 'clerk' not in u:
                        external_requests.append(u)

            page.on('request', on_req)
            if read_only:
                # Guarantee zero server-side state mutations (including view-state persistence) on live client tenants.
                def _block_view_state_post(route):
                    if route.request.method.upper() == 'POST':
                        route.fulfill(status=200, content_type='application/json', body='{"ok":true,"read_only_intercept":true}')
                    else:
                        route.continue_()
                page.route('**/api/biz/v1/takeoff/view-state', _block_view_state_post)

            # 1. Open standalone /takeoff/ (with job if specified)
            target_url = f'{base_url}/takeoff/?from=hub' + (f'&job={job_id}' if job_id else '')
            page.goto(target_url, wait_until='networkidle')
            page.wait_for_selector('[data-total-sqft], #tkJobSelect', timeout=10000)
            page.wait_for_timeout(400)

            # Safety gate: in non-self-test mutating mode, REFUSE any job that is not marked test_data=true
            # so this verifier can NEVER mutate a live client tenant's job state.
            if not self_test and not read_only:
                safety_probe = page.evaluate("""async () => {
                    const curJob = globalThis.__TAKEOFF_APP__ && globalThis.__TAKEOFF_APP__.state.job;
                    if (!curJob) return { ok: false, reason: 'no_active_job' };
                    const r = await fetch(`/api/biz/v1/takeoff/jobs/${encodeURIComponent(curJob)}`, { credentials: 'same-origin' });
                    if (!r.ok) return { ok: false, reason: `job_fetch_http_${r.status}`, job: curJob };
                    const j = await r.json();
                    return { ok: Boolean(j && j.test_data === true), test_data: Boolean(j && j.test_data), job: curJob };
                }""")
                if not safety_probe.get('ok'):
                    raise RuntimeError(
                        f"Refused mutating run against non-test job ({safety_probe}); "
                        "re-run with --read-only / --live-tenant for real client tenants"
                    )

            # Verify non-zero measurements shown
            sqft_text = page.locator('[data-total-sqft]').inner_text() if page.locator('[data-total-sqft]').count() else ''
            record('nonzero_measurements_displayed', bool(sqft_text and 'sq ft' in sqft_text and not sqft_text.startswith('0 ')), f'displayed={sqft_text!r}')

            # Verify Back to JamDash link
            back_href = page.locator('#tkBackHub').get_attribute('href') or ''
            record('back_to_jamdash_link', back_href == '/hub/#/takeoffs', f'href={back_href!r}')

            # Verify Jambot corner character loaded (live -eyes art, naturalWidth > 0)
            jb_info = page.evaluate("""() => {
                const img = document.querySelector('#tkJambotFab img');
                if (!img) return null;
                const r = img.getBoundingClientRect();
                return { src: img.getAttribute('src'), complete: img.complete, nw: img.naturalWidth, nh: img.naturalHeight, w: r.width, h: r.height };
            }""")
            record('jambot_corner_character', bool(jb_info and jb_info['complete'] and jb_info['nw'] > 0 and 'jambot-eyes-bust' in jb_info['src']), str(jb_info))

            # Verify zero browser storage written by the app. Keys owned by the Clerk SDK itself (`__clerk*`, e.g. its
            # environment cache, written once clerk-js reaches the Frontend API on a signed-in page) are not app state
            # and are reported separately; any other localStorage/sessionStorage key fails the check.
            storage = page.evaluate("""() => ({
                ls: Object.keys(localStorage), ss: Object.keys(sessionStorage) })""")
            app_keys = [k for k in storage['ls'] + storage['ss'] if not k.startswith('__clerk')]
            sdk_keys = [k for k in storage['ls'] + storage['ss'] if k.startswith('__clerk')]
            record('zero_browser_storage', not app_keys, f'app_keys={app_keys} clerk_sdk_keys={sdk_keys}')

            # Verify zero dollar signs in rendered body text
            body_text = page.locator('body').inner_text()
            record('zero_dollar_figures', '$' not in body_text, f'dollar_count={body_text.count("$")}')

            page.screenshot(path=str(out_dir / '01-overview-light.png'), full_page=False)

            # 2. Switch to Dark theme -> reload -> verify server-persisted theme via /view-state (mutating; skipped in --read-only)
            if not read_only:
                page.click('#tkThemeToggle')
                page.wait_for_timeout(300)
                theme_after = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
                page.screenshot(path=str(out_dir / '02-overview-dark.png'), full_page=False)
                page.reload(wait_until='networkidle')
                page.wait_for_timeout(300)
                theme_reloaded = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
                record('dark_theme_persists_server_side', theme_after == 'dark' and theme_reloaded == 'dark', f'after={theme_after} reloaded={theme_reloaded}')
                # Switch back to light for crisp plan screenshots
                page.click('#tkThemeToggle')
                page.wait_for_timeout(200)

            # 3. Plans & Measure end-to-end (if job has sheets)
            page.click('[data-view="plans"]')
            page.wait_for_timeout(500)
            has_svg = page.locator('#tkPlanSvg').count() > 0
            if has_svg and not read_only:
                tap_js = """([x, y]) => {
                    const s = document.querySelector('#tkPlanSvg');
                    const p = s.createSVGPoint(); p.x = x; p.y = y;
                    const q = p.matrixTransform(s.getScreenCTM());
                    return [q.x, q.y];
                }"""
                page.locator('#tkPlanSvg').scroll_into_view_if_needed()
                page.wait_for_timeout(150)
                def tap(pt):
                    cx, cy = page.evaluate(tap_js, pt)
                    page.mouse.click(cx, cy)
                    page.wait_for_timeout(120)

                # Set Scale explicitly from (200, 180) to (680, 180) = 480 px = 40 ft -> 12 px/ft
                page.click('button[data-tool="cal"]')
                page.wait_for_timeout(150)
                tap([200, 180])
                tap([680, 180])
                page.fill('#tkCalForm input[name="ft"]', '40')
                page.click('#tkCalForm button[type="submit"]')
                page.wait_for_timeout(350)
                scale_lbl = page.locator('[data-scale-label]').inner_text()

                # Measure Line from (200, 180) to (200, 540) = 360 px => expect ~30.0 ft (within 0.3 ft mouse-px quantization)
                page.fill('#tkMeasLabel', 'West Wall')
                tap([200, 180])
                tap([200, 540])
                page.wait_for_timeout(350)
                line_read = page.locator('[data-measure-last]').inner_text()
                line_ft = page.evaluate("() => globalThis.__TAKEOFF_APP__.state.planUi.lastResult && globalThis.__TAKEOFF_APP__.state.planUi.lastResult.ft")
                record('measure_line_positive', line_ft is not None and abs(float(line_ft) - 30.0) <= 0.35, f'scale={scale_lbl!r} reading={line_read!r} ft={line_ft}')

                # Measure Area of 40x30 box (480x360 px) => expect ~1200 sq ft (within 20 sq ft mouse-px quantization)
                page.click('button[data-tool="area"]')
                page.wait_for_timeout(150)
                page.fill('#tkMeasLabel', 'Shop Footprint')
                for pt in ([200, 180], [680, 180], [680, 540], [200, 540]):
                    tap(pt)
                page.click('#tkClosePoly')
                page.wait_for_timeout(350)
                area_read = page.locator('[data-measure-last]').inner_text()
                area_sqft = page.evaluate("() => globalThis.__TAKEOFF_APP__.state.planUi.lastResult && globalThis.__TAKEOFF_APP__.state.planUi.lastResult.sqft")
                record('measure_area_positive', area_sqft is not None and abs(float(area_sqft) - 1200.0) <= 25.0, f'reading={area_read!r} sqft={area_sqft}')

                page.screenshot(path=str(out_dir / '03-plans-measured.png'), full_page=False)

                # NEGATIVE CONTROL: bad calibration (enter 20 ft instead of 40 ft -> 24 px/ft) MUST cut 360 px wall reading in half to ~15.0 ft!
                page.click('button[data-tool="cal"]')
                page.wait_for_timeout(150)
                tap([200, 180])
                tap([680, 180])
                page.fill('#tkCalForm input[name="ft"]', '20')
                page.click('#tkCalForm button[type="submit"]')
                page.wait_for_timeout(350)
                tap([200, 180])
                tap([200, 540])
                page.wait_for_timeout(350)
                neg_read = page.locator('[data-measure-last]').inner_text()
                neg_ft = page.evaluate("() => globalThis.__TAKEOFF_APP__.state.planUi.lastResult && globalThis.__TAKEOFF_APP__.state.planUi.lastResult.ft")
                record('measure_bad_scale_negative_control', neg_ft is not None and abs(float(neg_ft) - 15.0) <= 0.35, f'neg_reading={neg_read!r} ft={neg_ft} (expected ~15.0 ft)')

                # Restore accurate 40 ft calibration so saved job state stays clean
                page.click('button[data-tool="cal"]')
                page.wait_for_timeout(150)
                tap([200, 180])
                tap([680, 180])
                page.fill('#tkCalForm input[name="ft"]', '40')
                page.click('#tkCalForm button[type="submit"]')
                page.wait_for_timeout(250)
            elif has_svg and read_only:
                record('plans_svg_rendered_read_only', True, 'plan SVG rendered (calibration/measure writes skipped in --read-only)')
                page.screenshot(path=str(out_dir / '03-plans-readonly.png'), full_page=False)
            else:
                record('plans_honest_empty_sheets', 'No plan PDF sheets' in page.locator('#tkMain').inner_text(), 'no sheets on job (photo-only job)')
                page.screenshot(path=str(out_dir / '03-plans-no-sheets.png'), full_page=False)

            # 4. Areas & Assemblies + Checklist + Revisions + Quote Handoff navigation
            page.click('[data-view="items"]')
            page.wait_for_timeout(250)
            page.screenshot(path=str(out_dir / '04-areas-assemblies.png'), full_page=False)

            page.click('[data-view="checklist"]')
            page.wait_for_timeout(250)
            if self_test and not read_only and page.locator('[data-mark-verdict="verified"]').count() > 0:
                page.locator('[data-mark-verdict="verified"]').first.click()
                page.wait_for_timeout(350)
                record('human_touch_mark_verified', 'Verified by You' in page.locator('#tkMain').inner_text(), 'touch mark stamped')

            # Assert zero console errors BEFORE intentional 404/422 negative-control API probes
            record('zero_console_errors', len(console_errors) == 0, f'errors={console_errors}')

            # 5. Negative controls via API: other-tenant job ID -> 404 (always safe GET); price scrubber -> 422 (mutating POST; skipped in --read-only)
            neg_api = page.evaluate("""async (doWrite) => {
                const r404 = await fetch('/api/biz/v1/takeoff/jobs/nonexistent-other-tenant-999', { credentials: 'same-origin' });
                const curJob = globalThis.__TAKEOFF_APP__ && globalThis.__TAKEOFF_APP__.state.job;
                let r422 = { status: 0 };
                if (doWrite && curJob) {
                    r422 = await fetch(`/api/biz/v1/takeoff/jobs/${encodeURIComponent(curJob)}/state`, {
                        method: 'POST', credentials: 'same-origin',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ kind: 'answer', target_id: 'q-neg', value: '$5,000 total', via: 'touch' })
                    });
                }
                return { otherJobStatus: r404.status, priceScrubStatus: r422.status };
            }""", not read_only)
            record('negative_other_tenant_job_404', neg_api['otherJobStatus'] in (403, 404), str(neg_api))
            if not read_only:
                record('negative_price_scrubber_422', neg_api['priceScrubStatus'] == 422, str(neg_api))

            # 6. Negative control: forbidden agent verb confirm_mark refused
            verb_res = page.evaluate("""() => new Promise((resolve) => {
                window.addEventListener('message', function h(ev) {
                    if (ev.data && ev.data.type === 'canvas-action-result' && ev.data.action === 'confirm_mark') {
                        window.removeEventListener('message', h);
                        resolve(ev.data);
                    }
                });
                window.postMessage({ type: 'canvas-action', action: 'confirm_mark', payload: {} }, window.location.origin);
            })""")
            record('negative_forbidden_verb_confirm_mark', verb_res.get('ok') is False, str(verb_res))

            # 7. Phone viewport 375x812 check (zero horizontal overflow)
            page.set_viewport_size({'width': 375, 'height': 812})
            page.wait_for_timeout(300)
            overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            record('phone_375_no_horizontal_overflow', overflow <= 1, f'overflow_px={overflow}')
            page.screenshot(path=str(out_dir / '05-mobile-375.png'), full_page=False)

            record('zero_third_party_requests', len(external_requests) == 0, f'external={external_requests}')
        except Exception as exc:
            fatal_error = f'{type(exc).__name__}: {exc}'
            print(f'[FAIL] verifier_aborted: {fatal_error}')
            for chk in expected_checks:
                if chk not in results:
                    results[chk] = {'status': 'FAIL', 'detail': f'aborted: {fatal_error}'}
        finally:
            browser.close()

    overall = bool(results) and all(v['status'] == 'PASS' for v in results.values()) and fatal_error is None
    report = {
        'overall': 'PASS' if overall else 'FAIL',
        'base_url': base_url,
        'job': job_id,
        'read_only': read_only,
        'fatal_error': fatal_error,
        'checks': results,
    }
    (out_dir / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true', help='Run against local seeded OpenVoiceUI server')
    ap.add_argument('--base-url', default='', help='Live tenant base URL (e.g. https://acme.example.com)')
    ap.add_argument('--job', default='', help='Target job ID')
    ap.add_argument('--cookie-env', default='TAKEOFF_SESSION_COOKIE', help='Env var holding Clerk __session JWT')
    ap.add_argument('--read-only', '--live-tenant', dest='read_only', action='store_true',
                    help='Read-only acceptance mode: skip theme/calibration/measure/state writes (safe for live client tenants)')
    ap.add_argument('--out-dir', default='/tmp/neon-takeoff-e2e-proof', help='Output directory for screenshots and report')
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    if args.self_test:
        with tempfile.TemporaryDirectory(prefix='takeoff-e2e-') as td:
            tmp_dir = Path(td)
            job_id, _ = _seed_self_test_world(tmp_dir)
            base_url, srv = _start_local_server(tmp_dir)
            try:
                report = run_verification(base_url, job_id, out_dir, self_test=True, read_only=args.read_only)
            finally:
                srv.shutdown()
    else:
        if not args.base_url:
            ap.error('Provide --base-url or --self-test')
        cookie = os.environ.get(args.cookie_env) or None
        report = run_verification(
            args.base_url.rstrip('/'),
            args.job or None,
            out_dir,
            session_cookie=cookie,
            self_test=False,
            read_only=args.read_only,
        )

    print(f"OVERALL: {report['overall']} (report: {out_dir / 'report.json'})")
    sys.exit(0 if report['overall'] == 'PASS' else 1)


if __name__ == '__main__':
    main()

/* plans.js — Page-by-page Plans Viewer, Scale Calibration, Linear & Area Measuring, and 3D GLB Viewer. */

import { sheetUrl, proofUrl, modelUrl, saveJobState } from './api.js';

export function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function fmtFtIn(feet) {
  if (!Number.isFinite(feet) || feet < 0) return '—';
  const totalIn = Math.round(feet * 12);
  const ft = Math.floor(totalIn / 12);
  const inch = totalIn % 12;
  return `${ft}'-${inch}"`;
}

export function fmtNum(n, digits = 1) {
  if (!Number.isFinite(n)) return '—';
  return Number(n).toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: digits });
}

export function distPx(a, b) {
  return Math.hypot(b[0] - a[0], b[1] - a[1]);
}

export function polygonAreaPx2(pts) {
  if (!Array.isArray(pts) || pts.length < 3) return 0;
  let sum = 0;
  for (let i = 0; i < pts.length; i++) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[(i + 1) % pts.length];
    sum += (x1 * y2) - (x2 * y1);
  }
  return Math.abs(sum) / 2;
}

export function polygonPerimeterPx(pts) {
  if (!Array.isArray(pts) || pts.length < 2) return 0;
  let sum = 0;
  for (let i = 0; i < pts.length; i++) {
    sum += distPx(pts[i], pts[(i + 1) % pts.length]);
  }
  return sum;
}

/** Resolve active px_per_ft for a sheet: user calibration overrides sheet scale_locked if set. */
export function resolveSheetScale(sheet, jobState) {
  if (!sheet) return null;
  const sid = sheet.sheet_id;
  const savedCal = jobState && jobState.calibrations && jobState.calibrations[sid];
  if (savedCal && savedCal.value && Number.isFinite(Number(savedCal.value.px_per_ft)) && Number(savedCal.value.px_per_ft) > 0) {
    return {
      pxPerFt: Number(savedCal.value.px_per_ft),
      source: 'user',
      label: `User scale (${fmtNum(Number(savedCal.value.px_per_ft), 2)} px/ft from ${fmtNum(Number(savedCal.value.feet), 2)} ft)`,
      p1: savedCal.value.p1 || null,
      p2: savedCal.value.p2 || null,
    };
  }
  if (sheet.scale_locked && Number.isFinite(Number(sheet.scale_pt_per_ft)) && Number(sheet.scale_pt_per_ft) > 0) {
    const wPx = Number(sheet.width_px) || 1200;
    const wPt = Number(sheet.width_pt) || wPx;
    const pxPerFt = Number(sheet.scale_pt_per_ft) * (wPx / wPt);
    return {
      pxPerFt,
      source: 'locked',
      label: `Locked scale (${fmtNum(pxPerFt, 2)} px/ft${sheet.scale_note ? ` · ${sheet.scale_note}` : ''})`,
      p1: null,
      p2: null,
    };
  }
  return null;
}

/** Collect deduplicated evidence region overlays mapped into pixel coords on the active sheet. */
function collectSheetRegions(detail, sheet) {
  if (!detail || !sheet) return [];
  const wPx = Number(sheet.width_px) || 2400;
  const hPx = Number(sheet.height_px) || 1600;
  const wPt = Number(sheet.width_pt) || wPx;
  const hPt = Number(sheet.height_pt) || hPx;
  const sx = wPx / wPt;
  const sy = hPx / hPt;
  const byKey = new Map();
  const out = [];
  for (const it of detail.items || []) {
    for (const asp of it.aspects || []) {
      for (const ev of asp.evidence || []) {
        const matchSheet = (ev.sheet_id && ev.sheet_id === sheet.sheet_id) ||
          (ev.page != null && sheet.page != null && Number(ev.page) === Number(sheet.page));
        if (!matchSheet || !Array.isArray(ev.region) || ev.region.length !== 4) continue;
        const [x0, y0, x1, y1] = ev.region.map(Number);
        if (![x0, y0, x1, y1].every(Number.isFinite)) continue;
        const x = Math.min(x0, x1) * sx;
        const y = Math.min(y0, y1) * sy;
        const w = Math.max(4, Math.abs(x1 - x0) * sx);
        const h = Math.max(4, Math.abs(y1 - y0) * sy);
        const key = `${it.item_id}:${Math.round(x / 4)}:${Math.round(y / 4)}:${Math.round(w / 4)}:${Math.round(h / 4)}`;
        const note = ev.as_printed || ev.kind || '';
        const existing = byKey.get(key);
        if (existing) {
          if (note && !existing.notes.includes(note)) existing.notes.push(note);
          continue;
        }
        const entry = {
          idx: out.length + 1,
          item_id: it.item_id,
          label: it.label || it.item_id,
          kind: ev.kind || '',
          notes: note ? [note] : [],
          x,
          y,
          w,
          h,
        };
        byKey.set(key, entry);
        out.push(entry);
      }
    }
  }
  return out;
}

/** Place compact numbered pill centers at each region's top-left, nudging apart collisions. */
function layoutRegionPills(regions, wPx, hPx, pillR) {
  const minDist = pillR * 2.35;
  const placed = [];
  for (const r of regions) {
    let cx = Math.max(pillR + 4, Math.min(wPx - pillR - 4, r.x + pillR * 0.9));
    let cy = Math.max(pillR + 4, Math.min(hPx - pillR - 4, r.y + pillR * 0.9));
    for (let step = 0; step < 24; step++) {
      const collides = placed.some((p) => Math.hypot(p.cx - cx, p.cy - cy) < minDist);
      if (!collides) break;
      cx += minDist;
      if (cx > wPx - pillR - 4) {
        cx = Math.max(pillR + 4, r.x + pillR * 0.9);
        cy = Math.min(hPx - pillR - 4, cy + minDist);
      }
    }
    const pos = { cx, cy };
    placed.push(pos);
    r.pillX = cx;
    r.pillY = cy;
  }
  return regions;
}

export function renderPlansView(container, appState, callbacks) {
  const { job, rev, detail, jobState, planUi } = appState;
  const readOnly = Boolean(appState.readOnly);
  const sheets = (detail && Array.isArray(detail.sheets)) ? detail.sheets : [];
  const proofs = (detail && Array.isArray(detail.proof_ids)) ? detail.proof_ids : [];

  if (!planUi.mode) planUi.mode = '2d'; // '2d' | '3d'
  if (!planUi.tool || readOnly) planUi.tool = 'pan'; // 'pan' | 'cal' | 'line' | 'area'
  if (!Array.isArray(planUi.draftPts)) planUi.draftPts = [];
  if (!Array.isArray(planUi.calPts)) planUi.calPts = [];
  if (typeof planUi.showFullLabels !== 'boolean') planUi.showFullLabels = false;

  if (sheets.length && (!planUi.sheetId || !sheets.some((s) => s.sheet_id === planUi.sheetId))) {
    const withImg = sheets.find((s) => s.image_id);
    planUi.sheetId = (withImg || sheets[0]).sheet_id;
  }
  const activeSheet = sheets.find((s) => s.sheet_id === planUi.sheetId) || null;
  const activeScale = resolveSheetScale(activeSheet, jobState);
  const wPx = (activeSheet && Number(activeSheet.width_px)) || 1200;
  const hPx = (activeSheet && Number(activeSheet.height_px)) || 800;

  if (!planUi.vb || planUi.vbSheet !== (activeSheet && activeSheet.sheet_id)) {
    planUi.vb = [0, 0, wPx, hPx];
    planUi.vbSheet = activeSheet && activeSheet.sheet_id;
  }

  const sheetMeasurements = ((jobState && jobState.measurements) || [])
    .filter((m) => m && m.value && (!activeSheet || m.value.sheet_id === activeSheet.sheet_id));

  const has3d = Boolean(detail && detail.has_model);

  container.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>Plans &amp; Measure</h1>
        <p class="tk-muted">${readOnly ? 'Browse plan sheets page by page and inspect measured regions and scale metadata (read-only during probation).' : 'Browse sheets page by page, set or verify scale, and measure distances or polygon areas. Measurements save to your job record.'}</p>
      </div>
      <div class="tk-toolbar-group">
        <button type="button" class="tk-btn tk-btn--sm ${planUi.mode === '2d' ? 'tk-btn--active' : 'tk-btn--outline'}" data-plan-mode="2d">2D Plans (${sheets.length})</button>
        <button type="button" class="tk-btn tk-btn--sm ${planUi.mode === '3d' ? 'tk-btn--active' : 'tk-btn--outline'}" data-plan-mode="3d">3D Model${has3d ? '' : ' (Phase 2)'}</button>
      </div>
    </div>
    ${planUi.mode === '3d' ? render3dCard(has3d) : render2dBody(appState, sheets, activeSheet, activeScale, sheetMeasurements, proofs)}
  `;

  // Wire 2D / 3D mode switch
  container.querySelectorAll('[data-plan-mode]').forEach((btn) => {
    btn.addEventListener('click', () => {
      planUi.mode = btn.dataset.planMode;
      renderPlansView(container, appState, callbacks);
    });
  });

  if (planUi.mode === '3d') {
    if (has3d) mount3dViewer(container.querySelector('#tk3dStage'), job, rev);
    return;
  }

  if (!sheets.length || !activeSheet || !activeSheet.image_id) {
    // Wire proof lightbox clicks if any proofs exist
    container.querySelectorAll('[data-open-proof]').forEach((el) => {
      el.addEventListener('click', () => callbacks.openProofModal(el.dataset.openProof, el.dataset.proofCap || ''));
    });
    return;
  }

  // Sheet switcher
  container.querySelectorAll('[data-sheet-id]').forEach((btn) => {
    btn.addEventListener('click', () => {
      planUi.sheetId = btn.dataset.sheetId;
      planUi.draftPts = [];
      planUi.calPts = [];
      planUi.vb = null;
      planUi.activeRegionIdx = null;
      renderPlansView(container, appState, callbacks);
    });
  });

  const idx = sheets.findIndex((s) => s.sheet_id === activeSheet.sheet_id);
  const prevBtn = container.querySelector('#tkPrevSheet');
  const nextBtn = container.querySelector('#tkNextSheet');
  if (prevBtn) prevBtn.addEventListener('click', () => {
    if (idx > 0) {
      planUi.sheetId = sheets[idx - 1].sheet_id;
      planUi.draftPts = [];
      planUi.calPts = [];
      planUi.vb = null;
      planUi.activeRegionIdx = null;
      renderPlansView(container, appState, callbacks);
    }
  });
  if (nextBtn) nextBtn.addEventListener('click', () => {
    if (idx >= 0 && idx < sheets.length - 1) {
      planUi.sheetId = sheets[idx + 1].sheet_id;
      planUi.draftPts = [];
      planUi.calPts = [];
      planUi.vb = null;
      planUi.activeRegionIdx = null;
      renderPlansView(container, appState, callbacks);
    }
  });

  // Overlay labels toggle (compact numbered pills default <-> full pill-backed labels)
  const overlayToggle = container.querySelector('#tkOverlayToggle');
  if (overlayToggle) {
    overlayToggle.addEventListener('click', () => {
      planUi.showFullLabels = !planUi.showFullLabels;
      renderPlansView(container, appState, callbacks);
    });
  }

  // Interactive hover/focus/click tooltip for numbered evidence regions
  const regionTip = container.querySelector('#tkRegionTip');
  const regionNodes = container.querySelectorAll('[data-region-idx]');
  const setActiveRegion = (regionIdx, lock = false) => {
    if (lock) {
      planUi.activeRegionIdx = planUi.activeRegionIdx === regionIdx ? null : regionIdx;
    }
    const targetIdx = regionIdx != null ? regionIdx : planUi.activeRegionIdx;
    regionNodes.forEach((node) => {
      const n = Number(node.dataset.regionIdx);
      node.classList.toggle('is-active', targetIdx != null && n === targetIdx);
    });
    if (!regionTip) return;
    if (targetIdx == null) {
      regionTip.hidden = true;
      return;
    }
    const src = container.querySelector(`g.tk-region[data-region-idx="${targetIdx}"]`);
    if (!src) {
      regionTip.hidden = true;
      return;
    }
    const lbl = src.dataset.regionLabel || '';
    const note = src.dataset.regionNote || '';
    regionTip.innerHTML =
      `<div class="tk-region-tip__head"><span class="tk-region-tip__num">${targetIdx}</span><span>${esc(lbl)}</span></div>` +
      (note ? `<div class="tk-muted">${esc(note)}</div>` : '');
    regionTip.hidden = false;
  };
  regionNodes.forEach((node) => {
    const rIdx = Number(node.dataset.regionIdx);
    node.addEventListener('mouseenter', () => setActiveRegion(rIdx, false));
    node.addEventListener('focus', () => setActiveRegion(rIdx, false));
    node.addEventListener('mouseleave', () => setActiveRegion(null, false));
    node.addEventListener('blur', () => setActiveRegion(null, false));
    node.addEventListener('click', (ev) => {
      if (planUi.tool !== 'pan') return;
      ev.stopPropagation();
      setActiveRegion(rIdx, true);
    });
  });
  if (planUi.activeRegionIdx != null) setActiveRegion(planUi.activeRegionIdx, false);

  // Tool switcher
  container.querySelectorAll('button[data-tool]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const next = btn.dataset.tool;
      if (readOnly && next !== 'pan') return;
      if ((next === 'line' || next === 'area') && !activeScale) {
        planUi.tool = 'cal';
        planUi.calPts = [];
        planUi.draftPts = [];
        planUi.notice = 'Set the sheet scale first (tap two ends of a known dimension).';
      } else {
        planUi.tool = next;
        planUi.draftPts = [];
        if (next === 'cal') planUi.calPts = [];
        planUi.notice = '';
      }
      renderPlansView(container, appState, callbacks);
    });
  });

  // Zoom controls
  const zoomBy = (factor) => {
    const [vx, vy, vw, vh] = planUi.vb;
    const nw = Math.max(120, Math.min(wPx * 2, vw * factor));
    const nh = nw * (hPx / wPx);
    const cx = vx + vw / 2;
    const cy = vy + vh / 2;
    planUi.vb = [cx - nw / 2, cy - nh / 2, nw, nh];
    const svg = container.querySelector('#tkPlanSvg');
    if (svg) svg.setAttribute('viewBox', planUi.vb.join(' '));
  };
  const zIn = container.querySelector('#tkZoomIn');
  const zOut = container.querySelector('#tkZoomOut');
  const zFit = container.querySelector('#tkZoomFit');
  if (zIn) zIn.addEventListener('click', () => zoomBy(0.75));
  if (zOut) zOut.addEventListener('click', () => zoomBy(1.33));
  if (zFit) zFit.addEventListener('click', () => {
    planUi.vb = [0, 0, wPx, hPx];
    const svg = container.querySelector('#tkPlanSvg');
    if (svg) svg.setAttribute('viewBox', planUi.vb.join(' '));
  });

  // Calibration form submit
  const calForm = container.querySelector('#tkCalForm');
  if (calForm) {
    calForm.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (planUi.calPts.length !== 2) return;
      const ftVal = Number(calForm.querySelector('[name="ft"]').value || 0);
      const inVal = Number(calForm.querySelector('[name="in"]').value || 0);
      const totalFt = ftVal + (inVal / 12);
      if (!Number.isFinite(totalFt) || totalFt <= 0) {
        planUi.notice = 'Enter a positive length in feet or inches.';
        renderPlansView(container, appState, callbacks);
        return;
      }
      const pxDist = distPx(planUi.calPts[0], planUi.calPts[1]);
      if (pxDist < 2) {
        planUi.notice = 'Pick two points farther apart on the sheet.';
        renderPlansView(container, appState, callbacks);
        return;
      }
      const pxPerFt = pxDist / totalFt;
      try {
        const res = await saveJobState(job, {
          kind: 'calibration',
          target_id: activeSheet.sheet_id,
          value: {
            sheet_id: activeSheet.sheet_id,
            p1: planUi.calPts[0].map((v) => Math.round(v * 10) / 10),
            p2: planUi.calPts[1].map((v) => Math.round(v * 10) / 10),
            feet: Math.round(totalFt * 1000) / 1000,
            px_per_ft: Math.round(pxPerFt * 10000) / 10000,
          },
          via: 'touch',
          revision_hash: detail && detail.revision_hash,
        });
        appState.jobState = res.state;
        planUi.calPts = [];
        planUi.tool = 'line';
        planUi.notice = `Scale saved (${fmtNum(pxPerFt, 2)} px/ft). Tap two points to measure.`;
        renderPlansView(container, appState, callbacks);
      } catch (err) {
        callbacks.handleError(err);
      }
    });
  }

  const calRedoBtn = container.querySelector('#tkCalRedo');
  if (calRedoBtn) {
    calRedoBtn.addEventListener('click', () => {
      planUi.tool = 'cal';
      planUi.calPts = [];
      planUi.draftPts = [];
      planUi.notice = 'Tap both ends of a known dimension on the sheet.';
      renderPlansView(container, appState, callbacks);
    });
  }

  // Polygon close button
  const closePolyBtn = container.querySelector('#tkClosePoly');
  if (closePolyBtn) {
    closePolyBtn.addEventListener('click', () => finishAreaMeasurement(container, appState, activeSheet, activeScale, callbacks));
  }

  const cancelDraftBtn = container.querySelector('#tkCancelDraft');
  if (cancelDraftBtn) {
    cancelDraftBtn.addEventListener('click', () => {
      planUi.draftPts = [];
      renderPlansView(container, appState, callbacks);
    });
  }

  // SVG pointer interaction (pan or calibrate/measure)
  const svg = container.querySelector('#tkPlanSvg');
  if (svg) {
    const clientToSvg = (clientX, clientY) => {
      const pt = svg.createSVGPoint();
      pt.x = clientX;
      pt.y = clientY;
      const ctm = svg.getScreenCTM();
      if (!ctm) return [0, 0];
      const mapped = pt.matrixTransform(ctm.inverse());
      return [mapped.x, mapped.y];
    };

    let dragStart = null;
    let vbStart = null;

    svg.addEventListener('wheel', (ev) => {
      ev.preventDefault();
      zoomBy(ev.deltaY > 0 ? 1.15 : 0.87);
    }, { passive: false });

    svg.addEventListener('pointerdown', (ev) => {
      if (planUi.tool === 'pan') {
        dragStart = [ev.clientX, ev.clientY];
        vbStart = [...planUi.vb];
        svg.setPointerCapture(ev.pointerId);
      }
    });

    svg.addEventListener('pointermove', (ev) => {
      if (!dragStart || !vbStart) return;
      const rect = svg.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const dx = (ev.clientX - dragStart[0]) * (vbStart[2] / rect.width);
      const dy = (ev.clientY - dragStart[1]) * (vbStart[3] / rect.height);
      planUi.vb = [vbStart[0] - dx, vbStart[1] - dy, vbStart[2], vbStart[3]];
      svg.setAttribute('viewBox', planUi.vb.join(' '));
    });

    svg.addEventListener('pointerup', () => {
      dragStart = null;
      vbStart = null;
    });

    svg.addEventListener('click', async (ev) => {
      if (planUi.tool === 'pan') return;
      const pt = clientToSvg(ev.clientX, ev.clientY);
      if (planUi.tool === 'cal') {
        if (planUi.calPts.length >= 2) planUi.calPts = [];
        planUi.calPts.push(pt);
        planUi.notice = planUi.calPts.length === 1
          ? 'Now tap the second end of the known dimension.'
          : 'Enter the printed dimension below and click Set scale.';
        renderPlansView(container, appState, callbacks);
      } else if (planUi.tool === 'line') {
        if (!activeScale) return;
        planUi.draftPts.push(pt);
        if (planUi.draftPts.length === 2) {
          const px = distPx(planUi.draftPts[0], planUi.draftPts[1]);
          const ft = px / activeScale.pxPerFt;
          const labelInput = container.querySelector('#tkMeasLabel');
          const label = (labelInput && labelInput.value.trim()) || `Line ${sheetMeasurements.length + 1}`;
          const ptsRounded = planUi.draftPts.map(([x, y]) => [Math.round(x * 10) / 10, Math.round(y * 10) / 10]);
          planUi.draftPts = [];
          try {
            const res = await saveJobState(job, {
              kind: 'measurement',
              target_id: `meas-${Date.now().toString(36)}`,
              value: {
                sheet_id: activeSheet.sheet_id,
                mode: 'line',
                points: ptsRounded,
                ft: Math.round(ft * 100) / 100,
                px_per_ft: Math.round(activeScale.pxPerFt * 10000) / 10000,
                label,
              },
              via: 'touch',
              revision_hash: detail && detail.revision_hash,
            });
            appState.jobState = res.state;
            planUi.lastResult = { mode: 'line', ft, label };
            planUi.notice = `Saved: ${label} = ${fmtFtIn(ft)} (${fmtNum(ft, 2)} ft)`;
            renderPlansView(container, appState, callbacks);
          } catch (err) {
            callbacks.handleError(err);
          }
        } else {
          planUi.notice = 'Tap the second point to finish the line measurement.';
          renderPlansView(container, appState, callbacks);
        }
      } else if (planUi.tool === 'area') {
        if (!activeScale) return;
        planUi.draftPts.push(pt);
        planUi.notice = `${planUi.draftPts.length} corner(s) placed. Add corners, then click Close area.`;
        renderPlansView(container, appState, callbacks);
      }
    });
  }
}

async function finishAreaMeasurement(container, appState, activeSheet, activeScale, callbacks) {
  const { job, detail, planUi } = appState;
  if (!activeScale || planUi.draftPts.length < 3) return;
  const areaPx2 = polygonAreaPx2(planUi.draftPts);
  const perimPx = polygonPerimeterPx(planUi.draftPts);
  const sqft = areaPx2 / (activeScale.pxPerFt * activeScale.pxPerFt);
  const perimFt = perimPx / activeScale.pxPerFt;
  const labelInput = container.querySelector('#tkMeasLabel');
  const label = (labelInput && labelInput.value.trim()) || `Area ${((appState.jobState && appState.jobState.measurements) || []).length + 1}`;
  const ptsRounded = planUi.draftPts.map(([x, y]) => [Math.round(x * 10) / 10, Math.round(y * 10) / 10]);
  planUi.draftPts = [];
  try {
    const res = await saveJobState(job, {
      kind: 'measurement',
      target_id: `area-${Date.now().toString(36)}`,
      value: {
        sheet_id: activeSheet.sheet_id,
        mode: 'area',
        points: ptsRounded,
        sqft: Math.round(sqft * 10) / 10,
        perimeter_ft: Math.round(perimFt * 10) / 10,
        px_per_ft: Math.round(activeScale.pxPerFt * 10000) / 10000,
        label,
      },
      via: 'touch',
      revision_hash: detail && detail.revision_hash,
    });
    appState.jobState = res.state;
    planUi.lastResult = { mode: 'area', sqft, perimFt, label };
    planUi.notice = `Saved: ${label} = ${fmtNum(sqft, 1)} sq ft (${fmtNum(perimFt, 1)} lf perimeter)`;
    renderPlansView(container, appState, callbacks);
  } catch (err) {
    callbacks.handleError(err);
  }
}

function render2dBody(appState, sheets, activeSheet, activeScale, sheetMeasurements, proofs) {
  const { job, rev, detail, planUi } = appState;
  if (!sheets.length || !activeSheet || !activeSheet.image_id) {
    return `
      <div class="tk-card">
        <div class="tk-card__head"><h2>No plan PDF sheets on this job</h2></div>
        <p class="tk-muted">This takeoff does not have rendered PDF plan sheets yet (for example, it came from site photos or owner notes). Interactive sheet measuring becomes available automatically when a PDF plan set is processed.</p>
        ${proofs.length ? `
          <div class="tk-label" style="margin-top:14px">Available proof images (${proofs.length})</div>
          <div class="tk-proof-strip">
            ${proofs.map((pid) => `
              <button type="button" class="tk-proof-thumb" data-open-proof="${esc(pid)}" data-proof-cap="${esc(pid)}">
                <img src="${esc(proofUrl(job, rev, pid))}" alt="${esc(pid)}" loading="lazy">
                <span>${esc(pid)}</span>
              </button>
            `).join('')}
          </div>
        ` : ''}
      </div>
    `;
  }

  const readOnly = Boolean(appState.readOnly);
  const wPx = Number(activeSheet.width_px) || 1200;
  const hPx = Number(activeSheet.height_px) || 800;
  const imgHref = sheetUrl(job, rev, activeSheet.image_id);
  const strokeW = Math.max(2, wPx / 420);
  const dotR = Math.max(5, wPx / 180);
  const fontSz = Math.max(14, wPx / 62);
  const pillR = Math.max(15, Math.round(wPx / 92));
  const pillFontSz = Math.round(pillR * 1.05);
  const regions = layoutRegionPills(collectSheetRegions(detail, activeSheet), wPx, hPx, pillR);
  const idx = sheets.findIndex((s) => s.sheet_id === activeSheet.sheet_id);
  const showFull = Boolean(planUi.showFullLabels);

  // Build SVG overlays: compact numbered pills by default (no text collisions); toggle reveals readable full labels.
  const regionSvg = regions.map((r) => {
    const noteSummary = r.notes.slice(0, 2).join(' · ');
    const shortLbl = r.label.length > 42 ? `${r.label.slice(0, 41)}…` : r.label;
    const tagW = Math.min(wPx * 0.42, Math.max(pillR * 4.5, (shortLbl.length + 4) * (fontSz * 0.48)));
    const tagH = Math.round(fontSz * 1.18);
    const tagX = Math.max(8, Math.min(wPx - tagW - 8, r.pillX + pillR + 8));
    const tagY = Math.max(8, Math.min(hPx - tagH - 8, r.pillY - tagH / 2));
    return `
    <g class="tk-region" data-region-idx="${r.idx}" data-region-label="${esc(r.label)}" data-region-note="${esc(noteSummary)}" tabindex="0" role="button" aria-label="Region ${r.idx}: ${esc(r.label)}">
      <title>#${r.idx} ${esc(r.label)}${noteSummary ? ` — ${esc(noteSummary)}` : ''}</title>
      <rect class="tk-region-box" x="${r.x}" y="${r.y}" width="${r.w}" height="${r.h}" fill="var(--tk-region-fill)" stroke="var(--tk-region-stroke)" stroke-width="${strokeW}"/>
      <circle class="tk-region-pill" cx="${r.pillX}" cy="${r.pillY}" r="${pillR}" fill="var(--tk-region-stroke)" stroke="var(--surface, #ffffff)" stroke-width="${Math.max(2, strokeW * 0.9)}"/>
      <text x="${r.pillX}" y="${r.pillY + pillFontSz * 0.36}" text-anchor="middle" fill="#ffffff" font-size="${pillFontSz}" font-weight="700" pointer-events="none">${r.idx}</text>
      ${showFull ? `
        <rect x="${tagX}" y="${tagY}" width="${tagW}" height="${tagH}" rx="${Math.round(tagH * 0.25)}" fill="var(--surface, #ffffff)" fill-opacity="0.94" stroke="var(--tk-region-stroke)" stroke-width="${Math.max(1.5, strokeW * 0.6)}"/>
        <text x="${tagX + 10}" y="${tagY + tagH * 0.68}" fill="var(--on-surface, #1d1810)" font-size="${Math.round(fontSz * 0.72)}" font-weight="700" pointer-events="none">${esc(`#${r.idx} ${shortLbl}`)}</text>
      ` : ''}
    </g>
  `;
  }).join('');

  const savedMeasSvg = sheetMeasurements.map((m) => {
    const v = m.value || {};
    const pts = Array.isArray(v.points) ? v.points : [];
    if (v.mode === 'line' && pts.length === 2) {
      const mx = (pts[0][0] + pts[1][0]) / 2;
      const my = (pts[0][1] + pts[1][1]) / 2;
      return `
        <g data-saved-meas="${esc(m.target_id)}">
          <line x1="${pts[0][0]}" y1="${pts[0][1]}" x2="${pts[1][0]}" y2="${pts[1][1]}" stroke="var(--tk-measure-stroke)" stroke-width="${strokeW * 1.4}"/>
          <circle cx="${pts[0][0]}" cy="${pts[0][1]}" r="${dotR}" fill="var(--tk-measure-stroke)"/>
          <circle cx="${pts[1][0]}" cy="${pts[1][1]}" r="${dotR}" fill="var(--tk-measure-stroke)"/>
          <rect x="${mx - fontSz * 3}" y="${my - fontSz * 1.35}" width="${fontSz * 6}" height="${fontSz * 1.4}" rx="4" fill="var(--surface)" stroke="var(--tk-measure-stroke)" stroke-width="1.5"/>
          <text x="${mx}" y="${my - fontSz * 0.35}" text-anchor="middle" fill="var(--on-surface)" font-size="${fontSz}" font-weight="700">${esc(fmtFtIn(Number(v.ft)))}</text>
        </g>
      `;
    }
    if (v.mode === 'area' && pts.length >= 3) {
      const polyStr = pts.map((p) => `${p[0]},${p[1]}`).join(' ');
      const cx = pts.reduce((a, p) => a + p[0], 0) / pts.length;
      const cy = pts.reduce((a, p) => a + p[1], 0) / pts.length;
      return `
        <g data-saved-meas="${esc(m.target_id)}">
          <polygon points="${polyStr}" fill="var(--tk-measure-fill)" stroke="var(--tk-measure-stroke)" stroke-width="${strokeW * 1.4}"/>
          <rect x="${cx - fontSz * 4}" y="${cy - fontSz * 0.9}" width="${fontSz * 8}" height="${fontSz * 1.5}" rx="4" fill="var(--surface)" stroke="var(--tk-measure-stroke)" stroke-width="1.5"/>
          <text x="${cx}" y="${cy + fontSz * 0.2}" text-anchor="middle" fill="var(--on-surface)" font-size="${fontSz}" font-weight="700">${esc(fmtNum(Number(v.sqft), 1))} sq ft</text>
        </g>
      `;
    }
    return '';
  }).join('');

  const calSvg = planUi.calPts.length ? `
    <g data-cal-overlay="1">
      ${planUi.calPts.length === 2 ? `<line x1="${planUi.calPts[0][0]}" y1="${planUi.calPts[0][1]}" x2="${planUi.calPts[1][0]}" y2="${planUi.calPts[1][1]}" stroke="var(--bad)" stroke-width="${strokeW * 1.6}" stroke-dasharray="${strokeW * 3} ${strokeW * 2}"/>` : ''}
      ${planUi.calPts.map((p) => `<circle cx="${p[0]}" cy="${p[1]}" r="${dotR * 1.2}" fill="var(--bad)"/>`).join('')}
    </g>
  ` : '';

  const draftSvg = planUi.draftPts.length ? `
    <g data-draft-overlay="1">
      ${planUi.draftPts.length >= 2 ? `<polyline points="${planUi.draftPts.map((p) => `${p[0]},${p[1]}`).join(' ')}" fill="${planUi.tool === 'area' ? 'var(--tk-measure-fill)' : 'none'}" stroke="var(--tk-measure-stroke)" stroke-width="${strokeW * 1.4}" stroke-dasharray="${strokeW * 2} ${strokeW * 2}"/>` : ''}
      ${planUi.draftPts.map((p) => `<circle cx="${p[0]}" cy="${p[1]}" r="${dotR}" fill="var(--tk-measure-stroke)"/>`).join('')}
    </g>
  ` : '';

  const last = planUi.lastResult;
  const lastHtml = last
    ? (last.mode === 'area'
      ? `<div class="tk-measure-reading tk-num" data-measure-last>${esc(fmtNum(last.sqft, 1))} sq ft</div><div class="tk-muted">${esc(last.label)} · perimeter ${esc(fmtNum(last.perimFt, 1))} lf</div>`
      : `<div class="tk-measure-reading tk-num" data-measure-last>${esc(fmtFtIn(last.ft))}</div><div class="tk-muted">${esc(last.label)} · ${esc(fmtNum(last.ft, 2))} ft</div>`)
    : `<div class="tk-muted" data-measure-last>No new measurement yet on this sheet.</div>`;

  return `
    <div class="tk-plans-layout">
      <!-- Left: Sheet list -->
      <div class="tk-card" style="padding:12px">
        <div class="tk-card__head" style="margin-bottom:8px">
          <h3>Sheets (${sheets.length})</h3>
        </div>
        <div class="tk-sheet-list">
          ${sheets.map((s) => `
            <button type="button" class="tk-sheet-btn" data-sheet-id="${esc(s.sheet_id)}" aria-current="${s.sheet_id === activeSheet.sheet_id ? 'true' : 'false'}">
              <span><strong>${esc(s.sheet_id)}</strong>${s.page != null ? ` · p.${esc(s.page)}` : ''}</span>
              <span class="tk-sheet-btn__title">${esc(s.title || 'Plan sheet')}</span>
            </button>
          `).join('')}
        </div>
      </div>

      <!-- Center: Interactive SVG plan canvas -->
      <div class="tk-card" style="padding:12px">
        <div class="tk-canvas-toolbar">
          <div class="tk-toolbar-group">
            <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" id="tkPrevSheet" ${idx <= 0 ? 'disabled' : ''}>Prev</button>
            <strong>${esc(activeSheet.sheet_id)}</strong>
            <span class="tk-muted">(${idx + 1} / ${sheets.length})</span>
            <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" id="tkNextSheet" ${idx >= sheets.length - 1 ? 'disabled' : ''}>Next</button>
          </div>
          <div class="tk-toolbar-group">
            <button type="button" class="tk-btn tk-btn--sm ${planUi.tool === 'pan' ? 'tk-btn--active' : 'tk-btn--outline'}" data-tool="pan">Pan</button>
            ${readOnly ? '' : `
              <button type="button" class="tk-btn tk-btn--sm ${planUi.tool === 'cal' ? 'tk-btn--active' : 'tk-btn--outline'}" data-tool="cal" data-write-control="1">Set Scale</button>
              <button type="button" class="tk-btn tk-btn--sm ${planUi.tool === 'line' ? 'tk-btn--active' : 'tk-btn--outline'}" data-tool="line" data-write-control="1">Measure Line</button>
              <button type="button" class="tk-btn tk-btn--sm ${planUi.tool === 'area' ? 'tk-btn--active' : 'tk-btn--outline'}" data-tool="area" data-write-control="1">Measure Area</button>
            `}
            ${regions.length ? `<button type="button" class="tk-btn tk-btn--sm ${showFull ? 'tk-btn--active' : 'tk-btn--outline'}" id="tkOverlayToggle" aria-pressed="${showFull ? 'true' : 'false'}">Overlay labels</button>` : ''}
            <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" id="tkZoomOut" aria-label="Zoom out">-</button>
            <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" id="tkZoomFit">Fit</button>
            <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" id="tkZoomIn" aria-label="Zoom in">+</button>
          </div>
        </div>
        <div class="tk-stage" id="tkPlanStage" data-tool="${esc(planUi.tool)}">
          <svg id="tkPlanSvg" class="tk-plan-svg" viewBox="${planUi.vb.join(' ')}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Plan sheet ${esc(activeSheet.sheet_id)}">
            <image href="${esc(imgHref)}" x="0" y="0" width="${wPx}" height="${hPx}"/>
            ${regionSvg}
            ${savedMeasSvg}
            ${calSvg}
            ${draftSvg}
          </svg>
          <div class="tk-region-tip" id="tkRegionTip" role="status" aria-live="polite" hidden></div>
        </div>
      </div>

      <!-- Right: Scale + Measurement Inspector & Ledger -->
      <div class="tk-card" style="padding:14px">
        <div class="tk-card__head" style="margin-bottom:8px">
          <h3>${readOnly ? 'Sheet Inspector' : 'Measure Tools'}</h3>
        </div>
        <div class="tk-measure-box" data-scale-status="${activeScale ? 'ready' : 'unset'}">
          <div class="tk-label">Sheet Scale</div>
          ${activeScale
            ? `<div><span class="tk-pill tk-pill--ok">Scale ready</span></div><p class="tk-muted" style="margin:6px 0 8px;font-size:0.85rem" data-scale-label>${esc(activeScale.label)}</p>${readOnly ? '' : '<button type="button" class="tk-btn tk-btn--sm tk-btn--outline" id="tkCalRedo" data-write-control="1">Recalibrate scale</button>'}`
            : `<div><span class="tk-pill tk-pill--warn">Scale not locked</span></div><p class="tk-muted" style="margin:6px 0 8px;font-size:0.85rem">${readOnly ? 'Scale is not locked on this sheet.' : 'Tap <strong>Set Scale</strong>, click two ends of a printed dimension, and enter its length.'}</p>`}
        </div>

        ${regions.length ? `
          <div class="tk-measure-box" data-region-legend>
            <div class="tk-label">Evidence Regions (${regions.length})</div>
            <div class="tk-muted" style="font-size:0.78rem;margin-bottom:4px">Hover or tap a numbered marker to inspect.</div>
            <div class="tk-region-legend">
              ${regions.map((r) => `
                <button type="button" class="tk-region-legend__btn" data-region-idx="${r.idx}">
                  <span class="tk-region-tip__num">${r.idx}</span>
                  <span>${esc(r.label)}</span>
                </button>
              `).join('')}
            </div>
          </div>
        ` : ''}

        ${planUi.notice ? `<div class="tk-measure-box" role="status">${esc(planUi.notice)}</div>` : ''}

        ${!readOnly && planUi.tool === 'cal' && planUi.calPts.length === 2 ? `
          <form id="tkCalForm" class="tk-measure-box">
            <div class="tk-label">Enter printed dimension</div>
            <div style="display:flex;gap:8px;margin:8px 0">
              <input class="tk-input" name="ft" type="number" min="0" step="any" placeholder="Feet" aria-label="Feet" style="width:100%" required>
              <input class="tk-input" name="in" type="number" min="0" max="11.99" step="0.5" placeholder="In" aria-label="Inches" style="width:90px" value="0">
            </div>
            <div style="display:flex;gap:8px">
              <button type="submit" class="tk-btn tk-btn--sm tk-btn--primary" data-write-control="1">Save scale</button>
              <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" id="tkCalRedo" data-write-control="1">Redo points</button>
            </div>
          </form>
        ` : ''}

        ${!readOnly && (planUi.tool === 'line' || planUi.tool === 'area') && activeScale ? `
          <div class="tk-measure-box">
            <label class="tk-label" for="tkMeasLabel">Label (optional)</label>
            <input class="tk-input" id="tkMeasLabel" type="text" placeholder="e.g. South wall or Roof section A" style="width:100%;margin-bottom:8px">
            ${planUi.tool === 'area' ? `
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                <button type="button" class="tk-btn tk-btn--sm tk-btn--primary" id="tkClosePoly" data-write-control="1" ${planUi.draftPts.length < 3 ? 'disabled' : ''}>Close area (${planUi.draftPts.length} pts)</button>
                <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" id="tkCancelDraft">Clear</button>
              </div>
            ` : `<p class="tk-muted" style="margin:0;font-size:0.84rem">Tap 2 points on the plan to record a linear measurement.</p>`}
          </div>
        ` : ''}

        ${readOnly ? '' : `
          <div class="tk-measure-box">
            <div class="tk-label">Latest Reading</div>
            ${lastHtml}
          </div>
        `}

        <div class="tk-label">Saved on ${esc(activeSheet.sheet_id)} (${sheetMeasurements.length})</div>
        <div data-measure-ledger>
          ${sheetMeasurements.length ? sheetMeasurements.slice().reverse().map((m) => {
            const v = m.value || {};
            const reading = v.mode === 'area'
              ? `${fmtNum(Number(v.sqft), 1)} sq ft`
              : `${fmtFtIn(Number(v.ft))} (${fmtNum(Number(v.ft), 2)} ft)`;
            return `
              <div class="tk-ledger-row">
                <div>
                  <strong>${esc(v.label || m.target_id)}</strong>
                  <div class="tk-muted" style="font-size:0.78rem">${esc(v.mode === 'area' ? 'Area' : 'Line')}</div>
                </div>
                <span class="tk-mono"><strong>${esc(reading)}</strong></span>
              </div>
            `;
          }).join('') : '<p class="tk-muted" style="font-size:0.86rem">Measurements you take on this sheet will appear here and persist across reloads.</p>'}
        </div>
      </div>
    </div>
  `;
}

function render3dCard(has3d) {
  if (!has3d) {
    return `
      <div class="tk-card">
        <div class="tk-card__head"><h2>3D Model — Phase 2 (not generated for this job yet)</h2></div>
        <p class="tk-muted">This takeoff is in <strong>Phase 1 (Accurate takeoff)</strong>. When a verified 3D building model (<code>model.glb</code>) is published for this revision, the interactive Three.js viewer activates here automatically with zero external requests.</p>
      </div>
    `;
  }
  return `
    <div class="tk-card">
      <div class="tk-card__head"><h2>3D Building Model</h2><span class="tk-pill tk-pill--ok">Phase 2 · Interactive</span></div>
      <div class="tk-3d-stage" id="tk3dStage">Loading 3D model...</div>
    </div>
  `;
}

async function mount3dViewer(stage, job, rev) {
  if (!stage) return;
  try {
    const THREE = await import('three');
    const { OrbitControls } = await import('three/addons/controls/OrbitControls.js');
    const { GLTFLoader } = await import('three/addons/loaders/GLTFLoader.js');
    stage.innerHTML = '';
    const w = stage.clientWidth || 720;
    const h = stage.clientHeight || 480;
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setSize(w, h);
    stage.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(45, w / h, 0.1, 2000);
    camera.position.set(24, 18, 24);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    scene.add(new THREE.AmbientLight(0xffffff, 0.85));
    const dir = new THREE.DirectionalLight(0xffffff, 0.75);
    dir.position.set(20, 40, 15);
    scene.add(dir);

    const fetcher = typeof globalThis.authFetch === 'function' ? globalThis.authFetch : fetch;
    const res = await fetcher(modelUrl(job, rev), { credentials: 'same-origin' });
    if (!res.ok) throw new Error(`Model unavailable (${res.status})`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const loader = new GLTFLoader();
    loader.load(url, (gltf) => {
      scene.add(gltf.scene);
      URL.revokeObjectURL(url);
      const box = new THREE.Box3().setFromObject(gltf.scene);
      const center = box.getCenter(new THREE.Vector3());
      controls.target.copy(center);
      controls.update();
    }, undefined, (err) => {
      URL.revokeObjectURL(url);
      stage.innerHTML = `<p class="tk-muted">3D model could not load (${esc(err && err.message || 'error')}).</p>`;
    });

    const loop = () => {
      if (!document.body.contains(renderer.domElement)) {
        renderer.dispose();
        return;
      }
      controls.update();
      renderer.render(scene, camera);
      requestAnimationFrame(loop);
    };
    loop();
  } catch (err) {
    stage.innerHTML = `<p class="tk-muted">3D viewer unavailable (${esc(err && err.message || 'error')}). All 2D numbers remain unaffected.</p>`;
  }
}

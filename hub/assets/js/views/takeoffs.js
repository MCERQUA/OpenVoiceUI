/* ==========================================================================
   TAKEOFFS — JamDash native Phase-1 Takeoff Dashboard (#/takeoffs,
   #/takeoffs/<job>/<tab>, #/takeoffs/measurements|plans|questions|revisions|export,
   #/takeoffs/new).

   Follows Mike's 2026-12-14 GO + Addenda 1-3 (host 037, 039, 040, 041) and
   JamDash x Takeoff contract (PR #165/#166):
     - Lives natively INSIDE JamDash using tokens.css + ui.js components only
       (zero redesign-v3 blue overrides, zero off-palette hues, zero standalone canvas links).
     - Collapsible Takeoffs sub-menu (<= 2 levels deep, 44px+ targets, server-persisted).
     - Real measurements front & center (sq ft totals, items, confidence popup,
       scope rows, openings, plans/proofs, revisions, quantities-only export);
       owner questions sit as ONE tab/panel, never the whole page.
     - Fixture mode renders public/data/takeoffs*.json with "Sample data" banner;
       live mode reads /api/biz/v1/takeoff/... and NEVER falls back to fixtures.
     - Truthful status: Received (never Measuring) when no projection exists / paused;
       Checking for unknown; internal word never leaked ("Needs review" shown instead).
     - Zero prices / dollar figures anywhere. Zero browser storage.
   ========================================================================== */

import { pageHead, tiles, block, empty, pill, filterbar, demobar, note, stepper, esc, icon } from '../ui.js';
import { normalize } from '../adapters.js';

const JOB_ID_RE = /^[a-z0-9][a-z0-9-]{2,63}$/;
/* An assumption's source/reason can be a string or a structured object (e.g. {sheet, note}); never print [object Object]. */
function plainRef(v) {
  if (v == null || v === '') return '';
  if (typeof v === 'string' || typeof v === 'number') return String(v);
  if (Array.isArray(v)) return v.map(plainRef).filter(Boolean).join(', ');
  if (typeof v === 'object') {
    const t = v.text || v.note || v.label || v.title || v.name || v.statement || v.reason;
    if (t) return plainRef(t);
    const sheet = v.sheet || v.sheet_ref || v.sheet_id;
    const doc = v.doc || v.document || v.file || v.page;
    return [sheet ? `Sheet ${plainRef(sheet)}` : '', doc ? plainRef(doc) : ''].filter(Boolean).join(' ');
  }
  return '';
}

const TAKEOFF_TABS = new Set(['measurements', 'plans', 'questions', 'revisions', 'export']);
const COMP_LABELS = {
  S: 'Source legibility',
  K: 'Scale certainty',
  A: 'Method agreement',
  R: 'Scope rules',
  O: 'Owner figure',
  H: 'History'
};

export function parseTakeoffHashJob(hashStr = '') {
  const raw = String(hashStr || '').replace(/^#?\/?/, '').split('?')[0].replace(/\/$/, '');
  const parts = raw.split('/').filter(Boolean);
  if (parts.length >= 2 && parts[0] === 'takeoffs' && parts[1] && parts[1] !== 'new' && !TAKEOFF_TABS.has(parts[1])) {
    return parts[1];
  }
  return null;
}

export function parseTakeoffHashTab(hashStr = '') {
  const raw = String(hashStr || '').replace(/^#?\/?/, '').split('?')[0].replace(/\/$/, '');
  const parts = raw.split('/').filter(Boolean);
  if (parts.length >= 3 && parts[0] === 'takeoffs' && TAKEOFF_TABS.has(parts[2])) {
    return parts[2];
  }
  if (parts.length === 2 && parts[0] === 'takeoffs' && TAKEOFF_TABS.has(parts[1])) {
    return parts[1];
  }
  return 'measurements';
}

function parseHashRev(hashStr = '') {
  const q = String(hashStr || '').split('?')[1] || '';
  if (!q) return null;
  try {
    const rev = new URLSearchParams(q).get('rev');
    return rev && /^rev-[a-z0-9-]+$/i.test(rev) ? rev : null;
  } catch (_) {
    return null;
  }
}

function showTestJobsEnabled() {
  if (typeof location === 'undefined') return false;
  try {
    const qs = new URLSearchParams(location.search || '');
    if (qs.get('test') === '1') return true;
    const hq = String(location.hash || '').split('?')[1] || '';
    return new URLSearchParams(hq).get('test') === '1';
  } catch (_) {
    return false;
  }
}

function statusPillKind(status) {
  if (status === 'done') return 'ok';
  if (status === 'needs_review') return 'warn';
  if (status === 'failed') return 'bad';
  if (status === 'processing') return 'info';
  return 'neutral';
}

function bandPillKind(band, pct = null) {
  const b = String(band || '').toLowerCase();
  if (b === 'green') return 'ok';
  if (b === 'amber') return 'warn';
  if (b === 'red') return 'bad';
  if (Number.isFinite(pct)) return pct >= 85 ? 'ok' : pct >= 60 ? 'warn' : 'bad';
  return 'neutral';
}

function bandLabel(band, pct) {
  const b = band === 'green' ? 'High' : band === 'amber' ? 'Medium' : band === 'red' ? 'Low' : (Number.isFinite(pct) ? (pct >= 85 ? 'High' : pct >= 60 ? 'Medium' : 'Low') : 'Checking');
  return Number.isFinite(pct) ? `${b} (${Math.round(pct)}%)` : b;
}

export function jobPhaseInfo(obj, detailData = null) {
  const raw = (detailData && detailData.phase) || (obj && obj.phase);
  const norm = raw != null ? String(raw).trim().toLowerCase() : '';
  if (norm === '3' || norm === 'phase_3' || norm === 'phase3' || norm === 'polish') {
    return { num: 3, label: 'Phase 3 · Polish', kind: 'info' };
  }
  if (norm === '2' || norm === 'phase_2' || norm === 'phase2' || norm === '3d') {
    return { num: 2, label: 'Phase 2 · 3D visual', kind: 'info' };
  }
  if (norm === '1' || norm === 'phase_1' || norm === 'phase1' || norm === 'accurate') {
    return { num: 1, label: 'Phase 1 · Accurate takeoff', kind: 'ok' };
  }
  const has3d = Boolean((detailData && detailData.has_model === true) || (obj && obj.has_model === true));
  if (has3d) return { num: 2, label: 'Phase 2 · 3D visual', kind: 'info' };
  const hasRev = Boolean((obj && obj.rev && obj.rev !== 'rev-0') || (detailData && Array.isArray(detailData.items) && detailData.items.length));
  if (hasRev) return { num: 1, label: 'Phase 1 · Accurate takeoff', kind: 'ok' };
  return { num: 1, label: 'Phase 1 · Received', kind: 'neutral' };
}

function phasePill(obj, detailData = null) {
  const p = jobPhaseInfo(obj, detailData);
  return `<span data-takeoff-phase="${p.num}">${pill(p.label, p.kind)}</span>`;
}

function formatShortDate(iso) {
  if (!iso || typeof iso !== 'string') return '—';
  const m = iso.match(/^(\d{4}-\d{2}-\d{2})/);
  return m ? m[1] : iso.slice(0, 16);
}

function formatNumber(n) {
  if (!Number.isFinite(n)) return '0';
  return Number(n).toLocaleString('en-US', { maximumFractionDigits: 1 });
}

function proofSrc(ctx, proofId) {
  if (!ctx || !ctx.job || !ctx.rev || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(String(proofId || ''))) return '';
  return `/api/biz/v1/takeoff/jobs/${encodeURIComponent(ctx.job)}/rev/${encodeURIComponent(ctx.rev)}/proof/${encodeURIComponent(proofId)}`;
}

function proofImg(ctx, proofId, caption, opts = {}) {
  const src = proofSrc(ctx, proofId);
  if (!src) return '';
  if (opts.thumb) {
    const capText = caption ? String(caption) : '';
    return `<a class="takeoff-proof takeoff-proof--thumb" href="${esc(src)}" target="_blank" rel="noopener" title="${esc(capText || 'Open full-size plan proof')}"><img class="takeoff-proof__img" data-takeoff-proof loading="lazy" alt="${esc(capText || 'Plan crop showing how this was measured')}" src="${esc(src)}">${capText ? `<span class="takeoff-proof__cap">${esc(capText)}</span>` : ''}</a>`;
  }
  return `<a class="takeoff-proof" href="${esc(src)}" target="_blank" rel="noopener"><img class="takeoff-proof__img" data-takeoff-proof loading="lazy" alt="${esc(caption || 'Plan crop showing how this was measured')}" src="${esc(src)}"></a>`;
}

function renderStages(job) {
  const hasProjection = job.has_projection !== false;
  const noActiveMeasure = !hasProjection || job.status === 'queued' || job.no_projection === true;
  if (noActiveMeasure) {
    return `
      <div class="takeoff-stages" data-takeoff-stages="received-only">
        ${stepper(['Received', 'Sheet check', 'Review', 'Done'], 0)}
        <p class="takeoff-stage-note">${esc(job.next_step_plain || "Received — we'll start as soon as we can.")}</p>
      </div>`;
  }
  const stages = Array.isArray(job.stages) && job.stages.length ? job.stages : [
    { id: 'received', label: 'Received', state: 'done' },
    { id: 'sheet_check', label: 'Sheet check', state: job.status === 'processing' ? 'current' : 'done' },
    { id: 'measuring', label: 'Measuring', state: job.status === 'processing' ? 'pending' : 'done' },
    { id: 'review', label: 'Needs review', state: job.status === 'needs_review' ? 'current' : (job.status === 'done' ? 'done' : 'pending') },
    { id: 'done', label: 'Done', state: job.status === 'done' ? 'done' : 'pending' }
  ];
  const labels = stages.map(s => String(s.label || s.id || 'Step'));
  let curIdx = stages.findIndex(s => s.state === 'current');
  if (curIdx < 0) {
    const allDone = stages.every(s => s.state === 'done');
    curIdx = allDone ? stages.length : Math.max(0, stages.findIndex(s => s.state !== 'done'));
  }
  return `
    <div class="takeoff-stages" data-takeoff-stages="server">
      ${stepper(labels, curIdx)}
      ${job.next_step_plain ? `<p class="takeoff-stage-note">${esc(job.next_step_plain)}</p>` : ''}
    </div>`;
}

function formatFileSize(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function renderPreviousFiles(files) {
  const list = Array.isArray(files) ? files : [];
  if (!list.length) return '';
  return `<ul class="takeoff-prevfiles" data-takeoff-prevfiles>${list.map(f => {
    const meta = [f.kind, formatFileSize(f.bytes)].filter(Boolean).join(' · ');
    return `<li class="takeoff-prevfile">${icon('description')}<span class="takeoff-prevfile__name">${esc(f.name)}</span>${meta ? `<span class="takeoff-prevfile__meta">${esc(meta)}</span>` : ''}</li>`;
  }).join('')}</ul>`;
}

function renderProcessControl(j) {
  if (!j.process_action) return '';
  return `<div class="takeoff-process">
    <button type="button" class="btn btn--primary takeoff-process__btn" data-takeoff-process="${esc(j.job)}">${esc(j.process_action.label)}</button>
    <span class="takeoff-process__status" data-takeoff-process-status role="status" aria-live="polite"></span>
  </div>`;
}

function renderPreviousRow(j) {
  const dateText = j.updated ? `Updated ${formatShortDate(j.updated)}` : (j.created ? `Created ${formatShortDate(j.created)}` : '');
  const count = Number.isFinite(j.file_count) ? j.file_count : (j.files || []).length;
  const metaParts = [dateText, count ? `${count} file${count === 1 ? '' : 's'}` : ''].filter(Boolean);
  return `<div class="takeoff-row takeoff-row--previous" data-takeoff-row="${esc(j.job)}" data-takeoff-bucket="active" data-takeoff-status="previous">
    <div class="takeoff-row__icon">${icon('history')}</div>
    <div class="takeoff-row__main">
      <div class="takeoff-row__top">
        <a class="takeoff-row__title" href="#/takeoffs/${encodeURIComponent(j.job)}">${esc(j.title || j.job)}</a>
        ${pill(j.status_label, 'neutral')}
        ${phasePill(j)}
      </div>
      ${j.next_step_plain ? `<div class="takeoff-row__next">${esc(j.next_step_plain)}</div>` : ''}
      ${metaParts.length ? `<div class="takeoff-row__meta">${esc(metaParts.join(' · '))}</div>` : ''}
      ${renderPreviousFiles(j.files)}
      ${renderProcessControl(j)}
    </div>
  </div>`;
}

function filterBucketFor(status) {
  if (status === 'needs_review' || status === 'failed') return 'attention';
  if (status === 'processing' || status === 'queued' || status === 'unknown' || status === 'previous') return 'active';
  if (status === 'done') return 'done';
  return 'active';
}

function takeoffSystemHref(jobId = null, rev = null) {
  const params = new URLSearchParams();
  if (jobId) params.set('job', String(jobId));
  if (rev && rev !== 'rev-0') params.set('rev', String(rev));
  params.set('from', 'hub');
  return `/takeoff/?${params.toString()}`;
}

function fmtEngineMoney(n, currency = 'USD') {
  if (n === null || n === undefined || n === '' || typeof n === 'boolean') return null;
  const v = Number(n);
  if (!Number.isFinite(v)) return null;
  const hasCents = Math.abs(v - Math.round(v)) > 0.004;
  const sym = currency && currency !== 'USD' ? `${currency} ` : '$';
  return `${sym}${v.toLocaleString('en-US', {
    minimumFractionDigits: hasCents ? 2 : 0,
    maximumFractionDigits: 2
  })}`;
}

function stagePill(stage) {
  const s = String(stage || '').toLowerCase();
  if (!s) return pill('Earlier record', 'neutral');
  const label = s.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
  if (s === 'accepted' || s === 'approved' || s === 'completed' || s === 'paid') return pill(label, 'ok');
  if (s === 'preliminary_sent' || s === 'hcp_estimate' || s === 'sent') return pill(label, 'info');
  if (s === 'lost' || s === 'declined') return pill(label, 'bad');
  return pill(label, 'neutral');
}

function renderChainSteps(j, linkedBiz) {
  const ch = j && j.chain;
  if (!ch) return '';
  const step = (ok, label) => `<span class="takeoff-chain__step${ok ? ' is-done' : ''}">${icon(ok ? 'check_circle' : 'radio_button_unchecked')}<span>${esc(label)}</span></span>`;
  const quoteLabel = ch.engine_record && linkedBiz && linkedBiz.latest_quote && fmtEngineMoney(linkedBiz.latest_quote.total, linkedBiz.latest_quote.currency)
    ? `Quote ${fmtEngineMoney(linkedBiz.latest_quote.total, linkedBiz.latest_quote.currency)}`
    : 'Quote';
  return `<div class="takeoff-chain" data-takeoff-chain="${esc(j.job)}" data-chain-complete="${ch.complete ? 'true' : 'false'}">
    ${step(ch.plan, 'Plan')}
    <span class="takeoff-chain__sep" aria-hidden="true">→</span>
    ${step(ch.takeoff, 'Takeoff')}
    <span class="takeoff-chain__sep" aria-hidden="true">→</span>
    ${step(ch.verified_marks, 'Verified marks')}
    <span class="takeoff-chain__sep" aria-hidden="true">→</span>
    ${step(ch.engine_record, quoteLabel)}
  </div>`;
}

function renderJobRow(j, bizById = null) {
  if (j.status === 'previous') return renderPreviousRow(j);
  const bucket = filterBucketFor(j.status);
  const linkedBiz = (bizById && j.linked_business_job_id) ? bizById.get(j.linked_business_job_id) : null;
  const trust = j.trust_summary && j.trust_summary.total > 0
    ? `${j.trust_summary.verified}/${j.trust_summary.total} verified`
    : (j.trust_summary && j.trust_summary.needs_review > 0
      ? `${j.trust_summary.needs_review} to review`
      : null);
  const metaParts = [
    j.rev ? j.rev : null,
    j.updated ? `Updated ${formatShortDate(j.updated)}` : (j.created ? `Created ${formatShortDate(j.created)}` : null),
    trust,
    j.source_ref && j.source_ref.title ? `Started from ${j.source_ref.title}` : null,
    j.test_data ? 'Sample' : null
  ].filter(Boolean);

  return `<div class="takeoff-row${j.status === 'done' ? ' takeoff-row--done' : ''}${j.chain && j.chain.complete ? ' takeoff-row--complete' : ''}" data-takeoff-row="${esc(j.job)}" data-takeoff-bucket="${esc(bucket)}" data-takeoff-status="${esc(j.status)}">
    <div class="takeoff-row__icon">${icon(j.status === 'done' ? 'check_circle' : j.status === 'failed' ? 'error' : j.status === 'needs_review' ? 'fact_check' : 'architecture')}</div>
    <div class="takeoff-row__main">
      <div class="takeoff-row__top">
        <a class="takeoff-row__title" href="#/takeoffs/${encodeURIComponent(j.job)}/measurements">${esc(j.title || j.job)}</a>
        ${pill(j.status_label, statusPillKind(j.status))}
        ${j.chain && j.chain.complete ? pill('Complete in new system', 'ok') : ''}
        ${phasePill(j)}
      </div>
      ${j.next_step_plain ? `<div class="takeoff-row__next">${esc(j.next_step_plain)}</div>` : ''}
      ${renderChainSteps(j, linkedBiz)}
      ${metaParts.length ? `<div class="takeoff-row__meta">${esc(metaParts.join(' · '))}</div>` : ''}
    </div>
    <div class="takeoff-row__actions">
      <a class="btn btn--ghost" href="#/takeoffs/${encodeURIComponent(j.job)}/measurements">Summary</a>
      <a class="btn btn--primary" href="${esc(takeoffSystemHref(j.job, j.rev))}" data-open-takeoff-system="${esc(j.job)}">${icon('open_in_new')}Open takeoff system</a>
    </div>
  </div>`;
}

function renderBusinessJobRow(bj) {
  const q = bj.latest_quote;
  const totalStr = q ? fmtEngineMoney(q.total, q.currency) : null;
  const metaParts = [
    bj.customer && bj.customer !== bj.title ? bj.customer : null,
    bj.address || null,
    bj.updated_at ? `Updated ${formatShortDate(bj.updated_at)}` : (bj.created_at ? `Created ${formatShortDate(bj.created_at)}` : null),
    bj.sections_count ? `${bj.sections_count} section${bj.sections_count === 1 ? '' : 's'}` : null,
    bj.quotes_count ? `${bj.quotes_count} quote${bj.quotes_count === 1 ? '' : 's'}` : null
  ].filter(Boolean);

  const startHref = `#/takeoffs/new?from_kind=business_job&from_id=${encodeURIComponent(bj.id)}`;
  const quoteLinesHtml = q && Array.isArray(q.lines) && q.lines.length
    ? `<div class="takeoff-archive-lines">
        <div class="takeoff-archive-subhead">Issued quote ${esc(q.no || '')}${q.issued_at ? ` · ${esc(formatShortDate(q.issued_at))}` : ''} (from tenant quote engine)</div>
        <ul class="takeoff-archive-list">${q.lines.map(ln => {
          const qty = ln.quantity !== null && ln.quantity !== undefined ? `${formatNumber(ln.quantity)}${ln.unit ? ` ${ln.unit}` : ''}` : '';
          const amt = fmtEngineMoney(ln.amount, q.currency);
          return `<li><span>${esc(ln.name)}${qty ? ` · ${esc(qty)}` : ''}</span><strong>${esc(amt || '—')}</strong></li>`;
        }).join('')}${(Array.isArray(q.adders) ? q.adders : []).map(ad => {
          const amt = fmtEngineMoney(ad.amount, q.currency);
          return `<li><span>${esc(ad.label)}</span><strong>${esc(amt || '—')}</strong></li>`;
        }).join('')}</ul>
      </div>`
    : '';
  const sectionsHtml = Array.isArray(bj.sections_summary) && bj.sections_summary.length
    ? `<div class="takeoff-archive-sections">
        <div class="takeoff-archive-subhead">Earlier scope sections</div>
        <ul class="takeoff-archive-list">${bj.sections_summary.map(s =>
          `<li><span>${esc(s.name)}${s.product ? ` · ${esc(s.product.replace(/_/g, ' '))}` : ''}</span><strong>${s.area_sqft !== undefined ? `${esc(formatNumber(s.area_sqft))} sq ft` : '—'}</strong></li>`
        ).join('')}</ul>
      </div>`
    : '';

  return `<div class="takeoff-row takeoff-archive-row" data-archive-row="business_job:${esc(bj.id)}" data-takeoff-bucket="business_jobs">
    <div class="takeoff-row__icon">${icon('request_quote')}</div>
    <div class="takeoff-row__main">
      <div class="takeoff-row__top">
        <span class="takeoff-row__title">${esc(bj.title)}</span>
        ${stagePill(bj.stage)}
        ${totalStr ? pill(totalStr, 'ok') : pill('Not quoted yet', 'neutral')}
        ${bj.is_sample_fixture ? pill('Sample', 'neutral') : ''}
      </div>
      ${metaParts.length ? `<div class="takeoff-row__meta">${esc(metaParts.join(' · '))}</div>` : ''}
      <details class="takeoff-archive-details">
        <summary>View original details</summary>
        <div class="takeoff-archive-details__body">
          <div class="takeoff-archive-kv">
            <span><strong>Record ID:</strong> ${esc(bj.id)}</span>
            ${bj.customer ? `<span><strong>Customer:</strong> ${esc(bj.customer)}</span>` : ''}
            ${bj.address ? `<span><strong>Address:</strong> ${esc(bj.address)}</span>` : ''}
          </div>
          ${bj.notes ? `<p class="takeoff-archive-notes">${esc(bj.notes)}</p>` : ''}
          ${sectionsHtml}
          ${quoteLinesHtml}
        </div>
      </details>
    </div>
    <div class="takeoff-row__actions">
      <a class="btn btn--primary" href="${esc(startHref)}" data-start-from-record="business_job:${esc(bj.id)}">${icon('play_arrow')}Start from this</a>
    </div>
  </div>`;
}

function renderCanvasTakeoffRow(cv) {
  const metaParts = [
    cv.filename,
    cv.updated_at ? `Saved ${formatShortDate(cv.updated_at)}` : null,
    cv.size_bytes ? formatFileSize(cv.size_bytes) : null
  ].filter(Boolean);
  const startHref = `#/takeoffs/new?from_kind=canvas_takeoff&from_id=${encodeURIComponent(cv.id)}`;
  return `<div class="takeoff-row takeoff-archive-row" data-archive-row="canvas_takeoff:${esc(cv.id)}" data-takeoff-bucket="canvas_takeoffs">
    <div class="takeoff-row__icon">${icon('history_edu')}</div>
    <div class="takeoff-row__main">
      <div class="takeoff-row__top">
        <a class="takeoff-row__title" href="${esc(cv.open_url)}" target="_blank" rel="noopener">${esc(cv.title)}</a>
        ${pill('Earlier page', 'neutral')}
      </div>
      ${cv.summary ? `<div class="takeoff-row__next">${esc(cv.summary)}</div>` : ''}
      ${metaParts.length ? `<div class="takeoff-row__meta">${esc(metaParts.join(' · '))}</div>` : ''}
    </div>
    <div class="takeoff-row__actions">
      <a class="btn btn--ghost" href="${esc(cv.open_url)}" target="_blank" rel="noopener" data-open-canvas-takeoff="${esc(cv.id)}">${icon('open_in_new')}View original</a>
      <a class="btn btn--primary" href="${esc(startHref)}" data-start-from-record="canvas_takeoff:${esc(cv.id)}">${icon('play_arrow')}Start from this</a>
    </div>
  </div>`;
}

/* ---------- #/takeoffs (list, or #/takeoffs/<job>/<tab> detail dispatch) ---------- */
export async function list({ api, hash, params } = {}) {
  const currentHash = hash != null ? hash : (typeof location !== 'undefined' ? location.hash : '');
  const jobId = (params && params.jobId) || parseTakeoffHashJob(currentHash);
  if (jobId) {
    const tab = (params && params.tab) || parseTakeoffHashTab(currentHash);
    return detail({ api, jobId, tab, hash: currentHash });
  }

  const live = Boolean(api && api.isLive);
  const head = pageHead({
    eyebrow: 'Takeoffs & quotes',
    title: 'My takeoffs & quotes',
    sub: 'New-system takeoffs, earlier business quotes, and saved takeoff pages for your business — nothing lost.',
    actions: [
      { label: 'JamDash overview', kind: 'ghost', icon: 'space_dashboard', href: '#/home' },
      { label: 'New takeoff', kind: 'ghost', icon: 'upload_file', href: '#/takeoffs/new' },
      { label: 'Open takeoff system', kind: 'primary', icon: 'open_in_new', href: takeoffSystemHref() }
    ]
  });

  // Prefer unified /api/biz/v1/takeoff/archive when available in live mode; gracefully fall back to takeoff.list
  let archive = null;
  let res = null;
  if (live) {
    const archRes = await api.get('takeoff.archive').catch(() => null);
    if (archRes && archRes.ok && archRes.data && Array.isArray(archRes.data.new_system_takeoffs)) {
      archive = archRes.data;
      res = {
        ok: true,
        data: {
          schema_version: 'jamdash_takeoff_index_v1',
          tenant: archive.tenant,
          generated_at: archive.generated_at,
          lane_paused: archive.lane_paused,
          is_sample_fixture: archive.is_sample_fixture,
          jobs: archive.new_system_takeoffs,
          counts: archive.list_counts
        }
      };
    }
  }
  if (!res) {
    res = await api.get('takeoff.list');
  }
  const isNotFound = !res.ok && (res.status === 404 || res.kind === 'not_connected');

  if (isNotFound) {
    return `<div class="takeoffs-page">
      ${head}
      <div data-takeoffs-view="list" data-takeoffs-state="empty">
        ${block({
          body: `<div class="takeoff-empty-wrap">
            ${empty({
              icon: 'architecture',
              title: 'No takeoffs yet',
              note: 'Upload a plan set to start your first takeoff. Each completed job will appear here with its measured quantities and confidence breakdown.'
            })}
            <div class="takeoff-empty-actions">
              <a class="btn btn--primary" href="#/takeoffs/new">${icon('upload_file')}New takeoff</a>
            </div>
          </div>`
        })}
      </div>
    </div>`;
  }

  if (!res.ok || !res.data) {
    return `<div class="takeoffs-page">
      ${head}
      <div data-takeoffs-view="list" data-takeoffs-state="error">
        ${block({
          body: empty({
            icon: 'cloud_off',
            title: "Can't show your takeoffs right now",
            note: 'Nothing is lost — try again in a minute.'
          })
        })}
      </div>
    </div>`;
  }

  const d = res.data && res.data.counts ? res.data : normalize('takeoff.list', res.data);
  const isFixture = !live || Boolean(d.is_sample_fixture);
  const allowTest = isFixture || showTestJobsEnabled();
  const visibleJobs = (d.jobs || []).filter(j => allowTest || !j.test_data);
  const businessJobs = archive ? (archive.business_jobs || []) : [];
  const canvasTakeoffs = archive ? (archive.canvas_takeoffs || []) : [];
  const bizById = new Map(businessJobs.map(b => [b.id, b]));
  const totalAll = visibleJobs.length + businessJobs.length + canvasTakeoffs.length;

  const attentionCount = visibleJobs.filter(j => j.status === 'needs_review' || j.status === 'failed').length;
  const activeCount = visibleJobs.filter(j => j.status === 'processing' || j.status === 'queued' || j.status === 'unknown' || j.status === 'previous').length;
  const doneCount = visibleJobs.filter(j => j.status === 'done').length;

  const sampleBanner = isFixture
    ? demobar('Sample data — preview of how your takeoffs appear once plans are submitted.')
    : '';
  const pausedNote = d.lane_paused
    ? note("Takeoff processing is currently paused. New uploads stay marked Received and will start as soon as processing resumes.", 'warn')
    : '';

  if (!totalAll) {
    return `<div class="takeoffs-page">
      ${sampleBanner}
      ${head}
      ${pausedNote}
      <div data-takeoffs-view="list" data-takeoffs-state="empty">
        ${block({
          body: `<div class="takeoff-empty-wrap">
            ${empty({
              icon: 'architecture',
              title: 'No takeoffs yet',
              note: d.lane_paused
                ? "Status: Received — upload plans now and we'll start measuring as soon as processing resumes."
                : 'Upload a plan set to start your first takeoff. Open jobs stay at the top so you never miss items needing review.'
            })}
            <div class="takeoff-empty-actions">
              <a class="btn btn--primary" href="#/takeoffs/new">${icon('upload_file')}New takeoff</a>
            </div>
          </div>`
        })}
      </div>
    </div>`;
  }

  const hasArchiveExtras = businessJobs.length > 0 || canvasTakeoffs.length > 0;
  const quotedBizCount = businessJobs.filter(b => b && b.latest_quote != null).length;
  const kpiTiles = hasArchiveExtras ? [
    api.metric({
      value: totalAll,
      display: String(totalAll),
      state: 'ok',
      icon: 'inventory_2',
      label: 'All takeoffs & quotes',
      note: 'Every record on file'
    }),
    api.metric({
      value: visibleJobs.length,
      display: String(visibleJobs.length),
      state: attentionCount > 0 ? 'warn' : 'ok',
      icon: 'architecture',
      label: 'New-system takeoffs',
      note: attentionCount > 0 ? `${attentionCount} needing review` : `${doneCount} done`
    }),
    api.metric({
      value: businessJobs.length,
      display: String(businessJobs.length),
      state: businessJobs.length > 0 ? 'info' : 'ok',
      icon: 'request_quote',
      label: 'Earlier quotes & jobs',
      note: businessJobs.length > 0
        ? `Earlier jobs, ${quotedBizCount} quoted`
        : 'Saved job records'
    }),
    api.metric({
      value: canvasTakeoffs.length,
      display: String(canvasTakeoffs.length),
      state: canvasTakeoffs.length > 0 ? 'info' : 'ok',
      icon: 'history_edu',
      label: 'Earlier takeoff pages',
      note: 'Saved standalone pages'
    })
  ] : [
    api.metric({
      value: visibleJobs.length,
      display: String(visibleJobs.length),
      state: 'ok',
      icon: 'architecture',
      label: 'Total takeoffs',
      note: isFixture ? 'Sample data' : 'For your business'
    }),
    api.metric({
      value: attentionCount,
      display: String(attentionCount),
      state: attentionCount > 0 ? 'warn' : 'ok',
      icon: 'fact_check',
      label: 'Needs review',
      note: attentionCount > 0 ? 'Open items first' : 'Nothing waiting on you'
    }),
    api.metric({
      value: activeCount,
      display: String(activeCount),
      state: activeCount > 0 ? 'info' : 'ok',
      icon: 'hourglass_top',
      label: 'In progress',
      note: d.lane_paused ? 'Received — awaiting start' : 'Received or running'
    }),
    api.metric({
      value: doneCount,
      display: String(doneCount),
      state: 'ok',
      icon: 'check_circle',
      label: 'Done',
      note: 'Verified and ready'
    })
  ];

  const filterChips = hasArchiveExtras ? [
    { label: 'All', val: 'all', count: totalAll },
    { label: 'New system', val: 'new_system', count: visibleJobs.length },
    { label: 'Earlier quotes', val: 'business_jobs', count: businessJobs.length },
    { label: 'Earlier pages', val: 'canvas_takeoffs', count: canvasTakeoffs.length },
    ...(attentionCount > 0 ? [{ label: 'Needs review', val: 'attention', count: attentionCount }] : []),
    ...(doneCount > 0 ? [{ label: 'Done', val: 'done', count: doneCount }] : [])
  ] : [
    { label: 'All', val: 'all', count: visibleJobs.length },
    { label: 'Needs review', val: 'attention', count: attentionCount },
    { label: 'In progress', val: 'active', count: activeCount },
    { label: 'Done', val: 'done', count: doneCount }
  ];

  const newSystemBlock = visibleJobs.length ? `<div data-takeoff-archive-section="new_system">
    ${block({
      title: isFixture ? 'Takeoffs (Sample data)' : `New-system takeoffs (${visibleJobs.length})`,
      icon: 'architecture',
      flush: true,
      body: `<div class="takeoff-list" id="takeoffsList">${visibleJobs.map(j => renderJobRow(j, bizById)).join('')}</div>`
    })}
  </div>` : '';

  const businessJobsBlock = businessJobs.length ? `<div data-takeoff-archive-section="business_jobs">
    ${block({
      title: `Earlier quotes & jobs (${businessJobs.length})`,
      icon: 'request_quote',
      flush: true,
      body: `<div class="takeoff-list" id="takeoffsBusinessJobs">${businessJobs.map(renderBusinessJobRow).join('')}</div>`
    })}
  </div>` : '';

  const canvasTakeoffsBlock = canvasTakeoffs.length ? `<div data-takeoff-archive-section="canvas_takeoffs">
    ${block({
      title: `Earlier takeoff pages (${canvasTakeoffs.length})`,
      icon: 'history_edu',
      flush: true,
      body: `<div class="takeoff-list" id="takeoffsCanvasPages">${canvasTakeoffs.map(renderCanvasTakeoffRow).join('')}</div>`
    })}
  </div>` : '';

  return `<div class="takeoffs-page">
    ${sampleBanner}
    ${head}
    ${pausedNote}
    <div data-takeoffs-view="list" data-takeoffs-state="${isFixture ? 'fixture' : 'live'}" data-archive-total="${totalAll}">
      ${tiles(kpiTiles)}
      ${filterbar(filterChips, 0, { group: 'takeoffs' })}
      ${newSystemBlock}
      ${businessJobsBlock}
      ${canvasTakeoffsBlock}
    </div>
  </div>`;
}

/* ---------- Collapsible sidebar section routes (#/takeoffs/measurements|plans|questions|revisions|export) ---------- */
async function openActiveJobOnTab({ api, params, hash }, tab) {
  const activeId = params && params.activeTakeoffJob;
  if (activeId && JOB_ID_RE.test(activeId)) {
    return detail({ api, jobId: activeId, tab, hash });
  }
  const listRes = await api.get('takeoff.list').catch(() => null);
  if (listRes && listRes.ok && listRes.data) {
    const d = listRes.data.counts ? listRes.data : normalize('takeoff.list', listRes.data);
    const allowTest = !api.isLive || Boolean(d.is_sample_fixture) || showTestJobsEnabled();
    const visible = (d.jobs || []).filter(j => allowTest || !j.test_data);
    const firstMeasurable = visible.find(j => j.status !== 'previous' && j.has_projection !== false) || visible[0];
    if (firstMeasurable && firstMeasurable.job) {
      return detail({ api, jobId: firstMeasurable.job, tab, hash });
    }
  }
  return list({ api, hash, params: {} });
}

export const sectionMeasurements = ctx => openActiveJobOnTab(ctx, 'measurements');
export const sectionPlans = ctx => openActiveJobOnTab(ctx, 'plans');
export const sectionQuestions = ctx => openActiveJobOnTab(ctx, 'questions');
export const sectionRevisions = ctx => openActiveJobOnTab(ctx, 'revisions');
export const sectionExport = ctx => openActiveJobOnTab(ctx, 'export');

/* ---------- Helpers for Phase-1 Job Dashboard ---------- */
function sortItemsCheckFirst(items) {
  const rank = it => {
    const aspects = Array.isArray(it.aspects) ? it.aspects : [];
    if (aspects.some(a => a.band === 'red' || a.mark_status === 'flagged' || a.mark_status === 'not_true')) return 0;
    if (aspects.some(a => a.band === 'amber')) return 1;
    return 2;
  };
  return [...items].sort((a, b) => rank(a) - rank(b));
}

function sameAsAspectLabel(aspects, nodeId) {
  const target = (aspects || []).find(a => a && a.node_id === nodeId);
  if (!target) return String(nodeId);
  const k = target.aspect_group || target.aspect_kind || nodeId;
  const map = { qty: 'Quantity', spec: 'Depth or spec', scope: 'Scope', overall: 'Overall' };
  return map[k] || String(k).replace(/_/g, ' ');
}

function normReviewNotes(it) {
  const raw = it && it.foggy;
  if (Array.isArray(raw)) return raw.filter(Boolean).map(String);
  if (typeof raw === 'string' && raw.trim()) return [raw.trim()];
  return [];
}

function totalMeasuredSqFt(items) {
  let sum = 0;
  for (const it of items) {
    const u = String(it.unit || '').toLowerCase();
    const q = Number(it.quantity);
    if (Number.isFinite(q) && q > 0 && (u === 'sq ft' || u === 'sqft' || u === 'sf' || u === 'sq_ft')) {
      sum += q;
    }
  }
  return sum;
}

function renderWholeConfidence(whole) {
  if (!whole || typeof whole !== 'object') return '';
  const sc = Number.isFinite(whole.confidence_pct) ? whole.confidence_pct : (Number.isFinite(whole.score) ? whole.score : null);
  const redEnv = whole.red_envelope === true || String(whole.band || '').toLowerCase() === 'red' || (typeof whole.rule === 'string' && /red/i.test(whole.rule));
  if (sc == null && !whole.band && !whole.rule && !whole.reason && !redEnv) return '';
  const ruleText = whole.rule || whole.reason || (redEnv ? 'Red-envelope rule active: confirm low-confidence items before quoting.' : '');
  return `<div class="takeoff-whole-box${redEnv ? ' takeoff-whole-box--red' : ''}" data-takeoff-whole="1">
    <div>
      <strong>Whole-takeoff confidence</strong>
      ${ruleText ? `<div class="muted" style="font-size:13px;margin-top:2px">${esc(ruleText)}</div>` : ''}
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      ${sc != null ? pill(bandLabel(whole.band, sc), bandPillKind(whole.band, sc)) : (whole.band ? pill(bandLabel(whole.band, null), bandPillKind(whole.band)) : '')}
      ${redEnv ? pill('Red-envelope rule', 'bad') : ''}
    </div>
  </div>`;
}

function renderItemRow(it, ctx, savedFeedback = {}) {
  const aspects = Array.isArray(it.aspects) ? it.aspects : [];
  const comps = Array.isArray(it.components) ? it.components : [];
  const reviewNotes = normReviewNotes(it);
  const qtyText = (it.quantity !== null && it.quantity !== undefined && it.quantity !== '')
    ? `${formatNumber(Number(it.quantity))}${it.unit ? ' ' + it.unit : ''}`
    : '—';

  const lowAspect = aspects.reduce((m, a) => {
    const p = Number(a && a.confidence_pct);
    if (!Number.isFinite(p)) return m;
    return (!m || p < Number(m.confidence_pct)) ? a : m;
  }, null);
  const topPct = lowAspect ? Number(lowAspect.confidence_pct) : null;
  const topBand = lowAspect ? lowAspect.band : null;

  // Optional foam trade metadata — render ONLY where present, never invented, zero prices.
  const tradeMeta = [
    it.surface ? `Surface: ${it.surface}` : null,
    it.basis ? `Basis: ${it.basis}` : null,
    it.thickness_in != null ? `Depth: ${it.thickness_in} in` : null,
    it.board_feet != null ? `Board ft: ${formatNumber(Number(it.board_feet))}` : null,
    it.waste_pct != null ? `Waste: ${it.waste_pct}%` : null,
    it.sets != null ? `Sets: ${it.sets}` : null
  ].filter(Boolean);

  const aspectHtml = aspects.map(a => {
    const evList = Array.isArray(a.evidence) ? a.evidence : [];
    const verifiedText = a.mark_status === 'verified'
      ? (a.verified_display || 'Verified')
      : (a.mark_status === 'flagged' ? 'Needs review' : (a.mark_status || 'Unreviewed'));
    const sameAsHtml = (a.evidence_same_as && !evList.length)
      ? `<div class="takeoff-evidence" data-evidence-same-as="${esc(a.evidence_same_as)}"><span class="takeoff-evidence__quote">Same evidence as ${esc(sameAsAspectLabel(aspects, a.evidence_same_as))}</span></div>`
      : '';
    const evHtml = evList.map(ev => {
      const sheet = [ev.sheet_id ? `Sheet ${ev.sheet_id}` : null, ev.page ? `p.${ev.page}` : null].filter(Boolean).join(' · ');
      return `<div class="takeoff-evidence">
        ${sheet ? `<span class="takeoff-evidence__sheet">${esc(sheet)}</span>` : ''}
        ${ev.as_printed ? `<span class="takeoff-evidence__quote">${esc(ev.as_printed)}</span>` : ''}
        ${ev.proof_id ? proofImg(ctx, ev.proof_id, ev.as_printed) : ''}
      </div>`;
    }).join('');
    return `<div class="takeoff-aspect">
      <div class="takeoff-aspect__pills">
        ${pill(bandLabel(a.band, a.confidence_pct), bandPillKind(a.band, a.confidence_pct))}
        ${pill(verifiedText, a.mark_status === 'verified' ? 'ok' : 'warn')}
        ${a.aspect_kind || a.aspect_group ? `<span class="takeoff-aspect__kind">${esc(String(a.aspect_kind || a.aspect_group).replace(/_/g, ' '))}</span>` : ''}
      </div>
      ${a.why ? `<div class="takeoff-comp__why">${esc(a.why)}</div>` : ''}
      ${evHtml}
      ${sameAsHtml}
    </div>`;
  }).join('');

  const compsHtml = comps.length
    ? `<div class="takeoff-comps" data-takeoff-components="1">${comps.map(c => {
        const pct = Number.isFinite(Number(c.v)) ? `${Math.round(Number(c.v) * 100)}%` : '—';
        const lbl = c.name || COMP_LABELS[c.k] || c.k || 'Factor';
        return `<div class="takeoff-comp">
          <div class="takeoff-comp__top"><span>${esc(c.k || '')} · ${esc(lbl)}</span><span>${esc(pct)}</span></div>
          ${c.why ? `<div class="takeoff-comp__why">${esc(c.why)}</div>` : ''}
        </div>`;
      }).join('')}</div>`
    : '';

  const notesHtml = reviewNotes.length
    ? `<div data-takeoff-review-notes="1"><strong>Needs review</strong>${reviewNotes.map(n => `<div class="takeoff-comp__why">${esc(n)}</div>`).join('')}</div>`
    : '';

  const curFb = savedFeedback[it.item_id] || null;
  const feedbackBar = `<div class="takeoff-feedback-bar" data-takeoff-item-feedback="${esc(it.item_id)}">
    <button type="button" class="btn btn--ghost" data-takeoff-feedback="verified" data-takeoff-job="${esc(ctx.job)}" data-takeoff-target="${esc(it.item_id)}" data-takeoff-revhash="${esc(ctx.revHash || '')}" aria-pressed="${curFb === 'verified'}">${icon('check_circle')}Looks right</button>
    <button type="button" class="btn btn--ghost" data-takeoff-feedback="flagged" data-takeoff-job="${esc(ctx.job)}" data-takeoff-target="${esc(it.item_id)}" data-takeoff-revhash="${esc(ctx.revHash || '')}" aria-pressed="${curFb === 'flagged'}">${icon('flag')}Flag wrong</button>
    <span class="muted" style="font-size:12.5px" data-takeoff-feedback-status role="status" aria-live="polite"></span>
  </div>`;

  const itemProofs = (Array.isArray(it.proofs) ? it.proofs : [])
    .map(p => proofImg(ctx, p && p.proof_id, p && p.caption, { thumb: true }))
    .filter(Boolean);
  const itemProofsHtml = itemProofs.length
    ? `<div class="takeoff-item-proofs" data-takeoff-item-proofs="${esc(it.item_id || '')}">${itemProofs.join('')}</div>`
    : '';
  const hasPopup = aspects.length || comps.length || reviewNotes.length;
  return `<div class="takeoff-item" data-line-anchor="${esc(it.line_anchor || it.item_id || '')}" data-takeoff-item="${esc(it.item_id || '')}">
    <div class="takeoff-item__head">
      <div class="takeoff-item__label">${esc(it.label || it.item_id || 'Line item')}</div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <div class="takeoff-item__qty">${esc(qtyText)}</div>
        ${topPct != null ? pill(bandLabel(topBand, topPct), bandPillKind(topBand, topPct)) : ''}
      </div>
    </div>
    ${tradeMeta.length ? `<div class="takeoff-row__meta">${esc(tradeMeta.join(' · '))}</div>` : ''}
    ${itemProofsHtml}
    ${hasPopup ? `<details class="takeoff-conf-pop" data-takeoff-conf-popup="1">
      <summary><span>Confidence &amp; evidence breakdown</span><span class="muted" style="font-size:12.5px">${aspects.length} aspect${aspects.length === 1 ? '' : 's'}${comps.length ? ` · ${comps.length} factors` : ''}${reviewNotes.length ? ` · ${reviewNotes.length} note${reviewNotes.length === 1 ? '' : 's'}` : ''}</span></summary>
      <div class="takeoff-conf-pop__body">
        ${notesHtml}
        ${aspectHtml}
        ${compsHtml}
      </div>
    </details>` : ''}
    ${feedbackBar}
  </div>`;
}

function buildQuantitiesExport(job, detailData, items, openings, assumptions, scopeRows) {
  const cleanItems = items.map(it => {
    const out = {
      item_id: it.item_id || null,
      label: it.label || it.item_id || '',
      quantity: it.quantity != null ? it.quantity : null,
      unit: it.unit || null,
      surface: it.surface || null,
      basis: it.basis || null,
      confidence_pct: Array.isArray(it.aspects) && it.aspects.length
        ? Math.min(...it.aspects.map(a => Number(a.confidence_pct)).filter(Number.isFinite))
        : null
    };
    if (it.thickness_in != null) out.thickness_in = it.thickness_in;
    if (it.board_feet != null) out.board_feet = it.board_feet;
    if (it.waste_pct != null) out.waste_pct = it.waste_pct;
    if (it.sets != null) out.sets = it.sets;
    return out;
  });
  return {
    schema: 'takeoff_quantities_export_v1',
    quantities_only: true,
    job: job.job,
    title: job.title || job.job,
    rev: (detailData && detailData.rev) || job.rev || null,
    phase: jobPhaseInfo(job, detailData).num,
    total_sqft: totalMeasuredSqFt(items),
    items: cleanItems,
    openings,
    assumptions,
    scope_rows: scopeRows
  };
}

/* ---------- #/takeoffs/<job>/<tab> (full Phase-1 Job Dashboard) ---------- */
export async function detail({ api, jobId, tab = 'measurements', hash = '' } = {}) {
  const id = String(jobId || '').trim();
  const activeTab = TAKEOFF_TABS.has(tab) ? tab : 'measurements';
  const requestedRev = parseHashRev(hash);
  const backAction = { label: 'All takeoffs', kind: 'ghost', icon: 'arrow_back', href: '#/takeoffs' };
  const homeAction = { label: 'JamDash overview', kind: 'ghost', icon: 'space_dashboard', href: '#/home' };

  if (!JOB_ID_RE.test(id)) {
    return `<div class="takeoffs-page">
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Invalid takeoff link', actions: [backAction, homeAction] })}
      ${block({ body: empty({ icon: 'error_outline', title: 'Invalid takeoff ID', note: 'Choose a takeoff from your list to view its details.' }) })}
    </div>`;
  }

  const res = typeof api.getTakeoffJob === 'function'
    ? await api.getTakeoffJob(id)
    : { ok: false, status: 404, kind: 'not_connected', error: 'takeoff detail helper unavailable' };

  if (!res.ok && res.status === 409) {
    return `<div class="takeoffs-page">
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Takeoff updated', actions: [backAction] })}
      <div data-takeoffs-view="detail" data-takeoffs-state="stale">
        ${block({
          body: `<div class="takeoff-empty-wrap">
            ${empty({
              icon: 'sync',
              title: 'This takeoff was just updated',
              note: 'Refresh to load the latest matching revision so numbers stay consistent.'
            })}
            <div class="takeoff-empty-actions">
              <button type="button" class="btn btn--primary" data-takeoff-refresh>${icon('refresh')}Refresh takeoff</button>
            </div>
          </div>`
        })}
      </div>
    </div>`;
  }

  if (!res.ok && (res.status === 404 || res.kind === 'not_connected')) {
    const listRes = await api.get('takeoff.list').catch(() => null);
    const listed = listRes && listRes.ok && listRes.data && Array.isArray(listRes.data.jobs)
      ? listRes.data.jobs.find(j => j.job === id)
      : null;

    if (listed && listed.status === 'previous') {
      return `<div class="takeoffs-page">
        ${pageHead({ eyebrow: 'Takeoffs', title: listed.title || id, sub: listed.next_step_plain, actions: [backAction] })}
        <div data-takeoffs-view="detail" data-takeoffs-state="previous" data-takeoff-job="${esc(id)}" data-takeoff-status="previous">
          ${block({
            title: 'Earlier takeoff',
            icon: 'history',
            body: `<div class="takeoff-detail-meta">${pill(listed.status_label, 'neutral')}${phasePill(listed)}</div>
              ${renderPreviousFiles(listed.files)}
              ${renderProcessControl(listed)}`
          })}
        </div>
      </div>`;
    }

    if (listed) {
      const receivedJob = {
        ...listed,
        status: listed.status === 'processing' && listRes.data.lane_paused ? 'queued' : listed.status,
        status_label: 'Received',
        has_projection: false,
        no_projection: true,
        next_step_plain: "Received — we'll start as soon as we can."
      };
      return `<div class="takeoffs-page">
        ${pageHead({ eyebrow: 'Takeoffs', title: receivedJob.title || id, sub: receivedJob.next_step_plain, actions: [backAction] })}
        <div data-takeoffs-view="detail" data-takeoffs-state="received">
          ${block({
            title: 'Status',
            icon: 'schedule',
            body: `<div class="takeoff-received-head">${pill('Received', 'neutral')} ${phasePill(receivedJob)} <span class="muted">Job ${esc(id)}</span></div>
              ${renderStages(receivedJob)}`
          })}
        </div>
      </div>`;
    }

    return `<div class="takeoffs-page">
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Takeoff not found', actions: [backAction] })}
      <div data-takeoffs-view="detail" data-takeoffs-state="empty">
        ${block({
          body: empty({
            icon: 'architecture',
            title: 'No takeoff projection available yet',
            note: 'This takeoff has not been published yet or does not belong to this business.'
          })
        })}
      </div>
    </div>`;
  }

  if (!res.ok || !res.data) {
    return `<div class="takeoffs-page">
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Takeoff', actions: [backAction] })}
      <div data-takeoffs-view="detail" data-takeoffs-state="error">
        ${block({
          body: empty({
            icon: 'cloud_off',
            title: "Can't load this takeoff right now",
            note: 'Nothing is lost — try again in a minute.'
          })
        })}
      </div>
    </div>`;
  }

  const job = res.data;
  if (job.status === 'previous') {
    return `<div class="takeoffs-page">
      ${pageHead({ eyebrow: 'Takeoffs', title: job.title || job.job, sub: job.next_step_plain || '', actions: [backAction] })}
      <div data-takeoffs-view="detail" data-takeoffs-state="previous" data-takeoff-job="${esc(job.job)}" data-takeoff-status="previous">
        ${block({
          title: 'Earlier takeoff',
          icon: 'history',
          body: `<div class="takeoff-detail-meta">
              ${pill(job.status_label, 'neutral')}
              ${phasePill(job)}
              ${job.updated ? `<span class="muted">Updated ${esc(formatShortDate(job.updated))}</span>` : ''}
            </div>
            ${renderPreviousFiles(job.files)}
            ${renderProcessControl(job)}`
        })}
      </div>
    </div>`;
  }

  const isFixture = !api.isLive || Boolean(job.is_sample_fixture);
  const activeRev = requestedRev || job.rev || 'rev-0';
  const isCurrentRev = !job.rev || activeRev === job.rev;

  let detailData = (isCurrentRev && job.detail) ? job.detail : null;
  let detailMismatch = false;
  if (api.isLive && !detailData && activeRev && activeRev !== 'rev-0' && job.has_projection !== false && !job.no_projection && typeof api.getTakeoffRevDetail === 'function') {
    const detRes = await api.getTakeoffRevDetail(job.job, activeRev, isCurrentRev ? job.revision_hash : null);
    if (detRes && detRes.ok && detRes.data) {
      detailData = detRes.data;
    } else if (detRes && detRes.status === 409) {
      detailMismatch = true;
    }
  }

  let savedAnswers = {};
  let savedFeedback = {};
  if (api.isLive && typeof api.getTakeoffJobState === 'function') {
    const st = await api.getTakeoffJobState(job.job);
    if (st && st.ok && st.data) {
      if (Array.isArray(st.data.answers)) {
        for (const a of st.data.answers) if (a && a.target_id) savedAnswers[a.target_id] = a.value;
      }
      if (Array.isArray(st.data.pending_changes)) {
        for (const c of st.data.pending_changes) {
          if (c && c.kind === 'correction' && c.target_id && c.value && typeof c.value === 'object' && c.value.verdict) {
            savedFeedback[c.target_id] = c.value.verdict;
          }
        }
      }
    }
  }

  const items = detailData && Array.isArray(detailData.items) ? sortItemsCheckFirst(detailData.items) : [];
  const totalSqft = totalMeasuredSqFt(items);
  const whole = (detailData && detailData.whole) || job.whole || null;
  const scopeRows = (detailData && Array.isArray(detailData.scope_rows) && detailData.scope_rows.length)
    ? detailData.scope_rows
    : (Array.isArray(job.scope_rows) ? job.scope_rows : []);
  const openings = (detailData && Array.isArray(detailData.openings) && detailData.openings.length)
    ? detailData.openings
    : (Array.isArray(job.openings) ? job.openings : []);
  const detailAssumptions = (detailData && Array.isArray(detailData.assumptions)) ? detailData.assumptions : [];
  const pubAssumptions = Array.isArray(job.assumptions) ? job.assumptions : [];
  const assumptions = detailAssumptions.length ? detailAssumptions : pubAssumptions;
  const revisionList = (detailData && Array.isArray(detailData.revision_list) && detailData.revision_list.length)
    ? detailData.revision_list
    : (Array.isArray(job.revision_list) && job.revision_list.length ? job.revision_list : (Array.isArray(job.revisions) ? job.revisions : []));
  const questions = Array.isArray(job.questions) ? job.questions : [];
  const options = Array.isArray(job.options) ? job.options : [];
  const checks = Array.isArray(job.checks) ? job.checks : [];
  const feedbackItems = Array.isArray(job.feedback_items) ? job.feedback_items : [];
  const proofCtx = { job: job.job, rev: activeRev, revHash: (detailData && detailData.revision_hash) || job.revision_hash || '' };

  const isSuperseded = Boolean(!isCurrentRev || revisionList.some(r => r && r.rev === activeRev && r.superseded === true));
  const supersededBanner = isSuperseded && job.rev && job.rev !== activeRev
    ? `<div class="takeoff-superseded" data-takeoff-superseded="1">
        <span>Viewing superseded revision ${esc(activeRev)}. Current revision is ${esc(job.rev)}.</span>
        <a class="btn btn--primary" href="#/takeoffs/${encodeURIComponent(job.job)}/measurements">Open current (${esc(job.rev)})</a>
      </div>`
    : '';

  const tabHref = t => `#/takeoffs/${encodeURIComponent(job.job)}/${t}${!isCurrentRev ? `?rev=${encodeURIComponent(activeRev)}` : ''}`;
  const jobTabs = `<nav class="takeoff-tabs" aria-label="Takeoff sections" data-takeoff-tabs="1">
    <a class="takeoff-tab${activeTab === 'measurements' ? ' is-active' : ''}" href="${tabHref('measurements')}">${icon('straighten')}Measurements <span class="takeoff-tab__n">${items.length}</span></a>
    <a class="takeoff-tab${activeTab === 'plans' ? ' is-active' : ''}" href="${tabHref('plans')}">${icon('map')}Plans &amp; proofs</a>
    <a class="takeoff-tab${activeTab === 'questions' ? ' is-active' : ''}" href="${tabHref('questions')}">${icon('help')}Questions &amp; assumptions <span class="takeoff-tab__n">${questions.length + assumptions.length}</span></a>
    <a class="takeoff-tab${activeTab === 'revisions' ? ' is-active' : ''}" href="${tabHref('revisions')}">${icon('history')}Revisions <span class="takeoff-tab__n">${revisionList.length}</span></a>
    <a class="takeoff-tab${activeTab === 'export' ? ' is-active' : ''}" href="${tabHref('export')}">${icon('download')}Export</a>
  </nav>`;

  const kpiStrip = tiles([
    api.metric({
      value: totalSqft,
      display: `${formatNumber(totalSqft)} sq ft`,
      state: totalSqft > 0 ? 'ok' : 'warn',
      icon: 'square_foot',
      label: 'Measured area',
      note: totalSqft > 0 ? `${items.length} measured line item${items.length === 1 ? '' : 's'}` : 'No non-zero sq ft published yet'
    }),
    api.metric({
      value: scopeRows.length,
      display: String(scopeRows.length),
      state: scopeRows.length > 0 ? 'ok' : 'info',
      icon: 'checklist',
      label: 'Scope rows',
      note: 'Locations walked'
    }),
    api.metric({
      value: openings.length,
      display: String(openings.length),
      state: 'info',
      icon: 'door_front',
      label: 'Openings',
      note: 'Doors & windows deducted'
    }),
    api.metric({
      value: questions.length,
      display: String(questions.length),
      state: questions.length > 0 ? 'warn' : 'ok',
      icon: 'help',
      label: 'Open questions',
      note: questions.length > 0 ? 'Owner confirmations' : 'All clear'
    })
  ]);

  /* --- Tab 1: Measurements (default — real numbers + confidence popup + scope rows + openings) --- */
  const itemsBlock = detailMismatch
    ? block({
        title: 'Measured items',
        icon: 'sync',
        body: `<div class="takeoff-empty-wrap">
          ${empty({ icon: 'sync', title: 'New revision available', note: 'This takeoff was just updated. Refresh to load the matching revision.' })}
          <div class="takeoff-empty-actions"><button type="button" class="btn btn--primary" data-takeoff-refresh>${icon('refresh')}Refresh</button></div>
        </div>`
      })
    : items.length
      ? block({
          title: `Measured items (${items.length})`,
          icon: 'straighten',
          flush: true,
          body: `<div class="takeoff-items">${items.map(it => renderItemRow(it, proofCtx, savedFeedback)).join('')}</div>`
        })
      : block({
          title: 'Measured items',
          icon: 'straighten',
          body: empty({ icon: 'straighten', title: 'No measured line items published yet', note: 'Items will appear here once measurement finishes.' })
        });

  const scopeBlock = scopeRows.length
    ? block({
        title: `Scope rows & locations (${scopeRows.length})`,
        icon: 'checklist',
        flush: true,
        body: `<div class="takeoff-table-wrap"><table class="takeoff-table" data-takeoff-scope-rows="1">
          <thead><tr><th>#</th><th>Location / Scope</th><th>Status</th><th>Confidence</th><th>Note</th></tr></thead>
          <tbody>${scopeRows.map((r, idx) => {
            const pct = Number.isFinite(Number(r.confidence_pct)) ? Number(r.confidence_pct) : null;
            const stText = String(r.status || 'Checked');
            return `<tr>
              <td>${esc(r.n != null ? r.n : idx + 1)}</td>
              <td><strong>${esc(r.location || r.name || r.label || r.area || '—')}</strong></td>
              <td>${pill(stText, /spec/i.test(stText) ? 'ok' : /assum/i.test(stText) ? 'warn' : 'neutral')}</td>
              <td>${pct != null ? pill(bandLabel(r.band, pct), bandPillKind(r.band, pct)) : '<span class="muted">—</span>'}</td>
              <td class="muted">${esc(r.note || r.reason || '')}</td>
            </tr>`;
          }).join('')}</tbody>
        </table></div>`
      })
    : '';

  const openingsBlock = openings.length
    ? block({
        title: `Openings deducted (${openings.length})`,
        icon: 'door_front',
        flush: true,
        body: `<div class="takeoff-table-wrap"><table class="takeoff-table" data-takeoff-openings="1">
          <thead><tr><th>Tag</th><th>Type</th><th>Size</th><th>Area</th><th>Wall</th></tr></thead>
          <tbody>${openings.map(o => `<tr>
            <td><strong>${esc(o.tag || o.id || '—')}</strong></td>
            <td>${esc(o.type || o.kind || '—')}</td>
            <td>${o.w_ft != null && o.h_ft != null ? `${esc(o.w_ft)}' × ${esc(o.h_ft)}'` : '—'}</td>
            <td>${o.area_sqft != null ? `${formatNumber(Number(o.area_sqft))} sq ft` : '—'}</td>
            <td>${esc(o.wall || o.location || '—')}</td>
          </tr>`).join('')}</tbody>
        </table></div>`
      })
    : '';

  const reg = job.sheet_register;
  const sheetsBlock = reg
    ? block({
        title: 'Sheets read',
        icon: 'description',
        body: `<div class="takeoff-detail-meta" data-takeoff-sheets>
            ${pill(reg.status === 'COMPLETE' ? 'Full set' : 'Partial set', reg.status === 'COMPLETE' ? 'ok' : 'warn')}
            <span class="muted">${esc(String(reg.received ?? '?'))} received${reg.declared != null ? ` of ${esc(String(reg.declared))} listed` : ''}</span>
          </div>
          ${Array.isArray(reg.missing) && reg.missing.length ? `<div class="takeoff-q__ref">Missing: ${esc(reg.missing.join(', '))}</div>` : ''}`
      })
    : '';
  const filesBlock = (job.files && job.files.length)
    ? block({ title: 'Files', icon: 'folder', body: renderPreviousFiles(job.files) })
    : '';

  const checksBlock = checks.length
    ? block({
        title: 'Quality checks',
        icon: 'verified',
        body: `<div class="takeoff-checks">${checks.map(c => `<div class="takeoff-check">
          ${pill(c.state === 'pass' || c.verdict === 'PASS' ? 'Passed' : c.state === 'fail' || c.verdict === 'FAIL' ? 'Attention' : 'Checking', c.state === 'pass' || c.verdict === 'PASS' ? 'ok' : c.state === 'fail' || c.verdict === 'FAIL' ? 'bad' : 'neutral')}
          <span>${esc(c.label || c.title || c.id || '')}</span>
        </div>`).join('')}</div>`
      })
    : '';

  /* --- Tab 2: Plans & proofs --- */
  const allProofs = [];
  const seenProofs = new Set();
  for (const it of items) {
    for (const p of (Array.isArray(it.proofs) ? it.proofs : [])) {
      if (p && p.proof_id && !seenProofs.has(p.proof_id)) {
        seenProofs.add(p.proof_id);
        allProofs.push({ proof_id: p.proof_id, label: it.label || it.item_id, caption: p.caption || '' });
      }
    }
    for (const a of (Array.isArray(it.aspects) ? it.aspects : [])) {
      for (const ev of (Array.isArray(a.evidence) ? a.evidence : [])) {
        if (ev && ev.proof_id && !seenProofs.has(ev.proof_id)) {
          seenProofs.add(ev.proof_id);
          allProofs.push({ proof_id: ev.proof_id, label: `${it.label || it.item_id}${ev.sheet_id ? ` · Sheet ${ev.sheet_id}` : ''}`, caption: ev.as_printed || '' });
        }
      }
    }
  }
  for (const pid of (detailData && Array.isArray(detailData.proof_ids) ? detailData.proof_ids : [])) {
    if (pid && !seenProofs.has(pid)) {
      seenProofs.add(pid);
      allProofs.push({ proof_id: pid, label: `Proof ${pid}`, caption: '' });
    }
  }
  const plansPanel = `
    ${sheetsBlock}
    ${block({
      title: `Plan sheets & files (${(job.files || []).length})`,
      icon: 'description',
      body: (job.files || []).length
        ? renderPreviousFiles(job.files)
        : empty({ icon: 'description', title: 'No plan files listed', note: 'Uploaded plan sheets appear here once attached to this job.' })
    })}
    ${block({
      title: `Proof crops & regions (${allProofs.length})`,
      icon: 'crop',
      body: allProofs.length
        ? `<div class="takeoff-proof-grid" data-takeoff-proof-grid="1">${allProofs.map(pr => `<div class="takeoff-proof-card">
            <strong>${esc(pr.label)}</strong>
            ${proofImg(proofCtx, pr.proof_id, pr.caption || pr.label)}
            ${pr.caption ? `<div class="muted" style="font-size:12.5px">${esc(pr.caption)}</div>` : ''}
          </div>`).join('')}</div>`
        : empty({ icon: 'crop', title: 'No proof crops published yet', note: 'Measured sheet crops appear here as soon as the publisher attaches proof regions.' })
    })}`;

  /* --- Tab 3: Questions & assumptions (ONE panel inside the job — never the whole page) --- */
  const questionsBlock = questions.length
    ? block({
        title: `Questions for you (${questions.length})`,
        icon: 'help',
        body: `<div class="takeoff-qlist">${questions.map((q, idx) => {
            const rawQid = String(q.question_id || q.id || '');
            const validQid = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(rawQid);
            const qid = validQid ? rawQid : `Q${idx + 1}`;
            const curAns = validQid && savedAnswers[rawQid] != null ? savedAnswers[rawQid] : (q.answer || '');
            const answerForm = api && api.isLive && validQid
              ? `<div class="takeoff-answer-form">
                  <input type="text" class="takeoff-input" data-takeoff-answer-input maxlength="1000" placeholder="Type your answer..." value="${esc(curAns)}" aria-label="Answer to ${esc(rawQid)}">
                  <button type="button" class="btn btn--primary" data-takeoff-answer-save="${esc(rawQid)}" data-takeoff-job="${esc(job.job)}" data-takeoff-revhash="${esc(proofCtx.revHash)}">Save answer</button>
                </div>
                <span class="muted" style="font-size:12.5px" data-takeoff-answer-status role="status" aria-live="polite">${curAns ? 'Saved.' : ''}</span>`
              : '';
            return `<div class="takeoff-q" data-takeoff-question="${esc(qid)}">
              <div class="takeoff-q__prompt">${esc(q.prompt || q.question || q.text || '')}</div>
              ${q.sheet_ref ? `<div class="takeoff-q__ref">Sheet ${esc(q.sheet_ref)}</div>` : ''}
              ${answerForm}
            </div>`;
          }).join('')}</div>`
      })
    : '';
  const questionsPanel = `
    ${questionsBlock || block({
      title: 'Questions for you (0)',
      icon: 'help',
      body: empty({ icon: 'check_circle', title: 'No open questions', note: 'Nothing is waiting on an answer for this takeoff.' })
    })}
    ${block({
      title: `Assumptions & scope options (${assumptions.length + options.length})`,
      icon: 'tune',
      body: (assumptions.length || options.length)
        ? `<div class="takeoff-qlist" data-takeoff-assumptions="1">
            ${assumptions.map(a => {
              const txt = typeof a === 'string' ? a : (a.text || a.statement || '');
              const pct = a && typeof a === 'object' && Number.isFinite(Number(a.confidence_pct)) ? Number(a.confidence_pct) : null;
              const meta = a && typeof a === 'object' ? [a.item_id ? `Item ${a.item_id}` : 'Whole job', plainRef(a.source), plainRef(a.reason)].filter(Boolean).join(' · ') : '';
              return `<div class="takeoff-q">
                <div class="takeoff-q__prompt">${esc(txt)}</div>
                <div class="takeoff-q__ref">
                  ${pct != null ? pill(bandLabel(a.band, pct), bandPillKind(a.band, pct)) : pill((a && a.status) || 'Assumed', (a && a.status) === 'accepted' ? 'ok' : 'warn')}
                  ${meta ? `<span>${esc(meta)}</span>` : ''}
                </div>
              </div>`;
            }).join('')}
            ${options.map(o => `<div class="takeoff-q">
              <div class="takeoff-q__prompt">${esc(o.label || o.id || '')}</div>
              <div class="takeoff-q__ref">${o.selected ? pill(o.selected, 'ok') : pill('Needs choice', 'warn')}</div>
            </div>`).join('')}
          </div>`
        : empty({ icon: 'tune', title: 'No assumptions recorded', note: 'Nothing in this takeoff required an unverified assumption.' })
    })}`;

  /* --- Tab 4: Revisions (current vs superseded) --- */
  const revisionsPanel = block({
    title: `Revision history (${revisionList.length})`,
    icon: 'history',
    flush: true,
    body: revisionList.length
      ? `<div class="takeoff-table-wrap"><table class="takeoff-table" data-takeoff-revisions="1">
          <thead><tr><th>Revision</th><th>State</th><th>Saved</th><th>Hash</th><th></th></tr></thead>
          <tbody>${revisionList.map(r => {
            const isCur = r.current === true || r.rev === job.rev;
            const isSup = r.superseded === true || (job.rev && r.rev !== job.rev);
            return `<tr>
              <td><strong>${esc(r.rev || 'rev')}</strong></td>
              <td>${isCur ? pill('Current', 'ok') : isSup ? pill('Superseded', 'warn') : pill('Saved', 'neutral')}</td>
              <td>${esc(formatShortDate(r.created))}</td>
              <td class="muted">${r.revision_hash ? esc(String(r.revision_hash).slice(0, 10)) : '—'}</td>
              <td><a class="btn btn--ghost" href="#/takeoffs/${encodeURIComponent(job.job)}/measurements${isCur ? '' : `?rev=${encodeURIComponent(r.rev)}`}">${r.rev === activeRev ? 'Viewing' : 'Open'}</a></td>
            </tr>`;
          }).join('')}</tbody>
        </table></div>`
      : empty({ icon: 'history', title: 'No revisions published yet', note: 'Each new measurement pass adds an immutable revision here.' })
  });

  /* --- Tab 5: Export (quantities-only CSV & JSON — strictly zero prices) --- */
  const exportObj = buildQuantitiesExport(job, detailData, items, openings, assumptions, scopeRows);
  const exportPanel = block({
    title: 'Quantities-only export',
    icon: 'download',
    body: `<p style="margin:0 0 8px">Export verified quantities for your quoting engine. <strong>Zero prices or dollar amounts</strong> appear in any takeoff export.</p>
      <div class="takeoff-export-actions">
        <button type="button" class="btn btn--primary" data-takeoff-export="csv">${icon('download')}Download CSV</button>
        <button type="button" class="btn btn--ghost" data-takeoff-export="json">${icon('data_object')}Download JSON (quantities)</button>
        <button type="button" class="btn btn--ghost" data-takeoff-export="print">${icon('print')}Print summary</button>
      </div>
      <script type="application/json" id="takeoffExportData">${JSON.stringify(exportObj).replace(/</g, '\\u003c')}</script>`
  });

  const feedbackBlock = feedbackItems.length
    ? block({
        title: 'Your changes & feedback',
        icon: 'history',
        body: `<div class="takeoff-qlist">${feedbackItems.map(fb => `<div class="takeoff-q">
          <div class="takeoff-q__prompt">${esc(fb.summary || '')}</div>
          <div class="takeoff-q__ref">
            ${pill(fb.status === 'applied' ? `Applied${fb.applied_in_rev ? ` in ${fb.applied_in_rev}` : ''}` : fb.status === 'not_applied' ? 'Not applied' : 'Received', fb.status === 'applied' ? 'ok' : fb.status === 'not_applied' ? 'warn' : 'neutral')}
            ${fb.reason ? ` <span class="muted">${esc(fb.reason)}</span>` : ''}
          </div>
        </div>`).join('')}</div>`
      })
    : '';

  const tabBody = activeTab === 'plans'
    ? plansPanel
    : activeTab === 'questions'
      ? questionsPanel
      : activeTab === 'revisions'
        ? revisionsPanel
        : activeTab === 'export'
          ? exportPanel
          : `${renderWholeConfidence(whole)}${itemsBlock}${scopeBlock}${openingsBlock}${questionsBlock}${sheetsBlock}${filesBlock}${checksBlock}${feedbackBlock}`;

  return `<div class="takeoffs-page">
    ${isFixture ? demobar('Sample data — example takeoff showing status, measurements, confidence breakdown, and proof references.') : ''}
    ${pageHead({
      eyebrow: `Takeoffs · ${activeRev}`,
      title: job.title || job.job,
      sub: job.next_step_plain || '',
      actions: [
        backAction,
        homeAction,
        { label: 'Open takeoff system', kind: 'primary', icon: 'open_in_new', href: takeoffSystemHref(job.job, !isCurrentRev ? activeRev : null) }
      ]
    })}
    <div data-takeoffs-view="detail" data-takeoff-job="${esc(job.job)}" data-takeoff-tab="${esc(activeTab)}" data-takeoff-status="${esc(job.status)}">
      ${supersededBanner}
      <div class="takeoff-detail-meta">
        ${pill(job.status_label, statusPillKind(job.status))}
        ${phasePill(job, detailData)}
        ${job.trust_summary && job.trust_summary.total > 0
          ? pill(`${job.trust_summary.verified}/${job.trust_summary.total} verified`, job.trust_summary.needs_review > 0 ? 'warn' : 'ok')
          : ''}
        ${job.updated ? `<span class="muted">Updated ${esc(formatShortDate(job.updated))}</span>` : ''}
      </div>
      ${kpiStrip}
      ${jobTabs}
      ${tabBody}
    </div>
  </div>`;
}

/* ---------- #/takeoffs/new (start a new takeoff) ---------- */
function parseNewFromHash(hash) {
  const raw = String(hash || '');
  const qIdx = raw.indexOf('?');
  if (qIdx < 0) return { fromKind: '', fromId: '' };
  const qs = new URLSearchParams(raw.slice(qIdx + 1));
  const fromKind = String(qs.get('from_kind') || '').trim();
  const fromId = String(qs.get('from_id') || '').trim();
  return { fromKind, fromId };
}

function buildSourceNotes(kind, rec) {
  if (!rec) return '';
  if (kind === 'business_job') {
    const lines = [`Continued from earlier job record (${rec.id})`];
    if (rec.customer) lines.push(`Customer: ${rec.customer}`);
    if (rec.address) lines.push(`Address: ${rec.address}`);
    if (rec.stage) lines.push(`Earlier stage: ${rec.stage.replace(/_/g, ' ')}`);
    if (Array.isArray(rec.sections_summary) && rec.sections_summary.length) {
      const secs = rec.sections_summary.map(s => `${s.name}${s.area_sqft !== undefined ? ` (${s.area_sqft} sq ft)` : ''}`).join(', ');
      lines.push(`Earlier scope: ${secs}`);
    }
    if (rec.notes) lines.push(`Notes: ${rec.notes}`);
    return lines.join('\n').slice(0, 1800);
  }
  if (kind === 'canvas_takeoff') {
    const lines = [`Continued from earlier takeoff page: ${rec.title} (${rec.filename})`];
    if (rec.summary) lines.push(`Summary: ${rec.summary}`);
    return lines.join('\n').slice(0, 1800);
  }
  return '';
}

export async function newTakeoff({ api, hash } = {}) {
  const live = Boolean(api && api.isLive);
  const currentHash = hash != null ? hash : (typeof location !== 'undefined' ? location.hash : '');
  const { fromKind, fromId } = parseNewFromHash(currentHash);

  let sourceRec = null;
  if (live && fromKind && fromId && (fromKind === 'business_job' || fromKind === 'canvas_takeoff')) {
    const archRes = await api.get('takeoff.archive').catch(() => null);
    if (archRes && archRes.ok && archRes.data) {
      if (fromKind === 'business_job') {
        sourceRec = (archRes.data.business_jobs || []).find(b => b.id === fromId) || null;
      } else {
        sourceRec = (archRes.data.canvas_takeoffs || []).find(c => c.id === fromId) || null;
      }
    }
  }

  const prefillTitle = sourceRec ? String(sourceRec.title || '').slice(0, 120) : '';
  const prefillNotes = sourceRec ? buildSourceNotes(fromKind, sourceRec) : '';
  const sourceAttrs = sourceRec
    ? ` data-source-ref-kind="${esc(fromKind)}" data-source-ref-id="${esc(sourceRec.id)}" data-source-ref-title="${esc(sourceRec.title || sourceRec.id)}"${sourceRec.open_url ? ` data-source-ref-url="${esc(sourceRec.open_url)}"` : ''}`
    : '';

  const sourceBanner = sourceRec ? `<div class="takeoff-source-banner" data-takeoff-source-banner="${esc(fromKind)}:${esc(sourceRec.id)}">
    <div class="takeoff-source-banner__head">
      ${icon(fromKind === 'business_job' ? 'request_quote' : 'history_edu')}
      <strong>Starting from earlier record: ${esc(sourceRec.title || sourceRec.id)}</strong>
      ${pill(fromKind === 'business_job' ? 'Earlier quote / job' : 'Earlier takeoff page', 'info')}
    </div>
    <p class="takeoff-source-banner__note">Your earlier record stays untouched on file. Attach plan PDFs or images below to measure and quote it in the new system.</p>
    ${sourceRec.open_url ? `<a class="btn btn--ghost btn--sm" href="${esc(sourceRec.open_url)}" target="_blank" rel="noopener">${icon('open_in_new')}View original page</a>` : ''}
  </div>` : '';

  const head = pageHead({
    eyebrow: 'Takeoffs & quotes',
    title: sourceRec ? `Start from: ${sourceRec.title || sourceRec.id}` : 'New takeoff',
    sub: sourceRec
      ? 'Review the prefilled project details, attach plan PDFs or images, and run this job in the new takeoff system.'
      : 'Name your project, attach plan PDFs or images, and submit them for measurement.',
    actions: [
      { label: 'All takeoffs', kind: 'ghost', icon: 'arrow_back', href: '#/takeoffs' },
      { label: 'JamDash overview', kind: 'ghost', icon: 'space_dashboard', href: '#/home' }
    ]
  });

  return `<div class="takeoffs-page">
    ${!live ? demobar('Sample data — file uploads submit only on your live business hub.') : ''}
    ${head}
    <div data-takeoffs-view="new">
      ${sourceBanner}
      ${block({
        title: 'Project details & plans',
        icon: 'upload_file',
        body: `<form class="takeoff-form" data-takeoff-new-form${sourceAttrs} novalidate>
          <div class="takeoff-field">
            <label class="takeoff-label" for="takeoffTitle">Job name</label>
            <input id="takeoffTitle" name="title" type="text" class="takeoff-input" maxlength="120" required
              value="${esc(prefillTitle)}" placeholder="e.g. Maple Road Pole Barn" autocomplete="off">
          </div>
          <div class="takeoff-field">
            <label class="takeoff-label" for="takeoffNotes">Scope notes (optional)</label>
            <textarea id="takeoffNotes" name="owner_words" rows="4" class="takeoff-textarea" maxlength="2000"
              placeholder="e.g. Measure exterior walls and main roof deck; exclude covered porch.">${esc(prefillNotes)}</textarea>
          </div>
          <div class="takeoff-field">
            <label class="takeoff-label" for="takeoffFiles">Plan files (PDF, PNG, or JPG)</label>
            <input id="takeoffFiles" name="files" type="file" class="takeoff-file" accept=".pdf,.png,.jpg,.jpeg" multiple>
            <div class="takeoff-hint">Up to 500 MB per file (uploaded in 16 MB parts). Need to send DWG or DXF drawings? Export a PDF sheet set first.</div>
            <div class="takeoff-filelist" data-takeoff-filelist></div>
          </div>
          <div class="takeoff-form-actions">
            <button type="submit" class="btn btn--primary" data-takeoff-submit disabled>${icon('play_arrow')}Start takeoff</button>
            <a class="btn btn--ghost" href="#/takeoffs">Cancel</a>
          </div>
          <div class="takeoff-form-status" data-takeoff-form-status role="status" aria-live="polite"></div>
        </form>`
      })}
    </div>
  </div>`;
}

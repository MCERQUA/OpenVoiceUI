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

import { pageHead, tiles, block, empty, pill, filterbar, demobar, note, stepper, esc, icon,
         couldNotLoad, partFailed, signedOut, tryAgain } from '../ui.js';
import { normalize } from '../adapters.js';
import { inTime } from '../api.js';
import { shortDay } from '../dates.js';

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

/* Sample jobs are listed here as they are in the takeoff system, each one marked, after the business's own. */
const sampleMark = j => (j.test_data ? pill('Sample', 'neutral') : '');
const ownFirst = jobs => [...jobs.filter(j => !j.test_data), ...jobs.filter(j => j.test_data)];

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
  return band === 'green' ? 'High' : band === 'amber' ? 'Medium' : band === 'red' ? 'Low' : (Number.isFinite(pct) ? (pct >= 85 ? 'High' : pct >= 60 ? 'Medium' : 'Low') : 'Not checked yet');
}

/* A published sentence about how sure we are can carry the number: the word stays, the percentage goes. */
function noPercent(text) {
  const t = String(text || '');
  return /confiden|certain|\bsure\b/i.test(t) ? t.replace(/\s*\(?\b\d{1,3}(\.\d+)?\s?%\)?/g, '') : t;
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

const formatShortDate = value => shortDay(value) || '—';

function formatNumber(n) {
  if (!Number.isFinite(n)) return '0';
  return Number(n).toLocaleString('en-US', { maximumFractionDigits: 1 });
}

/* The figures with the contractor's changes in them. The server works them out; this view only shows them, so the list,
   this page, the takeoff system and the CSV say the same thing. Older revisions have none of this and show as issued. */
function headlineText(h) {
  if (!h || !(h.area_sqft > 0)) return '';
  const foam = (h.foam || []).map(f => `${formatNumber(Math.round(Number(f.board_feet)))} board feet ${f.foam_type === 'open_cell' ? 'open cell' : 'closed cell'}`);
  return [`${formatNumber(Number(h.area_sqft))} sq ft`, ...foam, h.changed_by_you > 0 ? 'includes your changes' : ''].filter(Boolean).join(' · ');
}

const isAdjusted = d => Boolean(d && d.effective && Array.isArray(d.effective.items));

/** Issued rows with the effective quantity, depth, board feet and include in their place; lines left out of the total
    by the contractor are dropped, and an option switched in is added. */
function effectiveItems(d) {
  if (!d) return [];
  if (!isAdjusted(d)) return Array.isArray(d.items) ? d.items : [];
  const rows = new Map([...(d.items || []), ...(d.alternates || [])].map(r => [String(r.item_id), r]));
  return d.effective.items.filter(e => e.in_base && rows.has(String(e.item_id))).map(e => {
    const row = rows.get(String(e.item_id));
    if (!e.adjustable) return row;
    const batt = row.product_kind === 'batt';
    return {
      ...row,
      quantity: e.unit === 'sq ft' ? e.area_sqft : e.quantity,
      thickness_in: batt ? null : e.thickness_in,
      board_feet: batt ? null : e.board_feet,
      r_value: e.fields && e.fields.r_value ? e.fields.r_value.value : null,
      sets: e.sets,
      waste_pct: e.fields && e.fields.waste_pct ? e.fields.waste_pct.value : null,
      // the issued sentence described the issued numbers
      basis: (e.fields && Object.values(e.fields).some(f => f.override)) ? 'changed by you' : row.basis
    };
  });
}

/* The hub's list adapter keeps only the fields it knows, so the headline figures and the view-only mark are read from
   the list as the server sends it. A failure leaves the list as it was. */
async function serverGet(path) {
  try {
    const get = (typeof globalThis.authFetch === 'function') ? globalThis.authFetch : fetch;
    return await inTime(async signal => {
      const res = await get(`/api/biz/v1/takeoff/${path}`, { credentials: 'same-origin', signal });
      return res.ok ? res.json() : { ok: false, status: res.status };   // the page says why: signed out, or try again
    });
  } catch (_) {
    return { ok: false, status: 0 };
  }
}

function viewOnly(data) {
  const boot = (typeof globalThis !== 'undefined' && (globalThis.JAMBOT_TAKEOFF || globalThis.JAMBOT_HUB)) || {};
  return Boolean((data && (data.readonly || data.view_only)) || boot.readonly);
}

function proofSrc(ctx, proofId) {
  if (!ctx || !ctx.job || !ctx.rev || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(String(proofId || ''))) return '';
  return `/api/biz/v1/takeoff/jobs/${encodeURIComponent(ctx.job)}/rev/${encodeURIComponent(ctx.rev)}/proof/${encodeURIComponent(proofId)}`;
}

function proofImg(ctx, proofId, caption, opts = {}) {
  const src = proofSrc(ctx, proofId);
  if (!src) return '';
  const q = new URLSearchParams({job: ctx.job, rev: ctx.rev, from: 'hub', proof: proofId});
  const viewer = `/takeoff/?${q}`;
  if (opts.thumb) {
    const capText = caption ? String(caption) : '';
    return `<a class="takeoff-proof takeoff-proof--thumb" href="${esc(viewer)}" target="_blank" rel="noopener" title="${esc(capText || 'View proof and source location')}"><img class="takeoff-proof__img" data-takeoff-proof loading="lazy" alt="${esc(capText || 'Plan crop showing how this was measured')}" src="${esc(src)}">${capText ? `<span class="takeoff-proof__cap">${esc(capText)}</span>` : ''}</a>`;
  }
  return `<a class="takeoff-proof" href="${esc(viewer)}" target="_blank" rel="noopener"><img class="takeoff-proof__img" data-takeoff-proof loading="lazy" alt="${esc(caption || 'Plan crop showing how this was measured')}" src="${esc(src)}"></a>`;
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
        ${sampleMark(j)}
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

/* A job with the new fields: the takeoff system's words and figures, one next step. */
function renderNewJobRow(T, j) {
  const h = j.headline;
  // area under a trust word this page does not know counts as "Check this"
  const sqft = { ...h?.tiers_sqft };
  for (const [t, v] of Object.entries(h?.tiers_sqft || {})) if (!TIER_ORDER.includes(t)) sqft.check = (sqft.check || 0) + v;
  const flags = ['check', 'scale'].filter(t => sqft[t] > 0)
    .map(t => `<span class="takeoff-tierline">${trustBadge(T, t)} ${fig(sqft[t], 0)} sq ft</span>`).join('');
  const full = takeoffSystemHref(j.job);
  // beside figures no job sentence: it can say "send it to quoting" where the job's page says not yet
  const next = h ? '' : (j.next_step_plain || j.sent.next_step_plain);
  return `<div class="takeoff-row${j.status === 'done' ? ' takeoff-row--done' : ''}" data-takeoff-row="${esc(j.job)}" data-takeoff-bucket="${esc(filterBucketFor(j.status))}" data-takeoff-status="${esc(j.status)}">
    <div class="takeoff-row__icon">${icon(j.status === 'done' ? 'check_circle' : j.status === 'failed' ? 'error' : j.status === 'needs_review' ? 'fact_check' : 'architecture')}</div>
    <div class="takeoff-row__main">
      <div class="takeoff-row__top">
        <a class="takeoff-row__title" href="#/takeoffs/${encodeURIComponent(j.job)}">${esc(j.title || j.job)}</a>
        <span data-to-status>${pill(statusWords(T, j.sent), statusPillKind(j.status))}</span>
        ${sampleMark(j)}
      </div>
      ${headlineText(h) ? `<div class="takeoff-row__meta" data-takeoff-headline="${esc(j.job)}"><strong>${esc(headlineText(h))}</strong></div>` : ''}
      ${flags ? `<div class="takeoff-tierlines">${flags}</div>` : ''}
      ${j.sent.progress && (j.sent.progress.quotable === false || (j.sent.progress.state && j.sent.progress.state !== 'done'))
        ? `<div class="takeoff-warn" data-to-draft>${DRAFT_WORDS}</div>` : ''}
      ${next ? `<div class="takeoff-row__next">${esc(next)}</div>` : ''}
      ${j.updated ? `<div class="takeoff-row__meta">Updated ${esc(formatShortDate(j.updated))}</div>` : ''}
    </div>
    <div class="takeoff-row__actions">
      <a class="btn btn--ghost" href="#/takeoffs/${encodeURIComponent(j.job)}">Open</a>
      <a class="btn btn--ghost" href="${esc(full)}" data-open-takeoff-system="${esc(j.job)}">${icon('open_in_new')}Open the full takeoff</a>
    </div>
  </div>`;
}

function renderJobRow(j, bizById = null, tool = null) {
  if (j.status === 'previous') return renderPreviousRow(j);
  const newer = Boolean(j.sent && (j.headline || j.sent.progress));
  if (newer && tool) return renderNewJobRow(tool, j);
  if (newer) {
    // its checks could not be loaded (the box above says so): the name and the way in, no figure and no mark.
    return `<div class="takeoff-row" data-takeoff-row="${esc(j.job)}" data-takeoff-bucket="${esc(filterBucketFor(j.status))}" data-takeoff-unchecked>
    <div class="takeoff-row__main"><a class="takeoff-row__title" href="#/takeoffs/${encodeURIComponent(j.job)}">${esc(j.title || j.job)}</a>${sampleMark(j)}</div>
    <div class="takeoff-row__actions"><a class="btn btn--ghost" href="#/takeoffs/${encodeURIComponent(j.job)}">Open</a></div>
  </div>`;
  }
  const bucket = filterBucketFor(j.status);
  const linkedBiz = (bizById && j.linked_business_job_id) ? bizById.get(j.linked_business_job_id) : null;
  const trust = !j.unread && j.trust_summary && j.trust_summary.total > 0
    ? `${j.trust_summary.verified}/${j.trust_summary.total} verified`
    : (j.trust_summary && j.trust_summary.needs_review > 0
      ? `${j.trust_summary.needs_review} to review`
      : null);
  const metaParts = [
    j.rev ? j.rev : null,
    j.updated ? `Updated ${formatShortDate(j.updated)}` : (j.created ? `Created ${formatShortDate(j.created)}` : null),
    trust,
    j.source_ref && j.source_ref.title ? `Started from ${j.source_ref.title}` : null
  ].filter(Boolean);

  return `<div class="takeoff-row${j.status === 'done' ? ' takeoff-row--done' : ''}${j.chain && j.chain.complete ? ' takeoff-row--complete' : ''}" data-takeoff-row="${esc(j.job)}" data-takeoff-bucket="${esc(bucket)}" data-takeoff-status="${esc(j.status)}">
    <div class="takeoff-row__icon">${icon(j.status === 'done' ? 'check_circle' : j.status === 'failed' ? 'error' : j.status === 'needs_review' ? 'fact_check' : 'architecture')}</div>
    <div class="takeoff-row__main">
      <div class="takeoff-row__top">
        <a class="takeoff-row__title" href="#/takeoffs/${encodeURIComponent(j.job)}/measurements">${esc(j.title || j.job)}</a>
        ${pill(j.status_label, statusPillKind(j.status))}
        ${j.chain && j.chain.complete ? pill('Complete', 'ok') : ''}
        ${phasePill(j)}
        ${sampleMark(j)}
      </div>
      ${!j.unread && headlineText(j.headline) ? `<div class="takeoff-row__meta" data-takeoff-headline="${esc(j.job)}"><strong>${esc(headlineText(j.headline))}</strong></div>` : ''}
      ${!j.unread && !headlineText(j.headline) && j.next_step_plain ? `<div class="takeoff-row__next">${esc(j.next_step_plain)}</div>` : ''}
      ${renderChainSteps(j, linkedBiz)}
      ${metaParts.length ? `<div class="takeoff-row__meta">${esc(metaParts.join(' · '))}</div>` : ''}
    </div>
    <div class="takeoff-row__actions">
      <a class="btn btn--ghost" href="#/takeoffs/${encodeURIComponent(j.job)}/measurements">Summary</a>
      <a class="btn btn--ghost" href="${esc(takeoffSystemHref(j.job, j.rev))}" data-open-takeoff-system="${esc(j.job)}">${icon('open_in_new')}Open the full takeoff</a>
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
        <div class="takeoff-archive-subhead">Issued quote ${esc(q.no || '')}${q.issued_at ? ` · ${esc(formatShortDate(q.issued_at))}` : ''} (from your quotes)</div>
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
        <div class="takeoff-archive-subhead">What was measured</div>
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
            <span><strong>Reference:</strong> ${esc(bj.id)}</span>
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
      <a class="btn btn--ghost" href="${esc(startHref)}" data-start-from-record="business_job:${esc(bj.id)}">${icon('play_arrow')}Start from this</a>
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
        ${pill('Older takeoff', 'neutral')}
      </div>
      ${cv.summary ? `<div class="takeoff-row__next">${esc(cv.summary)}</div>` : ''}
      ${metaParts.length ? `<div class="takeoff-row__meta">${esc(metaParts.join(' · '))}</div>` : ''}
    </div>
    <div class="takeoff-row__actions">
      <a class="btn btn--ghost" href="${esc(cv.open_url)}" target="_blank" rel="noopener" data-open-canvas-takeoff="${esc(cv.id)}">${icon('open_in_new')}View original</a>
      <a class="btn btn--ghost" href="${esc(startHref)}" data-start-from-record="canvas_takeoff:${esc(cv.id)}">${icon('play_arrow')}Start from this</a>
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
  const headSpec = {
    title: 'Takeoffs',
    sub: 'Your takeoffs and earlier quotes.',
    actions: [
      { label: 'New takeoff', kind: 'primary', icon: 'upload_file', href: '#/takeoffs/new' }
    ]
  };
  let head = pageHead(headSpec);

  // Prefer unified /api/biz/v1/takeoff/archive when available in live mode; gracefully fall back to takeoff.list
  let archive = null;
  let res = null;
  let earlierFailed = false;
  let archRes = null;
  if (live) {
    archRes = await api.get('takeoff.archive').catch(() => ({ ok: false }));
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
    } else {
      // 404 = this server keeps no earlier records; anything else = they exist for all we know and we could not read them
      earlierFailed = !(archRes && (archRes.status === 404 || archRes.kind === 'not_connected'));
    }
  }
  const earlierNote = earlierFailed
    ? `<div data-takeoffs-earlier="not-loaded" role="status">${partFailed('your earlier quotes and pages', archRes)}</div>`
    : '';
  if (!res) {
    res = await api.get('takeoff.list');
  }
  const isNotFound = !res.ok && (res.status === 404 || res.kind === 'not_connected');

  if (isNotFound) {
    return `<div class="takeoffs-page">
      ${head}
      ${earlierNote}
      <div data-takeoffs-view="list" data-takeoffs-state="empty">
        ${block({
          body: `<div class="takeoff-empty-wrap">
            ${empty({
              icon: 'architecture',
              title: 'No takeoffs yet',
              note: 'Upload a plan set to start your first takeoff. Each completed job will appear here with its measured quantities.'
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
        ${block({ body: couldNotLoad('your takeoffs', { from: res }) })}
      </div>
    </div>`;
  }

  const d = res.data && res.data.counts ? res.data : normalize('takeoff.list', res.data);
  const sent = live ? await serverGet('jobs') : null;
  // an answer without a list of jobs is no answer
  const read = Array.isArray(sent?.jobs);
  const sentById = new Map((read ? sent.jobs : []).map(j => [j.job, j]));
  // ask for the takeoff system's code only when the server's answer has something new for it to read
  const wantsTool = [...sentById.values()].some(j => j.headline || j.progress);
  const tool = wantsTool ? await loadTool() : null;
  const readOnly = viewOnly(sent) || viewOnly(res.data);
  if (readOnly) head = pageHead({ ...headSpec, actions: headSpec.actions.filter(a => a.href !== '#/takeoffs/new') });
  const isFixture = !live || Boolean(d.is_sample_fixture);
  const shownJobs = ownFirst(d.jobs || []);
  const samples = shownJobs.filter(j => j.test_data).length;
  // the checks of a job are unread: no answer, the job is not in it, or the code that reads them is missing
  const unreadJob = j => live && (!read || !sentById.has(j.job) || (wantsTool && !tool));
  const notLoaded = live && (!read || shownJobs.some(unreadJob) || (wantsTool && !tool)) ? notLoadedBox('these takeoffs', sent) : '';
  const visibleJobs = shownJobs.map(j => {
    const row = sentById.get(j.job);
    if (row && (row.headline || row.progress)) return { ...j, headline: row.headline, sent: row };
    return unreadJob(j) ? { ...j, unread: true } : j;      // no figure, no verified count, no "ready"
  });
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
  const pausedNote = `${notLoaded}${d.lane_paused
    ? note("Takeoff processing is currently paused. New uploads stay marked Received and will start as soon as processing resumes.", 'warn')
    : ''}`;

  if (!totalAll) {
    return `<div class="takeoffs-page">
      ${sampleBanner}
      ${head}
      ${pausedNote}
      ${earlierNote}
      <div data-takeoffs-view="list" data-takeoffs-state="empty">
        ${block({
          body: `<div class="takeoff-empty-wrap">
            ${empty({
              icon: 'architecture',
              title: earlierFailed ? 'No current takeoffs to show' : 'No takeoffs yet',
              note: d.lane_paused
                ? "Status: Received — upload plans now and we'll start measuring as soon as processing resumes."
                : 'Upload a plan set to start your first takeoff. Open jobs stay at the top so you never miss items needing review.'
            })}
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
      label: 'Everything on file',
      note: 'Takeoffs and earlier records'
    }),
    api.metric({
      value: visibleJobs.length,
      display: String(visibleJobs.length),
      state: attentionCount > 0 ? 'warn' : 'ok',
      icon: 'architecture',
      label: 'Takeoffs',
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
      label: 'Older takeoffs',
      note: 'Saved earlier'
    })
  ] : [
    api.metric({
      value: visibleJobs.length,
      display: String(visibleJobs.length),
      state: 'ok',
      icon: 'architecture',
      label: earlierFailed ? 'Current takeoffs' : 'Total takeoffs',
      note: earlierFailed ? 'Earlier quotes not counted' : isFixture ? 'Sample data' : samples ? `${samples} marked Sample` : 'For your business'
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
      note: 'Finished'
    })
  ];

  // the jobs come first and carry no numbers on the buttons; the counts follow the lists
  const filterChips = hasArchiveExtras ? [
    { label: 'All', val: 'all' },
    ...(visibleJobs.length ? [{ label: 'Takeoffs', val: 'new_system' }] : []),
    ...(businessJobs.length ? [{ label: 'Earlier quotes', val: 'business_jobs' }] : []),
    ...(canvasTakeoffs.length ? [{ label: 'Older takeoffs', val: 'canvas_takeoffs' }] : []),
    ...(attentionCount > 0 ? [{ label: 'Needs review', val: 'attention' }] : []),
    ...(doneCount > 0 ? [{ label: 'Done', val: 'done' }] : [])
  ] : [
    { label: 'All', val: 'all' },
    { label: 'Needs review', val: 'attention' },
    { label: 'In progress', val: 'active' },
    { label: 'Done', val: 'done' }
  ];

  const newSystemBlock = visibleJobs.length ? `<div data-takeoff-archive-section="new_system">
    ${block({
      title: isFixture ? 'Takeoffs (Sample data)' : `Your takeoffs (${visibleJobs.length})`,
      icon: 'architecture',
      flush: true,
      body: `<div class="takeoff-list" id="takeoffsList">${visibleJobs.map(j => renderJobRow(j, bizById, tool)).join('')}</div>`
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
      title: `Older takeoffs (${canvasTakeoffs.length})`,
      icon: 'history_edu',
      flush: true,
      body: `<div class="takeoff-list" id="takeoffsCanvasPages">${canvasTakeoffs.map(renderCanvasTakeoffRow).join('')}</div>`
    })}
  </div>` : '';

  return `<div class="takeoffs-page">
    ${sampleBanner}
    ${head}
    ${pausedNote}
    ${earlierNote}
    <div data-takeoffs-view="list" data-takeoffs-state="${isFixture ? 'fixture' : 'live'}"${earlierFailed ? '' : ` data-archive-total="${totalAll}"`}>
      ${filterbar(filterChips, 0, { group: 'takeoffs' })}
      ${newSystemBlock}
      ${businessJobsBlock}
      ${canvasTakeoffsBlock}
      ${tiles(kpiTiles)}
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
    const visible = ownFirst(d.jobs || []);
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
  const ruleText = whole.rule || whole.reason || (redEnv ? 'Confirm the low lines before quoting.' : '');
  return `<div class="takeoff-whole-box${redEnv ? ' takeoff-whole-box--red' : ''}" data-takeoff-whole="1">
    <div>
      <strong>How sure the whole takeoff is</strong>
      ${ruleText ? `<div class="muted" style="font-size:13px;margin-top:2px">${esc(noPercent(ruleText))}</div>` : ''}
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      ${sc != null ? pill(bandLabel(whole.band, sc), bandPillKind(whole.band, sc)) : (whole.band ? pill(bandLabel(whole.band, null), bandPillKind(whole.band)) : '')}
      ${redEnv ? pill('Low', 'bad') : ''}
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
      : (a.mark_status === 'flagged' ? 'Needs review' : (a.mark_status || 'Not checked yet'));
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
      ${a.why ? `<div class="takeoff-comp__why">${esc(noPercent(a.why))}</div>` : ''}
      ${evHtml}
      ${sameAsHtml}
    </div>`;
  }).join('');

  const compsHtml = comps.length
    ? `<div class="takeoff-comps" data-takeoff-components="1">${comps.map(c => {
        const lbl = c.name || COMP_LABELS[c.k] || c.k || 'Factor';
        return `<div class="takeoff-comp">
          <div class="takeoff-comp__top"><span>${esc(lbl)}</span></div>
          ${c.why ? `<div class="takeoff-comp__why">${esc(noPercent(c.why))}</div>` : ''}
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
      <summary><span>How this was measured</span><span class="muted" style="font-size:12.5px">${aspects.length} aspect${aspects.length === 1 ? '' : 's'}${comps.length ? ` · ${comps.length} factors` : ''}${reviewNotes.length ? ` · ${reviewNotes.length} note${reviewNotes.length === 1 ? '' : 's'}` : ''}</span></summary>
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

/* ---------- One takeoff, one set of words: the job page of a takeoff that has the new fields ----------
   Trust words, the "shown" tier, the check list, the headline and the progress words come from the takeoff system's own
   modules (the same files /takeoff/ runs), so there is no second copy to drift. Every quantity is the server's. */
const TOOL_ASSETS = '/takeoff/assets/js/';

async function loadTool() {
  const base = globalThis.JAMBOT_TAKEOFF_ASSETS || TOOL_ASSETS;
  try {
    const [screen, adjust] = await Promise.all([import(base + 'screen.js'), import(base + 'adjust.js')]);
    const need = [screen.shownTier, screen.hasTrust, screen.checkRows, screen.headlineOf, screen.openNotes, screen.progressOf,
      screen.plainNote, screen.renderWhyReview, screen.renderHeldOut, screen.renderHeadline, adjust.lines, adjust.isStamped,
      adjust.isBatt];
    return screen.TIERS && need.every(f => typeof f === 'function') ? { screen, adjust } : null;
  } catch (_) {
    return null;   // an older takeoff system, or none: the page stays as it was
  }
}

const FOAM_WORDS = { closed_cell: 'Closed cell', open_cell: 'Open cell' };
const SURFACE_WORDS = { wall: 'Walls', gable_wall: 'Gables', roof: 'Roof', ceiling_sloped: 'Sloped ceiling', ceiling_flat: 'Flat ceiling',
  floor: 'Floor', soffit: 'Soffit', crawlspace: 'Crawl space', foundation: 'Foundation' };
const CHANGE_WORDS = { r_value: 'R value', thickness_in: 'thickness', area_sqft: 'area', foam_type: 'foam', scale_factor: 'scale',
  wall_height_ft: 'wall height', pitch_in12: 'roof pitch', waste_pct: 'waste' };
const STOPPED_WORDS = { held: 'Held for review', failed: 'The takeoff did not finish', stalled: 'Nothing new for a while' };
const TIER_ORDER = ['check', 'scale', 'read_once', 'checked', 'confirmed'];

const has = v => v != null && Number.isFinite(Number(v));
const fig = (v, digits) => (has(v) ? Number(v).toLocaleString('en-US', { maximumFractionDigits: digits }) : '—');
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const DRAFT_PROMPT = 'Add your plan files to begin.';

const statusWords = (T, pub) => (T && T.screen.LIVE.has(pub?.progress?.state) && pub.progress.phase_label) || pub?.status_label || pub?.status || 'Checking';

const trustBadge = (T, tier) => (T && tier && T.screen.TIERS[tier]
  ? `<span class="takeoff-trust takeoff-trust--${esc(tier)}" data-to-trust="${esc(tier)}">${esc(T.screen.TIERS[tier].label)}</span>` : '');

/** The figures of one line, in the same words and rounding as its card in the takeoff system. */
function lineFigures(T, row, eff) {
  if (typeof T.screen.figures === 'function') return T.screen.figures(row, eff);
  if (eff.unit !== 'sq ft') {
    return [`${fig(eff.quantity, 2)} ${eff.unit || ''}`, has(eff.thickness_in) ? `${fig(eff.thickness_in, 2)} in` : '',
      has(eff.board_feet) ? `${fig(eff.board_feet, 0)} board feet` : '', eff.in_base ? '' : 'not in the total'].filter(Boolean);
  }
  const r = eff.fields?.r_value?.value;
  const batt = T.adjust.isBatt(row) && !eff.foam_type;
  const typed = eff.fields?.area_sqft?.override ? (has(row.quantity) ? ` (typed; we measured ${fig(row.quantity, 1)})` : ' (typed)') : '';
  return [has(eff.area_sqft) ? `${fig(eff.area_sqft, 1)} sq ft${typed}` : 'no area yet', has(r) ? `R-${fig(r, 2)}` : '',
    !batt && has(eff.thickness_in) ? `${fig(eff.thickness_in, 2)} in` : '', !batt && has(eff.board_feet) ? `${fig(eff.board_feet, 0)} board feet` : '',
    batt ? 'batts' : '', eff.in_base ? '' : 'not in the total'].filter(Boolean);
}

/** What the owner changed on one line, named. */
function changedWords(eff) {
  const names = Object.entries(eff.fields || {}).filter(([, f]) => f && f.override).map(([k]) => CHANGE_WORDS[k] || k.replace(/_/g, ' '));
  if (eff.levels?.in_base) names.push(eff.in_base ? 'put in the total' : 'taken out of the total');
  return names.join(', ');
}

/** Area per kind of surface: the server's own line areas added up by the server's rule for the measured total. Said only
 *  when the parts give that total; optional lines and second layers are in neither. */
function surfaceAreas(detail, total) {
  const found = new Map();
  for (const e of detail.effective.items) {
    if (!e.in_base || e.unit !== 'sq ft' || !has(e.area_sqft) || e.second_layer) continue;
    const name = SURFACE_WORDS[e.surface_kind] || 'Other';
    found.set(name, (found.get(name) || 0) + Number(e.area_sqft));
  }
  const sum = [...found.values()].reduce((a, b) => a + b, 0);
  return has(total) && Math.abs(sum - Number(total)) < 0.05 ? [...found.entries()] : [];
}

/* ---------- Doubts: an overview may say less than the takeoff system, never less doubt ---------- */
const badCheck = c => c?.status === 'conflict' || c?.status === 'warn';
const checkWords = (T, c) => `Drawing check, ${c.status === 'conflict' ? 'does not agree' : 'look at this'}: ${T.screen.plainNote(c.why)}`;
const DRAFT_WORDS = 'Draft numbers, not final. They cannot go to quoting.';

/** Other areas the takeoff system offers for a line than the one in force. */
const openChoices = (row, eff) => (row.area_choices || []).filter(c => !has(eff?.area_sqft) || Math.abs(c.value - eff.area_sqft) > 0.01);

/** What the takeoff system holds against one line beside its trust word. */
function lineDoubts(T, row, eff) {
  const out = [].concat(row.foggy || []).filter(Boolean).map(n => T.screen.plainNote(n));
  for (const c of (row.plan_checks || []).filter(badCheck)) out.push(checkWords(T, c));
  for (const w of eff?.warnings || []) out.push(w.text || `${String(w.code || '').replace(/_/g, ' ')}.`);
  if (eff?.r_short_by > 0 && has(eff.achieved_r) && !(T.adjust.isBatt(row) && !eff.foam_type)) {
    out.push(`Reaches R-${fig(eff.achieved_r, 2)}, short by R-${fig(eff.r_short_by, 2)}.`);
  }
  const choices = openChoices(row, eff);
  if (choices.length) out.push(`Another reading is offered: ${choices.map(c => c.label).join(' or ')}.`);
  return [...new Set(out)];
}

/* What goes to a quote: the takeoff system's own rule (effective.py handoff_filter and section_for, with the owner's
   marks as service.py reads them). A test compares this with that code line by line. */
const FOAM_TYPES = ['closed_cell', 'open_cell'];
const CLEARS = { qty: ['area_sqft'], spec: ['thickness_in', 'r_value'], scope: ['in_base'] };
// reason -> [what the page says, whether it stops the all-clear]
const QUOTE_OUT = {
  no_quantity: ['No measured quantity yet', true],
  field_verify: ['Rough area, type the area you confirmed', true],
  red_review: ['Still needs review, verify it first', true],
  no_depth: ['No depth yet', true],
  not_foam: ['Not a spray foam line, quote it separately', false],
  not_area: ['Not an area, quote it separately', false]
};

/* A mark names one part of one line: marking the size right says nothing about the scope. */
const partKey = (item, part) => `${item}|${part.node_id ?? ''}|${part.aspect_group ?? ''}`;
const verifiedParts = marks => new Set(Object.values(marks)
  .filter(m => ['verified', 'overridden'].includes(m?.user_verdict) && m.item_id).map(m => partKey(m.item_id, m)));

/** The state the quote step gives a line (effective.py line_tier and tier_now): 'check' and 'scale' go out as not proven. */
function tierNow(row, eff) {
  const how = row.trust?.how_much || {};
  const warned = code => (eff.warnings || []).some(w => w.code === code);
  if (eff.confirmed) return 'confirmed';
  if (eff.fields?.area_sqft?.override) {
    return (eff.assistant_entered || []).includes('area_sqft') || warned('area_implausible') ? 'check' : 'confirmed';
  }
  if (warned('scale_implausible')) return 'check';
  if (eff.area_moved && ['confirmed', 'checked'].includes(how.tier)) return 'read_once';
  if (how.tier !== 'check') return how.tier;
  if (typeof how.asked_r === 'number' && eff.fields?.r_value?.value !== how.asked_r) return 'read_once';
  return how.shared === 'scale' && !how.own ? (eff.scale_settled ? 'read_once' : 'scale') : how.tier;
}

/** '' = the line goes to a quote; else why not ('not_in_base' = an option, said on the line itself). */
function quoteReason(row, eff, verified) {
  if (!eff.in_base) return 'not_in_base';
  const number = v => typeof v === 'number' && Number.isFinite(v);
  const quantity = eff.unit === 'sq ft' ? eff.area_sqft : eff.quantity;
  if (!number(quantity) || quantity <= 0) return 'no_quantity';
  const changed = new Set(Object.entries(eff.fields || {}).filter(([, f]) => f?.override).map(([k]) => k));
  if (eff.levels?.in_base) changed.add('in_base');
  if ((row.flags || []).includes('field_verify') && !changed.has('area_sqft')) return 'field_verify';
  let aspects = (row.aspects || []).filter(a => a && typeof a === 'object').map(a => ({ ...a, kind: a.aspect_group || a.aspect_kind }));
  if (aspects.some(a => a.kind !== 'overall')) aspects = aspects.filter(a => a.kind !== 'overall');
  const red = aspects.some(a => a.band === 'red' && a.mark_status !== 'verified' && !verified.has(partKey(row.item_id, a))
    && !(CLEARS[a.kind] || []).some(k => changed.has(k)) && !(a.kind === 'spec' && a.default_only === true));
  if (red) return 'red_review';
  if (eff.unit !== 'sq ft') return 'not_area';
  if (!FOAM_TYPES.includes(eff.foam_type)) return 'not_foam';
  return number(eff.thickness_in) && eff.thickness_in > 0 ? '' : 'no_depth';
}

/** The owner marked the line to be looked at again; the takeoff system shows that mark. */
function flaggedByOwner(row, marks) {
  const wrong = v => v === 'flagged' || v === 'not_true';
  const mine = Object.values(marks).filter(m => String(m?.item_id) === String(row.item_id));
  return mine.some(m => wrong(m.user_verdict)) || (row.aspects || []).some(a => wrong(a?.mark_status)
    && !mine.some(m => m.node_id === a.node_id && m.aspect_group === a.aspect_group));
}

const unknownTier = row => Boolean(row.trust?.how_much?.tier && !TIER_ORDER.includes(row.trust.how_much.tier));

/** The owner's own answer is no doubt: the takeoff system takes the line into the quote. Its words stay on the line. What
 *  the assistant entered for them still counts. */
function ownAnswer(w, eff) {
  const theirs = eff.assistant_entered || [];
  return (w.code === 'area_overrides_geometry' && eff.fields?.area_sqft?.override === true && !theirs.includes('area_sqft'))
    || (w.code === 'provisional_scale' && eff.scale_settled === true && !theirs.includes('scale_factor'));
}

/** Every reason the takeoff system has against these numbers: not ready, needs review, not measured, left out, assumed.
 *  `any` alone decides whether the page may say there is nothing to check, nothing needed, or "use it for your quote".
 *  `info` is said too, and does not stop it: the numbers that are there hold. */
function jobDoubts(T, { pub, detail, h, isCurrentRev, all, checks, marks, marksUnread }) {
  const e = detail.effective;
  const trusted = T.screen.hasTrust(detail);
  const unproven = row => row.calc?.scale?.status === 'provisional' && !detail.overrides?.sheets?.[row.calc.scale.sheet_id]?.scale_factor;
  const scale = h?.tiers_sqft?.scale > 0 || all.some(l => unproven(l.row) || (trusted && T.screen.shownTier(detail, l.row) === 'scale'));
  const notes = T.screen.openNotes(detail);
  const drawing = (detail.plan_checks || []).filter(c => !(c.item_ids || []).length && badCheck(c));
  const lines = all.filter(l => lineDoubts(T, l.row, { ...l.eff,
    warnings: (l.eff.warnings || []).filter(w => !ownAnswer(w, l.eff)) }).length);
  const words = [];
  const unsized = (e.incomplete || []).map(id => all.find(l => String(l.row.item_id) === String(id))?.eff.label || id);
  if (unsized.length) words.push(['incomplete', `No size or depth yet, so not in your totals: ${unsized.join(', ')}.`]);
  const pending = (detail.pending || []).map(p => p?.label || p?.item_id).filter(Boolean);
  if (pending.length) words.push(['pending', `Not measured, not in your totals: ${pending.join(', ')}.`]);

  const info = [];
  const named = list => list.map(l => l.eff.label).join(', ');
  const ids = list => list.map(l => String(l.row.item_id));
  const unsizedIds = new Set((e.incomplete || []).map(String));
  const verified = verifiedParts(marks);
  const left = new Map();
  let quotable = 0;
  for (const l of all) {
    const why = quoteReason(l.row, l.eff, verified);
    if (!why) quotable += 1;
    // options say so on their own line; a line without a size or depth is already named above
    if (!QUOTE_OUT[why] || (['no_quantity', 'no_depth'].includes(why) && unsizedIds.has(String(l.row.item_id)))) continue;
    left.set(why, [...(left.get(why) || []), l]);
  }
  for (const [why, list] of left) {
    const [said, stops] = QUOTE_OUT[why];
    (stops ? words : info).push([`quote-${why}`, `Left out of a quote. ${said}: ${named(list)}.`, ids(list)]);
  }
  if (!quotable) words.push(['none', 'No line is ready to go to a quote yet.']);
  const flagged = all.filter(l => flaggedByOwner(l.row, marks));
  if (flagged.length) words.push(['flagged', `Marked by you to look at again: ${named(flagged)}.`, ids(flagged)]);
  if (marksUnread) words.push(['marks', 'We could not read your marks on these lines. Check them in the full takeoff.']);
  // a trust word this page does not know is not a settled one (the takeoff system's reader gives none for it)
  const odd = all.filter(l => unknownTier(l.row));
  if (odd.length || Object.entries(h?.tiers_sqft || {}).some(([t, v]) => v > 0 && !TIER_ORDER.includes(t))) {
    words.push(['unknown-tier', `Marked “Check this”: ${named(odd) || 'part of the area'}.`, ids(odd)]);
  }
  // what the quote step marks "CHECK THIS, not proven" and counts before sending
  const toQuote = all.filter(l => !quoteReason(l.row, l.eff, verified));
  const open = trusted ? toQuote.filter(l => ['check', 'scale'].includes(tierNow(l.row, l.eff))) : [];
  if (open.length) {
    words.push(['not-proven', `${open.length} of the ${toQuote.length} lines for your quote ${open.length === 1 ? 'is' : 'are'} not proven: ${named(open)}. The mark goes with the line to the quote; check it before you give a price.`, ids(open)]);
  }
  const set = planSetWords(T, detail);
  const register = pub?.checks?.sheet_register?.status;
  if (set && !set.complete) words.push(['sheets', set.text]);
  else if (register && register !== 'COMPLETE') words.push(['sheets', 'We are not sure we have every plan sheet, so some work may be missing.']);
  else if (set) info.push(['all-here', set.text]);

  if (e.default_share_pct > 0 || e.items.some(x => x.in_base && x.assumption_count > 0)) {
    info.push(['assumed', 'Some values are assumed, not read from the plans. The full takeoff marks them on each line.']);
  }
  const heldOut = (detail.held_out || []).length;
  if (heldOut) info.push(['left-out', `${plural(heldOut, 'surface')} left out of the total: see “Notes about this takeoff” below.`]);
  const lineName = new Map(all.map(l => [String(l.row.item_id), l.eff.label]));
  const coats = (e.coating || []).map(c => `${c.label || String(c.kind || 'coating').replace(/_/g, ' ')}${lineName.has(String(c.host_item_id)) ? ` (${lineName.get(String(c.host_item_id))})` : ''}${c.in_base ? '' : ', option'}`);
  if (coats.length) info.push(['coating', `Coating lines, not in the board feet: ${coats.join('; ')}.`]);
  if (detail.sheet_issue) info.push(['pictures', 'We could not match the plan pictures to their sheets, so check the sheet numbers.']);
  if (detail.code_note?.words) info.push(['code', detail.code_note.words]);

  if (h?.tiers_sqft?.check > 0 && !checks.length) words.push(['tier', `${fig(h.tiers_sqft.check, 0)} sq ft is marked “Check this”. See your lines below.`]);
  if ((e.not_carried || []).length || (e.unused || []).length) words.push(['orphan', 'An earlier change of yours is not applied to these numbers.']);
  if (isCurrentRev && T.screen.renderWhyReview(pub, detail)) words.push(['review', 'Why it says “Needs review” is under “Notes about this takeoff” below.']);
  const far = h?.far_area_lines > 0;
  let any = Boolean(checks.length || scale || notes.length || drawing.length || lines.length || words.length || far || e.incomplete?.length);
  // The takeoff system shows "Needs review" on every view of such a job, so this page always says it. By itself it stops
  // the all-clear only where no reason is listed: none was given, or this is an older version.
  if (pub?.status === 'needs_review' && !words.some(([kind]) => kind === 'review')) {
    const say = ['status', 'The takeoff system marks this job “Needs review”.'];
    if (any || (isCurrentRev && pub.review_lines?.length)) info.push(say);
    else { words.push(say); any = true; }
  }
  return { any, scale, notes, drawing, lines, words, info };
}

/* The takeoff system's own words, read back out of what it renders (a template runs and loads nothing). */
function toolNodes(html) {
  const template = document.createElement('template');
  template.innerHTML = html;
  return template.content;
}
const nodeText = node => (node ? node.textContent.replace(/\s+/g, ' ').trim() : '');

/** "Is it all here?": the sentence the takeoff system shows about the plan set, or null when it shows none. */
function planSetWords(T, detail) {
  if (T?.adjust.renderPartialSet) {
    const root = toolNodes(T.adjust.renderPartialSet(detail));
    const complete = Boolean(root.querySelector('[data-all-here="complete"]'));
    const affects = !complete && detail.plan_set?.affects?.length ? ` This can change: ${detail.plan_set.affects.join(', ')}.` : '';
    return nodeText(root) ? { complete, text: `${nodeText(root)}${affects}` } : null;
  }
  const reg = detail?.register;
  if (!reg?.status || reg.status === 'COMPLETE') return null;
  const missing = (reg.missing || []).join(', ');
  return { complete: false, text: `Your totals may be short. ${reg.banner
    || `We cannot prove these are all the sheets${missing ? `; missing ${missing}` : ''}.`}` };
}

/** Under the total: the doubt about it, the waste figure and what to order, in the takeoff system's words and numbers. */
function headlineWords(T, h, detail, draft, incomplete) {
  const root = toolNodes(T.screen.renderHeadline(h, { draft, incomplete, detail }));
  const tiers = [...root.querySelectorAll('.tk-headline__tiers > *')].map(x => {
    const badge = x.querySelector('[data-tier]');
    return { tier: badge?.dataset.tier, words: nodeText(x).replace(nodeText(badge), '').replace('\u203a', '').trim() };
  });
  const foam = new Map([...root.querySelectorAll('[data-head-foam]')].map(f => [f.dataset.headFoam, {
    waste: nodeText(f.querySelector('[data-head-bfw]')?.previousElementSibling),
    order: [...(f.querySelector('[data-head-order]')?.children || [])].map(nodeText)
  }]));
  return { tiers, foam };
}

/** A job without the new checks keeps today's page. What its quote step would leave out is still said. */
function olderPageDoubts(T, d, marks) {
  const verified = verifiedParts(marks);
  const pending = (d?.pending || []).map(p => p?.label || p?.item_id).filter(Boolean);
  const red = (d?.items || []).filter(it => (it.aspects || []).some(a => a?.band === 'red' && a.mark_status !== 'verified'
    && !verified.has(partKey(it.item_id, a)))).map(it => it.label || it.item_id);
  const set = planSetWords(T, d);
  return [
    set && !set.complete ? `<p class="takeoff-warn" data-to-doubt="sheets">${esc(set.text)}</p>` : '',
    pending.length ? `<p class="takeoff-warn" data-to-doubt="pending">${esc(`Not measured, not in your totals: ${pending.join(', ')}.`)}</p>` : '',
    red.length ? `<p class="takeoff-warn" data-to-doubt="quote-red_review">${esc(`Left out of a quote. Still needs review, verify it first: ${red.join(', ')}.`)}</p>` : ''
  ].join('');
}

/** A takeoff with checks, and no way to read them: no figure, no mark, no button from the old page. */
const notLoadedBox = (what = 'this takeoff', from = null) => {
  // a read that failed can be tried again; the takeoff system's code, once it did not load, only comes with a new page
  const lost = signedOut(from) || [from].flat().some(r => r && r.ok === false);
  return `<div class="takeoff-warn" data-takeoff-not-loaded role="alert"${lost ? ' data-load-failed' : ''}>
    <p>${signedOut(from) ? `You are signed out, so the checks for ${what} can't be shown. Do not use these numbers yet.`
      : `We could not load the checks for ${what}. Do not use these numbers yet.${lost ? '' : ' Reload the page.'}`}</p>
    ${lost ? tryAgain(from) : '<button type="button" class="btn btn--ghost" data-takeoff-reload>Reload the page</button>'}
  </div>`;
};

/** Is it finished, and the one next step. */
function finishedWords(T, job, pub, detail, rows) {
  const p = T.screen.progressOf(pub, rows > 0);
  const next = job.next_step_plain || '';
  if (p && !T.screen.LIVE.has(p.state) && !['done', 'held', 'failed', 'stalled'].includes(p.state)) {
    return { done: false, head: 'We cannot tell where this one stands.', text: 'Open the full takeoff.', next: '' };
  }
  // figures on screen while the job waits or runs again are those of the version before
  if (rows > 0 && (job.no_projection || job.status === 'queued' || job.status === 'processing' || (p && T.screen.LIVE.has(p.state)))) {
    return { done: false, head: 'Being worked on again.', text: 'These are the numbers of the last version.', next: p?.what_next || '' };
  }
  if (p && T.screen.LIVE.has(p.state)) {
    return { done: false, head: p.state === 'queued' ? 'Not finished. Waiting to start.' : 'Not finished. We are working on it.', text: p.phase_label || '', next: p.what_next || next };
  }
  if (p && p.state !== 'done') {
    return { done: false, head: `${(T.screen.STOPPED || STOPPED_WORDS)[p.state] || 'Stopped'}.`, text: p.reason || 'No reason was recorded.', next: p.what_next || 'Add or replace the plans to run it again.' };
  }
  if (pub.progress?.quotable === false || pub.hold || detail.draft === true) {
    // no job sentence here: it can say "send it to quoting", and a draft cannot go
    return { done: false, head: 'Check this draft.', text: p?.reason || '', next: p?.what_next || '' };
  }
  if (!p && (job.status === 'queued' || job.status === 'processing')) return { done: false, head: 'Not finished yet.', text: '', next };
  if (!p && job.status === 'failed') return { done: false, head: `${STOPPED_WORDS.failed}.`, text: '', next };
  return { done: true, head: 'The takeoff is finished.', text: '', next };
}

/** Open = no published answer, and nothing saved on this page that is still waiting (a `why_open` reason means the saved
 *  words did not settle it). Everything else is what the owner already told us. All of these fields are the owner's own
 *  words or about them: always escaped. */
function splitQuestions(questions, savedAnswers) {
  const open = [];
  const told = [];
  questions.forEach((q, i) => {
    const saved = savedAnswers[q.question_id || q.id];
    (!q.answer && (q.why_open || saved == null) ? open : told).push({ q, i, saved });
  });
  return { open, told };
}

function toldList(job, told, revHash, live) {
  return told.map(({ q, i, saved }) => (q.answer
    ? `<div class="takeoff-q" data-to-told="${esc(q.question_id || q.id || `Q${i + 1}`)}">
        <div class="takeoff-q__prompt">${esc(q.prompt || q.question || q.text || '')}</div>
        <div class="takeoff-q__told" data-to-told-line>${esc(q.answered_line || `Your answer: ${q.answer}`)}</div>
      </div>`
    : answerForm(job, q, i, saved, revHash, live))).join('');
}

function toldFold(job, told, revHash, live, open = false) {
  return fold('told', `What you told us (${told.length})`, told.length ? `<div class="takeoff-qlist">${toldList(job, told, revHash, live)}</div>` : '', open);
}

function answerForm(job, q, idx, curAns, revHash, live) {
  const rawQid = String(q.question_id || q.id || '');
  const validQid = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(rawQid);
  const form = live && validQid
    ? `<div class="takeoff-answer-form">
        <input type="text" class="takeoff-input" data-takeoff-answer-input maxlength="1000" placeholder="Type your answer..." value="${esc(curAns)}" aria-label="Answer to ${esc(q.prompt || q.question || q.text || rawQid)}">
        <button type="button" class="btn btn--primary" data-takeoff-answer-save="${esc(rawQid)}" data-takeoff-job="${esc(job)}" data-takeoff-revhash="${esc(revHash)}">Save answer</button>
      </div>
      <span class="muted takeoff-answer-note" data-takeoff-answer-status role="status" aria-live="polite">${curAns ? 'Saved.' : ''}</span>`
    : '';
  return `<div class="takeoff-q" data-takeoff-question="${esc(validQid ? rawQid : `Q${idx + 1}`)}">
    <div class="takeoff-q__prompt" data-to-question>${esc(q.prompt || q.question || q.text || '')}</div>
    ${q.why_open ? `<div class="takeoff-q__ref" data-to-why-open>${esc(q.why_open)}</div>` : ''}
    ${q.sheet_ref ? `<div class="takeoff-q__ref">Sheet ${esc(q.sheet_ref)}</div>` : ''}
    ${form}
  </div>`;
}

const fold = (name, title, body, open = false) => (body
  ? `<details class="card takeoff-fold" data-to-fold="${name}"${open ? ' open' : ''}><summary>${esc(title)}</summary><div class="takeoff-fold__body">${body}</div></details>`
  : '');

// the tap on "Look at 2 lines ...": open what is folded there and bring it to the top
globalThis.document?.addEventListener?.('click', e => {
  if (e.target.closest?.('[data-takeoff-reload]')) return globalThis.location?.reload();
  const tap = e.target.closest?.('[data-takeoff-jump]');
  const to = tap?.closest('[data-to-first]')?.querySelector(`[data-to-${tap.dataset.takeoffJump}]`);
  if (!to) return;
  to.querySelectorAll('details').forEach(d => { d.open = true; });
  to.scrollIntoView({ behavior: 'smooth', block: 'start' });
  to.focus({ preventScroll: true });
});

/** The first screen: is it finished, the area per surface, what to check, what we need. Returns the markup and the parts
 *  the folds below reuse. */
function jobFirstScreen(T, { job, pub, detail, isCurrentRev, activeRev, questions, savedAnswers, revHash, live, marks, marksUnread }) {
  const trusted = T.screen.hasTrust(detail);
  // a trust word this page does not know reads as "Check this"
  const tierOf = row => (unknownTier(row) ? 'check' : trusted ? T.screen.shownTier(detail, row) : null);
  const all = T.adjust.lines(detail);
  const base = all.filter(l => l.eff.in_base);
  const optional = all.filter(l => !l.eff.in_base);
  const checks = T.screen.checkRows(detail);
  const h = T.screen.headlineOf(isCurrentRev ? (pub.headline || detail.headline || null) : null, detail);
  const incomplete = detail.effective.incomplete.length;
  const fin = finishedWords(T, job, pub, detail, all.length);
  const { open, told } = splitQuestions(questions, savedAnswers);
  const notFinal = !fin.done || detail.draft === true || Boolean(pub.hold) || pub.progress?.quotable === false;
  const head = h ? headlineWords(T, h, detail, notFinal, incomplete) : { tiers: [], foam: new Map() };

  const surfaces = h ? surfaceAreas(detail, detail.effective.measured_sqft) : [];
  const foam = (h?.foam || []).map(f => {
    const many = (f.r_values || []).length > 1 || (f.thickness_in || []).length > 1;
    const { waste = 'With waste', order = [] } = head.foam.get(f.foam_type) || {};
    const rest = [(f.r_values || []).map(r => `R-${fig(r, 2)}`).join(' / '), (f.thickness_in || []).map(t => `${fig(t, 2)} in`).join(' / ')].filter(Boolean);
    const figs = [esc(`${fig(f.board_feet, 0)} board feet`), `${esc(fig(f.board_feet_with_waste, 0))} <span data-to-waste>${esc(waste === 'With waste' ? 'with waste' : waste)}</span>`,
      ...rest.map(esc)].join(' · ');
    // more than one R or thickness for one foam: say which surface has which, as the takeoff system does
    const groups = new Map();
    for (const sf of many ? f.surfaces || [] : []) {
      const what = `${(sf.r_values || []).map(r => `R-${fig(r, 2)}`).join(' / ') || '—'}, ${(sf.thickness_in || []).map(t => `${fig(t, 2)} in`).join(' / ') || '—'}`;
      groups.set(what, [...(groups.get(what) || []), sf.surface]);
    }
    const bySurface = groups.size > 1 ? [...groups].map(([what, names]) => `${names.join(', ')} ${what}`).join(' · ') : '';
    return `<li data-to-foam="${esc(f.foam_type)}"><strong>${esc(FOAM_WORDS[f.foam_type] || f.foam_type)}</strong> <span data-to-foam-figs>${figs}</span>${order.length ? `<div data-to-order><strong>${esc(order[0])}</strong> <span class="muted">${esc(order[1] || '')}</span></div>` : ''}${bySurface ? `<div class="muted" data-to-foam-surfaces>${esc(bySurface)}</div>` : ''}</li>`;
  }).join('');
  const tierLines = doubtful => head.tiers.filter(t => ['check', 'scale'].includes(t.tier) === doubtful)
    .map(t => `<span class="takeoff-tierline" data-to-tier="${esc(t.tier)}">${trustBadge(T, t.tier)} <span data-to-tier-sqft>${esc(t.words)}</span></span>`).join('');
  const [doubtTiers, tiers] = [tierLines(true), tierLines(false)];
  // the answer first (total and area per surface); the material and how sure each part is follow the four answers
  const total = `<div class="takeoff-first__part" data-to-total data-takeoff-effective>
      <div class="takeoff-total"><strong data-to-total-sqft>${h && h.area_sqft > 0 ? `${fig(h.area_sqft, 1)} sq ft` : '—'}</strong>
        <span data-to-total-label>${incomplete ? `Measured so far (${plural(incomplete, 'line')} missing a size)` : 'Measured'}</span></div>
      ${doubtTiers ? `<div class="takeoff-tierlines">${doubtTiers}</div>` : ''}
      ${surfaces.length ? `<ul class="takeoff-surfaces">${surfaces.map(([name, sqft]) => `<li data-to-surface="${esc(name)}"><span>${esc(name)}</span><strong>${fig(sqft, 1)} sq ft</strong></li>`).join('')}</ul>` : ''}
      ${h?.changed_by_you > 0 ? `<p class="takeoff-changes" data-to-changes>Includes your ${plural(h.changed_by_you, 'change')}</p>` : ''}
      ${h?.far_area_lines > 0 ? `<p class="takeoff-warn" data-to-far>${h.far_area_lines === 1 ? 'One typed area is' : `${h.far_area_lines} typed areas are`} far from what was measured. Check before you use these totals.</p>` : ''}
    </div>`;
  const material = `<div class="takeoff-first__part" data-to-material>
      ${foam ? `<ul class="takeoff-foam">${foam}</ul>` : ''}
      ${h?.batt_sqft > 0 ? `<p data-to-batt>Batts: <strong>${fig(h.batt_sqft, 1)} sq ft</strong>${(h.batt_r || []).length ? ` at ${esc(h.batt_r.map(r => `R-${fig(r, 2)}`).join(' / '))}` : ''}</p>` : ''}
      ${h?.blown_sqft > 0 ? `<p data-to-blown>Blown insulation: <strong>${fig(h.blown_sqft, 1)} sq ft</strong> (not in the board feet)</p>` : ''}
      ${h?.second_layer_sqft > 0 ? `<p data-to-second>Plus ${fig(h.second_layer_sqft, 1)} sq ft of second layer over the same surfaces (not added to the measured area)</p>` : ''}
      ${tiers ? `<div class="takeoff-tierlines">${tiers}</div>` : ''}
      ${optional.length ? `<p class="muted" data-to-optional-note>${plural(optional.length, 'optional line')} below, not in this total.</p>` : ''}
    </div>`;

  const doubts = jobDoubts(T, { pub, detail, h, isCurrentRev, all, checks, marks, marksUnread });
  const { scale, notes } = doubts;
  // finished: one sentence that says what to do next; when there is something to look at, it is the tap that goes there
  const jump = !fin.done ? null
    : checks.length ? ['check', `Look at ${plural(checks.length, 'line')}, then use it for your quote`]
      : doubts.any ? ['check', 'Look at what is flagged, then use it for your quote']
        : open.length ? ['need', `Answer ${open.length === 1 ? 'the question' : `the ${open.length} questions`}, then use it for your quote`] : null;
  // only a failed job needs plans from the owner: a held one is looked at by a person
  const failed = !fin.done && (pub.progress?.state === 'failed' || (!pub.progress?.state && job.status === 'failed'));
  const asks = !isCurrentRev ? [] : [
    scale ? '<p data-to-ask="scale">One length you know on the drawing. Type it in the full takeoff and the numbers follow.</p>' : '',
    failed ? '<p data-to-ask="plans">New or replaced plans. Add them in the full takeoff.</p>' : ''
  ].filter(Boolean);
  const wanted = open.length ? `${plural(open.length, 'question')} for you`
    : asks.length ? `We need ${asks.length === 1 ? 'one thing' : `${asks.length} things`} from you` : '';
  const needLine = !isCurrentRev || jump?.[0] === 'need' ? ''
    : wanted ? `<button type="button" class="btn btn--ghost btn--full takeoff-next" data-takeoff-jump="need" data-to-wanted>${esc(wanted)}\u00a0↓</button>`
      : fin.done && !doubts.any ? '<p class="muted" data-to-wanted>Nothing needed from you.</p>' : '';
  const sentence = jump
    ? `<button type="button" class="btn btn--primary btn--full takeoff-next" data-takeoff-jump="${jump[0]}" data-to-next>${esc(jump[1])}\u00a0↓</button>`
    : fin.done ? `<p data-to-next>${trusted ? 'Use it for your quote.' : 'Go through the lines in the full takeoff before you use it.'}</p>`
      : `${fin.text ? `<p data-to-finished-text>${esc(fin.text)}</p>` : ''}${fin.next ? `<p class="muted" data-to-next>${esc(fin.next)}</p>` : ''}`;
  const finished = isCurrentRev
    ? `<div class="takeoff-first__part" data-to-finished="${fin.done ? 'yes' : 'no'}">
        <h2>${esc(fin.head)}</h2>
        ${fin.done ? '' : `<p class="takeoff-warn" data-to-draft>${DRAFT_WORDS}</p>
        <p>${pill(statusWords(T, pub), statusPillKind(job.status))}</p>`}
        ${sentence}
        ${needLine}
      </div>`
    : `<div class="takeoff-first__part" data-to-finished="older"><h2>This is an older version.</h2>
        <p>These are not the latest numbers.</p>
        ${detail.draft === true || pub.hold || pub.progress?.quotable === false || (pub.progress?.state && pub.progress.state !== 'done') ?`<p class="takeoff-warn" data-to-draft>${DRAFT_WORDS}</p>` : ''}</div>`;
  const canAct = isCurrentRev && !viewOnly(pub) && !viewOnly(detail);
  // the same taps, in the same order, as the line's card under "Check these first"
  const whatToDo = (row, eff, area) => {
    const taps = (row.trust.how_much.raise || []).filter(r => (r.changes || []).length);
    const readings = openChoices(row, eff)
      .filter(c => !taps.some(r => r.changes.some(x => x.field === 'area_sqft' && x.value === c.value))).map(c => c.label);
    const names = [...readings, ...taps.map(r => r.label)];
    if (has(area) && !taps.some(r => r.changes.some(c => c.field === 'confirmed'))) names.push('Looks right');
    return names.length
      ? `In the full takeoff, tap ${names.map(n => `“${n}”`).join(' or ')}, or type the right number.`
      : 'In the full takeoff, type the right number.';
  };
  const doubtRows = (row, eff) => lineDoubts(T, row, eff).map(d => `<div class="takeoff-flag__why" data-to-line-doubt>${esc(d)}</div>`).join('');
  const card = ({ row, eff, stake }) => {
    const area = eff?.area_sqft ?? row.quantity;
    // how much the doubt can move, in the takeoff system's words
    const moves = !has(area) || !stake ? '' : `${stake.known ? `Could move about ${fig(stake.sqft, 0)} sq ft` : `All ${fig(stake.sqft, 0)} sq ft`}${stake.bf ? ` (${fig(stake.bf, 0)} board feet)` : ''}${stake.known ? '.' : ' rests on this.'}`;
    return `<li class="takeoff-flag" data-to-check-line="${esc(row.item_id)}">
      <div class="takeoff-flag__head">${trustBadge(T, 'check')} <strong data-to-name>${esc(row.label)}</strong> <span data-to-area>${has(area) ? `${fig(area, 1)} sq ft` : 'no area yet'}</span>${eff && !eff.in_base ? ' <span class="takeoff-opt">Optional, not in the total</span>' : ''}</div>
      <div class="takeoff-flag__why" data-to-why>${esc(T.screen.plainNote(row.trust.how_much.why))}</div>
      ${moves ? `<div class="takeoff-flag__why" data-to-stake>${esc(moves)}</div>` : ''}
      ${doubtRows(row, eff)}
      ${canAct ? `<div class="takeoff-flag__do" data-to-do>${esc(whatToDo(row, eff, area))}</div>` : ''}
    </li>`;
  };
  // lines with something against them that are not already listed above
  const listed = new Set(checks.map(c => String(c.row.item_id)));
  const also = doubts.lines.filter(l => !listed.has(String(l.row.item_id)));
  const noted = ({ row, eff }) => `<li class="takeoff-flag" data-to-doubt-line="${esc(row.item_id)}">
      <div class="takeoff-flag__head"><strong>${esc(eff.label)}</strong>${eff.in_base ? '' : ' <span class="takeoff-opt">Optional, not in the total</span>'}</div>
      ${doubtRows(row, eff)}
    </li>`;
  const two = (rows, render, more) => (rows.length
    ? `<ul class="takeoff-checklist">${rows.slice(0, 2).map(render).join('')}</ul>${rows.length > 2
      ? `<details class="takeoff-more"><summary>${rows.length - 2} ${more}</summary><ul class="takeoff-checklist">${rows.slice(2).map(render).join('')}</ul></details>` : ''}`
    : '');
  const said = ([kind, text, lines], tone, attr) => `<p class="${tone}" data-to-${attr}="${kind}"${lines ? ` data-to-lines="${esc(lines.join(','))}"` : ''}>${esc(text)}</p>`;
  const check = `<div class="takeoff-first__part" data-to-check="${checks.length}" tabindex="-1">
      <h3>Check before you use it${checks.length ? ` (${checks.length})` : ''}</h3>
      ${two(checks, card, 'more to check')}
      ${!trusted ? '<p data-to-unchecked>Not checked yet. Go through the lines in the full takeoff.</p>'
      : doubts.any || !fin.done ? '' : '<p data-to-nothing>Nothing to check.</p>'}
      ${scale ? `<p class="takeoff-warn" data-to-scale>${trustBadge(T, 'scale')} Areas from this drawing may be off.</p>` : ''}
      ${doubts.drawing.length ? `<div class="takeoff-warn" data-to-drawing><strong>About the drawings as a whole</strong>${doubts.drawing.map(c => `<div>${esc(checkWords(T, c))}</div>`).join('')}</div>` : ''}
      ${notes.length ? `<div class="takeoff-warn" data-to-unused><strong>Printed on the plans, not in your numbers</strong>${notes.map(n => `<div>${esc(n.words)}</div>`).join('')}</div>` : ''}
      ${doubts.words.map(w => said(w, 'takeoff-warn', 'doubt')).join('')}
      ${two(also, noted, 'more lines flagged')}
      ${doubts.info.map(w => said(w, 'muted', 'info')).join('')}
      <a class="takeoff-back" data-takeoff-wrong href="${esc(takeoffSystemHref(job.job, !isCurrentRev ? activeRev : null))}">Something wrong? Check it in the takeoff system</a>
    </div>`;

  const ask = ({ q, i, saved }) => answerForm(job.job, q, i, saved ?? '', revHash, live);
  // an older version asks for nothing: no answer box, no length
  const need = !isCurrentRev ? '' : `<div class="takeoff-first__part" data-to-need="${open.length}" tabindex="-1">
      <h3>Questions for you${open.length ? ` (${open.length})` : ''}</h3>
      ${open.length ? `<div class="takeoff-qlist">${open.slice(0, 1).map(ask).join('')}</div>
        ${open.length > 1 ? `<details class="takeoff-more"><summary>${plural(open.length - 1, 'more question')}</summary><div class="takeoff-qlist">${open.slice(1).map(ask).join('')}</div></details>` : ''}`
        : '<p data-to-no-questions>No open questions.</p>'}
      ${asks.length ? `<div class="takeoff-qlist">${asks.join('')}</div>` : (open.length || doubts.any || !fin.done ? '' : '<p data-to-nothing>Nothing is needed from you right now.</p>')}
    </div>`;

  const banner = detail.effective_error ? `<p class="takeoff-warn" role="status">${esc(detail.effective_error)}</p>` : '';
  const html = `<section class="card takeoff-first" data-to-first>${banner}${finished}${total}${check}${need}${material}
      <a class="btn btn--primary btn--full" href="${esc(takeoffSystemHref(job.job, !isCurrentRev ? activeRev : null))}" data-takeoff-full>${icon('open_in_new')}Open the full takeoff</a>
    </section>`;
  return { html, base, optional, tierOf, told };
}

/** One line in the folded lists: the trust word, the name and the figures of its card in the takeoff system. */
function lineRow(T, { row, eff }, tierOf, group, proofCtx) {
  const tier = tierOf(row);
  const changed = changedWords(eff);
  const proofs = (Array.isArray(row.proofs) ? row.proofs : [])
    .map(p => proofImg(proofCtx, p && p.proof_id, p && p.caption, { thumb: true })).filter(Boolean).join('');
  return `<div class="takeoff-item" data-to-line="${esc(row.item_id)}" data-to-group="${group}" data-line-anchor="${esc(row.line_anchor || row.item_id)}">
    <div class="takeoff-item__head">
      <div class="takeoff-item__label">${trustBadge(T, tier)} <span data-to-name>${esc(eff.label)}</span></div>
      ${group === 'optional' ? '<span class="takeoff-opt">Optional, not in the total</span>' : ''}
    </div>
    <div class="takeoff-item__figs" data-to-figs>${esc(lineFigures(T, row, eff).join(' · '))}</div>
    ${lineDoubts(T, row, eff).map(d => `<div class="takeoff-flag__why" data-to-line-doubt>${esc(d)}</div>`).join('')}
    ${changed ? `<div class="takeoff-changes" data-to-changed>Changed by you: ${esc(changed)}</div>` : ''}
    ${proofs ? `<div class="takeoff-item-proofs">${proofs}</div>` : ''}
  </div>`;
}

/* ---------- #/takeoffs/<job>/<tab> (full Phase-1 Job Dashboard) ---------- */
export async function detail({ api, jobId, tab = 'measurements', hash = '', followed = false } = {}) {
  const id = String(jobId || '').trim();
  const activeTab = TAKEOFF_TABS.has(tab) ? tab : 'measurements';
  const requestedRev = parseHashRev(hash);
  const backAction = { label: 'All takeoffs', kind: 'ghost', icon: 'arrow_back', href: '#/takeoffs' };

  if (!JOB_ID_RE.test(id)) {
    return `<div class="takeoffs-page">
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Invalid takeoff link', actions: [backAction] })}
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
            title: 'There are no numbers for this takeoff yet',
            note: 'It is not finished, or it is not one of your takeoffs.'
          })
        })}
      </div>
    </div>`;
  }

  if (!res.ok || !res.data) {
    return `<div class="takeoffs-page">
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Takeoff', actions: [backAction] })}
      <div data-takeoffs-view="detail" data-takeoffs-state="error">
        ${block({ body: couldNotLoad('this takeoff', { from: res }) })}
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
  const sentAnswer = api.isLive ? await serverGet(`jobs/${encodeURIComponent(job.job)}`) : null;
  const sentJob = sentAnswer?.job === job.job ? sentAnswer : null;      // an answer about no job is no answer
  // its plans were sent before: the takeoff system opens the job they belong to, and so does this page
  const twinOf = !followed && !sentJob?.rev ? String(sentJob?.same_plans_as || '') : '';
  if (twinOf && twinOf !== id && JOB_ID_RE.test(twinOf)) {
    const there = await detail({ api, jobId: twinOf, tab, hash: '', followed: true });
    const said = esc(`The plans of "${sentJob.title || id}" were sent before. This is the takeoff they belong to.`);
    return there.replace('<div class="takeoffs-page">', () => `<div class="takeoffs-page"><p class="takeoff-warn" data-takeoff-same-plans>${said}</p>`);
  }
  const activeRev = requestedRev || job.rev || 'rev-0';
  const isCurrentRev = !job.rev || activeRev === job.rev;

  let detailData = (isCurrentRev && job.detail) ? job.detail : null;
  let detailMismatch = false;
  let detRes = null;
  // a job waiting to run again reads as "no numbers" while the server still holds those of its last version
  if (api.isLive && !detailData && activeRev && activeRev !== 'rev-0' && (sentJob?.headline || (job.has_projection !== false && !job.no_projection)) && typeof api.getTakeoffRevDetail === 'function') {
    detRes = await api.getTakeoffRevDetail(job.job, activeRev, isCurrentRev ? job.revision_hash : null);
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

  // the same for one job: an older answer asks for nothing and keeps today's page
  const wantsTool = Boolean(sentJob?.headline || sentJob?.progress || detailData?.effective);
  const tool = wantsTool ? await loadTool() : null;
  // a takeoff with checks that cannot be read in full (no code, no second read, no line detail) shows only that
  const unread = api.isLive && !detailMismatch && ((wantsTool && !tool) || (!sentJob && detailData?.effective)
    || (isCurrentRev && sentJob?.headline && !detailData?.effective && !detailData?.effective_error));
  if (unread) {
    return `<div class="takeoffs-page">
      <div class="takeoff-head">
        <a class="takeoff-back" href="#/takeoffs">${icon('arrow_back')}All takeoffs</a>
        <h1 class="page__title">${esc(job.title || job.job)}</h1>
      </div>
      <div data-takeoffs-view="detail" data-takeoffs-state="not-loaded" data-takeoff-job="${esc(job.job)}">${notLoadedBox('this takeoff', [sentAnswer, detRes])}</div>
    </div>`;
  }
  const stamped = Boolean(tool && detailData && tool.adjust.isStamped(detailData));
  // what the owner marked in the takeoff system; without it a marked line only counts as not verified
  const redLines = (detailData?.items || []).some(it => (it.aspects || []).some(a => a?.band === 'red'));
  // no answer, a late one and an answer without the list are all "not read"; an empty list is read
  const marksAnswer = api.isLive && detailData && (stamped || redLines)
    ? await Promise.race([serverGet(`jobs/${encodeURIComponent(job.job)}/marks`), new Promise(done => setTimeout(done, 5000, null))]) : null;
  const marks = marksAnswer?.effective || {};
  const items = sortItemsCheckFirst(effectiveItems(detailData));
  const adjusted = isAdjusted(detailData);
  const totalSqft = adjusted ? Number(detailData.effective.measured_sqft) || 0 : totalMeasuredSqFt(items);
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
  const { open: openQs, told: toldQs } = splitQuestions(questions, savedAnswers);
  const options = Array.isArray(job.options) ? job.options : [];
  const checks = Array.isArray(job.checks) ? job.checks : [];
  const feedbackItems = Array.isArray(job.feedback_items) ? job.feedback_items : [];
  const proofCtx = { job: job.job, rev: activeRev, revHash: (detailData && detailData.revision_hash) || job.revision_hash || '' };

  const isSuperseded = Boolean(!isCurrentRev || revisionList.some(r => r && r.rev === activeRev && r.superseded === true));
  const supersededBanner = isSuperseded && job.rev && job.rev !== activeRev
    ? `<div class="takeoff-superseded" data-takeoff-superseded="1">
        <span>You are looking at an older version (${esc(activeRev)}). The newest is ${esc(job.rev)}.</span>
        <a class="btn btn--primary" href="#/takeoffs/${encodeURIComponent(job.job)}/measurements">Open the newest</a>
      </div>`
    : '';

  const tabHref = t => `#/takeoffs/${encodeURIComponent(job.job)}/${t}${!isCurrentRev ? `?rev=${encodeURIComponent(activeRev)}` : ''}`;
  const jobTabs = `<nav class="takeoff-tabs" aria-label="Takeoff sections" data-takeoff-tabs="1">
    <a class="takeoff-tab${activeTab === 'measurements' ? ' is-active' : ''}" href="${tabHref('measurements')}">${icon('straighten')}Measurements <span class="takeoff-tab__n">${items.length}</span></a>
    <a class="takeoff-tab${activeTab === 'plans' ? ' is-active' : ''}" href="${tabHref('plans')}">${icon('map')}Plans &amp; proofs</a>
    <a class="takeoff-tab${activeTab === 'questions' ? ' is-active' : ''}" href="${tabHref('questions')}">${icon('help')}Questions &amp; assumptions <span class="takeoff-tab__n">${openQs.length + assumptions.length}</span></a>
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
      value: openQs.length,
      display: String(openQs.length),
      state: openQs.length > 0 ? 'warn' : 'ok',
      icon: 'help',
      label: 'Open questions',
      note: openQs.length > 0 ? 'Waiting on you' : 'No open questions'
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

  const alternates = !adjusted && Array.isArray(detailData?.alternates) ? detailData.alternates : [];
  const alternatesBlock = alternates.length
    ? block({
        title: `Optional, not in the total (${alternates.length})`,
        icon: 'straighten',
        flush: true,
        body: `<div class="takeoff-items" data-takeoff-optional>${alternates.map(r => `<div class="takeoff-item">
          <div class="takeoff-item__head"><div class="takeoff-item__label">${esc(r.label || r.item_id)}</div>
            <div class="takeoff-item__qty">${r.quantity != null ? `${formatNumber(Number(r.quantity))} ${esc(r.unit || '')}` : 'not measured'}</div></div>
          <span class="takeoff-opt">Optional, not in the total</span></div>`).join('')}</div>`
      })
    : '';

  const scopeBlock = scopeRows.length
    ? block({
        title: `Scope rows & locations (${scopeRows.length})`,
        icon: 'checklist',
        flush: true,
        body: `<div class="takeoff-table-wrap"><table class="takeoff-table" data-takeoff-scope-rows="1">
          <thead><tr><th>#</th><th>Location / Scope</th><th>Status</th>${stamped ? '' : '<th>How sure</th>'}<th>Note</th></tr></thead>
          <tbody>${scopeRows.map((r, idx) => {
            const pct = Number.isFinite(Number(r.confidence_pct)) ? Number(r.confidence_pct) : null;
            const stText = String(r.status || 'Checked');
            return `<tr>
              <td>${esc(r.n != null ? r.n : idx + 1)}</td>
              <td><strong>${esc(r.location || r.name || r.label || r.area || '—')}</strong></td>
              <td>${pill(stText, /spec/i.test(stText) ? 'ok' : /assum/i.test(stText) ? 'warn' : 'neutral')}</td>
              ${stamped ? '' : `<td>${pct != null ? pill(bandLabel(r.band, pct), bandPillKind(r.band, pct)) : '<span class="muted">—</span>'}</td>`}
              <td class="muted">${esc(noPercent(r.note || r.reason || ''))}</td>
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
  const questionsBlock = openQs.length
    ? block({
        title: `Questions for you (${openQs.length})`,
        icon: 'help',
        body: `<div class="takeoff-qlist">${openQs.map(({ q, i, saved }) =>
          answerForm(job.job, q, i, saved ?? '', proofCtx.revHash, Boolean(api && api.isLive) && isCurrentRev)).join('')}</div>`
      })
    : '';
  const toldBlock = toldFold(job.job, toldQs, proofCtx.revHash, Boolean(api && api.isLive) && isCurrentRev, activeTab === 'questions');
  const assumptionsBlock = block({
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
                  ${pct != null && !stamped ? pill(bandLabel(a.band, pct), bandPillKind(a.band, pct)) : pill((a && a.status) || 'Assumed', (a && a.status) === 'accepted' ? 'ok' : 'warn')}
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
    });
  const questionsPanel = `
    ${questionsBlock || block({
      title: 'Questions for you (0)',
      icon: 'help',
      body: empty({ icon: 'check_circle', title: 'No open questions', note: 'Nothing is waiting on an answer for this takeoff.' })
    })}
    ${toldBlock}
    ${assumptionsBlock}`;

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
              <td>${isCur ? pill(stamped ? 'Latest' : 'Current', 'ok') : isSup ? pill(stamped ? 'Replaced' : 'Superseded', 'warn') : pill('Saved', 'neutral')}</td>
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
  if (adjusted) exportObj.total_sqft = totalSqft;
  if (stamped) for (const it of exportObj.items) delete it.confidence_pct;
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
          : `${renderWholeConfidence(whole)}${itemsBlock}${alternatesBlock}${scopeBlock}${openingsBlock}${questionsBlock}${toldBlock}${sheetsBlock}${filesBlock}${checksBlock}${feedbackBlock}`;

  const revHash = proofCtx.revHash;
  const progress = tool && sentJob ? tool.screen.progressOf(sentJob, items.length > 0) : null;
  // a job that never got its plans, in the takeoff system's words
  const noPlans = Boolean(sentJob && !sentJob.rev && !sentJob.progress && sentJob.status === 'queued' && sentJob.next_step_plain === DRAFT_PROMPT);
  const progressNote = noPlans
    ? '<div class="takeoff-superseded" data-takeoff-progress="no_plans"><span><strong>Not started: the plans are missing.</strong> Add the plan files and the takeoff starts.</span></div>'
    : progress && !stamped
    ? `<div class="takeoff-superseded" data-takeoff-progress="${esc(progress.state)}"><span><strong>${esc(
      tool.screen.LIVE.has(progress.state) ? (progress.state === 'queued' ? 'Not finished. Waiting to start.' : 'Not finished. We are working on it.')
        : progress.state === 'done' ? 'Draft numbers, not final.' : `${(tool.screen.STOPPED || STOPPED_WORDS)[progress.state] || 'We cannot tell where this one stands. Open the full takeoff'}.`
    )}</strong> ${esc(progress.reason || progress.phase_label || '')} ${esc(progress.what_next || '')}</span></div>`
    : '';

  if (stamped) {
    const first = jobFirstScreen(tool, {
      job, pub: sentJob || job, detail: detailData, isCurrentRev, activeRev, questions, savedAnswers, revHash,
      live: Boolean(api.isLive) && isCurrentRev, marks, marksUnread: Boolean(api.isLive) && !marksAnswer?.effective
    });
    const pubDraft = (sentJob || job).progress;
    const draft = detailData.draft === true || pubDraft?.quotable === false || Boolean(pubDraft?.state && pubDraft.state !== 'done');
    // the lines of the total in the takeoff system's order: by part of the house, each part with its sums
    const linesBody = group => {
      const rows = some => some.map(l => lineRow(tool, l, first.tierOf, group, proofCtx)).join('');
      return group === 'base' && tool.screen.partBlocks ? tool.screen.partBlocks(first.base, rows) : rows(first[group]);
    };
    const pubNow = sentJob || job;
    const moreNotes = `${isCurrentRev ? tool.screen.renderWhyReview(pubNow, detailData) : ''}${tool.screen.renderHeldOut(detailData)}${
      detailData.effective.not_carried?.length ? '<p>Some earlier changes do not apply to this version. See them in the full takeoff.</p>' : ''}`;
    const csv = `/api/biz/v1/takeoff/jobs/${encodeURIComponent(job.job)}/export?format=csv${isCurrentRev ? '' : `&rev=${encodeURIComponent(activeRev)}`}`;
    const downloads = `<p>The same figures as the full takeoff. No prices.</p>
      <div class="takeoff-export-actions">
        <a class="btn btn--primary" href="${esc(csv)}" download data-takeoff-csv>${icon('download')}Download CSV</a>
        <button type="button" class="btn btn--ghost" data-takeoff-export="json">${icon('data_object')}Download JSON (quantities)</button>
      </div>
      <p class="muted">Print the job sheet from the full takeoff.</p>
      <script type="application/json" id="takeoffExportData">${JSON.stringify(exportObj).replace(/</g, '\\u003c')}</script>`;
    return `<div class="takeoffs-page">
      ${isFixture ? demobar('Sample data — a made-up takeoff.') : ''}
      <div class="takeoff-head">
        <a class="takeoff-back" href="#/takeoffs">${icon('arrow_back')}All takeoffs</a>
        <h1 class="page__title">${esc(job.title || job.job)}</h1>
        ${isCurrentRev ? '' : `<p class="muted">${esc(tool?.screen.versionWord?.(activeRev) || activeRev)} (replaced)</p>`}
      </div>
      <div data-takeoffs-view="detail" data-takeoff-job="${esc(job.job)}" data-takeoff-tab="${esc(activeTab)}" data-takeoff-status="${esc(job.status)}">
        ${supersededBanner}
        ${first.html}
        ${fold('lines', `Your lines (${first.base.length})`, first.base.length ? linesBody('base') : '')}
        ${fold('optional', `Optional, not in the total (${first.optional.length})`, first.optional.length ? linesBody('optional') : '')}
        ${fold('notes', 'Notes about this takeoff', moreNotes)}
        ${fold('plans', 'Plans and proofs', plansPanel, activeTab === 'plans')}
        ${toldFold(job.job, first.told, revHash, Boolean(api.isLive) && isCurrentRev, activeTab === 'questions')}
        ${fold('questions', 'Assumptions we made', assumptionsBlock, activeTab === 'questions')}
        ${fold('scope', 'Scope and openings', `${scopeBlock}${openingsBlock}${checksBlock}`)}
        ${fold('revisions', `Versions (${revisionList.length})`, revisionsPanel, activeTab === 'revisions')}
        ${fold('export', 'Download', draft ? '<p data-no-export>These are draft numbers. They cannot be exported or sent to quoting.</p>' : downloads, activeTab === 'export')}
        ${fold('changes', 'Your changes and feedback', feedbackBlock)}
      </div>
    </div>`;
  }

  return `<div class="takeoffs-page">
    ${isFixture ? demobar('Sample data — example takeoff showing status, measurements and proof references.') : ''}
    ${pageHead({
      eyebrow: `Takeoffs · ${activeRev}`,
      title: job.title || job.job,
      sub: job.next_step_plain || '',
      actions: [
        backAction,
        { label: 'Open the full takeoff', kind: 'primary', icon: 'open_in_new', href: takeoffSystemHref(job.job, !isCurrentRev ? activeRev : null) }
      ]
    })}
    <div data-takeoffs-view="detail" data-takeoff-job="${esc(job.job)}" data-takeoff-tab="${esc(activeTab)}" data-takeoff-status="${esc(job.status)}">
      ${supersededBanner}
      ${detailData?.effective_error ? `<p class="takeoff-warn" role="status">${esc(detailData.effective_error)}</p>` : ''}
      ${olderPageDoubts(tool, detailData, marks)}
      <div class="takeoff-detail-meta">
        ${pill(job.status_label, statusPillKind(job.status))}
        ${phasePill(job, detailData)}
        ${job.trust_summary && job.trust_summary.total > 0
          ? pill(`${job.trust_summary.verified}/${job.trust_summary.total} verified`, job.trust_summary.needs_review > 0 ? 'warn' : 'ok')
          : ''}
        ${job.updated ? `<span class="muted">Updated ${esc(formatShortDate(job.updated))}</span>` : ''}
      </div>
      ${progressNote}
      ${kpiStrip}
      ${adjusted ? `<div class="takeoff-detail-meta" data-takeoff-effective>
        ${Object.entries(detailData.effective.totals || {}).map(([foam, t]) => `<span><strong>${foam === 'open_cell' ? 'Open cell' : 'Closed cell'}</strong> ${formatNumber(Number(t.area_sqft))} sq ft · ${formatNumber(Math.round(Number(t.board_feet)))} board feet</span>`).join(' ')}
        <a class="btn btn--ghost" href="${esc(takeoffSystemHref(job.job, !isCurrentRev ? activeRev : null))}" data-takeoff-edit>${icon('tune')}Change these numbers</a>
      </div>` : ''}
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
    eyebrow: 'Takeoffs',
    title: sourceRec ? `Start from: ${sourceRec.title || sourceRec.id}` : 'New takeoff',
    sub: sourceRec
      ? 'Review the prefilled project details, attach plan PDFs or images, and start this job.'
      : 'Name your project, attach plan PDFs or images, and submit them for measurement.',
    actions: [
      { label: 'All takeoffs', kind: 'ghost', icon: 'arrow_back', href: '#/takeoffs' },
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

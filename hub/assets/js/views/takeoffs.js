/* ==========================================================================
   TAKEOFFS — JamDash x Takeoff P1 Hub views (#/takeoffs, #/takeoffs/<job>,
   #/takeoffs/new).

   Follows docs/jambot/jamdash-takeoff-integration-plan.md &
   docs/jambot/jamdash-takeoff-contract.md (P0 rev4):
     - Fixture mode renders public/data/takeoffs*.json with an explicit
       "Sample data" banner (G7).
     - Live mode reads /api/biz/v1/takeoff/... and NEVER falls back to
       fixtures (G7).
     - Truthful status (host 409 / §9.5): while no projection exists, or
       when queued / accepted_not_processing / lane paused, UI shows
       "Received" — NEVER "Measuring" and never fake progress/timers.
     - Unknown lane states render "Checking" (neutral, never green).
     - Internal "foggy" never appears; mapped to "Needs review".
     - Zero prices / dollar figures anywhere (G10/N6).
     - Zero raw login IDs on screen (verified_display only, N1).
     - Zero browser storage, zero emojis, brand tokens only, zero "not connected".
   ========================================================================== */

import { pageHead, tiles, block, empty, pill, filterbar, demobar, note, stepper, esc, icon } from '../ui.js';
import { normalize } from '../adapters.js';

const JOB_ID_RE = /^[a-z0-9][a-z0-9-]{2,63}$/;

export function parseTakeoffHashJob(hashStr = '') {
  const raw = String(hashStr || '').replace(/^#?\/?/, '').split('?')[0].replace(/\/$/, '');
  const parts = raw.split('/');
  if (parts.length === 2 && parts[0] === 'takeoffs' && parts[1] && parts[1] !== 'new') {
    return parts[1];
  }
  return null;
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
  return 'neutral'; // queued ("Received") & unknown ("Checking") stay neutral, never green
}

function bandPillKind(band) {
  if (band === 'green') return 'ok';
  if (band === 'amber') return 'warn';
  if (band === 'red') return 'bad';
  return 'neutral';
}

function bandLabel(band, pct) {
  const b = band === 'green' ? 'High' : band === 'amber' ? 'Medium' : band === 'red' ? 'Low' : 'Checking';
  return Number.isFinite(pct) ? `${b} (${Math.round(pct)}%)` : b;
}

function formatShortDate(iso) {
  if (!iso || typeof iso !== 'string') return '—';
  const m = iso.match(/^(\d{4}-\d{2}-\d{2})/);
  return m ? m[1] : iso.slice(0, 16);
}

function renderStages(job) {
  const hasProjection = job.has_projection !== false;
  const noActiveMeasure = !hasProjection || job.status === 'queued' || job.no_projection === true;
  if (noActiveMeasure) {
    // Truthful progress: only "Received" is active; never mark "Measuring" while no projection exists.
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

// Source files by name / kind / size only (adapter already dropped paths and hashes).
function renderPreviousFiles(files) {
  const list = Array.isArray(files) ? files : [];
  if (!list.length) return '';
  return `<ul class="takeoff-prevfiles" data-takeoff-prevfiles>${list.map(f => {
    const meta = [f.kind, formatFileSize(f.bytes)].filter(Boolean).join(' · ');
    return `<li class="takeoff-prevfile">${icon('description')}<span class="takeoff-prevfile__name">${esc(f.name)}</span>${meta ? `<span class="takeoff-prevfile__meta">${esc(meta)}</span>` : ''}</li>`;
  }).join('')}</ul>`;
}

// Process starts a new-system job through the existing POST takeoff/jobs/<job>/start; click handled in app.js.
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

function renderJobRow(j) {
  if (j.status === 'previous') return renderPreviousRow(j);
  const bucket = filterBucketFor(j.status);
  const trust = j.trust_summary && j.trust_summary.total > 0
    ? `${j.trust_summary.verified}/${j.trust_summary.total} verified`
    : (j.trust_summary && j.trust_summary.needs_review > 0
      ? `${j.trust_summary.needs_review} to review`
      : null);
  const metaParts = [
    j.rev ? j.rev : null,
    j.updated ? `Updated ${formatShortDate(j.updated)}` : (j.created ? `Created ${formatShortDate(j.created)}` : null),
    trust,
    j.test_data ? 'Sample' : null
  ].filter(Boolean);

  return `<a class="takeoff-row${j.status === 'done' ? ' takeoff-row--done' : ''}" href="#/takeoffs/${encodeURIComponent(j.job)}" data-takeoff-row="${esc(j.job)}" data-takeoff-bucket="${esc(bucket)}" data-takeoff-status="${esc(j.status)}">
    <div class="takeoff-row__icon">${icon(j.status === 'done' ? 'check_circle' : j.status === 'failed' ? 'error' : j.status === 'needs_review' ? 'fact_check' : 'architecture')}</div>
    <div class="takeoff-row__main">
      <div class="takeoff-row__top">
        <span class="takeoff-row__title">${esc(j.title || j.job)}</span>
        ${pill(j.status_label, statusPillKind(j.status))}
      </div>
      ${j.next_step_plain ? `<div class="takeoff-row__next">${esc(j.next_step_plain)}</div>` : ''}
      ${metaParts.length ? `<div class="takeoff-row__meta">${esc(metaParts.join(' · '))}</div>` : ''}
    </div>
    <span class="material-symbols-outlined takeoff-row__go" aria-hidden="true">chevron_right</span>
  </a>`;
}

/* ---------- #/takeoffs (list, or #/takeoffs/<job> detail dispatch) ---------- */
export async function list({ api, hash } = {}) {
  const currentHash = hash != null ? hash : (typeof location !== 'undefined' ? location.hash : '');
  const jobId = parseTakeoffHashJob(currentHash);
  if (jobId) {
    return detail({ api, jobId });
  }

  const live = Boolean(api && api.isLive);
  const head = pageHead({
    eyebrow: 'Takeoffs',
    title: 'My takeoffs',
    sub: 'Plan measurements, review items, and job progress for your business.',
    actions: [{ label: 'New takeoff', kind: 'primary', icon: 'upload_file', href: '#/takeoffs/new' }]
  });

  const res = await api.get('takeoff.list');
  const isNotFound = !res.ok && (res.status === 404 || res.kind === 'not_connected');

  if (isNotFound) {
    return `
      ${head}
      <div data-takeoffs-view="list" data-takeoffs-state="empty">
        ${block({
          body: `<div class="takeoff-empty-wrap">
            ${empty({
              icon: 'architecture',
              title: 'No takeoffs yet',
              note: 'Upload a plan set to start your first takeoff. Each completed job will appear here with its status and verification summary.'
            })}
            <div class="takeoff-empty-actions">
              <a class="btn btn--primary" href="#/takeoffs/new">${icon('upload_file')}New takeoff</a>
            </div>
          </div>`
        })}
      </div>`;
  }

  if (!res.ok || !res.data) {
    return `
      ${head}
      <div data-takeoffs-view="list" data-takeoffs-state="error">
        ${block({
          body: empty({
            icon: 'cloud_off',
            title: "Can't show your takeoffs right now",
            note: res && res.error
              ? `Reason: ${res.error}. Nothing is lost — try again in a minute.`
              : 'Nothing is lost — try again in a minute.'
          })
        })}
      </div>`;
  }

  const d = res.data && res.data.counts ? res.data : normalize('takeoff.list', res.data);
  const isFixture = !live || Boolean(d.is_sample_fixture);
  const allowTest = isFixture || showTestJobsEnabled();
  const visibleJobs = (d.jobs || []).filter(j => allowTest || !j.test_data);

  const attentionCount = visibleJobs.filter(j => j.status === 'needs_review' || j.status === 'failed').length;
  const activeCount = visibleJobs.filter(j => j.status === 'processing' || j.status === 'queued' || j.status === 'unknown' || j.status === 'previous').length;
  const doneCount = visibleJobs.filter(j => j.status === 'done').length;

  const sampleBanner = isFixture
    ? demobar('Sample data — preview of how your takeoffs appear once plans are submitted.')
    : '';
  const pausedNote = d.lane_paused
    ? note("Takeoff processing is currently paused. New uploads stay marked Received and will start as soon as processing resumes.", 'warn')
    : '';

  if (!visibleJobs.length) {
    return `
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
      </div>`;
  }

  return `
    ${sampleBanner}
    ${head}
    ${pausedNote}
    <div data-takeoffs-view="list" data-takeoffs-state="${isFixture ? 'fixture' : 'live'}">
      ${tiles([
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
      ])}
      ${filterbar([
        { label: 'All', val: 'all', count: visibleJobs.length },
        { label: 'Needs review', val: 'attention', count: attentionCount },
        { label: 'In progress', val: 'active', count: activeCount },
        { label: 'Done', val: 'done', count: doneCount }
      ], 0, { group: 'takeoffs' })}
      ${block({
        title: isFixture ? 'Takeoffs (Sample data)' : 'Your takeoffs',
        icon: 'architecture',
        flush: true,
        body: `<div class="takeoff-list" id="takeoffsList">${visibleJobs.map(renderJobRow).join('')}</div>`
      })}
    </div>`;
}

/* ---------- #/takeoffs/<job> (open one) ---------- */
function sortItemsCheckFirst(items) {
  const rank = it => {
    const aspects = Array.isArray(it.aspects) ? it.aspects : [];
    if (aspects.some(a => a.band === 'red' || a.mark_status === 'flagged' || a.mark_status === 'not_true')) return 0;
    if (aspects.some(a => a.band === 'amber')) return 1;
    return 2;
  };
  return [...items].sort((a, b) => rank(a) - rank(b));
}

function proofImg(ctx, proofId, caption) {
  if (!ctx || !ctx.job || !ctx.rev || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(String(proofId || ''))) return '';
  const src = `/api/biz/v1/takeoff/jobs/${encodeURIComponent(ctx.job)}/rev/${encodeURIComponent(ctx.rev)}/proof/${encodeURIComponent(proofId)}`;
  return `<a class="takeoff-proof" href="${esc(src)}" target="_blank" rel="noopener"><img class="takeoff-proof__img" data-takeoff-proof loading="lazy" alt="${esc(caption || 'Plan crop showing how this was measured')}" src="${esc(src)}" style="max-width:100%;height:auto;border-radius:6px"></a>`;
}

function renderItemRow(it, ctx) {
  const aspects = Array.isArray(it.aspects) ? it.aspects : [];
  const qtyText = (it.quantity !== null && it.quantity !== undefined && it.quantity !== '')
    ? `${it.quantity}${it.unit ? ' ' + it.unit : ''}`
    : '—';

  const aspectHtml = aspects.map(a => {
    const evList = Array.isArray(a.evidence) ? a.evidence : [];
    const verifiedText = a.mark_status === 'verified'
      ? (a.verified_display || 'Verified')
      : (a.mark_status === 'flagged' ? 'Needs review' : (a.mark_status || 'Unreviewed'));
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
        ${pill(bandLabel(a.band, a.confidence_pct), bandPillKind(a.band))}
        ${pill(verifiedText, a.mark_status === 'verified' ? 'ok' : 'warn')}
        ${a.aspect_kind ? `<span class="takeoff-aspect__kind">${esc(a.aspect_kind.replace(/_/g, ' '))}</span>` : ''}
      </div>
      ${evHtml}
    </div>`;
  }).join('');

  return `<div class="takeoff-item" data-line-anchor="${esc(it.line_anchor || it.item_id || '')}">
    <div class="takeoff-item__head">
      <div class="takeoff-item__label">${esc(it.label || it.item_id || 'Line item')}</div>
      <div class="takeoff-item__qty">${esc(qtyText)}</div>
    </div>
    ${(Array.isArray(it.proofs) ? it.proofs : []).map(p => proofImg(ctx, p && p.proof_id, p && p.caption)).join('')}
    ${aspectHtml}
  </div>`;
}

export async function detail({ api, jobId } = {}) {
  const id = String(jobId || '').trim();
  const backAction = { label: 'All takeoffs', kind: 'ghost', icon: 'arrow_back', href: '#/takeoffs' };

  if (!JOB_ID_RE.test(id)) {
    return `
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Invalid takeoff link', actions: [backAction] })}
      ${block({ body: empty({ icon: 'error_outline', title: 'Invalid takeoff ID', note: 'Choose a takeoff from your list to view its details.' }) })}`;
  }

  const res = typeof api.getTakeoffJob === 'function'
    ? await api.getTakeoffJob(id)
    : { ok: false, status: 404, kind: 'not_connected', error: 'takeoff detail helper unavailable' };

  if (!res.ok && res.status === 409) {
    return `
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Takeoff updated', actions: [backAction] })}
      <div data-takeoffs-view="detail" data-takeoffs-state="stale">
        ${block({
          body: `<div class="takeoff-empty-wrap">
            ${empty({
              icon: 'sync',
              title: 'This takeoff was just updated',
              note: res.error || 'Refresh to load the latest matching revision so numbers stay consistent.'
            })}
            <div class="takeoff-empty-actions">
              <button type="button" class="btn btn--primary" data-takeoff-refresh>${icon('refresh')}Refresh takeoff</button>
            </div>
          </div>`
        })}
      </div>`;
  }

  if (!res.ok && (res.status === 404 || res.kind === 'not_connected')) {
    // Check if the job exists in takeoff.list with no detail projection yet -> truthful "Received" state!
    const listRes = await api.get('takeoff.list').catch(() => null);
    const listed = listRes && listRes.ok && listRes.data && Array.isArray(listRes.data.jobs)
      ? listRes.data.jobs.find(j => j.job === id)
      : null;

    if (listed && listed.status === 'previous') {
      return `
        ${pageHead({ eyebrow: 'Takeoffs', title: listed.title || id, sub: listed.next_step_plain, actions: [backAction] })}
        <div data-takeoffs-view="detail" data-takeoffs-state="previous" data-takeoff-job="${esc(id)}" data-takeoff-status="previous">
          ${block({
            title: 'Earlier takeoff',
            icon: 'history',
            body: `<div class="takeoff-detail-meta">${pill(listed.status_label, 'neutral')}</div>
              ${renderPreviousFiles(listed.files)}
              ${renderProcessControl(listed)}`
          })}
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
      return `
        ${pageHead({
          eyebrow: 'Takeoffs',
          title: receivedJob.title || id,
          sub: receivedJob.next_step_plain,
          actions: [backAction]
        })}
        <div data-takeoffs-view="detail" data-takeoffs-state="received">
          ${block({
            title: 'Status',
            icon: 'schedule',
            body: `<div class="takeoff-received-head">${pill('Received', 'neutral')} <span class="muted">Job ${esc(id)}</span></div>
              ${renderStages(receivedJob)}`
          })}
        </div>`;
    }

    return `
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Takeoff not found', actions: [backAction] })}
      <div data-takeoffs-view="detail" data-takeoffs-state="empty">
        ${block({
          body: empty({
            icon: 'architecture',
            title: 'No takeoff projection available yet',
            note: 'This takeoff has not been published yet or does not belong to this business.'
          })
        })}
      </div>`;
  }

  if (!res.ok || !res.data) {
    return `
      ${pageHead({ eyebrow: 'Takeoffs', title: 'Takeoff', actions: [backAction] })}
      <div data-takeoffs-view="detail" data-takeoffs-state="error">
        ${block({
          body: empty({
            icon: 'cloud_off',
            title: "Can't load this takeoff right now",
            note: res && res.error
              ? `Reason: ${res.error}. Nothing is lost — try again in a minute.`
              : 'Nothing is lost — try again in a minute.'
          })
        })}
      </div>`;
  }

  const job = res.data;
  if (job.status === 'previous') {
    return `
      ${pageHead({ eyebrow: 'Takeoffs', title: job.title || job.job, sub: job.next_step_plain || '', actions: [backAction] })}
      <div data-takeoffs-view="detail" data-takeoffs-state="previous" data-takeoff-job="${esc(job.job)}" data-takeoff-status="previous">
        ${block({
          title: 'Earlier takeoff',
          icon: 'history',
          body: `<div class="takeoff-detail-meta">
              ${pill(job.status_label, 'neutral')}
              ${job.updated ? `<span class="muted">Updated ${esc(formatShortDate(job.updated))}</span>` : ''}
            </div>
            ${renderPreviousFiles(job.files)}
            ${renderProcessControl(job)}`
        })}
      </div>`;
  }
  const isFixture = !api.isLive || Boolean(job.is_sample_fixture);
  // Mike 2026-12-14: no standalone takeoff canvas page; the whole job is shown in this detail view.
  const actions = [backAction];

  // Optionally fetch separate detail tier in live mode when not embedded
  let detailData = job.detail || null;
  let detailMismatch = false;
  if (api.isLive && !detailData && job.rev && job.has_projection !== false && !job.no_projection && typeof api.getTakeoffRevDetail === 'function') {
    const detRes = await api.getTakeoffRevDetail(job.job, job.rev, job.revision_hash);
    if (detRes && detRes.ok && detRes.data) {
      detailData = detRes.data;
    } else if (detRes && detRes.status === 409) {
      detailMismatch = true;
    }
  }

  const items = detailData && Array.isArray(detailData.items) ? sortItemsCheckFirst(detailData.items) : [];
  const questions = Array.isArray(job.questions) ? job.questions : [];
  const assumptions = Array.isArray(job.assumptions) ? job.assumptions : [];
  const options = Array.isArray(job.options) ? job.options : [];
  const checks = Array.isArray(job.checks) ? job.checks : [];
  const feedbackItems = Array.isArray(job.feedback_items) ? job.feedback_items : [];
  const revisions = Array.isArray(job.revisions) ? job.revisions : [];

  const revStrip = revisions.length
    ? `<div class="takeoff-revs"><span class="takeoff-revs__label">Revisions:</span> ${revisions.map(r =>
        pill(r.rev || 'rev', r.rev === job.rev ? 'info' : 'neutral')).join(' ')}</div>`
    : '';

  let savedAnswers = {};
  if (api.isLive && typeof api.getTakeoffJobState === 'function') {
    const st = await api.getTakeoffJobState(job.job);
    if (st && st.ok && st.data && Array.isArray(st.data.answers)) {
      for (const a of st.data.answers) if (a && a.target_id) savedAnswers[a.target_id] = a.value;
    }
  }
  const questionsBlock = questions.length
    ? block({
        title: `Open questions (${questions.length})`,
        icon: 'help',
        body: `<div class="takeoff-qlist">${questions.map(q => `<div class="takeoff-q">
          <div class="takeoff-q__prompt">${esc(q.prompt || q.question || q.text || '')}</div>
          ${q.sheet_ref ? `<div class="takeoff-q__ref">Sheet ${esc(q.sheet_ref)}</div>` : ''}
          ${api.isLive && /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(String(q.question_id || q.id || '')) ? `<div class="takeoff-answer" data-takeoff-question="${esc(q.question_id || q.id)}">
            <input type="text" class="input" maxlength="1000" data-takeoff-answer-input aria-label="Your answer" placeholder="Your answer" value="${esc(savedAnswers[q.question_id || q.id] || '')}">
            <button type="button" class="btn btn--primary" data-takeoff-answer-save="${esc(q.question_id || q.id)}" data-takeoff-job="${esc(job.job)}" data-takeoff-revhash="${esc(job.revision_hash || '')}">Save answer</button>
            <span class="muted" data-takeoff-answer-status role="status" aria-live="polite">${savedAnswers[q.question_id || q.id] ? 'Saved.' : ''}</span>
          </div>` : ''}
        </div>`).join('')}</div>`
      })
    : '';

  const assumptionsBlock = (assumptions.length || options.length)
    ? block({
        title: 'Assumptions & scope options',
        icon: 'tune',
        body: `<div class="takeoff-qlist">
          ${assumptions.map(a => `<div class="takeoff-q">
            <div class="takeoff-q__prompt">${esc(a.statement || '')}</div>
            <div class="takeoff-q__ref">${pill(a.status || 'pending', a.status === 'accepted' ? 'ok' : 'warn')}</div>
          </div>`).join('')}
          ${options.map(o => `<div class="takeoff-q">
            <div class="takeoff-q__prompt">${esc(o.label || o.id || '')}</div>
            <div class="takeoff-q__ref">${o.selected ? pill(o.selected, 'ok') : pill('Needs choice', 'warn')}</div>
          </div>`).join('')}
        </div>`
      })
    : '';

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
          body: `<div class="takeoff-items">${items.map(it => renderItemRow(it, { job: job.job, rev: job.rev })).join('')}</div>`
        })
      : (job.no_projection || job.status === 'queued')
        ? ''
        : block({
            title: 'Measured items',
            icon: 'straighten',
            body: empty({ icon: 'straighten', title: 'No measured line items published yet', note: 'Items will appear here once measurement finishes.' })
          });

  const reg = job.sheet_register;
  const sheetsBlock = reg
    ? block({
        title: 'Sheets read',
        icon: 'description',
        body: `<div class="takeoff-detail-meta" data-takeoff-sheets>
            ${pill(reg.status === 'COMPLETE' ? 'Full set' : 'Partial set', reg.status === 'COMPLETE' ? 'ok' : 'warn')}
            <span class="muted">${esc(String(reg.received ?? '?'))} received${reg.declared != null ? ` of ${esc(String(reg.declared))} listed` : ''}</span>
          </div>
          ${reg.missing.length ? `<div class="takeoff-q__ref">Missing: ${esc(reg.missing.join(', '))}</div>` : ''}`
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
          ${pill(c.state === 'pass' ? 'Passed' : c.state === 'fail' ? 'Attention' : 'Checking', c.state === 'pass' ? 'ok' : c.state === 'fail' ? 'bad' : 'neutral')}
          <span>${esc(c.label || c.id || '')}</span>
        </div>`).join('')}</div>`
      })
    : '';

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

  return `
    ${isFixture ? demobar('Sample data — example takeoff showing status, review items, and proof references.') : ''}
    ${pageHead({
      eyebrow: `Takeoffs · ${job.rev || 'rev-0'}`,
      title: job.title || job.job,
      sub: job.next_step_plain || '',
      actions
    })}
    <div data-takeoffs-view="detail" data-takeoff-job="${esc(job.job)}" data-takeoff-status="${esc(job.status)}">
      ${block({
        title: 'Progress',
        icon: 'timeline',
        body: `<div class="takeoff-detail-meta">
            ${pill(job.status_label, statusPillKind(job.status))}
            ${job.trust_summary && job.trust_summary.total > 0
              ? pill(`${job.trust_summary.verified}/${job.trust_summary.total} verified`, job.trust_summary.needs_review > 0 ? 'warn' : 'ok')
              : ''}
            ${job.updated ? `<span class="muted">Updated ${esc(formatShortDate(job.updated))}</span>` : ''}
          </div>
          ${revStrip}
          ${renderStages(job)}`
      })}
      ${questionsBlock}
      ${assumptionsBlock}
      ${itemsBlock}
      ${sheetsBlock}
      ${filesBlock}
      ${checksBlock}
      ${feedbackBlock}
    </div>`;
}

/* ---------- #/takeoffs/new (start a new takeoff) ---------- */
export async function newTakeoff({ api } = {}) {
  const live = Boolean(api && api.isLive);
  const head = pageHead({
    eyebrow: 'Takeoffs',
    title: 'New takeoff',
    sub: 'Name your project, attach plan PDFs or images, and submit them for measurement.',
    actions: [{ label: 'All takeoffs', kind: 'ghost', icon: 'arrow_back', href: '#/takeoffs' }]
  });

  return `
    ${!live ? demobar('Sample data — file uploads submit only on your live business hub.') : ''}
    ${head}
    <div data-takeoffs-view="new">
      ${block({
        title: 'Project details & plans',
        icon: 'upload_file',
        body: `<form class="takeoff-form" data-takeoff-new-form novalidate>
          <div class="takeoff-field">
            <label class="takeoff-label" for="takeoffTitle">Job name</label>
            <input id="takeoffTitle" name="title" type="text" class="takeoff-input" maxlength="120" required
              placeholder="e.g. Maple Road Pole Barn" autocomplete="off">
          </div>
          <div class="takeoff-field">
            <label class="takeoff-label" for="takeoffNotes">Scope notes (optional)</label>
            <textarea id="takeoffNotes" name="owner_words" rows="3" class="takeoff-textarea" maxlength="2000"
              placeholder="e.g. Measure exterior walls and main roof deck; exclude covered porch."></textarea>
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
    </div>`;
}

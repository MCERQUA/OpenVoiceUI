/* app.js — Standalone Takeoff System (/takeoff/) controller.
 * Live API only (/api/biz/v1/takeoff/...), zero browser storage, zero dollar figures,
 * zero blue chrome overrides (inherits JamDash tokens.css), Jambot corner character.
 */

import {
  ApiError,
  listJobs,
  getJob,
  getRevisionDetail,
  getJobState,
  saveJobState,
  getViewState,
  saveViewState,
  getMarks,
  postMark,
  getProposal,
  postFeedback,
  prepareQuoteHandoff,
  commitQuoteHandoff,
  createDraftJob,
  uploadFileChunked,
  startJob,
  proofUrl,
} from './api.js';
import { renderPlansView, esc, fmtNum } from './plans.js';
import { installVerbListener, ACTION_REGISTRY } from './verbs.js';

const NAV_GROUPS = [
  {
    label: 'Workspace',
    items: [
      { id: 'jobs', label: 'All Takeoffs', short: 'Jobs' },
      { id: 'overview', label: 'Summary', short: 'Summary', needsJob: true },
    ],
  },
  {
    label: 'Takeoff',
    items: [
      { id: 'plans', label: 'Plans & Measure', short: 'Plans', needsJob: true },
      { id: 'items', label: 'Areas & Assemblies', short: 'Areas', needsJob: true },
      { id: 'openings', label: 'Openings', short: 'Openings', needsJob: true },
    ],
  },
  {
    label: 'Verify',
    items: [
      { id: 'checklist', label: 'Check List & Proofs', short: 'Check', needsJob: true },
      { id: 'questions', label: 'Questions & Notes', short: 'Questions', needsJob: true },
      { id: 'revisions', label: 'Revisions & Diff', short: 'Revisions', needsJob: true },
    ],
  },
  {
    label: 'Deliver',
    items: [
      { id: 'handoff', label: 'Export & Quote', short: 'Export', needsJob: true },
      { id: 'new', label: 'New Takeoff', short: 'New' },
    ],
  },
];

const STATUS_CLASS = {
  done: 'ok',
  needs_review: 'warn',
  failed: 'bad',
  processing: 'info',
  queued: 'neutral',
  previous: 'neutral',
  unknown: 'neutral',
};

const COMP_LABELS = {
  S: 'Source legibility',
  K: 'Scale certainty',
  A: 'Method agreement',
  R: 'Scope rules',
  O: 'Owner figure',
  H: 'History',
};

const BOOT = globalThis.JAMBOT_TAKEOFF || {};

const state = {
  tenant: BOOT.tenant || '',
  probation: Boolean(BOOT.probation),
  isAdmin: Boolean(BOOT.is_admin),
  readOnly: BOOT.readonly !== undefined ? Boolean(BOOT.readonly) : Boolean(BOOT.probation && !BOOT.is_admin),
  index: null,
  jobs: [],
  filterStatus: 'all',
  job: null,
  rev: null,
  pub: null,
  detail: null,
  jobState: null,
  marks: null,
  proposal: null,
  view: 'overview',
  theme: 'light',
  tvMode: false,
  navCollapsed: false,
  selectedItemId: null,
  staleBanner: null,
  offline: !navigator.onLine,
  fatalError: null,
  quotePrep: null,
  quoteCommitted: null,
  diffRevA: null,
  diffRevB: null,
  diffDetailA: null,
  diffDetailB: null,
  tvCheckIdx: 0,
  planUi: { mode: '2d', tool: 'pan', sheetId: null, vb: null, vbSheet: null, draftPts: [], calPts: [], notice: '', lastResult: null, showFullLabels: false, activeRegionIdx: null },
  lastAction: null,
};

function isReadOnly() {
  return Boolean(state.readOnly);
}

function bandClass(band) {
  if (band === 'green') return 'ok';
  if (band === 'amber') return 'warn';
  if (band === 'red') return 'bad';
  return 'neutral';
}

function bandText(band, pct) {
  const b = band === 'green' ? 'High' : band === 'amber' ? 'Medium' : band === 'red' ? 'Low' : 'Checking';
  return Number.isFinite(pct) ? `${b} (${Math.round(pct)}%)` : b;
}

function phaseText(pub, detail) {
  const has3d = Boolean((detail && detail.has_model) || (pub && pub.has_model));
  if (has3d) return { label: 'Phase 2 · 3D Visual', cls: 'info' };
  const hasItems = Boolean(detail && Array.isArray(detail.items) && detail.items.length);
  if (hasItems) return { label: 'Phase 1 · Accurate Takeoff', cls: 'ok' };
  return { label: 'Phase 1 · Received', cls: 'neutral' };
}

function computeTotals(pub, detail) {
  const items = (detail && Array.isArray(detail.items)) ? detail.items : [];
  let totalSqft = 0;
  const byKind = {};
  for (const it of items) {
    const q = Number(it.quantity);
    if (Number.isFinite(q) && q > 0 && String(it.unit || '').toLowerCase().includes('sq')) {
      totalSqft += q;
      const k = (it.what && it.what.surface_kind) || it.list || 'other';
      byKind[k] = (byKind[k] || 0) + q;
    }
  }
  if (!totalSqft && pub && pub.measured && Number.isFinite(Number(pub.measured.total_sqft))) {
    totalSqft = Number(pub.measured.total_sqft);
  }
  return { totalSqft: Math.round(totalSqft * 10) / 10, byKind, itemCount: items.length };
}

function orderedCheckAspects() {
  const items = (state.detail && Array.isArray(state.detail.items)) ? state.detail.items : [];
  const eff = (state.marks && state.marks.effective) || {};
  const rank = { red: 0, amber: 1, green: 2 };
  const rows = [];
  for (const it of items) {
    for (const asp of it.aspects || []) {
      const key = `${it.item_id}:${asp.node_id}:${asp.aspect_group}`;
      const mk = eff[key] || null;
      const verdict = (mk && mk.user_verdict) || asp.mark_status || null;
      rows.push({ item: it, aspect: asp, mark: mk, verdict, sortRank: verdict === 'verified' ? 3 : (rank[asp.band] ?? 2) });
    }
  }
  rows.sort((a, b) => a.sortRank - b.sortRank || (a.aspect.confidence_pct ?? 100) - (b.aspect.confidence_pct ?? 100));
  return rows;
}

function needsReviewCount() {
  return orderedCheckAspects().filter((r) => r.verdict !== 'verified' && (r.aspect.band === 'red' || r.aspect.band === 'amber')).length;
}

function openQuestionsCount() {
  const qs = (state.pub && Array.isArray(state.pub.questions)) ? state.pub.questions : [];
  const ansIds = new Set(((state.jobState && state.jobState.answers) || []).map((a) => a.target_id));
  return qs.filter((q) => !q.answer && !ansIds.has(q.question_id || q.id)).length;
}

function applyTheme(theme) {
  state.theme = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', state.theme);
  const btn = document.getElementById('tkThemeToggle');
  if (btn) {
    btn.textContent = state.theme === 'dark' ? 'Light' : 'Dark';
    btn.setAttribute('aria-pressed', state.theme === 'dark' ? 'true' : 'false');
  }
}

function applyTvMode(on) {
  state.tvMode = Boolean(on);
  const root = document.getElementById('tkApp');
  if (root) root.setAttribute('data-tv', state.tvMode ? '1' : '0');
  const btn = document.getElementById('tkTvToggle');
  if (btn) btn.setAttribute('aria-pressed', state.tvMode ? 'true' : 'false');
  const bar = document.getElementById('tkTvBar');
  if (bar) bar.hidden = !state.tvMode;
  if (state.tvMode && state.job) state.view = 'checklist';
}

async function persistViewState(extra = {}) {
  try {
    await saveViewState(Object.assign({
      job: state.job || null,
      rev: state.rev || null,
      revision_hash: (state.detail && state.detail.revision_hash) || (state.pub && state.pub.revision_hash) || null,
      view: state.view,
      item_id: state.selectedItemId || null,
      tv_mode: state.tvMode,
      ui: { theme: state.theme, navCollapsed: state.navCollapsed },
    }, extra));
  } catch (_) {
    // non-fatal heartbeat
  }
}

function updateUrl() {
  const params = new URLSearchParams(window.location.search);
  if (state.job) params.set('job', state.job); else params.delete('job');
  if (state.rev) params.set('rev', state.rev); else params.delete('rev');
  if (state.view) params.set('view', state.view);
  const next = `${window.location.pathname}?${params.toString()}`;
  window.history.replaceState(null, '', next);
}

function handleError(err) {
  if (err instanceof ApiError) {
    if (err.status === 409 && err.code === 'revision_hash_mismatch') {
      state.staleBanner = err.message || 'This takeoff was updated — refresh to load the latest revision.';
      renderAll();
      return;
    }
    if (err.status === 401 || err.status === 403 || err.status === 500) {
      state.fatalError = { status: err.status, message: err.message };
      renderAll();
      return;
    }
  }
  state.staleBanner = (err && err.message) || 'Something went wrong — please try again.';
  renderAll();
}

async function loadIndex() {
  const idx = await listJobs();
  state.index = idx;
  state.jobs = Array.isArray(idx.jobs) ? idx.jobs : [];
  if (idx.tenant) state.tenant = idx.tenant;
}

async function selectJob(jobId, rev = null, nextView = null) {
  state.fatalError = null;
  state.staleBanner = null;
  state.quotePrep = null;
  state.quoteCommitted = null;
  state.diffDetailA = null;
  state.diffDetailB = null;
  state.job = jobId;
  state.pub = null;
  state.detail = null;
  state.jobState = null;
  state.marks = null;
  state.proposal = null;
  state.planUi = { mode: '2d', tool: 'pan', sheetId: null, vb: null, vbSheet: null, draftPts: [], calPts: [], notice: '', lastResult: null, showFullLabels: false, activeRegionIdx: null };

  if (nextView) state.view = nextView;
  renderAll();

  try {
    const [pub, st, mk] = await Promise.all([
      getJob(jobId),
      getJobState(jobId).catch(() => null),
      getMarks(jobId).catch(() => null),
    ]);
    state.pub = pub;
    state.jobState = st;
    state.marks = mk;
    const targetRev = rev || pub.rev || null;
    state.rev = targetRev;
    if (targetRev) {
      try {
        state.detail = await getRevisionDetail(jobId, targetRev);
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          state.staleBanner = e.message;
        } else if (!(e instanceof ApiError && e.status === 404)) {
          throw e;
        }
      }
    }
    try {
      const p = await getProposal(jobId);
      state.proposal = p && p.proposal ? p.proposal : null;
    } catch (_) {
      state.proposal = null;
    }
    updateUrl();
    persistViewState();
    renderAll();
  } catch (err) {
    handleError(err);
  }
}

async function refreshJobState() {
  if (!state.job) return;
  state.jobState = await getJobState(state.job);
  renderAll();
}

async function refreshProposal() {
  if (!state.job) return;
  const p = await getProposal(state.job);
  state.proposal = p && p.proposal ? p.proposal : null;
  renderAll();
}

function renderTopBar() {
  const rootEl = document.getElementById('tkApp');
  if (rootEl) {
    rootEl.setAttribute('data-probation', state.probation ? '1' : '0');
    rootEl.setAttribute('data-readonly', isReadOnly() ? '1' : '0');
  }

  const tenantEl = document.getElementById('tkTenantLabel');
  if (tenantEl) tenantEl.textContent = state.tenant || 'live';

  const probEl = document.getElementById('tkProbationPill');
  if (probEl) probEl.hidden = !state.probation;

  const newBtn = document.getElementById('tkNewBtn');
  if (newBtn) {
    newBtn.hidden = isReadOnly();
    newBtn.disabled = isReadOnly();
    newBtn.setAttribute('data-write-control', '1');
  }

  const jobSel = document.getElementById('tkJobSelect');
  if (jobSel) {
    const opts = ['<option value="">All Takeoffs (' + state.jobs.length + ')</option>']
      .concat(state.jobs.map((j) => `<option value="${esc(j.job)}" ${j.job === state.job ? 'selected' : ''}>${esc(j.title || j.job)}</option>`));
    jobSel.innerHTML = opts.join('');
  }

  const revSel = document.getElementById('tkRevSelect');
  const revs = (state.pub && Array.isArray(state.pub.revisions) && state.pub.revisions.length)
    ? state.pub.revisions
    : ((state.detail && Array.isArray(state.detail.revision_list)) ? state.detail.revision_list : []);
  if (revSel) {
    if (state.job && revs.length) {
      revSel.hidden = false;
      revSel.innerHTML = revs.map((r) => `<option value="${esc(r.rev)}" ${r.rev === state.rev ? 'selected' : ''}>${esc(r.rev)}${r.current ? ' (latest)' : ''}</option>`).join('');
    } else {
      revSel.hidden = true;
    }
  }

  const pillEl = document.getElementById('tkStatusPill');
  if (pillEl) {
    if (state.pub) {
      pillEl.hidden = false;
      const cls = STATUS_CLASS[state.pub.status] || 'neutral';
      pillEl.className = `tk-pill tk-pill--${cls}`;
      pillEl.textContent = state.pub.status_label || state.pub.status || 'Checking';
    } else {
      pillEl.hidden = true;
    }
  }

  const jbBadge = document.getElementById('tkJambotBadge');
  const jbCtx = document.getElementById('tkJambotCtx');
  const nRev = state.job ? needsReviewCount() : 0;
  if (jbBadge) {
    jbBadge.hidden = nRev <= 0;
    jbBadge.textContent = String(nRev);
  }
  if (jbCtx) {
    jbCtx.textContent = state.pub ? `${state.pub.title || state.job} · ${state.rev || 'no rev'}` : `${state.jobs.length} takeoffs`;
  }
}

function renderBanners() {
  const el = document.getElementById('tkBanners');
  if (!el) return;
  const parts = [];
  if (state.probation && isReadOnly()) {
    parts.push(
      '<div class="tk-banner tk-banner--warn" data-probation-banner="readonly" role="status">' +
      '<span><strong>[probation] Read-only preview:</strong> Review real measurements, plan sheets, and proofs. Uploads, edits, marks, and quote handoffs are paused for owners while jobs are on probation.</span>' +
      '</div>'
    );
  } else if (state.probation && state.isAdmin) {
    parts.push(
      '<div class="tk-banner tk-banner--warn" data-probation-banner="admin" role="status">' +
      '<span><strong>[probation] Admin view:</strong> Jobs are in read-only probation for owners; admin write controls remain enabled.</span>' +
      '</div>'
    );
  }
  if (state.offline) {
    parts.push('<div class="tk-banner tk-banner--warn"><span><strong>Offline:</strong> Reconnect to load updates or save changes.</span></div>');
  }
  if ((state.pub && state.pub.test_data) || (state.detail && state.detail.test_data) || (state.index && state.index.is_sample_fixture)) {
    parts.push('<div class="tk-banner tk-banner--demo"><span><strong>Sample data:</strong> This takeoff is marked <code>test_data: true</code> (fixture, not a client job).</span></div>');
  }
  if (state.staleBanner) {
    parts.push(`
      <div class="tk-banner tk-banner--warn">
        <span><strong>Notice:</strong> ${esc(state.staleBanner)}</span>
        <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" id="tkBannerRefresh">Refresh</button>
      </div>
    `);
  }
  if (!isReadOnly() && state.proposal && state.proposal.items && state.proposal.items.length) {
    parts.push(`
      <div class="tk-banner tk-banner--ok" data-proposal-banner="${esc(state.proposal.proposal_id)}">
        <span><strong>Pending mark proposal (${state.proposal.items.length} line${state.proposal.items.length > 1 ? 's' : ''}):</strong> ${esc(state.proposal.confirm_prompt || "Say 'confirm' or 'looks right' to verify")}</span>
        <button type="button" class="tk-btn tk-btn--sm tk-btn--primary" id="tkConfirmPropTouch" data-write-control="1">Confirm by tap</button>
      </div>
    `);
  }
  el.innerHTML = parts.join('');
  const refBtn = document.getElementById('tkBannerRefresh');
  if (refBtn) refBtn.addEventListener('click', () => { state.staleBanner = null; if (state.job) selectJob(state.job); else init(); });
  const cBtn = document.getElementById('tkConfirmPropTouch');
  if (cBtn) {
    cBtn.addEventListener('click', async (ev) => {
      if (!ev.isTrusted || !state.proposal) return;
      try {
        for (const it of state.proposal.items) {
          await postMark(state.job, {
            item_id: it.item_id,
            node_id: it.node_id,
            aspect_group: it.aspect_group,
            aspect_kind: it.aspect_kind,
            predicted_confidence: it.predicted_confidence,
            user_verdict: it.proposed_verdict,
            corrected_value: it.corrected_value,
            error_reason: it.error_reason,
            note: it.note || '',
            via: 'touch',
            revision_hash: state.proposal.revision_hash,
          });
        }
        state.proposal = null;
        state.marks = await getMarks(state.job);
        renderAll();
      } catch (err) {
        handleError(err);
      }
    });
  }
}

function renderNav() {
  const nav = document.getElementById('tkNav');
  const counts = {
    jobs: state.jobs.length,
    plans: (state.detail && Array.isArray(state.detail.sheets)) ? state.detail.sheets.length : null,
    items: (state.detail && Array.isArray(state.detail.items)) ? state.detail.items.length : null,
    openings: (state.detail && Array.isArray(state.detail.openings)) ? state.detail.openings.length : null,
    checklist: state.job ? needsReviewCount() : null,
    questions: state.job ? openQuestionsCount() : null,
    revisions: (state.pub && Array.isArray(state.pub.revisions)) ? state.pub.revisions.length : null,
  };

  if (nav) {
    nav.innerHTML = NAV_GROUPS.map((g) => {
      const items = isReadOnly() ? g.items.filter((it) => it.id !== 'new') : g.items;
      if (!items.length) return '';
      return `
      <div class="tk-nav__group-label">${esc(g.label)}</div>
      ${items.map((it) => {
        const disabled = Boolean(it.needsJob && !state.job);
        const cnt = counts[it.id];
        const hot = (it.id === 'checklist' || it.id === 'questions') && cnt > 0;
        return `
          <button type="button" class="tk-nav__item" data-view="${esc(it.id)}"
            ${it.id === 'new' ? 'data-write-control="1"' : ''}
            ${state.view === it.id ? 'aria-current="page"' : ''} ${disabled ? 'disabled' : ''}>
            <span class="tk-nav__left"><span class="tk-nav__text">${esc(it.label)}</span></span>
            ${cnt != null ? `<span class="tk-nav__count${hot ? ' tk-nav__count--hot' : ''}">${cnt}</span>` : ''}
          </button>
        `;
      }).join('')}
    `;
    }).join('');
    nav.querySelectorAll('[data-view]').forEach((b) => {
      b.addEventListener('click', () => {
        closeMobileRail();
        setView(b.dataset.view);
      });
    });
  }

  const tabbar = document.getElementById('tkTabbar');
  if (tabbar) {
    const mobileTabs = [
      ['jobs', 'Jobs'],
      ['overview', 'Summary'],
      ['plans', 'Plans'],
      ['items', 'Areas'],
      ['checklist', 'Check'],
    ];
    tabbar.innerHTML = mobileTabs.map(([id, label]) => `
      <button type="button" data-view="${id}" ${state.view === id ? 'aria-current="page"' : ''} ${id !== 'jobs' && !state.job ? 'disabled' : ''}>${label}</button>
    `).join('');
    tabbar.querySelectorAll('[data-view]').forEach((b) => {
      b.addEventListener('click', () => setView(b.dataset.view));
    });
  }
}

function setView(viewId) {
  if (isReadOnly() && viewId === 'new') {
    viewId = state.job ? 'overview' : 'jobs';
  }
  state.view = viewId;
  updateUrl();
  persistViewState();
  renderAll();
}

function renderMain() {
  const main = document.getElementById('tkMain');
  if (!main) return;

  if (state.fatalError) {
    main.innerHTML = `
      <div class="tk-card">
        <div class="tk-card__head"><h2>Unable to load takeoff (${esc(state.fatalError.status)})</h2></div>
        <p class="tk-muted">${esc(state.fatalError.message)}</p>
        <div style="display:flex;gap:10px;flex-wrap:wrap">
          <button type="button" class="tk-btn tk-btn--primary" id="tkRetryBtn">Try again</button>
          <a class="tk-btn tk-btn--outline" href="/hub/#/takeoffs">Back to JamDash</a>
        </div>
      </div>
    `;
    const retry = document.getElementById('tkRetryBtn');
    if (retry) retry.addEventListener('click', () => { state.fatalError = null; init(); });
    return;
  }

  if (state.view === 'jobs' || (!state.job && state.view !== 'new')) {
    renderJobsView(main);
    return;
  }
  if (state.view === 'new') {
    renderNewView(main);
    return;
  }
  if (!state.pub) {
    main.innerHTML = '<div class="tk-card"><p class="tk-muted">Loading takeoff data...</p></div>';
    return;
  }

  switch (state.view) {
    case 'overview': renderOverviewView(main); break;
    case 'plans':
      renderPlansView(main, state, { openProofModal, handleError });
      break;
    case 'items': renderItemsView(main); break;
    case 'openings': renderOpeningsView(main); break;
    case 'checklist': renderChecklistView(main); break;
    case 'questions': renderQuestionsView(main); break;
    case 'revisions': renderRevisionsView(main); break;
    case 'handoff': renderHandoffView(main); break;
    default: renderOverviewView(main); break;
  }
}

/* ── View 1: All Takeoffs ────────────────────────────────────────────────── */
function renderJobsView(main) {
  const statuses = ['all', 'needs_review', 'processing', 'queued', 'done', 'previous', 'failed'];
  const filtered = state.jobs.filter((j) => state.filterStatus === 'all' || j.status === state.filterStatus);

  main.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>All Takeoffs</h1>
        <p class="tk-muted">Every takeoff on file for this account. Open any job to inspect sheets, measurements, and proofs.</p>
      </div>
      ${isReadOnly() ? '' : '<button type="button" class="tk-btn tk-btn--primary" data-jump="new" data-write-control="1">+ New Takeoff</button>'}
    </div>

    <div class="tk-card" style="padding:12px 14px">
      <div class="tk-toolbar-group">
        ${statuses.map((s) => `
          <button type="button" class="tk-btn tk-btn--sm ${state.filterStatus === s ? 'tk-btn--active' : 'tk-btn--outline'}" data-filter="${s}">
            ${s === 'all' ? `All (${state.jobs.length})` : esc(s.replace('_', ' '))}
          </button>
        `).join('')}
      </div>
    </div>

    <div class="tk-card">
      ${filtered.length ? `
        <div class="tk-table-wrap">
          <table class="tk-table">
            <thead>
              <tr>
                <th>Job</th>
                <th>Status</th>
                <th>Measured</th>
                <th>Revision</th>
                <th>Updated</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              ${filtered.map((j) => {
                const m = j.measured || {};
                const sqft = Number.isFinite(Number(m.total_sqft)) && Number(m.total_sqft) > 0
                  ? `${fmtNum(Number(m.total_sqft), 1)} sq ft (${m.items_measured || 0} lines)`
                  : '—';
                return `
                  <tr class="${j.job === state.job ? 'is-selected' : ''}">
                    <td>
                      <strong>${esc(j.title || j.job)}</strong>
                      ${j.test_data ? '<span class="tk-pill tk-pill--warn" style="margin-left:6px">Sample</span>' : ''}
                      <div class="tk-muted" style="font-size:0.82rem">${esc(j.next_step_plain || '')}</div>
                    </td>
                    <td><span class="tk-pill tk-pill--${STATUS_CLASS[j.status] || 'neutral'}">${esc(j.status_label || j.status || 'Checking')}</span></td>
                    <td class="tk-num">${esc(sqft)}</td>
                    <td class="tk-mono">${esc(j.rev || '—')}</td>
                    <td class="tk-mono">${esc(String(j.updated || '').slice(0, 10) || '—')}</td>
                    <td><button type="button" class="tk-btn tk-btn--sm tk-btn--primary" data-open-job="${esc(j.job)}">Open</button></td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        </div>
      ` : '<p class="tk-muted">No takeoffs match this filter yet.</p>'}
    </div>
  `;

  main.querySelectorAll('[data-filter]').forEach((b) => {
    b.addEventListener('click', () => { state.filterStatus = b.dataset.filter; renderMain(); });
  });
  main.querySelectorAll('[data-open-job]').forEach((b) => {
    b.addEventListener('click', () => selectJob(b.dataset.openJob, null, 'overview'));
  });
  main.querySelectorAll('[data-jump]').forEach((b) => {
    b.addEventListener('click', () => setView(b.dataset.jump));
  });
}

/* ── View 2: Summary ─────────────────────────────────────────────────────── */
function renderOverviewView(main) {
  const pub = state.pub;
  const det = state.detail;
  const totals = computeTotals(pub, det);
  const phase = phaseText(pub, det);
  const whole = (det && det.whole) || {};
  const sheetsCount = (det && Array.isArray(det.sheets)) ? det.sheets.length : 0;
  const measCount = ((state.jobState && state.jobState.measurements) || []).length;
  const nCheck = needsReviewCount();
  const nQ = openQuestionsCount();
  const stages = Array.isArray(pub.stages) ? pub.stages : [];

  main.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>${esc(pub.title || state.job)}</h1>
        <p class="tk-muted">${esc(pub.next_step_plain || 'Review your measurements, inspect plan proofs, and send verified lines to quoting.')}</p>
      </div>
      <div class="tk-toolbar-group">
        <span class="tk-pill tk-pill--${phase.cls}">${esc(phase.label)}</span>
        <button type="button" class="tk-btn tk-btn--primary" data-jump="plans">Open Plans &amp; Measure</button>
        <button type="button" class="tk-btn tk-btn--outline" data-jump="checklist">Start Check List (${nCheck})</button>
      </div>
    </div>

    <div class="tk-grid tk-grid--4" style="margin-bottom:16px">
      <div class="tk-stat">
        <div class="tk-label">Measured Total</div>
        <div class="tk-stat__val tk-num" data-total-sqft>${totals.totalSqft > 0 ? `${fmtNum(totals.totalSqft, 1)} sq ft` : '—'}</div>
        <div class="tk-stat__sub">${totals.itemCount} line item${totals.itemCount === 1 ? '' : 's'} · zero prices</div>
      </div>
      <div class="tk-stat">
        <div class="tk-label">Overall Confidence</div>
        <div class="tk-stat__val">${whole.shown != null ? `${Math.round(whole.shown)}%` : '—'}</div>
        <div class="tk-stat__sub"><span class="tk-pill tk-pill--${bandClass(whole.band)}">${esc(bandText(whole.band))}</span></div>
      </div>
      <div class="tk-stat">
        <div class="tk-label">Needs Your Review</div>
        <div class="tk-stat__val tk-num">${nCheck}</div>
        <div class="tk-stat__sub">${nQ} open question${nQ === 1 ? '' : 's'}</div>
      </div>
      <div class="tk-stat">
        <div class="tk-label">Plan Sheets &amp; Manual Checks</div>
        <div class="tk-stat__val tk-num">${sheetsCount} sheet${sheetsCount === 1 ? '' : 's'}</div>
        <div class="tk-stat__sub">${measCount} manual measurement${measCount === 1 ? '' : 's'} saved</div>
      </div>
    </div>

    ${stages.length ? `
      <div class="tk-card">
        <div class="tk-card__head"><h2>Progress</h2><span class="tk-mono tk-muted">${esc(state.rev || '—')}</span></div>
        <div class="tk-stepper">
          ${stages.map((s) => `<span class="tk-step ${s.state === 'done' ? 'tk-step--done' : s.state === 'active' ? 'tk-step--active' : ''}">${esc(s.label || s.name || s.id)}</span>`).join('')}
        </div>
      </div>
    ` : ''}

    <div class="tk-grid tk-grid--2">
      <div class="tk-card">
        <div class="tk-card__head">
          <h2>By Surface Kind</h2>
          <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" data-jump="items">All Areas &amp; Assemblies</button>
        </div>
        ${Object.keys(totals.byKind).length ? `
          <table class="tk-table">
            <thead><tr><th>Surface Kind</th><th>Area</th></tr></thead>
            <tbody>
              ${Object.entries(totals.byKind).map(([k, v]) => `
                <tr><td><strong>${esc(k)}</strong></td><td class="tk-num">${esc(fmtNum(v, 1))} sq ft</td></tr>
              `).join('')}
            </tbody>
          </table>
        ` : '<p class="tk-muted">No measured surfaces on this revision yet.</p>'}
      </div>

      <div class="tk-card">
        <div class="tk-card__head"><h2>Quick Actions</h2></div>
        <div style="display:flex;flex-direction:column;gap:8px">
          <button type="button" class="tk-btn tk-btn--outline tk-btn--full" data-jump="plans">${isReadOnly() ? `Browse ${sheetsCount} plan sheet(s)` : `Browse ${sheetsCount} plan sheet(s) &amp; measure on plan`}</button>
          <button type="button" class="tk-btn tk-btn--outline tk-btn--full" data-jump="checklist">${isReadOnly() ? `Inspect ${nCheck} flagged aspect(s) &amp; proofs` : `Verify ${nCheck} flagged aspect(s) with proofs`}</button>
          <button type="button" class="tk-btn tk-btn--outline tk-btn--full" data-jump="questions">${isReadOnly() ? `View ${nQ} open owner question(s)` : `Answer ${nQ} open owner question(s)`}</button>
          <button type="button" class="tk-btn tk-btn--outline tk-btn--full" data-jump="revisions">Compare revisions (${(pub.revisions || []).length})</button>
          <button type="button" class="tk-btn tk-btn--primary tk-btn--full" data-jump="handoff">${isReadOnly() ? 'Export quantities (CSV / JSON)' : 'Export quantities / Send to Quoting'}</button>
        </div>
      </div>
    </div>
  `;

  main.querySelectorAll('[data-jump]').forEach((b) => {
    b.addEventListener('click', () => setView(b.dataset.jump));
  });
}

/* ── View 4: Areas, Assemblies & Thicknesses ─────────────────────────────── */
function renderItemsView(main) {
  const items = (state.detail && Array.isArray(state.detail.items)) ? state.detail.items : [];
  const pending = (state.detail && Array.isArray(state.detail.pending)) ? state.detail.pending : [];
  const eff = (state.marks && state.marks.effective) || {};

  main.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>Areas, Assemblies &amp; Thicknesses</h1>
        <p class="tk-muted">Measured quantities, assembly specs, thicknesses, and per-aspect confidence bands directly from the takeoff engine. Zero prices.</p>
      </div>
      <button type="button" class="tk-btn tk-btn--outline" data-jump="plans">Measure on Plans</button>
    </div>

    <div class="tk-card">
      ${items.length ? `
        <div class="tk-table-wrap">
          <table class="tk-table">
            <thead>
              <tr>
                <th>Line Item</th>
                <th>Quantity</th>
                <th>Surface / Assembly</th>
                <th>Material &amp; Thickness</th>
                <th>Confidence &amp; Marks</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              ${items.map((it) => {
                const w = it.what || {};
                const thickness = w.thickness_in != null ? `${w.thickness_in}"` : (w.thickness_status || 'Not specified');
                const matParts = [w.material, thickness, w.r_value != null ? `R-${w.r_value}` : null].filter(Boolean);
                const asps = Array.isArray(it.aspects) ? it.aspects : [];
                const worst = asps.reduce((acc, a) => (!acc || (a.confidence_pct ?? 100) < (acc.confidence_pct ?? 100)) ? a : acc, null);
                const verifiedCount = asps.filter((a) => {
                  const mk = eff[`${it.item_id}:${a.node_id}:${a.aspect_group}`];
                  return (mk && mk.user_verdict === 'verified') || a.mark_status === 'verified';
                }).length;
                const proofs = Array.isArray(it.proofs) ? it.proofs : [];
                return `
                  <tr id="${esc(it.line_anchor || it.item_id)}" class="${state.selectedItemId === it.item_id ? 'is-selected' : ''}">
                    <td>
                      <strong>${esc(it.label || it.item_id)}</strong>
                      <div class="tk-muted" style="font-size:0.82rem">${esc(it.basis || '')}</div>
                      ${proofs.length ? `
                        <div class="tk-proof-strip">
                          ${proofs.slice(0, 3).map((pf) => `
                            <button type="button" class="tk-proof-thumb" data-open-proof="${esc(pf.proof_id)}" data-proof-cap="${esc(pf.caption || it.label)}">
                              <img src="${esc(proofUrl(state.job, state.rev, pf.proof_id))}" alt="${esc(pf.caption || 'Proof crop')}" loading="lazy">
                              <span>${esc(pf.caption || pf.proof_id)}</span>
                            </button>
                          `).join('')}
                        </div>
                      ` : ''}
                    </td>
                    <td class="tk-num"><strong>${esc(fmtNum(Number(it.quantity), 1))}</strong> ${esc(it.unit || '')}</td>
                    <td>
                      <div>${esc(w.surface_kind || it.surface || '—')}</div>
                      <div class="tk-muted" style="font-size:0.82rem">${esc(w.assembly || 'Not specified')}</div>
                    </td>
                    <td>${esc(matParts.join(' · ') || 'Not specified')}</td>
                    <td>
                      ${worst ? `<span class="tk-pill tk-pill--${bandClass(worst.band)}">${esc(bandText(worst.band, worst.confidence_pct))}</span>` : '—'}
                      <div class="tk-muted" style="font-size:0.8rem;margin-top:4px">${verifiedCount}/${asps.length} aspects verified</div>
                    </td>
                    <td>
                      <div style="display:flex;gap:6px;flex-wrap:wrap">
                        <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" data-inspect-item="${esc(it.item_id)}">Inspect</button>
                        ${isReadOnly() ? '' : `<button type="button" class="tk-btn tk-btn--sm tk-btn--outline" data-correct-item="${esc(it.item_id)}" data-write-control="1">Correct</button>`}
                      </div>
                    </td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        </div>
      ` : '<p class="tk-muted">No measured line items published on this revision yet.</p>'}
    </div>

    ${pending.length ? `
      <div class="tk-card">
        <div class="tk-card__head"><h2>Pending Lines (${pending.length})</h2><span class="tk-pill tk-pill--warn">Needs input</span></div>
        <table class="tk-table">
          <thead><tr><th>Line</th><th>Reason</th></tr></thead>
          <tbody>
            ${pending.map((p) => `<tr><td><strong>${esc(p.label || p.item_id)}</strong></td><td>${esc(p.reason || 'Waiting on owner answer')}</td></tr>`).join('')}
          </tbody>
        </table>
      </div>
    ` : ''}
  `;

  main.querySelectorAll('[data-jump]').forEach((b) => b.addEventListener('click', () => setView(b.dataset.jump)));
  main.querySelectorAll('[data-open-proof]').forEach((b) => {
    b.addEventListener('click', () => openProofModal(b.dataset.openProof, b.dataset.proofCap || ''));
  });
  main.querySelectorAll('[data-inspect-item]').forEach((b) => {
    b.addEventListener('click', () => openItemDetailModal(b.dataset.inspectItem));
  });
  main.querySelectorAll('[data-correct-item]').forEach((b) => {
    b.addEventListener('click', () => openCorrectionModal(b.dataset.correctItem));
  });
}

/* ── View 5: Openings ────────────────────────────────────────────────────── */
function renderOpeningsView(main) {
  const openings = (state.detail && Array.isArray(state.detail.openings)) ? state.detail.openings : [];
  main.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>Openings Schedule</h1>
        <p class="tk-muted">Doors, windows, and overhead openings extracted from plans with deduction rules.</p>
      </div>
    </div>
    <div class="tk-card">
      ${openings.length ? `
        <div class="tk-table-wrap">
          <table class="tk-table">
            <thead>
              <tr><th>Tag</th><th>Type</th><th>Wall</th><th>Count</th><th>W x H (ft)</th><th>Area (sq ft)</th><th>Deducted</th><th>Sheet / Rule</th></tr>
            </thead>
            <tbody>
              ${openings.map((o) => `
                <tr>
                  <td class="tk-mono"><strong>${esc(o.tag || '—')}</strong></td>
                  <td>${esc(o.type || '—')}</td>
                  <td>${esc(o.wall || o.surface_id || '—')}</td>
                  <td class="tk-num">${esc(o.count ?? 1)}</td>
                  <td class="tk-num">${esc(o.w_ft ?? '—')} x ${esc(o.h_ft ?? '—')}</td>
                  <td class="tk-num">${esc(fmtNum(Number(o.area_sqft), 1))}</td>
                  <td><span class="tk-pill tk-pill--${o.deducted ? 'ok' : 'neutral'}">${o.deducted ? 'Deducted' : 'Kept'}</span></td>
                  <td style="font-size:0.84rem">${esc(o.sheet || '')} ${esc(o.deduct_rule || '')}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      ` : '<p class="tk-muted">No openings schedule entries published for this revision.</p>'}
    </div>
  `;
}

/* ── View 6: Check List & Proofs (with TV one-by-one mode & human-only marks) ─ */
function renderChecklistView(main) {
  const rows = orderedCheckAspects();
  if (state.tvMode && rows.length) {
    const idx = Math.max(0, Math.min(rows.length - 1, state.tvCheckIdx));
    state.tvCheckIdx = idx;
    const cur = rows[idx];
    main.innerHTML = `
      <div class="tk-head">
        <div>
          <h1>Check ${idx + 1} of ${rows.length} — ${esc(cur.item.label || cur.item.item_id)}</h1>
          <p class="tk-muted">${esc(fmtNum(Number(cur.item.quantity), 1))} ${esc(cur.item.unit || '')} · Aspect: ${esc(cur.aspect.aspect_group)} (${esc(cur.aspect.aspect_kind)})</p>
        </div>
        <div class="tk-toolbar-group">
          <button type="button" class="tk-btn tk-btn--outline" id="tkTvPrev" ${idx <= 0 ? 'disabled' : ''}>Prev</button>
          <button type="button" class="tk-btn tk-btn--outline" id="tkTvNext" ${idx >= rows.length - 1 ? 'disabled' : ''}>Next</button>
        </div>
      </div>
      ${renderAspectCard(cur, true)}
    `;
    const p = document.getElementById('tkTvPrev');
    const n = document.getElementById('tkTvNext');
    if (p) p.addEventListener('click', () => { state.tvCheckIdx = Math.max(0, idx - 1); renderMain(); });
    if (n) n.addEventListener('click', () => { state.tvCheckIdx = Math.min(rows.length - 1, idx + 1); renderMain(); });
    wireChecklistButtons(main);
    return;
  }

  main.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>Check List &amp; Proofs</h1>
        <p class="tk-muted">Ordered check-first (Low and Medium confidence aspects first). Marks are server-stamped to your signed-in account and require a real tap.</p>
      </div>
      <div class="tk-toolbar-group">
        <span class="tk-pill tk-pill--warn">${needsReviewCount()} needs review</span>
        <span class="tk-pill tk-pill--ok">${rows.filter((r) => r.verdict === 'verified').length} verified</span>
      </div>
    </div>
    ${rows.length ? rows.map((r) => renderAspectCard(r, false)).join('') : '<div class="tk-card"><p class="tk-muted">No aspects to check on this revision.</p></div>'}
  `;
  wireChecklistButtons(main);
}

function renderAspectCard(row, large) {
  const { item, aspect, mark, verdict } = row;
  const evList = Array.isArray(aspect.evidence) ? aspect.evidence : [];
  const itemProofs = Array.isArray(item.proofs) ? item.proofs : [];
  const proofIds = [];
  for (const e of evList) if (e.proof_id && !proofIds.includes(e.proof_id)) proofIds.push(e.proof_id);
  for (const p of itemProofs) if (p.proof_id && !proofIds.includes(p.proof_id)) proofIds.push(p.proof_id);

  const badgeHtml = verdict === 'verified'
    ? '<span class="tk-pill tk-pill--ok">Verified by You</span>'
    : verdict === 'flagged'
      ? '<span class="tk-pill tk-pill--warn">Flagged</span>'
      : verdict === 'overridden'
        ? '<span class="tk-pill tk-pill--info">Corrected</span>'
        : `<span class="tk-pill tk-pill--${bandClass(aspect.band)}">${esc(bandText(aspect.band, aspect.confidence_pct))}</span>`;

  return `
    <div class="tk-card" data-aspect-card="${esc(item.item_id)}:${esc(aspect.node_id)}">
      <div class="tk-card__head">
        <div>
          <h3>${esc(item.label || item.item_id)} — <span class="tk-num">${esc(fmtNum(Number(item.quantity), 1))} ${esc(item.unit || '')}</span></h3>
          <div class="tk-muted" style="font-size:${large ? '1rem' : '0.86rem'}">
            Aspect: <strong>${esc(aspect.aspect_group)}</strong> (${esc(aspect.aspect_kind)}) · Basis: ${esc(aspect.confidence_basis || 'self_reported')}
          </div>
        </div>
        ${badgeHtml}
      </div>
      ${aspect.why ? `<p style="margin:0 0 10px">${esc(aspect.why)}</p>` : ''}
      ${evList.length ? `
        <div class="tk-label">Evidence (${evList.length})</div>
        <ul style="margin:4px 0 10px;padding-left:18px;font-size:0.88rem">
          ${evList.slice(0, 5).map((e) => `<li>${esc(e.sheet_id ? `Sheet ${e.sheet_id}: ` : '')}${esc(e.as_printed || e.kind || e.evidence_id)}</li>`).join('')}
        </ul>
      ` : ''}
      ${proofIds.length ? `
        <div class="tk-proof-strip" style="margin-bottom:12px">
          ${proofIds.slice(0, 4).map((pid) => `
            <button type="button" class="tk-proof-thumb" data-open-proof="${esc(pid)}" data-proof-cap="${esc(item.label)}">
              <img src="${esc(proofUrl(state.job, state.rev, pid))}" alt="Proof crop ${esc(pid)}" loading="lazy">
              <span>${esc(pid)}</span>
            </button>
          `).join('')}
        </div>
      ` : ''}
      ${isReadOnly() ? `
        <div class="tk-muted" style="font-size:0.84rem">Read-only during [probation] — verification marks and corrections are paused for owners.</div>
      ` : `
        <div class="tk-toolbar-group">
          <button type="button" class="tk-btn tk-btn--ok tk-btn--sm" data-write-control="1" data-mark-verdict="verified"
            data-item-id="${esc(item.item_id)}" data-node-id="${esc(aspect.node_id)}"
            data-aspect-group="${esc(aspect.aspect_group)}" data-aspect-kind="${esc(aspect.aspect_kind)}"
            data-pred="${esc(aspect.confidence_pct ?? '')}">Mark Verified</button>
          <button type="button" class="tk-btn tk-btn--warn tk-btn--sm" data-write-control="1" data-mark-verdict="flagged"
            data-item-id="${esc(item.item_id)}" data-node-id="${esc(aspect.node_id)}"
            data-aspect-group="${esc(aspect.aspect_group)}" data-aspect-kind="${esc(aspect.aspect_kind)}"
            data-pred="${esc(aspect.confidence_pct ?? '')}">Flag to Recheck</button>
          <button type="button" class="tk-btn tk-btn--outline tk-btn--sm" data-write-control="1" data-correct-item="${esc(item.item_id)}"
            data-node-id="${esc(aspect.node_id)}" data-aspect-group="${esc(aspect.aspect_group)}"
            data-aspect-kind="${esc(aspect.aspect_kind)}">Submit Correction</button>
        </div>
      `}
      ${mark ? `<div class="tk-muted" style="font-size:0.8rem;margin-top:8px">Last marked ${esc(mark.user_verdict)} via ${esc(mark.via)} at ${esc(mark.at)}</div>` : ''}
    </div>
  `;
}

function wireChecklistButtons(main) {
  main.querySelectorAll('[data-open-proof]').forEach((b) => {
    b.addEventListener('click', () => openProofModal(b.dataset.openProof, b.dataset.proofCap || ''));
  });
  main.querySelectorAll('[data-mark-verdict]').forEach((b) => {
    b.addEventListener('click', async (ev) => {
      if (!ev.isTrusted) return; // Human-only tap guard (Contract §4.4)
      const pred = b.dataset.pred !== '' ? Number(b.dataset.pred) : null;
      try {
        await postMark(state.job, {
          item_id: b.dataset.itemId,
          node_id: b.dataset.nodeId,
          aspect_group: b.dataset.aspectGroup,
          aspect_kind: b.dataset.aspectKind,
          predicted_confidence: Number.isFinite(pred) ? pred : null,
          user_verdict: b.dataset.markVerdict,
          via: 'touch',
          revision_hash: (state.detail && state.detail.revision_hash) || (state.pub && state.pub.revision_hash),
        });
        state.marks = await getMarks(state.job);
        renderAll();
      } catch (err) {
        handleError(err);
      }
    });
  });
  main.querySelectorAll('[data-correct-item]').forEach((b) => {
    b.addEventListener('click', () => openCorrectionModal(b.dataset.correctItem, b.dataset.nodeId, b.dataset.aspectGroup, b.dataset.aspectKind));
  });
}

/* ── View 7: Questions, Assumptions & Feedback Closure ───────────────────── */
function renderQuestionsView(main) {
  const qs = (state.pub && Array.isArray(state.pub.questions)) ? state.pub.questions : [];
  const asms = (state.detail && Array.isArray(state.detail.assumptions)) ? state.detail.assumptions : [];
  const answers = (state.jobState && Array.isArray(state.jobState.answers)) ? state.jobState.answers : [];
  const fbItems = (state.pub && Array.isArray(state.pub.feedback_items)) ? state.pub.feedback_items : [];

  const latestAnsById = {};
  for (const a of answers) latestAnsById[a.target_id] = a;

  main.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>Questions, Assumptions &amp; Changes</h1>
        <p class="tk-muted">Answer open owner questions, review assumptions, and track submitted corrections through to the next revision.</p>
      </div>
    </div>

    <div class="tk-card">
      <div class="tk-card__head"><h2>Open Owner Questions (${qs.length})</h2></div>
      ${qs.length ? qs.map((q) => {
        const qid = q.question_id || q.id;
        const saved = latestAnsById[qid];
        return `
          <form class="tk-aspect-card" data-q-form="${esc(qid)}">
            <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px">
              <strong>${esc(qid)}</strong>
              ${saved
                ? (saved.confirmed
                  ? '<span class="tk-pill tk-pill--ok">Answered (pending next revision)</span>'
                  : `<span class="tk-pill tk-pill--warn">${esc(saved.confirmation_label || 'entered by your assistant, not confirmed')}</span>`)
                : '<span class="tk-pill tk-pill--warn">Needs answer</span>'}
            </div>
            <p style="margin:0 0 10px">${esc(q.text)}</p>
            ${isReadOnly()
              ? (saved || q.answer
                ? `<div class="tk-muted" style="font-size:0.86rem">Recorded answer: <strong>${esc(saved ? saved.value : q.answer)}</strong></div>`
                : '<div class="tk-muted" style="font-size:0.84rem">Read-only during [probation] — answer submission is paused for owners.</div>')
              : `
                <div style="display:flex;gap:8px;flex-wrap:wrap">
                  <input class="tk-input" name="answer" type="text" placeholder="Type your answer..." value="${esc(saved ? saved.value : (q.answer || ''))}" style="flex:1;min-width:220px" required>
                  <button type="submit" class="tk-btn tk-btn--primary tk-btn--sm" data-write-control="1">Save Answer</button>
                </div>
              `}
          </form>
        `;
      }).join('') : '<p class="tk-muted">No open owner questions for this takeoff.</p>'}
    </div>

    <div class="tk-card">
      <div class="tk-card__head"><h2>Assumptions (${asms.length})</h2></div>
      ${asms.length ? asms.slice(0, 30).map((a, idx) => {
        const aid = a.id || `asm-${idx + 1}`;
        return `
          <div class="tk-aspect-card">
            <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px">
              <strong>${esc(a.item_id || 'Job-wide')}</strong>
              <span class="tk-pill tk-pill--${bandClass(a.band)}">${esc(bandText(a.band, a.confidence_pct))}</span>
            </div>
            <p style="margin:0 0 8px">${esc(a.text || a.reason || '')}</p>
            ${isReadOnly() ? '' : `
              <div class="tk-toolbar-group">
                <button type="button" class="tk-btn tk-btn--sm tk-btn--ok" data-write-control="1" data-asm-id="${esc(aid)}" data-asm-val="true">Accept Assumption</button>
                <button type="button" class="tk-btn tk-btn--sm tk-btn--outline" data-write-control="1" data-asm-id="${esc(aid)}" data-asm-val="false">Request Change</button>
              </div>
            `}
          </div>
        `;
      }).join('') : '<p class="tk-muted">No assumptions listed on this revision.</p>'}
    </div>

    <div class="tk-card">
      <div class="tk-card__head"><h2>Submitted Corrections &amp; Loop Closure (${fbItems.length})</h2></div>
      ${fbItems.length ? `
        <table class="tk-table">
          <thead><tr><th>Item</th><th>Reason</th><th>Status</th><th>Applied In</th></tr></thead>
          <tbody>
            ${fbItems.map((f) => `
              <tr>
                <td><strong>${esc(f.item_id || f.feedback_id)}</strong></td>
                <td>${esc(f.error_reason || f.reason || '—')}</td>
                <td><span class="tk-pill tk-pill--${f.status === 'applied' ? 'ok' : f.status === 'not_applied' ? 'bad' : 'warn'}">${esc(f.status || 'received')}</span></td>
                <td class="tk-mono">${esc(f.applied_in_rev || 'Pending next rev')}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      ` : '<p class="tk-muted">No corrections submitted yet.</p>'}
    </div>
  `;

  main.querySelectorAll('[data-q-form]').forEach((form) => {
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const val = form.querySelector('[name="answer"]').value.trim();
      if (!val) return;
      try {
        const res = await saveJobState(state.job, {
          kind: 'answer',
          target_id: form.dataset.qForm,
          value: val,
          via: 'touch',
          revision_hash: (state.detail && state.detail.revision_hash) || (state.pub && state.pub.revision_hash),
        });
        state.jobState = res.state;
        renderAll();
      } catch (err) {
        handleError(err);
      }
    });
  });

  main.querySelectorAll('[data-asm-id]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      try {
        const res = await saveJobState(state.job, {
          kind: 'assumption',
          target_id: btn.dataset.asmId,
          value: btn.dataset.asmVal === 'true',
          via: 'touch',
          revision_hash: (state.detail && state.detail.revision_hash) || (state.pub && state.pub.revision_hash),
        });
        state.jobState = res.state;
        renderAll();
      } catch (err) {
        handleError(err);
      }
    });
  });
}

/* ── View 8: Revisions & Side-by-Side Diff ───────────────────────────────── */
function renderRevisionsView(main) {
  const revs = (state.pub && Array.isArray(state.pub.revisions) && state.pub.revisions.length)
    ? state.pub.revisions
    : ((state.detail && Array.isArray(state.detail.revision_list)) ? state.detail.revision_list : []);

  if (!state.diffRevA && revs.length >= 2) {
    state.diffRevA = revs[revs.length - 2].rev;
    state.diffRevB = revs[revs.length - 1].rev;
  }

  let diffHtml = '<p class="tk-muted">Select two revisions and click Compare to see before/after quantity deltas.</p>';
  if (state.diffDetailA && state.diffDetailB) {
    const mapA = Object.fromEntries((state.diffDetailA.items || []).map((i) => [i.item_id, i]));
    const mapB = Object.fromEntries((state.diffDetailB.items || []).map((i) => [i.item_id, i]));
    const ids = Array.from(new Set([...Object.keys(mapA), ...Object.keys(mapB)]));
    diffHtml = `
      <div class="tk-table-wrap">
        <table class="tk-table">
          <thead><tr><th>Line Item</th><th>${esc(state.diffRevA)}</th><th>${esc(state.diffRevB)}</th><th>Delta</th></tr></thead>
          <tbody>
            ${ids.map((id) => {
              const a = mapA[id];
              const b = mapB[id];
              const qa = a ? Number(a.quantity) : null;
              const qb = b ? Number(b.quantity) : null;
              const delta = (Number.isFinite(qa) && Number.isFinite(qb)) ? (qb - qa) : null;
              const unit = (b && b.unit) || (a && a.unit) || '';
              const deltaTxt = !a ? 'Added' : !b ? 'Removed' : (delta === 0 ? 'Unchanged' : `${delta > 0 ? '+' : ''}${fmtNum(delta, 1)} ${unit}`);
              return `
                <tr>
                  <td><strong>${esc((b && b.label) || (a && a.label) || id)}</strong></td>
                  <td class="tk-num">${a ? `${fmtNum(qa, 1)} ${esc(unit)}` : '—'}</td>
                  <td class="tk-num">${b ? `${fmtNum(qb, 1)} ${esc(unit)}` : '—'}</td>
                  <td class="tk-num"><span class="tk-pill tk-pill--${delta === 0 ? 'neutral' : 'info'}">${esc(deltaTxt)}</span></td>
                </tr>
              `;
            }).join('')}
          </tbody>
        </table>
      </div>
    `;
  }

  main.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>Revisions &amp; Comparison</h1>
        <p class="tk-muted">Prior revisions stay readable and verifiable. Compare any two revisions side by side.</p>
      </div>
    </div>

    <div class="tk-card">
      <div class="tk-card__head"><h2>Revision History (${revs.length})</h2></div>
      <table class="tk-table">
        <thead><tr><th>Revision</th><th>Status</th><th>Created</th><th>Items</th><th></th></tr></thead>
        <tbody>
          ${revs.map((r) => `
            <tr class="${r.rev === state.rev ? 'is-selected' : ''}">
              <td class="tk-mono"><strong>${esc(r.rev)}</strong></td>
              <td>${r.current ? '<span class="tk-pill tk-pill--ok">Current</span>' : '<span class="tk-pill tk-pill--neutral">Prior</span>'}</td>
              <td class="tk-mono">${esc(String(r.created || '').slice(0, 19).replace('T', ' ') || '—')}</td>
              <td class="tk-num">${esc(r.items ?? '—')}</td>
              <td><button type="button" class="tk-btn tk-btn--sm tk-btn--outline" data-load-rev="${esc(r.rev)}">${r.rev === state.rev ? 'Active' : 'Open'}</button></td>
            </tr>
          `).join('')}
        </tbody>
      </table>
    </div>

    ${revs.length >= 2 ? `
      <div class="tk-card">
        <div class="tk-card__head">
          <h2>Side-by-Side Diff</h2>
          <div class="tk-toolbar-group">
            <select id="tkDiffA" class="tk-select tk-select--rev">${revs.map((r) => `<option value="${esc(r.rev)}" ${r.rev === state.diffRevA ? 'selected' : ''}>${esc(r.rev)}</option>`).join('')}</select>
            <span>vs</span>
            <select id="tkDiffB" class="tk-select tk-select--rev">${revs.map((r) => `<option value="${esc(r.rev)}" ${r.rev === state.diffRevB ? 'selected' : ''}>${esc(r.rev)}</option>`).join('')}</select>
            <button type="button" class="tk-btn tk-btn--sm tk-btn--primary" id="tkRunDiff">Compare</button>
          </div>
        </div>
        ${diffHtml}
      </div>
    ` : ''}
  `;

  main.querySelectorAll('[data-load-rev]').forEach((b) => {
    b.addEventListener('click', () => selectJob(state.job, b.dataset.loadRev, 'overview'));
  });
  const runBtn = document.getElementById('tkRunDiff');
  if (runBtn) {
    runBtn.addEventListener('click', async () => {
      state.diffRevA = document.getElementById('tkDiffA').value;
      state.diffRevB = document.getElementById('tkDiffB').value;
      try {
        const [da, db] = await Promise.all([
          getRevisionDetail(state.job, state.diffRevA),
          getRevisionDetail(state.job, state.diffRevB),
        ]);
        state.diffDetailA = da;
        state.diffDetailB = db;
        renderMain();
      } catch (err) {
        handleError(err);
      }
    });
  }
}

/* ── View 9: Export & Two-Step Quote Handoff (§5.2) ──────────────────────── */
function renderHandoffView(main) {
  const prep = state.quotePrep;
  const comm = state.quoteCommitted;

  main.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>Export &amp; Quote Handoff</h1>
        <p class="tk-muted">Takeoff contains quantities only (zero dollar figures). Quoting is handled exclusively by your business's quote engine via two-step handoff.</p>
      </div>
    </div>

    <div class="tk-card">
      <div class="tk-card__head"><h2>Send to Quoting (Two-Step Handoff)</h2></div>
      ${isReadOnly() ? `
        <p class="tk-muted">Quote handoff is paused during <strong>[probation]</strong> read-only preview. You can still download quantities-only CSV or JSON below.</p>
      ` : `
        <p class="tk-muted">Step 1 checks which measured lines are ready and explicitly lists any excluded lines before you confirm.</p>
        <div class="tk-toolbar-group" style="margin-bottom:14px">
          <button type="button" class="tk-btn tk-btn--primary" id="tkQuotePrepBtn" data-write-control="1">Step 1: Prepare Quote Handoff</button>
        </div>

        ${prep ? `
          <div class="tk-measure-box">
            ${!prep.quote_engine_configured ? `
              <p><strong>${esc(prep.message || 'Quoting is not set up for this account yet.')}</strong></p>
            ` : `
              <div style="margin-bottom:10px">
                <span class="tk-pill tk-pill--ok">${prep.included_item_ids.length} line(s) ready for quoting</span>
                ${prep.excluded.length ? `<span class="tk-pill tk-pill--warn" style="margin-left:6px">${prep.excluded.length} excluded</span>` : ''}
              </div>
              ${prep.excluded.length ? `
                <div class="tk-label">Excluded lines (never stripped silently)</div>
                <ul style="margin:4px 0 12px;padding-left:18px">
                  ${prep.excluded.map((e) => `<li><strong>${esc(e.label || e.item_id)}:</strong> ${esc(e.reason)}</li>`).join('')}
                </ul>
              ` : ''}
              <button type="button" class="tk-btn tk-btn--ok" id="tkQuoteCommitBtn" data-write-control="1" ${!prep.included_item_ids.length || !prep.confirm_token ? 'disabled' : ''}>
                Step 2: Confirm &amp; Send ${prep.included_item_ids.length} Line(s) to Quoting
              </button>
            `}
          </div>
        ` : ''}

        ${comm ? `
          <div class="tk-banner tk-banner--ok" style="border-radius:8px;margin-top:10px">
            <span><strong>Handoff sent (${esc(comm.handoff_id)}):</strong> ${comm.included_item_ids.length} verified line(s) transferred to quoting.</span>
            ${comm.quote_handoff_url ? `<a class="tk-btn tk-btn--sm tk-btn--primary" href="${esc(comm.quote_handoff_url)}">Open Quoting</a>` : ''}
          </div>
        ` : ''}
      `}
    </div>

    <div class="tk-card">
      <div class="tk-card__head"><h2>Quantities-Only Export</h2></div>
      <p class="tk-muted">Download measured line items and your saved manual measurements (zero prices).</p>
      <div class="tk-toolbar-group">
        <button type="button" class="tk-btn tk-btn--outline" id="tkExportCsv">Download CSV (Quantities)</button>
        <button type="button" class="tk-btn tk-btn--outline" id="tkExportJson">Download JSON (Quantities)</button>
      </div>
    </div>
  `;

  const prepBtn = document.getElementById('tkQuotePrepBtn');
  if (prepBtn) {
    prepBtn.addEventListener('click', async () => {
      try {
        state.quoteCommitted = null;
        state.quotePrep = await prepareQuoteHandoff(state.job, {
          rev: state.rev,
          revision_hash: state.detail && state.detail.revision_hash,
        });
        renderMain();
      } catch (err) {
        handleError(err);
      }
    });
  }

  const commitBtn = document.getElementById('tkQuoteCommitBtn');
  if (commitBtn) {
    commitBtn.addEventListener('click', async (ev) => {
      if (!ev.isTrusted || !state.quotePrep) return;
      try {
        state.quoteCommitted = await commitQuoteHandoff(state.job, {
          confirm_token: state.quotePrep.confirm_token,
          revision_hash: state.quotePrep.revision_hash,
          included_item_ids: state.quotePrep.included_item_ids,
        });
        state.quotePrep = null;
        renderMain();
      } catch (err) {
        handleError(err);
      }
    });
  }

  const csvBtn = document.getElementById('tkExportCsv');
  if (csvBtn) csvBtn.addEventListener('click', () => downloadQuantitiesCsv());
  const jsonBtn = document.getElementById('tkExportJson');
  if (jsonBtn) jsonBtn.addEventListener('click', () => downloadQuantitiesJson());
}

function downloadQuantitiesCsv() {
  const items = (state.detail && state.detail.items) || [];
  const rows = [['item_id', 'label', 'quantity', 'unit', 'surface_kind', 'assembly', 'material', 'thickness_in']];
  for (const it of items) {
    const w = it.what || {};
    rows.push([it.item_id, it.label, it.quantity, it.unit, w.surface_kind || '', w.assembly || '', w.material || '', w.thickness_in ?? '']);
  }
  const csv = rows.map((r) => r.map((v) => `"${String(v == null ? '' : v).replace(/"/g, '""')}"`).join(',')).join('\n');
  triggerDownload(`${state.job}-${state.rev || 'rev'}-quantities.csv`, 'text/csv;charset=utf-8', csv);
}

function downloadQuantitiesJson() {
  const out = {
    job: state.job,
    rev: state.rev,
    revision_hash: state.detail && state.detail.revision_hash,
    priced: false,
    items: ((state.detail && state.detail.items) || []).map((it) => ({
      item_id: it.item_id,
      label: it.label,
      quantity: it.quantity,
      unit: it.unit,
      what: it.what || null,
    })),
    manual_measurements: ((state.jobState && state.jobState.measurements) || []).map((m) => m.value),
  };
  triggerDownload(`${state.job}-${state.rev || 'rev'}-quantities.json`, 'application/json', JSON.stringify(out, null, 2));
}

function triggerDownload(filename, mime, content) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/* ── View 10: New Takeoff (Chunked Upload §5.1) ──────────────────────────── */
function renderNewView(main) {
  if (isReadOnly()) {
    main.innerHTML = `
      <div class="tk-head">
        <div>
          <h1>New Takeoff</h1>
          <p class="tk-muted">Uploading new takeoffs is paused during <strong>[probation]</strong> read-only preview.</p>
        </div>
      </div>
      <div class="tk-card">
        <p class="tk-muted">Switch back to an existing takeoff to inspect measurements, plan sheets, and proofs.</p>
        <button type="button" class="tk-btn tk-btn--outline" data-jump="jobs">Back to All Takeoffs</button>
      </div>
    `;
    main.querySelectorAll('[data-jump]').forEach((b) => b.addEventListener('click', () => setView(b.dataset.jump)));
    return;
  }

  main.innerHTML = `
    <div class="tk-head">
      <div>
        <h1>New Takeoff</h1>
        <p class="tk-muted">Upload architectural plan PDFs or photos (chunked upload supports large plan sets up to 500 MB per file). DWG/DXF files must be exported as PDF first.</p>
      </div>
    </div>

    <form class="tk-card" id="tkNewForm">
      <div style="margin-bottom:14px">
        <label class="tk-label" for="tkNewTitle">Job Title</label>
        <input class="tk-input" id="tkNewTitle" name="title" type="text" placeholder="e.g. Maple Road Pole Barn" style="width:100%" required>
      </div>
      <div style="margin-bottom:14px">
        <label class="tk-label" for="tkNewWords">Scope Notes (what to measure)</label>
        <textarea class="tk-textarea" id="tkNewWords" name="owner_words" placeholder="e.g. Spray foam exterior walls and roof deck, exclude porch."></textarea>
      </div>
      <div style="margin-bottom:14px">
        <label class="tk-label" for="tkNewFiles">Plan Files (PDF, PNG, JPG)</label>
        <input class="tk-input" id="tkNewFiles" name="files" type="file" accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg" multiple style="width:100%" required>
      </div>
      <div id="tkUploadStatus" class="tk-muted" style="margin-bottom:12px"></div>
      <button type="submit" class="tk-btn tk-btn--primary" id="tkNewSubmit" data-write-control="1">Upload &amp; Start Takeoff</button>
    </form>
  `;

  const form = document.getElementById('tkNewForm');
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const statusEl = document.getElementById('tkUploadStatus');
    const submitBtn = document.getElementById('tkNewSubmit');
    const title = document.getElementById('tkNewTitle').value.trim();
    const ownerWords = document.getElementById('tkNewWords').value.trim();
    const files = Array.from(document.getElementById('tkNewFiles').files || []);
    if (!title || !files.length) return;

    submitBtn.disabled = true;
    try {
      statusEl.textContent = 'Creating draft takeoff...';
      const draft = await createDraftJob({ title });
      const jid = draft.job;
      for (let i = 0; i < files.length; i++) {
        statusEl.textContent = `Uploading ${files[i].name} (${i + 1}/${files.length})...`;
        await uploadFileChunked(jid, files[i], (pct) => {
          statusEl.textContent = `Uploading ${files[i].name}: ${Math.round(pct * 100)}%`;
        });
      }
      statusEl.textContent = 'Submitting takeoff request...';
      await startJob(jid, { owner_words: ownerWords });
      await loadIndex();
      await selectJob(jid, null, 'overview');
    } catch (err) {
      statusEl.textContent = (err && err.message) || 'Upload failed.';
      submitBtn.disabled = false;
    }
  });
}

/* ── Modals (Proof Lightbox, Item Inspector, Correction Form) ────────────── */
function openModal(html) {
  const bd = document.getElementById('tkModalBackdrop');
  const box = document.getElementById('tkModal');
  if (!bd || !box) return;
  box.innerHTML = html;
  bd.hidden = false;
  const close = box.querySelector('[data-close-modal]');
  if (close) close.addEventListener('click', closeModal);
}

function closeModal() {
  const bd = document.getElementById('tkModalBackdrop');
  if (bd) bd.hidden = true;
}

function openProofModal(proofId, caption = '') {
  const src = proofUrl(state.job, state.rev, proofId);
  openModal(`
    <div class="tk-card__head">
      <h2>${esc(caption || proofId)}</h2>
      <button type="button" class="tk-btn tk-btn--icon tk-btn--outline" data-close-modal aria-label="Close">x</button>
    </div>
    <img src="${esc(src)}" alt="${esc(caption || proofId)}">
  `);
}

function openItemDetailModal(itemId) {
  const it = ((state.detail && state.detail.items) || []).find((x) => x.item_id === itemId);
  if (!it) return;
  state.selectedItemId = itemId;
  const comps = Array.isArray(it.components) ? it.components : [];
  openModal(`
    <div class="tk-card__head">
      <h2>${esc(it.label || it.item_id)} — ${esc(fmtNum(Number(it.quantity), 1))} ${esc(it.unit || '')}</h2>
      <button type="button" class="tk-btn tk-btn--icon tk-btn--outline" data-close-modal aria-label="Close">x</button>
    </div>
    <p class="tk-muted">${esc(it.basis || '')}</p>
    ${comps.length ? `
      <div class="tk-label">Confidence Components</div>
      <table class="tk-table" style="margin-bottom:14px">
        <thead><tr><th>Factor</th><th>Score</th><th>Reason</th></tr></thead>
        <tbody>
          ${comps.map((c) => `<tr><td><strong>${esc(COMP_LABELS[c.k] || c.name || c.k)}</strong></td><td class="tk-num">${esc(c.v)}</td><td>${esc(c.why || '')}</td></tr>`).join('')}
        </tbody>
      </table>
    ` : ''}
    <div class="tk-label">Aspects (${(it.aspects || []).length})</div>
    ${(it.aspects || []).map((a) => `
      <div class="tk-aspect-card">
        <strong>${esc(a.aspect_group)}</strong> (${esc(a.aspect_kind)}) ·
        <span class="tk-pill tk-pill--${bandClass(a.band)}">${esc(bandText(a.band, a.confidence_pct))}</span>
        <div class="tk-muted" style="margin-top:4px">${esc(a.why || '')}</div>
      </div>
    `).join('')}
  `);
}

function openCorrectionModal(itemId, nodeId = '', aspectGroup = 'qty', aspectKind = 'other') {
  const it = ((state.detail && state.detail.items) || []).find((x) => x.item_id === itemId);
  openModal(`
    <div class="tk-card__head">
      <h2>Submit Correction — ${esc((it && it.label) || itemId)}</h2>
      <button type="button" class="tk-btn tk-btn--icon tk-btn--outline" data-close-modal aria-label="Close">x</button>
    </div>
    <p class="tk-muted">Corrections never overwrite published numbers in place. Your correction is saved as a pending change and tracked through the next revision.</p>
    <form id="tkCorrForm">
      <div style="margin-bottom:10px">
        <label class="tk-label" for="tkCorrVal">Corrected Value</label>
        <input class="tk-input" id="tkCorrVal" name="corrected_value" type="text" style="width:100%" required placeholder="e.g. 2650 sq ft or 3 in closed cell">
      </div>
      <div style="margin-bottom:10px">
        <label class="tk-label" for="tkCorrReason">Reason</label>
        <input class="tk-input" id="tkCorrReason" name="error_reason" type="text" style="width:100%" required placeholder="e.g. wall height is 12 ft on sheet A3">
      </div>
      <div style="margin-bottom:14px">
        <label class="tk-label" for="tkCorrNote">Note (optional)</label>
        <textarea class="tk-textarea" id="tkCorrNote" name="note"></textarea>
      </div>
      <div class="tk-toolbar-group">
        <button type="submit" class="tk-btn tk-btn--primary">Submit Correction</button>
        <button type="button" class="tk-btn tk-btn--outline" data-close-modal>Cancel</button>
      </div>
    </form>
  `);
  const form = document.getElementById('tkCorrForm');
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    try {
      await postFeedback(state.job, {
        item_id: itemId,
        node_id: nodeId || null,
        aspect_group: aspectGroup || 'qty',
        aspect_kind: aspectKind || 'other',
        corrected_value: form.querySelector('[name="corrected_value"]').value.trim(),
        error_reason: form.querySelector('[name="error_reason"]').value.trim(),
        note: form.querySelector('[name="note"]').value.trim(),
        via: 'touch',
        revision_hash: (state.detail && state.detail.revision_hash) || (state.pub && state.pub.revision_hash),
      });
      closeModal();
      await selectJob(state.job, state.rev, 'questions');
    } catch (err) {
      closeModal();
      handleError(err);
    }
  });
}

function closeMobileRail() {
  const rail = document.getElementById('tkRail');
  const scrim = document.getElementById('tkScrim');
  const btn = document.getElementById('tkMenuToggle');
  if (rail) rail.classList.remove('is-open');
  if (scrim) scrim.hidden = true;
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

function renderAll() {
  renderTopBar();
  renderBanners();
  renderNav();
  renderMain();
}

function wireShell() {
  document.getElementById('tkJobSelect').addEventListener('change', (ev) => {
    const val = ev.target.value;
    if (!val) { state.job = null; state.pub = null; state.detail = null; setView('jobs'); }
    else selectJob(val, null, state.view === 'jobs' ? 'overview' : state.view);
  });

  document.getElementById('tkRevSelect').addEventListener('change', (ev) => {
    if (state.job && ev.target.value) selectJob(state.job, ev.target.value, state.view);
  });

  document.getElementById('tkThemeToggle').addEventListener('click', () => {
    applyTheme(state.theme === 'dark' ? 'light' : 'dark');
    persistViewState();
  });

  document.getElementById('tkTvToggle').addEventListener('click', () => {
    applyTvMode(!state.tvMode);
    persistViewState();
    renderAll();
  });

  document.getElementById('tkNewBtn').addEventListener('click', () => setView('new'));

  document.getElementById('tkCollapseNav').addEventListener('click', () => {
    state.navCollapsed = !state.navCollapsed;
    document.getElementById('tkApp').setAttribute('data-nav-collapsed', state.navCollapsed ? '1' : '0');
    document.getElementById('tkCollapseNav').textContent = state.navCollapsed ? 'Expand' : 'Collapse menu';
    persistViewState();
  });

  document.getElementById('tkMenuToggle').addEventListener('click', () => {
    const rail = document.getElementById('tkRail');
    const scrim = document.getElementById('tkScrim');
    const open = !rail.classList.contains('is-open');
    rail.classList.toggle('is-open', open);
    scrim.hidden = !open;
    document.getElementById('tkMenuToggle').setAttribute('aria-expanded', open ? 'true' : 'false');
  });
  document.getElementById('tkScrim').addEventListener('click', closeMobileRail);

  document.getElementById('tkModalBackdrop').addEventListener('click', (ev) => {
    if (ev.target.id === 'tkModalBackdrop') closeModal();
  });

  // Jambot Corner Character drawer
  const fab = document.getElementById('tkJambotFab');
  const panel = document.getElementById('tkJambotPanel');
  const closeBtn = document.getElementById('tkJambotClose');
  const toggleJambot = (open) => {
    panel.hidden = !open;
    fab.setAttribute('aria-expanded', open ? 'true' : 'false');
  };
  fab.addEventListener('click', () => toggleJambot(panel.hidden));
  closeBtn.addEventListener('click', () => toggleJambot(false));
  panel.querySelectorAll('[data-jb-act]').forEach((b) => {
    b.addEventListener('click', () => {
      toggleJambot(false);
      if (b.dataset.jbAct === 'next-check' && state.job) setView('checklist');
      else if (b.dataset.jbAct === 'open-plans' && state.job) setView('plans');
      else if (b.dataset.jbAct === 'refresh') { if (state.job) selectJob(state.job, state.rev, state.view); else init(); }
    });
  });

  // TV mode keyboard arrows
  window.addEventListener('keydown', (ev) => {
    if (!state.tvMode || state.view !== 'checklist') return;
    if (ev.key === 'ArrowRight') { state.tvCheckIdx += 1; renderMain(); }
    if (ev.key === 'ArrowLeft') { state.tvCheckIdx = Math.max(0, state.tvCheckIdx - 1); renderMain(); }
  });

  window.addEventListener('online', () => { state.offline = false; renderBanners(); });
  window.addEventListener('offline', () => { state.offline = true; renderBanners(); });
}

const controller = {
  state,
  selectJob,
  setView,
  openProofModal,
  refreshJobState,
  refreshProposal,
  reloadActiveJob: () => (state.job ? selectJob(state.job, state.rev, state.view) : Promise.resolve()),
  focusLine(anchorOrId) {
    state.selectedItemId = anchorOrId;
    setView('items');
    requestAnimationFrame(() => {
      const el = document.getElementById(anchorOrId);
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
  },
  snapshot() {
    return {
      tenant: state.tenant,
      probation: state.probation,
      is_admin: state.isAdmin,
      readonly: isReadOnly(),
      job: state.job,
      rev: state.rev,
      revision_hash: (state.detail && state.detail.revision_hash) || null,
      view: state.view,
      theme: state.theme,
      tv_mode: state.tvMode,
      selected_item_id: state.selectedItemId,
      actions: ACTION_REGISTRY,
    };
  },
  recordLastAction(action, ok, error) {
    state.lastAction = { action, ok, error };
    const el = document.getElementById('tkJambotLastAction');
    if (el) {
      el.hidden = false;
      el.textContent = `Last assistant action: ${action} (${ok ? 'ok' : error || 'refused'})`;
    }
  },
};

async function init() {
  try {
    // Load persisted theme / view-state from server (zero localStorage)
    const vs = await getViewState().catch(() => null);
    if (vs && vs.state && vs.state.ui) {
      if (vs.state.ui.theme) applyTheme(vs.state.ui.theme);
      if (vs.state.ui.navCollapsed) {
        state.navCollapsed = true;
        document.getElementById('tkApp').setAttribute('data-nav-collapsed', '1');
      }
    }
    if (vs && vs.state && vs.state.tv_mode) applyTvMode(true);

    await loadIndex();
    const params = new URLSearchParams(window.location.search);
    const qJob = params.get('job');
    const qRev = params.get('rev');
    const qView = params.get('view');

    if (qJob && state.jobs.some((j) => j.job === qJob)) {
      await selectJob(qJob, qRev, qView || 'overview');
    } else if (qJob) {
      await selectJob(qJob, qRev, qView || 'overview');
    } else if (state.jobs.length && qView !== 'jobs') {
      const preferred = state.jobs.find((j) => j.status === 'needs_review') || state.jobs.find((j) => j.rev) || state.jobs[0];
      await selectJob(preferred.job, null, qView || 'overview');
    } else {
      state.view = qView || 'jobs';
      renderAll();
    }
  } catch (err) {
    handleError(err);
  }
}

wireShell();
installVerbListener(controller);
globalThis.__TAKEOFF_APP__ = controller;
init();

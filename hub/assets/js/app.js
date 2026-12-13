/* ==========================================================================
   app.js — boot, shell rendering, hash router.
   The rail, drawer and tab bar are all GENERATED from nav.js. There is exactly
   one menu definition and one mount point.
   ========================================================================== */

import { NAV, NAV_GROUPS, TABS, resolve, setTools } from './nav.js';
import * as api from './api.js';
import { icon, esc } from './ui.js';
import { initTheme, syncControls } from './theme.js';
import { VIEWS } from './views/index.js';
import { isAdminHost, adminView, adminShell, loadAdminFeed } from './views/fleet.js';
import { buildSearchIndex, filterSearchItems } from './search.js';

// jamdash.jam-bot.com shows the REAL client list (views/fleet.js); every other host is unchanged.
const ADMIN = !api.isLive && isAdminHost();

const $ = s => document.querySelector(s);
const railNav = $('#railNav'), viewEl = $('#view'), tabbar = $('#tabbar');
const crumbsEl = $('#topbarBreadcrumbs');
let badges = {};
// Strictly in-memory nav expand/collapse state (zero browser storage)
const collapsedGroups = new Set();
const expandedSections = new Set();

/* ---------- rail (grouped, collapsible, cobalt active state) ---------- */
function renderRail(activeSection, activePath) {
  const byGroup = new Map(NAV_GROUPS.map(g => [g.id, []]));
  for (const s of NAV) {
    const gid = s.group && byGroup.has(s.group) ? s.group : 'tools';
    byGroup.get(gid).push(s);
  }
  const activeGroup = activeSection.group && byGroup.has(activeSection.group) ? activeSection.group : null;
  if (activeGroup) collapsedGroups.delete(activeGroup);

  railNav.innerHTML = NAV_GROUPS.map(g => {
    const secs = byGroup.get(g.id) || [];
    if (!secs.length) return '';
    const isCollapsed = collapsedGroups.has(g.id);
    const itemsHtml = secs.map(s => {
      const isActive = s.id === activeSection.id;
      const multi = s.pages.length > 1;
      const isOpen = multi && (isActive || expandedSections.has(s.id));
      const count = s.badge ? badges[s.badge] : null;
      const head = `<div class="navitem">
        <a class="navlink${isActive && !multi ? ' is-active' : ''}${isActive && multi ? ' is-active-sec' : ''}${isOpen ? ' is-open' : ''}"
          href="#/${s.id}" data-section="${s.id}">
          ${icon(s.icon)}<span class="navlink__label">${esc(s.label)}</span>
          ${count ? `<span class="navlink__badge">${esc(count)}</span>` : ''}
        </a>
        ${multi ? `<button type="button" class="navlink__toggle${isOpen ? ' is-open' : ''}" data-section-toggle="${s.id}" aria-label="Toggle ${esc(s.label)} pages" aria-expanded="${isOpen}"><span class="material-symbols-outlined">expand_more</span></button>` : ''}
      </div>`;
      const sub = multi ? `<div class="subnav${isOpen ? ' is-open' : ''}">
          ${s.pages.map(p => {
            const path = p.id ? `${s.id}/${p.id}` : s.id;
            return `<a class="sublink${path === activePath ? ' is-active' : ''}" href="#/${path}">
              <span class="sublink__dot"></span>${esc(p.label)}</a>`;
          }).join('')}
        </div>` : '';
      return `<div class="navgroup">${head}${sub}</div>`;
    }).join('');
    return `<div class="rail__group${isCollapsed ? ' is-collapsed' : ''}" data-nav-group="${g.id}">
      <button type="button" class="rail__group-head" data-nav-group-toggle="${g.id}" aria-expanded="${!isCollapsed}">
        <span>${esc(g.label)}</span>
        <span class="material-symbols-outlined rail__group-chev">expand_more</span>
      </button>
      <div class="rail__group-body">${itemsHtml}</div>
    </div>`;
  }).join('');
}

function renderBreadcrumbs(r) {
  if (!crumbsEl) return;
  const parts = [{ label: 'Home', href: '#/home', current: r.section.id === 'home' }];
  if (r.section.id !== 'home') {
    const isSub = Boolean(r.page && r.page.id);
    parts.push({ label: r.section.label, href: `#/${r.section.id}`, current: !isSub });
    if (isSub) {
      parts.push({ label: r.page.label, href: `#/${r.path}`, current: true });
    }
  }
  crumbsEl.innerHTML = parts.map((p, idx) => {
    const sep = idx > 0 ? `<span class="topbar__crumb-sep" aria-hidden="true">›</span>` : '';
    if (p.current) return `${sep}<span class="topbar__crumb is-current" aria-current="page">${esc(p.label)}</span>`;
    return `${sep}<a class="topbar__crumb" href="${esc(p.href)}">${esc(p.label)}</a>`;
  }).join('');
}

function renderTabs(activeSection) {
  tabbar.innerHTML = [...TABS, { id: 'account', label: 'More', icon: 'more_horiz' }]
    .map(s => `<a href="#/${s.id}" class="${s.id === activeSection.id ? 'is-active' : ''}">
      ${icon(s.icon)}<span>${esc(s.label)}</span></a>`).join('');
}

/* ---------- drawer ---------- */
const rail = $('#rail'), scrim = $('#scrim'), menuBtn = $('#menuBtn');
const closeDrawer = () => {
  rail.classList.remove('is-open');
  scrim.classList.remove('is-open');
  if (menuBtn) menuBtn.setAttribute('aria-expanded', 'false');
};
menuBtn?.addEventListener('click', () => {
  const open = rail.classList.toggle('is-open');
  scrim.classList.toggle('is-open', open);
  menuBtn.setAttribute('aria-expanded', String(open));
});
scrim.addEventListener('click', closeDrawer);

railNav.addEventListener('click', e => {
  const gBtn = e.target.closest('[data-nav-group-toggle]');
  if (gBtn) {
    e.preventDefault();
    const gid = gBtn.dataset.navGroupToggle;
    if (collapsedGroups.has(gid)) collapsedGroups.delete(gid); else collapsedGroups.add(gid);
    const r = resolve(location.hash);
    renderRail(r.section, r.path);
    return;
  }
  const sBtn = e.target.closest('[data-section-toggle]');
  if (sBtn) {
    e.preventDefault();
    const sid = sBtn.dataset.sectionToggle;
    if (expandedSections.has(sid)) expandedSections.delete(sid); else expandedSections.add(sid);
    const r = resolve(location.hash);
    renderRail(r.section, r.path);
  }
});

/* ---------- router ---------- */
async function route() {
  const r = resolve(location.hash);
  renderRail(r.section, r.path);
  renderBreadcrumbs(r);
  renderTabs(r.section);
  closeDrawer();

  const render = ADMIN ? adminView : VIEWS[r.view];
  if (!render) {
    viewEl.innerHTML = `<div class="card"><div class="empty">
      ${icon('construction')}<div class="empty__title">This screen isn't drawn yet</div>
      <div class="empty__note">${esc(r.page.label)} is in the menu so the structure is visible,
      but its layout hasn't been built.</div></div></div>`;
    return;
  }

  viewEl.dataset.ready = '0';   // hydration signal for tests/tools: '1' once this route's view has finished rendering
  viewEl.dataset.route = r.path;
  // Loading state is a first-class state — never a blank frame.
  viewEl.innerHTML = `<div class="card"><div class="empty">${icon('hourglass_top')}
    <div class="empty__title">Loading ${esc(r.page.label)}…</div></div></div>`;

  try {
    viewEl.innerHTML = await render({ api, section: r.section, page: r.page, path: r.path, hash: location.hash });
  } catch (err) {
    // A view that throws shows an honest failure, not a white screen.
    viewEl.innerHTML = `<div class="card"><div class="empty">${icon('error')}
      <div class="empty__title">This screen couldn't load</div>
      <div class="empty__note">${esc(err.message || err)}</div></div></div>`;
    console.error('[jamdash] view failed:', r.view, err);
  }
  document.querySelector('.main').scrollTo?.(0, 0);
  window.scrollTo(0, 0);
  syncControls();
  viewEl.dataset.ready = '1';
}

/* lead outcome buttons (live only): Booked / Junk / No answer saved on the server; tapping the chosen one again clears
   a mis-click. The buttons show what the server answered, never what was merely tapped. */
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-outcome]');
  if (!b) return;
  e.preventDefault();
  const wrap = b.closest('[data-lead]');
  if (!wrap || !api.isLive) return;
  const outcome = b.classList.contains('is-picked') ? null : b.dataset.outcome;
  const btns = [...wrap.querySelectorAll('button')];
  btns.forEach(x => { x.disabled = true; });
  const r = await api.markLeadOutcome(Number(wrap.dataset.lead), outcome);
  btns.forEach(x => { x.disabled = false; });
  wrap.querySelector('.outcomemsg')?.remove();
  if (!r.ok) { wrap.insertAdjacentHTML('beforeend', `<span class="outcomemsg" role="alert">Not saved: ${esc(r.error)}</span>`); return; }
  btns.forEach(x => { const on = x.dataset.outcome === r.outcome; x.classList.toggle('is-picked', on); x.setAttribute('aria-pressed', String(on)); });
});

/* Connector Card:
   - Generic request button ([data-cc-request]): POST /api/connect/v1/connectors/<id>/request -> structured task to this business's own agent.
   - Provider URL link ([data-cc-connect][data-cc-mode="url"]): native external link, do not preventDefault.
   - Invite card ([data-cc-connect]): toggles .cc__steps; [data-cc-sent] POSTs /invite-sent. */
document.addEventListener('click', async e => {
  const reqBtn = e.target.closest('[data-cc-request]');
  if (reqBtn) {
    e.preventDefault();
    if (!api.isLive) return;
    const card = reqBtn.closest('.cc');
    const msg = card?.querySelector('.cc__msg');
    const id = reqBtn.dataset.ccRequest;
    const title = card?.querySelector('.cc__title')?.textContent?.trim() || id;
    reqBtn.disabled = true;
    if (msg) msg.textContent = 'Sending request to your assistant…';
    let r = await api.requestConnect(id);
    if (!r.ok && r.status === 404) {
      r = await api.sendHubAsk(`Please help me connect ${title} in my JamBot Hub.`, 'account.platforms');
    }
    reqBtn.disabled = false;
    if (msg) msg.textContent = r.ok
      ? `Sent to your assistant — they will help you connect ${title}.`
      : `Not sent: ${r.error}`;
    return;
  }
  const c = e.target.closest('[data-cc-connect]');
  if (c) {
    if (c.dataset.ccMode === 'url') return; // let browser open server-supplied https connect_url
    e.preventDefault();
    c.closest('.cc')?.querySelector('.cc__steps')?.toggleAttribute('hidden');
    return;
  }
  const b = e.target.closest('[data-cc-sent]');
  if (!b || !api.isLive) return;
  e.preventDefault();
  const msg = b.closest('.cc__steps')?.querySelector('.cc__msg');
  const id = b.dataset.ccSent;
  b.disabled = true;
  let r = await api.inviteSent(id);
  // If /connect/v1/connectors/<id>/invite-sent is not deployed yet (404), route through the live tenant-scoped hub-ask endpoint.
  if (!r.ok && r.status === 404) {
    const title = b.closest('.cc')?.querySelector('.cc__title')?.textContent?.trim() || id;
    r = await api.sendHubAsk(`I sent the invite to connect ${title}. Please accept it and confirm once connected.`, 'account.platforms');
  }
  b.disabled = false;
  if (msg) msg.textContent = r.ok ? 'Thanks. Your assistant has been told and will confirm here once it connects.' : `Not sent: ${r.error}`;
});

/* Pack switch-on request (e.g. Ads hub): sends a request to THIS business's own agent; NEVER auto-enables. */
document.addEventListener('click', async e => {
  const btn = e.target.closest('[data-pack-request]');
  if (!btn || !api.isLive) return;
  e.preventDefault();
  const pack = btn.dataset.packRequest;
  if (!/^[a-z0-9_-]{1,32}$/.test(String(pack || ''))) return;
  const view = btn.dataset.packView || 'ads.requests';
  const msg = btn.closest('.cc')?.querySelector('.cc__msg');
  btn.disabled = true;
  if (msg) msg.textContent = 'Sending request to your assistant…';
  const prompt = pack === 'ads'
    ? 'Please turn on the Ads hub (pack:ads) for my business and confirm once it is ready.'
    : `Please turn on the ${pack} pack for my business and confirm once it is ready.`;
  const r = await api.sendHubAsk(prompt, view);
  btn.disabled = false;
  if (msg) msg.textContent = r.ok
    ? (r.delivered === true
        ? 'Sent to your assistant — they will turn on the Ads hub and confirm here.'
        : (r.message || 'Your request is saved; we could not confirm delivery to your assistant yet.'))
    : `Not sent: ${r.error}`;
});

/* Hub Ask form (live mode): submits directly to POST /api/biz/v1/hub-ask with honest delivery feedback. */
document.addEventListener('click', e => {
  const fillBtn = e.target.closest('[data-hub-ask-fill]');
  if (!fillBtn) return;
  e.preventDefault();
  const ta = document.querySelector('[data-hub-ask-form] textarea[name="text"]');
  if (ta) { ta.value = fillBtn.dataset.hubAskFill || ''; ta.focus(); }
});
document.addEventListener('submit', async e => {
  const form = e.target.closest('[data-hub-ask-form]');
  if (!form || !api.isLive) return;
  e.preventDefault();
  const ta = form.querySelector('textarea[name="text"]');
  const btnEl = form.querySelector('button[type="submit"]');
  const statusEl = form.querySelector('.ask-status');
  const text = ta ? ta.value : '';
  const view = form.dataset.hubAskView || 'ask.chat';
  if (btnEl) btnEl.disabled = true;
  if (statusEl) { statusEl.className = 'ask-status'; statusEl.textContent = 'Sending to your agent…'; }
  const r = await api.sendHubAsk(text, view);
  if (btnEl) btnEl.disabled = false;
  if (r.ok) {
    if (ta) ta.value = '';
    if (statusEl) {
      statusEl.className = `ask-status ${r.delivered === true ? 'ask-status--ok' : 'ask-status--warn'}`;
      statusEl.textContent = r.delivered === true
        ? 'Sent! Your agent received your request and will reply directly.'
        : r.message;
    }
  } else if (statusEl) {
    statusEl.className = 'ask-status ask-status--err';
    statusEl.textContent = `Could not send: ${r.error}`;
  }
});

/* Brand Course confirm (live only): POST /social-api/api/course/confirm via owner's Clerk session.
   NEVER optimistic: UI marks confirmed ONLY after server returns HTTP 200; 401/403 renders "sign in again". */
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-course-confirm]');
  if (!b) return;
  e.preventDefault();
  const wrap = b.closest('.course-confirm-wrap');
  const statusEl = wrap ? wrap.querySelector('.course-confirm-status') : null;
  if (!api.isLive) {
    if (statusEl) {
      statusEl.className = 'course-confirm-status course-confirm-status--warn';
      statusEl.textContent = 'Demo preview — confirmations save only on a live business hub';
    }
    return;
  }
  const itemId = b.dataset.courseConfirm;
  if (!itemId || b.dataset.confirmed === '1') return;
  const origHtml = b.innerHTML;
  b.disabled = true;
  if (statusEl) {
    statusEl.className = 'course-confirm-status';
    statusEl.textContent = 'Saving…';
  }
  const r = await api.confirmCourseItem(itemId);
  if (r.ok) {
    b.dataset.confirmed = '1';
    b.setAttribute('aria-pressed', 'true');
    b.classList.remove('btn--primary');
    b.classList.add('btn--ghost', 'is-confirmed');
    const doneLabel = r.item_status === 'done' ? 'Confirmed' : 'Sent for verification';
    b.innerHTML = `${icon('check_circle')}${esc(doneLabel)}`;
    if (statusEl) {
      statusEl.className = 'course-confirm-status course-confirm-status--ok';
      statusEl.textContent = r.item_status === 'done' ? 'Confirmed on server.' : 'Saved — verification queued.';
    }
    const row = b.closest('.course-item');
    if (row) {
      row.dataset.itemStatus = r.item_status;
      const stEl = row.querySelector('.course-item__status');
      if (stEl) {
        const cls = r.item_status === 'done' ? 'pill--ok' : 'pill--info';
        const txt = r.item_status === 'done' ? 'Done' : 'Checking';
        stEl.innerHTML = `<span class="pill ${cls}">${txt}</span>`;
      }
    }
    return;
  }
  b.disabled = false;
  b.innerHTML = origHtml;
  b.removeAttribute('data-confirmed');
  b.setAttribute('aria-pressed', 'false');
  if (statusEl) {
    statusEl.className = 'course-confirm-status course-confirm-status--err';
    statusEl.textContent = (r.status === 401 || r.status === 403 || r.authError)
      ? 'sign in again'
      : `Could not confirm: ${r.error}`;
  }
});

/* Brand Course artifact viewer (live only): GET /social-api/api/course/artifact */
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-course-artifact]');
  if (!b) return;
  e.preventDefault();
  const wrap = b.closest('.artifact-wrap') || b.parentElement;
  if (!wrap) return;
  const existing = wrap.querySelector('.artifact-viewer');
  if (existing) { existing.remove(); return; }
  const src = b.dataset.courseArtifact;
  const viewer = document.createElement('div');
  viewer.className = 'artifact-viewer';
  if (!api.isLive) {
    viewer.textContent = `Artifact preview (${src}) is available on a live business hub.`;
    wrap.appendChild(viewer);
    return;
  }
  viewer.textContent = 'Loading artifact…';
  wrap.appendChild(viewer);
  const r = await api.getCourseArtifact(src);
  if (!r.ok) {
    viewer.className = 'artifact-viewer artifact-viewer--err';
    viewer.textContent = (r.status === 401 || r.status === 403 || r.authError)
      ? 'sign in again'
      : `Could not load artifact: ${r.error}`;
    return;
  }
  const a = r.artifact || {};
  if (a.kind === 'text' && a.content) {
    viewer.innerHTML = `<div class="artifact-viewer__head"><strong>${esc(a.name || src)}</strong>${a.web_path ? ` <a href="${esc(a.web_path)}" target="_blank" rel="noopener noreferrer">Open file ↗</a>` : ''}</div><pre class="artifact-viewer__pre">${esc(a.content)}</pre>`;
  } else if (a.web_path) {
    viewer.innerHTML = `<a href="${esc(a.web_path)}" target="_blank" rel="noopener noreferrer">Open ${esc(a.name || src)} ↗</a>`;
  } else {
    viewer.textContent = `${a.name || src} (${a.kind || 'file'})`;
  }
});

/* demo-only affordance: the approve buttons acknowledge, so the flow reads as
   real without pretending to write anywhere. */
document.addEventListener('click', e => {
  const b = e.target.closest('[data-act]');
  if (!b) return;
  e.preventDefault();
  if (api.isLive) {
    // live Hub: nothing here writes yet, so a button must not pretend it did
    b.title = 'Not available here yet — ask your agent';
    if (!b.dataset.liveNote) {
      b.dataset.liveNote = '1';
      b.insertAdjacentHTML('afterend', `<span class="muted" style="font-size:12.5px;margin-left:8px">Not available here yet — ask your agent</span>`);
    }
    return;
  }
  if (b.dataset.act === 'add-appt') {
    // small icon-only button — swap the icon, no label text fits in it
    b.innerHTML = icon('check');
    b.title = 'Added — demo only';
    b.disabled = true;
    return;
  }
  const label = b.dataset.act === 'approve' ? 'Approved'
              : b.dataset.act === 'changes' ? 'Changes requested' : 'Opened';
  b.innerHTML = `${icon('check')}${label} — demo only`;
  b.classList.add('btn--ghost');
  b.disabled = true;
});

window.addEventListener('hashchange', route);

/* Get Found: multi-domain switcher (live only, strictly among THIS tenant's own domains; in-memory only) */
document.addEventListener('change', e => {
  const sel = e.target.closest('[data-seo-domain-select]');
  if (!sel || !api.isLive) return;
  if (api.setSelectedDomain(sel.value)) route();
});

/* Get Found > Rankings: live client-side filterbar + search box (zero browser storage) */
function applyRankingsFilter() {
  const tbl = document.getElementById('rankingsTable');
  if (!tbl) return;
  const activeBtn = document.querySelector('[data-filter-group="rankings"] .chip.is-active');
  const mode = activeBtn ? (activeBtn.dataset.rankingsFilter || 'all') : 'all';
  const searchEl = document.querySelector('[data-rankings-search]');
  const q = searchEl ? searchEl.value.trim().toLowerCase() : '';
  for (const tr of tbl.querySelectorAll('tbody tr')) {
    const pos = tr.dataset.pos !== '' ? Number(tr.dataset.pos) : null;
    const chg = tr.dataset.change !== '' ? Number(tr.dataset.change) : null;
    const kw = tr.dataset.kw || '';
    const pg = tr.dataset.page || '';
    let matchMode = true;
    if (mode === 'top3') matchMode = pos !== null && pos <= 3;
    else if (mode === 'page1') matchMode = pos !== null && pos <= 10;
    else if (mode === 'up') matchMode = chg !== null && chg > 0;
    else if (mode === 'down') matchMode = chg !== null && chg < 0;
    const matchText = !q || kw.includes(q) || pg.includes(q);
    tr.hidden = !(matchMode && matchText);
  }
}
document.addEventListener('click', e => {
  const chip = e.target.closest('[data-rankings-filter]');
  if (!chip) return;
  const group = chip.closest('[data-filter-group="rankings"]');
  if (group) {
    for (const b of group.querySelectorAll('.chip')) {
      const on = b === chip;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-pressed', String(on));
    }
  }
  applyRankingsFilter();
});
document.addEventListener('input', e => {
  if (e.target.closest('[data-rankings-search]')) applyRankingsFilter();
  if (e.target.closest('[data-articles-search]')) applyArticlesFilter();
  if (e.target.closest('[data-bv-search]')) applyBrandVisionEvidenceFilter();
});

/* Brand > Story & direction: 5-tab switcher + evidence tag/text filter (pure DOM, zero storage) */
function applyBrandVisionEvidenceFilter() {
  const list = document.getElementById('bvEvidenceList');
  if (!list) return;
  const activeChip = document.querySelector('[data-filter-group="bv-evidence"] .chip.is-active');
  const tag = activeChip ? (activeChip.dataset.filterVal || 'all') : 'all';
  const searchEl = document.querySelector('[data-bv-search]');
  const q = searchEl ? searchEl.value.trim().toLowerCase() : '';
  for (const card of list.querySelectorAll('[data-bv-ev-row]')) {
    const rowTag = card.dataset.bvTag || '';
    const rowText = card.dataset.bvText || '';
    const matchTag = tag === 'all' || rowTag === tag;
    const matchText = !q || rowText.includes(q);
    card.hidden = !(matchTag && matchText);
  }
}

document.addEventListener('click', e => {
  const tabBtn = e.target.closest('[data-bv-tab]');
  if (tabBtn) {
    const root = tabBtn.closest('[data-bv-root]');
    if (!root) return;
    const target = tabBtn.dataset.bvTab;
    for (const b of root.querySelectorAll('[data-bv-tab]')) {
      const on = b === tabBtn;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-selected', String(on));
    }
    for (const p of root.querySelectorAll('[data-bv-panel]')) {
      p.hidden = p.dataset.bvPanel !== target;
    }
    return;
  }
  const evChip = e.target.closest('[data-filter-group="bv-evidence"] .chip');
  if (evChip) {
    const group = evChip.closest('[data-filter-group="bv-evidence"]');
    if (group) {
      for (const b of group.querySelectorAll('.chip')) {
        const on = b === evChip;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-pressed', String(on));
      }
    }
    applyBrandVisionEvidenceFilter();
  }
});

/* Content > Articles: client-side filterbar + search + escaped Article Preview Drawer (zero storage) */
function applyArticlesFilter() {
  const tbl = document.getElementById('articlesTable');
  if (!tbl) return;
  const activeBtn = document.querySelector('[data-filter-group="articles"] .chip.is-active');
  const mode = activeBtn ? (activeBtn.dataset.articlesFilter || 'all') : 'all';
  const searchEl = document.querySelector('[data-articles-search]');
  const q = searchEl ? searchEl.value.trim().toLowerCase() : '';
  for (const tr of tbl.querySelectorAll('tbody tr')) {
    const bucket = tr.dataset.articleBucket || '';
    const title = tr.dataset.articleTitle || '';
    const cat = tr.dataset.articleCat || '';
    const matchMode = mode === 'all' || bucket === mode;
    const matchText = !q || title.includes(q) || cat.includes(q);
    tr.hidden = !(matchMode && matchText);
  }
}

function applyMediaFilter(mode) {
  const gridEl = document.getElementById('mediaGrid');
  if (!gridEl) return;
  for (const card of gridEl.querySelectorAll('.mediacard[data-media-cat]')) {
    const cat = card.dataset.mediaCat || '';
    card.hidden = !(mode === 'all' || cat === mode);
  }
}

document.addEventListener('click', async e => {
  const artChip = e.target.closest('[data-articles-filter]');
  if (artChip) {
    const group = artChip.closest('[data-filter-group="articles"]');
    if (group) {
      for (const b of group.querySelectorAll('.chip')) {
        const on = b === artChip;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-pressed', String(on));
      }
    }
    applyArticlesFilter();
    return;
  }

  const medChip = e.target.closest('[data-media-filter]');
  if (medChip) {
    const group = medChip.closest('[data-filter-group="media"]');
    if (group) {
      for (const b of group.querySelectorAll('.chip')) {
        const on = b === medChip;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-pressed', String(on));
      }
    }
    applyMediaFilter(medChip.dataset.mediaFilter || 'all');
    return;
  }

  const prevBtn = e.target.closest('[data-article-preview]');
  if (prevBtn) {
    e.preventDefault();
    const drawer = document.getElementById('articleDrawer');
    if (!drawer) return;
    const folder = prevBtn.dataset.folder || '';
    const slug = prevBtn.dataset.slug || '';
    drawer.hidden = false;
    drawer.innerHTML = `<div class="card article-drawer__card"><div class="article-drawer__head"><strong>Loading article…</strong><button type="button" class="iconbtn" data-article-drawer-close aria-label="Close preview">${icon('close')}</button></div></div>`;
    const r = await api.getWebsiteArticleDetail(folder, slug);
    if (!r.ok || !r.data) {
      drawer.innerHTML = `<div class="card article-drawer__card"><div class="article-drawer__head"><strong>Could not load article</strong><button type="button" class="iconbtn" data-article-drawer-close aria-label="Close preview">${icon('close')}</button></div><p class="muted">${esc(r.error || 'Unavailable right now')}</p></div>`;
      return;
    }
    const art = r.data.article || r.data;
    const title = art.title || slug;
    const bodyText = typeof art.content === 'string' ? art.content
      : (typeof art.markdown === 'string' ? art.markdown
      : (typeof art.body === 'string' ? art.body : 'No preview text returned.'));
    drawer.innerHTML = `<div class="card article-drawer__card">
      <div class="article-drawer__head">
        <div><strong>${esc(title)}</strong>${art.status ? ` <span class="pill pill--blue">${esc(art.status)}</span>` : ''}</div>
        <button type="button" class="iconbtn" data-article-drawer-close aria-label="Close preview">${icon('close')}</button>
      </div>
      <pre class="article-drawer__body">${esc(bodyText.slice(0, 6000))}</pre>
    </div>`;
    drawer.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    return;
  }

  if (e.target.closest('[data-article-drawer-close]')) {
    const drawer = document.getElementById('articleDrawer');
    if (drawer) drawer.hidden = true;
    return;
  }

  /* Takeoffs: client-side status filterbar + 409 refresh (strictly in-memory, zero storage) */
  const toChip = e.target.closest('[data-takeoffs-filter]');
  if (toChip) {
    const group = toChip.closest('[data-filter-group="takeoffs"]');
    if (group) {
      for (const b of group.querySelectorAll('.chip')) {
        const on = b === toChip;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-pressed', String(on));
      }
    }
    const mode = toChip.dataset.takeoffsFilter || 'all';
    const listEl = document.getElementById('takeoffsList');
    if (listEl) {
      for (const row of listEl.querySelectorAll('[data-takeoff-row]')) {
        row.hidden = !(mode === 'all' || row.dataset.takeoffBucket === mode);
      }
    }
    return;
  }

  if (e.target.closest('[data-takeoff-refresh]')) {
    e.preventDefault();
    api.clearCache();
    route();
    return;
  }
});

/* Takeoffs > New takeoff: client validation (N3 caps/extensions) + chunked submit (zero storage) */
const TAKEOFF_ALLOWED_EXT = new Set(['pdf', 'png', 'jpg', 'jpeg']);
const TAKEOFF_MAX_FILE_BYTES = 500 * 1024 * 1024;

function validateTakeoffFiles(fileList) {
  const valid = [];
  const errors = [];
  for (const f of Array.from(fileList || [])) {
    const name = String(f.name || '');
    const parts = name.split('.');
    const ext = parts.length > 1 ? parts[parts.length - 1].toLowerCase() : '';
    if (ext === 'dwg' || ext === 'dxf') {
      errors.push(`${name}: We can't read DWG/DXF files directly yet — please export a PDF sheet set.`);
      continue;
    }
    if (parts.length > 2) {
      errors.push(`${name}: Double file extensions are not allowed. Rename to a single .pdf, .png, or .jpg extension.`);
      continue;
    }
    if (!TAKEOFF_ALLOWED_EXT.has(ext)) {
      errors.push(`${name}: Unsupported file type. Upload PDF, PNG, or JPG plan files.`);
      continue;
    }
    if (!f.size || f.size <= 0) {
      errors.push(`${name}: File is empty (0 bytes).`);
      continue;
    }
    if (f.size > TAKEOFF_MAX_FILE_BYTES) {
      errors.push(`${name}: This file is over our 500 MB limit — split the plan set into two PDFs (for example Architectural and Structural) and upload both.`);
      continue;
    }
    valid.push(f);
  }
  return { valid, errors };
}

document.addEventListener('change', e => {
  const inp = e.target.closest('[data-takeoff-new-form] input[type="file"]');
  if (!inp) return;
  const form = inp.closest('[data-takeoff-new-form]');
  const listEl = form?.querySelector('[data-takeoff-filelist]');
  const submitBtn = form?.querySelector('[data-takeoff-submit]');
  const statusEl = form?.querySelector('[data-takeoff-form-status]');
  const { valid, errors } = validateTakeoffFiles(inp.files);
  if (listEl) {
    const items = [
      ...valid.map(f => `<div class="takeoff-fileitem takeoff-fileitem--ok">${icon('description')}<span>${esc(f.name)} (${Math.max(1, Math.round(f.size / 1024))} KB)</span></div>`),
      ...errors.map(msg => `<div class="takeoff-fileitem takeoff-fileitem--err">${icon('error')}<span>${esc(msg)}</span></div>`)
    ];
    listEl.innerHTML = items.join('');
  }
  if (submitBtn) submitBtn.disabled = valid.length === 0 || errors.length > 0;
  if (statusEl) statusEl.textContent = '';
});

document.addEventListener('submit', async e => {
  const form = e.target.closest('[data-takeoff-new-form]');
  if (!form) return;
  e.preventDefault();
  const titleEl = form.querySelector('input[name="title"]');
  const notesEl = form.querySelector('textarea[name="owner_words"]');
  const fileEl = form.querySelector('input[type="file"]');
  const submitBtn = form.querySelector('[data-takeoff-submit]');
  const statusEl = form.querySelector('[data-takeoff-form-status]');
  const title = (titleEl ? titleEl.value : '').trim();
  const notes = (notesEl ? notesEl.value : '').trim();
  const { valid, errors } = validateTakeoffFiles(fileEl ? fileEl.files : []);

  if (!title) {
    if (statusEl) statusEl.textContent = 'Enter a job name first.';
    return;
  }
  if (!valid.length || errors.length) {
    if (statusEl) statusEl.textContent = errors[0] || 'Attach at least one valid plan file (PDF, PNG, or JPG).';
    return;
  }
  if (!api.isLive) {
    if (statusEl) statusEl.textContent = 'Sample data — uploads submit only on your live business hub.';
    return;
  }

  if (submitBtn) submitBtn.disabled = true;
  if (statusEl) statusEl.textContent = 'Creating draft takeoff…';
  const created = await api.createTakeoffDraft(title, notes);
  if (!created.ok || !created.job) {
    if (submitBtn) submitBtn.disabled = false;
    if (statusEl) {
      statusEl.textContent = created.status === 404
        ? 'Plan upload is not active on this server yet — you can send your plans to your agent in Ask.'
        : `Could not create takeoff: ${created.error}`;
    }
    return;
  }
  for (let i = 0; i < valid.length; i++) {
    if (statusEl) statusEl.textContent = `Uploading ${valid[i].name} (${i + 1} of ${valid.length})…`;
    const up = await api.uploadTakeoffFile(created.job, valid[i]);
    if (!up.ok) {
      if (submitBtn) submitBtn.disabled = false;
      if (statusEl) statusEl.textContent = `Upload failed for ${valid[i].name}: ${up.error}`;
      return;
    }
  }
  if (statusEl) statusEl.textContent = 'Submitting takeoff…';
  const started = await api.startTakeoffJob(created.job, notes);
  if (submitBtn) submitBtn.disabled = false;
  if (!started.ok) {
    if (statusEl) statusEl.textContent = `Could not start takeoff: ${started.error}`;
    return;
  }
  const msg = started.data && started.data.next_step_plain
    ? started.data.next_step_plain
    : "Received — we'll start as soon as we can.";
  if (statusEl) statusEl.textContent = msg;
  const targetJob = (started.data && started.data.job) || created.job;
  if (api.validateTakeoffJobId(targetJob)) {
    location.hash = `#/takeoffs/${encodeURIComponent(targetJob)}`;
  }
});

/* ---------- Global Find-My-Stuff Search Palette (STRICTLY in-memory; ZERO storage/history) ---------- */
const cmdkEl = $('#searchPalette');
const cmdkInput = $('#cmdkInput');
const cmdkResults = $('#cmdkResults');
const cmdkStatus = $('#cmdkStatus');
let cmdkAllItems = [];
let cmdkFiltered = [];
let cmdkActiveIdx = 0;
let cmdkHydrating = null;
let cmdkHydrated = false;

function renderCmdkResults() {
  if (!cmdkResults) return;
  const q = cmdkInput ? cmdkInput.value : '';
  cmdkFiltered = filterSearchItems(cmdkAllItems, q, { limit: 28 });
  if (cmdkActiveIdx >= cmdkFiltered.length) cmdkActiveIdx = Math.max(0, cmdkFiltered.length - 1);
  if (!cmdkFiltered.length) {
    cmdkResults.innerHTML = `<div class="cmdk__empty">${icon('search_off')}<span>No matching pages or items for this business.</span></div>`;
    return;
  }
  let lastCat = null;
  cmdkResults.innerHTML = cmdkFiltered.map((it, idx) => {
    const hdr = it.category !== lastCat
      ? `<div class="cmdk__cat">${esc(it.category)}</div>`
      : '';
    lastCat = it.category;
    const active = idx === cmdkActiveIdx;
    return `${hdr}<button type="button" class="cmdk__item${active ? ' is-active' : ''}" role="option" aria-selected="${active}" data-cmdk-idx="${idx}" data-cmdk-href="${esc(it.href)}">
      <span class="cmdk__icon">${icon(it.icon)}</span>
      <span class="cmdk__text">
        <span class="cmdk__title">${esc(it.title)}</span>
        ${it.subtitle ? `<span class="cmdk__sub">${esc(it.subtitle)}</span>` : ''}
      </span>
      <span class="material-symbols-outlined cmdk__go">chevron_right</span>
    </button>`;
  }).join('');
}

async function hydrateCmdkData() {
  if (cmdkHydrated || cmdkHydrating) return cmdkHydrating;
  cmdkHydrating = (async () => {
    if (cmdkStatus) cmdkStatus.textContent = ADMIN ? 'Indexing fleet clients in memory…' : 'Indexing your workspace in memory…';
    if (ADMIN) {
      // Admin host (jamdash.jam-bot.com): NEVER fetch demo fixtures; index only real admin-data/clients.json + NAV.
      const d = await loadAdminFeed().catch(() => null);
      const data = d && Array.isArray(d.rows) ? { adminClients: d.rows } : {};
      cmdkAllItems = buildSearchIndex({ nav: NAV, data });
      cmdkHydrated = true;
      cmdkHydrating = null;
      if (cmdkStatus) cmdkStatus.textContent = `${cmdkAllItems.length} items ready`;
      if (cmdkEl && !cmdkEl.hidden) renderCmdkResults();
      return;
    }
    const data = {};
    const safeGet = async key => {
      try { const r = await api.get(key); return r.ok ? r.data : null; } catch (_) { return null; }
    };
    const [course, seoKeywords, seoReports, brandKit, leads, crm, sites, packs] = await Promise.all([
      safeGet('course.state'),
      safeGet('seo.keywords'),
      safeGet('seo.reports'),
      safeGet('brand.kit'),
      safeGet('leads.list'),
      safeGet('crm.pipeline'),
      api.isLive ? safeGet('website.sites') : Promise.resolve(null),
      api.isLive ? safeGet('biz.packs') : Promise.resolve(null)
    ]);
    if (course) data.course = course;
    if (seoKeywords) data.seoKeywords = seoKeywords;
    if (seoReports) data.seoReports = seoReports;
    if (brandKit) data.brandKit = brandKit;
    if (leads) data.leads = leads;
    if (crm) data.crm = crm;

    const folder = sites && Array.isArray(sites.sites) && sites.sites[0] ? sites.sites[0].folder : null;
    const followUps = [];
    if (api.isLive && folder) {
      followUps.push(api.getWebsiteArticles(folder).then(r => { if (r.ok && r.data) data.articles = r.data; }).catch(() => {}));
    }
    // Strictly gate /api/biz/v1/soc/* by biz.packs.social_enabled === true (ZERO /soc/* when OFF!)
    if (api.isLive && packs && packs.social_enabled === true) {
      followUps.push(safeGet('soc.posts').then(p => { if (p) data.socPosts = p; }));
    }
    if (followUps.length) await Promise.all(followUps);

    cmdkAllItems = buildSearchIndex({ nav: NAV, data });
    cmdkHydrated = true;
    cmdkHydrating = null;
    if (cmdkStatus) cmdkStatus.textContent = `${cmdkAllItems.length} items ready`;
    if (cmdkEl && !cmdkEl.hidden) renderCmdkResults();
  })();
  return cmdkHydrating;
}

function openSearchPalette() {
  if (!cmdkEl) return;
  closeDrawer();
  if (!cmdkAllItems.length) cmdkAllItems = buildSearchIndex({ nav: NAV, data: {} });
  cmdkEl.hidden = false;
  cmdkActiveIdx = 0;
  if (cmdkInput) {
    cmdkInput.value = '';
    cmdkInput.focus();
  }
  renderCmdkResults();
  hydrateCmdkData();
}

function closeSearchPalette() {
  if (!cmdkEl || cmdkEl.hidden) return;
  cmdkEl.hidden = true;
  if (cmdkInput) cmdkInput.value = '';
}

function selectCmdkItem(idx) {
  const it = cmdkFiltered[idx];
  if (!it) return;
  closeSearchPalette();
  if (it.external || /^https?:\/\//i.test(it.href)) {
    location.assign(it.href);
    return;
  }
  if (location.hash === it.href) route();
  else location.hash = it.href;
}

$('#topbarSearchTrigger')?.addEventListener('click', e => { e.preventDefault(); openSearchPalette(); });
$('#globalSearchInput')?.addEventListener('focus', () => openSearchPalette());
$('#mobileSearchBtn')?.addEventListener('click', e => { e.preventDefault(); openSearchPalette(); });

cmdkEl?.addEventListener('click', e => {
  if (e.target.closest('[data-cmdk-close]')) { closeSearchPalette(); return; }
  const btn = e.target.closest('[data-cmdk-idx]');
  if (btn) selectCmdkItem(Number(btn.dataset.cmdkIdx));
});

cmdkInput?.addEventListener('input', () => {
  cmdkActiveIdx = 0;
  renderCmdkResults();
});

document.addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && String(e.key || '').toLowerCase() === 'k') {
    e.preventDefault();
    if (cmdkEl && !cmdkEl.hidden) closeSearchPalette();
    else openSearchPalette();
    return;
  }
  if (!cmdkEl || cmdkEl.hidden) return;
  if (e.key === 'Escape') { e.preventDefault(); closeSearchPalette(); }
  else if (e.key === 'ArrowDown') {
    e.preventDefault();
    if (cmdkFiltered.length) {
      cmdkActiveIdx = (cmdkActiveIdx + 1) % cmdkFiltered.length;
      renderCmdkResults();
    }
  } else if (e.key === 'ArrowUp') {
    e.preventDefault();
    if (cmdkFiltered.length) {
      cmdkActiveIdx = (cmdkActiveIdx - 1 + cmdkFiltered.length) % cmdkFiltered.length;
      renderCmdkResults();
    }
  } else if (e.key === 'Enter') {
    e.preventDefault();
    selectCmdkItem(cmdkActiveIdx);
  }
});

/* live shell: the business's own name (company record) in the rail, workspace chip and avatar.
   Unknown name -> the address label, never the demo business. */
async function liveShell() {
  const prof = await api.get('business.profile');
  const name = prof.ok && prof.data.name ? prof.data.name : null;
  const label = name || api.tenant();
  $('#railTenant').textContent = label;
  const sel = $('#tenantSel');
  if (sel) { sel.innerHTML = `<option>${esc(label)}</option>`; sel.disabled = true; }
  const av = document.querySelector('.avatar');
  if (av) av.textContent = (prof.ok && prof.data.initials) || label.slice(0, 2).toUpperCase();
  document.title = `${label} — JamBot Hub`;
}

(async function boot() {
  initTheme();
  if (ADMIN) {
    // real client list: no demo business, no demo badge counts (badges stays {})
    document.documentElement.dataset.mode = 'admin';
    await adminShell().catch(() => {});
    if (!location.hash) location.hash = '#/home';
    await route();
    return;
  }
  if (api.isLive) {
    document.documentElement.dataset.mode = 'live';
    $('#railTenant').textContent = api.tenant();
    const sel = $('#tenantSel'); if (sel) { sel.innerHTML = `<option>${esc(api.tenant())}</option>`; sel.disabled = true; }
    const av = document.querySelector('.avatar'); if (av) av.textContent = '';
    const dot = document.querySelector('.iconbtn__dot'); if (dot) dot.remove();   // no unread feed behind it yet
  } else {
    $('#railTenant').textContent = 'demo workspace';
  }
  if (!location.hash) location.hash = '#/home';
  // badges: fixture returns the demo counts at once; live only shows a count a real feed measured
  const bp = api.badges().then(b => { badges = b; });
  if (api.isLive) { liveShell().catch(() => {}); }
  else await bp;
  if (api.isLive) { const t = await api.get('tools.pages'); if (t.ok) setTools(t.data.pages); }
  await route();
  if (api.isLive) { await bp.catch(() => {}); const r = resolve(location.hash); renderRail(r.section, r.path); }
})();

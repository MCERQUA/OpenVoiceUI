/* ==========================================================================
   app.js — boot, shell rendering, hash router.
   The rail, drawer and tab bar are all GENERATED from nav.js. There is exactly
   one menu definition and one mount point.
   ========================================================================== */

import { NAV, TABS, resolve, setTools } from './nav.js';
import * as api from './api.js';
import { icon, esc } from './ui.js';
import { VIEWS } from './views/index.js';

const $ = s => document.querySelector(s);
const railNav = $('#railNav'), viewEl = $('#view'), tabbar = $('#tabbar');
let badges = {};

/* ---------- rail ---------- */
function renderRail(activeSection, activePath) {
  railNav.innerHTML = NAV.map(s => {
    const isActive = s.id === activeSection.id;
    const multi = s.pages.length > 1;
    const count = s.badge ? badges[s.badge] : null;
    const head = `<a class="navlink${isActive && !multi ? ' is-active' : ''}${isActive && multi ? ' is-open' : ''}"
        href="#/${s.id}" data-section="${s.id}">
        ${icon(s.icon)}<span>${esc(s.label)}</span>
        ${count ? `<span class="navlink__badge">${esc(count)}</span>`
                : multi ? `<span class="material-symbols-outlined navlink__chev">expand_more</span>` : ''}
      </a>`;
    const sub = multi ? `<div class="subnav${isActive ? ' is-open' : ''}">
        ${s.pages.map(p => {
          const path = p.id ? `${s.id}/${p.id}` : s.id;
          return `<a class="sublink${path === activePath ? ' is-active' : ''}" href="#/${path}">
            <span class="sublink__dot"></span>${esc(p.label)}</a>`;
        }).join('')}
      </div>` : '';
    return `<div class="navgroup">${head}${sub}</div>`;
  }).join('');
}

function renderTabs(activeSection) {
  tabbar.innerHTML = [...TABS, { id: 'account', label: 'More', icon: 'more_horiz' }]
    .map(s => `<a href="#/${s.id}" class="${s.id === activeSection.id ? 'is-active' : ''}">
      ${icon(s.icon)}<span>${esc(s.label)}</span></a>`).join('');
}

/* ---------- drawer ---------- */
const rail = $('#rail'), scrim = $('#scrim');
const closeDrawer = () => { rail.classList.remove('is-open'); scrim.classList.remove('is-open'); };
$('#menuBtn').addEventListener('click', () => {
  rail.classList.toggle('is-open'); scrim.classList.toggle('is-open');
});
scrim.addEventListener('click', closeDrawer);

/* ---------- router ---------- */
async function route() {
  const r = resolve(location.hash);
  renderRail(r.section, r.path);
  renderTabs(r.section);
  closeDrawer();

  const render = VIEWS[r.view];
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
    viewEl.innerHTML = await render({ api, section: r.section, page: r.page });
  } catch (err) {
    // A view that throws shows an honest failure, not a white screen.
    viewEl.innerHTML = `<div class="card"><div class="empty">${icon('error')}
      <div class="empty__title">This screen couldn't load</div>
      <div class="empty__note">${esc(err.message || err)}</div></div></div>`;
    console.error('[jamdash] view failed:', r.view, err);
  }
  document.querySelector('.main').scrollTo?.(0, 0);
  window.scrollTo(0, 0);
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

/* Connector Card: Connect opens the steps; "I sent the invite" asks the server to tell this business's own agent. */
document.addEventListener('click', async e => {
  const c = e.target.closest('[data-cc-connect]');
  if (c) { e.preventDefault(); c.closest('.cc')?.querySelector('.cc__steps')?.toggleAttribute('hidden'); return; }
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

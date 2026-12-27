/* ==========================================================================
   app.js — boot, shell rendering, hash router.
   The rail, drawer and tab bar are all GENERATED from nav.js. There is exactly
   one menu definition and one mount point.
   ========================================================================== */

import { NAV, NAV_GROUPS, TABS, resolve, setTools, setBrandVisionVisible, arrange, frontPages, moreHtml } from './nav.js';
import * as api from './api.js';
import { showMoreNeeds, fillPublishWarning } from './views/home-live.js';
import { isDefaultVisibleTool } from './adapters.js';
import { icon, esc, tryAgain, signInFirst, sayOnce } from './ui.js';
import { leaveGuard, hasUnsaved, guardWheel, registerDraft } from './unsaved.js';
import { sendPlans, SENDING_QUESTION } from './takeoff-upload.js';
import { wireFilters } from './filters.js';
import { wireCalendar } from './calendar-sheet.js';
import { markNext, showMarked } from './mark.js';
import { initTheme, syncControls } from './theme.js';
import { VIEWS } from './views/index.js';
import { renderToolDetailPanel } from './views/tools.js';
import { isAdminHost, adminView, adminShell, loadAdminFeed } from './views/fleet.js';
import { isBrandVisionEnabledResponse, shouldProbeBrandVision } from './views/brand-vision.js';
import { buildSearchIndex, leadSearchNote, withLoadedLeads, filterSearchItems } from './search.js';
import { applyEmbedMode, buildFullHubUrl } from './embed.js';
import { loadHubExtensions } from './ext.js';
import { hydrateJbMounts } from './jb-mount.js';
import { wireCreate, ensureAddActions, applyPendingCompose, toast } from './create.js';
import { hydrateCompany } from './company.js';
import { wireLightbox } from './lightbox.js';
import { wireRecordSheets, openLead } from './record-sheets.js';
import { loadedLeads } from './views/lead-list.js';
import { uncap } from './show-more.js';
import { beforeFirstDraw, makeNavGuard } from './nav-seq.js';
import { closePostPopup } from './post-popup.js';

wireCreate();
wireLightbox();
wireRecordSheets();

// jamdash.jam-bot.com shows the REAL client list (views/fleet.js); every other host is unchanged.
const ADMIN = !api.isLive && isAdminHost();

const $ = s => document.querySelector(s);
const railNav = $('#railNav'), viewEl = $('#view'), tabbar = $('#tabbar');
const crumbsEl = $('#topbarBreadcrumbs');
const embedTitleEl = $('#embedTitle'), embedOpenFullEl = $('#embedOpenFull');
let embedState = { embedded: false, viaQuery: false, viaFrame: false, reason: 'none' };
let badges = {};
// Strictly in-memory nav expand/collapse state, hydrated/saved server-side via /api/biz/v1/takeoff/view-state (zero browser storage)
const collapsedGroups = new Set();
const expandedSections = new Set();
const collapsedSections = new Set();
let activeTakeoffJob = null;

function persistNavState() {
  if (!api.isLive || typeof api.saveTakeoffViewState !== 'function') return;
  const patch = {
    ui: {
      nav_expanded_sections: [...expandedSections],
      nav_collapsed_sections: [...collapsedSections]
    }
  };
  api.saveTakeoffViewState(patch).catch(() => {});
}

async function hydrateNavState() {
  if (!api.isLive || typeof api.getTakeoffViewState !== 'function') return;
  const r = await api.getTakeoffViewState().catch(() => null);
  const st = r && r.ok && r.state && typeof r.state === 'object' ? r.state : null;
  if (!st) return;
  const ui = st.ui && typeof st.ui === 'object' ? st.ui : st;
  if (Array.isArray(ui.nav_expanded_sections)) {
    for (const id of ui.nav_expanded_sections) {
      if (typeof id === 'string') { expandedSections.add(id); collapsedSections.delete(id); }
    }
  }
  if (Array.isArray(ui.nav_collapsed_sections)) {
    for (const id of ui.nav_collapsed_sections) {
      if (typeof id === 'string') { collapsedSections.add(id); expandedSections.delete(id); }
    }
  }
  if (typeof st.job === 'string' && st.job && !activeTakeoffJob) {   // a job opened meanwhile wins
    activeTakeoffJob = st.job;
  }
}

/* ---------- rail (grouped, collapsible, cobalt active state) ---------- */
function renderRail(activeSection, activePath) {
  const byGroup = new Map(NAV_GROUPS.map(g => [g.id, []]));
  for (const s of NAV) {
    const gid = s.group && byGroup.has(s.group) ? s.group : 'tools';
    byGroup.get(gid).push(s);
  }
  const activeGroup = activeSection.group && byGroup.has(activeSection.group) ? activeSection.group : null;
  if (activeGroup) collapsedGroups.delete(activeGroup);

  const moreOpen = Boolean(railNav.querySelector('.rail__more[open]'));
  railNav.innerHTML = NAV_GROUPS.map(g => {
    const secs = (byGroup.get(g.id) || []).filter(s => frontPages(s, activePath).length);
    if (!secs.length) return '';
    const isCollapsed = collapsedGroups.has(g.id);
    const itemsHtml = secs.map(s => {
      const visiblePages = frontPages(s, activePath);
      const first = visiblePages[0];
      const isActive = s.id === activeSection.id;
      const multi = visiblePages.length > 1;
      const isOpen = multi && (isActive ? !collapsedSections.has(s.id) : expandedSections.has(s.id));
      const count = s.badge ? badges[s.badge] : null;
      const head = `<div class="navitem">
        <a class="navlink${isActive && !multi ? ' is-active' : ''}${isActive && multi ? ' is-active-sec' : ''}${isOpen ? ' is-open' : ''}"
          href="#/${first.id && first.later !== true ? `${s.id}/${first.id}` : s.id}" data-section="${s.id}">
          ${icon(s.icon)}<span class="navlink__label">${esc(s.label)}</span>
          ${count ? `<span class="navlink__badge">${esc(count)}</span>` : ''}
        </a>
        ${multi ? `<button type="button" class="navlink__toggle${isOpen ? ' is-open' : ''}" data-section-toggle="${s.id}" aria-label="Toggle ${esc(s.label)} pages" aria-expanded="${isOpen}"><span class="material-symbols-outlined">expand_more</span></button>` : ''}
      </div>`;
      const sub = multi ? `<div class="subnav${isOpen ? ' is-open' : ''}">
          ${visiblePages.map(p => {
            const path = p.id ? `${s.id}/${p.id}` : s.id;
            let effActive = activePath;
            if (s.id === 'takeoffs' && activePath.startsWith('takeoffs/')) {
              const segs = activePath.split('/');
              const TABS_SET = new Set(['measurements', 'plans', 'questions', 'revisions', 'export']);
              if (segs[1] && segs[1] !== 'new' && !TABS_SET.has(segs[1])) {
                const subTab = segs[2] && TABS_SET.has(segs[2]) ? segs[2] : 'measurements';
                effActive = `takeoffs/${subTab}`;
              }
            }
            return `<a class="sublink${path === effActive ? ' is-active' : ''}" href="#/${path}">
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
  }).join('') + moreHtml(activePath, moreOpen);
}

/** The chosen entry of a menu or a row of filters that scrolls is never out of sight. */
function showChosen(box, on) {
  if (!box || !on) return;
  const a = on.getBoundingClientRect(), b = box.getBoundingClientRect();
  if (a.top < b.top || a.bottom > b.bottom) box.scrollTop += a.top - b.top - (b.height - a.height) / 2;
  if (a.left < b.left || a.right > b.right) box.scrollLeft += a.left - b.left - (b.width - a.width) / 2;
}
const showInMenu = () => showChosen(railNav, railNav.querySelector('.sublink.is-active') || railNav.querySelector('.navlink.is-active,.navlink.is-active-sec'));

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

/* "More" opens the menu (the whole app); its number is what waits in the parts the bar does not show. */
function renderTabs(activeSection) {
  const shown = new Set(TABS.map(t => t.id));
  const waiting = NAV.reduce((n, s) => n + (!shown.has(s.id) && s.badge ? Number(badges[s.badge]) || 0 : 0), 0);
  tabbar.innerHTML = TABS.map(s => `<a href="#/${s.id}" class="${s.id === activeSection.id ? 'is-active' : ''}">
      ${icon(s.icon)}<span>${esc(s.label)}</span></a>`).join('')
    + `<button type="button" class="${shown.has(activeSection.id) ? '' : 'is-active'}" data-more aria-controls="rail" aria-expanded="false">
      ${icon('more_horiz')}<span>More</span>${waiting ? `<span class="navlink__badge">${esc(waiting)}</span>` : ''}</button>`;
}

/* ---------- drawer ---------- */
const rail = $('#rail'), scrim = $('#scrim'), menuBtn = $('#menuBtn');
const closeDrawer = () => {
  rail.classList.remove('is-open');
  scrim.classList.remove('is-open');
  if (menuBtn) menuBtn.setAttribute('aria-expanded', 'false');
};
const toggleDrawer = () => {
  const open = rail.classList.toggle('is-open');
  scrim.classList.toggle('is-open', open);
  menuBtn?.setAttribute('aria-expanded', String(open));
  tabbar.querySelector('[data-more]')?.setAttribute('aria-expanded', String(open));
};
menuBtn?.addEventListener('click', toggleDrawer);
tabbar.addEventListener('click', e => { if (e.target.closest('[data-more]')) toggleDrawer(); });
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
    const r = resolve(location.hash);
    const isActive = r.section && r.section.id === sid;
    const currentlyOpen = isActive ? !collapsedSections.has(sid) : expandedSections.has(sid);
    if (currentlyOpen) {
      expandedSections.delete(sid);
      collapsedSections.add(sid);
    } else {
      collapsedSections.delete(sid);
      expandedSections.add(sid);
    }
    renderRail(r.section, r.path);
    persistNavState();
  }
});

function syncEmbedHeader(r) {
  if (!embedState.embedded) return;
  if (embedTitleEl) {
    const isSub = Boolean(r.page && r.page.id);
    embedTitleEl.textContent = isSub ? `${r.section.label} › ${r.page.label}` : r.section.label;
  }
  if (embedOpenFullEl) {
    embedOpenFullEl.setAttribute('href', buildFullHubUrl(window.location.href));
  }
}

/* ---------- router ---------- */
const navGuard = makeNavGuard();   // the newest navigation wins; an older, slower page must never overwrite it
let lastRouteAt = 0;
let pageNotice = null;   // one plain line shown on top of the next drawing of a page
/* While a page is read again (opts.quiet) it stays readable - the number that was just called, a sum - but cannot be
   pressed or typed in: it is about to be replaced. */
function hold(on) {
  viewEl.inert = on;
  viewEl.setAttribute('aria-busy', String(on));
  viewEl.classList.toggle('is-rereading', on);
}
async function route(opts = {}) {
  const firstDraw = !navGuard.current();
  const { stale } = navGuard.begin();
  guard.drawn();
  // revisit = ask the server again (the server is the truth); within ONE draw reads still share a single fetch
  if (!opts.keepCache && api.revalidate) api.revalidate();
  lastRouteAt = Date.now();
  const r = resolve(location.hash);
  const again = Boolean(opts.quiet) && viewEl.dataset.ready === '1' && viewEl.dataset.route === r.path;
  hold(again);
  // Refresh the badges from this draw's company summary. A previous visit cannot set them.
  if (!ADMIN && api.isLive && (firstDraw || r.path === 'home' || r.path === 'customers')) {
    badges = {};
    Promise.all([api.badges(), api.get('hub.summary')]).then(([b, hub]) => {   // one request, shared
      if (stale()) return;
      badges = b;
      arrange(hub.ok ? hub.data : null);
      renderRail(r.section, r.path);
      if (firstDraw) showInMenu();       // the badges and the last entries came later
      renderTabs(r.section);
    }).catch(() => {});
  }
  renderRail(r.section, r.path);
  showInMenu();
  renderBreadcrumbs(r);
  renderTabs(r.section);
  syncEmbedHeader(r);
  closeDrawer();

  const render = ADMIN ? adminView : VIEWS[r.view];
  if (!render) {
    viewEl.innerHTML = `<div class="card"><div class="empty">
      ${icon('construction')}<div class="empty__title">This screen isn't drawn yet</div>
      <div class="empty__note">${esc(r.page.label)} is in the menu so the structure is visible,
      but its layout hasn't been built.</div></div></div>`;
    return;
  }

  // a redraw of the same page keeps the reader's place: the "Loading" card below is short and would lose it
  const place = opts.keepScroll ? window.scrollY : 0;
  viewEl.dataset.ready = '0';   // hydration signal for tests/tools: '1' once this route's view has finished rendering
  viewEl.dataset.route = r.path;
  // Loading state is a first-class state — never a blank frame.
  // The very first drawing keeps the start picture of index.html ("Loading your dashboard…") until the page is there.
  if (!again && (!firstDraw || !document.getElementById('startup'))) viewEl.innerHTML = `<div class="card"><div class="empty">${icon('hourglass_top')}
    <div class="empty__title">Loading ${esc(r.page.label)}…</div></div></div>`;

  try {
    if (r.section.id === 'takeoffs' && r.params && r.params.jobId) {
      if (activeTakeoffJob !== r.params.jobId) {
        activeTakeoffJob = r.params.jobId;
        persistNavState();
      }
    }
    const came = api.readsThatCame();
    const nothingCame = () => api.isLive && api.readsThatCame() === came;
    const html = await render({ api, section: r.section, page: r.page, path: r.path, hash: location.hash, params: Object.assign({}, r.params || {}, { activeTakeoffJob }) });
    if (stale()) return;     // a newer navigation owns the screen now
    hold(false);
    viewEl.innerHTML = html;
    if (nothingCame()) sayOnce(viewEl);
    if (r.path === 'home' && api.isLive) fillPublishWarning(viewEl, api).catch(() => {});   // a slow read of its own: Home stands already
    if (pageNotice && pageNotice.path === r.path) {
      viewEl.insertAdjacentHTML('afterbegin', `<div class="note" role="status">${icon('info')}<div>${esc(pageNotice.text)}</div></div>`);
    }
    pageNotice = null;
    if (r.section.id === 'tools') {
      await hydrateToolsCatalogCache();
      if (stale()) return;
      bindToolIframeEvents(viewEl);
    }
    // Shared JamBot components a view asked for (the post feed): same module as the business's own page.
    await hydrateJbMounts(viewEl, {
      onError: (name, err) => api.reportClientError?.({ key: `jb.mount.${name}`, kind: 'error', view: r.view, reason: String(err && err.message ? err.message : err) })
    });
    if (stale()) return;
    if (r.view === 'account.company') { await hydrateCompany(viewEl); if (stale()) return; }
    if (nothingCame()) sayOnce(viewEl);        // and once more for the parts that load by themselves
    ensureAddActions(viewEl, r.path);          // an add / make button on every page that has something to add (create.js ROUTE_ADDS)
    applyPendingCompose(viewEl);               // a "New post" button asked for the shared composer to open
    const asked = showMarked(viewEl);          // the one row that was asked for (search, a calendar entry)
    // a lead picked in the search opens, whether or not its row is among those drawn
    const lead = asked?.startsWith('lead:') && searchLeads.get(asked.slice(5));
    if (lead) openLead(lead);
  } catch (err) {
    if (stale()) return;
    hold(false);
    // A view that throws shows plain client wording; technical reason is logged server-side only.
    viewEl.innerHTML = `<div class="card"><div class="empty">${icon('error')}
      <div class="empty__title">This screen couldn't load</div>
      <div class="empty__note">Nothing is lost — try again in a minute.</div>${tryAgain()}</div></div>`;
    api.reportClientError?.({
      key: 'view.render',
      kind: 'render_error',
      view: r.view,
      reason: String(err && err.message ? err.message : err)
    });
  }
  if (stale()) return;
  if (!opts.keepScroll) { document.querySelector('.main').scrollTo?.(0, 0); window.scrollTo(0, 0); }
  else if (place) window.scrollTo(0, place);
  syncControls();
  viewEl.querySelectorAll('.filterbar').forEach(bar => showChosen(bar, bar.querySelector('.is-active')));
  viewEl.dataset.ready = '1';
}

// Automatic redraws must leave unsent edits alone, even after the field has lost focus.
/* Coming back to the tab: re-read the page from the server if it has been a while, unless the person is typing.
   A page that is still being read gets longer: begun anew every time, it would never be there on a slow line. */
const REVALIDATE_AFTER_MS = 30000;
document.addEventListener('visibilitychange', () => {
  const wait = viewEl?.dataset.ready === '1' ? REVALIDATE_AFTER_MS : 3 * REVALIDATE_AFTER_MS;
  if (document.visibilityState !== 'visible' || Date.now() - lastRouteAt < wait) return;
  const ae = document.activeElement;
  if (ae && viewEl && viewEl.contains(ae) && /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName)) return;
  if (viewEl && viewEl.querySelector('form:not([hidden]) textarea:not([hidden])')) return;
  // A tab return must not replace typed text, a pending action or its uncertain result.
  if (hasUnsaved(viewEl) || hasPendingFeedWork() || viewEl.querySelector('[data-feed-blocked]')) return;
  route({ keepScroll: true, quiet: true });
});

/* lead outcome buttons (live only): Booked / Junk / No answer saved on the server; tapping the chosen one again clears
   a mis-click. The buttons show what the server answered, never what was merely tapped. */
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-outcome]');
  if (!b) return;
  e.preventDefault();
  const wrap = b.closest('[data-lead]');
  if (!wrap || !api.isLive) return;
  const outcome = b.classList.contains('is-picked') ? null : b.dataset.outcome;
  const id = Number(wrap.dataset.lead);
  // The same lead can be on screen twice (its row and its open panel): both show the same answer.
  const btns = [...document.querySelectorAll(`[data-lead="${id}"] button`)];
  const focused = document.activeElement === b;          // a button that is switched off loses the focus
  // read now: the panel or the row may be gone when the server answers
  const who = (b.closest('[data-dsheet]')?.querySelector('.spop__title')
    || b.closest('[data-record]')?.querySelector('[data-open-row]'))?.textContent.trim();
  btns.forEach(x => { x.disabled = true; });
  const r = await api.markLeadOutcome(Number(wrap.dataset.lead), outcome);
  btns.forEach(x => { x.disabled = false; });
  if (focused && b.isConnected && (!document.activeElement || document.activeElement === document.body)) b.focus({ preventScroll: true });
  wrap.querySelector('.outcomemsg')?.remove();
  if (!r.ok) {
    // a lost answer is not a refusal: the server may hold the new answer
    const lost = 'We could not tell if it was saved. Check the lead.';
    if (wrap.isConnected) wrap.insertAdjacentHTML('beforeend', `<span class="outcomemsg" role="alert">${r.unknown ? lost : `Not saved: ${esc(r.error)}`}</span>`);
    else {                     // the panel was closed meanwhile: said on the page, and it stays until closed
      const word = `“${{ booked: 'Booked', junk: 'Junk', no_answer: 'No answer' }[b.dataset.outcome]}”`;
      const what = `${outcome ? word : `taking back ${word}`}${who ? ` for ${who}` : ''}`;
      const why = r.error.charAt(0).toUpperCase() + r.error.slice(1).replace(/\.?$/, '.');
      toast(r.unknown ? `${what.charAt(0).toUpperCase()}${what.slice(1)}: ${lost}` : `Not saved: ${what}. ${why}`, 'bad');
    }
    return;
  }
  btns.forEach(x => { const on = x.dataset.outcome === r.outcome; x.classList.toggle('is-picked', on); x.setAttribute('aria-pressed', String(on)); });
  document.dispatchEvent(new CustomEvent('jd:lead-outcome', { detail: { id, outcome: r.outcome } }));
});

/* an answered lead no longer waits: the menu's number is read again */
document.addEventListener('jd:lead-outcome', () => {
  if (!ADMIN) api.badges().then(b => { badges = b; redrawMenu(); }).catch(() => {});
});

/* Spam folder "Not spam" (live only): the server moves a wrongly caught lead back to Leads; the row leaves the folder only after
   the server says it did (or that it was already out of spam). */
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-not-spam]');
  if (!b || !api.isLive) return;
  e.preventDefault();
  const box = b.closest('[data-spam-actions]');
  const item = b.closest('[data-spam-item]');
  b.disabled = true;
  const page = navGuard.current();
  const r = await api.markNotSpam(b.dataset.notSpam);
  if (page !== navGuard.current()) return;
  box?.querySelector('.spamitem__msg')?.remove();
  if (!r.ok) { b.disabled = false; box?.insertAdjacentHTML('beforeend', `<span class="spamitem__msg" role="alert">Not saved: ${esc(r.error)}</span>`); return; }
  const list = item?.parentElement;
  item?.remove();
  const left = list ? list.querySelectorAll('[data-spam-item]').length : 0;
  const title = document.querySelector('.spamfolder .block__title');
  if (title) title.textContent = `${left} caught as spam`;
  if (list && left === 0) list.innerHTML = '<div class="empty"><div class="empty__title">Your spam folder is empty</div></div>';
  const live = document.getElementById('spam-live') || document.body.appendChild(Object.assign(document.createElement('div'), { id: 'spam-live', className: 'sr-only' }));
  live.setAttribute('role', 'status');
  live.textContent = r.recovered ? 'Moved back to your Leads.' : 'That one was already out of spam.';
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
      r = await api.sendHubAsk(`Please help me connect ${title} in my JamDash.`, 'account.platforms');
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
    ? 'Please turn on the ads pages (pack:ads) for my business and confirm once they are ready.'
    : `Please turn on the ${pack} pack for my business and confirm once it is ready.`;
  const r = await api.sendHubAsk(prompt, view);
  btn.disabled = false;
  if (msg) msg.textContent = r.ok
    ? (r.delivered === true
        ? 'Sent to your assistant — they will turn on the ads pages and confirm here.'
        : (r.message || 'Your request is saved; we could not confirm delivery to your assistant yet.'))
    : `Not sent: ${r.error}`;
});

/* Hub Ask form (live mode): submits directly to POST /api/biz/v1/hub-ask with honest delivery feedback. */
document.addEventListener('click', e => {
  const fillBtn = e.target.closest('[data-hub-ask-fill]');
  if (!fillBtn) return;
  e.preventDefault();
  const ta = document.querySelector('[data-hub-ask-form] textarea[name="text"]');
  if (ta) { ta.value = ta.dataset.suggested = fillBtn.dataset.hubAskFill || ''; ta.focus(); }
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
    if (ta && ta.value === text) ta.value = '';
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
      statusEl.textContent = r.item_status === 'done' ? 'Saved.' : 'Saved. We check it next.';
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
    statusEl.textContent = r.status === 401 ? `Not saved. ${signInFirst()}`
      : r.status === 403 ? 'Not saved. Your sign-in may not change this plan.' : `Not saved: ${r.error}`;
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
  if (existing) {
    existing.remove();
    if (!existing.classList.contains('artifact-viewer--err')) return;   // after a failure the next tap tries again
  }
  const src = b.dataset.courseArtifact;
  const viewer = document.createElement('div');
  viewer.className = 'artifact-viewer';
  if (!api.isLive) {
    viewer.textContent = 'Files open on your own dashboard. This is the demo.';
    wrap.appendChild(viewer);
    return;
  }
  viewer.textContent = 'Opening the file…';
  wrap.appendChild(viewer);
  const r = await api.getCourseArtifact(src);
  if (!r.ok) {
    viewer.className = 'artifact-viewer artifact-viewer--err';
    viewer.textContent = r.status === 401 ? signInFirst()
      : r.status === 403 ? 'Your sign-in may not open this file.' : `Could not open this file: ${r.error}`;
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
/* Home "Your turn": the real feed actions. The buttons show what the SERVER answered, never what was merely tapped. */
function hasPendingFeedWork() {
  return viewEl.querySelector('[data-feed-pending]') ||
    Array.from(viewEl.querySelectorAll('[data-feed-form] textarea')).some(field => field.value !== '');
}

async function feedAction(b, verb, text) {
  const box = b.closest('[data-home-item]');
  if (!box || !viewEl.contains(box) || b.disabled || box.dataset.feedPending || box.dataset.feedBlocked) return;
  const page = navGuard.current();
  const { feedId:id, feedVer, feedType:type, feedRef:ref } = b.dataset;
  const version = /^(0|[1-9]\d*)$/.test(feedVer) ? Number(feedVer) : null;
  const note = box.querySelector('[data-feed-note]');
  const field = box.querySelector('textarea');
  const approve = box.querySelector('[data-feed-act="approve"]');
  const submit = box.querySelector('button[type="submit"]');
  const controls = [approve, submit].filter(Boolean);
  const say = message => { if (note) note.textContent = message; };
  box.dataset.feedPending = '1';
  for (const control of controls) control.disabled = true;
  say('Saving…');
  const res = await api.feedAct(id, verb, version, { text, source:{ type, ref } });
  if (page !== navGuard.current() || !viewEl.contains(box)) return;
  delete box.dataset.feedPending;
  if (!res.ok) {
    say(res.message || res.error || 'Check the latest activity before trying again.');
    if (res.kind === 'input') {
      for (const control of controls) control.disabled = false;
    } else {
      // A lost reply can follow a write. Do not repeat it with a fresh action ID.
      box.dataset.feedBlocked = '1';
    }
    return;
  }
  say(res.message);
  if (verb === 'comment' && field && field.value === text) field.value = '';
  for (const button of box.querySelectorAll('[data-feed-ver]')) button.dataset.feedVer = String(res.stateVersion);
  if (approve) approve.disabled = !res.canApprove;
  if (submit) submit.disabled = !res.canComment;
  // Preserve edits to this item and all other visible or collapsed editors.
  setTimeout(() => {
    if (page === navGuard.current() && !hasPendingFeedWork() && !hasUnsaved(viewEl) && !viewEl.querySelector('[data-feed-blocked]')) route({ keepScroll: true });
  }, 600);
}
document.addEventListener('click', e => {
  const more = e.target.closest && e.target.closest('[data-home-more]');
  if (more && viewEl.contains(more)) {
    e.preventDefault();
    if (more.dataset.homeRefresh && hasPendingFeedWork()) {
      const tip = viewEl.querySelector('[data-home-notice]');
      if (tip) tip.textContent = 'Finish or copy your comments before refreshing this list.';
    } else if (more.dataset.homeRefresh) { if (guard.ok()) route({ keepScroll: true }); }
    else showMoreNeeds(more, api);
    return;
  }
  const fb = e.target.closest && e.target.closest('[data-feed-act]');
  if (fb) {
    e.preventDefault();
    if (fb.dataset.feedAct === 'approve') feedAction(fb, 'approve');
    else {
      const form = viewEl.querySelector(`[data-feed-form="${CSS.escape(fb.dataset.feedId)}"]`);
      if (form) { form.hidden = !form.hidden; if (!form.hidden) form.querySelector('textarea')?.focus(); }
    }
    return;
  }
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

/* Nothing typed is left behind without being asked (unsaved.js). */
const guard = leaveGuard({ win: window, root: viewEl, go: () => route(), left: () => closePostPopup(document) });
window.addEventListener('hashchange', () => guard.onHashChange());
window.addEventListener('beforeunload', e => guard.onBeforeUnload(e));
guardWheel(document);
wireFilters(document);
wireCalendar(document, api);

/* The bell and "Notifications" show what needs the owner; the initials open the account. */
function goTo(hash) {
  closeDrawer();
  if (location.hash === hash) { if (guard.ok()) route(); }
  else location.hash = hash;
}
const avatar = document.querySelector('.avatar');
if (avatar) {
  avatar.setAttribute('role', 'link');
  avatar.setAttribute('tabindex', '0');
  avatar.setAttribute('aria-label', 'Your account');
}
const openAccountOrNeeds = e => {
  if (e.target.closest?.('.avatar')) { e.preventDefault(); goTo('#/account'); return; }
  if (!e.target.closest?.('[data-needs-open], .topbar__notif')) return;
  e.preventDefault();
  markNext('needs:list');
  goTo('#/home');
};
document.addEventListener('click', openAccountOrNeeds);
document.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.closest?.('.avatar')) openAccountOrNeeds(e); });

/* an expired sign-in: loading the page again is what asks for it (typed text is still guarded by beforeunload) */
document.addEventListener('click', e => {
  if (!e.target.closest?.('[data-signin]')) return;
  e.preventDefault();
  location.reload();
});

/* "Try again" on anything that could not be read */
document.addEventListener('click', e => {
  if (!e.target.closest?.('[data-retry]')) return;
  e.preventDefault();
  if (!guard.ok()) return;
  api.revalidate?.();
  route({ keepScroll: true });
});

/* Get Found: multi-domain switcher (live only, strictly among THIS tenant's own domains; in-memory only) */
document.addEventListener('change', e => {
  const sel = e.target.closest('[data-seo-domain-select]');
  if (!sel || !api.isLive) return;
  if (guard.ok() && api.setSelectedDomain(sel.value)) route();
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
  if (e.target.closest('[data-tools-search]')) applyToolsFilter();
  if (e.target.closest('[data-quotes-search]')) applyQuotesFilter();
});

/* Quotes & estimates: pure in-DOM status filterbar + search input (zero browser storage) */
function applyQuotesFilter() {
  const tbl = document.getElementById('quotesTable');
  if (!tbl) return;
  const activeBtn = document.querySelector('[data-filter-group="quotes"] .chip.is-active');
  const mode = activeBtn ? (activeBtn.dataset.quotesFilter || 'all') : 'all';
  const searchEl = document.querySelector('[data-quotes-search]');
  const q = searchEl ? searchEl.value.trim().toLowerCase() : '';
  for (const tr of tbl.querySelectorAll('tbody tr')) {
    const st = tr.dataset.quoteStatus || '';
    const hay = tr.dataset.quoteSearch || '';
    const matchMode = mode === 'all' || st === mode;
    const matchText = !q || hay.includes(q);
    tr.hidden = !(matchMode && matchText);
  }
}

document.addEventListener('click', e => {
  const qChip = e.target.closest('[data-quotes-filter]');
  if (!qChip) return;
  const group = qChip.closest('[data-filter-group="quotes"]');
  if (group) {
    for (const b of group.querySelectorAll('.chip')) {
      const on = b === qChip;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-pressed', String(on));
    }
  }
  applyQuotesFilter();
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
    return;
  }

  /* Brand > Logos & assets: pure in-DOM section filter (zero storage) */
  const brandChip = e.target.closest('[data-brand-assets-filter]');
  if (brandChip) {
    const group = brandChip.closest('[data-filter-group="brand-assets"]');
    if (group) {
      for (const b of group.querySelectorAll('.chip')) {
        const on = b === brandChip;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-pressed', String(on));
      }
    }
    const mode = brandChip.dataset.brandAssetsFilter || 'all';
    for (const sec of document.querySelectorAll('[data-brand-asset-sec]')) {
      sec.hidden = !(mode === 'all' || sec.dataset.brandAssetSec === mode);
    }
    return;
  }

  /* Brand > Voice & Colours: copy-to-clipboard buttons & swatches (pure DOM, zero storage) */
  const copyEl = e.target.closest('[data-copy-text]');
  if (copyEl) {
    e.preventDefault();
    const text = copyEl.dataset.copyText || '';
    if (!text) return;
    const markCopied = () => {
      copyEl.dataset.copied = '1';
      const labelEl = copyEl.querySelector('[data-copy-label]');
      if (labelEl) {
        const orig = labelEl.dataset.origLabel || labelEl.textContent;
        labelEl.dataset.origLabel = orig;
        labelEl.textContent = 'Copied';
        setTimeout(() => {
          labelEl.textContent = orig;
          delete copyEl.dataset.copied;
        }, 1800);
      } else {
        setTimeout(() => { delete copyEl.dataset.copied; }, 1800);
      }
    };
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(text).catch(() => {});
    }
    markCopied();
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
  uncap(gridEl);                                   // a filter looks through every file, not only the first ones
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
    const bizEl = document.getElementById('takeoffsBusinessJobs');
    const cvEl = document.getElementById('takeoffsCanvasPages');
    const isArchiveSectionMode = mode === 'new_system' || mode === 'business_jobs' || mode === 'canvas_takeoffs';
    const secNew = document.querySelector('[data-takeoff-archive-section="new_system"]');
    const secBiz = document.querySelector('[data-takeoff-archive-section="business_jobs"]');
    const secCv = document.querySelector('[data-takeoff-archive-section="canvas_takeoffs"]');
    if (secNew) secNew.hidden = isArchiveSectionMode && mode !== 'new_system';
    if (secBiz) secBiz.hidden = mode !== 'all' && mode !== 'business_jobs';
    if (secCv) secCv.hidden = mode !== 'all' && mode !== 'canvas_takeoffs';
    if (listEl) {
      for (const row of listEl.querySelectorAll('[data-takeoff-row]')) {
        row.hidden = !(mode === 'all' || mode === 'new_system' || row.dataset.takeoffBucket === mode);
      }
    }
    if (bizEl) {
      for (const row of bizEl.querySelectorAll('[data-archive-row]')) {
        row.hidden = !(mode === 'all' || mode === 'business_jobs');
      }
    }
    if (cvEl) {
      for (const row of cvEl.querySelectorAll('[data-archive-row]')) {
        row.hidden = !(mode === 'all' || mode === 'canvas_takeoffs');
      }
    }
    return;
  }

  if (e.target.closest('[data-takeoff-refresh]')) {
    e.preventDefault();
    if (!guard.ok()) return;
    api.clearCache();
    route();
    return;
  }

  /* Takeoffs: owner answer to one open question -> POST takeoff/jobs/<job>/state kind=answer (saved server-side) */
  const ansBtn = e.target.closest('[data-takeoff-answer-save]');
  if (ansBtn) {
    e.preventDefault();
    if (ansBtn.disabled) return;
    const box = ansBtn.closest('[data-takeoff-question]');
    const input = box && box.querySelector('[data-takeoff-answer-input]');
    const statusEl = box && box.querySelector('[data-takeoff-answer-status]');
    ansBtn.disabled = true;
    const saved = await api.saveTakeoffAnswer(ansBtn.dataset.takeoffJob, ansBtn.dataset.takeoffAnswerSave, input ? input.value : '', ansBtn.dataset.takeoffRevhash || null);
    ansBtn.disabled = false;
    if (statusEl) statusEl.textContent = saved.ok ? 'Saved. Your estimator will see this.' : `Not saved: ${saved.error || 'please try again'}`;
    if (saved.ok && input) input.defaultValue = input.value;
    return;
  }

  /* Takeoffs: per-item human feedback (Looks right / Flag wrong) — requires real human tap (isTrusted) */
  const fbBtn = e.target.closest('[data-takeoff-feedback]');
  if (fbBtn) {
    e.preventDefault();
    if (!e.isTrusted) return;
    if (fbBtn.disabled) return;
    const wrap = fbBtn.closest('[data-takeoff-item-feedback]');
    const statusEl = wrap && wrap.querySelector('[data-takeoff-feedback-status]');
    const verdict = fbBtn.dataset.takeoffFeedback;
    fbBtn.disabled = true;
    const saved = await api.saveTakeoffFeedback(fbBtn.dataset.takeoffJob, fbBtn.dataset.takeoffTarget, verdict, fbBtn.dataset.takeoffRevhash || null);
    fbBtn.disabled = false;
    if (saved.ok) {
      for (const b of (wrap ? wrap.querySelectorAll('[data-takeoff-feedback]') : [])) {
        b.setAttribute('aria-pressed', String(b === fbBtn));
      }
      if (statusEl) statusEl.textContent = verdict === 'verified' ? 'Marked Looks right.' : 'Flagged for review.';
    } else if (statusEl) {
      statusEl.textContent = `Not saved: ${saved.error || 'saving feedback is not switched on yet'}`;
    }
    return;
  }

  /* Takeoffs: quantities-only CSV / JSON export & print (zero prices) */
  const expBtn = e.target.closest('[data-takeoff-export]');
  if (expBtn) {
    e.preventDefault();
    const kind = expBtn.dataset.takeoffExport;
    const dataEl = document.getElementById('takeoffExportData');
    if (kind === 'print') { window.print(); return; }
    if (!dataEl) return;
    let payload = null;
    try { payload = JSON.parse(dataEl.textContent || '{}'); } catch (_) { return; }
    const jobSlug = String(payload.job || 'takeoff').replace(/[^a-z0-9_-]/gi, '');
    const revSlug = String(payload.rev || 'rev').replace(/[^a-z0-9_-]/gi, '');
    const dl = (text, fname, mime) => {
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([text], { type: mime }));
      a.download = fname;
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
    };
    if (kind === 'json') {
      dl(JSON.stringify(payload, null, 2) + '\n', `takeoff-${jobSlug}-${revSlug}-quantities.json`, 'application/json');
    } else if (kind === 'csv') {
      const cell = v => { let s = v == null ? '' : String(v); if (/^[=+\-@\t\r]/.test(s)) s = "'" + s; return '"' + s.replace(/"/g, '""') + '"'; };
      const head = ['item_id', 'label', 'quantity', 'unit', 'surface', 'basis', 'thickness_in', 'board_feet', 'waste_pct', 'sets', 'confidence_pct'];
      const rows = [head].concat((payload.items || []).map(x => head.map(k => x[k] == null ? '' : x[k])));
      dl(rows.map(r => r.map(cell).join(',')).join('\n') + '\n', `takeoff-${jobSlug}-${revSlug}-quantities.csv`, 'text/csv');
    }
    return;
  }

  /* Takeoffs: "Process" on a previous takeoff -> existing POST takeoff/jobs/<job>/start (never optimistic) */
  const procBtn = e.target.closest('[data-takeoff-process]');
  if (procBtn) {
    e.preventDefault();
    if (procBtn.disabled) return;
    const jobId = procBtn.dataset.takeoffProcess;
    const page = navGuard.current();
    const statusEl = procBtn.parentElement && procBtn.parentElement.querySelector('[data-takeoff-process-status]');
    const idleLabel = procBtn.textContent;
    procBtn.disabled = true;
    procBtn.textContent = 'Starting...';
    if (statusEl) statusEl.textContent = '';
    const started = await api.startTakeoffJob(jobId, 'Process this earlier takeoff with the new system.');
    if (page !== navGuard.current()) return;
    if (!started.ok) {
      procBtn.disabled = false;
      procBtn.textContent = idleLabel;
      if (statusEl) statusEl.textContent = `Could not start: ${started.error || 'please try again'}`;
      return;
    }
    api.clearCache();
    if (guard.ok()) route();
    return;
  }
});

/* Takeoffs > New takeoff: client validation (N3 caps/extensions) + chunked submit (zero storage) */
const TAKEOFF_ALLOWED_EXT = new Set(['pdf', 'png', 'jpg', 'jpeg']);
const TAKEOFF_MAX_FILE_BYTES = 500 * 1024 * 1024;
const keptUploads = new WeakMap();   // form -> the job its failed upload made
registerDraft(root => Boolean(root.querySelector?.('[data-takeoff-new-form][data-sending]')), SENDING_QUESTION);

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
  const page = navGuard.current();
  const sourceRef = form.dataset.sourceRefKind && form.dataset.sourceRefId ? {
    kind: form.dataset.sourceRefKind,
    id: form.dataset.sourceRefId,
    ...(form.dataset.sourceRefTitle ? { title: form.dataset.sourceRefTitle } : {}),
    ...(form.dataset.sourceRefUrl ? { url: form.dataset.sourceRefUrl } : {})
  } : null;
  const say = text => { if (statusEl) statusEl.textContent = text; };
  form.dataset.sending = '1';
  const sent = await sendPlans({ api, kept: keptUploads, form, title, notes, sourceRef, files: valid, say });
  delete form.dataset.sending;
  if (submitBtn) submitBtn.disabled = false;
  if (!sent.ok) return;
  say([sent.notice, sent.message].filter(Boolean).join(' '));
  form.reset();   // it is on the server: nothing left to lose
  if (page === navGuard.current() && api.validateTakeoffJobId(sent.job)) {
    const path = `takeoffs/${encodeURIComponent(sent.job)}`;
    if (sent.notice) pageNotice = { path, text: sent.notice };
    location.hash = `#/${path}`;
  }
});

/* ---------- Your Tools (P0-B): catalog filter, live iframe preview, owner actions, archive modal ----------
   Strictly in-memory state (zero browser storage). Writes are NEVER optimistic: UI updates only after
   server confirms; 403 locked / 429 cooldown / 5xx render honest inline feedback. */
let toolsCatalogPages = [];
let toolsCatalogDegraded = false;
let catalogRequest = 0;

async function hydrateToolsCatalogCache() {
  const request = ++catalogRequest;
  try {
    const res = await api.getToolsCatalog();
    if (request !== catalogRequest) return;
    if (res && res.ok && res.data && Array.isArray(res.data.pages)) {
      toolsCatalogPages = res.data.pages.slice();
      toolsCatalogDegraded = Boolean(res.data.degraded);
      setTools(toolsCatalogPages);
    }
  } catch (_) { /* view already rendered honest error state */ }
}

function findToolBySlug(slug) {
  const s = String(slug || '').trim();
  return toolsCatalogPages.find(t => t.slug === s || t.id === s) || null;
}

function setToolStatus(container, message, kind = '') {
  const el = container?.querySelector?.('[data-tool-action-status]') || document.querySelector('[data-tool-action-status]');
  if (!el) return;
  el.className = `tool-detail__status${kind ? ` tool-detail__status--${kind}` : ''}`;
  el.textContent = message || '';
}

function updateToolsFilterCounts() {
  const gridEl = document.getElementById('toolsGrid');
  if (!gridEl) return;
  const cards = [...gridEl.querySelectorAll('[data-tool-card]')];
  let featured = 0, starred = 0, total = 0, scratchCount = 0;
  const catCounts = new Map();
  for (const c of cards) {
    total++;
    const isStar = c.dataset.toolStarred === '1';
    const isDef = c.dataset.toolDefault === '1';
    const isScr = c.dataset.toolScratch === '1';
    if (isStar) starred++;
    if (isDef || isStar) featured++;
    if (isScr) scratchCount++;
    else {
      const cat = c.dataset.toolCategory || '';
      if (cat) catCounts.set(cat, (catCounts.get(cat) || 0) + 1);
    }
  }
  const group = document.querySelector('[data-filter-group="tools"]');
  if (group) {
    for (const chip of group.querySelectorAll('[data-tools-filter]')) {
      const mode = chip.dataset.toolsFilter;
      const cntEl = chip.querySelector('.chip__count');
      if (!cntEl) continue;
      if (mode === 'featured') cntEl.textContent = String(featured);
      else if (mode === 'starred') cntEl.textContent = String(starred);
      else if (mode === 'all') cntEl.textContent = String(total);
      else cntEl.textContent = String(catCounts.get(mode) || 0);
    }
  }
  const hintText = document.getElementById('toolsScratchHintText');
  if (hintText) {
    hintText.innerHTML = `Showing starred and categorized tools. ${esc(scratchCount)} scratch ${scratchCount === 1 ? 'page is' : 'pages are'} hidden — search or click <strong>All</strong> to view them.`;
  }
}

function applyToolsFilter() {
  const gridEl = document.getElementById('toolsGrid');
  if (!gridEl) return;
  const activeChip = document.querySelector('[data-filter-group="tools"] .chip.is-active');
  const mode = activeChip ? (activeChip.dataset.toolsFilter || 'featured') : 'featured';
  const searchEl = document.querySelector('[data-tools-search]');
  const q = searchEl ? searchEl.value.trim().toLowerCase() : '';
  const tokens = q ? q.split(/\s+/).filter(Boolean) : [];
  let visibleCount = 0;
  let scratchHiddenCount = 0;
  for (const card of gridEl.querySelectorAll('[data-tool-card]')) {
    const isStar = card.dataset.toolStarred === '1';
    const isDef = card.dataset.toolDefault === '1';
    const isScr = card.dataset.toolScratch === '1';
    const cat = card.dataset.toolCategory || '';
    const hay = card.dataset.toolSearch || '';
    let show = false;
    if (tokens.length) {
      show = tokens.every(tok => hay.includes(tok));
    } else if (mode === 'all') {
      show = true;
    } else if (mode === 'starred') {
      show = isStar;
    } else if (mode === 'featured') {
      show = isDef || isStar;
    } else {
      show = cat === mode;
    }
    card.hidden = !show;
    if (show) visibleCount++;
    else if (!tokens.length && mode === 'featured' && isScr) scratchHiddenCount++;
  }
  const hint = document.getElementById('toolsScratchHint');
  if (hint) hint.hidden = !(mode === 'featured' && !tokens.length && scratchHiddenCount > 0);
  const emptyBox = document.getElementById('toolsFilterEmpty');
  if (emptyBox) emptyBox.hidden = visibleCount > 0;
}

function bindToolIframeEvents(scopeEl) {
  if (!scopeEl) return;
  for (const iframe of scopeEl.querySelectorAll('[data-tool-iframe]')) {
    if (iframe.dataset.bound === '1') continue;
    iframe.dataset.bound = '1';
    const wrap = iframe.closest('.tool-preview__wrap');
    const loading = wrap?.querySelector('[data-tool-iframe-loading]');
    const fallback = wrap?.querySelector('[data-tool-iframe-fallback]');
    const fallbackNote = wrap?.querySelector('[data-tool-iframe-fallback-note]');
    let settled = false;
    const showFallback = (reason) => {
      settled = true;
      if (loading) loading.hidden = true;
      iframe.hidden = true;
      if (fallback) fallback.hidden = false;
      if (fallbackNote && reason) fallbackNote.textContent = reason;
    };
    const onLoad = () => {
      settled = true;
      if (loading) loading.hidden = true;
      try {
        const doc = iframe.contentDocument;
        if (!doc) {
          showFallback('This page could not be previewed inside the frame. Use Open in new tab.');
          return;
        }
        const txt = (doc.body?.textContent || '').trim();
        const hasChildren = (doc.body?.children?.length || 0) > 0;
        const title = String(doc.title || '').toLowerCase();
        if ((!hasChildren && !txt) || /\b(404 not found|500 internal server error|bad gateway)\b/.test(title)) {
          showFallback('The page preview returned an empty or error response. Try Open in new tab.');
          return;
        }
      } catch (_) {
        showFallback('Preview blocked by browser frame policy. Use Open in new tab.');
        return;
      }
      iframe.dataset.loaded = '1';
    };
    iframe.addEventListener('load', onLoad);
    iframe.addEventListener('error', () => showFallback('Preview failed to load. Try Open in new tab.'));
    setTimeout(() => {
      if (!settled && loading && !loading.hidden) {
        showFallback('Preview took too long to respond. Try Open in new tab.');
      }
    }, 12000);
  }
}

function syncToolStarDom(slug, starred) {
  const tool = findToolBySlug(slug);
  if (tool) {
    tool.starred = starred;
    tool.default_visible = isDefaultVisibleTool(tool);
  }
  const card = document.querySelector(`[data-tool-card="${CSS.escape(slug)}"]`);
  if (card) {
    card.dataset.toolStarred = starred ? '1' : '0';
    if (tool) card.dataset.toolDefault = tool.default_visible ? '1' : '0';
  }
  for (const btn of document.querySelectorAll(`[data-tool-star="${CSS.escape(slug)}"]`)) {
    btn.dataset.starred = starred ? '1' : '0';
    btn.setAttribute('aria-pressed', String(starred));
    if (btn.classList.contains('tool-card__star')) {
      btn.classList.toggle('is-starred', starred);
      btn.innerHTML = icon(starred ? 'star' : 'star_outline');
      btn.title = starred ? 'Unstar' : 'Star';
    } else {
      btn.classList.toggle('is-active-action', starred);
      btn.innerHTML = `${icon(starred ? 'star' : 'star_outline')}<span>${starred ? 'Unstar' : 'Star'}</span>`;
    }
  }
  updateToolsFilterCounts();
  applyToolsFilter();
}

function syncToolVisibilityDom(slug, isPublic, isLocked = false) {
  const tool = findToolBySlug(slug);
  if (tool) {
    tool.is_public = isPublic;
    if (isLocked) tool.is_locked = true;
  }
  const card = document.querySelector(`[data-tool-card="${CSS.escape(slug)}"]`);
  if (card) {
    card.dataset.toolPublic = isPublic ? '1' : '0';
    if (isLocked) card.dataset.toolLocked = '1';
  }
  for (const pillEl of document.querySelectorAll(`[data-tool-vis-pill="${CSS.escape(slug)}"]`)) {
    pillEl.className = `pill ${isPublic ? 'pill--ok' : 'pill--neutral'}`;
    pillEl.innerHTML = isPublic ? `${icon('public')}Public` : `${icon('visibility_off')}Private`;
  }
  for (const btn of document.querySelectorAll(`[data-tool-visibility="${CSS.escape(slug)}"]`)) {
    btn.dataset.isPublic = isPublic ? '1' : '0';
    btn.setAttribute('aria-pressed', String(isPublic));
    if (isLocked) {
      btn.dataset.isLocked = '1';
      btn.disabled = true;
      btn.innerHTML = `${icon('lock')}<span>Visibility locked</span>`;
    } else {
      btn.innerHTML = `${icon(isPublic ? 'visibility_off' : 'public')}<span>${isPublic ? 'Make Private' : 'Make Public'}</span>`;
    }
  }
}

function closeToolArchiveModal() {
  const modal = document.getElementById('toolArchiveModal');
  if (modal) modal.hidden = true;
  const st = document.getElementById('toolArchiveModalStatus');
  if (st) st.textContent = '';
}

document.addEventListener('click', async e => {
  const page = navGuard.current();
  const filterChip = e.target.closest('[data-tools-filter]');
  if (filterChip) {
    const group = filterChip.closest('[data-filter-group="tools"]');
    if (group) {
      for (const b of group.querySelectorAll('.chip')) {
        const on = b === filterChip;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-pressed', String(on));
      }
    }
    applyToolsFilter();
    return;
  }

  const openPrev = e.target.closest('[data-tool-open-preview]');
  if (openPrev) {
    e.preventDefault();
    const slug = openPrev.dataset.toolOpenPreview;
    if (!toolsCatalogPages.length) await hydrateToolsCatalogCache();
    if (page !== navGuard.current()) return;
    const tool = findToolBySlug(slug);
    const drawer = document.getElementById('toolPreviewDrawer');
    if (!tool || !drawer) return;
    drawer.innerHTML = renderToolDetailPanel(tool, {
      standalone: false,
      degraded: toolsCatalogDegraded,
      isLive: api.isLive
    });
    drawer.hidden = false;
    bindToolIframeEvents(drawer);
    drawer.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    return;
  }

  if (e.target.closest('[data-tool-preview-close]')) {
    const drawer = document.getElementById('toolPreviewDrawer');
    if (drawer) {
      drawer.hidden = true;
      drawer.innerHTML = '';
    }
    return;
  }

  const expandBtn = e.target.closest('[data-tool-iframe-expand]');
  if (expandBtn) {
    const stage = expandBtn.closest('[data-tool-preview-stage]');
    if (!stage) return;
    const expanded = stage.classList.toggle('is-expanded');
    expandBtn.setAttribute('aria-pressed', String(expanded));
    expandBtn.innerHTML = `${icon(expanded ? 'close_fullscreen' : 'open_in_full')}${expanded ? 'Compact' : 'Expand'}`;
    return;
  }

  const starBtn = e.target.closest('[data-tool-star]');
  if (starBtn) {
    e.preventDefault();
    e.stopPropagation();
    const slug = starBtn.dataset.toolStar;
    const nextStarred = starBtn.dataset.starred !== '1';
    const detailWrap = starBtn.closest('[data-tool-detail]');
    if (!api.isLive) {
      setToolStatus(detailWrap, 'Sample data mode — star changes save only on a live business hub.', 'warn');
      return;
    }
    starBtn.disabled = true;
    setToolStatus(detailWrap, nextStarred ? 'Starring…' : 'Removing star…', '');
    const r = await api.setToolStar(slug, nextStarred);
    if (page !== navGuard.current()) return;
    starBtn.disabled = false;
    if (r.ok) {
      syncToolStarDom(slug, r.starred);
      setToolStatus(detailWrap, r.starred ? 'Starred and pinned to Featured tools.' : 'Removed from Starred tools.', 'ok');
    } else {
      setToolStatus(detailWrap, `Could not update star: ${r.error}`, 'err');
    }
    return;
  }

  const visBtn = e.target.closest('[data-tool-visibility]');
  if (visBtn) {
    e.preventDefault();
    if (visBtn.disabled || visBtn.dataset.isLocked === '1') return;
    const slug = visBtn.dataset.toolVisibility;
    const nextPublic = visBtn.dataset.isPublic !== '1';
    const detailWrap = visBtn.closest('[data-tool-detail]');
    if (!api.isLive) {
      setToolStatus(detailWrap, 'Sample data mode — visibility changes save only on a live business hub.', 'warn');
      return;
    }
    visBtn.disabled = true;
    setToolStatus(detailWrap, nextPublic ? 'Making public…' : 'Making private…', '');
    const r = await api.setToolVisibility(slug, nextPublic);
    if (page !== navGuard.current()) return;
    if (r.ok) {
      visBtn.disabled = false;
      syncToolVisibilityDom(slug, r.is_public, r.is_locked);
      setToolStatus(detailWrap, r.is_public ? 'Page is now Public.' : 'Page is now Private.', 'ok');
    } else if (r.status === 403 && r.locked) {
      syncToolVisibilityDom(slug, visBtn.dataset.isPublic === '1', true);
      const archBtn = detailWrap?.querySelector('[data-tool-archive-open]');
      if (archBtn) archBtn.disabled = true;
      setToolStatus(detailWrap, r.error, 'err');
    } else {
      visBtn.disabled = false;
      setToolStatus(detailWrap, r.error, 'err');
    }
    return;
  }

  const archOpenBtn = e.target.closest('[data-tool-archive-open]');
  if (archOpenBtn) {
    e.preventDefault();
    if (archOpenBtn.disabled) return;
    const slug = archOpenBtn.dataset.toolArchiveOpen;
    const name = archOpenBtn.dataset.toolArchiveName || slug;
    const modal = document.getElementById('toolArchiveModal');
    const targetName = document.getElementById('toolArchiveTargetName');
    const confirmBtn = document.getElementById('toolArchiveConfirmBtn');
    const statusEl = document.getElementById('toolArchiveModalStatus');
    if (!modal || !confirmBtn) return;
    if (targetName) targetName.textContent = name;
    confirmBtn.dataset.toolArchiveConfirm = slug;
    confirmBtn.disabled = false;
    if (statusEl) statusEl.textContent = '';
    modal.hidden = false;
    return;
  }

  if (e.target.closest('[data-tool-archive-cancel]')) {
    e.preventDefault();
    closeToolArchiveModal();
    return;
  }

  const archConfirmBtn = e.target.closest('[data-tool-archive-confirm]');
  if (archConfirmBtn) {
    e.preventDefault();
    const slug = archConfirmBtn.dataset.toolArchiveConfirm;
    const statusEl = document.getElementById('toolArchiveModalStatus');
    if (!slug) return;
    if (!api.isLive) {
      if (statusEl) statusEl.textContent = 'Sample data mode — archiving runs only on a live business hub.';
      return;
    }
    archConfirmBtn.disabled = true;
    if (statusEl) statusEl.textContent = 'Archiving the page…';
    const r = await api.archiveTool(slug);
    if (page !== navGuard.current()) return;
    if (!r.ok) {
      archConfirmBtn.disabled = false;
      if (statusEl) statusEl.textContent = `Could not archive: ${r.error}`;
      return;
    }
    closeToolArchiveModal();
    toolsCatalogPages = toolsCatalogPages.filter(t => t.slug !== slug && t.id !== slug);
    setTools(toolsCatalogPages);
    const card = document.querySelector(`[data-tool-card="${CSS.escape(slug)}"]`);
    if (card) card.remove();
    const drawer = document.getElementById('toolPreviewDrawer');
    if (drawer) {
      drawer.hidden = false;
      drawer.innerHTML = `<div class="note">${icon('archive')}<span>Page archived. It is kept, not deleted, and no longer shown in Your Tools.</span></div>`;
    }
    const standaloneRoot = document.querySelector('[data-tools-standalone="1"]');
    if (standaloneRoot) {
      standaloneRoot.innerHTML = `<div class="card"><div class="empty">${icon('archive')}<div class="empty__title">Page archived</div><div class="empty__note">It is kept, not deleted, and no longer shown in Your Tools.</div><a class="btn btn--ghost" href="#/tools" style="margin-top:12px">${icon('arrow_back')}Back to Your Tools</a></div></div>`;
    }
    updateToolsFilterCounts();
    applyToolsFilter();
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
    cmdkResults.innerHTML = `<div class="cmdk__empty">${icon('search_off')}<span>No matching pages or items for this business.${searchNote ? ` ${esc(searchNote)}` : ''}</span></div>`;
    return;
  }
  let lastCat = null;
  // said above what was found too: the lead looked for may be one the search does not reach
  const reach = searchNote ? `<p class="cmdk__note">${esc(searchNote)}</p>` : '';
  cmdkResults.innerHTML = reach + cmdkFiltered.map((it, idx) => {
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

const searchLeads = new Map();          // id -> lead, as the search listed it (memory only)
let searchNote = '';                    // says how far the search reaches, when the business has more leads
let cmdkData = null;                    // what the search read, kept to add leads the page loads later
function indexSearch() {
  const { data, added } = withLoadedLeads(cmdkData.leads, loadedLeads());
  searchNote = leadSearchNote(data, added);
  for (const l of data?.leads || []) searchLeads.set(String(l.id ?? l.name), l);
  cmdkAllItems = buildSearchIndex({ nav: NAV, data: data ? { ...cmdkData, leads: data } : cmdkData });
}
async function hydrateCmdkData() {
  if (cmdkHydrated || cmdkHydrating) return cmdkHydrating;
  cmdkHydrating = (async () => {
    if (cmdkStatus) cmdkStatus.textContent = ADMIN ? 'Getting the list of clients ready…' : 'Getting your pages ready…';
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
    const [course, seoKeywords, seoReports, brandKit, leads, crm, sites, packs, toolsCatalog] = await Promise.all([
      safeGet('course.state'),
      safeGet('seo.keywords'),
      safeGet('seo.reports'),
      safeGet('brand.kit'),
      safeGet('leads.page'),
      safeGet('crm.pipeline'),
      api.isLive ? safeGet('website.sites') : Promise.resolve(null),
      api.isLive ? safeGet('biz.packs') : Promise.resolve(null),
      api.getToolsCatalog().then(r => (r.ok ? r.data : null)).catch(() => null)
    ]);
    if (course) data.course = course;
    if (seoKeywords) data.seoKeywords = seoKeywords;
    if (seoReports) data.seoReports = seoReports;
    if (brandKit) data.brandKit = brandKit;
    if (leads) data.leads = leads;
    if (crm) data.crm = crm;
    if (toolsCatalog) data.toolsCatalog = toolsCatalog;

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

    cmdkData = data;
    indexSearch();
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
  if (cmdkData) indexSearch();
  else if (!cmdkAllItems.length) cmdkAllItems = buildSearchIndex({ nav: NAV, data: {} });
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
  markNext(it.mark);
  if (it.external || /^https?:\/\//i.test(it.href)) {
    location.assign(it.href);
    return;
  }
  if (location.hash === it.href) { if (guard.ok()) route(); }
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
  if (e.key === 'Escape') {
    const toolModal = document.getElementById('toolArchiveModal');
    if (toolModal && !toolModal.hidden) {
      e.preventDefault();
      closeToolArchiveModal();
      return;
    }
  }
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

/* The name in the frame (menu, chip, initials, window title). Empty until it is known: an owner never reads a name
   that is not theirs. */
function sayBusiness(label, initials = '') {
  $('#railTenant').textContent = label;
  const sel = $('#tenantSel');
  if (sel) { sel.innerHTML = `<option>${esc(label)}</option>`; sel.disabled = true; }
  const chip = document.querySelector('.tenantchip');
  if (chip) chip.hidden = !label;
  const av = document.querySelector('.avatar');
  if (av) av.textContent = initials;
}

/* live shell: the business's own name (company record). Unknown name -> the address label, never the demo business. */
async function liveShell() {
  const prof = await api.get('business.profile');
  const label = prof.ok && prof.data.name ? prof.data.name : api.tenant();
  sayBusiness(label, (prof.ok && prof.data.initials) || label.slice(0, 2).toUpperCase());
  document.title = `${label} — JamDash`;
}

/* the menu again, once something it shows has arrived; before the first page there is no menu to redraw */
function redrawMenu() {
  if (!viewEl.dataset.route) return;
  const now = resolve(location.hash);
  renderRail(now.section, now.path);
}
/* The first Home render shares the shell's in-flight company profile. Revisits still revalidate. Nothing is drawn again
   when the page for this address already stands. */
async function firstPage() {
  if (navGuard.current() && viewEl.dataset.route === resolve(location.hash).path) return;
  await route({ keepCache: api.isLive && !lastRouteAt && location.hash === '#/home' });
}

(async function boot() {
  initTheme();
  embedState = applyEmbedMode(document, window);
  if (ADMIN) {
    // real client list: no demo business, no demo badge counts (badges stays {})
    document.documentElement.dataset.mode = 'admin';
    await adminShell().catch(() => {});
    if (!location.hash) location.hash = '#/home';
    if (!navGuard.current() || viewEl.dataset.route !== resolve(location.hash).path) await route();
    return;
  }
  if (api.isLive) {
    document.documentElement.dataset.mode = 'live';
    const dot = document.querySelector('.iconbtn__dot'); if (dot) dot.remove();   // no unread feed behind it yet
  } else {
    sayBusiness('Demo Insulation Co.', 'AD');      // the design demo only: nobody's own dashboard runs in this mode
    $('#railTenant').textContent = 'demo workspace';
  }
  if (!location.hash && api.isLive) history.replaceState(null, '', '#/home');
  else if (!location.hash) location.hash = '#/home';
  if (api.isLive) { liveShell().catch(() => {}); }
  else badges = await api.badges();
  if (api.isLive) {
    const bvPromise = shouldProbeBrandVision(api.tenant())
      ? api.get('brand.vision')
      : Promise.resolve({ ok: false, status: 403, code: 'brand_vision_not_enabled' });
    setBrandVisionVisible(false);                   // its page joins the menu when the server says it is switched on
    const brandPage = bvPromise.then(bv => { setBrandVisionVisible(isBrandVisionEnabledResponse(bv)); redrawMenu(); });
    const tools = hydrateToolsCatalogCache().then(redrawMenu);
    const menuState = hydrateNavState().then(redrawMenu).catch(() => {});
    await beforeFirstDraw(resolve(location.hash).path, [tools, brandPage.catch(() => {})], menuState);
  }
  const views = loadHubExtensions().then(redrawMenu);   // optional views from /hub/ext/manifest.json; fail-open, no-op when none
  if (location.hash === '#/home') await firstPage(); else await views;
  await views;
  await firstPage();           // a page opened while startup was waiting is already there; an address only an extension knows is not
})();

document.addEventListener('submit', e => {
  const f = e.target.closest && e.target.closest('[data-feed-form]');
  if (!f) return;
  e.preventDefault();
  const id = f.dataset.feedForm;
  const holder = viewEl.querySelector(`[data-feed-act="changes"][data-feed-id="${CSS.escape(id)}"]`);
  if (holder) feedAction(holder, 'comment', f.querySelector('textarea').value);
});

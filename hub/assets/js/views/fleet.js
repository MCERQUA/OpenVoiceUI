/* ==========================================================================
   fleet.js — JamDash on its OWN hostname (jamdash.jam-bot.com): the REAL client list.
   Added 2026-12-07 on the operator's order (the admin view still had mockup data instead of the real
   companies and info). Composes only from ui.js, so it inherits the shared design as-is.

   When it is on: only on jamdash.jam-bot.com (behind the operator login gate). Everywhere else
   nothing changes: localhost previews and browser-check stay on the fixture demo, and a business's own
   /hub/ stays live mode. globalThis.JAMDASH_ADMIN (true|false) exists ONLY so tests can drive it.

   Data: admin-data/clients.json, written by the operator's client-feed script (path set in its own deployment) from the
   registry, the client vaults, docker and each business's own Hub summary. Same login gate as the app,
   git-excluded here so real names never enter the repo. A failed read says so; it never falls back to
   the demo. Every business links to its own real Hub (https://<business>.jam-bot.com/hub/).
   ========================================================================== */

import { pageHead, tiles, block, table, pill, note, empty, esc, icon } from '../ui.js';
import { inTime } from '../api.js';

const FEED = 'admin-data/clients.json';

export function isAdminHost(loc = (typeof location !== 'undefined' ? location : null)) {
  const forced = globalThis.JAMDASH_ADMIN;
  if (forced === true || forced === false) return forced;
  return !!loc && String(loc.hostname || '').toLowerCase() === 'jamdash.jam-bot.com';
}

let feedP = null;
export function resetAdminFeedCache() {
  feedP = null;
}

export function loadAdminFeed() {
  if (!feedP) feedP = inTime(signal => fetch(FEED, { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' }, signal })
    .then(r => { if (!r.ok) throw new Error(`the client list answered ${r.status}`); return r.json(); }))
    .then(d => { if (!d || !Array.isArray(d.rows)) throw new Error('the client list is not in the expected shape'); return d; })
    .catch(e => { feedP = null; throw e; });
  return feedP;
}
const feed = loadAdminFeed;

const torontoTime = iso => {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return 'unknown time';
  return d.toLocaleString('en-US', { timeZone: 'America/Toronto', month: 'short', day: 'numeric',
    hour: 'numeric', minute: '2-digit' }) + ' Toronto';
};
const label = r => r.name || r.tenant;
const intOrDash = v => Number.isInteger(v) ? String(v) : '—';
const VERDICT = { ok: 'ok', warn: 'warn', bad: 'bad' };
const vpill = (text, v) => pill(text, VERDICT[v] || 'unknown');

function hubLink(r, path, text = 'Open Hub') {
  const href = r.hub_url + (path && path !== 'home' ? `#/${path}` : '');
  return `<a class="btn btn--ghost btn--sm" href="${esc(href)}">${icon('open_in_new')}${esc(text)}</a>`;
}
function nameCell(r) {
  const sub = r.group === 'accounts' ? (r.group_why || '') : (r.name_flag ? `name ${r.name_flag}` : r.address);
  return `<div class="cell-strong">${esc(label(r))}</div><div class="muted" style="font-size:12.5px">${esc(sub)}</div>`;
}
function siteCell(r) {
  if (!r.website) return '<span class="muted">not on file</span>';
  const w = r.website_check || {};
  const state = w.up === true ? pill('answering', 'ok') : w.up === false ? pill('not answering', 'bad') : pill('not checked', 'unknown');
  return `<a href="https://${esc(r.website)}" target="_blank" rel="noopener" style="word-break:break-all">${esc(r.website)}</a><div>${state}</div>`;
}
function hubSec(r, name) { return r.hub && r.hub.summary_ok ? (r.hub.sections[name] || null) : null; }
function statusCell(r) {
  const e = (r.engine || {}).voice_ui;
  if (!e || e.state !== 'running') return `${engineCell(r)} <div class="muted" style="font-size:12.5px">voice engine container</div>`;
  const h = r.hub || {};
  if (!h.summary_ok) return `${pill('cannot read', 'unknown')} <span class="muted" style="font-size:12.5px">${esc(h.reason || '')}</span>`;
  const o = h.overall || {};
  return `${vpill(o.verdict === 'ok' ? 'all good' : o.verdict === 'warn' ? 'needs a look' : o.verdict === 'bad' ? 'problem' : 'partly unknown', o.verdict)}
    <div class="muted" style="font-size:12.5px">${esc(o.reason || '')}</div>`;
}
function engineCell(r) {
  const e = (r.engine || {}).voice_ui;
  if (!e) return pill(r.engine && r.engine.reason ? 'cannot read' : 'no container', 'unknown');
  const kind = e.state !== 'running' ? 'bad' : e.health && e.health !== 'healthy' ? 'warn' : 'ok';
  return pill(e.state === 'running' ? (e.health || 'running') : e.state, kind);
}

const COLS_CLIENTS = [
  { label: 'Business', html: true, get: nameCell },
  { label: 'Website', html: true, get: siteCell },
  { label: 'New leads', num: true, get: r => intOrDash((hubSec(r, 'leads') || {}).new) },
  { label: 'Customers', num: true, get: r => intOrDash((hubSec(r, 'customers') || {}).customers) },
  { label: 'Open jobs', num: true, get: r => intOrDash((hubSec(r, 'jobs') || {}).open) },
  { label: 'Status', html: true, get: statusCell },
  { label: '', html: true, get: r => hubLink(r, 'home') }
];

function failed(err) {
  return `<div class="card">${empty({ icon: 'cloud_off', title: 'Can’t show the client list right now',
    note: `Reason: ${err && err.message ? err.message : err}. No sample data is shown in its place.` })}</div>`;
}

async function home() {
  let d;
  try { d = await feed(); } catch (e) { return pageHead({ title: 'Your clients' }) + failed(e); }
  const t = d.totals || {};
  const clients = d.rows.filter(r => r.group === 'clients');
  const accounts = d.rows.filter(r => r.group !== 'clients');
  const of = (a, b) => `${intOrDash(a)} of ${intOrDash(b)}`;
  const kpi = (value, display, state, labelText, ic, noteText) =>
    ({ value, display, state, label: labelText, icon: ic, note: noteText });
  return `
  ${pageHead({
    eyebrow: `Measured ${torontoTime(d.generated_at)}`,
    title: 'Your clients',
    sub: 'Every JamBot business, read from the live system. Open any one to see its own Hub with its real numbers.'
  })}
  ${tiles([
    kpi(t.clients, intOrDash(t.clients), 'ok', 'Client businesses', 'storefront', `${intOrDash(t.accounts)} more are Mike’s own or personal accounts`),
    kpi(t.engines_running, of(t.engines_running, t.population), t.engines_running === t.population ? 'ok' : 'bad', 'Engines running', 'dns', 'Voice + agent containers on the server'),
    kpi(t.hubs_answering, of(t.hubs_answering, t.population), t.hubs_answering === t.population ? 'ok' : 'warn', 'Hubs answering', 'space_dashboard', `${intOrDash(t.hubs_gated)} refuse anyone not signed in`),
    kpi(t.websites_up, of(t.websites_up, t.websites_on_file), t.websites_up === t.websites_on_file ? 'ok' : 'warn', 'Websites answering', 'language', 'Of the client websites on file'),
    kpi(t.new_leads, intOrDash(t.new_leads), t.new_leads > 0 ? 'warn' : 'ok', 'New leads not contacted', 'contact_phone',
      t.new_leads_unmeasured > 0 ? `${t.new_leads_unmeasured} business${t.new_leads_unmeasured === 1 ? '' : 'es'} could not be read, not counted` : 'Across all client businesses')
  ])}
  ${block({ title: `Client businesses (${clients.length})`, icon: 'storefront', flush: true,
    body: table({ cols: COLS_CLIENTS, rows: clients, empty: { icon: 'storefront', title: 'No client businesses in the list' } }) })}
  ${block({ title: `Mike’s own and personal accounts (${accounts.length})`, icon: 'person', flush: true,
    body: table({ cols: COLS_CLIENTS, rows: accounts, empty: { icon: 'person', title: 'None' } }) })}
  ${note('Numbers come from each business’s own Hub on this run; “—” means it was not measured, never zero. ' +
    'Names and websites come from the client vaults. Nothing on this page is sample data.')}`;
}

/* Every other menu page: the same real list, each business linking straight to that page in its own Hub. */
const SECTION_COL = {
  customers: { label: 'New leads', get: r => intOrDash((hubSec(r, 'leads') || {}).new) },
  found: { label: 'SEO', html: true, get: r => { const s = hubSec(r, 'seo'); return s ? vpill(s.reason || s.state || '—', s.verdict) : '—'; } },
  plan: null
};
async function sectionPage({ section, page, path }) {
  let d;
  try { d = await feed(); } catch (e) { return pageHead({ title: page.label }) + failed(e); }
  const clients = d.rows.filter(r => r.group === 'clients');
  const extra = SECTION_COL[section.id];
  const cols = [
    { label: 'Business', html: true, get: nameCell },
    ...(extra ? [{ num: !extra.html, ...extra }] : []),
    { label: '', html: true, get: r => hubLink(r, path, `Open ${page.label === 'Overview' ? section.label : page.label}`) }
  ];
  return `
  ${pageHead({
    eyebrow: `${section.label} · measured ${torontoTime(d.generated_at)}`,
    title: page.label === 'Overview' ? section.label : page.label,
    sub: `Each business has its own ${page.label === 'Overview' ? section.label : page.label} page with its real data. Pick one to open it.`
  })}
  ${block({ title: `Client businesses (${clients.length})`, icon: section.icon || 'storefront', flush: true,
    body: table({ cols, rows: clients, empty: { icon: 'storefront', title: 'No client businesses in the list' } }) })}`;
}

export async function adminView(ctx) {
  return ctx.path === 'home' || ctx.section.id === 'home' ? home() : sectionPage(ctx);
}

/* Shell for the admin host: no demo business, no demo badges, no fake initials. The workspace chip lists
   the real businesses; choosing one opens its own Hub. */
export async function adminShell() {
  const railTenant = document.querySelector('#railTenant');
  const sel = document.querySelector('#tenantSel');
  const av = document.querySelector('.avatar');
  const dot = document.querySelector('.iconbtn__dot');
  const privacy = document.querySelector('.cmdk__privacy');
  if (railTenant) railTenant.textContent = 'All clients';
  if (av) av.textContent = '';
  if (dot) dot.remove();                      // no notification feed behind it on this host
  if (privacy) privacy.textContent = 'All clients are searched';
  document.title = 'JamDash — all clients';
  if (sel) { sel.innerHTML = '<option>All clients</option>'; sel.disabled = true; }
  const chip = document.querySelector('.tenantchip');
  if (chip) chip.hidden = false;
  let d;
  try { d = await feed(); } catch (e) { return; }
  const clients = d.rows.filter(r => r.group === 'clients');
  if (railTenant) railTenant.textContent = `All clients (${clients.length})`;
  if (!sel) return;
  sel.innerHTML = `<option value="">All clients (${clients.length})</option>` +
    clients.map(r => `<option value="${esc(r.hub_url)}">${esc(label(r))}</option>`).join('');
  sel.disabled = false;
  if (!sel.dataset.adminBound) {
    sel.dataset.adminBound = '1';
    sel.addEventListener('change', () => { if (sel.value) location.assign(sel.value); });
  }
}

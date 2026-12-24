/* ==========================================================================
   api.js — THE DATA ADAPTER. This is the plug-in point.

   Every view asks for data by a LOGICAL KEY ('leads.stats'), never by URL.
   Each key declares both a fixture path (today) and the real endpoint
   (tomorrow). Flipping MODE to 'live' switches the whole app over; no view
   changes. Keys whose `live` is null are the ones with no backing system yet —
   they are honestly marked and will render as `unknown`, not as zero.

   Backing-system status as measured 2026-08-25 — see
   docs/jambot/client-dashboard-architecture.md for the evidence behind each.
   ========================================================================== */

import { readCompleteList, verifyPipeline, requireOwnRows } from './complete-lists.js';
import { normalize, ADAPTERS, buildCatalogSummary, NEW_LEADS, leadsWaiting } from './adapters.js';
import { setBusinessZone, zoneUnread, browserZone } from './dates.js';
import { signInFirst } from './ui.js';

/* MODE — 'fixture' | 'live', decided ONCE at load from where the app is served:
     - live    on a tenant's own address under /hub/ (https://<tenant>.jam-bot.com/hub/), where the
               OVU container serves the Hub and /api/biz/v1 is same-origin with the owner's Clerk session.
     - fixture everywhere else: jamdash.jam-bot.com (the design sandbox), localhost, file previews.
   globalThis.JAMDASH_MODE ('live'|'fixture') exists ONLY so tests/tools (node harness, Playwright
   init script) can drive a mode explicitly; the browser itself never sets it. No URL parameter can
   switch a real page into live mode or out of it. */
const SANDBOX_HOSTS = new Set(['jamdash.jam-bot.com', 'www.jam-bot.com', 'jam-bot.com']);
export function detectMode(loc = (typeof location !== 'undefined' ? location : null)) {
  const forced = globalThis.JAMDASH_MODE;
  if (forced === 'live' || forced === 'fixture') return forced;
  if (!loc) return 'fixture';
  const host = String(loc.hostname || '').toLowerCase();
  const path = String(loc.pathname || '');
  const tenantHost = /^[a-z0-9-]{1,40}\.jam-bot\.com$/.test(host) && !SANDBOX_HOSTS.has(host);
  const underHub = path === '/hub' || path.startsWith('/hub/');
  return tenantHost && underHub ? 'live' : 'fixture';
}
export const MODE = detectMode();
export const isLive = MODE === 'live';
const BASE = globalThis.JAMDASH_API_BASE || '/social-api/api';   // :6350 behind nginx, same-origin
// Separate business-record backend (jb.js / /jb/v1/sdk.md): Clerk-session auth, same-origin,
// company/contact/lead/job/estimate/line_item/invoice/payment/cost_entry/time_entry/product/
// stock_move/document/event/task/person. Distinct from BASE above — leave BASE alone.
const BIZ_BASE = globalThis.JAMDASH_BIZ_API_BASE || '/api/biz/v1';
// Connector Card endpoints live in OVU itself (same-origin, Clerk-session auth, no tenant param).
// Distinct from :6350 BASE above — leave BASE alone.
const CONNECT_BASE = globalThis.JAMDASH_CONNECT_API_BASE || '/api/connect/v1';
const ADS_BASE = `${BASE}/ads/v1`;   // the platform ads store, same-origin like BASE
const FIXTURES = 'data';

/* tenant: in live mode the server derives it from the HOSTNAME and rejects a
   mismatched ?tenant= (requireTenant). We never send it as a trust token —
   it is display-only here. */
export function tenant() {
  if (MODE !== 'live') return 'demo';
  // explicit tenant for tests / tools only; the browser derives it from the host label
  const forced = globalThis.JAMDASH_TENANT;
  if (forced && /^[a-z0-9-]{1,32}$/.test(forced)) return forced;
  const host = typeof location !== 'undefined' ? location.hostname.split('.')[0] : '';
  return host && host !== 'localhost' ? host : 'demo';
}

/* --------------------------------------------------------------------------
   THE REGISTRY. ready:
     'live'    backing system verified serving per-tenant JSON today
     'partial' real data exists but coverage is thin or needs an indexer
     'none'    nothing behind it yet — must render unknown, never a number
   -------------------------------------------------------------------------- */
export const SOURCES = {
  /* THE HUB SUMMARY (OVU services/biz/hub.py, GET /api/biz/v1/hub/home): one call, a tile per
     section (customers jobs money team inventory leads seo site), each with counts + verdict
     ok|warn|bad|unknown + state live|empty|unreachable|not_built|sandbox + a plain reason.
     Live mode only: the fixture Home keeps its demo layout (fixture:null). */
  'hub.summary':     { live:`${BIZ_BASE}/hub/home`,    fixture:null,                 ready:'live' },
  // the business's own name + brand colours (biz/v1 company record); display only
  'business.profile':{ live:[[`${BIZ_BASE}/company`, { limit: 1 }]], fixture:null,    ready:'live' },
  'account.state':   { live:null,                         fixture:'account-state.json', ready:'partial',
                       note:'ACCOUNT-STATE.md is markdown; needs a JSON emitter (Phase 0)' },
  'course.state':    { live:`${BASE}/course/state`,       fixture:'course.json',        ready:'live' },
  // spam checklist: per-business tenant-scoped endpoint (GET /api/biz/v1/spam/checklist),
  // fed from docs/jambot/client-spam-reduction-checklist.md + each tenant's own measured audit state.
  // spam caught + Spam folder: the business's own leads whose status is "spam", read through the common backend
  // (GET /api/biz/v1/lead?where={"status":"spam"}, tenant bound server-side, paged to the end with all:true). Same list for the
  // Spam page counts and the folder, so "See all N" always matches what the folder shows.
  'spam.caught':     { live:[[`${BIZ_BASE}/lead`, { where: JSON.stringify({ status: 'spam' }), all: true, limit: 500, sort: '-received_at' }]],
                                                          fixture:null,                 ready:'live' },
  'spam.folder':     { live:[[`${BIZ_BASE}/lead`, { where: JSON.stringify({ status: 'spam' }), all: true, limit: 500, sort: '-received_at' }]],
                                                          fixture:null,                 ready:'live' },
  // spam phone calls: counts + newest calls flagged spam from the business's own recorded line (404 = no line / no records)
  'spam.calls':      { live:`${BIZ_BASE}/spam/calls`,   fixture:null,                 ready:'live' },
  'spam.checklist':  { live:`${BIZ_BASE}/spam/checklist`, fixture:'spam-checklist.json', ready:'live' },
  'course.next':     { live:`${BASE}/course/next`,        fixture:'course-next.json',   ready:'live' },
  'seo.snapshots':   { live:`${BASE}/seo/snapshots`,      fixture:'seo.json',           ready:'live',
                       needsDomain:true },
  // 30-day snapshot history & computed deltas (shares rawCache with seo.snapshots — zero extra network call)
  'seo.history':     { live:`${BASE}/seo/snapshots`,      fixture:null,                 ready:'live',
                       needsDomain:true },
  // accumulated keyword ranks (newest first as served; each row carries its own queriedAt, so it can be stale)
  'seo.keywords':    { live:`${BASE}/seo/accumulated/keywords`, fixture:null,          ready:'live',
                       needsDomain:true },
  'seo.local':       { live:`${BASE}/seo/accumulated/local`, fixture:null,             ready:'live',
                       needsDomain:true },
  'seo.backlinks':   { live:`${BASE}/seo/accumulated/backlinks`, fixture:null,         ready:'live',
                       needsDomain:true },
  'seo.reports':     { live:`${BASE}/seo/reports`,        fixture:'seo-reports.json',   ready:'live' },
  'seo.audits':      { live:`${BASE}/seo/accumulated/audits`, fixture:null,            ready:'live',
                       needsDomain:true },
  'seo.competitors': { live:`${BASE}/seo/accumulated/competitors`, fixture:null,       ready:'live',
                       needsDomain:true },
  'seo.alerts':      { live:`${BASE}/seo/alerts`,         fixture:null,                ready:'live',
                       needsDomain:true },
  'seo.tracked':     { live:`${BASE}/seo/tracked-keywords`, fixture:null,              ready:'live',
                       needsDomain:true },
  'seo.ai':          { live:[`${BASE}/seo/accumulated/content-monitor`, [`${BASE}/seo/history`, { tool: 'ai_visibility' }]],
                                                          fixture:null,                ready:'live',
                       needsDomain:true },
  'seo.localGrid':   { live:`${BASE}/seo/local-grid/runs`, fixture:null,               ready:'live',
                       needsDomain:true },
  // leads.stats = the server's counts + the newest rows (Home names the newest lead and calls it), test entries left out
  'leads.stats':     { live:[`${BASE}/leads/stats`, [`${BASE}/leads`, { limit: 4, exclude_test: true }]],
                                                          fixture:'leads.json',         ready:'live' },
  'leads.list':      { live:[[`${BASE}/leads`, { all: true, limit: 500, exclude_test: true }]],
                                                          fixture:'leads-list.json',    ready:'live' },
  // one page of the lead list (50), newest first; params: status, offset. The Leads page adds pages on "Show more".
  'leads.page':      { live:[[`${BASE}/leads`, { limit: 50, exclude_test: true }]],
                                                          fixture:'leads-list.json',    ready:'live' },
  // kanban pipeline, built from two biz/v1 collections (contact for names, job for stage/status)
  'crm.pipeline':    { live:[[`${BIZ_BASE}/contact`, { all: true, limit: 200, sort: '-updated_at' }],
                             [`${BIZ_BASE}/job`, { all: true, limit: 200, sort: '-updated_at' }],
                             `${BIZ_BASE}/contact/aggregate`, [`${BIZ_BASE}/job/aggregate`, { group_by: 'status' }]],
                                                          fixture:'crm.json',         ready:'live' },
  'social.pending':  { live:null,                         fixture:'social.json',        ready:'partial',
                       note:'OneUp retired; social connects via Postiz proxy and pack:social' },
  /* Top-level Social Media section (Wave-1 PR3): strictly Clerk-authenticated same-origin
     /api/biz/v1/packs + /api/biz/v1/soc/* per caller tenant. Zero :6350 /social-api/api/social/*
     calls, zero unauthenticated feeds, zero fixtures in live mode. */
  'biz.packs':        { live:`${BIZ_BASE}/packs`,            fixture:null, ready:'live',
                        note:'Enabled biz/v1 packs for this business' },
  'soc.posts':        { live:[[`${BIZ_BASE}/soc/posts`, { view: 'all' }]], fixture:null, ready:'live',
                        note:'Social posts via Clerk-authenticated /api/biz/v1/soc/posts' },
  'soc.calendar':     { live:`${BIZ_BASE}/soc/calendar`,     fixture:null, ready:'live',
                        note:'Social calendar via Clerk-authenticated /api/biz/v1/soc/calendar' },
  'soc.integrations': { live:`${BIZ_BASE}/soc/integrations`, fixture:null, ready:'live',
                        note:'Connected social accounts via Clerk-authenticated /api/biz/v1/soc/integrations' },
  'soc.settings':     { live:`${BIZ_BASE}/soc/settings`,     fixture:null, ready:'live',
                        note:'Social settings via Clerk-authenticated /api/biz/v1/soc/settings' },
  'media.state':     { live:`${BIZ_BASE}/media/uploads`,  fixture:'media.json',         ready:'live',
                       note:'Per-tenant uploaded media index (images, audio, video, docs) from /api/biz/v1/media/uploads' },
  'brand.kit':       { live:`${BIZ_BASE}/brand-kit`,      fixture:'brand.json',         ready:'live',
                       note:'Per-tenant brand kit from server-side uploads/ (/api/biz/v1/brand-kit)' },
  'brand.vision':    { live:`${BIZ_BASE}/brand/vision`,   fixture:null,                 ready:'live',
                       note:'JamBot internal brand/vision/journey view (Step 1, test-dev only, /api/biz/v1/brand/vision)' },
  'content.articles':{ live:null,                         fixture:null,                 ready:'live',
                       note:'Tenant website articles via api.getWebsiteArticles(domainFolder)' },
  'content.qc':      { live:null,                         fixture:null,                 ready:'live',
                       note:'Tenant website article QC via api.getWebsiteQc(domainFolder)' },
  'content.calendar':{ live:null,                         fixture:null,                 ready:'live',
                       note:'Tenant website content automation & sessions via api.getWebsiteCalendar(domainFolder)' },
  'articles.index':  { live:null,                         fixture:'articles.json',      ready:'none',
                       note:'~92 files on disk, no index exists' },
  'website.builds':  { live:null,                         fixture:'website.json',       ready:'partial',
                       note:'superseded in live mode by website.sites (/api/websites/available)' },
  'website.sites':   { live:`${BASE}/websites/available`, fixture:null,                 ready:'live' },
  'ask.requests':    { live:[[`${BIZ_BASE}/task`, { where: JSON.stringify({ hub_ask: true }), limit: 50, sort: '-created_at' }]],
                       fixture:null,                      ready:'live' },
  'ask.history':     { live:`${BIZ_BASE}/ask/history`,    fixture:null,                 ready:'live',
                       note:'redacted tenant-scoped conversation transcripts and hub asks from /api/biz/v1/ask/history' },
  'calendar.items':  { live:null,                         fixture:'calendar.json',      ready:'none',
                       note:'NO calendar exists anywhere — zero future-dated items fleet-wide' },
  'jobs.list':       { live:[[`${BIZ_BASE}/job`, { all: true, limit: 200, sort: '-updated_at', include: 'contact' }]],
                                                          fixture:'jobs.json',          ready:'live' },
  'estimates.list':  { live:[[`${BIZ_BASE}/estimate`, { all: true, limit: 200, sort: '-updated_at', include: 'contact' }],
                             [`${BIZ_BASE}/line_item`, { where: JSON.stringify({ parent_collection: 'estimate' }), all: true, limit: 500 }]],
                                                          fixture:'quotes.json',        ready:'live',
                       note:'Quotes/estimates and estimate line items from /api/biz/v1/estimate + /line_item (server-filtered parent_collection=estimate)' },
  'billing.summary': { live:null,                         fixture:null,                 ready:'none',
                       note:'no client billing system exists' },
  'traffic.gsc':     { live:null,                         fixture:null,                 ready:'none',
                       note:'Search Console / Analytics were never wired — no credentials' },

  /* general-business additions (2026-09-28) — every key below is ready:'none'
     because nothing on the box backs any of them yet. Added so the structure
     is visible and views never need to change when a real system lands. */
  /* ADVERTISING (2026-11-30). Measured numbers: the platform ads store (/api/ads/v1, filled only by the host's
     read-only collector for tenants in the ads registry); the hub summary's `ads` section says whether this business
     has any. The human-authored half (settings, owner requests, updates, test board, go-live) is pack:ads records in
     the business's own store, switched on per business: a 404 there means "not switched on", never an error to hide.
     Every key is live-only (no fixture), so the demo sandbox shows the honest empty states. */
  'ads.board':     { live:`${BIZ_BASE}/ads/board`, fixture:null, ready:'live' },
  'ads.config':    { live:[[`${BIZ_BASE}/ads_config`, { limit: 1 }]], fixture:null, ready:'live' },
  'ads.results':   { live:[[`${ADS_BASE}/tables/campaigns`, { limit: 5000 }],
                           [`${ADS_BASE}/tables/campaign_by_date`, { limit: 5000 }]], fixture:null, ready:'live' },
  'ads.terms':     { live:[[`${ADS_BASE}/tables/search_terms`, { limit: 5000 }]], fixture:null, ready:'live' },
  'ads.adtext':    { live:[[`${ADS_BASE}/tables/ads`, { limit: 200 }]], fixture:null, ready:'live' },
  'ads.share':     { live:[[`${ADS_BASE}/tables/impression_share_by_date`, { limit: 5000 }]], fixture:null, ready:'live' },
  'ads.segments':  { live:[[`${ADS_BASE}/tables/segment_by_date`, { limit: 5000 }]], fixture:null, ready:'live' },
  'ads.keywords':  { live:[[`${ADS_BASE}/tables/keywords`, { limit: 2000 }]], fixture:null, ready:'live' },
  'ads.adquality': { live:[[`${ADS_BASE}/tables/ads`, { limit: 200 }]], fixture:null, ready:'live' },
  'ads.tracking':  { live:[[`${ADS_BASE}/tables/conversion_actions`, { limit: 200 }],
                           [`${ADS_BASE}/tables/conversion_by_date`, { limit: 5000 }]], fixture:null, ready:'live' },
  'ads.requests':  { live:[[`${BIZ_BASE}/task`, { where: JSON.stringify({ ads_request: true }), limit: 200, sort: '-updated_at' }]],
                     fixture:null, ready:'live' },
  // Your Tools catalog (primary live endpoint: merged canvas-manifest + app_pages; fixture has test_data:true)
  'tools.catalog': { live:`${BIZ_BASE}/tools/catalog`, fixture:'tools-catalog.json', ready:'live',
                     note:'Unified tenant canvas & business tools catalog from /api/biz/v1/tools/catalog' },
  // legacy registry/pages fallback for older backends (live only; no demo equivalent)
  'tools.pages':   { live:`${BIZ_BASE}/registry/pages`, fixture:null, ready:'live' },
  'ads.updates':   { live:[[`${BIZ_BASE}/ads_update`, { limit: 200, sort: '-created_at' }]], fixture:null, ready:'live' },
  'ads.tests':     { live:[[`${BIZ_BASE}/ads_experiment`, { limit: 200, sort: '-updated_at' }]], fixture:null, ready:'live' },
  'ads.golive':    { live:[[`${BIZ_BASE}/ads_go_live_step`, { limit: 200, sort: 'n' }]], fixture:null, ready:'live' },
  // what is still owed on each invoice, worked out by the server: the same figures Home shows
  'money.balances':  { live:`${BIZ_BASE}/money/balances`, fixture:null, ready:'live' },
  'finance.overview': { live:[[`${BIZ_BASE}/payment`, { all: true, limit: 500, sort: '-paid_at' }], [`${BIZ_BASE}/cost_entry`, { all: true, limit: 500, sort: '-date' }], [`${BIZ_BASE}/invoice`, { all: true, limit: 200, sort: '-updated_at' }]],
                        fixture:null, ready:'live', note:'revenue, expenses, net and recent transactions computed from /api/biz/v1/payment, /cost_entry and /invoice' },
  'finance.pnl':      { live:[[`${BIZ_BASE}/payment`, { all: true, limit: 500, sort: '-paid_at' }], [`${BIZ_BASE}/cost_entry`, { all: true, limit: 500, sort: '-date' }]],
                        fixture:null, ready:'live', note:'month-by-month revenue, expenses and net computed from /api/biz/v1/payment + /cost_entry (accounting import remains separate)' },
  'finance.invoices': { live:null, fixture:null, ready:'none', note:'no client-side invoicing system exists (distinct from Account > Billing, which is JamBot billing the client)' },
  'finance.expenses': { live:[[`${BIZ_BASE}/cost_entry`, { all: true, limit: 500, sort: '-date' }]],
                        fixture:null, ready:'live', note:'recorded business expenses from /api/biz/v1/cost_entry' },
  'finance.vendors':  { live:[[`${BIZ_BASE}/contact`, { all: true, limit: 200, sort: 'name' }]],
                        fixture:null, ready:'live', note:'suppliers and vendors from /api/biz/v1/contact filtered strictly to type in (supplier, vendor)' },
  'finance.tax':      { live:[[`${BIZ_BASE}/tax_filing`, { all: true, limit: 200, sort: '-due_on' }], [`${BIZ_BASE}/invoice`, { all: true, limit: 500, sort: '-issued_on' }], [`${BIZ_BASE}/cost_entry`, { all: true, limit: 500, sort: '-date' }], [`${BIZ_BASE}/money/balances`, {}]],
                        fixture:null, ready:'live', note:'tax tracking from /api/biz/v1/tax_filing, /invoice (tax_amount) and /cost_entry (tax_amount); tracking only, never files or pays' },
  'inventory.products':{ live:[[`${BIZ_BASE}/product`, { all: true, limit: 200, sort: 'name' }]], fixture:null, ready:'live',
                         note:'fixture mode: no product catalog in the demo; live: the business\'s own product records' },
  'inventory.stock':  { live:[[`${BIZ_BASE}/product`, { all: true, limit: 200, sort: 'name' }], [`${BIZ_BASE}/stock_move`, { all: true, limit: 500, sort: '-date' }]],
                        fixture:null, ready:'live', note:'computed stock levels and low-stock alerts from /api/biz/v1/product + /api/biz/v1/stock_move' },
  'schedule.items':   { live:[[`${BIZ_BASE}/job`, { all: true, limit: 200, sort: '-updated_at' }], [`${BIZ_BASE}/event`, { all: true, limit: 200, sort: '-date' }]],
                        fixture:null, ready:'live', note:'scheduled jobs (scheduled_at) and calendar events from /api/biz/v1/job + /api/biz/v1/event' },
  'schedule.appointments': { live:null, fixture:null, ready:'none', note:'no booking/appointments system exists (distinct from Content > Calendar, which is the marketing content calendar)' },
  'support.tickets':  { live:`${BIZ_BASE}/support/tickets`, fixture:null, ready:'live', note:'per-tenant support ticket slice from /api/biz/v1/support/tickets' },
  'account.staffSchedule': { live:[[`${BIZ_BASE}/time_entry`, { all: true, limit: 200, sort: '-date' }], [`${BIZ_BASE}/person`, { all: true, limit: 200 }], [`${BIZ_BASE}/job`, { all: true, limit: 200 }]],
                             fixture:null, ready:'live', note:'crew hours and logged shifts from /api/biz/v1/time_entry, /person and /job (payroll rates remain unbacked)' },
  'account.locations':{ live:[[`${BIZ_BASE}/company`, { limit: 1 }]], fixture:null, ready:'live', note:'primary business location, service areas, ZIPs, hours and timezone from /api/biz/v1/company' },
  'account.autonomy': { live:`${BIZ_BASE}/autonomy`, fixture:null, ready:'live', note:'per-tenant social approval rules, ads guard summary and hard-stop rails from /api/biz/v1/autonomy' },

  /* team comms (2026-09-30, design brief) — fixtures show the structure:
     roster, employer↔employee threads with attachments, shared-file index.
     A real build needs message persistence, file storage and an
     employee-facing surface (login or SMS/email bridge) — host wires it. */
  'team.roster':  { live:[[`${BIZ_BASE}/person`, { all: true, limit: 200 }]], fixture:'team.json', ready:'live' },
  'team.threads': { live:[[`${BIZ_BASE}/team_message`, { all: true, limit: 200, sort: '-created_at' }], [`${BIZ_BASE}/person`, { all: true, limit: 200 }]], fixture:'team.json', ready:'live', note:'read-only Phase 1 team messages from /api/biz/v1/team_message + /person' },
  'team.files':   { live:[[`${BIZ_BASE}/files`, { all: true, limit: 200 }]], fixture:'team.json', ready:'live', note:'tenant-scoped stored files from /api/biz/v1/files' },

  /* payments (2026-09-30, design brief) — the "get paid" surface, distinct
     from Finances (the accounting view). A Stripe-class processor is the
     intended backing: links charge cards, invoices carry Pay Now, payouts
     batch to the bank. Host wires it when the client picks a processor. */
  /* payments.summary: live = the hub summary's money section (server-side sums over EVERY invoice
     and payment, not a page of rows). nextPayout/avgDaysToPay/sharePaidByCard have no backing
     (no payout/banking collection) and come back null -> rendered "not connected". */
  'payments.summary':  { live:`${BIZ_BASE}/hub/home`, fixture:'payments.json', ready:'partial',
                       note:'collected/awaiting/overdue come from your invoices and payments; payouts and ' +
                            'card share are ready once a payment processor is linked' },
  'payments.recent':   { live:[[`${BIZ_BASE}/payment`, { limit: 6, sort: '-paid_at' }]], fixture:null, ready:'live' },
  'payments.invoices': { live:[[`${BIZ_BASE}/invoice`, { all: true, limit: 200, sort: '-updated_at', include: 'contact' }]],
                       fixture:'payments.json', ready:'live' },
  'payments.links':    { live:null, fixture:'payments.json', ready:'none',
                       note:'no payment-link collection in the biz/v1 SDK (company/contact/lead/job/estimate/line_item/' +
                            'invoice/payment/cost_entry/time_entry/product/stock_move/document/event/task/person)' },
  'payments.payouts':  { live:null, fixture:'payments.json', ready:'none',
                       note:'no payout/banking collection in the biz/v1 SDK — payment records exist but nothing models a bank deposit batch' },

  /* Takeoffs (JamDash x Takeoff P0 rev4 contract, /api/biz/v1/takeoff/...).
     Live mode reads OpenVoiceUI routes/biz_takeoff.py and NEVER falls back to fixtures.
     Fixture mode reads public/data/takeoffs.json + takeoff-job.json (all marked test_data: true). */
  'takeoff.list':      { live:`${BIZ_BASE}/takeoff/jobs`, fixture:'takeoffs.json', ready:'live',
                         note:'Per-tenant takeoff job list from /api/biz/v1/takeoff/jobs' },
  'takeoff.archive':   { live:`${BIZ_BASE}/takeoff/archive`, fixture:null, ready:'live',
                         note:'Unified per-tenant Takeoffs & Quotes archive (new system, business/jobs.json, canvas-pages/*takeoff*.html)' },
  'takeoff.get':       { live:`${BIZ_BASE}/takeoff/jobs/:job`, fixture:'takeoff-job.json', ready:'live',
                         note:'Single takeoff job detail via api.getTakeoffJob(jobId) -> /api/biz/v1/takeoff/jobs/<job>' },
  'takeoff.revDetail': { live:`${BIZ_BASE}/takeoff/jobs/:job/rev/:rev`, fixture:null, ready:'live',
                         note:'Per-revision detail via api.getTakeoffRevDetail(jobId, rev) -> /api/biz/v1/takeoff/jobs/<job>/rev/<rev>' },
  'takeoff.status':    { live:`${BIZ_BASE}/takeoff/jobs/:job/status`, fixture:null, ready:'live',
                         note:'Server-reported job progress via api.getTakeoffStatus(jobId) -> /api/biz/v1/takeoff/jobs/<job>/status' }
};

let cache = new Map();
let rawCache = new Map();   // one network read per URL+params per page load (hub summary feeds several keys)

/* Same-origin GET with the owner's Clerk session cookie.
   - /api/biz/v1 is NEVER sent a tenant: the backend takes it from its container and refuses any
     request that names one (400 tenant_param_refused).
   - the :6350 platform API (BASE) gets the display tenant, which its requireTenant checks against
     the hostname (a mismatch is refused there, so it is never a trust token).
   Errors carry a plain reason the views can show; HTTP status is kept on err.status. */
export class LiveError extends Error {
  constructor(message, status, code) { super(message); this.name = 'LiveError'; this.status = status; if (code) this.code = code; }
}
function plainHttp(status) {
  if (status === 401) return 'you are signed out — sign in again to see this';
  if (status === 403) return 'this account is not allowed to see this business';
  if (status === 404) return 'this part of the system is not switched on for your business yet';
  if (status === 501) return 'this part of the system is not built yet';
  if (status >= 500) return 'the server had a problem answering';
  return `the server answered ${status}`;
}
/** Why a write was refused: the server's own sentence, or ours. A lapsed sign-in has one sentence everywhere. */
const whyNot = (status, said) => (status === 401 ? signInFirst() : said || plainHttp(status));

/* Every read goes through here. A read that has not answered in time is "could not load" with "Try again", never
   "loading" for ever. Writes and uploads are not cut off: a half-known
   write is worse than a slow one, and a large plan set takes minutes. */
export const READ_LIMIT_MS = 30000;
export async function inTime(job) {
  const ctl = new AbortController();
  let timer;
  const late = new Promise((_, no) => {
    timer = setTimeout(() => { no(new LiveError('the server took too long to answer', 0)); ctl.abort(); }, READ_LIMIT_MS);
  });
  try { return await Promise.race([job(ctl.signal), late]); }
  finally { clearTimeout(timer); }
}
/* {res, j}: the answer and its body (null when it is not data), both inside the limit */
const readJson = (fetchImpl, url, init) => inTime(async signal => {
  const res = await fetchImpl(url, { ...init, signal });
  return { res, j: await res.json().catch(() => null) };
});

const NETWORK_RETRY_DELAY_MS = 400;
// Cloudflare origin-edge transient statuses (520-525) + status 0 (network/transport drop).
// Only liveJson (GETs) retries these once; normal 4xx/5xx (401/500/502/503) never retry.
const TRANSIENT_EDGE_STATUSES = new Set([0, 520, 521, 522, 523, 524, 525]);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function liveJson(url, params = {}) {
  const q = { ...params };
  if (url.startsWith(BIZ_BASE)) delete q.tenant; else q.tenant = tenant();
  for (const k of Object.keys(q)) if (q[k] === undefined || q[k] === null || q[k] === '') delete q[k];
  const qs = new URLSearchParams(q).toString();
  const fullUrl = qs ? `${url}?${qs}` : url;
  const init = { credentials: 'same-origin', headers: { Accept: 'application/json' } };
  // the server uses this zone for "today" only when the business has not set its own
  const viewerZone = url.startsWith(BIZ_BASE) ? browserZone() : null;
  if (viewerZone) init.headers['X-Time-Zone'] = viewerZone;
  return inTime(signal => answerOf(fullUrl, { ...init, signal }));
}

async function answerOf(fullUrl, init) {
  let res;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      res = await fetch(fullUrl, init);
    } catch (e) {
      res = null;
    }
    // Retry ONCE after ~400ms only on status === 0 or Cloudflare 520-525 (GETs only).
    // Real HTTP errors (4xx/5xx such as 401/500/502/503) must surface immediately and never retry.
    if (res && !TRANSIENT_EDGE_STATUSES.has(res.status)) break;
    if (attempt === 0) await sleep(NETWORK_RETRY_DELAY_MS);
  }
  if (!res || res.status === 0) {
    throw new LiveError('the server could not be reached', 0);
  }
  if (!res.ok) {
    // A pack that is not switched on answers 400 "Unknown field in query: <pack field>" (e.g. ads_request):
    // that is "not connected yet", never a server error. Report it as the same not-switched-on state as a 404.
    if (res.status === 400) {
      let t = ''; try { t = await res.text(); } catch (_) { /* no body */ }
      if (/Unknown field in query/i.test(t)) throw new LiveError(plainHttp(404), 404);
    }
    // Keep the backend's distinct JSON `code` (e.g. brand_vision_not_enabled) so a view can tell
    // "intentionally not enabled" from a real auth failure; the plain reason text is unchanged.
    let code = null;
    if (res.status === 403 || res.status === 404) {
      try { const b = await res.json(); if (b && typeof b.code === 'string') code = b.code.slice(0, 64); } catch (_) { /* no JSON body */ }
    }
    throw new LiveError(plainHttp(res.status), res.status, code);
  }
  try { return await res.json(); }
  catch (e) { throw new LiveError('the server answered with something that is not data', res.status); }
}

/* Complete lists stop at the first invalid continuation. The caller can retry a failed read. */
export const PAGE_CEILING = 40;
async function liveJsonAll(url, params, key) {
  const { all, ...q } = params;
  if (!all) return liveJson(url, q);
  const kind = url === `${BIZ_BASE}/files` ? 'files' : url.startsWith(BIZ_BASE) ? 'records' : 'leads';
  return readCompleteList(page => liveJson(url, page), q, kind, tenant(), PAGE_CEILING, key);
}

/* The tenant's site domains (seo.snapshots requires ?domain=). Same answer a real client gets:
   its active SEO project primary domain first, else the newest brand-report index entry.
   Multi-domain tenants (e.g. city domains) always default to their primary domain and can switch
   strictly among THIS tenant's own domains — never another tenant's. In-memory only (zero storage). */
let domainP = null;
let domainListP = null;
let knownTenantDomains = new Set();
let selectedDomain = null;

export function tenantDomains() {
  if (domainListP) return domainListP;
  const pending = (async () => {
    const out = { primary: null, domains: [] };
    let projErr = null, repErr = null;
    if (MODE !== 'live') return { primary: null, selected: null, domains: [] };
    try {
      const p = await liveJson(`${BASE}/seo/projects`);
      const projects = Array.isArray(p.projects) ? p.projects : [];
      const seen = new Set();
      const list = [];
      const add = d => {
        const clean = typeof d === 'string' ? d.trim().toLowerCase() : '';
        if (clean && !seen.has(clean)) { seen.add(clean); list.push(clean); }
      };
      const prim = p.primary_domain || p.primaryDomain
        || projects.find(x => x && (x.primary === true || x.is_primary === true || x.isPrimary === true) && x.domain)?.domain
        || null;
      if (prim) add(prim);
      for (const x of projects) if (x && x.domain) add(x.domain);
      out.primary = (prim ? String(prim).trim().toLowerCase() : null) || list[0] || null;
      out.domains = list;
    } catch (e) { projErr = e; /* fall through to the report index */ }
    if (!out.primary) {
      try {
        const r = await liveJson(`${BASE}/seo/reports`);
        const d = (r.reports || []).slice().sort((a, b) =>
          String(b.generatedAt || '').localeCompare(String(a.generatedAt || ''))).map(x => x.domain).find(Boolean);
        if (d) {
          const clean = String(d).trim().toLowerCase();
          out.primary = clean;
          if (!out.domains.includes(clean)) out.domains.push(clean);
        }
      } catch (e) { repErr = e; }
    }
    // A failed lookup that found no domain is CANNOT-TELL, not "no site" (and is never cached).
    const lookupError = !out.primary && (projErr || repErr)
      ? String(((repErr || projErr).message) || (repErr || projErr)) : null;
    // an expired sign-in stays one: everything else about a failed lookup is "could not look"
    const signedOut = Boolean(lookupError) && [repErr, projErr].some(e => e?.status === 401);
    // A full reset may already have installed a newer catalog.
    const current = domainListP === pending;
    if (current) {
      knownTenantDomains = new Set(out.domains);
      if (!knownTenantDomains.has(selectedDomain)) selectedDomain = null;
      if (lookupError) { domainListP = null; domainP = null; }
    }
    return { ...out, selected: (current && selectedDomain) || out.primary, lookupError, signedOut };
  })();
  domainListP = pending;
  return pending;
}

export function getSelectedDomain() { return selectedDomain; }

export function setSelectedDomain(d) {
  const clean = typeof d === 'string' ? d.trim().toLowerCase() : '';
  if (!clean || !knownTenantDomains.has(clean)) return false;
  selectedDomain = clean;
  domainP = Promise.resolve(clean);
  revalidate();
  return true;
}

export function tenantDomain() {
  if (selectedDomain && knownTenantDomains.has(selectedDomain)) return Promise.resolve(selectedDomain);
  if (!domainP) domainP = (async () => {
    const info = await tenantDomains();
    if (info.lookupError && !(info.selected || info.primary)) throw new LiveError(`couldn't check your website right now (${info.lookupError})`, info.signedOut ? 401 : 0);
    return info.selected || info.primary || null;
  })();
  const pending = domainP;
  pending.catch(() => { if (domainP === pending) domainP = null; });
  return pending;
}

function sharedRead(reads, key, load) {
  if (reads.has(key)) return reads.get(key);
  const pending = load().catch(err => {
    if (reads.get(key) === pending) reads.delete(key);
    throw err;
  });
  reads.set(key, pending);
  return pending;
}

/* Keys that put a day or a month on screen. Before the first of them, ask the server which zone the business is
   in: it reads the name, the page never judges one itself. Unreadable: the browser's zone. */
const ZONED = /^(finance\.|payments\.(invoices|recent)|jobs\.|estimates\.|schedule\.)/;
function businessZoneRead() {
  const url = `${BIZ_BASE}/health`;
  return sharedRead(rawCache, url, () => liveJson(url))
    .then(j => setBusinessZone(j?.zone))
    .catch(zoneUnread);
}

/* LIVE MODE NEVER READS data/*.json (fixture-audit finding 5): a key with no live endpoint or no
   adapter renders unknown with its note, so a real client never sees the demo's hand-made data. */
async function getLive(key, src, params) {
  if (!src.live) {
    // live:null = nothing behind this key for a real business yet: honest empty state, never fixture data
    return { ok:false, data:null, ready:'none', kind:'not_connected',
             note: src.note || 'No data recorded yet' };
  }
  if (!ADAPTERS[key]) {
    return { ok:false, data:null, ready:src.ready, kind:'not_connected',
             note: `${src.note ? src.note + ' · ' : ''}live endpoint exists but has no adapter yet` };
  }
  if (ZONED.test(key)) await businessZoneRead();
  const reads = rawCache;
  const pipelineReads = new Map();
  try {
    const extra = {};
    if (src.needsDomain) {
      const d = params.domain || await tenantDomain();
      if (!d) throw new LiveError('no website is on file for this business yet', 0, 'no_website');
      extra.domain = d;
    }
    const specs = (Array.isArray(src.live) ? src.live : [src.live])
      .map(s => (Array.isArray(s) ? s : [s, {}]));
    const raws = await Promise.all(specs.map(([u, p]) => {
      const q = { ...p, ...extra, ...params };
      const rk = u + JSON.stringify(q);
      const read = sharedRead(reads, rk, () => liveJsonAll(u, q, key));
      if (key === 'crm.pipeline') pipelineReads.set(rk, read);
      return read;
    }));
    if (key === 'crm.pipeline') verifyPipeline(raws, tenant());
    if (key === 'leads.page') requireOwnRows(raws[0], raws[0]?.leads, tenant());
    if (key === 'leads.stats') requireOwnRows(raws[1], raws[1]?.leads, tenant());
    let ctx = undefined;
    if (key === 'course.state') {
      const domInfo = await tenantDomains().catch(() => ({ domains: [] }));
      ctx = { allowedDomains: Array.isArray(domInfo?.domains) ? domInfo.domains : [], tenant: tenant(), enforceDomainGuard: true };
    }
    const data = normalize(key, raws.length === 1 ? raws[0] : raws, ctx);
    return { ok:true, data, ready:src.ready, note:src.note, kind:'live' };
  } catch (err) {
    // An aggregate and its list must be refreshed together. Leave newer reads alone.
    for (const [rk, read] of pipelineReads) if (reads.get(rk) === read) reads.delete(rk);
    // HTTP failure or a ShapeError from the adapter: UNKNOWN, never a wrong number.
    // Technical reason stays off the client UI and is reported server-side only.
    const reason = String(err.message || err);
    reportClientError({
      key,
      kind: err && err.name === 'ShapeError' ? 'shape' : 'unreachable',
      status: err.status ?? null,
      code: err.code ?? null,
      reason
    });
    // No website on file is an answer ("there is nothing"), not a failure to look.
    return { ok:false, data:null, ready:src.ready, note:src.note, kind: err.code === 'no_website' ? 'not_connected' : 'unreachable',
             status: err.status ?? null, code: err.code ?? null, error:reason };
  }
}

const _reportedErrors = new Set();

export function _resetReportedErrors() {
  _reportedErrors.clear();
}

/** Report a technical fetch/shape/view failure server-side only (never shown to clients).
    Best-effort, session-deduplicated, fail-silent so older hosts without /hub/client-log never break. */
export function reportClientError({ key = '', kind = 'error', status = null, code = null, view = '', reason = '' } = {}, fetchImpl) {
  const fn = fetchImpl || (MODE === 'live' && typeof fetch === 'function' && typeof globalThis.location === 'object' ? fetch : null);
  if (!fn) return false;
  const cleanKey = String(key || '').slice(0, 80);
  const cleanReason = String(reason || '').slice(0, 240);
  const sig = `${cleanKey}|${status ?? ''}|${cleanReason}`;
  if (_reportedErrors.has(sig)) return false;
  if (_reportedErrors.size >= 100) return false;
  _reportedErrors.add(sig);
  try {
    const p = fn('/hub/client-log', {
      method: 'POST',
      credentials: 'same-origin',
      keepalive: true,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        key: cleanKey,
        kind: String(kind || 'error').slice(0, 32),
        status: Number.isInteger(status) ? status : null,
        code: code ? String(code).slice(0, 64) : null,
        view: String(view || '').slice(0, 80),
        reason: cleanReason
      })
    });
    if (p && typeof p.catch === 'function') p.catch(() => {});
    return true;
  } catch {
    return false;
  }
}

/** How many reads came through so far. A page that is drawn without one more could read nothing at all (ui.js sayOnce). */
export const readsThatCame = () => came;
let came = 0;

/** Fetch a logical key. Never throws — returns {ok,data,ready,note,error}. */
export async function get(key, params = {}) {
  const src = SOURCES[key];
  if (!src) return { ok:false, data:null, ready:'none', note:`unknown source "${key}"` };

  const ck = key + JSON.stringify(params);
  const draw = cache;
  if (draw.has(ck)) { if (draw.get(ck).ok) came++; return draw.get(ck); }

  let result;
  if (MODE === 'live') {
    result = await getLive(key, src, params);
  } else if (!src.fixture) {   // nothing to show in the demo for this key (live-only keys included)
    result = { ok:false, data:null, ready:'none', note:src.note || 'no backing system' };
  } else {
    const url = `${FIXTURES}/${src.fixture}`;   // fixture mode only (live mode returned above)
    try {
      const res = await fetch(url, { credentials: 'omit' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      result = { ok:true, data: await res.json(), ready:src.ready, note:src.note };
    } catch (err) {
      // A failed read is UNKNOWN, never zero. This is the whole point.
      result = { ok:false, data:null, ready:src.ready, note:src.note, error:String(err.message || err) };
    }
  }
  if (!(!result.ok && result.kind === 'unreachable')) draw.set(ck, result);
  if (result.ok) came++;
  return result;
}

/* --------------------------------------------------------------------------
   THE FOUR-VERDICT CONTRACT
   Every metric is ok | warn | bad | unknown. `unknown` renders grey WITH A
   REASON — never 0, never green. Carried over from the JamFlow KPI view, where
   the failure mode was a broken feed rendering as a confident zero.
   -------------------------------------------------------------------------- */
export function metric({ value, display, state, label, note, delta, source, link, icon }) {
  const known = value !== null && value !== undefined && state !== 'unknown';
  // A delta (e.g. "+18%") is comparison copy, not fetched data — callers that haven't actually
  // computed it from two real readings were writing it as hardcoded demo flavour. In live mode
  // that renders next to a REAL value as an invented trend, so it is dropped unless the caller
  // marks delta.computed === true (host-measured 2026-11-18, found on 9 call sites across views).
  const showDelta = known && delta && (MODE !== 'live' || delta.computed === true);
  return {
    value: known ? value : null,
    display: known ? (display ?? String(value)) : '—',
    state: known ? (state || 'ok') : 'unknown',
    label, icon, delta: showDelta ? delta : null, link,
    note: known ? note : (note || 'Not recorded yet'),
    source
  };
}

/** Build an unknown metric straight from a failed/absent source.
    A get() result's res.note is an internal SOURCES engineering note (e.g. "only 2 tenants have build
    state"), never client copy: never show it, same reasoning as liveBody()'s not_connected branch
    (earlier hub commits). A hand-written { note: '...' } object (no `kind`, e.g.
    'Analytics isn't connected yet' or a hub summary section's reason) is client copy and keeps its words. */
export function unknownMetric(label, res, extra = {}) {
  const fromSource = !!res && typeof res === 'object' && 'kind' in res;
  const isNotSwitchedOn = !!res && typeof res === 'object' && (res.kind === 'not_connected' || res.status === 404);
  // A read that failed is "we could not look", whatever else the caller would have said about "none".
  const readFailed = !!res && typeof res === 'object' && !isNotSwitchedOn && (res.ok === false || Boolean(res.error));
  const m = metric({
    value: null, state: 'unknown', label,
    note: isNotSwitchedOn ? 'Isn\'t connected yet'
      : (fromSource ? 'Not recorded yet' : (res?.note || 'Not recorded yet')),
    ...extra
  });
  // `failed` keeps the read, so the tile can tell an expired sign-in from anything else
  return readFailed ? { ...m, failed: res, note: res.status === 401 ? 'You are signed out.' : 'Can’t show this right now.' } : m;
}

/* One record and what hangs off it, for the tap-to-open panel (record-sheets.js). Never throws. Each part is read on
   its own: a part that could not be read is null, never an empty list. Live mode only. */
export async function recordFile(kind, id) {
  if (MODE !== 'live' || !id) return null;
  const one = async (col, rid) => {
    const j = await liveJson(`${BIZ_BASE}/${col}/${encodeURIComponent(rid)}`);
    const rec = j && (j.record || j);
    requireOwnRows(j, rec ? [rec] : null, tenant());
    return rec;
  };
  const linked = async (col, contactId) => {
    const raw = await liveJson(`${BIZ_BASE}/${col}`, { where: JSON.stringify({ contact_id: contactId }),
      limit: 100, sort: '-updated_at', include: 'contact' });
    requireOwnRows(raw, raw?.records, tenant());
    return { ...normalize(col === 'job' ? 'jobs.list' : 'payments.invoices', raw), more: raw.next_cursor != null };
  };
  const quiet = p => p.catch(() => null);
  const record = await quiet(one(kind, id));
  if (!record) return { record: null, contact: null, jobs: null, invoices: null };
  const contactId = kind === 'contact' ? record.id : record.data?.contact_id;
  const [contact, jobs, invoices, bal] = await Promise.all([
    kind === 'contact' ? record : contactId ? quiet(one('contact', contactId)) : null,
    kind === 'contact' ? quiet(linked('job', record.id)) : null,
    kind === 'contact' ? quiet(linked('invoice', record.id)) : null,
    kind === 'contact' ? get('money.balances') : null      // what is still owed is the server's to say
  ]);
  if (invoices) invoices.balances = bal?.ok ? bal.data : null;
  return { record, contact, jobs, invoices };
}

/** Rail badges. Fixture: the demo counts. Live: only counts a real feed gave (new leads from the
    hub summary); anything unmeasured shows no badge at all, never a made-up number. */
export async function badges() {
  if (MODE !== 'live') return { yourTurn: 25, approvals: 3, newLeads: 12 };
  const hub = await get('hub.summary');
  const s = hub.ok ? hub.data.sections : {};
  // Badges have no room for a timestamp. A stale count belongs on Home with its date.
  const count = (section, field) => {
    const n = section?.counts?.[field];
    return section?.state === 'live' && !section.stale && section.verdict !== 'unknown'
      && Number.isSafeInteger(n) && n > 0 ? n : null;
  };
  // an answered lead is not waiting: the same rule as Home and Customers, and no badge when it cannot be told
  const stage = count(s.leads, 'new');
  const waiting = stage && leadsWaiting(stage, await get('leads.stats', NEW_LEADS));
  return { newLeads:waiting || null, yourTurn:count(s.course, 'awaiting_client') };
}

/** Owner marks a lead Booked / Junk / No answer (null clears a mis-click). Same-origin PUT to the platform lead store,
    which checks the lead belongs to this business. Never throws: {ok:true, outcome} or {ok:false, error, unknown};
    unknown = no clear answer, it may have been saved. Live mode only. */
export const LEAD_OUTCOMES = ['booked', 'junk', 'no_answer'];
export async function markLeadOutcome(id, outcome) {
  if (MODE !== 'live') return { ok: false, error: 'outcomes are saved only on a live business hub' };
  if (!Number.isInteger(id) && !/^\d+$/.test(String(id))) return { ok: false, error: 'this lead has no id' };
  if (outcome !== null && !LEAD_OUTCOMES.includes(outcome)) return { ok: false, error: 'not a valid outcome' };
  try {
    const res = await fetch(`${BASE}/leads/${encodeURIComponent(String(id))}/outcome?tenant=${encodeURIComponent(tenant())}`, {
      method: 'PUT', credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: JSON.stringify({ outcome })
    });
    if (!res.ok) {
      const unknown = res.status >= 500 || res.status === 408;
      if (unknown) revalidate();
      return { ok: false, error: whyNot(res.status), status: res.status, unknown };
    }
    const j = await res.json().catch(() => null);
    revalidate();   // the lead list must re-read what the server now holds
    if (!j || !('outcome' in j)) return { ok: false, unknown: true, error: 'the server did not confirm the change' };
    return { ok: true, outcome: j.outcome };
  } catch (e) {
    revalidate();
    return { ok: false, unknown: true, error: 'the server could not be reached' };
  }
}

/* Spam folder "Not spam": POST /api/biz/v1/lead/<id>/not-spam. The server moves ONLY a spam lead back to new (anything else
   is left alone), for this business only, and writes an audit row. The answer is what the server did, never what was tapped.
   Never throws: {ok:true, recovered, already} or {ok:false, error}. Live mode only. */
export async function markNotSpam(id) {
  if (MODE !== 'live') return { ok: false, error: 'this works only on a live business hub' };
  if (!/^[1-9]\d{0,17}$/.test(String(id))) return { ok: false, error: 'this item has no id' };
  try {
    const res = await fetch(`${BIZ_BASE}/lead/${encodeURIComponent(String(id))}/not-spam`, {
      method: 'POST', credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: '{}'
    });
    if (!res.ok) return { ok: false, error: whyNot(res.status), status: res.status };
    const j = await res.json().catch(() => null);
    if (!j || typeof j.recovered !== 'boolean') return { ok: false, error: 'the server did not confirm the change' };
    revalidate();   // Leads, the Spam folder and the counts must re-read what the server now holds
    return { ok: true, recovered: j.recovered, already: j.already === true };
  } catch (e) { return { ok: false, error: 'the server could not be reached' }; }
}

/* ---- Connector Card state (connector-card.js). No tenant is ever sent: the server derives the business from the
   authenticated session. Never throws; {ok:true, byId} or {ok:false, error}. Live mode only (fixture mode has no real business). */
let connectorsP = null;
export async function connectorStates(fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, error: 'connections are shown only on a live business hub' };
  const useCache = fetchImpl === globalThis.fetch;
  if (useCache && connectorsP) return connectorsP;
  const run = (async () => {
    try {
      const { res, j } = await readJson(fetchImpl, `${CONNECT_BASE}/connectors`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
      if (!res.ok) return { ok: false, error: plainHttp(res.status), status: res.status };
      if (!j || !Array.isArray(j.connectors)) return { ok: false, error: 'the server answered in a shape the hub does not know' };
      return { ok: true, byId: Object.fromEntries(j.connectors.filter(c => c && typeof c.id === 'string').map(c => [c.id, c])) };
    } catch (e) { return { ok: false, error: 'the server could not be reached', status: 0 }; }
  })();
  if (useCache) connectorsP = run;
  return run;
}
/** "I sent the invite": the server posts the structured task to THIS business's own agent. Empty body, no tenant. */
export async function inviteSent(id, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, error: 'invites are sent only from a live business hub' };
  if (!/^[a-z0-9_]{1,32}$/.test(String(id))) return { ok: false, error: 'not a known connection' };
  try {
    const res = await fetchImpl(`${CONNECT_BASE}/connectors/${id}/invite-sent`, { method: 'POST', credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (!res.ok) return { ok: false, error: whyNot(res.status), status: res.status };
    const j = await res.json().catch(() => null);
    if (!j || j.ok !== true) return { ok: false, error: 'the server did not confirm it was passed on' };
    clearCache();
    return { ok: true, event_id: j.event_id || null };
  } catch (e) { return { ok: false, error: 'the server could not be reached', status: 0 }; }
}

/** Generic Connect request: POST /api/connect/v1/connectors/<id>/request -> structured task to THIS business's own agent.
    Owner-only server gate; empty body, zero tenant parameter. */
export async function requestConnect(id, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, error: 'connect requests are sent only from a live business hub' };
  if (!/^[a-z0-9_]{1,32}$/.test(String(id))) return { ok: false, error: 'not a known connection' };
  try {
    const res = await fetchImpl(`${CONNECT_BASE}/connectors/${id}/request`, { method: 'POST', credentials: 'same-origin', headers: { Accept: 'application/json' } });
    const j = await res.json().catch(() => null);
    if (res.status === 202 && j) {
      clearCache();
      return { ok: false, delivered: null, status: 202, event_id: j.event_id || null, error: 'your request was recorded, but we could not confirm delivery to your assistant yet' };
    }
    if (!res.ok) return { ok: false, error: whyNot(res.status, j && j.error), status: res.status };
    if (!j || j.ok !== true) return { ok: false, error: 'the server did not confirm your request was sent' };
    clearCache();
    return { ok: true, event_id: j.event_id || null };
  } catch (e) { return { ok: false, error: 'the server could not be reached', status: 0 }; }
}

/** Ask your agent: POST /api/biz/v1/hub-ask ({text, view?}). No tenant is ever sent — server derives this business
    from its container. Owner session only. Never throws: {ok, id, delivered, status, message, error}. */
const ASK_VIEW_RE = /^[a-z0-9][a-z0-9._-]{0,39}$/;
export async function sendHubAsk(text, view = 'ask.chat', fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, error: 'asks are sent only from a live business hub' };
  const clean = String(text ?? '').trim();
  if (!clean) return { ok: false, error: 'type a message first' };
  if (clean.length > 2000) return { ok: false, error: 'please keep your message under 2,000 characters' };
  const body = { text: clean };
  if (view != null && view !== '') {
    if (typeof view !== 'string' || !ASK_VIEW_RE.test(view)) return { ok: false, error: 'invalid section name' };
    body.view = view;
  }
  try {
    const res = await fetchImpl(`${BIZ_BASE}/hub-ask`, {
      method: 'POST', credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const j = await res.json().catch(() => null);
    if (res.status === 201 && j && j.delivered === true) {
      clearCache();
      return { ok: true, delivered: true, id: j.id || null, status: res.status, message: 'Sent to your agent.' };
    }
    if (res.status === 202 && j) {
      clearCache();
      return { ok: true, delivered: null, id: j.id || null, status: res.status,
               message: j.message || 'Your ask is saved; we could not confirm it reached your agent yet.' };
    }
    if (res.status === 429) {
      return { ok: false, status: 429, error: (j && j.message) || 'too many asks just now — try again in a minute' };
    }
    return { ok: false, status: res.status, id: (j && j.id) || null,
             error: whyNot(res.status, j && j.message) };
  } catch (e) { return { ok: false, status: 0, error: 'the server could not be reached' }; }
}

export async function confirmCourseItem(itemId, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') {
    return { ok: false, status: 0, authError: false, error: 'confirmations are saved only on a live business hub' };
  }
  const cleanId = String(itemId ?? '').trim();
  if (!cleanId) return { ok: false, status: 400, authError: false, error: 'missing item id' };
  try {
    const res = await fetchImpl(`${BASE}/course/confirm?tenant=${encodeURIComponent(tenant())}`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ item_id: cleanId })
    });
    const j = await res.json().catch(() => null);
    if (res.status === 401 || res.status === 403) {
      return { ok: false, status: res.status, authError: true, error: 'sign in again' };
    }
    if (res.status === 200 && j && j.ok === true) {
      clearCache();
      return {
        ok: true,
        status: res.status,
        item_id: j.item_id || cleanId,
        item_status: j.status || 'done',
        changed: Boolean(j.changed),
        unlocked: Array.isArray(j.unlocked) ? j.unlocked : [],
        achievements: Array.isArray(j.achievements) ? j.achievements : []
      };
    }
    return {
      ok: false,
      status: res.status,
      authError: false,
      error: whyNot(res.status, j && (j.message || j.error))
    };
  } catch (_) {
    return { ok: false, status: 0, authError: false, error: 'the server could not be reached' };
  }
}

export async function getCourseArtifact(src, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') {
    return { ok: false, status: 0, authError: false, error: 'artifacts are loaded only on a live business hub' };
  }
  const cleanSrc = String(src ?? '').trim();
  if (!cleanSrc) return { ok: false, status: 400, authError: false, error: 'missing artifact path' };
  try {
    const qs = `tenant=${encodeURIComponent(tenant())}&src=${encodeURIComponent(cleanSrc)}`;
    const { res, j } = await readJson(fetchImpl, `${BASE}/course/artifact?${qs}`, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' }
    });
    if (res.status === 401 || res.status === 403) {
      return { ok: false, status: res.status, authError: true, error: 'sign in again' };
    }
    if (res.ok && j) {
      return { ok: true, status: res.status, artifact: j };
    }
    return {
      ok: false,
      status: res.status,
      authError: false,
      error: whyNot(res.status, j && (j.message || j.error))
    };
  } catch (_) {
    return { ok: false, status: 0, authError: false, error: 'the server could not be reached' };
  }
}

const LOCAL_GRID_RUN_RE = /^[A-Za-z0-9_-]{4,80}$/;
export async function getLocalGridRun(runId, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, data: null, error: 'local grid runs are live-only' };
  const clean = String(runId ?? '').trim();
  if (!LOCAL_GRID_RUN_RE.test(clean)) return { ok: false, data: null, error: 'invalid run id' };
  try {
    const { res, j } = await readJson(fetchImpl, `${BASE}/seo/local-grid/run/${encodeURIComponent(clean)}?tenant=${encodeURIComponent(tenant())}`, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' }
    });
    if (!res.ok) return { ok: false, data: null, status: res.status, error: plainHttp(res.status) };
    if (!j || typeof j !== 'object') return { ok: false, data: null, error: 'invalid grid payload' };
    return { ok: true, data: j };
  } catch (_) {
    return { ok: false, data: null, status: 0, error: 'the server could not be reached' };
  }
}

/* ---------- Website Content (/social-api/api/website-content/:domainFolder/*) ----------
   Verified tenant-scoped endpoints (requireTenant + Clerk). Strictly in-memory cache via rawCache.
   NEVER reads fixtures in live mode; NEVER calls :6350 /api/social/*. */
const DOMAIN_FOLDER_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$/;
const ARTICLE_SLUG_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$/;

function safeFolder(folder) {
  const s = String(folder ?? '').trim();
  if (!s || s.includes('..') || !DOMAIN_FOLDER_RE.test(s)) return null;
  return s;
}

async function cachedWebsiteJson(path) {
  const rk = `wc:${path}`;
  return sharedRead(rawCache, rk, () => liveJson(`${BASE}/website-content/${path}`));
}

export async function getWebsiteArticles(domainFolder) {
  if (MODE !== 'live') return { ok: false, data: null, kind: 'not_connected', error: 'live-only' };
  const f = safeFolder(domainFolder);
  if (!f) return { ok: false, data: null, kind: 'not_connected', error: 'no website folder on file' };
  try {
    const raw = await cachedWebsiteJson(`${encodeURIComponent(f)}/articles`);
    return { ok: true, data: normalize('content.articles', raw), kind: 'live' };
  } catch (err) {
    return { ok: false, data: null, kind: 'unreachable', status: err.status ?? null, error: String(err.message || err) };
  }
}

export async function getWebsiteQc(domainFolder) {
  if (MODE !== 'live') return { ok: false, data: null, kind: 'not_connected', error: 'live-only' };
  const f = safeFolder(domainFolder);
  if (!f) return { ok: false, data: null, kind: 'not_connected', error: 'no website folder on file' };
  try {
    const raw = await cachedWebsiteJson(`${encodeURIComponent(f)}/qc`);
    return { ok: true, data: normalize('content.qc', raw), kind: 'live' };
  } catch (err) {
    return { ok: false, data: null, kind: 'unreachable', status: err.status ?? null, error: String(err.message || err) };
  }
}

export async function getWebsiteArticleDetail(domainFolder, slug) {
  if (MODE !== 'live') return { ok: false, data: null, kind: 'not_connected', error: 'live-only' };
  const f = safeFolder(domainFolder);
  const s = String(slug ?? '').trim();
  if (!f || !s || s.includes('..') || !ARTICLE_SLUG_RE.test(s)) {
    return { ok: false, data: null, kind: 'not_connected', error: 'invalid article reference' };
  }
  try {
    const raw = await cachedWebsiteJson(`${encodeURIComponent(f)}/articles/${encodeURIComponent(s)}`);
    return { ok: true, data: raw, kind: 'live' };
  } catch (err) {
    return { ok: false, data: null, kind: 'unreachable', status: err.status ?? null, error: String(err.message || err) };
  }
}

export async function getWebsiteCalendar(domainFolder) {
  if (MODE !== 'live') return { ok: false, data: null, kind: 'not_connected', error: 'live-only' };
  const f = safeFolder(domainFolder);
  if (!f) return { ok: false, data: null, kind: 'not_connected', error: 'no website folder on file' };
  // 404 = there is none. Any other failure is "could not look", and half a schedule is not shown as the whole one.
  let down = null;
  const soft = read => read.catch(err => { if (err.status !== 404) down = err; return null; });
  const [autoRes, sessRes] = await Promise.all([
    soft(cachedWebsiteJson(`${encodeURIComponent(f)}/automation`)),
    soft(cachedWebsiteJson(`${encodeURIComponent(f)}/sessions`))
  ]);
  if (down) return { ok: false, data: null, kind: 'unreachable', status: down.status ?? null, error: String(down.message || down) };
  if (!autoRes && !sessRes) {
    return { ok: false, data: null, kind: 'not_connected', error: 'no website content schedule on file' };
  }
  try {
    return { ok: true, data: normalize('content.calendar', [autoRes, sessRes]), kind: 'live' };
  } catch (err) {
    return { ok: false, data: null, kind: 'unreachable', status: err.status ?? null, error: String(err.message || err) };
  }
}

/* ---------- Takeoffs (/api/biz/v1/takeoff/...) ----------
   Same-origin Clerk-session auth; server derives tenant from container.
   Live mode NEVER reads public/data/takeoff*.json fixtures (G7). */
const TAKEOFF_JOB_ID_RE = /^[a-z0-9][a-z0-9-]{2,63}$/;
const TAKEOFF_REV_RE = /^(?:rev-)?[a-z0-9][a-z0-9._-]{0,31}$/;
const TAKEOFF_CHUNK_BYTES = 16 * 1024 * 1024; // <= 16 MB per part (Cloudflare 100 MB ceiling, N3)

export function validateTakeoffJobId(jobId) {
  const clean = String(jobId ?? '').trim();
  return TAKEOFF_JOB_ID_RE.test(clean) ? clean : null;
}

export async function getTakeoffJob(jobId) {
  const id = validateTakeoffJobId(jobId);
  if (!id) return { ok: false, data: null, status: 400, kind: 'unreachable', error: 'invalid takeoff job id' };
  if (MODE !== 'live') {
    // Fixture mode only: match takeoff-job.json first, else synthesize summary from takeoffs.json (test_data: true).
    try {
      const res = await fetch(`${FIXTURES}/takeoff-job.json`, { credentials: 'omit' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const raw = await res.json();
      if (raw && raw.job === id) {
        return { ok: true, data: normalize('takeoff.get', raw), kind: 'fixture' };
      }
      const listRes = await get('takeoff.list');
      const hit = listRes.ok && listRes.data && Array.isArray(listRes.data.jobs)
        ? listRes.data.jobs.find(j => j.job === id)
        : null;
      if (hit) {
        return {
          ok: true,
          data: normalize('takeoff.get', { ...hit, is_sample_fixture: true, sample_label: 'Sample data', test_data: true }),
          kind: 'fixture'
        };
      }
      return { ok: false, data: null, status: 404, kind: 'not_connected', error: 'sample takeoff not found' };
    } catch (err) {
      return { ok: false, data: null, status: 0, kind: 'unreachable', error: String(err.message || err) };
    }
  }
  try {
    const raw = await liveJson(`${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}`);
    return { ok: true, data: normalize('takeoff.get', raw), kind: 'live' };
  } catch (err) {
    return {
      ok: false,
      data: null,
      status: err.status ?? null,
      kind: err.status === 404 ? 'not_connected' : 'unreachable',
      error: String(err.message || err)
    };
  }
}

export async function getTakeoffRevDetail(jobId, rev, expectedRevisionHash = null) {
  const id = validateTakeoffJobId(jobId);
  const r = String(rev ?? '').trim();
  if (!id || !TAKEOFF_REV_RE.test(r)) {
    return { ok: false, data: null, status: 400, kind: 'unreachable', error: 'invalid takeoff revision reference' };
  }
  if (MODE !== 'live') return { ok: false, data: null, status: 404, kind: 'not_connected', error: 'live-only' };
  try {
    const params = expectedRevisionHash ? { expected_revision_hash: expectedRevisionHash } : {};
    const raw = await liveJson(`${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}/rev/${encodeURIComponent(r)}`, params);
    return { ok: true, data: raw, kind: 'live' };
  } catch (err) {
    return {
      ok: false,
      data: null,
      status: err.status ?? null,
      kind: err.status === 404 ? 'not_connected' : 'unreachable',
      error: String(err.message || err)
    };
  }
}

export async function getTakeoffStatus(jobId) {
  const id = validateTakeoffJobId(jobId);
  if (!id) return { ok: false, data: null, status: 400, kind: 'unreachable', error: 'invalid takeoff job id' };
  if (MODE !== 'live') return { ok: false, data: null, status: 404, kind: 'not_connected', error: 'live-only' };
  try {
    const raw = await liveJson(`${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}/status`);
    return { ok: true, data: raw, kind: 'live' };
  } catch (err) {
    return {
      ok: false,
      data: null,
      status: err.status ?? null,
      kind: err.status === 404 ? 'not_connected' : 'unreachable',
      error: String(err.message || err)
    };
  }
}

async function sha256Hex(buffer) {
  const digest = await crypto.subtle.digest('SHA-256', buffer);
  return Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
}

/** Create ONE record through the generic backend route: POST /api/biz/v1/<collection> {data, source:{channel:'web',ref:'hub'}, idem}.
    The server validates against the collection's schema and takes the business from its own container (no tenant is
    ever sent). The same idem again answers the first record and writes nothing. Never throws: {ok, record} or
    {ok:false, status, code, error, unknown}; unknown = no clear answer, it may have been saved.
    Clears the read caches so the list the person returns to shows the new row. */
const CREATABLE = new Set(['contact', 'job', 'estimate', 'invoice', 'payment', 'product', 'event', 'task', 'person', 'lead', 'cost_entry']);
export async function createRecord(collection, data, fetchImpl = globalThis.fetch, { idem, confirm } = {}) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'saving works on your own business hub; this is the demo' };
  if (!CREATABLE.has(collection)) return { ok: false, status: 400, error: 'that kind of record cannot be added here' };
  return writeRecord(`${BIZ_BASE}/${collection}`, 'POST', {},
    { data, source: { channel: 'web', ref: 'hub' }, ...(idem ? { idem } : {}), ...(confirm ? { [confirm]: true } : {}) },
    fetchImpl);
}

/** Change fields of one record: PATCH with If-Match, the version the person was looking at, so a stale page cannot
    overwrite a newer change. No source is sent: that would replace an agent's "needs check" marks. */
export async function updateRecord(collection, id, version, data, fetchImpl = globalThis.fetch, clear = []) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'saving works on your own business hub; this is the demo' };
  if (!['invoice', 'estimate'].includes(collection) || !id || !Number.isInteger(version)) {
    return { ok: false, status: 400, error: 'that cannot be changed here' };
  }
  const r = await writeRecord(`${BIZ_BASE}/${collection}/${encodeURIComponent(id)}`, 'PATCH',
    { 'If-Match': String(version) }, { data, ...(clear.length ? { clear } : {}) }, fetchImpl);
  // a second tap, or a retry after a lost answer: the record already says what was asked
  if (r.code === 'version_conflict' && data.status && r.current?.data?.status === data.status) {
    return { ok: true, status: 200, record: r.current, already: true };
  }
  return r;
}

async function writeRecord(url, method, headers, body, fetchImpl) {
  try {
    const res = await fetchImpl(url, {
      method, credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', ...headers },
      body: JSON.stringify(body)
    });
    const j = await res.json().catch(() => null);
    if (!res.ok) {
      const unknown = res.status >= 500 || res.status === 408;
      if (unknown || res.status === 409) revalidate();
      return { ok: false, status: res.status, code: (j && j.code) || null, current: (j && j.current) || null, unknown,
        ...(j && j.confirm_field ? { confirm: j.confirm_field } : {}),     // the server asks before it saves
        error: whyNot(res.status, j && (j.message || j.error)) };
    }
    revalidate();
    return { ok: true, status: res.status, record: j };
  } catch (_) {
    revalidate();
    return { ok: false, status: 0, unknown: true, error: 'the server could not be reached' };
  }
}

/** What this server can be relied on for (GET /health features). Unreadable = nothing promised. */
let featuresP = null;
export function serverFeatures(fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return Promise.resolve([]);
  if (!featuresP) {
    const read = readJson(fetchImpl, `${BIZ_BASE}/health`, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(({ res, j }) => (res.ok ? j : null))
      .then(j => { if (!Array.isArray(j?.features)) featuresP = null; return j?.features || []; })
      .catch(() => { featuresP = null; return []; });
    featuresP = read;
  }
  return featuresP;
}

/** One record of the business, for the sheet that shows it: {ok, data} or {ok:false, status}. Never throws. */
export async function getRecord(collection, id, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 404, data: null };
  try {
    const { res, j } = await readJson(fetchImpl, `${BIZ_BASE}/${encodeURIComponent(collection)}/${encodeURIComponent(id)}`,
      { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (!res.ok || !j) return { ok: false, status: res.status, data: null };
    return { ok: true, status: res.status, data: j.data || j };
  } catch (_) {
    return { ok: false, status: 0, data: null };
  }
}

/** "Your company" profile: the ONE company record on the common backend (GET/POST/PATCH /api/biz/v1/company; the
    server fixes the tenant, audits every write in the record timeline). Nothing is kept in the browser.
    loadCompany -> {ok, record|null}; saveCompany(record|null, data, clear) -> POST when none exists yet, else PATCH with
    If-Match so a change made elsewhere (the agent, another device) is a 409, never a silent overwrite. Never throws. */
export async function loadCompany(fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'this is the demo', demo: true };
  try {
    const { res, j } = await readJson(fetchImpl, `${BIZ_BASE}/company?limit=1`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (!res.ok) return { ok: false, status: res.status, error: plainHttp(res.status) };
    if (!Array.isArray(j?.records)) return { ok: false, status: res.status, error: 'the server answered with something that is not data' };
    return { ok: true, record: j.records[0] || null };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

export async function saveCompany(record, data, clear = [], fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'saving works on your own business hub; this is the demo' };
  try {
    const headers = { Accept: 'application/json', 'Content-Type': 'application/json' };
    let url = `${BIZ_BASE}/company`, method = 'POST';
    const body = { data, source: { channel: 'web', ref: 'hub' } };
    if (record && record.id) {
      url += `/${encodeURIComponent(record.id)}`; method = 'PATCH';
      headers['If-Match'] = String(record.version);
      if (clear.length) body.clear = clear;
    }
    const res = await fetchImpl(url, { method, credentials: 'same-origin', headers, body: JSON.stringify(body) });
    const j = await res.json().catch(() => null);
    if (!res.ok) {
      const error = res.status === 409 ? 'This was changed somewhere else a moment ago. Reload the page, then make your change again.'
        : whyNot(res.status, j && (j.message || j.error));
      return { ok: false, status: res.status, error };
    }
    if (!j || typeof j !== 'object') return { ok: false, status: res.status, error: 'The server did not confirm the save. Try again in a minute.' };
    revalidate();
    return { ok: true, status: res.status, record: j };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

/* Schedule, edit and refresh return the same post card. Never replace the
   displayed post based only on a successful HTTP status. */
const postObject = value => !!value && typeof value === 'object' && !Array.isArray(value);
const postStates = new Set(['draft', 'awaiting_approval', 'changes_requested', 'revised', 'approved',
  'expired', 'withdrawn', 'rejected', 'scheduled', 'in_postiz', 'published', 'failed', 'drift']);

function postInstant(value) {
  if (typeof value !== 'string') return NaN;
  const m = /^(\d{4}-\d{2}-\d{2})T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.exec(value);
  if (!m) return NaN;
  const day = new Date(m[1]);
  if (!Number.isFinite(day.getTime()) || day.toISOString().slice(0, 10) !== m[1]) return NaN;
  // The server converts to UTC and drops fractional seconds.
  return Math.floor(Date.parse(value) / 1000);
}

function postCard(res, card, id) {
  const date = v => v === null || Number.isFinite(postInstant(v));
  return res.status === 200 && !res.redirected && postObject(card) && card.id === String(id)
    && Number.isSafeInteger(card.current_version) && card.current_version > 0
    && postStates.has(card.effective_state || card.state)
    && date(card.scheduled_at) && date(card.post_by);
}

function confirmsWords(card, sent) {
  const content = card.content;
  if (typeof card.unchanged !== 'boolean' || card.current_version !== sent.version + (card.unchanged ? 0 : 1)) return false;
  if (!postObject(content) || (sent.caption !== undefined && content.caption !== sent.caption)) return false;
  if (!sent.per_platform) return true;
  // Field order is immaterial. The values are strings or an ordered array of tags.
  return postObject(content.per_platform) && Object.entries(sent.per_platform).every(([platform, fields]) => {
    const saved = content.per_platform[platform];
    return postObject(fields) && postObject(saved) && Object.entries(fields).every(([key, value]) =>
      Array.isArray(value) ? Array.isArray(saved[key]) && value.length === saved[key].length &&
        value.every((tag, i) => tag === saved[key][i]) : value === saved[key]);
  });
}

function unconfirmedPostChange(status, error) {
  // A write may have reached the server. Re-read the list when the popup closes.
  revalidate();
  return { ok: false, status, uncertain: true, error };
}

/** Save new words for ONE social post: POST /api/biz/v1/soc/posts/<id>/edit {version, caption | per_platform} — the same
    server call Social > Approvals uses. Nothing is kept in the browser. The server decides who may edit and which states
    can change (a 409 says the post moved on). Never throws: {ok, version, state} or {ok:false, status, error}. */
export async function editPost(id, version, fields, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'saving works on your own business hub; this is the demo' };
  if (!/^[A-Za-z0-9_.-]{1,80}$/.test(String(id))) return { ok: false, status: 400, error: 'that post cannot be changed here' };
  if (!Number.isSafeInteger(version) || version < 1) return { ok: false, status: 400, error: 'reload the post first' };
  const body = { version };
  if (fields && typeof fields.caption === 'string') body.caption = fields.caption;
  if (fields && postObject(fields.per_platform)) body.per_platform = fields.per_platform;
  if (body.caption === undefined && body.per_platform === undefined) return { ok: false, status: 400, error: 'there is nothing to save' };
  try {
    const res = await fetchImpl(`${BIZ_BASE}/soc/posts/${encodeURIComponent(String(id))}/edit`, {
      method: 'POST', credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const j = await res.json().catch(() => null);
    if (!res.ok) return { ok: false, status: res.status, code: j?.code, error: whyNot(res.status, j && (j.error || j.message)) };
    if (!postCard(res, j, id) || !confirmsWords(j, body)) {
      return unconfirmedPostChange(res.status, 'The server did not confirm your words.');
    }
    revalidate();
    return { ok: true, status: res.status, version: j.current_version, state: j.effective_state || j.state };
  } catch (_) {
    return unconfirmedPostChange(0, 'the server could not be reached');
  }
}

/** Change or clear the day of ONE social post: POST /api/biz/v1/soc/posts/<id>/schedule — the same server call Social >
    Approvals uses. {iso, tz, note} sets the day ({scheduled_at, tz, note}); {clear:true} takes the day (and its
    must-go-out-by day) off. The server decides who may and which states can change (a lapsed post comes back with a new
    day; a 409/422 says why in plain words). Nothing is kept in the browser. Never throws:
    {ok, scheduled_at, post_by, state} or {ok:false, status, error}. */
export async function schedulePost(id, opts, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'saving works on your own business hub; this is the demo' };
  if (!/^[A-Za-z0-9_.-]{1,80}$/.test(String(id))) return { ok: false, status: 400, error: 'that post cannot be changed here' };
  const o = opts || {};
  let body;
  if (o.clear === true) body = { clear: true };
  else {
    if (!Number.isFinite(postInstant(o.iso))) return { ok: false, status: 400, error: 'pick a day first' };
    body = { scheduled_at: o.iso };
    if (typeof o.tz === 'string' && o.tz.trim()) body.tz = o.tz.trim();
    if (typeof o.note === 'string' && o.note.trim()) body.note = o.note.trim();
  }
  try {
    const res = await fetchImpl(`${BIZ_BASE}/soc/posts/${encodeURIComponent(String(id))}/schedule`, {
      method: 'POST', credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const j = await res.json().catch(() => null);
    if (!res.ok) return { ok: false, status: res.status, error: whyNot(res.status, j && (j.error || j.message)) };
    const confirmed = postCard(res, j, id) && (o.clear === true
      ? j.scheduled_at === null && j.post_by === null
      : postInstant(j.scheduled_at) === postInstant(body.scheduled_at));
    if (!confirmed) return unconfirmedPostChange(res.status, 'The server did not confirm the day.');
    revalidate();
    return { ok: true, status: res.status, scheduled_at: j.scheduled_at, post_by: j.post_by,
      state: j.effective_state || j.state };
  } catch (_) {
    return unconfirmedPostChange(0, 'the server could not be reached');
  }
}

/** Copy ONE social post into a NEW draft in this same business: POST /api/biz/v1/soc/posts/<id>/reuse.
    mode 'reuse' = as it is; 'repost' = with a new future day ({iso, tz}); 'remix' = the business's own agent is asked to rework
    the words (the new draft comes back through Approvals). The original is never changed. Nothing is kept in the browser.
    The copy names the version the person was looking at (`version`): if the post changed since, the server refuses (409) and nothing is copied.
    Never throws: {ok, id, state, request_id} or {ok:false, status, error}. */
export async function reusePost(id, opts, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'saving works on your own business hub; this is the demo' };
  if (!/^[A-Za-z0-9_.-]{1,80}$/.test(String(id))) return { ok: false, status: 400, error: 'that post cannot be copied here' };
  const o = opts || {};
  if (!['reuse', 'repost', 'remix'].includes(o.mode)) return { ok: false, status: 400, error: 'say how to copy it' };
  if (!Number.isSafeInteger(o.version) || o.version < 1) return { ok: false, status: 400, error: 'reload the post first' };
  const body = { mode: o.mode, version: o.version };
  if (o.mode === 'repost') {
    if (!Number.isFinite(postInstant(o.iso))) return { ok: false, status: 400, error: 'pick a day first' };
    body.scheduled_at = o.iso;
    if (typeof o.tz === 'string' && o.tz.trim()) body.tz = o.tz.trim();
  }
  if (o.mode === 'remix' && typeof o.notes === 'string' && o.notes.trim()) body.notes = o.notes.trim();
  try {
    const res = await fetchImpl(`${BIZ_BASE}/soc/posts/${encodeURIComponent(String(id))}/reuse`, {
      method: 'POST', credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const j = await res.json().catch(() => null);
    if (!res.ok) return { ok: false, status: res.status, code: (j && j.code) || null, error: whyNot(res.status, j && (j.error || j.message)) };
    // a success is only a success when the server NAMES the new post (and, for a remix, the request for the agent)
    // the real 201 receipt: a new post id, linked to THIS post, the same mode, in the state that mode makes (a draft; a remix is a
    // change request), a repost carrying its day, a remix naming the request for the agent
    const wantState = o.mode === 'remix' ? 'changes_requested' : 'draft';
    const made = res.status === 201 && !res.redirected && postObject(j)
      && typeof j.id === 'string' && /^[A-Za-z0-9_.-]{1,80}$/.test(j.id) && j.id !== String(id)
      && j.reused_from === String(id) && j.mode === o.mode
      && (j.effective_state || j.state) === wantState && (o.mode !== 'repost' || postInstant(j.scheduled_at) === postInstant(body.scheduled_at));
    if (!made || (o.mode === 'remix' && !(typeof j.request_id === 'string' && j.request_id.trim()))) {
      revalidate();
      return { ok: false, status: res.status, uncertain: true, error: 'The server did not confirm the new post. Look in your drafts before trying again, so nothing is copied twice.' };
    }
    revalidate();
    return { ok: true, status: res.status, id: j.id, state: j.effective_state || j.state || null, request_id: j.request_id || null };
  } catch (_) {
    return unconfirmedPostChange(0, 'the server could not be reached. Look in your drafts before trying again, so nothing is copied twice.');
  }
}

/** Read ONE social post again (GET /api/biz/v1/soc/posts/<id>) in the shape the pop-up shows, so a stale copy can be
    refreshed and the person can choose again. Never throws: {ok, post} or {ok:false, error}. */
export async function refreshPost(id, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, error: 'this is the demo' };
  if (!/^[A-Za-z0-9_.-]{1,80}$/.test(String(id))) return { ok: false, error: 'that post cannot be read here' };
  try {
    const { res, j } = await readJson(fetchImpl, `${BIZ_BASE}/soc/posts/${encodeURIComponent(String(id))}`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    const c = j?.content;
    if (!res.ok || !postCard(res, j, id) || !postObject(c) || typeof c.caption !== 'string'
        || !postObject(c.per_platform) || !Array.isArray(c.platforms) || !Array.isArray(c.media)
        || !c.platforms.every(p => typeof p === 'string' && p.trim())) {
      return { ok: false, error: 'the newest version could not be read' };
    }
    return { ok: true, post: {
      caption: c.caption, per_platform: c.per_platform,
      platforms_raw: c.platforms.map(p => p.toLowerCase()),
      media: c.media.map(m => ({ src: String((m && (m.src || m.url)) || ''), kind: m && m.kind === 'video' ? 'video' : 'image' }))
        .filter(m => /^\/(?!\/)[^\s"'<>\\]*$/.test(m.src)),
      version: j.current_version,
      state: j.effective_state || j.state, scheduled_at: j.scheduled_at || null, post_by: j.post_by || null } };
  } catch (_) {
    return { ok: false, error: 'the newest version could not be read' };
  }
}

/** Upload ONE photo or video to this business's uploads (POST /api/upload, multipart `file`). The file is on the server
    before anything shows it. Returns {ok, url} or {ok:false, error}. */
export async function uploadMedia(file, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'uploads work on your own business hub; this is the demo' };
  if (!file) return { ok: false, status: 400, error: 'choose a file first' };
  try {
    const fd = new FormData();
    fd.append('file', file);
    const res = await fetchImpl('/api/upload', { method: 'POST', credentials: 'same-origin', body: fd });
    const j = await res.json().catch(() => null);
    const url = j && (j.url || (j.file && j.file.url));
    if (!res.ok || typeof url !== 'string' || !url.startsWith('/uploads/')) {
      return { ok: false, status: res.status, error: (j && (j.message || j.error)) || 'the file did not upload. Try again.' };
    }
    revalidate();
    return { ok: true, url };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

/* The server takes only so many requests a minute (one limit for every route; a refused request has done nothing),
   so a big plan set waits and goes on. A 429 that means "this takeoff is full" is not that and is handed back. */
export const BUSY_WAITS_MS = [5000, 15000, 45000];   // together past the minute the limit counts over
const TAKEOFF_FULL = new Set(['too_many_open_uploads', 'job_size_limit_exceeded']);
async function paced(fetchImpl, url, init, onWait) {
  for (let tries = 0; ; tries++) {
    const res = await fetchImpl(url, init);
    const j = await Promise.resolve(res.json?.()).catch(() => null);
    if (res.status !== 429 || TAKEOFF_FULL.has(j?.error)) return { res, j };
    if (tries >= BUSY_WAITS_MS.length) return { res, j, busy: true };
    const after = Number(res.headers?.get?.('Retry-After'));
    const ms = after > 0 ? Math.min(after, 60) * 1000 : BUSY_WAITS_MS[tries];
    onWait?.(ms);
    await sleep(ms);
  }
}
const BUSY = { ok: false, status: 429, busy: true, error: 'the server is busy right now' };

export async function createTakeoffDraft(title, ownerWords = '', fetchImpl = globalThis.fetch, opts = {}) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'new takeoffs submit only on a live business hub' };
  const cleanTitle = String(title ?? '').trim();
  if (!cleanTitle) return { ok: false, status: 400, error: 'enter a job name first' };
  const body = { title: cleanTitle };
  const cleanNotes = String(ownerWords ?? '').trim();
  if (cleanNotes) body.owner_words = cleanNotes;
  if (opts && opts.sourceRef && typeof opts.sourceRef === 'object' && opts.sourceRef.kind && opts.sourceRef.id) {
    body.source_ref = opts.sourceRef;
  }
  try {
    const { res, j, busy } = await paced(fetchImpl, `${BIZ_BASE}/takeoff/jobs`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }, opts?.onWait);
    if (busy) return BUSY;
    if (!res.ok) return { ok: false, status: res.status, error: whyNot(res.status, j && (j.message || j.error)) };
    return { ok: true, status: res.status, job: j && j.job, data: j };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

export async function uploadTakeoffFile(jobId, file, fetchImpl = globalThis.fetch, name = file?.name, onWait) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'uploads run only on a live business hub' };
  const id = validateTakeoffJobId(jobId);
  if (!id || !file) return { ok: false, status: 400, error: 'missing job id or file' };
  try {
    const buf = await file.arrayBuffer();
    const sha256 = await sha256Hex(buf);
    const totalBytes = buf.byteLength;
    const chunkBytes = Math.min(TAKEOFF_CHUNK_BYTES, Math.max(1, totalBytes));
    const init = await paced(fetchImpl, `${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}/files/init`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({
        filename: name,
        total_bytes: totalBytes,
        chunk_bytes: chunkBytes,
        sha256,
        mime: file.type || 'application/octet-stream'
      })
    }, onWait);
    if (init.busy) return BUSY;
    const initRes = init.res, initJson = init.j;
    if (!initRes.ok || !initJson || !initJson.upload_id) {
      return { ok: false, status: initRes.status, code: initJson?.error, error: whyNot(initRes.status, initJson && (initJson.message || initJson.error)) };
    }
    const uploadId = initJson.upload_id;
    const totalParts = Math.max(1, Math.ceil(totalBytes / chunkBytes));
    for (let partNum = 1; partNum <= totalParts; partNum++) {
      const start = (partNum - 1) * chunkBytes;
      const slice = buf.slice(start, Math.min(totalBytes, start + chunkBytes));
      const partSha = await sha256Hex(slice);
      const { res: partRes, j: pj, busy } = await paced(fetchImpl,
        `${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}/files/${encodeURIComponent(uploadId)}/part/${partNum}`,
        {
          method: 'PUT',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/octet-stream', 'X-Part-Sha256': partSha },
          body: slice
        }, onWait);
      if (busy) return BUSY;
      if (!partRes.ok) {
        return { ok: false, status: partRes.status, code: pj?.error, error: whyNot(partRes.status, pj && (pj.message || pj.error)) };
      }
    }
    const done = await paced(fetchImpl,
      `${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}/files/${encodeURIComponent(uploadId)}/complete`,
      {
        method: 'POST',
        credentials: 'same-origin',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
        body: JSON.stringify({})
      }, onWait);
    if (done.busy) return BUSY;
    const compRes = done.res, compJson = done.j;
    if (!compRes.ok) {
      return { ok: false, status: compRes.status, code: compJson?.error, error: whyNot(compRes.status, compJson && (compJson.message || compJson.error)) };
    }
    return { ok: true, status: compRes.status, data: compJson };
  } catch (_) {
    return { ok: false, status: 0, error: 'upload could not complete' };
  }
}

export async function startTakeoffJob(jobId, ownerWords = '', fetchImpl = globalThis.fetch, onWait) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'takeoffs start only on a live business hub' };
  const id = validateTakeoffJobId(jobId);
  if (!id) return { ok: false, status: 400, error: 'invalid takeoff job id' };
  try {
    const { res, j, busy } = await paced(fetchImpl, `${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}/start`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ owner_words: String(ownerWords ?? '').trim() })
    }, onWait);
    if (busy) return BUSY;
    if (!res.ok) return { ok: false, status: res.status, error: whyNot(res.status, j && (j.message || j.error)) };
    clearCache();
    return { ok: true, status: res.status, data: j };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

/* Takeoff server-persisted view state (collapsible nav open/closed + active job; zero browser storage). */
export async function getTakeoffViewState(fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, state: {} };
  try {
    const { res, j } = await readJson(fetchImpl, `${BIZ_BASE}/takeoff/view-state`, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' }
    });
    if (!res.ok) return { ok: false, status: res.status, state: {} };
    const st = j && j.state && typeof j.state === 'object' ? j.state : (j && typeof j === 'object' ? j : {});
    return { ok: true, status: res.status, state: st };
  } catch (_) {
    return { ok: false, status: 0, state: {} };
  }
}

export async function saveTakeoffViewState(patch, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'live hub only' };
  if (!patch || typeof patch !== 'object') return { ok: false, status: 400, error: 'invalid state patch' };
  const body = {};
  if (patch.job && validateTakeoffJobId(patch.job)) body.job = validateTakeoffJobId(patch.job);
  if (patch.ui && typeof patch.ui === 'object') body.ui = patch.ui;
  try {
    const res = await fetchImpl(`${BIZ_BASE}/takeoff/view-state`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const j = await res.json().catch(() => null);
    if (!res.ok) return { ok: false, status: res.status, error: whyNot(res.status, j && (j.message || j.error)) };
    return { ok: true, status: res.status, state: (j && j.state) || body };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

/* Takeoff owner answers & human feedback: saved server-side via /takeoff/jobs/<job>/state (via=touch). */
export async function getTakeoffJobState(jobId, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'live hub only' };
  const id = validateTakeoffJobId(jobId);
  if (!id) return { ok: false, status: 400, error: 'invalid takeoff job id' };
  try {
    const { res, j } = await readJson(fetchImpl, `${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}/state`, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' }
    });
    if (!res.ok) return { ok: false, status: res.status, error: whyNot(res.status, j && (j.message || j.error)) };
    return { ok: true, status: res.status, data: j };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

export async function saveTakeoffAnswer(jobId, questionId, value, revisionHash = null, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'answers can only be saved on a live business hub' };
  const id = validateTakeoffJobId(jobId);
  if (!id) return { ok: false, status: 400, error: 'invalid takeoff job id' };
  const text = String(value ?? '').trim();
  if (!text) return { ok: false, status: 422, error: 'type an answer first' };
  const body = { kind: 'answer', target_id: String(questionId || ''), value: text.slice(0, 1000), via: 'touch' };
  if (revisionHash) body.revision_hash = revisionHash;
  try {
    const res = await fetchImpl(`${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}/state`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const j = await res.json().catch(() => null);
    if (!res.ok) return { ok: false, status: res.status, error: whyNot(res.status, j && (j.message || j.error)) };
    clearCache();
    return { ok: true, status: res.status, data: j };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

export async function saveTakeoffFeedback(jobId, targetId, verdict, revisionHash = null, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok: false, status: 0, error: 'feedback saves only on a live business hub' };
  const id = validateTakeoffJobId(jobId);
  if (!id) return { ok: false, status: 400, error: 'invalid takeoff job id' };
  const cleanVerdict = verdict === 'verified' || verdict === 'flagged' ? verdict : null;
  if (!cleanVerdict) return { ok: false, status: 422, error: 'invalid feedback verdict' };
  const body = {
    kind: 'correction',
    target_id: String(targetId || ''),
    value: { item_id: String(targetId || ''), verdict: cleanVerdict },
    via: 'touch'
  };
  if (revisionHash) body.revision_hash = revisionHash;
  try {
    const res = await fetchImpl(`${BIZ_BASE}/takeoff/jobs/${encodeURIComponent(id)}/state`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const j = await res.json().catch(() => null);
    if (!res.ok) return { ok: false, status: res.status, error: whyNot(res.status, j && (j.message || j.error)) };
    clearCache();
    return { ok: true, status: res.status, data: j };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

/* ---------- Your Tools Catalog & Owner Actions (/api/biz/v1/tools/*) ----------
   Primary read: GET /api/biz/v1/tools/catalog.
   Graceful fallback: if an older backend returns 404/501 on /tools/catalog in live mode,
   reads legacy /api/biz/v1/registry/pages and marks data.degraded = true with an honest banner.
   NEVER falls back to fixtures in live mode; NEVER optimistic on writes. */
const TOOL_ACTION_SLUG_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,154}$/;
function validToolSlug(slug) {
  const s = String(slug ?? '').trim();
  if (!s || s.includes('..') || !TOOL_ACTION_SLUG_RE.test(s)) return null;
  return s;
}

export async function getToolsCatalog() {
  const primary = await get('tools.catalog');
  if (primary.ok) return primary;
  if (MODE === 'live' && (primary.status === 404 || primary.status === 501)) {
    const legacy = await get('tools.pages');
    if (legacy.ok) {
      const normalized = normalize('tools.catalog', { pages: legacy.data.pages || [] });
      const degraded = buildCatalogSummary(normalized.pages, {
        test_data: false,
        degraded: true,
        degraded_reason: 'Basic catalog mode — visibility, star, and archive controls activate once the updated Tools catalog API is rolled to this workspace.'
      });
      return { ok: true, data: degraded, ready: 'partial', kind: 'live', degraded: true };
    }
    return legacy;
  }
  return primary;
}

export async function setToolVisibility(slug, isPublic, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') {
    return { ok: false, status: 0, error: 'Visibility changes are saved only on a live business hub' };
  }
  const clean = validToolSlug(slug);
  if (!clean) return { ok: false, status: 400, error: 'invalid tool identifier' };
  try {
    const res = await fetchImpl(`${BIZ_BASE}/tools/${encodeURIComponent(clean)}/visibility`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ is_public: Boolean(isPublic) })
    });
    const j = await res.json().catch(() => null);
    if (res.status === 401) {
      return { ok: false, status: 401, authError: true, error: (j && (j.message || j.error)) || 'You are signed out — sign in again to change visibility.' };
    }
    if (res.status === 403) {
      const code = String((j && (j.code || j.error)) || '').toLowerCase();
      const locked = Boolean((j && j.is_locked === true) || /lock/.test(code));
      return {
        ok: false,
        status: 403,
        locked,
        authError: !locked,
        code: (j && j.code) || (locked ? 'page_locked' : 'forbidden'),
        error: (j && j.message) || (locked
          ? 'This page is locked by your administrator and cannot change visibility.'
          : 'Only the business owner can change page visibility.')
      };
    }
    if (res.status === 429) {
      const hdrRetry = Number(res.headers?.get?.('Retry-After'));
      const bodyRetry = Number(j && (j.retry_after ?? j.retry_after_seconds));
      const retryAfter = Number.isFinite(bodyRetry) && bodyRetry > 0 ? Math.ceil(bodyRetry)
        : (Number.isFinite(hdrRetry) && hdrRetry > 0 ? Math.ceil(hdrRetry) : 30);
      return {
        ok: false,
        status: 429,
        cooldown: true,
        retry_after: retryAfter,
        error: (j && j.message) || `Visibility cooldown active — please wait ${retryAfter}s before toggling again.`
      };
    }
    if (!res.ok) {
      return { ok: false, status: res.status, error: whyNot(res.status, j && (j.message || j.error)) };
    }
    if (!j || typeof j !== 'object' || (j.ok !== true && typeof j.is_public !== 'boolean')) {
      return { ok: false, status: res.status, error: 'The server returned unexpected data — visibility change was not confirmed.' };
    }
    clearCache();
    return {
      ok: true,
      status: res.status,
      slug: clean,
      is_public: typeof j.is_public === 'boolean' ? j.is_public : Boolean(isPublic),
      is_locked: Boolean(j.is_locked)
    };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

export async function setToolStar(slug, starred, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') {
    return { ok: false, status: 0, error: 'Star changes are saved only on a live business hub' };
  }
  const clean = validToolSlug(slug);
  if (!clean) return { ok: false, status: 400, error: 'invalid tool identifier' };
  try {
    const res = await fetchImpl(`${BIZ_BASE}/tools/${encodeURIComponent(clean)}/star`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ starred: Boolean(starred) })
    });
    const j = await res.json().catch(() => null);
    if (res.status === 401 || res.status === 403) {
      return { ok: false, status: res.status, authError: true, error: whyNot(res.status, j && (j.message || j.error)) };
    }
    if (res.status === 429) {
      return { ok: false, status: 429, cooldown: true, error: (j && j.message) || 'Please wait a moment before updating stars again.' };
    }
    if (!res.ok) {
      return { ok: false, status: res.status, error: whyNot(res.status, j && (j.message || j.error)) };
    }
    if (!j || typeof j !== 'object' || (j.ok !== true && typeof j.starred !== 'boolean')) {
      return { ok: false, status: res.status, error: 'The server returned unexpected data — star change was not confirmed.' };
    }
    clearCache();
    return {
      ok: true,
      status: res.status,
      slug: clean,
      starred: typeof j.starred === 'boolean' ? j.starred : Boolean(starred)
    };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

export async function archiveTool(slug, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') {
    return { ok: false, status: 0, error: 'Archiving is available only on a live business hub' };
  }
  const clean = validToolSlug(slug);
  if (!clean) return { ok: false, status: 400, error: 'invalid tool identifier' };
  try {
    const res = await fetchImpl(`${BIZ_BASE}/tools/${encodeURIComponent(clean)}/archive`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: '{}'
    });
    const j = res.status === 204 ? { ok: true, archived: true } : await res.json().catch(() => null);
    if (res.status === 401) {
      return { ok: false, status: 401, authError: true, error: (j && (j.message || j.error)) || 'You are signed out — sign in again to archive pages.' };
    }
    if (res.status === 403) {
      const code = String((j && (j.code || j.error)) || '').toLowerCase();
      const locked = Boolean((j && j.is_locked === true) || /lock/.test(code));
      return {
        ok: false,
        status: 403,
        locked,
        authError: !locked,
        error: (j && j.message) || (locked
          ? 'This page is locked by your administrator and cannot be archived.'
          : 'Only the business owner can archive pages.')
      };
    }
    if (res.status === 429) {
      return { ok: false, status: 429, cooldown: true, error: (j && j.message) || 'Too many requests — please wait a moment and try again.' };
    }
    if (!res.ok) {
      return { ok: false, status: res.status, error: whyNot(res.status, j && (j.message || j.error)) };
    }
    if (!j || typeof j !== 'object' || (j.ok !== true && j.archived !== true && !j.archived_as && !j.backup_file)) {
      return { ok: false, status: res.status, error: 'The server returned unexpected data — archive was not confirmed.' };
    }
    clearCache();
    const backupFile = typeof j.archived_as === 'string'
      ? j.archived_as
      : (typeof j.backup_file === 'string' ? j.backup_file : null);
    return {
      ok: true,
      status: res.status,
      slug: clean,
      archived: true,
      backup_file: backupFile,
      message: (j && (j.message || j.note)) || 'Page archived. It is kept, not deleted.'
    };
  } catch (_) {
    return { ok: false, status: 0, error: 'the server could not be reached' };
  }
}

/* Revalidate on revisit: forget every page read (NOT the tenant / domain lookups) so the next draw asks the server again.
   The server is the source of truth; nothing here is kept in browser storage. */
export function revalidate() {
  // Readers keep the maps they started with. Their late results and retries
  // cannot overwrite the new page or evict its pending requests.
  cache = new Map();
  rawCache = new Map();
  connectorsP = null;
}

/* ---- Home "needs you": the real client feed (GET /feed?view=needs) and the real action on a card.
   Never throws. {ok:true, cards, total} or {ok:false, error}. An unreadable feed is UNKNOWN, never "nothing needs you". */
export async function getNeedsFeed(limit = 5, fetchImpl = globalThis.fetch, offset = 0) {
  if (MODE !== 'live') return { ok: false, error: 'the feed is live-only' };
  if (!Number.isSafeInteger(offset) || offset < 0 || !Number.isSafeInteger(limit) || limit < 1 || limit > 200)
    return { ok: false, error: 'This part of the list is unavailable.' };
  try {
    const url = BIZ_BASE + '/feed?view=needs&source=company&limit=' + limit + (offset ? '&cursor=' + offset : '');
    const { res, j } = await readJson(fetchImpl, url,
      { credentials: 'same-origin', headers: { Accept: 'application/json' }, cache: 'no-store' });
    if (!res.ok) return { ok: false, status: res.status, error: plainHttp(res.status) };
    const cards = j?.cards ?? j?.items;
    if (!Array.isArray(cards) || cards.length > limit
      || cards.some(c => !c || typeof c.id !== 'string' || !/^c-[0-9a-f]{10}$/.test(c.id))
      || new Set(cards.map(c => c.id)).size !== cards.length)
      return { ok: false, error: 'The list changed. Refresh Home to see the latest items.' };

    // The server counts source omissions separately from the cards beyond this page.
    const n = j.counts?.needs, omitted = j.counts?.needs_not_shown;
    const end = offset + cards.length;
    const valid = v => Number.isSafeInteger(v) && v >= 0;
    const available = j.total === undefined && j.next_cursor == null ? end : j.total;
    const hasInventory = valid(available) && available >= end && valid(end);
    const hasCount = hasInventory && valid(n) && valid(omitted) && available + omitted === n;
    const canContinue = hasInventory && available > end && cards.length === limit && j.next_cursor === end;
    const pageComplete = canContinue || (hasInventory && available === end && j.next_cursor == null);
    // which parts did not answer in full, so a page can say what it could not check
    const missed = ['records', 'course', 'deliverables'].filter(name => {
      const s = j.sources?.[name];
      return !s || !['live', 'empty'].includes(s.status) || s.stale || s.partial
        || (s.truncated && !(s.needs_not_shown > 0));
    });
    const incomplete = j.partial === true || !hasCount || !pageComplete || missed.length > 0;
    const hidden = hasCount ? n - end : 0;
    // counted by the server but in no page of this list, and which part it belongs to
    const beyond = Object.fromEntries(['records', 'course', 'deliverables']
      .map(name => [name, j.sources?.[name]?.needs_not_shown]).filter(([, k]) => valid(k) && k > 0));
    return { ok: true, cards, total: hasCount ? n : null, available: hasInventory ? available : null,
      next: canContinue ? end : null, hidden, omitted: hasCount ? omitted : 0, beyond,
      incomplete, partial: incomplete || hidden > 0, missed };
  } catch (_) { return { ok: false, error: 'the server could not be reached' }; }
}

// A write may succeed even when the follow-up read fails. Only the matching
// receipt and updated card can confirm a first save or a proven replay.
const feedPending = new Set();
const feedVersion = n => Number.isSafeInteger(n) && n >= 0 && n < Number.MAX_SAFE_INTEGER;
const feedField = s => typeof s === 'string' && s.length > 0 && s.trim() === s;
function feedTime(at) {
  if (typeof at !== 'string' || !/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?Z$/.test(at)) return false;
  const date = new Date(at);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 19) === at.slice(0, 19);
}

function confirmsFeedAction(result, id, version, source, body) {
  const { card, receipt, state_version, replayed } = result || {};
  if (typeof replayed !== 'boolean' || result.ok === false || result.error || !card || !receipt
    || state_version !== version + 1 || card.state_version !== state_version || card.id !== id
    || card.source?.type !== source.type || card.source?.ref !== source.ref
    || !feedTime(receipt.at)) return false;
  if (body.verb === 'comment') {
    return receipt.system === 'feed' && feedField(receipt.comment_id) && Array.isArray(card.updates)
      && card.updates.some(u => u?.by === 'you' && u.id === 'p' + receipt.comment_id.slice(0, 12)
        && u.text === body.text);
  }
  if (card.mine?.approved_at !== receipt.at || card.needs_you !== false
    || !Array.isArray(card.verbs) || card.verbs.includes('approve')) return false;
  if (source.type === 'deliverable')
    return receipt.system === 'feed' && receipt.decision === 'approved' && receipt.post_id === source.ref;
  return source.type === 'course' && receipt.system === 'course'
    && receipt.item_id === source.ref.split('/')[1] && receipt.changed === true
    && ['done', 'awaiting_verify'].includes(receipt.status);
}

function feedRefusal(status, code) {
  const refusal = error => ({ ok:false, status, kind:'refused', error });
  if (status === 409) {
    if (code === 'version_conflict') return { ok:false, status, kind:'changed',
      error:'This item changed since you opened it. Check the latest version before acting.' };
    if (code === 'already_confirmed') return refusal('This step was already confirmed. Check your plan for the latest status.');
    if (code === 'not_approvable') return refusal('This item is not awaiting approval. Check the latest list.');
    if (code === 'not_confirmable') return refusal('This step cannot be confirmed yet. Check your plan first.');
  }
  // the server turned it away at the door: nothing was written, so the same button may be pressed again
  if (status === 401) return { ok:false, status, kind:'input', error: signInFirst('nothing you typed is lost') };
  if (status === 403) return refusal(plainHttp(status));
  if ([400, 422, 428].includes(status)) return refusal('The request was refused. Check the item and your input.');
  return { ok:false, status, kind:'unknown',
    error:'We could not confirm the save. Check the latest activity before trying again.' };
}

export async function feedAct(cardId, verb, stateVersion, { text, source } = {}, fetchImpl = globalThis.fetch) {
  if (MODE !== 'live') return { ok:false, error:'Actions are available on the live dashboard.' };
  const invalid = { ok:false, kind:'invalid', error:'Check the latest version of this item before acting.' };
  if (typeof cardId !== 'string' || !/^c-[0-9a-f]{10}$/.test(cardId) || !feedVersion(stateVersion)
    || !['approve','comment'].includes(verb) || !feedField(source?.type) || !feedField(source?.ref)) return invalid;
  const target = { type:source.type, ref:source.ref };
  if (verb === 'approve' && !(target.type === 'deliverable' ||
    (target.type === 'course' && /^[^/\s]+\/[^/\s]+$/.test(target.ref)))) return invalid;
  if (feedPending.has(cardId)) return { ok:false, kind:'busy', error:'This item is still saving.' };
  const body = { verb, idem: globalThis.crypto?.randomUUID?.()
    || ('k' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10)) };
  if (verb === 'comment') {
    const t = typeof text === 'string' ? text.trim() : '';
    if (!t || t.length > 2000)
      return { ok:false, kind:'input', error:'Write a comment of up to 2,000 characters.' };
    body.text = t;
  }
  feedPending.add(cardId);
  try {
    const res = await fetchImpl(BIZ_BASE + '/feed/' + encodeURIComponent(cardId) + '/actions', {
      method:'POST', credentials:'same-origin',
      headers:{ Accept:'application/json', 'Content-Type':'application/json', 'If-Match':'"' + stateVersion + '"' },
      body:JSON.stringify(body)
    });
    const result = await res.json().catch(() => null);
    if (!res.ok || res.status !== 200 || !confirmsFeedAction(result, cardId, stateVersion, target, body))
      return feedRefusal(res.status, result?.code);
    revalidate();
    if (result.replayed) return { ok:false, status:200, kind:'already',
      message:verb === 'comment' ? 'Your comment was already saved.' : 'This approval was already recorded.' };
    return { ok:true, status:200, kind:'confirmed', stateVersion:result.state_version,
      canApprove:result.card.verbs?.includes?.('approve') === true,
      canComment:result.card.verbs?.includes?.('comment') === true,
      message:verb === 'comment' ? 'Your comment was saved.'
        : result.receipt.status === 'awaiting_verify' ? 'Approved. Awaiting verification.' : 'Approved.' };
  } catch (_) {
    return feedRefusal(0);
  } finally {
    feedPending.delete(cardId);
  }
}

export function clearCache() {
  revalidate();
  domainP = null;
  domainListP = null;
  knownTenantDomains = new Set();
  selectedDomain = null;
}

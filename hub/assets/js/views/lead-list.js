/* ==========================================================================
   views/lead-list.js — Customers > Leads, read in pages.

   A business can hold thousands of leads, so the page reads 50 at a time and adds more on "Show more". Waiting
   (new, not marked) leads are on top. The chip counts are the server's own counts for this business, from the same
   reply as the rows. On a phone each lead is a card with Call and Text; a tap opens the whole lead.
   State lives in memory only and starts again when the owner leaves the page.
   ========================================================================== */
import { block, table, tableRows, pill, filterbar, liveBody, outcomeButtons, tryAgain, esc } from '../ui.js';
import { mailHref } from '../detail-sheet.js';
import { readPhone, smsHref } from '../phone.js';
import { remember, rowAttr, waiting, filled, ANSWER } from '../record-sheets.js';
import { leadStageKey } from './customers.js';

export const STEP = 50;
const OVERLAP = 5;       // each further page starts a few rows back, to notice rows that moved up meanwhile
const SWEEP = 500;       // the last pass reads every status: bigger pages, or one stray lead takes eighty reads to find
/* What each chip reads from the server, in the order the rows are added. 'proposal' is the quote step's name there. */
const STATUSES = { new: ['new'], contacted: ['contacted'], quoted: ['proposal', 'quoted'], won: ['won'] };
const REST = ['contacted', 'qualified', 'proposal', 'quoted', 'won', 'lost', 'spam'];
const isNew = r => leadStageKey(r.stage) === 'new';

function start(bucket) {
  return { bucket, rows: [], ids: new Set(), seen: new Set(), counts: null, queue: null, offset: 0, done: false, busy: false, step: STEP, caughtUp: false, stale: null, oldest: false, noOrder: false };
}
const total = st => (st.counts ? (st.bucket === 'all' ? st.counts.total : st.counts[st.bucket]) : null);

/* `since_id: 0` is how this list route is asked for oldest first (it then orders by id, the order they arrived). */
const read = (api, status, offset, limit = STEP, oldest = false) =>
  api.get('leads.page', { ...(status ? { status } : {}), ...(offset ? { offset } : {}), ...(limit !== STEP ? { limit } : {}),
    ...(oldest ? { since_id: 0 } : {}) });

function take(st, rows, skip) {
  const added = rows.filter(r => !(skip && skip(r)) && !(r.id !== null && st.ids.has(r.id)));
  for (const r of added) st.ids.add(r.id);
  // Within a batch the ones not answered yet come first; the server's newest-first order is otherwise kept.
  added.sort((a, b) => Number(Boolean(a.outcome)) - Number(Boolean(b.outcome)));
  st.rows.push(...added);
  return added;
}

/** The first rows of a chip. Returns {ok:true, added} or the failed read. */
async function first(api, st) {
  if (st.bucket !== 'all') {
    st.queue = STATUSES[st.bucket].slice();
    return more(api, st);
  }
  const all = await read(api, '', 0, st.step);
  if (!all.ok) return all;
  st.counts = all.data.counts;
  const page = all.data.leads;
  if (page.length < st.step || (st.counts && st.counts.total <= page.length)) {      // that was everything
    st.queue = [];
    st.done = true;
    return { ok: true, added: take(st, [...page.filter(isNew), ...page.filter(r => !isNew(r))]) };
  }
  const added = [];
  const waitingNow = page.filter(isNew).length;
  st.queue = ['new', ...REST, ''];                                   // '' = anything with another stage name
  if (!st.counts || st.counts.new > waitingNow) {                    // some waiting leads are further down
    const fresh = await read(api, 'new', 0, st.step);
    if (!fresh.ok) return fresh;
    added.push(...take(st, fresh.data.leads));
    st.offset = fresh.data.leads.length;
    st.seen = new Set(fresh.data.leads.map(r => r.id));
    if (fresh.data.leads.length < st.step || st.counts?.new === fresh.data.leads.length) { st.queue.shift(); st.offset = 0; }
  } else {
    added.push(...take(st, page.filter(isNew)));
    st.queue.shift();
  }
  if (added.length < st.step) added.push(...take(st, page, isNew));
  return { ok: true, added };
}

/** The next rows, reading as few pages as it can. A tap never ends empty-handed while anything is left to read. */
async function more(api, st) {
  const added = [];
  for (let reads = 0; st.queue.length && reads < 200 && (!added.length || (reads < 8 && added.length < 20)); reads++) {
    const status = st.queue[0];                                   // '' = every lead, whatever its status is called
    const limit = status === '' ? SWEEP : st.step;
    const from = Math.max(0, st.offset - OVERLAP);
    api.revalidate?.();                        // the list may have changed: never page on from a remembered reply
    const res = await read(api, status, from, limit, st.oldest);
    if (!res.ok) return added.length ? { ok: true, added } : res;
    st.counts = res.data.counts || st.counts;
    const page = res.data.leads;
    // A first row not read before means leads left this status above us and the rest moved up: step further back.
    if (from > 0 && !(page.length && st.seen.has(page[0].id))) { st.offset = Math.max(0, from - STEP + OVERLAP); continue; }
    // a server that ignored the order would hand back newest first: say so rather than call it oldest first
    if (st.oldest && page.length > 1 && page[0].id > page[page.length - 1].id) { st.oldest = false; st.noOrder = true; }
    for (const r of page) st.seen.add(r.id);
    added.push(...take(st, page));
    st.offset = from + page.length;
    // the end of a status: a short page, or (a chip with one status) a first page that already holds all it counts
    const whole = from === 0 && st.bucket !== 'all' && STATUSES[st.bucket].length === 1 && page.length === total(st);
    if (page.length < limit || whole) { st.queue.shift(); st.offset = 0; st.seen = new Set(); }
    // only for All: a chip's own count drops when a lead leaves it, so it cannot say that everything was read
    if (st.bucket === 'all' && total(st) !== null && st.rows.length >= total(st)) st.queue = [];
  }
  if (!st.queue.length) st.done = true;
  return { ok: true, added };
}

/** A list already on screen is read again from the top (back from a call): every row, so none of them is from before.
    want = how many rows to bring back at least. -> {ok:true, st}, or the failed read; the caller then keeps what it has. */
async function reread(api, held, want = held.rows.length) {
  const st = start(held.bucket);
  st.oldest = held.oldest;
  st.step = Math.min(SWEEP, Math.ceil(Math.max(want, 1) / STEP) * STEP);   // a long list is read in big pages
  api.revalidate?.();
  let res = await first(api, st);
  while (res.ok && !st.done && st.rows.length < want) {
    res = await more(api, st);
    if (res.ok && !res.added.length) break;
  }
  if (!res.ok) return res;
  st.step = STEP;
  return { ok: true, st };
}

/* ---------- drawing ---------- */
/* The number is always written on the card, so the owner sees what will be dialled before tapping. */
const callButtons = r => {
  if (leadStageKey(r.stage) === 'spam') return '';
  const { text, tel, spoken } = readPhone(r.phone), mail = mailHref(r.email);
  const number = text ? `<p class="callrow__num">${esc(text)}</p>` : '';
  if (tel) return `${number}<div class="callrow"><a class="btn btn--primary" href="tel:${esc(tel)}" aria-label="Call ${esc(spoken)}">Call</a><a class="btn btn--ghost" href="${esc(smsHref(r.phone))}" aria-label="Text ${esc(spoken)}">Text</a></div>`;
  const email = mail ? `<div class="callrow"><a class="btn btn--primary" href="${esc(mail)}">Email</a></div>`
    : filled(r.email) ? `<p class="callrow__num">${esc(r.email)}</p>` : '';
  return number + email || '<p class="callrow__none">No phone or email left</p>';
};

/* On a phone the card shows what was answered; on a desktop the answer buttons already do. */
const stageCell = r => {
  const stage = pill(r.stage, r.stage === 'New' ? 'info' : 'ok'), said = ANSWER[r.outcome];
  return said ? `<span class="only-desk">${stage}</span><span class="only-phone">${pill(said.label, said.tone)}</span>` : stage;
};

export const COLS = [
  { label: 'Name', strong: true, html: true, card: 'who',
    get: r => `<button type="button" class="rowopen" data-open-row>${esc(r.name === '—' ? 'No name given' : r.name)}</button>` },
  { label: 'Town', card: 'line', cls: 'only-phone', get: r => r.town || '—' },
  { label: 'What they want', key: 'what', card: 'line' },
  { label: 'From', key: 'site', mute: true, card: 'none' },
  { label: 'When', card: 'line', mute: true, html: true,
    get: r => `<span class="only-desk">${esc(r.when)}</span><span class="only-phone">${esc(waiting(r) || r.when)}</span>` },
  { label: 'Stage', card: 'state', html: true, get: stageCell },
  { label: 'What happened', card: 'none', html: true, get: r => outcomeButtons(r) },
  { label: 'Call back', card: 'act', cls: 'only-phone', html: true, get: callButtons }
];
const attrs = r => `${rowAttr('lead', r.id)} data-record="lead:${esc(r.id ?? r.name)}" data-lead-stage="${esc(leadStageKey(r.stage))}"`;

/* Counted by the server and not on screen. Above zero with everything read = some arrived since: the button stays. */
const missing = st => { const n = total(st); return n === null ? 0 : Math.max(0, n - st.rows.length); };
const hasMore = st => !st.done || (missing(st) > 0 && !st.caughtUp);
const moreLabel = st => (missing(st) ? `Show more (${missing(st).toLocaleString('en-US')} more)` : 'Show more');
const moreButton = st => (hasMore(st) ? `<div class="showmore"><button type="button" class="btn btn--ghost btn--full" data-leads-more>${moreLabel(st)}</button></div>` : '');
/* A read that failed on a list already there: the rows stay, and say that they are old. */
const staleNote = res => (res ? `<div class="note note--warn" role="status" data-load-failed data-kept data-leads-stale><span>${res.status === 401
  ? 'You are signed out, so the newest leads can’t be shown.' : 'Can’t show the newest leads right now.'}<br>These are from before, so some may have changed.</span>${tryAgain(res)}</div>` : '');

const chips = st => {
  const c = st.counts;
  return filterbar([['all', 'All'], ['new', 'New'], ['contacted', 'Contacted'], ['quoted', 'Quoted'], ['won', 'Won']]
    .map(([val, label]) => ({ val, label, count: c ? (val === 'all' ? c.total : c[val]) : null })),
  ['all', 'new', 'contacted', 'quoted', 'won'].indexOf(st.bucket), { group: 'leads' });
};

const orderButton = st => {
  if (st.bucket !== 'new' || (!st.oldest && st.rows.length < 2)) return '';
  const note = st.noOrder ? '<p class="showmore__err" role="status">First received first is not available right now.</p>' : '';
  return `<div class="showmore"><button type="button" class="btn btn--ghost btn--full" data-leads-order>${st.oldest ? 'Newest first' : 'First received first'}</button></div>${note}`;
};

function listHtml(st) {
  const empty = st.bucket === 'all'
    ? { icon: 'inbox', title: 'Nothing here yet', note: 'New inquiries from your website appear here as they arrive.' }
    : { icon: 'inbox', title: 'No leads at this stage' };
  return staleNote(st.stale) + orderButton(st) + table({ cols: COLS, rows: st.rows, rowAttrs: attrs, empty }) + moreButton(st);
}

/* ---------- the page ---------- */
let state = null;

/** Chips and list for the Leads page: {html, spam} (spam = the server's count of this business's spam, or null). */
export async function leadList(api) {
  wire(api);
  const held = state;
  let st, res;
  if (held?.rows.length) {                      // on screen before: all of it is read again
    res = await reread(api, held);
    st = res.ok ? res.st : held;
  } else {
    st = start(held?.bucket || 'all');
    st.oldest = Boolean(held?.oldest);
    res = await first(api, st);
  }
  st.stale = res.ok ? null : res;
  if (state === held) state = st;
  const failed = !st.rows.length && !res.ok;
  if (!failed) remember('lead', st.rows);
  const html = `${!failed && (st.rows.length || st.bucket !== 'all' || st.counts?.total) ? chips(st) : ''}
    ${block({ flush: true, body: `<div data-leads-list>${failed
      ? liveBody(res, () => '', { what: 'your leads' }) : listHtml(st)}</div>` })}`;
  return { html, spam: st.counts?.spam ?? null };
}
export const _reset = () => { state = null; };
/** The leads this page holds already, for the search (no further read). */
export const loadedLeads = () => (state ? state.rows : []);

let wired = false;
function wire(api) {
  const doc = globalThis.document;
  if (wired || !doc) return;
  wired = true;
  globalThis.addEventListener?.('hashchange', () => { if (!/^#\/customers\/leads\b/.test(location.hash)) state = null; });
  const fail = (box, text) => {
    box.querySelector('[data-leads-err]')?.remove();
    box.insertAdjacentHTML('beforeend', `<p class="showmore__err" role="alert" data-leads-err>${text}</p>`);
  };

  doc.addEventListener('click', async e => {
    const btn = e.target.closest?.('[data-leads-more]');
    if (!btn || !state || state.busy) return;
    const st = state, box = btn.closest('[data-leads-list]');
    st.busy = true; btn.disabled = true; btn.textContent = 'Getting more…';
    // everything was read and the server counts more: they arrived since, so the list is read again from the top
    const again = st.done ? await reread(api, st, total(st)) : null;
    const res = again || await more(api, st);
    st.busy = false;
    if (st !== state) return;                                   // left the page, or drawn afresh meanwhile
    const now = box.isConnected ? box : doc.querySelector('[data-leads-list]');
    if (again?.ok) {
      again.st.caughtUp = !again.st.rows.some(r => !st.ids.has(r.id));   // nothing new came: no button that does nothing
      state = again.st;
      remember('lead', state.rows);
      if (now) now.innerHTML = listHtml(state);
      return;
    }
    if (now !== box) {                                          // redrawn underneath and the read failed: show them there
      if (now && res.ok) { remember('lead', res.added, { add: true }); now.innerHTML = listHtml(st); }
      return;
    }
    if (!res.ok) { btn.disabled = false; btn.textContent = moreLabel(st); fail(box, res.status === 401 ? `You are signed out. ${tryAgain(res)}` : 'Could not get more just now. Tap to try again.'); return; }
    box.querySelector('[data-leads-err]')?.remove();
    box.querySelector('tbody')?.insertAdjacentHTML('beforeend', tableRows({ cols: COLS, rows: res.added, rowAttrs: attrs }));
    remember('lead', res.added, { add: true });
    if (!hasMore(st)) btn.parentElement.remove(); else { btn.disabled = false; btn.textContent = moreLabel(st); }
  });

  doc.addEventListener('click', async e => {
    const chip = e.target.closest?.('[data-filter-group="leads"] .chip');
    if (!chip || !state || state.busy) return;
    const bucket = chip.dataset.filterVal || 'all';
    const box = chip.closest('[data-filter-group="leads"]').parentElement.querySelector('[data-leads-list]');
    if (!box) return;
    for (const b of chip.parentElement.querySelectorAll('.chip')) {
      const on = b === chip;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-pressed', String(on));
    }
    await show(start(bucket), box);
  });

  doc.addEventListener('click', async e => {
    const btn = e.target.closest?.('[data-leads-order]');
    if (!btn || !state || state.busy) return;
    const next = start(state.bucket);
    next.oldest = !state.oldest;
    btn.disabled = true;
    await show(next, btn.closest('[data-leads-list]'));
  });

  async function show(st, box) {
    st.counts = state.counts;
    state = st;
    st.busy = true;
    box.setAttribute('aria-busy', 'true');
    const res = await first(api, st);
    st.busy = false;
    if (st !== state || !box.isConnected) return;
    box.removeAttribute('aria-busy');
    if (!res.ok && !st.rows.length) { box.innerHTML = ''; fail(box, res.status === 401 ? `You are signed out. ${tryAgain(res)}` : 'Could not get these leads just now. Tap the button above again.'); return; }
    remember('lead', st.rows);
    box.innerHTML = listHtml(st);
  }

  /* An answer saved anywhere (row or panel) is kept on the row the panel opens from. */
  const redrawRow = id => {
    const at = `[data-leads-list] tr[data-record="lead:${id}"]`;
    const tr = doc.querySelector(at);
    const row = state?.rows.find(r => r.id === id);
    if (!tr || !row) return;
    const had = Boolean(tr.contains?.(doc.activeElement));       // the row is replaced: its name button takes over
    tr.outerHTML = tableRows({ cols: COLS, rows: [row], rowAttrs: attrs });
    if (had) doc.querySelector(at)?.querySelector('[data-open-row]')?.focus({ preventScroll: true });
  };
  doc.addEventListener('jd:lead-outcome', e => {
    const row = state?.rows.find(r => r.id === e.detail.id);
    if (!row) return;
    row.outcome = e.detail.outcome;
    redrawRow(e.detail.id);
  });
}

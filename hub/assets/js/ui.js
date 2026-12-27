/* ==========================================================================
   ui.js — the component vocabulary. Views compose from these ONLY, so every
   screen is consistent by construction rather than by discipline.
   All helpers return HTML strings; the router injects them.
   ========================================================================== */

import { dayText } from './dates.js';

export const esc = s => String(s ?? '').replace(/[&<>"']/g,
  c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));

// FontFaceSet.load resolves with no matching faces if the stylesheet is
// unavailable. Keep local symbols in that case and on actual font failures.
if (typeof document !== 'undefined' && document.fonts?.load) {
  document.fonts.load('300 20px "Material Symbols Outlined"', 'menu').then(faces => {
    if (faces.some(face => face.status === 'loaded')) document.documentElement.classList.add('symbols-ready');
  }).catch(() => { /* Local symbols remain visible. */ });
}

const symbolAlternates = new Map(Object.entries({
  add: '+', close: '×', remove: '−', check: '✓', done: '✓', check_circle: '✓',
  search: '⌕', expand_more: '⌄', expand_less: '⌃', chevron_left: '‹', chevron_right: '›',
  arrow_back: '←', arrow_forward: '→', open_in_new: '↗', more_horiz: '…', more_vert: '⋮',
  trending_up: '↗', trending_down: '↘', trending_flat: '→', edit: '✎', refresh: '↻',
  menu: '☰', help: '?', info: 'i', error: '!', warning: '!', notifications: '!',
  share: '↗', article: '≡', calendar_today: '▦', calendar_month: '▦', home: '⌂',
  play_arrow: '▷', pause: 'Ⅱ', download: '↓', upload: '↑', bolt: 'ϟ',
  space_dashboard: '⌂', route: '↝', groups: '♟', auto_awesome: '✦', request_quote: '$',
  architecture: '△', campaign: '◁', account_balance: '$', credit_card: '▤', inventory_2: '□',
  travel_explore: '◎', diversity_3: '♟', language: '◎', palette: '◒', forum: '…',
  support_agent: '?', apps: '▦', settings: '⚙',
  task_alt: '✓', payments: '$', construction: '⚒', contact_phone: '☎', handshake: '⇄',
  event: '▣', visibility: '◉', flag: '⚑', insights: '↗', receipt_long: '≡',
  local_activity: '☆', query_stats: '↗', fact_check: '✓', manage_search: '⌕'
}));
export const icon = n => `<span class="material-symbols-outlined" aria-hidden="true" data-fallback="${symbolAlternates.get(n) || '·'}">${esc(n)}</span>`;

/* ---------- page header ---------- */
export function pageHead({ eyebrow, title, sub, actions = [] }) {
  return `<div class="page__head">
    <div class="page__titles">
      ${eyebrow ? `<div class="page__eyebrow">${icon('bolt')}${esc(eyebrow)}</div>` : ''}
      <h1 class="page__title">${esc(title)}</h1>
      ${sub ? `<p class="page__sub">${esc(sub)}</p>` : ''}
    </div>
    ${actions.length ? `<div class="page__actions">${actions.map(btn).join('')}</div>` : ''}
  </div>`;
}

export const btn = a => `<${a.href ? 'a' : 'button'}${a.href ? ` href="${esc(a.href)}"` : ''}${a.href && a.target ? ` target="${esc(a.target)}" rel="noopener noreferrer"` : ''}
  class="btn btn--${a.kind || 'ghost'}${a.small ? ' btn--sm' : ''}${a.full ? ' btn--full' : ''}"
  ${a.act ? `data-act="${esc(a.act)}"` : ''}${a.create ? ` data-create="${esc(a.create)}"` : ''}>${a.icon ? icon(a.icon) : ''}${esc(a.label)}</${a.href ? 'a' : 'button'}>`;

/* ---------- the four-verdict tile ----------
   An `unknown` tile is grey, dashed, shows an em-dash and states WHY.
   It must never render as 0 and never as green. */
export function tile(m) {
  const state = m.state || 'ok';
  const d = m.delta;
  const dir = !d ? null : d.dir || (d.value > 0 ? 'up' : d.value < 0 ? 'down' : 'flat');
  return `<div class="card tile lift is-${esc(state)}"${m.failed ? ' data-load-failed' : ''}>
    <div class="tile__top">
      <div class="tile__icon">${icon(m.icon || 'insights')}</div>
      ${d ? `<span class="tile__delta tile__delta--${dir}">
        ${icon(dir === 'up' ? 'trending_up' : dir === 'down' ? 'trending_down' : 'trending_flat')}
        ${esc(d.label)}</span>` : ''}
    </div>
    <div class="tile__value">${esc(m.display ?? '—')}</div>
    <div class="tile__label">${esc(m.label)}</div>
    ${m.note || m.link ? `<div class="tile__foot">
      ${m.note ? `<span>${esc(m.note)}</span>` : ''}
      ${m.link ? `<a class="tile__link" href="${esc(m.link.href)}">${esc(m.link.label)}${icon('chevron_right')}</a>` : ''}
    </div>` : ''}
    ${m.failed ? tryAgain(m.failed) : ''}
  </div>`;
}

/** Numbers that all could not be read say so once, not once per tile. */
export const tiles = (list, cls = '') => list.length > 1 && list.every(m => m.failed)
  ? `<div class="card block">${couldNotLoad('these numbers', { icon: 'insights', from: list.map(m => m.failed) })}</div>`
  : `<div class="tiles${cls ? ' ' + esc(cls) : ''}">${list.map(tile).join('')}</div>`;

/* ---------- block (titled card) ---------- */
const CHART_LABEL = /<div class="chart-unconnected__label">[^<]*<\/div>/g;
export function block({ title, icon: ic, action, body, flush, cls }) {
  // one chart with nothing to draw: the block's title already names it
  if (title && /^\s*<div class="chart-unconnected"/.test(body) && body.match(CHART_LABEL)?.length === 1) body = body.replace(CHART_LABEL, '');
  return `<div class="card block${cls ? ' ' + esc(cls) : ''}">
    ${title ? `<div class="block__head">
      ${ic ? `<span class="block__icon">${icon(ic)}</span>` : ''}
      <span class="block__title">${esc(title)}</span>
      ${action ? `<a class="block__action" href="${esc(action.href || '#')}">${esc(action.label)}${icon('chevron_right')}</a>` : ''}
    </div>` : ''}
    <div class="block__body${flush ? ' block__body--flush' : ''}">${body}</div>
  </div>`;
}

/* ---------- pills, chips ---------- */
export const pill = (label, kind = 'neutral') =>
  `<span class="pill pill--${esc(kind)}">${esc(label)}</span>`;

export const filterbar = (items, active = 0, { group = '' } = {}) =>
  `<div class="filterbar"${group ? ` data-filter-group="${esc(group)}"` : ''}>${items.map((c, i) => `<button type="button" class="chip${i === active ? ' is-active' : ''}"${c.val != null ? ` data-filter-val="${esc(c.val)}"` : ''}${group ? ` data-${esc(group)}-filter="${esc(c.val ?? c.label)}"` : ''} aria-pressed="${i === active}">
    ${c.icon ? icon(c.icon) : ''}${esc(c.label)}
    ${c.count != null ? `<span class="chip__count">${esc(c.count)}</span>` : ''}
  </button>`).join('')}</div>`;

/* ---------- rows ---------- */
/** Stable partition: open / to-do items first, completed last (order inside each group unchanged).
    The ONE ordering rule for every plan list (Mike 2026-12-11) so people never scroll past done work. */
export const openFirst = (list, isDone) =>
  [...list.filter(x => !isDone(x)), ...list.filter(x => isDone(x))];

function isSafeThumbUrl(url) {
  if (typeof url !== 'string') return false;
  const u = url.trim();
  return (u.startsWith('/uploads/') || u.startsWith('/api/biz/v1/files/')) && !u.includes('..');
}

export const row = r => `<div class="row${r.done ? ' row--done' : ''}${r.wrap ? ' row--wrap' : ''}${r.open ? ' row--click' : ''}"${r.open ? ` data-post-open="${esc(r.open)}" role="button" tabindex="0" aria-label="${esc('Open post: ' + r.title)}"` : ''}>
  ${isSafeThumbUrl(r.thumb)
    ? `<div class="row__thumb"><img src="${esc(r.thumb)}" alt="" loading="lazy"></div>`
    : (r.icon ? `<div class="row__icon">${icon(r.icon)}</div>` : '')}
  <div class="row__main">
    <div class="row__title">${esc(r.title)}</div>
    ${r.meta ? `<div class="row__meta">${esc(r.meta)}</div>` : ''}
    ${r.preview ? `<div class="row__preview">${esc(r.preview)}</div>` : ''}
  </div>
  ${r.side ? `<div class="row__side">${r.side}</div>` : ''}
</div>`;

export const rows = (list, emptyOpts) => list.length ? list.map(row).join('')
  : empty(emptyOpts && emptyOpts.title !== undefined || emptyOpts && emptyOpts.from !== undefined
    ? emptyOpts : { icon: 'inbox', title: 'Nothing here yet' });

/* ---------- table ----------
   plain: true keeps rows and columns on a phone as well, for a few short figures that are read by comparing the lines. */
export function table({ cols, rows: data, empty: emptyOpts, rowAttrs, plain = false }) {
  if (!data || !data.length) return empty(emptyOpts || { icon: 'table_rows', title: 'No rows yet' });
  return `<div class="tablewrap${plain ? ' tablewrap--plain' : ''}"><table${plain ? '' : ' class="cards"'}>
    <thead><tr>${cols.map(c =>
      `<th class="${[c.num ? 'num' : '', c.cls || ''].join(' ').trim()}">${esc(c.label)}</th>`).join('')}</tr></thead>
    <tbody>${tableRows({ cols, rows: data, rowAttrs })}</tbody>
  </table></div>`;
}

/* On a phone each row is drawn as a card (app.css `.cards`): headline, one line, money and state on the right,
   actions across the bottom, everything else labelled. A column may say its place with card: 'who' | 'what' |
   'money' | 'state' | 'act' | 'meta' (labelled) | 'line' (unlabelled) | 'none' (not on the card);
   otherwise it is worked out here. */
const MONEY_LABEL = /amount|total|quoted|spend|revenue|cost|value|price|balance|owed/i;
function cardPlaces(cols) {
  const place = cols.map(c => c.card || '');
  const free = i => !place[i];
  const claim = (name, i) => { if (i >= 0 && !place.includes(name)) place[i] = name; };
  claim('who', cols.findIndex((c, i) => free(i) && c.strong));
  claim('who', cols.findIndex((c, i) => free(i)));
  claim('money', cols.findIndex((c, i) => free(i) && c.num && MONEY_LABEL.test(c.label)));
  claim('state', cols.findIndex((c, i) => free(i) && /^(status|stage|state)$/i.test(c.label)));
  claim('what', cols.findIndex((c, i) => free(i) && !c.num && !c.mute));
  return place.map(p => p || 'meta');
}

/** The <tr> rows alone, so a list can add more of them to a table that is already drawn. */
export function tableRows({ cols, rows: data, rowAttrs }) {
  const places = cardPlaces(cols);
  return data.map(r => {
    const cells = cols.map((c, i) => {
      const v = typeof c.get === 'function' ? c.get(r) : r[c.key];
      const out = c.html ? String(v ?? '') : esc(v);
      const blank = out === '' || out === '—' || out === '<span class="muted">—</span>';
      let place = places[i];
      if (c.html && place !== 'none' && /<button[^>]*data-outcome|class="btn[ "]/.test(out)) place = 'act';
      if (blank && place !== 'who') place = 'none';
      const short = !c.html && !blank && String(v).length <= 17;      // "Paid Dec 24, 2026"
      return { c, out, place, short };
    });
    const hasMoney = cells.some(x => x.place === 'money');
    // a state sits beside the headline when there is no money, and on its own line when there is nothing to sit beside
    const stateAt = !hasMoney ? ' tc-top' : cells.some(x => x.place === 'what') ? '' : ' tc-solo';
    return `<tr${typeof rowAttrs === 'function' ? rowAttrs(r) : ''}>${cells.map(({ c, out, place, short }) =>
      `<td class="${c.num ? 'num ' : ''}${c.strong ? 'cell-strong ' : ''}${c.mute ? 'cell-mute ' : ''}tc-${place}${
        place === 'state' ? stateAt : ''}${short ? ' nowrap' : ''}${c.cls ? ` ${c.cls}` : ''}" data-label="${esc(c.label)}">${out}</td>`).join('')}</tr>`;
  }).join('');
}

/* ---------- states ----------
   Three states, never two: there is something, there is nothing, we could not look.
   "Nothing" may only be said after a read that worked. Every list, table, chart and tile takes the read it was
   built from (`from`, one api result or a list of them); when that read failed it draws "could not load" with
   "Try again" instead of the empty wording. scripts/test-honest-pages.mjs holds every page to this. */

/** A read the server answered with "this is not switched on" is an answer, not a failure. */
export const isOff = r => Boolean(r) && (r.kind === 'not_connected' || r.status === 404);

/** The first read that failed, or null. */
export const failed = (...reads) => reads.flat().find(r => r && r.ok === false && !isOff(r)) || null;

/* An expired sign-in is not "try again in a minute": nothing will load until the owner signs in. Only a read that
   the server answered 401 may say so, so every failed state is given the read(s) it was drawn from (`from`).
   Nothing is remembered between reads: a later refusal or a lost network is never called "signed out". */
const expired = from => [from].flat(2).some(r => r && r.ok === false && r.status === 401);
export { expired as signedOut };

/** Something the person typed or chose could not be sent because the sign-in has run out.
    kept = what the page still holds, so nobody starts over. */
export const signInFirst = (kept = '') =>
  `You are signed out. Sign in again in another tab, then press the button${kept ? `; ${kept}` : ' again'}.`;

export const tryAgain = from => expired(from)
  ? '<button type="button" class="btn btn--ghost btn--sm" data-signin>Sign in again</button>'
  : '<button type="button" class="btn btn--ghost btn--sm" data-retry>Try again</button>';

export const couldNotLoad = (what = 'this', { icon: ic = 'cloud_off', from = null } = {}) =>
  `<div class="empty" role="status" data-load-failed>${icon(ic)}<div class="empty__title">${expired(from) ? 'You are signed out' : `Can't show ${esc(what)} right now`}</div>
   <div class="empty__note">${expired(from) ? `Sign in again to see ${esc(what)}. Nothing is lost.` : 'Nothing is lost — try again in a minute.'}</div>${tryAgain(from)}</div>`;

/** The same, as one line, for a part of something that is otherwise there. */
export const partFailed = (what, from = null) =>
  `<div class="note note--warn" data-load-failed>${icon('cloud_off')}<span>${expired(from) ? `You are signed out, so ${esc(what)} can't be shown.` : `Can't show ${esc(what)} right now.`}</span>${tryAgain(from)}</div>`;

/** When nothing of a page could be read, the page says so once, with one button, and not once per card (app.js asks for it).
    A page that has something to show keeps every card, so the owner sees which part is missing. */
export function sayOnce(root) {
  const lost = [...new Set([...root.querySelectorAll('[data-load-failed]')].map(n => n.closest('.cc') || n))]
    .filter(n => ['empty', 'note', 'tile', 'cc'].some(c => n.classList.contains(c)));
  if (lost.length < 2) return 0;
  // a list that kept its rows from before says so itself: that line is then the one message
  const kept = lost.find(n => n.hasAttribute?.('data-kept'));
  const from = root.querySelector('[data-signin]') ? { ok: false, status: 401 } : null;
  // a card goes with everything around it that holds nothing else but its title
  const alone = n => [...n.parentElement.children].every(x => x === n || x.classList.contains('block__head'));
  const whole = n => { while (n.parentElement !== root && alone(n)) n = n.parentElement; return n; };
  const first = kept || lost.find(n => n.classList.contains('empty')) || lost[0];
  for (const n of lost) if (n !== first) whole(n).remove();
  if (kept) return lost.length;
  const place = whole(first);
  place.insertAdjacentHTML('beforebegin', `<div class="card block">${couldNotLoad('this page', { from })}</div>`);
  place.remove();
  return lost.length;
}

export const empty = ({ icon: ic = 'inbox', title = 'Nothing here yet', note = '', from = null, what = 'this' } = {}) =>
  failed(from) ? couldNotLoad(what, { icon: ic, from })
    : `<div class="empty">${icon(ic)}<div class="empty__title">${esc(title)}</div>
   ${note ? `<div class="empty__note">${esc(note)}</div>` : ''}</div>`;

function connectIconFor(what) {
  const s = String(what || '').toLowerCase();
  if (/pay|invoic|bill|payout|financ|profit|expense|tax|transaction/.test(s)) return 'payments';
  if (/ad|campaign/.test(s)) return 'campaign';
  if (/blog|article|publish|content/.test(s)) return 'article';
  if (/topic|seo|found|map/.test(s)) return 'travel_explore';
  if (/form/.test(s)) return 'dynamic_form';
  if (/ticket|support/.test(s)) return 'support_agent';
  if (/chat|conversation|messag/.test(s)) return 'forum';
  if (/file|photo|media/.test(s)) return 'folder_shared';
  if (/stock|invent|catalog|product/.test(s)) return 'inventory_2';
  if (/appoint|schedul|calendar|shift/.test(s)) return 'calendar_month';
  if (/staff|team|login/.test(s)) return 'groups';
  if (/location/.test(s)) return 'storefront';
  if (/quot|estimat/.test(s)) return 'request_quote';
  return 'hub';
}

/** Consumer-grade empty state for a section ready to be connected. */
export const notConnected = (what, why, { ctaHref = '#/ask', ctaLabel = 'Ask your agent to set this up', secondaryHref = '#/account/tools', secondaryLabel = 'View connected tools' } = {}) => {
  const label = String(what || 'This section').trim();
  const ic = connectIconFor(label);
  const noteText = why || `${label} is not connected yet. Connect it to track activity, alerts, and updates right here in JamDash.`;
  return `<div class="empty empty--connect" data-empty-state="ready-to-connect">
    <div class="empty--connect__badge">${icon(ic)}</div>
    <span class="empty--connect__pill">Ready to connect</span>
    <div class="empty__title">Set up ${esc(label)}</div>
    <div class="empty__note">${esc(noteText)}</div>
    <div class="empty--connect__actions">
      <a class="btn btn--accent" href="${esc(ctaHref)}">${icon('auto_awesome')} ${esc(ctaLabel)}</a>
      <a class="btn btn--ghost" href="${esc(secondaryHref)}">${esc(secondaryLabel)}</a>
    </div>
  </div>`;
};

export const note = (text, kind = '') =>
  `<div class="note${kind ? ` note--${kind}` : ''}">${icon(kind === 'warn' ? 'warning' : 'lightbulb')}
   <span>${esc(text)}</span></div>`;

export const demobar = text =>
  `<div class="demobar">${icon('science')}<span>${esc(text)}</span></div>`;

/* ---------- progress / stepper ---------- */
export const progress = (pct, left = '', right = '') => `<div>
  <div class="progress"><div class="progress__fill" style="width:${Math.max(0, Math.min(100, pct))}%"></div></div>
  ${left || right ? `<div class="progress__meta"><span>${esc(left)}</span><span>${esc(right)}</span></div>` : ''}
</div>`;

export const stepper = (steps, current) => `<div class="stepper">${steps.map((s, i) => {
  const cls = i < current ? 'is-done' : i === current ? 'is-current' : '';
  return `<div class="step ${cls}">
    <div class="step__dot">${i < current ? '<span class="material-symbols-outlined" style="font-size:15px">check</span>' : i + 1}</div>
    <div class="step__label">${esc(s)}</div></div>`;
}).join('')}</div>`;

/* ---------- approval card ---------- */
export const approval = a => `<div class="approval">
  <div class="approval__thumb">${icon(a.icon || 'image')}</div>
  <div class="approval__body">
    <div class="approval__meta">${pill(a.status || 'Awaiting you', 'warn')}
      <span>${esc(a.channel || '')}</span>${a.when ? `<span>· ${esc(a.when)}</span>` : ''}</div>
    <h3 class="approval__title">${esc(a.title)}</h3>
    <p class="approval__excerpt">${esc(a.excerpt)}</p>
    <div class="approval__actions">${a.actions !== undefined ? a.actions : `
      ${btn({ label: 'Approve', kind: 'primary', icon: 'check', small: true, act: 'approve' })}
      ${btn({ label: 'Ask for changes', icon: 'edit_note', small: true, act: 'changes' })}
      ${btn({ label: 'See it', icon: 'visibility', small: true, act: 'view' })}`}
    </div>
  </div>
</div>`;

/* ---------- calendar ---------- */
const MONTH_NAMES = ['January','February','March','April','May','June','July',
  'August','September','October','November','December'];

/** clickable is a click-to-add affordance (data-act="add-appt"), not a link —
    the demo handler in app.js acknowledges it without wiping the cell. */
export function calendar({ year, month, today, items = [], clickable = false, none = '' }) {
  const first = new Date(year, month, 1);
  const start = first.getDay();
  const days = new Date(year, month + 1, 0).getDate();
  const monthName = MONTH_NAMES[month] || '';
  const byDay = {};
  items.forEach(i => (byDay[i.day] ||= []).push(i));
  const cells = [];
  for (let i = 0; i < start; i++) cells.push('<div class="cal__day cal__day--out"></div>');
  for (let d = 1; d <= days; d++) {
    const its = byDay[d] || [];
    // days with nothing on them collapse on mobile, so the month reads as an agenda
    cells.push(`<div class="cal__day${d === today ? ' cal__day--today' : ''}${
        its.length ? '' : ' cal__day--empty'}">
      <div class="cal__num" data-month="${esc(monthName)}"><span>${d}</span></div>
      ${its.map(i => { const inner = `${icon(i.icon || 'circle')}<span>${esc(i.label)}</span>`, cls = `calitem calitem--${esc(i.kind || 'sched')}`;
        // only an entry with a record behind it opens something; anything else is not a button
        return i.id ? `<button type="button" class="${cls}" data-cal="${esc(i.id)}">${inner}</button>` : `<span class="${cls}">${inner}</span>`; }).join('')}
      ${clickable ? `<button type="button" class="cal__add" data-act="add-appt"
        aria-label="Add an appointment on ${esc(monthName)} ${d}">${icon('add')}</button>` : ''}
    </div>`);
  }
  while (cells.length % 7) cells.push('<div class="cal__day cal__day--out"></div>');
  return `${none && !items.length ? `<p class="cal__none">${esc(none)}</p>` : ''}<div class="cal">
    ${['Sun','Mon','Tue','Wed','Thu','Fri','Sat'].map(d => `<div class="cal__dow">${d}</div>`).join('')}
    ${cells.join('')}
  </div>`;
}

/* ---------- media + swatches ---------- */
export const mediaCard = m => `<div class="card mediacard lift">
  <div class="mediacard__thumb">${icon(m.icon || 'movie')}
    ${m.dur ? `<span class="mediacard__dur">${esc(m.dur)}</span>` : ''}</div>
  <div class="mediacard__body">
    <div class="mediacard__name">${esc(m.name)}</div>
    <div class="mediacard__meta">${esc(m.meta || '')}</div>
  </div></div>`;

export const swatch = s => `<div class="swatch">
  <div class="swatch__chip" style="background:${esc(s.hex)}"></div>
  <div class="swatch__body"><div class="swatch__name">${esc(s.name)}</div>
  <div class="swatch__hex">${esc(s.hex)}</div></div></div>`;

export const grid = (html, kind = '2') => `<div class="grid grid--${kind}">${html}</div>`;

/* ---------- live states (tenant /hub/) ----------
   One rule for every live block: real data renders; a source with nothing behind it says
   "isn't connected yet"; a source that failed says it can't be shown and why. Never fixture data,
   never a confident zero for something that was not measured. */
export function liveBody(res, render, { what = 'this', icon: ic } = {}) {
  if (res && res.ok) return render(res.data);
  // Not-switched-on (404) or not_connected is NOT a transient failure and NOT "you have none": say plainly the
  // source isn't connected (no "Set up" CTA; host 183 / host 561), so an owner never reads it as zero records.
  if (res && (res.kind === 'not_connected' || res.status === 404)) {
    return empty({
      icon: ic || 'inbox',
      title: `${cap1(what)} isn't connected yet`,
      note: `${cap1(what)} will show here once it is switched on for your business. Nothing is wrong on your side.`
    });
  }
  return couldNotLoad(what, { icon: ic || 'cloud_off', from: res });
}
const cap1 = s => String(s).charAt(0).toUpperCase() + String(s).slice(1);

/** verdict (ok|warn|bad|unknown) -> tile state; empty sections read as a calm "nothing yet". */
export const verdictState = v => (v === 'ok' || v === 'warn' || v === 'bad') ? v : 'unknown';

/* ---------- theme switcher (Light / Dark / System; theme.js saves the choice) ---------- */
export function themePicker(active = 'system') {
  const opts = [
    { id: 'light',  label: 'Light',  icon: 'light_mode' },
    { id: 'dark',   label: 'Dark',   icon: 'dark_mode' },
    { id: 'system', label: 'System', icon: 'contrast' }
  ];
  return `<div class="theme-seg" role="group" aria-label="Appearance theme">${opts.map(o =>
    `<button type="button" class="theme-seg__btn${active === o.id ? ' is-active' : ''}" data-theme-pick="${o.id}" aria-pressed="${active === o.id}">${icon(o.icon)}<span>${esc(o.label)}</span></button>`
  ).join('')}</div>`;
}

/* ==========================================================================
   Ads components (2026-11-30, ported from the Ads Hub's gauge/donut/spark/hbar/linechart/phone
   renderers; structure only, never a client's numbers). Pure functions: SVG/HTML strings.
   Rules: every one takes MEASURED inputs or null; a null/NaN input draws the grey "unknown" form,
   never a zero bar. Single-series charts use --accent; multi-series use --chart-1..8.
   ========================================================================== */
const isNum = v => typeof v === 'number' && Number.isFinite(v);
const SERIES = [
  'var(--chart-1)', 'var(--chart-2)', 'var(--chart-3)', 'var(--chart-4)',
  'var(--chart-5)', 'var(--chart-6)', 'var(--chart-7)', 'var(--chart-8)'
];

/** Outcome buttons for a lead (Booked / Junk / No answer). Live only: the click handler in app.js saves through
    api.markLeadOutcome and shows the server's answer. outcome = what the server holds now (null = not marked). */
export function outcomeButtons({ id, outcome }) {
  if (!Number.isInteger(id)) return '<span class="muted">—</span>';
  const L = { booked: 'Booked', junk: 'Junk', no_answer: 'No answer' };
  return `<div class="outcomebtns" data-lead="${id}">${Object.entries(L).map(([k, label]) =>
    `<button type="button" class="btn btn--ghost btn--sm${outcome === k ? ' is-picked' : ''}" data-outcome="${k}"
      aria-pressed="${outcome === k}">${esc(label)}</button>`).join('')}</div>`;
}

/** Half-circle gauge. value/max/stopLine are numbers or null. direction: 'below' = lower is better
    (a cost: the stop line is a ceiling), 'above' = higher is better (a rate: the line is a floor).
    No value, or no max -> the grey unknown gauge with its reason. */
const goalWords = (line, direction) => (direction === 'below' ? `Keep it at ${line} or less` : `Goal: ${line} or more`);
export function gauge({ label, value, display, max, stopLine, stopDisplay, direction = 'below', note }) {
  const known = isNum(value);                       // a measured value
  const drawable = known && isNum(max) && max > 0;  // no scale -> the value is shown, no arc is invented
  const frac = drawable ? Math.max(0, Math.min(1, value / max)) : 0;
  let state = 'unknown';
  if (known && isNum(stopLine)) {
    const bad = direction === 'below' ? value > stopLine : value < stopLine;
    state = bad ? 'bad' : 'ok';
  } else if (known) state = 'neutral';
  const R = 52, CX = 64, CY = 64;
  const pt = f => { const a = Math.PI * (1 - f); return [CX + R * Math.cos(a), CY - R * Math.sin(a)]; };
  // Semicircle sweep is f * 180 deg <= 180 deg, so SVG large-arc-flag is always 0.
  const arc = f => { const [x, y] = pt(f); return `M ${CX - R} ${CY} A ${R} ${R} 0 0 1 ${x.toFixed(3)} ${y.toFixed(3)}`; };
  const tick = drawable && isNum(stopLine) && stopLine >= 0 && stopLine <= max
    ? (() => { const a = Math.PI * (1 - stopLine / max);
        const x1 = CX + (R - 9) * Math.cos(a), y1 = CY - (R - 9) * Math.sin(a);
        const x2 = CX + (R + 9) * Math.cos(a), y2 = CY - (R + 9) * Math.sin(a);
        return `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" class="gauge__stop"/>`; })()
    : '';
  return `<div class="gauge gauge--${state}" role="img" aria-label="${esc(label)}: ${esc(known ? (display ?? value) : 'unknown')}">
    <svg viewBox="0 0 128 76" class="gauge__svg" aria-hidden="true">
      <path d="${arc(1)}" class="gauge__track"/>
      ${drawable && frac > 0 ? `<path d="${arc(frac)}" class="gauge__fill"/>` : ''}${tick}
    </svg>
    <div class="gauge__value">${esc(known ? (display ?? String(value)) : '—')}</div>
    <div class="gauge__label">${esc(label)}</div>
    <div class="gauge__note">${esc(known ? (isNum(stopLine) ? goalWords(stopDisplay ?? stopLine, direction) : (note || '')) : (note || 'Not enough measured data yet'))}</div>
  </div>`;
}

/** Donut of shares. parts: [{label, value}]; non-finite or negative values are dropped, a total of 0 is unknown. */
export function donut({ parts, centerLabel = '', centerValue = '' }) {
  const ps = (parts || []).filter(p => isNum(p.value) && p.value > 0);
  const total = ps.reduce((s, p) => s + p.value, 0);
  if (!total) return `<div class="donut donut--unknown">${empty({ icon: 'donut_large', title: 'Nothing to split yet' })}</div>`;
  const R = 40, C = 2 * Math.PI * R;
  let off = 0;
  const segs = ps.map((p, i) => {
    const len = C * p.value / total;
    const s = `<circle cx="50" cy="50" r="${R}" fill="none" stroke-width="14" stroke="${SERIES[i % SERIES.length]}"
      stroke-dasharray="${len.toFixed(2)} ${(C - len).toFixed(2)}" stroke-dashoffset="${(-off).toFixed(2)}" transform="rotate(-90 50 50)"/>`;
    off += len; return s;
  }).join('');
  return `<div class="donut">
    <svg viewBox="0 0 100 100" class="donut__svg" role="img" aria-label="${esc(centerLabel || 'Share breakdown')}">${segs}
      <text x="50" y="49" text-anchor="middle" class="donut__val">${esc(centerValue)}</text>
      <text x="50" y="62" text-anchor="middle" class="donut__lab">${esc(centerLabel)}</text></svg>
    <ul class="legend">${ps.map((p, i) => `<li><span class="legend__dot" style="background:${SERIES[i % SERIES.length]}"></span>
      <span class="legend__name">${esc(p.label)}</span><span class="legend__val">${esc(p.display ?? Math.round(100 * p.value / total) + '%')}</span></li>`).join('')}</ul>
  </div>`;
}

/** Tiny trend line. values: numbers (null = a gap). Fewer than 2 real points -> nothing is drawn. */
export function spark(values, { label = 'Trend' } = {}) {
  const pts = (values || []).map((v, i) => [i, v]).filter(([, v]) => isNum(v));
  if (pts.length < 2) return `<span class="spark spark--unknown" aria-label="${esc(label)}: not enough data">—</span>`;
  const n = (values || []).length - 1 || 1;
  const lo = Math.min(...pts.map(p => p[1])), hi = Math.max(...pts.map(p => p[1])), span = hi - lo || 1;
  const d = pts.map(([i, v], k) => `${k ? 'L' : 'M'} ${(100 * i / n).toFixed(1)} ${(22 - 20 * (v - lo) / span).toFixed(1)}`).join(' ');
  return `<svg class="spark" viewBox="0 0 100 24" preserveAspectRatio="none" role="img" aria-label="${esc(label)}"><path d="${d}" fill="none" class="spark__line"/></svg>`;
}

/** Horizontal bars. rows: [{label, value, display}]; the longest bar is 100%. Unknown values keep their row, no bar. */
export function hbar(rows, { empty: emptyTitle = 'Nothing to compare yet' } = {}) {
  const rs = rows || [];
  if (!rs.length) return empty({ icon: 'bar_chart', title: emptyTitle });
  const max = Math.max(0, ...rs.filter(r => isNum(r.value)).map(r => r.value));
  return `<div class="hbar">${rs.map(r => `<div class="hbar__row">
    <div class="hbar__label" title="${esc(r.label)}">${esc(r.label)}</div>
    <div class="hbar__track">${isNum(r.value) && max > 0 ? `<div class="hbar__fill" style="width:${Math.max(2, 100 * r.value / max).toFixed(1)}%"></div>` : ''}</div>
    <div class="hbar__val">${esc(isNum(r.value) ? (r.display ?? r.value) : '—')}</div></div>`).join('')}</div>`;
}

/** Line chart. series: [{name, points:[{x:label, y:number|null}]}] sharing x labels. A null y breaks the line (a gap is
    not a zero). Fewer than 2 plotted points in every series -> empty state. */
export function lineChart({ series, yFormat = v => String(v), xLabels = null }) {
  const ss = (series || []).filter(s => (s.points || []).some(p => isNum(p.y)));
  const plotted = Math.max(0, ...ss.map(s => s.points.filter(p => isNum(p.y)).length));
  if (!ss.length || plotted < 2) return empty({ icon: 'show_chart', title: 'Not enough days measured to draw a line' });
  const W = 320, H = 120, PL = 2, PR = 2, PT = 6, PB = 4;
  const n = Math.max(...ss.map(s => s.points.length)) - 1 || 1;
  const ys = ss.flatMap(s => s.points.map(p => p.y).filter(isNum));
  const lo = Math.min(0, ...ys), hi = Math.max(...ys), span = hi - lo || 1;
  const X = i => PL + (W - PL - PR) * i / n, Y = v => PT + (H - PT - PB) * (1 - (v - lo) / span);
  const paths = ss.map((s, k) => {
    let d = '', pen = false;
    s.points.forEach((p, i) => { if (!isNum(p.y)) { pen = false; return; } d += `${pen ? 'L' : 'M'} ${X(i).toFixed(1)} ${Y(p.y).toFixed(1)} `; pen = true; });
    return `<path d="${d}" fill="none" stroke="${SERIES[k % SERIES.length]}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  }).join('');
  const labels = xLabels || ss[0].points.map(p => dayText(p.x));
  return `<div class="linechart">
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" class="linechart__svg" role="img" aria-label="${esc(ss.map(s => s.name).join(', '))} by day">
      <line x1="${PL}" y1="${Y(lo)}" x2="${W - PR}" y2="${Y(lo)}" class="linechart__axis"/>
      <line x1="${PL}" y1="${Y(hi)}" x2="${W - PR}" y2="${Y(hi)}" class="linechart__grid"/>${paths}
    </svg>
    <div class="linechart__x"><span>${esc(labels[0] ?? '')}</span><span>${esc(labels[labels.length - 1] ?? '')}</span></div>
    <div class="linechart__meta"><span>Peak ${esc(yFormat(hi))}</span>
      <ul class="legend legend--inline">${ss.map((s, k) => `<li><span class="legend__dot" style="background:${SERIES[k % SERIES.length]}"></span>${esc(s.name)}</li>`).join('')}</ul></div>
  </div>`;
}

/** Phone mock of a search ad, drawn from REAL ad text (headlines/descriptions/final url the ads store holds).
    No headlines -> the empty state, never placeholder copy. */
export function phonePreview({ headlines, descriptions, url, label = 'Ad' }) {
  const hs = (headlines || []).map(h => typeof h === 'string' ? h : h && h.text).filter(Boolean);
  const ds = (descriptions || []).map(h => typeof h === 'string' ? h : h && h.text).filter(Boolean);
  if (!hs.length) return empty({ icon: 'smartphone', title: 'No ad text on file yet' });
  let host = '';
  try { host = url ? new URL(url).hostname.replace(/^www\./, '') : ''; } catch (_) { host = ''; }
  return `<div class="phone" role="img" aria-label="${esc(label)} preview">
    <div class="phone__bar"></div>
    <div class="phone__ad">
      <div class="phone__sponsored"><span class="phone__tag">Ad</span>${host ? `<span>${esc(host)}</span>` : ''}</div>
      <div class="phone__headline">${esc(hs.slice(0, 3).join(' | '))}</div>
      ${ds.length ? `<div class="phone__desc">${esc(ds.slice(0, 2).join(' '))}</div>` : ''}
    </div></div>`;
}

/** Open-text body: shown exactly as written (escaped, line breaks kept), never parsed for numbers. */
export const openText = t => t ? `<div class="opentext">${esc(t)}</div>` : '';

/* ---------- Honest chart/gauge wrapper helpers (Wave-1 PR1) ----------
   Every chart/gauge wrapper checks source connectivity and finite numeric data.
   When a source is absent, null, empty, or non-finite, it renders an honest
   grey "not connected" card/state — NEVER NaN, undefined, or fake placeholder 0. */

export function notConnectedChart({ label = '', note = '', icon: ic = 'hub', inline = false, from = null, what = '' } = {}) {
  if (failed(from)) {
    return inline ? `<span class="chart-unconnected chart-unconnected--inline" data-load-failed>— ${tryAgain(from)}</span>`
      : couldNotLoad(what || label || 'this', { icon: ic, from });
  }
  const reason = note || 'No data recorded yet.';
  if (inline) {
    return `<span class="chart-unconnected chart-unconnected--inline" data-chart-state="not-connected" aria-label="${esc(label ? `${label}: no data yet` : 'no data yet')}">No data yet</span>`;
  }
  return `<div class="chart-unconnected" data-chart-state="not-connected" role="status" aria-label="${esc(label ? `${label}: no data yet` : 'no data yet')}">
    <div class="chart-unconnected__ic">${icon(ic)}</div>
    ${label ? `<div class="chart-unconnected__label">${esc(label)}</div>` : ''}
    <div class="chart-unconnected__badge">No data yet</div>
    <div class="chart-unconnected__note">${esc(reason)}</div>
  </div>`;
}

export function safeGauge({ connected = true, label = '', value, display, max, stopLine, stopDisplay, direction = 'below', note, from = null, what = '' } = {}) {
  if (failed(from)) return couldNotLoad(what || label || 'this', { icon: 'speed', from });
  if (!connected || !isNum(value) || !isNum(max) || max <= 0) {
    return notConnectedChart({ label, note: note || 'No live scores measured yet.', icon: 'speed' });
  }
  const safeDisplay = display !== undefined && display !== null && !/\b(NaN|undefined)\b/.test(String(display))
    ? String(display)
    : String(value);
  return gauge({
    label, value, display: safeDisplay, max,
    stopLine: isNum(stopLine) ? stopLine : null,
    stopDisplay, direction, note
  });
}

export function safeDonut({ connected = true, label = '', parts = [], centerLabel = '', centerValue = '', note, from = null, what = '' } = {}) {
  if (failed(from)) return couldNotLoad(what || label || centerLabel || 'this', { icon: 'donut_large', from });
  const valid = (parts || []).filter(p => p && isNum(p.value) && p.value > 0);
  const total = valid.reduce((s, p) => s + p.value, 0);
  if (!connected || !valid.length || !isNum(total) || total <= 0) {
    return notConnectedChart({ label: label || centerLabel, note: note || 'No breakdown data recorded yet.', icon: 'donut_large' });
  }
  return donut({ parts: valid, centerLabel, centerValue });
}

export function safeSpark({ connected = true, values = [], label = 'Trend', note, from = null } = {}) {
  if (failed(from)) return notConnectedChart({ label, inline: true, from });
  const pts = (values || []).filter(isNum);
  if (!connected || pts.length < 2) {
    return notConnectedChart({ label, note, inline: true });
  }
  return spark(values, { label });
}

export function safeHbar({ connected = true, label = '', rows: rs = [], note, from = null, what = '' } = {}) {
  if (failed(from)) return couldNotLoad(what || label || 'this', { icon: 'bar_chart', from });
  const validRows = (rs || []).filter(r => r && isNum(r.value));
  if (!connected || !validRows.length) {
    return notConnectedChart({ label, note: note || 'Nothing to compare yet.', icon: 'bar_chart' });
  }
  return hbar(rs);
}

export function safeLineChart({ connected = true, label = '', series = [], yFormat = v => String(v), xLabels = null, note, from = null, what = '' } = {}) {
  if (failed(from)) return couldNotLoad(what || label || 'this', { icon: 'show_chart', from });
  const ss = (series || []).filter(s => s && (s.points || []).filter(p => p && isNum(p.y)).length >= 2);
  if (!connected || !ss.length) {
    return notConnectedChart({ label, note: note || 'Not enough snapshots yet to plot a trend.', icon: 'show_chart' });
  }
  return lineChart({ series: ss, yFormat, xLabels });
}

/** Local Map Pack Geo-Grid heatmap (pure HTML/CSS, zero external map deps).
    points: [{ rank: number|null, row?: number, col?: number, label?: string }]
    When disconnected or empty -> honest grey "not connected" card. */
export function geoGrid({ connected = true, label = 'Google Maps, area by area', size = 0, points = [], keyword = '', note = '', from = null, what = '' } = {}) {
  if (failed(from)) return couldNotLoad(what || label, { icon: 'grid_on', from });
  const pts = Array.isArray(points) ? points.filter(Boolean) : [];
  if (!connected || !pts.length) {
    return notConnectedChart({ label, note: note || 'No local map grid scan on file yet', icon: 'grid_on' });
  }
  const n = (isNum(size) && size >= 2 && size <= 15) ? Math.round(size) : Math.max(2, Math.round(Math.sqrt(pts.length)));
  const cells = pts.slice(0, n * n).map((p, idx) => {
    const r = isNum(p.rank) && p.rank > 0 ? Math.round(p.rank) : null;
    const cls = r === null ? 'geogrid__cell--none'
      : r <= 3 ? 'geogrid__cell--top3'
      : r <= 10 ? 'geogrid__cell--p1'
      : 'geogrid__cell--low';
    const txt = r === null ? '—' : String(r);
    const title = p.label ? `${p.label}: ${r === null ? 'Not in top 20' : `Rank #${r}`}` : `Point ${idx + 1}: ${r === null ? 'Not in top 20' : `Rank #${r}`}`;
    return `<div class="geogrid__cell ${cls}" title="${esc(title)}">${esc(txt)}</div>`;
  }).join('');
  return `<div class="geogrid" role="img" aria-label="${esc(label)}${keyword ? ` for ${esc(keyword)}` : ''}">
    ${keyword ? `<div class="geogrid__meta">Keyword: <strong>${esc(keyword)}</strong> · ${n}×${n} grid</div>` : ''}
    <div class="geogrid__grid" style="grid-template-columns:repeat(${n}, minmax(28px, 1fr))">${cells}</div>
    <div class="geogrid__legend">
      <span><i class="geogrid__dot geogrid__cell--top3"></i>Top 3</span>
      <span><i class="geogrid__dot geogrid__cell--p1"></i>4–10</span>
      <span><i class="geogrid__dot geogrid__cell--low"></i>11+</span>
      <span><i class="geogrid__dot geogrid__cell--none"></i>Not ranked</span>
    </div>
  </div>`;
}

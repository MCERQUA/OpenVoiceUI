/* LIVE HOME — a real business on its own address (https://<tenant>.jam-bot.com/hub/).
   First screen, in this order: what needs the owner, who wants work from them, who owes them money. Then what
   was really finished for them, then the rest of the business, then (closed) the plan and the calendar.
   Every number comes from GET /api/biz/v1/hub/home (server-side counts over this business's own records), the
   feed, or the business's own lead list. Unknown stays unknown: a part that cannot be read says so. The fixture
   Home (home.js) is untouched and still drives jamdash.jam-bot.com. */

import { clockTime } from '../clock.js';
import { pageHead, block, rows, note,
         progress, icon, esc, calendar as calGrid, liveBody, verdictState, empty, btn,
         tryAgain, signedOut, failed, couldNotLoad } from '../ui.js';
import { publishWarning } from './social.js';
import { usd } from '../money.js';
import { todayKey } from '../dates.js';
import { sayDay, sayAgo, sayWhen, sayAsOf } from '../say.js';
import { phoneNumber } from '../phone-number.js';
import { NEW_LEADS, leadsWaiting } from '../adapters.js';

const DOW_NAMES = ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
const MONTH_NAMES = ['January','February','March','April','May','June','July',
  'August','September','October','November','December'];

/** a dollar figure; null / non-finite (unknown) -> '—', never "$NaN" or a confident "$0". */
export const money = usd;
const greeting = d => (d.getHours() < 12 ? 'Good morning' : d.getHours() < 18 ? 'Good afternoon' : 'Good evening');
const plural = (n, one, many = `${one}s`) => `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`;

const count = (sec, field) => {
  const n = sec?.counts?.[field];
  return sec?.state === 'live' && sec.verdict !== 'unknown' && Number.isSafeInteger(n) && n >= 0 ? n : null;
};

/* "Can't show it" is its own state: never "none", never a zero. It is given the read(s) it was drawn from: a lapsed
   sign-in offers to sign in again, anything else "Try again" (both redraw the page, app.js). */
const failLine = (words, from) => `<div class="home-cannot" data-load-failed>${icon('cloud_off')}<span>${words}</span>
  ${tryAgain(from)}</div>`;
const cannot = (what, from = null) => failLine(signedOut(from) ? `You are signed out, so ${esc(what)} can't be shown.`
  : `Can't show ${esc(what)} right now.`, from);
const unchecked = (what, from) => failLine(signedOut(from) ? `You are signed out, so ${esc(what)} can't be checked.`
  : `Could not check ${esc(what)} just now.`, from);
const andList = words => (words.length < 2 ? words.join('') : `${words.slice(0, -1).join(', ')} and ${words.at(-1)}`);
const staleLine = sec => (sec?.stale
  ? `<div class="home-stale">Out of date${sec.as_of ? `, last read ${esc(sayAgo(sec.as_of))}` : ''}</div>` : '');

/** one hub section -> a tile, for the section overview pages (live-sections.js). Home itself draws no tiles.
    Nothing recorded, or not known: a dash with the reason below it, the same on every page. */
export function sectionTile(api, sec, { label, icon: ic, value, display, link, note }) {
  if (!sec) return api.unknownMetric(label, { note: 'Not part of this summary yet' }, { icon: ic, link });
  if (sec.state === 'empty' || sec.verdict === 'unknown' || value === null || value === undefined) {
    return api.unknownMetric(label, { note: sec.reason || 'Not measured yet' }, { icon: ic, link });
  }
  return api.metric({ value, display: display ?? String(value), state: verdictState(sec.verdict),
    label, icon: ic, note: note ?? sec.reason, link });
}

/* ---------- needs you ---------- */
const SRC_LABEL = { records: 'Your records', record: 'Your records', course: 'Your plan', canvas: 'Your pages',
  social: 'Social post', promises: 'Follow-up', deliverable: 'Made for you', deliverables: 'Made for you' };
/* What the owner loses by waiting: something made for them waits for a yes; then a record to check; then a plan step. */
const URGENCY = { deliverable: 0, social: 0, record: 1, records: 1, promises: 1, canvas: 2, course: 3 };
const GO_LABEL = { deliverable: 'Review', social: 'Review', record: 'Check', records: 'Check' };
const RECORD_PAGES = { invoice: '#/payments/invoices', payment: '#/payments', estimate: '#/quotes',
  job: '#/customers/jobs', contact: '#/customers/contacts', lead: '#/customers/leads' };
export const byUrgency = cards => cards.map((c, i) => [c, i])
  .sort((a, b) => ((URGENCY[a[0].source?.type] ?? 2) - (URGENCY[b[0].source?.type] ?? 2)) || a[1] - b[1])
  .map(x => x[0]);

/* What an owner is asked to approve has to be seen. Only this business's own files are ever loaded. */
const OWN_FILE = /^\/(uploads|pages)\/(?!.*\.\.)[^\s"'<>\\]+$/;
const ownMedia = c => (Array.isArray(c.media) ? c.media : []).filter(m => m && ['image', 'video', 'audio'].includes(m.type)
  && typeof m.url === 'string' && OWN_FILE.test(m.url)).slice(0, 6);
function thumb(c) {
  const m = ownMedia(c).find(x => x.type !== 'audio');
  if (!m) return '';
  return m.type === 'video'
    ? `<video class="need__thumb" src="${esc(m.url)}#t=0.1" preload="metadata" muted playsinline aria-hidden="true" tabindex="-1" data-need-media="thumb"></video>`
    : `<img class="need__thumb" src="${esc(m.url)}" alt="" loading="lazy" decoding="async" data-need-media="thumb">`;
}
function large(c) {
  const what = c.title || 'this';
  return ownMedia(c).map(m => (m.type === 'video'
    ? `<video class="need__full" src="${esc(m.url)}#t=0.1" preload="metadata" controls playsinline aria-label="Video for: ${esc(what)}" data-need-media="full"></video>`
    : m.type === 'audio'
      ? `<audio class="need__full" src="${esc(m.url)}" preload="none" controls aria-label="Sound for: ${esc(what)}"></audio>`
      : `<img class="need__full" src="${esc(m.url)}" alt="Picture for: ${esc(what)}" loading="lazy" decoding="async" data-need-media="full">`)).join('');
}
/** A picture that will not load is said, never left as a blank or a broken square. */
export function mediaFailed(event) {
  const el = event?.target;
  if (!el?.matches?.('[data-need-media]')) return;
  el.outerHTML = el.dataset.needMedia === 'thumb'
    ? '<span class="need__thumb need__thumb--lost" role="img" aria-label="The picture did not load">No picture</span>'
    : '<p class="need__lost" role="status">The picture did not load. Tap “See it” to look before you approve.</p>';
}
// media errors do not bubble, so they are caught on the way down
globalThis.document?.addEventListener?.('error', mediaFailed, true);

/** One real "needs you" card as a compact row with one button. Opening it shows the words and the real actions:
    Approve / Ask for changes call the feed's own action route (app.js wires [data-feed-act]); See it opens the page. */
export function needsCard(c) {
  const verbs = Array.isArray(c.verbs) ? c.verbs : [];
  const id = String(c.id || '');
  const ver = Number.isSafeInteger(c.state_version) && c.state_version >= 0 ? c.state_version : '';
  const type = typeof c.source?.type === 'string' ? c.source.type : '';
  const ref = typeof c.source?.ref === 'string' ? c.source.ref : '';
  const own = type === 'record' || type === 'records' ? RECORD_PAGES[ref.split('/')[0]] : null;
  const url = c.source && typeof c.source.url === 'string' && /^(#\/|\/pages\/)[A-Za-z0-9_\-\/.#?=&%]*$/.test(c.source.url)
    ? c.source.url : own || '#/content';
  const step = type === 'course';
  const body = String(c.body || '').replace(/Tap Approve once you have done this\.?/i, 'Tap “I did this” when it is done.')
    .replace(/\s+/g, ' ').trim();
  const act = (verb, label, ic, kind) => `<button type="button" class="btn btn--${kind || 'ghost'} btn--sm" data-feed-act="${verb}" data-feed-id="${esc(id)}" data-feed-ver="${ver}" data-feed-type="${esc(type)}" data-feed-ref="${esc(ref)}">${icon(ic)}${esc(label)}</button>`;
  const actions = [
    verbs.includes('approve') ? act('approve', step ? 'I did this' : 'Approve', 'check', 'primary') : '',
    verbs.includes('comment') ? act('changes', step ? 'Send a note' : 'Ask for changes', 'edit_note') : '',
    btn({ label: 'See it', icon: 'visibility', small: true, href: url })
  ].join('') + (verbs.includes('comment')
    ? `<form class="feed-ask" data-feed-form="${esc(id)}" data-feed-ver="${ver}" hidden style="flex-basis:100%">
         <label class="muted" for="fa-${esc(id)}" style="font-size:13px">${step ? 'Your note' : 'What should change?'}</label>
         <textarea id="fa-${esc(id)}" name="text" rows="2" maxlength="2000" required style="width:100%;font:inherit"></textarea>
         <button type="submit" class="btn btn--primary btn--sm">Send</button></form>` : '')
    + `<span class="muted" data-feed-note="${esc(id)}" role="status" style="font-size:12.5px"></span>`;
  const day = sayDay(c.at);
  const meta = [SRC_LABEL[type] || '', /^[A-Z]/.test(day) ? `since ${day}` : day]      // "3 days ago", "since Aug 24"
    .filter(Boolean).join(' · ');
  return `<details class="need"><summary class="need__sum">
    ${thumb(c)}<span class="need__main"><span class="need__title">${esc(c.title || 'Untitled')}</span>${meta ? `<span class="need__meta">${esc(meta)}</span>` : ''}</span>
    <span class="btn btn--primary btn--sm need__go"><span class="need__go-open">${esc(GO_LABEL[type] || 'Open')}</span><span class="need__go-close">Close</span></span>
  </summary><div class="need__body">${large(c)}${body ? `<p>${esc(body.length > 260 ? `${body.slice(0, 259).trim()}…` : body)}</p>` : ''}
    <div class="approval__actions">${actions}</div></div></details>`;
}

const listItems = cards => byUrgency(cards)
  .map(c => '<div data-home-item="' + esc(c.id) + '">' + needsCard(c) + '</div>').join('');

const linkRow = (href, title, meta, label) => `<a class="need need--link" href="${esc(href)}"><span class="need__sum">
  <span class="need__main"><span class="need__title">${esc(title)}</span>${meta ? `<span class="need__meta">${esc(meta)}</span>` : ''}</span>
  <span class="btn btn--primary btn--sm need__go">${esc(label)}</span></span></a>`;

/* The one button under the list. Its number is what the title counts and the list does not show yet. */
const showMore = (n, next) => (n > 0 ? `<div class="home-review-link"><button type="button" data-home-more="${next || ''}"
  class="btn btn--sm" aria-controls="home-items">Show ${n} more</button></div>` : '');

/* What the server counts but does not send (a long plan, a very long list of records) is one row with its own number,
   so nothing that is counted is out of reach. */
const BEYOND = {
  course: n => ['#/plan/your-turn', `${plural(n, 'more step')} in your plan`, 'Your plan', 'Open'],
  records: n => ['#/customers', `${plural(n, 'more record')} to check`, 'Your records', 'Open'],
  deliverables: n => ['#/content', `${plural(n, 'more thing')} made for you`, 'Made for you', 'Open'],
  other: n => ['#/ask', `${plural(n, 'more thing')} waiting for you`, 'Your agent can list them', 'Ask']
};
function beyondRows(page) {
  if (!page?.ok || !(page.omitted > 0)) return [];
  const said = Object.entries(page.beyond || {});
  const other = page.omitted - said.reduce((sum, [, n]) => sum + n, 0);
  return (other < 0 ? [['other', page.omitted]] : [...said, ...(other ? [['other', other]] : [])])
    .map(([name, n]) => ({ n, html: linkRow(...BEYOND[name](n)) }));
}

/** "Show 9 more": what was read already opens at once, the rest is read and added, in one tap. */
export async function showMoreNeeds(button, api) {
  const box = button.closest('[data-home-feed]');
  if (!box || button.disabled) return;
  const list = box.querySelector('[data-home-list]');
  const rest = list.querySelector('[data-home-rest]');
  const noteBox = box.querySelector('[data-home-notice]');
  const controls = box.querySelector('[data-home-controls]');
  const first = rest?.hidden ? rest.querySelector('summary, a.need') : null;
  if (rest) rest.hidden = false;
  let offset = Number(button.dataset.homeMore) || 0, left = 0;
  const total = Number(box.dataset.available);
  button.disabled = true;
  if (offset) button.textContent = 'Loading…';
  while (offset) {
    const page = await api.getNeedsFeed(200, undefined, offset).catch(() => ({ ok: false }));
    if (!button.isConnected || !box.contains(button)) return;
    const old = new Set(Array.from(list.querySelectorAll('[data-home-item]'), el => el.dataset.homeItem));
    const changed = page.ok && (old.size !== offset || !page.cards.length
      || page.cards.some(c => old.has(c.id))
      || String(page.available) !== box.dataset.available || String(page.total) !== box.dataset.total);
    if (!page.ok || changed) {
      left = total - offset;
      noteBox.innerHTML = changed ? note('This list changed. Refresh Home to see the latest items.', 'warn')
        : signedOut(page) ? cannot(`the other ${left}`, page)
        : note(`Could not load the other ${left} just now. What you see is still right.`, 'warn');
      button.disabled = false;
      button.dataset.homeMore = offset;
      button.textContent = changed ? 'Refresh' : 'Try again';
      if (changed) button.dataset.homeRefresh = '1';
      break;
    }
    // Add only the new cards, before the rows that stand for what cannot be listed. Comments being typed stay.
    const last = rest.querySelector('[data-home-beyond]');
    if (last) last.insertAdjacentHTML('beforebegin', listItems(page.cards));
    else rest.insertAdjacentHTML('beforeend', listItems(page.cards));
    offset = page.next || 0;
    noteBox.innerHTML = page.incomplete ? unchecked('everything waiting on you', page) : '';
  }
  if (!left) controls.innerHTML = '';
  if (first) {
    first.focus({ preventScroll: true });
    first.scrollIntoView({ block: 'nearest' });
  }
}

const card = (cls, title, ic, body, { after = '', action = null, flush = false, attrs = '' } = {}) =>
  `<section class="card block ${cls}"${attrs}><div class="block__head"><span class="block__icon">${icon(ic)}</span>
    <h2 class="block__title">${esc(title)}</h2>${after}
    ${action ? `<a class="block__action home-tap" href="${esc(action.href)}">${esc(action.label)}${icon('chevron_right')}</a>` : ''}</div>
    <div class="block__body${flush ? ' block__body--flush' : ''}">${body}</div></section>`;

function needsBlock(needsRes, S, hub, warn) {
  const c = S.course?.next;
  const waiting = count(S.course, 'awaiting_client');
  const social = count(S.social, 'awaiting_approval');
  const counted = needsRes?.ok && Number.isSafeInteger(needsRes.total) && !needsRes.incomplete
    && !(needsRes.total === 0 && waiting > 0);
  const cards = needsRes?.ok ? needsRes.cards : [];
  const failed = !needsRes?.ok && needsRes?.kind !== 'not_connected';
  // the social count is its own question: a summary that did not answer is not "no posts"
  const socialKnown = social !== null || S.social?.state === 'empty';
  const broken = Boolean(needsRes?.ok) && (needsRes.incomplete || (cards.length === 0 && waiting > 0));
  const incomplete = !needsRes?.ok || needsRes.partial || (cards.length === 0 && waiting > 0);
  const socialRow = social > 0 ? linkRow('#/social/approvals',      // one line, so it counts as one in the title
    `${plural(social, 'social post')} waiting for your OK`, 'Nothing goes out until you say yes', 'Review') : '';
  /* plan steps stand in only where there is no feed at all; a feed that could not be read says so instead */
  const turn = !cards.length && incomplete && !failed && !counted ? (c?.client_actions?.slice(0, 2) || []) : [];
  /* One list, what waits longest to lose first: made for you and social posts, then records, then plan steps.
     Three rows stand on the first screen, so leads and money are on it too; the others are one tap away. */
  const entries = byUrgency(cards).map(x => ({ n: 1, u: URGENCY[x.source?.type] ?? 2, html: listItems([x]) }));
  turn.forEach(a => entries.push({ n: 1, u: URGENCY.course, html: linkRow('#/plan/your-turn', a.title,
    ['Your plan', a.module].filter(x => x && x !== '—').join(' · '), 'Open') }));
  if (socialRow) {
    const at = entries.findIndex(e => e.u > URGENCY.social);
    entries.splice(at < 0 ? entries.length : at, 0, { n: 1, u: URGENCY.social, html: socialRow });
  }
  /* The title's number = the lines on screen + the number on "Show N more": what was read and is folded, what the next
     read brings, and the rows that stand for what cannot be listed (always last, each with its own number). */
  const next = needsRes?.ok && needsRes.next ? needsRes.next : 0;
  const beyond = beyondRows(needsRes);
  if (!next) entries.push(...beyond);
  const html = part => part.map(e => e.html).join('');
  const rest = entries.slice(3);
  const behind = rest.reduce((sum, e) => sum + e.n, 0) + (next ? needsRes.available - next + needsRes.omitted : 0);
  const list = html(entries.slice(0, 3)) + (behind ? `<div data-home-rest hidden>${html(rest)}${
    next && beyond.length ? `<div data-home-beyond>${html(beyond)}</div>` : ''}</div>` : '');
  const total = counted && socialKnown ? needsRes.total + (social > 0 ? 1 : 0) : null;
  const SAID = { records: 'your records', course: 'your plan', deliverables: 'work made for you' };
  const missed = [];
  if (broken) {
    missed.push(...(needsRes.missed || []).map(n => SAID[n]).filter(Boolean));
    if (!missed.length) missed.push(cards.length === 0 && waiting > 0 ? 'your plan' : 'everything waiting on you');
  }
  if (!socialKnown) missed.push('your social posts');
  let tail = '';
  if (failed) tail = cannot(list ? 'everything waiting on you' : 'what is waiting on you', needsRes);
  else if (missed.length) tail = unchecked(andList(missed), [needsRes, hub]);
  else if (!list) {
    tail = !needsRes?.ok || needsRes.partial
      ? unchecked('everything waiting on you', needsRes)
      : '<p class="home-line">You’re all caught up. Nothing needs you right now.</p>';
  }
  return card('home-needs', 'Needs you', 'pan_tool_alt',
    `<div data-home-feed data-available="${esc(String(needsRes?.available))}" data-total="${esc(String(needsRes?.total))}">
      ${warn ? '<div data-home-publish role="status"></div>' : ''}
      <div id="home-items" data-home-list>${list}</div>
      <div data-home-controls>${showMore(behind, next)}</div>
      <div data-home-notice role="status"></div>
    </div>${tail}`,
    { flush: true, attrs: ' data-record="needs:list"', after: total > 0 ? ` <span class="home-count">(${total})</span>` : '',
      action: waiting > 0 ? { href: '#/plan/your-turn', label: 'Your plan steps' } : null });
}

/* ---------- new leads ---------- */
/* A first name for the button, or null. A wrong name is worse than none: "Call the newest lead" says nothing false. */
const NOT_A_NAME = new Set(('mr mrs ms miss mx dr doctor prof rev pastor fr sir madam mister the and or of attn unknown '
  + 'anonymous caller wireless customer client lead test none na no new').split(' '));
const COMPANY = new Set(('llc inc ltd co corp company llp pllc group holdings services service solutions enterprises '
  + 'industries construction contracting contractors builders building roofing plumbing heating cooling hvac electric '
  + 'electrical painting landscaping insulation properties property realty management homes family church school city '
  + 'county association hoa apartments restaurant cafe shop store studio office center centre').split(' '));
export function firstName(name) {
  const words = String(name || '').trim().split(/\s+/);
  const bare = w => w.toLowerCase().replace(/[^\p{L}]/gu, '');
  const first = words[0];
  if (!/^\p{L}[\p{L}'’-]{0,29}$/u.test(first) || bare(first).length < 2 || NOT_A_NAME.has(bare(first))) return null;
  // "Mr. And Mrs. ..." is caught above; a company is caught wherever its word stands
  if (words.some(w => /^&(amp;)?$/i.test(w) || COMPANY.has(bare(w)))) return null;
  return first.charAt(0).toUpperCase() + first.slice(1);
}

/* A typed phone field as plain text: nothing hidden, one line. */
const asTyped = value => String(value ?? '').replace(/\s+/g, ' ').replace(/[\p{Cc}\p{Cf}]/gu, '').trim().slice(0, 80);

function leadsBlock(hub, sec, newest) {
  const counted = count(sec, 'new');
  const n = leadsWaiting(counted, newest);
  const unanswered = newest?.ok ? (newest.data.recent || []).filter(l => !l.outcome) : [];
  const see = label => `<a class="btn btn--ghost" href="#/customers/leads">${icon('contact_phone')}${esc(label)}</a>`;
  let body, action = null;
  // an old zero is not "none waiting": say when it was counted
  const oldZero = none => `<p class="home-line">${none} as of ${esc(sayAsOf(sec.as_of) || 'the last count')}. We could not check since.</p>`;
  if (!hub.ok || sec?.state === 'unreachable' || (sec?.state === 'live' && n === null)) {
    body = `${cannot('your new leads', counted > 0 ? newest : hub)}<div class="home-act">${see('See leads')}</div>`;
  } else if (n > 0) {
    const top = unanswered[0];
    const first = top ? firstName(top.name) : null;
    const dial = top ? phoneNumber(top.phone) : null;
    const who = top ? [first, top.at ? sayDay(top.at) : sayWhen(top.when)].filter(Boolean).join(' · ') : '';
    const call = first ? `Call ${first}` : 'Call the newest lead';
    // the number is always on screen; one that cannot be dialled safely stands as typed, for the owner to judge
    const number = dial ? dial.shown : asTyped(top?.phone);
    const button = `<div class="home-call">${dial
      ? `<a class="btn btn--primary" href="${esc(dial.tel)}" aria-label="${esc(`${call}, ${dial.spoken}`)}">${icon('call')}${esc(call)}</a>`
      : `<a class="btn btn--primary" href="#/customers/leads">${icon('contact_phone')}See leads</a>`}${number
      ? `<span class="home-call__number">${esc(number)}</span>` : ''}</div>`;
    if (dial) action = { href: '#/customers/leads', label: 'See leads' };
    body = `<div class="home-figure"><div class="home-figure__main">
        <div><span class="home-figure__n">${n.toLocaleString('en-US')}</span> <span class="home-figure__t">new ${n === 1 ? 'lead' : 'leads'} waiting</span></div>
        ${who ? `<div class="need__meta">Newest: ${esc(who)}</div>` : ''}${staleLine(sec)}</div>
      ${button}</div>`;
  } else if (n === 0) {
    body = `${sec.stale ? oldZero('No new leads') : '<p class="home-line">No new leads waiting.</p>'}<div class="home-act">${see('See leads')}</div>`;
  } else if (sec?.state === 'empty') {
    body = `${sec.stale ? oldZero('No leads') : '<p class="home-line">No leads yet. New requests show up here.</p>'}<div class="home-act">${see('See leads')}</div>`;
  } else {
    body = `<p class="home-line">Your leads are not being counted here yet.</p><div class="home-act">${see('See leads')}</div>`;
  }
  return card('home-leads', 'New leads', 'contact_phone', body, { action });
}

/* ---------- money ---------- */
function moneyBlock(hub, sec) {
  const c = sec?.counts || {};
  const known = v => (Number.isFinite(v) ? v : null);
  let body, label = 'See invoices';
  if (!hub.ok || sec?.state === 'unreachable') body = cannot('your money', hub);
  else if (sec?.state === 'empty' || (sec?.state === 'live' && c.invoices === 0)) {
    body = '<p class="home-line">No invoices recorded yet.</p>';
    label = 'Add an invoice';
  } else if (sec?.state !== 'live') {
    body = '<p class="home-line">Your money is not being counted here yet.</p>';
  } else if (c.invoices_review > 0) {
    body = `<p class="home-line">Check the balance on ${plural(c.invoices_review, 'invoice')} before trusting a total.</p>`;
    label = 'Check invoices';
  } else {
    const owed = known(c.invoices_unpaid_value), late = known(c.invoices_overdue_value);
    body = owed === 0 && late === 0 ? '<p class="home-line">No unpaid invoices on file.</p>' : `<div class="home-sums">
        <div><div class="home-figure__n">${esc(usd(owed))}</div><div class="home-figure__t">owed to you</div></div>
        <div${late > 0 ? ' class="is-late"' : ''}><div class="home-figure__n">${esc(usd(late))}</div><div class="home-figure__t">overdue</div></div>
      </div>`;
  }
  return card('home-money', 'Money', 'payments', body, { action: { href: '#/payments/invoices', label } });
}

/* ---------- finished work ---------- */
/* Finished work only, by its name. The course's own log lines ("ready for you", "unlocked: …") and step codes
   are notes between machines, not something an owner reads. */
const NOTE_LINE = /^(ready for you|unlocked:|added by|course seeded|retro-locked|false-done|monthly needle|improvement sprint)/i;
const STEP_CODE = /^[a-z]+\d*\.[\w.-]+$/i;
export const finishedWork = recent => (Array.isArray(recent) ? recent : []).filter(r => r && r.kind === 'done' && r.type === 'finished'
  && typeof r.title === 'string' && r.title.trim() && r.title !== '—'
  && !NOTE_LINE.test(r.title.trim()) && !STEP_CODE.test(r.title.trim()));

const didRow = r => ({ icon: 'check_circle', title: r.title, meta: r.at ? sayDay(r.at) : sayWhen(r.when), wrap: true });

function didBlock(hubOk, S) {
  if (!hubOk) return '';
  const sec = S.course;
  const all = { href: '#/plan/wins', label: 'Everything' };
  if (sec?.state === 'unreachable' || (sec?.state === 'live' && !sec.next))
    return card('home-did', 'Finished work', 'task_alt', cannot('recent work'), { action: all });
  const done = finishedWork(sec?.next?.recent);
  if (!done.length) return '';
  const more = done.slice(3, 20);
  return card('home-did', 'Finished work', 'task_alt', rows(done.slice(0, 3).map(didRow))
    + (more.length ? `<details class="home-fold"><summary>Show ${more.length} more</summary>${rows(more.map(didRow))}</details>` : ''),
    { action: all, flush: true });
}

/* ---------- across the business: a row appears with its first real fact ---------- */
const pair = (parts) => parts.filter(Boolean).join(', ');
const some = (n, one, many) => (n > 0 ? plural(n, one, many) : '');
/** "5 people, 4 active": the same words on Home and on the Team page. */
export const teamWords = c => (c?.people > 0
  ? pair([plural(c.people, 'person', 'people'), Number.isSafeInteger(c.active) && c.active !== c.people && `${c.active} active`]) : '');
const AREAS = [
  ['jobs', 'Jobs', '#/customers/jobs', 'construction',
    c => ((c.jobs ?? c.open) > 0 ? pair([plural(c.open ?? 0, 'open job'), c.done > 0 && `${c.done} done`]) : '')],
  ['customers', 'Customers', '#/customers/contacts', 'groups',
    c => some(c.customers, 'customer')],
  ['crm', 'Sales list', '#/customers/pipeline', 'handshake',
    c => (c.contacts > 0 || c.open_deals > 0
      ? `${plural(c.contacts ?? 0, 'contact')}, ${plural(c.open_deals ?? 0, 'possible job')}` : '')],
  ['social', 'Social posts', '#/social', 'share',
    c => some(c.posts, 'post')],          // how many wait is the flag's own words (WHY)
  ['support', 'Support', '#/support', 'support_agent', c => {
    const { total, open, urgent, closed } = c;
    if (!(total > 0) || ![open, urgent, closed].every(n => Number.isSafeInteger(n) && n >= 0)
        || total !== open + closed || urgent > open) return '';
    return `${open} open${urgent ? ' (' + urgent + ' urgent)' : ''}, ${closed} closed`;
  }],
  ['site', 'Website', '#/website', 'language',
    c => (c.published_domains > 0 ? `${plural(c.published_domains, 'website')} online` : '')],
  ['ads', 'Advertising', '#/ads', 'campaign',
    c => some(c.campaigns_enabled, 'ad campaign running', 'ad campaigns running')],
  ['seo', 'Google search reports', '#/found/reports', 'trending_up', c => some(c.reports, 'report')],
  ['team', 'Team', '#/team', 'diversity_3', c => teamWords(c)],
  ['inventory', 'Inventory', '#/inventory', 'inventory_2', c => some(c.products, 'product')]
];
const SAY_LAST = new Set(['seo', 'site']);
/* Why a row is flagged, in a few words, from the figure that raised the flag (services/biz/hub.py and home.py). */
const WHY = {
  jobs: c => pair([c.late > 0 && `${c.late} late`, c.needs_check > 0 && `${c.needs_check} to check`]),
  customers: c => (c.needs_check > 0 ? `${c.needs_check} to check` : ''),
  social: c => (c.awaiting_approval > 0 ? `${c.awaiting_approval} need${c.awaiting_approval === 1 ? 's' : ''} your OK` : ''),
  support: c => (c.open > 0 ? `${c.open} still open` : ''),
  seo: (c, sec) => (c.reports > 0 ? (sec.last_activity ? 'No new report' : 'Report date unknown') : ''),
  ads: c => (c.last_run_status === 'failed' ? 'Update failed' : 'Needs an update')
};

/** The same few words for the tile of that part on its own page. */
export const flagWords = (name, sec) => (sec?.state === 'live' && WHY[name]?.(sec.counts || {}, sec)) || '';

export function areaRows(S) {
  return AREAS.map(([name, title, href, icn, say]) => {
    const sec = S[name];
    if (!sec || ['not_built', 'empty', 'sandbox'].includes(sec.state)) return '';
    const lost = sec.state !== 'live';
    let detail = lost ? '' : say(sec.counts || {});
    if (name === 'ads' && !lost && !detail && sec.verdict !== 'unknown') detail = sec.reason || '';
    if (!lost && !detail) return '';
    if (detail && SAY_LAST.has(name) && sec.last_activity) detail += ` · latest ${sayDay(sec.last_activity)}`;
    const raised = !lost && !sec.stale && (sec.verdict === 'warn' || sec.verdict === 'bad');
    const why = raised ? WHY[name]?.(sec.counts || {}, sec) || '' : '';
    if (raised && !why && sec.reason && sec.reason !== detail) detail += ` · ${sec.reason}`;   // no figure: its words
    const flag = lost ? 'Can’t tell' : sec.stale ? 'Out of date' : raised ? why || 'Needs a look' : '';
    return `<a class="row row--wrap home-company-row" href="${esc(href)}">
      <div class="row__icon">${icon(icn)}</div>
      <div class="row__main"><div class="row__title">${esc(title)}</div>
        <div class="row__meta">${esc(detail || 'Can’t show this right now')}</div></div>
      <div class="row__side">${flag ? `<span class="pill pill--${lost ? 'unknown' : sec.verdict === 'bad' ? 'bad' : 'warn'}">${esc(flag)}</span>` : ''}${icon('chevron_right')}</div>
    </a>`;
  }).join('');
}

/** The oldest time among the figures on screen: one line for the whole page. */
function updatedAt(data) {
  const snaps = ['leads', 'ads', 'site', 'seo', 'course'].map(n => data.sections[n])
    .filter(s => s?.source === 'snapshot' && s.as_of).map(s => s.as_of)
    .sort((a, b) => Date.parse(a) - Date.parse(b));
  return snaps[0] || data.generated_at || null;
}

/** "Nothing can be published yet" is said before an Approve is tapped. It needs a slow read of its own, so Home is drawn
    first and this is put in when the answer comes (app.js, after the drawing). */
export async function fillPublishWarning(root, api) {
  const at = root?.querySelector?.('[data-home-publish]');
  if (!at) return;
  const words = publishWarning(await api.get('soc.integrations'));
  if (at.isConnected) at.innerHTML = words;
}

export async function liveHome({ api }) {
  const hubRead = api.get('hub.summary');
  const newestRead = hubRead.then(h => (h.ok && count(h.data.sections.leads, 'new') > 0
    ? api.get('leads.stats', NEW_LEADS) : null)).catch(() => ({ ok: false }));   // all of them, for their answers
  const [hub, profile, schedRes, needsRes, newest] = await Promise.all([
    hubRead,
    api.get('business.profile'),
    api.get('schedule.items').catch(() => ({ ok: false })),
    api.getNeedsFeed ? api.getNeedsFeed(5).catch(() => ({ ok: false })) : Promise.resolve({ ok: false, kind: 'not_connected' }),
    newestRead
  ]);
  // signed out, or every read failed: said once for the whole page, not once per card
  if (signedOut(hub) || [hub, profile, schedRes, needsRes].every(r => failed(r))) return `<div class="home">${pageHead({ title: 'Home' })}<div class="card">${couldNotLoad('your dashboard', { from: hub })}</div></div>`;
  // a post waiting for a yes: say BEFORE the tap when nothing can be published yet
  const posts = needsRes?.ok && (needsRes.next || needsRes.cards.some(x => x.source?.type === 'social' && x.verbs?.includes('approve')))
    || count(hub.ok ? hub.data.sections.social : null, 'awaiting_approval') > 0;
  const clock = new Date(), now = new Date(`${todayKey(clock)}T12:00:00`);   // today where the business is
  const todayStr = `${DOW_NAMES[now.getDay()]}, ${MONTH_NAMES[now.getMonth()]} ${now.getDate()}`;
  const name = profile.ok ? profile.data.name : null;
  const S = hub.ok ? hub.data.sections : {};
  const c = S.course?.next;
  // a summary that was read and has no plan in it is "not set up", not a failure
  const course = c ? { ok:true, data:c }
    : !hub.ok ? hub : S.course?.state === 'unreachable' ? { ok:false } : { ok:false, kind:'not_connected' };
  // the course answered that there is none yet: an answer, not a failure
  const noCourse = hub.ok && !c && S.course?.state === 'empty';
  const fresh = hub.ok ? sayAgo(updatedAt(hub.data), clock) : '';

  const monthPrefix = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-`;
  const schedItems = (schedRes && schedRes.ok && Array.isArray(schedRes.data?.items))
    ? schedRes.data.items
    : [];
  const monthCalItems = schedItems
    .filter(it => typeof it.date === 'string' && it.date.startsWith(monthPrefix))
    .map(it => ({
      id: it.id,
      day: Number(it.date.slice(8, 10)),
      label: it.time ? `${clockTime(it.time)} ${it.title}` : it.title,
      kind: it.kind || 'sched',
      icon: it.source === 'job' ? 'construction' : 'event'
    }));
  const schedFailed = !schedRes?.ok && schedRes?.kind !== 'not_connected';
  const schedBody = schedRes?.ok && Array.isArray(schedRes.data?.items)
    ? `${monthCalItems.length
        ? note(`${monthCalItems.length} scheduled item${monthCalItems.length === 1 ? '' : 's'} in ${MONTH_NAMES[now.getMonth()]}.`, 'info')
        : note(`Nothing scheduled in ${MONTH_NAMES[now.getMonth()]} yet. Scheduled jobs and events appear here automatically.`, 'info')}
      ${calGrid({ year: now.getFullYear(), month: now.getMonth(), today: now.getDate(), items: monthCalItems, clickable: false })}`
    : schedFailed ? cannot('your calendar', schedRes)
    : liveBody(schedRes?.ok ? null : schedRes, () => '', { what: 'your schedule', icon: 'calendar_month' });

  const areas = hub.ok ? areaRows(S) : '';
  const lost = !profile.ok && profile.kind !== 'not_connected'
    ? `<div class="card block">${cannot('your business name', profile)}</div>` : '';

  return `<div class="home">
  ${pageHead({ eyebrow: todayStr, title: name ? `${greeting(clock)}, ${name}` : greeting(clock),
    sub: fresh ? `Updated ${fresh}` : '' })}
  ${lost}
  <div class="home-first">
    ${needsBlock(needsRes, S, hub, posts)}
    ${leadsBlock(hub, S.leads, newest)}
    ${moneyBlock(hub, S.money)}
  </div>
  <div class="home-ask">${btn({ label: 'Ask your agent', kind: 'primary', icon: 'auto_awesome', href: '#/ask' })}
    ${btn({ label: 'Request work', icon: 'add', href: '#/ask/requests' })}</div>
  <div class="home-second">
    ${didBlock(hub.ok, S)}
    ${areas ? card('home-across', 'Across your business', 'dashboard', areas, { flush: true })
      : hub.ok ? '' : card('home-across', 'Across your business', 'dashboard', cannot('your business summary', hub))}
  </div>
  <details class="home-more"><summary>${icon('expand_more')}<span>Show more: your plan and calendar</span></summary>
    ${block({
      title: 'Your plan', icon: 'route',
      action: { label: 'Open', href: '#/plan' },
      body: noCourse ? '<p class="home-line">Your plan is not set up yet.</p>' : liveBody(course, d => `${d.progress_pct == null
              ? empty({ icon: 'route', title: 'Progress not available yet' })
              : progress(d.progress_pct, `Step ${d.module_no ?? '–'} of 12`, `${d.progress_pct}% complete`)}
          <p style="margin:14px 0 0;font-size:14px;color:var(--on-surface-variant)">
            <strong style="color:var(--primary)">${esc(d.module_title || '')}</strong></p>`,
          { what: 'your plan' })
    })}
    <div data-home-schedule="live">
      ${block({
        title: 'Your schedule', icon: 'calendar_month',
        action: { label: 'Open calendar', href: '#/schedule' },
        body: schedBody
      })}
    </div>
  </details>
  </div>`;
}

/* LIVE HOME — a real business on its own address (https://<tenant>.jam-bot.com/hub/).
   Every number comes from GET /api/biz/v1/hub/home (server-side counts over this business's
   own records) or the plan feed. A section with nothing recorded says "Nothing here yet"; a
   section that can't be read says so with the reason. No demo names, no demo deltas, no fixture
   numbers. The fixture Home (home.js) is untouched and still drives jamdash.jam-bot.com. */

import { pageHead, tiles, block, rows, approval, pill, note,
         progress, icon, esc, calendar as calGrid, liveBody, verdictState, empty, btn } from '../ui.js';

const DOW_NAMES = ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
const MONTH_NAMES = ['January','February','March','April','May','June','July',
  'August','September','October','November','December'];

/** a dollar figure; null / non-finite (unknown) -> '—', never "$NaN" or a confident "$0". */
export const money = n => (n === null || n === undefined || n === '' || !Number.isFinite(Number(n))
  ? '—' : `$${Number(n).toLocaleString('en-CA', { maximumFractionDigits: 0 })}`);
const greeting = d => (d.getHours() < 12 ? 'Good morning' : d.getHours() < 18 ? 'Good afternoon' : 'Good evening');

/** one hub section -> a tile. empty -> calm "Nothing here yet"; unknown -> grey with the reason. */
export function sectionTile(api, sec, { label, icon: ic, value, display, link, note }) {
  if (!sec) return api.unknownMetric(label, { note: 'Not part of this summary yet' }, { icon: ic, link });
  if (sec.state === 'empty') {
    return { state: 'empty', display: 'Nothing here yet', label, icon: ic, note: sec.reason, link };
  }
  if (sec.verdict === 'unknown' || value === null || value === undefined) {
    return api.unknownMetric(label, { note: sec.reason || 'Not measured yet' }, { icon: ic, link });
  }
  return api.metric({ value, display: display ?? String(value), state: verdictState(sec.verdict),
    label, icon: ic, note: note ?? sec.reason, link });
}

export function sectionPill(sec) {
  if (!sec) return pill('Can’t tell', 'unknown');
  if (sec.stale) return pill('Out of date', 'warn');
  if (sec.state === 'not_built') return pill('Waiting', 'unknown');
  if (sec.state === 'empty') return pill('Nothing yet', 'neutral');
  if (sec.verdict === 'unknown') return pill(sec.state === 'not_built' ? 'Not measured' : 'Can’t tell', 'unknown');
  return pill(sec.verdict === 'ok' ? 'All good' : sec.verdict === 'warn' ? 'Needs a look' : 'Needs you', sec.verdict);
}

const SRC_LABEL = { records: 'Your records', course: 'Your plan', canvas: 'Your pages', social: 'Social posts',
  promises: 'Follow-ups', deliverable: 'From your assistant', deliverables: 'From your assistant' };

/** One real "needs you" feed card -> the approval card, with buttons that do what they say.
    Approve / Ask for changes call the feed's own action route (app.js wires [data-feed-act]); See it opens the card's page. */
export function needsCard(c) {
  const verbs = Array.isArray(c.verbs) ? c.verbs : [];
  const id = String(c.id || '');
  const ver = Number.isSafeInteger(c.state_version) && c.state_version >= 0 ? c.state_version : '';
  const type = typeof c.source?.type === 'string' ? c.source.type : '';
  const ref = typeof c.source?.ref === 'string' ? c.source.ref : '';
  const url = c.source && typeof c.source.url === 'string' && /^(#\/|\/pages\/)[A-Za-z0-9_\-\/.#?=&%]*$/.test(c.source.url) ? c.source.url : '#/content';
  const body = String(c.body || '').replace(/\s+/g, ' ').trim();
  const act = (verb, label, ic, kind) => `<button type="button" class="btn btn--${kind || 'ghost'} btn--sm" data-feed-act="${verb}" data-feed-id="${esc(id)}" data-feed-ver="${ver}" data-feed-type="${esc(type)}" data-feed-ref="${esc(ref)}">${icon(ic)}${esc(label)}</button>`;
  const actions = [
    verbs.includes('approve') ? act('approve', 'Approve', 'check', 'primary') : '',
    verbs.includes('comment') ? act('changes', 'Ask for changes', 'edit_note') : '',
    btn({ label: 'See it', icon: 'visibility', small: true, href: url })
  ].join('') + (verbs.includes('comment')
    ? `<form class="feed-ask" data-feed-form="${esc(id)}" data-feed-ver="${ver}" hidden style="flex-basis:100%">
         <label class="muted" for="fa-${esc(id)}" style="font-size:13px">What should change?</label>
         <textarea id="fa-${esc(id)}" name="text" rows="2" maxlength="2000" required style="width:100%;font:inherit"></textarea>
         <button type="submit" class="btn btn--primary btn--sm">Send</button></form>` : '')
    + `<span class="muted" data-feed-note="${esc(id)}" role="status" style="font-size:12.5px"></span>`;
  return approval({ title: c.title || 'Untitled', excerpt: body.length > 180 ? `${body.slice(0, 179).trim()}…` : body,
    channel: SRC_LABEL[c.source && c.source.type] || '', status: 'Needs you', icon: 'flag',
    when: typeof c.at === 'string' ? c.at.slice(0, 10) : '', actions });
}

const separator = '<div style="height:1px;background:var(--outline-variant)"></div>';

function listItems(cards) {
  return cards.map(c => '<div data-home-item="' + esc(c.id) + '">' + needsCard(c) + '</div>').join(separator);
}

function feedNotice(page) {
  if (!page?.ok || page.incomplete || (page.partial && !page.hidden))
    return note('Partial list. Some updates are unavailable.', 'warn');
  if (!page.hidden) return '';
  const other = page.hidden === 1 ? ' item is' : ' items are';
  return note('Partial list. ' + page.hidden + ' more' + other + ' waiting outside this preview.', 'info');
}

function nextButton(page) {
  if (!page?.ok || !Number.isSafeInteger(page.next) || page.next <= 0) return '';
  return '<div class="home-review-link"><button type="button" data-home-more="' + page.next
    + '" class="btn btn--sm" aria-controls="home-items">Show more</button></div>';
}

export async function showMoreNeeds(button, api) {
  const box = button.closest('[data-home-feed]');
  if (!box || button.disabled) return;
  const list = box.querySelector('[data-home-list]');
  const noteBox = box.querySelector('[data-home-notice]');
  const controls = box.querySelector('[data-home-controls]');
  const offset = Number(button.dataset.homeMore);
  const old = new Set(Array.from(list.querySelectorAll('[data-home-item]'), el => el.dataset.homeItem));
  button.disabled = true;
  button.textContent = 'Loading…';
  const page = await api.getNeedsFeed(5, undefined, offset).catch(() => ({ ok: false }));
  if (!button.isConnected || !box.contains(button)) return;
  const changed = page.ok && (old.size !== offset || !page.cards.length
    || page.cards.some(c => old.has(c.id))
    || String(page.available) !== box.dataset.available || String(page.total) !== box.dataset.total);
  if (!page.ok || changed) {
    noteBox.innerHTML = note(changed ? 'This list changed. Refresh Home to see the latest items.'
      : 'Could not load the next items. Your current list is still here.', 'warn');
    button.disabled = false;
    button.textContent = 'Try again';
    if (changed) button.dataset.homeRefresh = '1';
    return;
  }
  // Append only the new cards. Preserve any comments the owner is still editing.
  list.insertAdjacentHTML('beforeend', separator + listItems(page.cards));
  const first = list.querySelectorAll('[data-home-item]')[offset];
  noteBox.innerHTML = feedNotice(page);
  controls.innerHTML = nextButton(page);
  if (first) {
    first.tabIndex = -1;
    first.focus({ preventScroll: true });
    first.scrollIntoView({ block: 'nearest' });
  }
}

function timing(sec) {
  if (!sec?.as_of || !Number.isFinite(Date.parse(sec.as_of))) return '';
  const when = new Date(sec.as_of).toLocaleString(undefined, {
    month:'short', day:'numeric', year:'numeric', hour:'numeric', minute:'2-digit', timeZoneName:'short'
  });
  if (sec.source === 'snapshot') return `${sec.stale ? 'Out of date · ' : ''}Last sync ${when}`;
  return sec.source === 'business' ? `Last change ${when}` : '';
}

const count = (sec, field) => {
  const n = sec?.counts?.[field];
  return sec?.state === 'live' && sec.verdict !== 'unknown' && Number.isSafeInteger(n) && n >= 0 ? n : null;
};

function homeTile(api, sec, props) {
  const tile = sectionTile(api, sec, props);
  if (sec?.stale && tile.state === 'ok') tile.state = 'warn';
  const message = sec?.state === 'not_built' ? 'Waiting for the first verified update'
    : props.note || tile.note;
  tile.note = [message, timing(sec)].filter(Boolean).join('\n');
  return tile;
}

function detail(name, sec) {
  if (sec?.state === 'not_built') return 'Waiting for the first verified update';
  if (name === 'support') {
    if (sec?.state === 'empty' || count(sec, 'total') === 0) return 'No support tickets yet';
    const { total, open, urgent, closed } = sec?.counts || {};
    if ([total, open, urgent, closed].every(n => Number.isSafeInteger(n) && n >= 0)
        && total === open + closed && urgent <= open) {
      return `${open} open${urgent ? ' (' + urgent + ' urgent)' : ''}, ${closed} closed`;
    }
  }
  if (name === 'social' && count(sec, 'posts') != null && count(sec, 'awaiting_approval') != null) {
    return `${sec.counts.posts} post${sec.counts.posts === 1 ? '' : 's'}, ${sec.counts.awaiting_approval} awaiting approval`;
  }
  if (name === 'crm' && count(sec, 'contacts') != null && count(sec, 'open_deals') != null) {
    const { contacts, open_deals: open } = sec.counts;
    return `${contacts} contact${contacts === 1 ? '' : 's'}, ${open} open opportunit${open === 1 ? 'y' : 'ies'}`;
  }
  return sec?.reason || 'Unable to read this right now';
}

export async function liveHome({ api }) {
  const [hub, profile, schedRes, needsRes] = await Promise.all([
    api.get('hub.summary'),
    api.get('business.profile'),
    api.get('schedule.items').catch(() => ({ ok: false, kind: 'not_connected' })),
    api.getNeedsFeed ? api.getNeedsFeed(5).catch(() => ({ ok: false })) : Promise.resolve({ ok: false })
  ]);
  const now = new Date();
  const todayStr = `${DOW_NAMES[now.getDay()]}, ${now.getDate()} ${MONTH_NAMES[now.getMonth()]}`;
  const name = profile.ok ? profile.data.name : null;
  const S = hub.ok ? hub.data.sections : {};
  const c = S.course?.next;
  const course = c ? { ok:true, data:c } : { ok:false };

  const monthPrefix = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-`;
  const schedItems = (schedRes && schedRes.ok && Array.isArray(schedRes.data?.items))
    ? schedRes.data.items
    : [];
  const monthCalItems = schedItems
    .filter(it => typeof it.date === 'string' && it.date.startsWith(monthPrefix))
    .map(it => ({
      day: Number(it.date.slice(8, 10)),
      label: it.time ? `${it.time} ${it.title}` : it.title,
      kind: it.kind || 'sched',
      icon: it.source === 'job' ? 'construction' : 'event'
    }));
  const schedBody = schedRes?.ok && Array.isArray(schedRes.data?.items)
    ? `${monthCalItems.length
        ? note(`${monthCalItems.length} scheduled item${monthCalItems.length === 1 ? '' : 's'} in ${MONTH_NAMES[now.getMonth()]}.`, 'info')
        : note(`Nothing scheduled in ${MONTH_NAMES[now.getMonth()]} yet. Scheduled jobs and events appear here automatically.`, 'info')}
      ${calGrid({ year: now.getFullYear(), month: now.getMonth(), today: now.getDate(), items: monthCalItems, clickable: false })}`
    : liveBody(schedRes?.ok ? null : schedRes, () => '', { what: 'your schedule', icon: 'calendar_month' });

  const m = S.money, mc = m?.counts || {};
  const review = count(m, 'invoices_review');
  const due = review > 0 || !Number.isFinite(mc.invoices_unpaid_value) ? null : mc.invoices_unpaid_value;
  const waiting = count(S.course, 'awaiting_client');
  const contacts = count(S.crm, 'contacts');
  const opportunities = count(S.crm, 'open_deals');
  const counted = needsRes?.ok && Number.isSafeInteger(needsRes.total) && !needsRes.incomplete
    && !(needsRes.total === 0 && waiting > 0);
  const waitingTile = counted
    ? api.metric({ label: 'Waiting on you', icon: 'task_alt', value: needsRes.total,
        display: String(needsRes.total), state: needsRes.total ? 'warn' : 'ok',
        note: 'Plan steps and approvals in Your turn' })
    : waiting > 0 ? homeTile(api, S.course, { label: 'Plan steps waiting', icon: 'task_alt', value: waiting,
        link: { href: '#/plan/your-turn', label: 'Your plan' } })
      : api.unknownMetric('Waiting on you', { note: 'The full count is unavailable' }, { icon: 'task_alt' });
  const kpis = hub.ok ? [
    waitingTile,
    homeTile(api, m, { label: 'Awaiting payment', icon: 'payments',
      value: due, display: due == null ? '—' : '$' + due.toLocaleString('en-CA', {
        minimumFractionDigits: Number.isInteger(due) ? 0 : 2, maximumFractionDigits: 2 }),
      note: review > 0 ? `Check the balance on ${review} invoice${review === 1 ? '' : 's'}` : undefined,
      link: { href: '#/payments', label: 'Payments' } }),
    S.jobs?.state === 'empty' && opportunities != null
      ? homeTile(api, S.crm, { label: 'CRM opportunities', icon: 'handshake', value: opportunities,
          note: 'Open in your pipeline', link: { href: '#/customers/pipeline', label: 'Pipeline' } })
      : homeTile(api, S.jobs, { label: 'Open jobs', icon: 'construction',
          value: count(S.jobs, 'open'), link: { href: '#/customers/jobs', label: 'Jobs' } }),
    homeTile(api, S.leads, { label: 'New leads', icon: 'contact_phone',
      value: count(S.leads, 'new'), link: { href: '#/customers/leads', label: 'See leads' } }),
    S.customers?.state === 'empty' && contacts != null
      ? homeTile(api, S.crm, { label: 'CRM contacts', icon: 'groups', value: contacts,
          note: 'In your CRM', link: { href: '#/customers/contacts', label: 'Contacts' } })
      : homeTile(api, S.customers, { label: 'Customers', icon: 'groups',
          value: count(S.customers, 'customers'), link: { href: '#/customers/contacts', label: 'Contacts' } }),
    homeTile(api, S.seo, { label: 'SEO reports', icon: 'trending_up',
      value: count(S.seo, 'reports'), link: { href: '#/found', label: 'Get found' } })
  ] : [];

  const turn = c?.client_actions?.slice(0, 2) || [];
  const cards = needsRes?.ok ? needsRes.cards : [];
  const socialWaiting = count(S.social, 'awaiting_approval');
  const incomplete = !needsRes?.ok || needsRes.partial || (cards.length === 0 && waiting > 0);
  const notice = incomplete ? feedNotice({ ...needsRes, partial:true }) : '';
  const socialLink = socialWaiting > 0
    ? btn({ label: `Review ${socialWaiting} social post${socialWaiting === 1 ? '' : 's'}`,
        icon: 'share', href: '#/social/approvals', small: true }) : '';
  const divider = '<div style="height:1px;background:var(--outline-variant)"></div>';
  const actions = cards.length ? listItems(cards)
    : incomplete ? turn.map(a => approval({
        title: a.title, excerpt: a.why, channel: a.module,
        status: 'Needs you', icon: a.icon || 'flag', when: a.when,
        actions: btn({ label:'Open', kind:'primary', icon:'arrow_forward', small:true, href:'#/plan/your-turn' })
      })).join(divider)
    : socialLink ? '' : empty({ icon: 'celebration', title: 'Nothing needs you right now',
        note: 'Anything that needs your call will show up right here.' });
  const across = [
    ['money', 'Money', '#/payments', 'account_balance'],
    ['crm', 'CRM', '#/customers/pipeline', 'handshake'],
    ['team', 'Team', '#/team', 'diversity_3'],
    ['inventory', 'Inventory', '#/inventory', 'inventory_2'],
    ['site', 'Website', '#/website', 'language'],
    ['ads', 'Advertising', '#/ads', 'campaign'],
    ['social', 'Social posts', '#/social/approvals', 'share'],
    ['support', 'Support', '#/support', 'support_agent']
  ];

  return `
  ${pageHead({
    eyebrow: todayStr,
    title: name ? `${greeting(now)}, ${name}` : greeting(now),
    sub: hub.ok && hub.data.overall.verdict !== 'unknown' && hub.data.overall.reason
      ? hub.data.overall.reason : 'Here is where your business stands right now.',
    actions: [
      { label: 'Ask your agent', kind: 'primary', icon: 'auto_awesome', href: '#/ask' },
      { label: 'Request work', icon: 'add', href: '#/ask/requests' }
    ]
  })}

  ${hub.ok ? tiles(kpis, 'tiles--home tiles--company') : block({ body: liveBody(hub, () => '', { what: 'your business summary' }) })}

  <div class="grid grid--sidebar">
    <div>
      ${block({
        title: 'Your turn', icon: 'pan_tool_alt', flush: true,
        action: waiting > 0
          ? { label: `Plan (${waiting})`, href: '#/plan/your-turn' }
          : null,
        body: `<div data-home-feed data-available="${esc(String(needsRes?.available))}" data-total="${esc(String(needsRes?.total))}">
          <div data-home-notice role="status">${notice}</div>
          <div id="home-items" data-home-list>${actions}</div>
          <div data-home-controls>${nextButton(needsRes)}</div>
        </div>` + (socialLink ? `<div class="home-review-link">${socialLink}</div>` : '')
      })}

      ${block({
        title: 'What we did lately', icon: 'bolt', flush: true,
        action: { label: 'Everything', href: '#/plan/wins' },
        body: S.course?.state === 'not_built' ? note('Waiting for the first verified update.', 'info')
          : liveBody(course, d => rows((d.recent || []).map(r => ({
          icon: r.icon || 'check_circle', title: r.title, meta: r.when,
          side: pill(r.kind || 'done', r.kind === 'live' ? 'ok' : 'info')
        }))), { what: 'recent work' })
      })}
    </div>

    <div>
      ${block({
        title: 'Across your business', icon: 'dashboard', flush: true,
        body: across.map(([name, title, href, icn]) => {
          const sec = S[name];
          return `<a class="row row--wrap home-company-row" href="${esc(href)}">
            <div class="row__icon">${icon(icn)}</div>
            <div class="row__main">
              <div class="row__title">${esc(title)}</div>
              <div class="row__meta">${esc(detail(name, sec))}</div>
              ${timing(sec) ? `<div class="row__meta">${esc(timing(sec))}</div>` : ''}
            </div>
            <div class="row__side">${sectionPill(sec)}${icon('chevron_right')}</div>
          </a>`;
        }).join('')
      })}

      ${block({
        title: 'Your plan', icon: 'route',
        action: { label: 'Open', href: '#/plan' },
        body: S.course?.state === 'not_built' ? note('Waiting for the first verified update.', 'info')
          : liveBody(course, d => `${d.progress_pct == null
                  ? empty({ icon: 'route', title: 'Progress not available yet' })
                  : progress(d.progress_pct, `Step ${d.module_no ?? '–'} of 12`, `${d.progress_pct}% complete`)}
          <p style="margin:14px 0 0;font-size:14px;color:var(--on-surface-variant)">
            <strong style="color:var(--primary)">${esc(d.module_title || '')}</strong></p>`,
          { what: 'your plan' })
      })}
    </div>
  </div>

  <div data-home-schedule="live">
    ${block({
      title: 'Your schedule', icon: 'calendar_month',
      action: { label: 'Open Calendar', href: '#/schedule' },
      body: schedBody
    })}
  </div>
  `;
}

/* LIVE SECTIONS — Customers, Payments and Team for a real business on its own address
   (https://<tenant>.jam-bot.com/hub/). Reads /api/biz/v1 collections (contact, job, invoice,
   payment, person) and the hub summary, same-origin with the owner's Clerk session.

   Three states only, everywhere: real data · "Nothing here yet" (measured, none recorded) ·
   "Can't show this right now" with the reason (could not read) — plus "isn't connected yet" for
   parts with no system behind them (payment links, payouts, team chat, shared files).
   The fixture views in customers.js / payments.js / team.js are unchanged and still drive the
   jamdash.jam-bot.com design sandbox. Buttons that would write are not shown here: the Hub
   reads; changes are made through the business's agent until write flows are built. */

import { pageHead, tiles, block, table, rows, pill, filterbar, note, esc, grid, icon,
         notConnected, empty, liveBody, btn, themePicker, failed, couldNotLoad, partFailed } from '../ui.js';
import { filterSet } from '../filters.js';
import { remember, rowAttr } from '../record-sheets.js';
import { telHref, showPhone } from '../detail-sheet.js';
import { leadList } from './lead-list.js';
import { getTheme } from '../theme.js';
import { platformName } from '../post-popup.js';
import { NEW_LEADS, leadsWaiting } from '../adapters.js';
import { sectionTile, money, flagWords, teamWords } from './home-live.js';
import { withBalances, invoiceCell, owedCell, invoiceState, quotesByJob, quoteMark, usd, checkAmounts } from '../money.js';
import { zoneNote, dayText } from '../dates.js';
import { connectorCard, connectorCards, resolveConnectorState, ALL_CONNECTOR_IDS } from '../connector-card.js';

/** active flag: true / false / null (not recorded) -> its own pill; null is never shown as 'Active'. */
const activePill = a => (a === true ? pill('Active', 'ok') : a === false ? pill('Not active', 'neutral') : pill('Not set', 'unknown'));
/* The name in a list row is a button (the whole row opens it too); a phone number can be dialled where it stands. */
const openName = name => `<button type="button" class="rowopen" data-open-row>${esc(name)}</button>`;
const phoneLink = p => (telHref(p) ? `<a class="quote-link" href="${esc(telHref(p))}">${esc(showPhone(p))}</a>` : esc(p));
const nothing = (what, note) => empty({ icon: 'inbox', title: 'Nothing here yet', note: note || `No ${what} recorded yet.` });

/* ============================== CUSTOMERS ============================== */
export const customers = {
  async overview({ api }) {
    const [hub, crm] = await Promise.all([api.get('hub.summary'), api.get('crm.pipeline')]);
    const S = hub.ok ? hub.data.sections : {};
    const mc = S.money?.counts || {};
    // an answered lead is not waiting: the same rule as Home and the menu badge
    const stage = S.leads?.counts?.new, counted = S.leads?.state === 'live' && stage > 0;
    const newest = counted ? await api.get('leads.stats', NEW_LEADS) : null;
    const waiting = counted ? leadsWaiting(stage, newest) : stage;
    const leadLink = { href: '#/customers/leads', label: 'Open' };
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Your customers',
      sub: 'Everyone who has reached out, everyone you have worked with, and what is in flight.',
      actions: [{ label: 'Add a customer', kind: 'primary', icon: 'person_add', create: 'customer' }] })}
    ${hub.ok ? tiles([
      counted && waiting === null ? api.unknownMetric('New leads', newest, { icon: 'contact_phone', link: leadLink })
        : sectionTile(api, counted && waiting === 0 ? { ...S.leads, verdict: 'ok' } : S.leads, { label: 'New leads', icon: 'contact_phone',
          value: waiting, note: waiting > 0 ? 'Not contacted yet' : counted ? 'None waiting' : undefined, link: leadLink }),
      sectionTile(api, S.customers, { label: 'Customers', icon: 'groups', value: S.customers?.counts?.customers,
        note: [flagWords('customers', S.customers), S.customers?.counts?.suppliers > 0
          && `${S.customers.counts.suppliers} supplier${S.customers.counts.suppliers === 1 ? '' : 's'} not counted`].filter(Boolean).join(' · '),
        link: { href: '#/customers/contacts', label: 'Open' } }),
      sectionTile(api, S.jobs, { label: 'Open jobs', icon: 'handshake', value: S.jobs?.counts?.open,
        note: flagWords('jobs', S.jobs) || (S.jobs?.counts?.done > 0 ? `${S.jobs.counts.done} done` : ''), link: { href: '#/customers/jobs', label: 'Open' } }),
      mc.estimates_open_value === null && mc.amounts_review
        ? api.unknownMetric('Open quotes', { note: checkAmounts(mc.amounts_review) }, { icon: 'request_quote', link: { href: '#/quotes', label: 'Quotes' } })
        : sectionTile(api, S.money, { label: 'Open quotes', icon: 'request_quote',
          value: mc.estimates_open_value, display: money(mc.estimates_open_value),
          note: `${mc.estimates_open ?? 0} quote${mc.estimates_open === 1 ? '' : 's'} waiting for an answer${
            mc.estimates_expired > 0 ? ` · ${mc.estimates_expired} expired` : ''}`,
          link: { href: '#/quotes', label: 'Quotes' } })
    ]) : block({ body: liveBody(hub, () => '', { what: 'your customer numbers' }) })}
    ${block({ title: 'Recently updated customers', icon: 'groups', flush: true,
      action: { label: 'All contacts', href: '#/customers/contacts' },
      body: liveBody(crm, d => d.contacts_list.length
        ? rows(d.contacts_list.slice(0, 6).map(r => ({
            icon: 'person', title: r.name,
            meta: [r.company !== '—' ? r.company : '', r.last !== '—' ? `updated ${r.last}` : ''].filter(Boolean).join(' · '),
            side: r.jobs ? pill(`${r.jobs} job${r.jobs === 1 ? '' : 's'}`, 'info') : '' })))
        : nothing('customers'), { what: 'your customers' }) })}`;
  },

  async leads({ api }) {
    const [list, st] = await Promise.all([leadList(api), api.get('leads.stats')]);
    const reported = st.ok ? st.data?.stats?.spam : null;
    const spam = Number.isSafeInteger(reported) && reported >= 0 ? reported : list.spam;
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Leads',
      sub: 'Every inquiry from your website forms. The ones waiting for you are on top.',
      actions: Number.isFinite(spam) ? [{ label: spam > 0 ? `Spam folder (${spam})` : 'Spam folder', icon: 'shield', href: '#/plan/spam-folder' }] : [] })}
    ${failed(st) ? partFailed('how many are in your spam folder', st) : ''}
    ${list.html}`;
  },

  async contacts({ api }) {
    const res = await api.get('crm.pipeline');
    const n = res.ok ? res.data.contacts : null;
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Contacts',
      sub: n !== null && n !== undefined ? `Your customer book — ${n} ${n === 1 ? 'person' : 'people'} on file.`
                                         : 'Your customer book — everyone you have quoted, worked for, or spoken to.',
      actions: [{ label: 'Add a contact', kind: 'primary', icon: 'person_add', create: 'customer' }] })}
    ${block({ flush: true, body: liveBody(res, d => (remember('contact', d.contacts_list), table({
      cols: [
        { label: 'Name', key: 'name', strong: true, html: true, get: r => openName(r.name) },
        { label: 'Company', key: 'company', card: 'what' },
        { label: 'Phone', mute: true, html: true, card: 'line', get: r => phoneLink(r.phone) },
        { label: 'Last update', key: 'last', mute: true },
        { label: 'Jobs', key: 'jobs', num: true }
      ], rows: d.contacts_list, rowAttrs: r => rowAttr('contact', r.record_id),
      empty: { icon: 'groups', title: 'Nothing here yet', note: 'Customers you or your agent add will appear here.' }
    })), { what: 'your contacts' }) })}`;
  },

  async pipeline({ api }) {
    const res = await api.get('crm.pipeline');
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Job stages',
      sub: 'Your jobs by stage, from first inquiry to paid.' })}
    ${block({ title: 'Stages', icon: 'view_kanban', body: liveBody(res, d => d.stages.length ? `
      <div class="grid grid--3">
        ${d.stages.map(s => `<div class="card" style="padding:16px">
          <div style="display:flex;align-items:center;gap:8px;margin-bottom:10px">
            <span class="pill pill--info">${esc(s.label)}</span>
          </div>
          <div style="font-family:var(--font-display);font-size:26px;font-weight:700;color:var(--primary)">${esc(s.count)}</div>
          <div style="font-size:12.5px;color:var(--outline);margin-top:5px">job${s.count === 1 ? '' : 's'}</div>
        </div>`).join('')}
      </div>` : nothing('jobs', 'Jobs appear here by stage once they are recorded.'), { what: 'your job stages' }) })}`;
  },

  async jobs({ api }) {
    const [res, estRes] = await Promise.all([
      api.get('jobs.list'),
      api.get('estimates.list').catch(() => ({ ok: false }))
    ]);
    const quotesList = estRes && estRes.ok && Array.isArray(estRes.data?.quotes) ? estRes.data.quotes : [];
    const estByJob = quotesByJob(quotesList);      // accepted first, then sent; never a declined or replaced price
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Jobs & quotes',
      sub: 'Every job, who it is for, where, and what stage it is at.',
      actions: [{ label: 'Add a job', kind: 'primary', icon: 'add', create: 'job' },
        { label: 'Quotes & estimates', icon: 'request_quote', href: '#/quotes' }] })}
    ${res.ok && failed(estRes) ? partFailed('the quote amounts', estRes) : ''}
    ${block({ flush: true, body: liveBody(res, d => (remember('job', d.jobs.map(r => {
      const q = r.record_id ? estByJob.get(r.record_id) : null;
      const quoted = q && q.total !== null ? q.total : r.quoted;
      return { ...r, quote: q ? `#/quotes/${encodeURIComponent(q.id)}` : '',
        quoted_label: quoted !== null && quoted !== undefined ? money(quoted) : '' };
    })), table({
      cols: [
        { label: 'Job', key: 'id', strong: true, card: 'meta', cls: 'nowrap' },
        { label: 'What', key: 'title', card: 'what' },
        { label: 'Customer', card: 'who', html: true, get: r => openName(r.customer !== '—' ? r.customer : r.title) },
        { label: 'Site', key: 'site', mute: true, card: 'line' },
        { label: 'Quoted', num: true, html: true, card: 'money', get: r => {
          const linked = r.record_id ? estByJob.get(r.record_id) : null;
          if (linked) {
            const word = quoteMark(linked);
            return `<a class="quote-link" href="#/quotes/${encodeURIComponent(linked.id)}">${esc(linked.total !== null ? money(linked.total) : linked.amount_bad ? 'Check' : (linked.number || 'View quote'))}</a>${word ? ` <span class="muted">${esc(word)}</span>` : ''}`;
          }
          if (r.amount_bad) return 'Check';
          return r.quoted !== null && r.quoted !== undefined ? esc(money(r.quoted)) : '<span class="muted">—</span>';
        } },
        { label: 'Scheduled', key: 'when', mute: true },
        { label: 'Stage', html: true, get: r => pill(r.status, 'info') }
      ], rows: d.jobs, rowAttrs: r => (r.record_id ? ` data-record="job:${esc(r.record_id)}"` : '') + rowAttr('job', r.record_id),
      empty: { icon: 'construction', title: 'Nothing here yet', note: 'Jobs you or your agent record will appear here.' }
    })), { what: 'your jobs' }) })}`;
  }
};

/* ============================== PAYMENTS ============================== */
/* the server keeps a file's type and who added it as codes ("application/pdf", "agent:…"): an owner reads words */
const KIND_BY_NAME = [['PDF', /\.pdf$/i], ['Photo', /\.(jpe?g|png|webp|gif|heic|avif|svg)$/i], ['Video', /\.(mp4|mov|webm|m4v)$/i],
  ['Audio', /\.(mp3|wav|m4a|ogg)$/i], ['Document', /\.(docx?|xlsx?|pptx?|csv|txt|md|rtf|odt|ods)$/i]];
const fileKind = f => (f._cat === 'Logo' ? 'Logo' : /pdf/i.test(f.content_type || '') ? 'PDF'
  : { doc: 'Document', image: 'Photo', audio: 'Audio', video: 'Video' }[f.kind]
    || KIND_BY_NAME.find(([, re]) => re.test(f.name || f.filename || ''))?.[0] || f._cat || 'File');
const KIND_ICON = { PDF: 'description', Document: 'description', Photo: 'image', Audio: 'graphic_eq', Video: 'movie' };
const fileIcon = f => KIND_ICON[fileKind(f)] || 'folder_shared';
const addedBy = by => (/^agent:/.test(by || '') ? 'by your agent' : /^(clerk|local):/.test(by || '') ? 'by your team'
  : by && !/[:@]/.test(by) ? `by ${by}` : '');

const statusPill = s => pill(...invoiceState(s));

export const payments = {
  async overview({ api }) {
    const [sum, recent] = await Promise.all([api.get('payments.summary'), api.get('payments.recent')]);
    const d = sum.ok ? sum.data : null, s = d ? d.summary : {};
    const sec = d ? { state: d.state, verdict: d.verdict, reason: d.reason } : null;
    const noProcessor = 'No payouts recorded yet';
    return `
    ${pageHead({ eyebrow: 'Payments', title: 'Getting paid',
      sub: 'Every dollar coming in: payments received and invoices still out.',
      actions: [{ label: 'Record a payment', kind: 'primary', icon: 'add', create: 'payment' },
        { label: 'New invoice', icon: 'receipt_long', create: 'invoice' }] })}
    ${d ? tiles([
      s.collectedThisMonth === null && s.unreadable
        ? api.unknownMetric('Collected in the last 30 days', { note: checkAmounts(s.unreadable) }, { icon: 'payments' })
        : sectionTile(api, sec, { label: 'Collected in the last 30 days', icon: 'payments',
          value: s.collectedThisMonth, display: money(s.collectedThisMonth),
          note: s.collectedCount === null ? undefined : `${s.collectedCount} payment${s.collectedCount === 1 ? '' : 's'} received` }),
      sectionTile(api, sec, { label: 'Awaiting payment', icon: 'hourglass_top',
        value: s.pending, display: money(s.pending), link: { href: '#/payments/invoices', label: 'Invoices' },
        note: s.pendingCount === null ? undefined : `${s.pendingCount} unpaid invoice${s.pendingCount === 1 ? '' : 's'}` }),
      sectionTile(api, sec, { label: 'Overdue', icon: 'warning',
        value: s.overdue, display: money(s.overdue),
        note: s.overdueCount === null ? undefined : (s.overdueCount ? `${s.overdueCount} invoice${s.overdueCount === 1 ? '' : 's'} past due` : 'Nothing past due') }),
      api.unknownMetric('Next payout', { note: noProcessor }, { icon: 'account_balance' })
    ]) : block({ body: liveBody(sum, () => '', { what: 'your payment totals' }) })}
    ${grid(`
      ${block({ title: 'Latest payments', icon: 'credit_card', flush: true,
        action: { label: 'All invoices', href: '#/payments/invoices' },
        body: liveBody(recent, r => r.recent.length ? rows(r.recent.map(p => ({
          icon: /transfer|e-?transfer|bank/i.test(p.method) ? 'swap_horiz' : 'credit_card',
          title: p.amount_bad ? 'Check amount' : money(p.amount), meta: [p.method, p.when].filter(Boolean).join(' · '),
          side: pill('Received', 'ok') }))) : nothing('payments', 'No payments recorded yet.'),
          { what: 'your payments' }) })}
      ${block({ title: 'Payment links', icon: 'add_link',
        body: empty({ icon: 'add_link', title: 'No payment links created yet', note: 'Payment links you create to collect fixed amounts will appear here.' }) })}
    `, 'sidebar')}`;
  },

  async invoices({ api }) {
    const [res, bal] = await Promise.all([api.get('payments.invoices'), api.get('money.balances')]);
    const lost = res.ok && Boolean(failed(bal));
    const inv = res.ok ? withBalances(res.data.invoices, bal.ok ? bal.data : null, { lost }) : null;
    const set = filterSet('invoices', [
      { label: 'All' },
      { label: 'Awaiting', test: i => i.status === 'sent' || i.status === 'partial' },
      { label: 'Overdue', test: i => i.status === 'overdue' },
      { label: 'Paid', test: i => i.status === 'paid' }
    ], inv || []);
    return `
    ${pageHead({ eyebrow: 'Payments', title: 'Invoices',
      sub: 'Every invoice you have sent, what is paid, and what is still out.',
      actions: [{ label: 'New invoice', kind: 'primary', icon: 'receipt_long', create: 'invoice' }] })}
    ${lost && inv.length ? partFailed('what is still owed', bal) : ''}
    ${inv && inv.length ? set.bar : ''}
    ${zoneNote() ? note(zoneNote(), 'info') : ''}
    ${block({ flush: true, body: liveBody(res, () => (remember('invoice', inv), table({
      cols: [
        { label: 'Invoice', strong: true, html: true, card: 'line', get: invoiceCell },
        { label: 'Customer', card: 'who', html: true, get: r => openName(r.to !== '—' ? r.to : `Invoice ${r.number}`) },
        { label: 'Notes', key: 'for', mute: true, card: 'what' },
        { label: 'Amount', key: 'amount', num: true, html: true, card: 'meta', get: r => (r.amount_bad ? 'Check' : usd(r.amount)) },
        { label: 'Still owed', num: true, html: true, card: 'money', get: owedCell },
        { label: 'Status', html: true, get: r => statusPill(r.status) },
        { label: 'Due / paid', key: 'due', mute: true, card: 'line' }
      ], rows: inv, rowAttrs: r => set.attrs(r) + rowAttr('invoice', r.record_id),
      empty: { icon: 'receipt_long', title: 'Nothing here yet', note: 'Invoices you or your agent create will appear here.' }
    })), { what: 'your invoices' }) })}`;
  },

  async links({ api } = {}) {
    const connRes = api && api.isLive && typeof api.connectorStates === 'function'
      ? await api.connectorStates()
      : { ok: true, byId: { payments_processor: { id: 'payments_processor', connected: false } } };
    return `
    ${pageHead({ eyebrow: 'Payments', title: 'Payment links',
      sub: 'A link that charges a fixed amount — for a text, an email, a post or your website.',
      actions: [{ label: 'Ask for a payment link', kind: 'primary', icon: 'add_link', create: 'paylink' }] })}
    ${connectorCard('payments_processor', resolveConnectorState(connRes, 'payments_processor', false))}`;
  },

  async payouts({ api } = {}) {
    const connRes = api && api.isLive && typeof api.connectorStates === 'function'
      ? await api.connectorStates()
      : { ok: true, byId: { payments_processor: { id: 'payments_processor', connected: false } } };
    return `
    ${pageHead({ eyebrow: 'Payments', title: 'Payouts',
      sub: 'Deposits from card payments to your bank.' })}
    ${connectorCard('payments_processor', resolveConnectorState(connRes, 'payments_processor', false))}`;
  }
};

/* ============================== TEAM ============================== */
const CHANNEL = { hub: 'JamDash', sms: 'Text', email: 'Email', note: 'Note' };
export const team = {
  async overview({ api }) {
    const [res, hub, storedRes, kit, threadsRes] = await Promise.all([
      api.get('team.roster'),
      api.get('hub.summary'),
      api.get('team.files').catch(() => ({ ok: false })),
      api.get('brand.kit').catch(() => ({ ok: false })),
      api.get('team.threads').catch(() => ({ ok: false }))
    ]);
    const sec = hub.ok ? hub.data.sections.team : null;
    const storedFiles = storedRes && storedRes.ok && Array.isArray(storedRes.data?.files)
      ? storedRes.data.files.map(f => ({
          name: f.name,
          url: f.url,
          kind: f.kind, content_type: f.content_type,
          meta: [f.size_label, f.when !== '—' ? f.when : null].filter(Boolean).join(' · ')
        }))
      : [];
    const kitFiles = kit && kit.ok && kit.data
      ? [
          ...(kit.data.docs || []).map(f => ({ ...f, _cat: 'Document', meta: '' })),
          ...(kit.data.other || []).map(f => ({ ...f, _cat: 'File', meta: '' })),
          ...(kit.data.logos || []).map(f => ({ ...f, _cat: 'Logo', meta: '' }))
        ]
      : [];
    // the uploads list stands in when nothing is stored; it must not stand in for a list that could not be read
    const files = storedFiles.length ? storedFiles : failed(storedRes) ? [] : kitFiles;
    const filesDown = !files.length && failed(storedRes, kit);
    const chatThreads = threadsRes && threadsRes.ok && Array.isArray(threadsRes.data?.threads) ? threadsRes.data.threads : [];
    return `
    ${pageHead({ eyebrow: 'Team', title: 'Your team',
      sub: teamWords(sec?.counts) ? `${teamWords(sec.counts)}.` : 'Everyone on your crew, in one place.',
      actions: [{ label: 'Add a team member', kind: 'primary', icon: 'person_add', create: 'person' }] })}
    ${failed(hub) ? partFailed('your team summary', hub) : ''}
    ${block({ title: 'Everyone', icon: 'diversity_3', flush: true, body: liveBody(res, d => d.roster.length
      ? d.roster.map(p => `<div class="row">
          <div class="tavatar tavatar--row">${esc(p.initials)}</div>
          <div class="row__main">
            <div class="row__title">${esc(p.name)}</div>
            <div class="row__meta">${esc([p.role, showPhone(p.phone)].filter(x => x && x !== '—').join(' · ') || '—')}</div>
          </div>
          <div class="row__side">${pill(p.status, p.status === 'Active' ? 'ok' : 'neutral')}</div>
        </div>`).join('')
      : empty({ icon: 'groups', title: 'No team members added yet', note: 'People you add to your team will appear here.' }), { what: 'your team' }) })}
    ${grid(`
      ${block({ title: 'Team chat', icon: 'forum', flush: chatThreads.length > 0,
        action: { label: 'Open chat', href: '#/team/chat' },
        body: failed(threadsRes) ? couldNotLoad('your team messages', { icon: 'forum', from: threadsRes })
          : chatThreads.length
          ? rows(chatThreads.slice(0, 5).map(th => ({
              icon: 'forum',
              title: th.title,
              meta: [th.last_sender, th.last_preview, th.last_when !== '—' ? th.last_when : null].filter(Boolean).join(' · '),
              side: pill(`${th.message_count} message${th.message_count === 1 ? '' : 's'}`, 'info')
            })))
          : empty({ icon: 'forum', title: 'No messages yet', note: 'Crew updates and job conversations will appear here.' }) })}
      ${block({ title: 'Shared files', icon: 'folder_shared', flush: files.length > 0,
        action: { label: 'All files', href: '#/team/files' },
        body: files.length
          ? rows(files.slice(0, 6).map(f => ({
              icon: fileIcon(f),
              title: f.name || f.filename || 'Uploaded file',
              meta: f.meta,
              side: pill(fileKind(f), 'info')
            })))
          : empty({ from: filesDown, what: 'your shared files', icon: 'folder_shared', title: 'No files uploaded yet', note: 'Photos, sign-offs, and documents uploaded for your business will appear here.' }) })}
    `)}`;
  },

  async chat({ api }) {
    const head = pageHead({ eyebrow: 'Team', title: 'Chat', sub: 'What your crew wrote about the jobs.' });
    const res = await api.get('team.threads');
    const notReady = !res.ok && (res.status === 404 || res.kind === 'not_connected');
    if (notReady) {
      return `${head}
      <div data-team-chat="live">
        ${block({ body: empty({ icon: 'forum', title: 'No messages yet',
          note: 'Crew updates and job conversations will appear here once recorded.' }) })}
      </div>`;
    }
    const d = res.ok ? res.data : null;
    return `${head}
    ${d ? note('Messages your crew records show up here. You can’t reply from this page yet.') : ''}
    <div data-team-chat="live">
      ${!res.ok
        ? block({ body: liveBody(res, () => '', { what: 'your team messages', icon: 'forum' }) })
        : d.threads.length
          ? d.threads.map(th => block({
              title: th.title,
              icon: 'forum',
              flush: true,
              action: { label: `${th.message_count} message${th.message_count === 1 ? '' : 's'}` },
              body: rows(th.messages.slice(0, 20).map(m => ({
                icon: 'chat_bubble_outline',
                title: m.sender,
                meta: [m.body, m.when !== '—' ? m.when : null].filter(Boolean).join(' · '),
                side: pill(CHANNEL[m.channel] || m.channel, 'neutral')
              })))
            })).join('')
          : block({ body: empty({ icon: 'forum', title: 'No messages yet',
              note: 'Crew updates and job conversations recorded by your team or agent will appear here.' }) })}
    </div>`;
  },

  async files({ api }) {
    const [storedRes, kit] = await Promise.all([
      api.get('team.files'),
      api.get('brand.kit').catch(() => ({ ok: false }))
    ]);
    const head = pageHead({ eyebrow: 'Team', title: 'Shared files', sub: 'Every photo, sign-off and document stored for your business.' });
    const kitFiles = kit && kit.ok && kit.data
      ? [
          ...(kit.data.docs || []).map(f => ({ ...f, _cat: 'Document' })),
          ...(kit.data.other || []).map(f => ({ ...f, _cat: 'File' })),
          ...(kit.data.logos || []).map(f => ({ ...f, _cat: 'Logo' }))
        ]
      : [];

    // If /api/biz/v1/files is live (ok), render stored files via liveBody; on non-404 error, surface honestly.
    // On 404 (older container before OVU #709 rolls), gracefully fall back to brand.kit uploads if any exist.
    const isNotBuiltYet = !storedRes.ok && (storedRes.status === 404 || storedRes.kind === 'not_connected');
    if (isNotBuiltYet && kitFiles.length) {
      return `${head}
      <div data-team-files="live">
        ${block({ flush: true, body: rows(kitFiles.map(f => ({
          icon: fileIcon(f),
          title: f.name || f.filename || 'Uploaded file',
          meta: fileKind(f),
          side: f.url ? btn({ label: 'Open', small: true, href: f.url, target: '_blank' }) : ''
        }))) })}
      </div>`;
    }

    // nothing stored, but uploads to show: one list, and no "No files uploaded yet" above it
    const onlyUploads = storedRes.ok && !storedRes.data.files.length && kitFiles.length > 0;
    const storedBlock = onlyUploads ? '' : block({
      title: 'Stored files',
      icon: 'folder_shared',
      flush: Boolean(storedRes.ok && storedRes.data && storedRes.data.files.length),
      body: liveBody(storedRes, d => d.files.length
        ? rows(d.files.map(f => ({
            icon: fileIcon(f),
            title: f.name,
            meta: [fileKind(f), f.size_label, f.when !== '—' ? f.when : null, addedBy(f.created_by)].filter(Boolean).join(' · '),
            side: f.url ? btn({ label: 'Open', small: true, href: f.url, target: '_blank' }) : ''
          })))
        : empty({ from: kit, what: 'your shared files', icon: 'folder_shared', title: 'No files uploaded yet', note: 'Photos, sign-offs, and documents stored for your business will appear here.' }),
        { what: 'your shared files', icon: 'folder_shared' })
    });

    const uploadsBlock = kitFiles.length
      ? block({
          title: onlyUploads ? 'Your files' : 'Other uploads',
          icon: 'perm_media',
          flush: true,
          body: rows(kitFiles.map(f => ({
            icon: fileIcon(f),
            title: f.name || f.filename || 'Uploaded file',
            meta: fileKind(f),
            side: f.url ? btn({ label: 'Open', small: true, href: f.url, target: '_blank' }) : ''
          })))
        })
      : failed(kit) && storedRes.ok && storedRes.data.files.length ? partFailed('your other uploads', kit) : '';

    return `${head}<div data-team-files="live">${storedBlock}${uploadsBlock}</div>`;
  }
};

/* ============================== ACCOUNT ==============================
   The fixture Account pages are written inline for the demo business. Live: "Your business"
   reads the business's own company record (read-only); pages with no system behind them yet say so. */
const kv = (label, value) => `<div class="row">
  <div class="row__main"><div class="row__meta">${esc(label)}</div>
  <div class="row__title" style="word-break:break-word">${value ? esc(value) : '<span class="muted">Not set</span>'}</div></div></div>`;

export const account = {
  async business({ api }) {
    const res = await api.get('business.profile');
    return `
    ${pageHead({ eyebrow: 'Account', title: 'Your business',
      sub: 'What your system knows about your business. Ask your agent to change anything here.' })}
    ${block({ title: 'Appearance', icon: 'contrast', body: `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap">
        <div>
          <div style="font-weight:600;color:var(--primary);font-size:14.5px">Theme</div>
          <div style="font-size:13px;color:var(--outline);margin-top:2px">Follow your device setting, or lock JamDash to Light or Dark mode.</div>
        </div>
        ${themePicker(getTheme())}
      </div>` })}
    ${block({ title: 'The basics', icon: 'storefront', flush: true, body: liveBody(res, d => d.name === null && !d.phone && !d.email
      ? empty({ icon: 'storefront', title: 'Nothing here yet', note: 'Your business details have not been filled in yet. Your agent can do it from a quick chat.' })
      : [kv('Business name', d.name), kv('Phone', d.phone), kv('Email', d.email), kv('Address', d.address),
         kv('Website', d.website), kv('Google Business Profile', d.gbp_url), kv('License number', d.license_no)].join(''),
      { what: 'your business details' }) })}
    ${res.ok ? grid(`
      ${block({ title: 'What you sell', icon: 'sell', body: (res.data.services.length
        ? res.data.services.map(t => pill(t, 'info')).join(' ') : empty({ icon: 'sell', title: 'Nothing here yet', note: 'No services listed yet.' }))
        + `<div style="margin-top:12px">${btn({ label: 'Add a service', icon: 'add', small: true, create: 'service' })}</div>` })}
      ${block({ title: 'Where you work', icon: 'map', body: res.data.service_area.length
        ? res.data.service_area.map(t => pill(t, 'ok')).join(' ') : empty({ icon: 'map', title: 'Nothing here yet', note: 'No service area listed yet.' }) })}
    `) : ''}`;
  },
  async platforms({ api }) {
    const [connRes, socRes] = await Promise.all([
      api.connectorStates(),
      api.get('soc.integrations').catch(() => ({ ok: false }))
    ]);
    const socChannels = socRes && socRes.ok && Array.isArray(socRes.data?.accounts) ? socRes.data.accounts : [];
    const socialBlock = failed(socRes)
      ? block({ title: 'Linked social channels', icon: 'share', body: couldNotLoad('your linked social channels', { icon: 'share', from: socRes }) })
      : socChannels.length
      ? block({
          title: 'Linked social channels',
          icon: 'share',
          flush: true,
          action: { label: 'Open Social', href: '#/social' },
          body: rows(socChannels.map(ch => ({
            icon: 'share',
            title: ch.name || ch.platform || 'Social channel',
            meta: [ch.platform, ch.handle && ch.handle !== '—' ? ch.handle : null].filter(Boolean).join(' · ') || 'Social channel',
            side: pill(ch.connected ? 'Connected' : ch.status || 'Linked', ch.connected ? 'ok' : 'warn')
          })))
        })
      : '';
    return `${pageHead({ eyebrow: 'Account', title: 'Connected apps', sub: 'Connect the accounts and tools JamDash should work with.' })}
    <div class="stack" style="display:flex;flex-direction:column;gap:14px">
      <div class="cc-grid">${connectorCards(ALL_CONNECTOR_IDS, connRes, false, socRes)}</div>
      ${socialBlock}
    </div>`;
  },
  async autonomy({ api }) {
    const res = await api.get('account.autonomy');
    const head = pageHead({ eyebrow: 'Account', title: 'How much we do',
      sub: 'Your current approval rules, publishing controls, and the hard stops that always wait for you.' });
    const isNotBuiltYet = !res.ok && (res.status === 404 || res.kind === 'not_connected');
    if (isNotBuiltYet) {
      return `${head}
      ${note('Whatever the setting, three things always wait for you: spending money, signing anything, and messaging a customer directly.')}
      ${block({ body: empty({ icon: 'tune', title: 'Default approval rules active',
        note: 'Your agent handles routine work and checks with you before spending money, signing anything, or messaging customers.' }) })}`;
    }
    return `${head}
    <div data-account-autonomy="live">
      ${block({ title: 'Always waits for you', icon: 'verified_user', flush: Boolean(res.ok && res.data && res.data.hard_stops.length),
        body: liveBody(res, d => rows(d.hard_stops.map(h => ({
          icon: 'lock',
          title: h.title,
          meta: h.detail,
          side: pill('Always on', 'ok')
        }))), { what: 'your approval rules', icon: 'verified_user' }) })}
      ${res.ok && res.data ? block({
        title: 'Social publishing & approvals',
        icon: 'share',
        flush: true,
        action: { label: 'Open Social', href: '#/social' },
        body: rows([
          { icon: 'how_to_reg', title: 'Approval policy',
            meta: res.data.social.is_default ? `${res.data.social.approval_label} · Default policy` : res.data.social.approval_label,
            side: pill(res.data.social.is_default ? 'Default' : 'Custom', res.data.social.is_default ? 'neutral' : 'info') },
          { icon: 'publish', title: 'Publishing mode',
            meta: res.data.social.publisher_label,
            side: pill(res.data.social.pause_all ? 'Paused' : (res.data.social.publisher_mode === 'live' ? 'Live' : 'Safe'), res.data.social.pause_all ? 'warn' : 'ok') },
          { icon: 'public', title: 'Enabled channels',
            meta: res.data.social.platforms_enabled.length ? res.data.social.platforms_enabled.map(platformName).join(', ') : 'None selected yet',
            side: pill(`${res.data.social.platforms_enabled.length} channel${res.data.social.platforms_enabled.length === 1 ? '' : 's'}`, 'info') }
        ])
      }) : ''}
      ${res.ok && res.data && res.data.ads.pack_enabled ? block({
        title: 'Advertising guardrails',
        icon: 'ads_click',
        flush: Boolean(res.data.ads.configured && res.data.ads.summary),
        action: { label: 'Open Ads', href: '#/ads' },
        body: res.data.ads.configured && res.data.ads.summary
          ? rows([
              { icon: 'campaign', title: res.data.ads.summary.brand || 'Advertising workspace',
                meta: (res.data.ads.summary.platforms || []).length ? `Platforms: ${res.data.ads.summary.platforms.join(', ')}` : 'Ads configuration active',
                side: pill('Active', 'ok') },
              { icon: 'account_balance_wallet', title: 'Monthly budget plan',
                meta: res.data.ads.summary.monthly_budget_plan !== null && res.data.ads.summary.monthly_budget_plan !== undefined
                  ? `Planned ceiling: ${usd(res.data.ads.summary.monthly_budget_plan)}/mo (never raised without your approval)`
                  : 'No monthly budget plan recorded yet',
                side: pill('Guarded', 'info') }
            ])
          : empty({ icon: 'ads_click', title: 'No advertising rules configured yet', note: 'Guardrail rules will appear here once recorded.' })
      }) : ''}
    </div>`;
  },
  async team({ api }) {
    const res = await api.get('team.roster');
    return `${pageHead({ eyebrow: 'Account', title: 'Staff logins', sub: 'Everyone on your team in JamDash.' })}
    ${block({ flush: true, body: liveBody(res, d => d.roster.length
      ? table({
          cols: [
            { label: 'Person', key: 'name', strong: true },
            { label: 'Role', key: 'role' },
            { label: 'Phone', mute: true, get: r => showPhone(r.phone) },
            { label: 'Status', html: true, get: r => pill(r.status, r.status === 'Active' ? 'ok' : 'neutral') }
          ],
          rows: d.roster
        })
      : empty({ icon: 'groups', title: 'No team members added yet', note: 'People added to your team appear here automatically.' }),
      { what: 'your team', icon: 'groups' }) })}`;
  }
};

/* ============================== ASK ============================== */
const ASK_SUGGESTIONS = [
  { icon: 'lightbulb', text: 'What should I post about this week?' },
  { icon: 'call', text: 'Who should I follow up with today?' },
  { icon: 'receipt_long', text: 'Make an invoice for my last job' },
  { icon: 'photo_camera', text: 'Turn these job photos into a post' }
];
const askStatusPill = s =>
  s === 'done' ? pill('Done', 'ok')
  : s === 'cancelled' ? pill('Cancelled', 'neutral')
  : s === 'open' ? pill('In progress', 'info')
  : pill('Asked', 'warn');

export const ask = {
  async chat() {
    return `${pageHead({ eyebrow: 'Ask', title: 'Ask your agent',
      sub: 'Send a request straight to your business agent in plain words. It replies to you directly.',
      actions: [
        { label: 'Open my agent', kind: 'primary', icon: 'auto_awesome', href: '/' },
        { label: 'Past requests', icon: 'assignment', href: '#/ask/requests' }
      ] })}
    ${block({ body: `
      <form data-hub-ask-form data-hub-ask-view="ask.chat">
        <label for="hub-ask-text" style="display:block;font-size:13px;font-weight:650;margin-bottom:6px">What do you want to ask or have done?</label>
        <div style="display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap">
          <textarea id="hub-ask-text" name="text" rows="3" maxlength="2000" required
            placeholder="Ask anything, or tell your agent what you want done…"
            style="flex:1;min-width:240px;border:1px solid var(--border-control);border-radius:14px;
            padding:14px 16px;resize:vertical;background:var(--surface);color:var(--on-surface);
            font-size:16px;line-height:1.5"></textarea>
          <button type="submit" class="btn btn--primary">${icon('arrow_upward')}Send</button>
        </div>
        <div class="ask-status" role="status" aria-live="polite"></div>
      </form>` })}
    ${block({ title: 'Things people ask', icon: 'lightbulb', body: `
      <div class="grid grid--2">
        ${ASK_SUGGESTIONS.map(s => `<button type="button" class="card lift" data-hub-ask-fill="${esc(s.text)}"
          style="padding:14px;text-align:left;display:flex;gap:11px;align-items:center;cursor:pointer">
          <span class="row__icon" style="width:34px;height:34px">${icon(s.icon)}</span>
          <span style="font-size:14px;color:var(--on-surface-variant);line-height:1.45">${esc(s.text)}</span>
        </button>`).join('')}
      </div>` })}`;
  },
  async requests({ api }) {
    const res = await api.get('ask.requests');
    return `${pageHead({ eyebrow: 'Ask', title: 'Requests', sub: 'Work you have asked your agent for from JamDash.',
      actions: [{ label: 'New ask', kind: 'primary', icon: 'add', href: '#/ask' }] })}
    ${res.ok && res.data.more ? note('Showing your 50 newest requests.', 'warn') : ''}
    ${block({ flush: true, body: liveBody(res, d => d.requests.length ? rows(d.requests.map(r => ({
      icon: 'assignment',
      title: r.title,
      meta: [r.when, r.notes && r.notes !== r.title ? r.notes.slice(0, 140) : null].filter(Boolean).join(' · '),
      side: askStatusPill(r.status)
    }))) : empty({ icon: 'assignment', title: 'No requests yet',
      note: 'Messages you send from Ask your agent appear here with their status.' }), { what: 'your requests', icon: 'assignment' }) })}`;
  },
  async history({ api }) {
    const res = await api.get('ask.history');
    const head = pageHead({ eyebrow: 'Ask', title: 'History', sub: 'Recent conversations, saved transcripts, and requests from JamDash.' });
    const isNotBuiltYet = !res.ok && (res.status === 404 || res.kind === 'not_connected');
    if (isNotBuiltYet) {
      return `${head}
      ${block({ body: empty({ icon: 'forum', title: 'No past conversations archived here yet',
        note: 'Your agent keeps your conversation history — check Ask › Requests for recent asks.' }) })}`;
    }
    const d = res.ok ? res.data : null;
    const chTone = ch => (ch === 'request' ? 'info' : ch === 'transcript' ? 'ok' : 'neutral');
    const set = filterSet('history', [
      { label: 'All' },
      { label: 'Chat', test: i => i.channel === 'chat' },
      { label: 'Transcripts', test: i => i.channel === 'transcript' },
      { label: 'Requests', test: i => i.channel === 'request' }
    ], d?.items || []);
    return `${head}
    <div data-ask-history="live">
      ${d && d.total > 0 ? set.bar : ''}
      ${d && d.capped ? note('Showing your 50 newest redacted entries.') : ''}
      ${block({ flush: Boolean(d && d.items.length), body: liveBody(res, data => data.items.length
        ? table({
            cols: [
              { label: 'When', key: 'when', mute: true },
              { label: 'Channel', html: true, get: r => pill(r.channel_label, chTone(r.channel)) },
              { label: 'Topic', key: 'title', strong: true },
              { label: 'Summary', key: 'preview', mute: true }
            ],
            rows: data.items, rowAttrs: set.attrs
          })
        : empty({ icon: 'forum', title: 'No conversation history yet',
            note: 'Conversations, saved transcripts, and requests you send from JamDash will appear here.' }),
        { what: 'your conversation history', icon: 'forum' }) })}
    </div>`;
  }
};

/* ============================== INVENTORY ============================== */
export const inventory = {
  async overview({ api }) {
    const [hub, res, stockRes] = await Promise.all([
      api.get('hub.summary'),
      api.get('inventory.products'),
      api.get('inventory.stock').catch(() => ({ ok: false }))
    ]);
    const sec = hub.ok ? hub.data.sections.inventory : null;
    const c = sec?.counts || {};
    const st = stockRes && stockRes.ok && stockRes.data ? stockRes.data.summary : null;
    const lowTile = failed(stockRes)
      ? api.unknownMetric('Low stock', stockRes, { icon: 'warning', link: { href: '#/inventory/stock', label: 'Stock alerts' } })
      : st && st.trackedCount > 0
      ? api.metric({
          value: st.alertCount,
          display: String(st.alertCount),
          state: st.outCount > 0 ? 'bad' : st.lowCount > 0 ? 'warn' : 'ok',
          icon: 'warning',
          label: 'Low stock',
          note: st.alertCount > 0 ? `${st.outCount} out · ${st.lowCount} low` : `All ${st.trackedCount} tracked items healthy`,
          link: { href: '#/inventory/stock', label: 'Stock alerts' }
        })
      : api.unknownMetric('Low stock', { note: 'No stock movements recorded yet' }, { icon: 'warning', link: { href: '#/inventory/stock', label: 'Stock alerts' } });
    return `
    ${pageHead({ eyebrow: 'Inventory', title: 'What you sell and have on hand',
      sub: 'Your products and the stock moving in and out.',
      actions: [{ label: 'Add a product', kind: 'primary', icon: 'add', create: 'product' }] })}
    ${hub.ok ? tiles([
      sectionTile(api, sec, { label: 'Active products', icon: 'inventory_2', value: c.products_active,
        note: c.products > c.products_active ? `of ${c.products} on your list` : '', link: { href: '#/inventory/products', label: 'Products' } }),
      sectionTile(api, sec, { label: 'Stock moves in 30 days', icon: 'swap_vert', value: c.stock_moves_30d,
        note: 'Stock in and out' }),
      lowTile
    ]) : block({ body: liveBody(hub, () => '', { what: 'your inventory numbers' }) })}
    ${block({ title: 'Products', icon: 'inventory_2', flush: true, action: { label: 'All products', href: '#/inventory/products' },
      body: liveBody(res, d => d.products.length ? rows(d.products.slice(0, 6).map(p => ({
        icon: 'inventory_2', title: p.name, meta: [p.category, p.unit].filter(x => x !== '—').join(' · '),
        side: activePill(p.active) })))
        : nothing('products', 'Products you or your agent add will appear here.'), { what: 'your products' }) })}`;
  },
  async products({ api }) {
    const res = await api.get('inventory.products');
    return `
    ${pageHead({ eyebrow: 'Inventory', title: 'Products', sub: 'Your full catalog — what it costs you and where it comes from.',
      actions: [{ label: 'Add a product', kind: 'primary', icon: 'add', create: 'product' }] })}
    ${block({ flush: true, body: liveBody(res, d => table({
      cols: [
        { label: 'Product', key: 'name', strong: true },
        { label: 'Category', key: 'category' },
        { label: 'Unit', key: 'unit', mute: true },
        { label: 'Supplier', key: 'supplier', mute: true },
        { label: 'Unit cost', num: true, get: r => (r.unit_cost === null ? '—' : money(r.unit_cost)) },
        { label: 'Status', html: true, get: r => activePill(r.active) }
      ], rows: d.products,
      empty: { icon: 'inventory_2', title: 'Nothing here yet', note: 'Products you or your agent add will appear here.' }
    }), { what: 'your products' }) })}`;
  },
  async stock({ api }) {
    const res = await api.get('inventory.stock');
    const head = pageHead({ eyebrow: 'Inventory', title: 'Stock alerts',
      sub: 'On-hand levels and low-stock alerts computed from your products and stock movements.' });
    if (!res.ok) {
      return `${head}${block({ body: liveBody(res, () => '', { what: 'your stock levels', icon: 'inventory_2' }) })}`;
    }
    const d = res.data;
    const s = d.summary;
    const stockPill = st =>
      st === 'out' ? pill('Out of stock', 'bad')
      : st === 'low' ? pill('Low stock', 'warn')
      : st === 'ok' ? pill('In stock', 'ok')
      : pill('No moves yet', 'neutral');

    const alertsBody = d.alerts.length
      ? table({
          cols: [
            { label: 'Product', key: 'name', strong: true },
            { label: 'On hand', num: true, get: r => r.on_hand === null ? '—' : `${r.on_hand}${r.unit && r.unit !== '—' ? ` ${r.unit}` : ''}` },
            { label: 'Status', html: true, get: r => stockPill(r.status) },
            { label: 'Supplier', key: 'supplier', mute: true },
            { label: 'Last move', key: 'last_move_date', mute: true, get: r => dayText(r.last_move_date) || '—' }
          ],
          rows: d.alerts
        })
      : empty({ icon: 'check_circle', title: 'No low-stock alerts',
          note: s.trackedCount > 0 ? 'All tracked products are above their low-stock threshold.' : 'Stock alerts will appear once stock movements are recorded for your products.' });

    const levelsBody = d.items.length
      ? table({
          cols: [
            { label: 'Product', key: 'name', strong: true },
            { label: 'Category', key: 'category' },
            { label: 'On hand', num: true, get: r => r.on_hand === null ? '—' : `${r.on_hand}${r.unit && r.unit !== '—' ? ` ${r.unit}` : ''}` },
            { label: 'Moves', key: 'moves_count', num: true },
            { label: 'Status', html: true, get: r => stockPill(r.status) }
          ],
          rows: d.items
        })
      : empty({ icon: 'inventory_2', title: 'No products added yet', note: 'Products you or your agent add will appear here.' });

    const movesBody = d.recentMoves.length
      ? table({
          cols: [
            { label: 'Date', key: 'date', strong: true, get: r => dayText(r.date) },
            { label: 'Product', key: 'product_name' },
            { label: 'Type', html: true, get: r => pill(r.type, r.type === 'receive' ? 'ok' : r.type === 'use' ? 'info' : 'neutral') },
            { label: 'Qty', num: true, get: r => r.qty === null ? '—' : String(r.qty) },
            { label: 'Reason', key: 'reason', mute: true }
          ],
          rows: d.recentMoves
        })
      : empty({ icon: 'swap_vert', title: 'No stock movements yet', note: 'Receive and usage movements will appear here as recorded.' });

    return `${head}
    ${tiles([
      api.metric({ value: s.trackedCount, display: String(s.trackedCount), state: 'ok', icon: 'inventory_2', label: 'Tracked products',
        note: `Of ${s.totalProducts} product${s.totalProducts === 1 ? '' : 's'} in catalog` }),
      s.trackedCount > 0
        ? api.metric({ value: s.alertCount, display: String(s.alertCount), state: s.outCount > 0 ? 'bad' : s.lowCount > 0 ? 'warn' : 'ok',
            icon: 'warning', label: 'Needs attention', note: `${s.outCount} out · ${s.lowCount} low` })
        : api.unknownMetric('Needs attention', { note: 'No stock movements recorded yet' }, { icon: 'warning' }),
      api.metric({ value: s.moveCount, display: String(s.moveCount), state: 'ok', icon: 'swap_vert', label: 'Stock movements',
        note: 'Recorded receive & usage entries' })
    ])}
    <div data-stock-alerts="live">
      ${block({ title: 'Low & out of stock', icon: 'warning', flush: d.alerts.length > 0, body: alertsBody })}
    </div>
    <div data-stock-levels="live">
      ${block({ title: 'Current stock levels', icon: 'inventory_2', flush: d.items.length > 0, body: levelsBody })}
    </div>
    <div data-stock-moves="live">
      ${block({ title: 'Recent stock movements', icon: 'swap_vert', flush: d.recentMoves.length > 0, body: movesBody })}
    </div>`;
  }
};

/* Website and Content live views now live directly in views/website.js and views/content.js. */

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
         notConnected, empty, liveBody, outcomeButtons, btn, themePicker } from '../ui.js';
import { getTheme } from '../theme.js';
import { leadStageKey } from './customers.js';
import { sectionTile, money } from './home-live.js';
import { connectorCard, connectorCards, resolveConnectorState, ALL_CONNECTOR_IDS } from '../connector-card.js';

/** active flag: true / false / null (not recorded) -> its own pill; null is never shown as 'Active'. */
const activePill = a => (a === true ? pill('Active', 'ok') : a === false ? pill('Not active', 'neutral') : pill('Not set', 'unknown'));
const nothing = (what, note) => empty({ icon: 'inbox', title: 'Nothing here yet', note: note || `No ${what} recorded yet.` });

/* ============================== CUSTOMERS ============================== */
export const customers = {
  async overview({ api }) {
    const [hub, crm] = await Promise.all([api.get('hub.summary'), api.get('crm.pipeline')]);
    const S = hub.ok ? hub.data.sections : {};
    const mc = S.money?.counts || {};
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Your customers',
      sub: 'Everyone who has reached out, everyone you have worked with, and what is in flight.',
      actions: [{ label: 'Add a customer', kind: 'primary', icon: 'person_add', create: 'customer' }] })}
    ${hub.ok ? tiles([
      sectionTile(api, S.leads, { label: 'New leads', icon: 'contact_phone', value: S.leads?.counts?.new,
        link: { href: '#/customers/leads', label: 'Open' } }),
      sectionTile(api, S.customers, { label: 'Customers', icon: 'groups', value: S.customers?.counts?.customers,
        link: { href: '#/customers/contacts', label: 'Open' } }),
      sectionTile(api, S.jobs, { label: 'Open jobs', icon: 'handshake', value: S.jobs?.counts?.open,
        link: { href: '#/customers/jobs', label: 'Open' } }),
      sectionTile(api, S.money, { label: 'Open estimates', icon: 'request_quote',
        value: mc.estimates_open_value, display: money(mc.estimates_open_value),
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
    const [res, st] = await Promise.all([api.get('leads.list'), api.get('leads.stats')]);
    // A separate stats request can race new arrivals. Count the rows the buttons actually filter.
    const leads = res.ok ? res.data.leads : [];
    const counts = new Map();
    for (const lead of leads) {
      const stage = leadStageKey(lead.stage);
      counts.set(stage, (counts.get(stage) || 0) + 1);
    }
    // The folder can include spam excluded from the visible Leads list.
    const reported = st.ok ? st.data?.stats?.spam : null;
    const spam = Number.isSafeInteger(reported) && reported >= 0 ? reported
      : res.ok ? (counts.get('spam') || 0) : null;
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Leads',
      sub: 'Every enquiry from your website forms, in one list.',
      actions: Number.isFinite(spam) ? [{ label: spam > 0 ? `Spam folder (${spam})` : 'Spam folder', icon: 'shield', href: '#/plan/spam-folder' }] : [] })}
    ${leads.length ? filterbar([
      { label: 'All', val: 'all', count: leads.length },
      ...['New', 'Contacted', 'Quoted', 'Won'].map(label => {
        const val = leadStageKey(label);
        return { label, val, count: counts.get(val) || 0 };
      })
    ], 0, { group: 'leads' }) : ''}
    ${block({ flush: true, body: liveBody(res, d => table({
      cols: [
        { label: 'Name', key: 'name', strong: true },
        { label: 'What they want', key: 'what' },
        { label: 'From', key: 'site', mute: true },
        { label: 'When', key: 'when', mute: true },
        { label: 'Stage', html: true, get: r => pill(r.stage, r.stage === 'New' ? 'info' : 'ok') },
        { label: 'What happened', html: true, get: r => outcomeButtons(r) }
      ], rows: d.leads,
      rowAttrs: r => ` data-lead-stage="${esc(leadStageKey(r.stage))}"`,
      empty: { icon: 'inbox', title: 'Nothing here yet', note: 'New enquiries from your website appear here as they arrive.' }
    }), { what: 'your leads' }) })}`;
  },

  async contacts({ api }) {
    const res = await api.get('crm.pipeline');
    const n = res.ok ? res.data.contacts : null;
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Contacts',
      sub: n !== null && n !== undefined ? `Your customer book — ${n} ${n === 1 ? 'person' : 'people'} on file.`
                                         : 'Your customer book — everyone you have quoted, worked for, or spoken to.',
      actions: [{ label: 'Add a contact', kind: 'primary', icon: 'person_add', create: 'customer' }] })}
    ${block({ flush: true, body: liveBody(res, d => table({
      cols: [
        { label: 'Name', key: 'name', strong: true },
        { label: 'Company', key: 'company' },
        { label: 'Phone', key: 'phone', mute: true },
        { label: 'Last update', key: 'last', mute: true },
        { label: 'Jobs', key: 'jobs', num: true }
      ], rows: d.contacts_list,
      empty: { icon: 'groups', title: 'Nothing here yet', note: 'Customers you or your agent add will appear here.' }
    }), { what: 'your contacts' }) })}`;
  },

  async pipeline({ api }) {
    const res = await api.get('crm.pipeline');
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Pipeline',
      sub: 'Your jobs by stage, from first enquiry to paid.' })}
    ${block({ title: 'Stages', icon: 'view_kanban', body: liveBody(res, d => d.stages.length ? `
      <div class="grid grid--3">
        ${d.stages.map(s => `<div class="card" style="padding:16px">
          <div style="display:flex;align-items:center;gap:8px;margin-bottom:10px">
            <span class="pill pill--info">${esc(s.label)}</span>
          </div>
          <div style="font-family:var(--font-display);font-size:26px;font-weight:700;color:var(--primary)">${esc(s.count)}</div>
          <div style="font-size:12.5px;color:var(--outline);margin-top:5px">job${s.count === 1 ? '' : 's'}</div>
        </div>`).join('')}
      </div>` : nothing('jobs', 'Jobs appear here by stage once they are recorded.'), { what: 'your pipeline' }) })}`;
  },

  async jobs({ api }) {
    const [res, estRes] = await Promise.all([
      api.get('jobs.list'),
      api.get('estimates.list').catch(() => ({ ok: false }))
    ]);
    const estByJob = new Map();
    const quotesList = estRes && estRes.ok && Array.isArray(estRes.data?.quotes) ? estRes.data.quotes : [];
    for (const q of quotesList) {
      if (q && q.job_id && !estByJob.has(q.job_id)) estByJob.set(q.job_id, q);
    }
    return `
    ${pageHead({ eyebrow: 'Customers', title: 'Jobs & quotes',
      sub: 'Every job, who it is for, where, and what stage it is at.',
      actions: [{ label: 'Add a job', kind: 'primary', icon: 'add', create: 'job' },
        { label: 'Quotes & estimates', icon: 'request_quote', href: '#/quotes' }] })}
    ${block({ flush: true, body: liveBody(res, d => table({
      cols: [
        { label: 'Job', key: 'id', strong: true },
        { label: 'What', key: 'title' },
        { label: 'Customer', key: 'customer' },
        { label: 'Site', key: 'site', mute: true },
        { label: 'Quoted', num: true, html: true, get: r => {
          const linked = r.record_id ? estByJob.get(r.record_id) : null;
          if (linked) {
            return `<a class="quote-link" href="#/quotes/${encodeURIComponent(linked.id)}">${esc(linked.total !== null ? money(linked.total) : (linked.number || 'View quote'))}</a>`;
          }
          return r.quoted !== null && r.quoted !== undefined ? esc(money(r.quoted)) : '<span class="muted">—</span>';
        } },
        { label: 'Scheduled', key: 'when', mute: true },
        { label: 'Stage', html: true, get: r => pill(r.status, 'info') }
      ], rows: d.jobs,
      empty: { icon: 'construction', title: 'Nothing here yet', note: 'Jobs you or your agent record will appear here.' }
    }), { what: 'your jobs' }) })}`;
  }
};

/* ============================== PAYMENTS ============================== */
const statusPill = s =>
  s === 'paid' ? pill('Paid', 'ok')
  : s === 'overdue' ? pill('Overdue', 'bad')
  : s === 'sent' || s === 'partial' ? pill(s === 'partial' ? 'Part paid' : 'Awaiting payment', 'warn')
  : s === 'draft' ? pill('Draft', 'neutral')
  : s === 'void' ? pill('Void', 'neutral')
  : pill(s, 'neutral');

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
      sectionTile(api, sec, { label: 'Collected in the last 30 days', icon: 'payments',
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
          title: money(p.amount), meta: [p.method, p.when].filter(Boolean).join(' · '),
          side: pill('Received', 'ok') }))) : nothing('payments', 'No payments recorded yet.'),
          { what: 'your payments' }) })}
      ${block({ title: 'Payment links', icon: 'add_link',
        body: empty({ icon: 'add_link', title: 'No payment links created yet', note: 'Payment links you create to collect fixed amounts will appear here.' }) })}
    `, 'sidebar')}`;
  },

  async invoices({ api }) {
    const res = await api.get('payments.invoices');
    const inv = res.ok ? res.data.invoices : null;
    return `
    ${pageHead({ eyebrow: 'Payments', title: 'Invoices',
      sub: 'Every invoice you have sent, what is paid, and what is still out.',
      actions: [{ label: 'New invoice', kind: 'primary', icon: 'receipt_long', create: 'invoice' }] })}
    ${inv && inv.length ? filterbar([
      { label: 'All', count: inv.length },
      { label: 'Awaiting', count: inv.filter(i => i.status === 'sent' || i.status === 'partial').length },
      { label: 'Overdue', count: inv.filter(i => i.status === 'overdue').length },
      { label: 'Paid', count: inv.filter(i => i.status === 'paid').length }
    ]) : ''}
    ${block({ flush: true, body: liveBody(res, d => table({
      cols: [
        { label: 'Invoice', key: 'number', strong: true },
        { label: 'Customer', key: 'to' },
        { label: 'Notes', key: 'for', mute: true },
        { label: 'Amount', key: 'amount', num: true, html: true, get: r => money(r.amount) },
        { label: 'Status', html: true, get: r => statusPill(r.status) },
        { label: 'Due / paid', key: 'due', mute: true }
      ], rows: d.invoices,
      empty: { icon: 'receipt_long', title: 'Nothing here yet', note: 'Invoices you or your agent create will appear here.' }
    }), { what: 'your invoices' }) })}`;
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
          _cat: f.kind === 'image' ? 'Image' : f.kind === 'doc' ? 'Document' : 'Stored file',
          meta: [f.size_label, f.when !== '—' ? f.when : null].filter(Boolean).join(' · ') || 'Stored file'
        }))
      : [];
    const kitFiles = kit && kit.ok && kit.data
      ? [
          ...(kit.data.docs || []).map(f => ({ ...f, _cat: 'Document', meta: 'Document' })),
          ...(kit.data.other || []).map(f => ({ ...f, _cat: 'File', meta: 'File' })),
          ...(kit.data.logos || []).map(f => ({ ...f, _cat: 'Logo', meta: 'Logo' }))
        ]
      : [];
    const files = storedFiles.length ? storedFiles : kitFiles;
    const chatThreads = threadsRes && threadsRes.ok && Array.isArray(threadsRes.data?.threads) ? threadsRes.data.threads : [];
    return `
    ${pageHead({ eyebrow: 'Team', title: 'Your team',
      sub: sec && sec.state === 'live' ? sec.reason + '.' : 'Everyone on your crew, in one place.',
      actions: [{ label: 'Add a team member', kind: 'primary', icon: 'person_add', create: 'person' }] })}
    ${block({ title: 'Everyone', icon: 'diversity_3', flush: true, body: liveBody(res, d => d.roster.length
      ? d.roster.map(p => `<div class="row">
          <div class="tavatar tavatar--row">${esc(p.initials)}</div>
          <div class="row__main">
            <div class="row__title">${esc(p.name)}</div>
            <div class="row__meta">${esc([p.role, p.phone].filter(x => x && x !== '—').join(' · ') || '—')}</div>
          </div>
          <div class="row__side">${pill(p.status, p.status === 'Active' ? 'ok' : 'neutral')}</div>
        </div>`).join('')
      : empty({ icon: 'groups', title: 'No team members added yet', note: 'People you add to your team will appear here.' }), { what: 'your team' }) })}
    ${grid(`
      ${block({ title: 'Team chat', icon: 'forum', flush: chatThreads.length > 0,
        action: { label: 'Open chat', href: '#/team/chat' },
        body: chatThreads.length
          ? rows(chatThreads.slice(0, 5).map(th => ({
              icon: 'forum',
              title: th.title,
              meta: [th.last_sender, th.last_preview, th.last_when !== '—' ? th.last_when : null].filter(Boolean).join(' · '),
              side: pill(`${th.message_count} msg${th.message_count === 1 ? '' : 's'}`, 'info')
            })))
          : empty({ icon: 'forum', title: 'No messages yet', note: 'Crew updates and job conversations will appear here.' }) })}
      ${block({ title: 'Shared files', icon: 'folder_shared', flush: files.length > 0,
        action: { label: 'All files', href: '#/team/files' },
        body: files.length
          ? rows(files.slice(0, 6).map(f => ({
              icon: f._cat === 'Document' ? 'description' : f._cat === 'Image' ? 'image' : 'folder_shared',
              title: f.name || f.filename || 'Uploaded file',
              meta: f.meta || f._cat,
              side: pill(f._cat, 'info')
            })))
          : empty({ icon: 'folder_shared', title: 'No files uploaded yet', note: 'Photos, sign-offs, and documents uploaded for your business will appear here.' }) })}
    `)}`;
  },

  async chat({ api }) {
    const head = pageHead({ eyebrow: 'Team', title: 'Chat', sub: 'Recorded crew threads and job updates (read-only view).' });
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
    ${note('Read-only in Phase 1 — recorded crew messages appear here automatically. Direct replies from the Hub will arrive in Phase 2.')}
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
                side: pill(m.channel.toUpperCase(), 'neutral')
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
          icon: f._cat === 'Document' ? 'description' : 'folder_shared',
          title: f.name || f.filename || 'Uploaded file',
          meta: f._cat,
          side: f.url ? btn({ label: 'Open', small: true, href: f.url, target: '_blank' }) : pill(f._cat, 'info')
        }))) })}
      </div>`;
    }

    const storedBlock = block({
      title: 'Stored files',
      icon: 'folder_shared',
      flush: Boolean(storedRes.ok && storedRes.data && storedRes.data.files.length),
      body: liveBody(storedRes, d => d.files.length
        ? rows(d.files.map(f => ({
            icon: f.kind === 'doc' ? 'description' : f.kind === 'image' ? 'image' : f.kind === 'audio' ? 'graphic_eq' : f.kind === 'video' ? 'movie' : 'folder_shared',
            title: f.name,
            meta: [f.content_type, f.size_label, f.when !== '—' ? f.when : null, f.created_by ? `by ${f.created_by}` : null].filter(Boolean).join(' · '),
            side: f.url ? btn({ label: 'Open', small: true, href: f.url, target: '_blank' }) : pill(f.kind, 'info')
          })))
        : empty({ icon: 'folder_shared', title: 'No files uploaded yet', note: 'Photos, sign-offs, and documents stored for your business will appear here.' }),
        { what: 'your shared files', icon: 'folder_shared' })
    });

    const uploadsBlock = kitFiles.length
      ? block({
          title: 'Workspace uploads',
          icon: 'perm_media',
          flush: true,
          body: rows(kitFiles.map(f => ({
            icon: f._cat === 'Document' ? 'description' : 'folder_shared',
            title: f.name || f.filename || 'Uploaded file',
            meta: f._cat,
            side: f.url ? btn({ label: 'Open', small: true, href: f.url, target: '_blank' }) : pill(f._cat, 'info')
          })))
        })
      : '';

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
         kv('Website', d.website), kv('Google Business Profile', d.gbp_url), kv('Licence number', d.license_no)].join(''),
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
    const socialBlock = socChannels.length
      ? block({
          title: 'Linked social channels',
          icon: 'share',
          flush: true,
          action: { label: 'Open Social', href: '#/social' },
          body: rows(socChannels.map(ch => ({
            icon: 'share',
            title: ch.name || ch.platform || 'Social channel',
            meta: [ch.platform, ch.handle && ch.handle !== '—' ? ch.handle : null].filter(Boolean).join(' · ') || 'Social channel',
            side: pill(ch.connected ? 'Active' : 'Linked', ch.connected ? 'ok' : 'info')
          })))
        })
      : '';
    return `${pageHead({ eyebrow: 'Account', title: 'Connected apps', sub: 'Connect the accounts and tools you want synced with your JamBot Hub.' })}
    <div class="stack" style="display:flex;flex-direction:column;gap:14px">
      <div class="cc-grid">${connectorCards(ALL_CONNECTOR_IDS, connRes, false)}</div>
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
          side: pill('Always enforced', 'ok')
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
            meta: res.data.social.platforms_enabled.length ? res.data.social.platforms_enabled.join(', ') : 'None selected yet',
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
                  ? `Planned ceiling: $${res.data.ads.summary.monthly_budget_plan}/mo (never raised without your approval)`
                  : 'No monthly budget plan recorded yet',
                side: pill('Guarded', 'info') }
            ])
          : empty({ icon: 'ads_click', title: 'No advertising rules configured yet', note: 'Guardrail rules will appear here once recorded.' })
      }) : ''}
    </div>`;
  },
  async team({ api }) {
    const res = await api.get('team.roster');
    return `${pageHead({ eyebrow: 'Account', title: 'Staff & logins', sub: 'Everyone on your team in JamDash.' })}
    ${block({ flush: true, body: liveBody(res, d => d.roster.length
      ? table({
          cols: [
            { label: 'Person', key: 'name', strong: true },
            { label: 'Role', key: 'role' },
            { label: 'Phone', key: 'phone', mute: true },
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
        { label: 'Past requests', icon: 'assignment', href: '#/ask/requests' },
        { label: 'Open my agent', kind: 'primary', icon: 'auto_awesome', href: '/' }
      ] })}
    ${block({ body: `
      <form data-hub-ask-form data-hub-ask-view="ask.chat">
        <div style="display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap">
          <textarea name="text" rows="3" maxlength="2000" required
            placeholder="Ask anything, or tell your agent what you want done…"
            style="flex:1;min-width:240px;border:1px solid var(--outline-variant);border-radius:14px;
            padding:14px 16px;resize:vertical;background:rgba(255,255,255,.8);outline:none;
            font-size:15px;line-height:1.5"></textarea>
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
    return `${pageHead({ eyebrow: 'Ask', title: 'Requests', sub: 'Work you have asked your agent for from the Hub.',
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
    const head = pageHead({ eyebrow: 'Ask', title: 'History', sub: 'Recent conversations, saved transcripts, and Hub requests.' });
    const isNotBuiltYet = !res.ok && (res.status === 404 || res.kind === 'not_connected');
    if (isNotBuiltYet) {
      return `${head}
      ${block({ body: empty({ icon: 'forum', title: 'No past conversations archived here yet',
        note: 'Your agent keeps your conversation history — check Ask › Requests for recent asks.' }) })}`;
    }
    const d = res.ok ? res.data : null;
    const chTone = ch => (ch === 'request' ? 'info' : ch === 'transcript' ? 'ok' : 'neutral');
    return `${head}
    <div data-ask-history="live">
      ${d && d.total > 0 ? filterbar([
        { label: 'All', count: d.total },
        { label: 'Chat', count: d.counts.chat },
        { label: 'Transcripts', count: d.counts.transcript },
        { label: 'Requests', count: d.counts.request }
      ]) : ''}
      ${d && d.capped ? note('Showing your 50 newest redacted entries.') : ''}
      ${block({ flush: Boolean(d && d.items.length), body: liveBody(res, data => data.items.length
        ? table({
            cols: [
              { label: 'When', key: 'when', mute: true },
              { label: 'Channel', html: true, get: r => pill(r.channel_label, chTone(r.channel)) },
              { label: 'Topic', key: 'title', strong: true },
              { label: 'Summary', key: 'preview', mute: true }
            ],
            rows: data.items
          })
        : empty({ icon: 'forum', title: 'No conversation history yet',
            note: 'Conversations, saved transcripts, and requests you send from the Hub will appear here.' }),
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
    const lowTile = st && st.trackedCount > 0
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
        link: { href: '#/inventory/products', label: 'Products' } }),
      sectionTile(api, sec, { label: 'Stock moves in 30 days', icon: 'swap_vert', value: c.stock_moves_30d }),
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
            { label: 'Last move', key: 'last_move_date', mute: true, get: r => r.last_move_date || '—' }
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
            { label: 'Date', key: 'date', strong: true },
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

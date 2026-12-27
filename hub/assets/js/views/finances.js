/* FINANCES — revenue & P&L, invoices, expenses, vendors, tax & compliance.
   Live mode reads tenant-scoped /api/biz/v1/payment, /cost_entry and /invoice
   records with honest empty states when zero records exist (never fake $0 green).
   Accounting/POS sync (QuickBooks/Xero) remains an optional connector card.
   Distinct from Account > Billing, which is JamBot's own subscription billing. */

import { pageHead, tiles, block, empty, icon, table, pill, note, liveBody, failed, partFailed, esc } from '../ui.js';
import { connectorCard, resolveConnectorState } from '../connector-card.js';
import { usd, withBalances, invoiceCell, owedCell, invoiceState, checkNote, checkAmounts } from '../money.js';
import { zoneNote } from '../dates.js';
import { remember, rowAttr } from '../record-sheets.js';
import { showPhone } from '../detail-sheet.js';

// a figure with something unreadable in it is withheld: the word, never $0 or a short total
const shown = n => (n === null ? 'Check' : usd(n));
const tileFor = (api, value, props, unreadable, extra) => (value === null && unreadable
  ? api.unknownMetric(props.label, { note: checkAmounts(unreadable) }, extra)
  : api.metric({ ...props, value, display: usd(value) }));
const zoneLine = () => (zoneNote() ? note(zoneNote(), 'info') : '');

async function accountingCard(api) {
  const connRes = api && api.isLive && typeof api.connectorStates === 'function'
    ? await api.connectorStates()
    : { ok: true, byId: { accounting: { id: 'accounting', connected: false } } };
  return connectorCard('accounting', resolveConnectorState(connRes, 'accounting', false));
}

export async function overview({ api }) {
  const head = pageHead({ eyebrow: 'Finances', title: 'Your money, in one place',
    sub: 'Revenue, expenses, profit and cash position for your business.' });

  if (!api || !api.isLive) {
    return `
    ${head}
    ${tiles([
      api.unknownMetric('Revenue this month', { note: 'No payments recorded yet' }, { icon: 'payments' }),
      api.unknownMetric('Expenses this month', { note: 'No expenses recorded yet' }, { icon: 'receipt_long' }),
      api.unknownMetric('Net profit', { note: 'No entries recorded yet' }, { icon: 'trending_up' }),
      api.unknownMetric('Cash position', { note: 'No bank feed connected yet' }, { icon: 'account_balance_wallet' })
    ])}
    ${block({ title: 'Recent transactions', icon: 'receipt', body:
      empty({ icon: 'receipt', title: 'No transactions recorded yet', note: 'Payments and expenses recorded for your business will appear here.' }) })}`;
  }

  const [res, bal] = await Promise.all([api.get('finance.overview'), api.get('money.balances')]);
  const d = res.ok ? res.data : null;
  const b = bal.ok ? bal.data : null;
  const toInvoices = { href: '#/payments/invoices', label: 'Invoices' };
  // What is still owed is the server's figure, the same one Home and Payments show.
  const awaiting = !d ? null
    : !d.has_invoices
      ? api.unknownMetric('Awaiting invoice payment', { note: 'No invoices recorded yet' }, { icon: 'account_balance_wallet', link: toInvoices })
    : !b
      ? api.unknownMetric('Awaiting invoice payment', bal, { icon: 'account_balance_wallet', link: toInvoices })
    : b.review > 0 || b.unpaid === null
      ? api.unknownMetric('Awaiting invoice payment', { note: checkNote(b.review) }, { icon: 'account_balance_wallet', link: toInvoices })
      : api.metric({ value: b.unpaid, display: usd(b.unpaid), state: 'info', icon: 'account_balance_wallet',
          label: 'Awaiting invoice payment', note: `${b.unpaid_count} unpaid invoice${b.unpaid_count === 1 ? '' : 's'}`, link: toInvoices });

  const tileList = d ? [
    d.has_payments
      ? tileFor(api, d.revenue_mtd, { state: 'ok',
          icon: 'payments', label: `Revenue in ${d.month_label}`, note: `${d.counts.month_payments} payment${d.counts.month_payments === 1 ? '' : 's'} received that month` }, d.counts.unreadable, { icon: 'payments' })
      : api.unknownMetric('Revenue this month', { note: 'No payments recorded yet' }, { icon: 'payments' }),
    d.has_expenses
      ? tileFor(api, d.expenses_mtd, { state: 'ok',
          icon: 'receipt_long', label: `Expenses in ${d.month_label}`, note: `${d.counts.month_expenses} expense${d.counts.month_expenses === 1 ? '' : 's'} that month`,
          link: { href: '#/finances/expenses', label: 'See all' } }, d.counts.unreadable, { icon: 'receipt_long' })
      : api.unknownMetric('Expenses this month', { note: 'No expenses recorded yet' }, { icon: 'receipt_long' }),
    d.has_data
      ? tileFor(api, d.net_mtd, { state: d.net_mtd >= 0 ? 'ok' : 'warn',
          icon: 'trending_up', label: `Net in ${d.month_label}`, note: 'Recorded payments minus expenses',
          link: { href: '#/finances/pnl', label: 'By month' } }, d.counts.unreadable, { icon: 'trending_up' })
      : api.unknownMetric('Net profit', { note: 'No entries recorded yet' }, { icon: 'trending_up' }),
    awaiting
  ] : [
    api.unknownMetric('Revenue this month', res, { icon: 'payments' }),
    api.unknownMetric('Expenses this month', res, { icon: 'receipt_long' }),
    api.unknownMetric('Net profit', res, { icon: 'trending_up' }),
    api.unknownMetric('Cash position', res, { icon: 'account_balance_wallet' })
  ];

  return `
  ${head}
  <div data-finances-overview="live">
    ${zoneLine()}
    ${tiles(tileList)}
    ${block({ title: 'Recent transactions', icon: 'receipt', flush: Boolean(d && d.transactions.length),
      body: liveBody(res, data => data.transactions.length
        ? table({
            cols: [
              { label: 'Date', key: 'when', mute: true },
              { label: 'Description', key: 'title', strong: true },
              { label: 'Category', html: true, get: r => pill(r.category, r.kind === 'payment' ? 'ok' : 'neutral') },
              { label: 'Amount', num: true, html: true, get: r =>
                `<span style="font-weight:650;color:${r.signed >= 0 && r.amount !== null ? 'var(--ok)' : 'var(--ink)'}">${esc(r.amount === null ? 'Check' : r.signed >= 0 ? `+${usd(r.amount)}` : usd(-r.amount))}</span>` }
            ],
            rows: data.transactions
          })
        : empty({ icon: 'receipt', title: 'No transactions recorded yet', note: 'Payments and expenses recorded for your business will appear here.' }),
        { what: 'your transactions', icon: 'receipt' }) })}
  </div>`;
}

export async function pnl({ api } = {}) {
  const head = pageHead({ eyebrow: 'Finances', title: 'Profit by month',
    sub: 'What came in, what went out, and what you kept — month by month.' });
  const card = await accountingCard(api);

  if (!api || !api.isLive) {
    return `${head}${card}`;
  }

  const res = await api.get('finance.pnl');
  const d = res.ok ? res.data : null;
  return `
  ${head}
  <div data-finances-pnl="live">
    ${d && d.unreadable ? note(checkAmounts(d.unreadable), 'warn') : ''}
    ${d && d.has_data ? note('Worked out from the payments and expenses recorded here.') : ''}
    ${block({ title: 'Monthly summary', icon: 'trending_up', flush: Boolean(d && d.months.length),
      body: liveBody(res, data => data.months.length
        ? table({
            cols: [
              { label: 'Month', key: 'month_label', strong: true },
              { label: 'Revenue', num: true, get: r => shown(r.revenue) },
              { label: 'Expenses', num: true, get: r => shown(r.expenses) },
              { label: 'Net', num: true, html: true, get: r =>
                `<span style="font-weight:650;color:${r.net === null ? 'var(--ink)' : r.net >= 0 ? 'var(--ok)' : 'var(--bad)'}">${esc(shown(r.net))}</span>` },
              { label: 'Entries', key: 'entries', num: true, mute: true }
            ],
            rows: data.months
          })
        : empty({ icon: 'trending_up', title: 'No financial entries recorded yet',
            note: 'Monthly revenue, expenses and net profit will calculate automatically once payments or expenses are recorded.' }),
        { what: 'your profit by month', icon: 'trending_up' }) })}
    ${card}
  </div>`;
}

const invStatusPill = s => pill(...invoiceState(s));

export async function invoices({ api } = {}) {
  const live = Boolean(api && (api.MODE === 'live' || api.isLive));
  const head = pageHead({
    eyebrow: 'Finances',
    title: 'Invoices',
    sub: 'Every invoice you have sent, what is paid, and what is still awaiting payment.',
    actions: [{ label: 'Payments › Invoices', icon: 'payments', href: '#/payments/invoices' }]
  });
  const res = api ? await api.get('payments.invoices') : { ok: false, kind: 'not_connected' };
  const notReady = !res || (!res.ok && (res.status === 404 || res.kind === 'not_connected'));
  if (!live && (!res || !res.ok)) {
    return `${head}${block({ body: empty({ icon: 'receipt_long', title: 'No invoices recorded yet',
      note: 'Invoices you or your agent create will appear here and under Payments › Invoices.' }) })}`;
  }
  if (notReady) {
    return `${head}<div data-finances-invoices="live">${block({ body: empty({
      icon: 'receipt_long',
      title: 'No invoices recorded yet',
      note: 'Invoices you or your agent create will appear here.'
    }) })}</div>`;
  }
  const bal = res.ok && live ? await api.get('money.balances') : null;
  const lost = Boolean(failed(bal));
  const invList = res.ok && Array.isArray(res.data?.invoices)
    ? (live ? withBalances(res.data.invoices, bal?.ok ? bal.data : null, { lost }) : res.data.invoices) : [];
  return `${head}
  <div data-finances-invoices="live">
    ${lost && invList.length ? partFailed('what is still owed', bal) : ''}
    ${live ? zoneLine() : ''}
    ${block({
      title: 'Recorded invoices',
      icon: 'receipt_long',
      flush: invList.length > 0,
      action: { label: 'Payments › Invoices', href: '#/payments/invoices' },
      body: liveBody(res, () => invList.length
        ? (remember('invoice', invList), table({
            cols: [
              { label: 'Invoice', strong: true, html: true, card: 'line', get: live ? invoiceCell : r => esc(r.number) },
              { label: 'Customer', card: 'who', html: true,
                get: r => `<button type="button" class="rowopen" data-open-row>${esc(r.to !== '—' ? r.to : `Invoice ${r.number}`)}</button>` },
              ...(live ? [{ label: 'Still owed', num: true, html: true, get: owedCell }] : []),
              { label: 'Notes', key: 'for', mute: true, card: 'what' },
              { label: 'Amount', num: true, get: r => (r.amount_bad ? 'Check' : usd(r.amount)) },
              { label: 'Status', html: true, get: r => invStatusPill(r.status) },
              { label: 'Due / paid', key: 'due', mute: true, card: 'line' }
            ],
            rows: invList, rowAttrs: r => rowAttr('invoice', r.record_id)
          }))
        : empty({
            icon: 'receipt_long',
            title: 'No invoices recorded yet',
            note: 'Invoices you or your agent create will appear here.'
          }),
        { what: 'your invoices', icon: 'receipt_long' })
    })}
  </div>`;
}

export async function expenses({ api } = {}) {
  const head = pageHead({ eyebrow: 'Finances', title: 'Expenses',
    sub: 'Everything spent running the business, by category and job.' });
  const card = await accountingCard(api);

  if (!api || !api.isLive) {
    return `${head}${card}`;
  }

  const res = await api.get('finance.expenses');
  const d = res.ok ? res.data : null;

  return `
  ${head}
  <div data-finances-expenses="live">
    ${d && d.unreadable ? note(checkAmounts(d.unreadable), 'warn') : ''}
    ${d && d.has_data ? tiles([
      tileFor(api, d.mtd, { state: 'ok', icon: 'receipt_long', label: `Spent in ${d.month_label}` }, d.unreadable, { icon: 'receipt_long' }),
      tileFor(api, d.total, { state: 'ok', icon: 'payments', label: 'Total recorded', note: `${d.count} entries` }, d.unreadable, { icon: 'payments' }),
      ...(d.categories[0] && d.categories[0].amount !== null ? [api.metric({ value: d.categories[0].amount, display: usd(d.categories[0].amount), state: 'info', icon: 'category', label: `Top category: ${d.categories[0].label}` })] : [])
    ]) : ''}
    ${block({ title: 'Recorded expenses', icon: 'receipt_long', flush: Boolean(d && d.expenses.length),
      body: liveBody(res, data => data.expenses.length
        ? table({
            cols: [
              { label: 'Date', key: 'when', mute: true },
              { label: 'Description', key: 'description', strong: true },
              { label: 'Category', html: true, get: r => pill(r.kind_label, 'neutral') },
              { label: 'Qty', num: true, mute: true, get: r => r.qty !== null ? `${r.qty}${r.unit ? ` ${r.unit}` : ''}` : '—' },
              { label: 'Amount', num: true, get: r => shown(r.amount) }
            ],
            rows: data.expenses
          })
        : empty({ icon: 'receipt_long', title: 'No expenses recorded yet',
            note: 'Material, labor, fuel, equipment and subcontractor costs recorded for your jobs will appear here.' }),
        { what: 'your expenses', icon: 'receipt_long' }) })}
    ${card}
  </div>`;
}

export async function vendors({ api } = {}) {
  const live = Boolean(api && api.isLive);
  const head = pageHead({ eyebrow: 'Finances', title: 'Vendors',
    sub: 'Everyone you buy from — suppliers, vendors and contact details.',
    actions: [{ label: 'Add a vendor', kind: 'primary', icon: 'add_business', create: 'vendor' }] });
  if (!live) {
    return `${head}
    ${block({ body: empty({ icon: 'store', title: 'No vendors added yet',
      note: 'Your supplier list, payment terms, and open bills will appear here once added.' }) })}`;
  }
  const res = await api.get('finance.vendors');
  const d = res.ok ? res.data : null;
  return `
  ${head}
  <div data-finances-vendors="live">
    ${d && d.has_data ? tiles([
      api.metric({ value: d.count, display: String(d.count), state: 'ok', icon: 'store', label: 'Vendors & suppliers' }),
      api.metric({ value: d.suppliers_count, display: String(d.suppliers_count), state: 'info', icon: 'local_shipping', label: 'Suppliers' }),
      api.metric({ value: d.vendors_count, display: String(d.vendors_count), state: 'info', icon: 'storefront', label: 'Vendors' })
    ]) : ''}
    ${block({ title: 'Suppliers & vendors', icon: 'store', flush: Boolean(d && d.vendors.length),
      body: liveBody(res, data => data.vendors.length
        ? table({
            cols: [
              { label: 'Name', key: 'name', strong: true },
              { label: 'Company', key: 'company' },
              { label: 'Type', html: true, get: r => pill(r.type_label, r.type === 'vendor' ? 'ok' : 'info') },
              { label: 'Phone', mute: true, get: r => showPhone(r.phone) },
              { label: 'Email', key: 'email', mute: true },
              { label: 'Updated', key: 'updated', mute: true }
            ],
            rows: data.vendors
          })
        : empty({ icon: 'store', title: 'No vendors or suppliers recorded yet',
            note: 'Contacts tagged as vendor or supplier via your agent will appear here.' }),
        { what: 'your vendors', icon: 'store' }) })}
  </div>`;
}

const taxStatusPill = s =>
  s === 'paid' || s === 'filed' ? pill(s === 'paid' ? 'Paid' : 'Filed', 'ok')
  : s === 'overdue' ? pill('Overdue', 'bad')
  : s === 'draft' ? pill('Draft', 'neutral')
  : pill('Upcoming', 'info');

export async function tax({ api } = {}) {
  const live = Boolean(api && api.isLive);
  const head = pageHead({ eyebrow: 'Finances', title: 'Tax & compliance',
    sub: 'Recorded sales tax totals and filing deadline reminders.' });
  const trackingBanner = note('Tracking only — JamDash summarizes your recorded tax totals and filing reminders, and never files or pays anything on its own.');
  if (!live) {
    return `
    ${head}
    ${trackingBanner}
    ${block({ body: empty({ icon: 'account_balance', title: 'No tax filings recorded yet',
      note: 'Sales tax totals and upcoming filing deadlines will appear here once recorded. This never files or pays anything on its own.' }) })}`;
  }

  const res = await api.get('finance.tax');
  const notReady = !res.ok && (res.status === 404 || res.kind === 'not_connected');
  if (notReady) {
    return `
    ${head}
    ${trackingBanner}
    <div data-finances-tax="live">
      ${tiles([
        api.unknownMetric('Sales tax collected', { note: 'No invoice tax recorded yet' }, { icon: 'receipt_long' }),
        api.unknownMetric('Tax paid on expenses', { note: 'No expense tax recorded yet' }, { icon: 'shopping_bag' }),
        api.unknownMetric('Upcoming filings', { note: 'No tax filings recorded yet' }, { icon: 'event' })
      ])}
      ${block({ title: 'Filing deadlines', icon: 'account_balance', body:
        empty({ icon: 'account_balance', title: 'No tax filings recorded yet',
          note: 'Sales tax totals and upcoming filing deadlines will appear here once recorded.' }) })}
    </div>`;
  }

  const d = res.ok ? res.data : null;
  return `
  ${head}
  ${trackingBanner}
  <div data-finances-tax="live">
    ${d ? tiles([
      d.tax_collected !== null
        ? api.metric({ value: d.tax_collected, display: usd(d.tax_collected), state: 'ok', icon: 'receipt_long',
            label: 'Sales tax collected', note: `From ${d.tax_collected_count} paid invoice${d.tax_collected_count === 1 ? '' : 's'}` })
        : api.unknownMetric('Sales tax collected', { note: d.review ? checkNote(d.review)
            : d.unreadable_collected ? checkAmounts(d.unreadable_collected) : 'No tax on a paid invoice yet' }, { icon: 'receipt_long' }),
      d.tax_paid !== null
        ? api.metric({ value: d.tax_paid, display: usd(d.tax_paid), state: 'info', icon: 'shopping_bag',
            label: 'Tax paid on expenses', note: `Across ${d.tax_paid_count} expense${d.tax_paid_count === 1 ? '' : 's'}` })
        : api.unknownMetric('Tax paid on expenses', { note: d.unreadable_paid ? checkAmounts(d.unreadable_paid)
            : 'No expense tax recorded yet' }, { icon: 'shopping_bag' }),
      d.filings.length > 0
        ? api.metric({ value: d.upcoming_count + d.overdue_count, display: String(d.upcoming_count + d.overdue_count),
            state: d.overdue_count > 0 ? 'bad' : d.upcoming_count > 0 ? 'warn' : 'ok',
            icon: 'event', label: 'Open filings',
            note: d.overdue_count > 0 ? `${d.overdue_count} overdue · ${d.filed_count} filed` : `${d.filed_count} filed or paid` })
        : api.unknownMetric('Open filings', { note: 'No tax filings recorded yet' }, { icon: 'event' })
    ]) : ''}
    ${block({ title: 'Filing deadlines', icon: 'account_balance', flush: Boolean(d && d.filings.length),
      body: liveBody(res, data => data.filings.length
        ? table({
            cols: [
              { label: 'Period', key: 'period', strong: true },
              { label: 'Jurisdiction', key: 'jurisdiction' },
              { label: 'Due date', key: 'due_on', mute: true },
              { label: 'Amount due', num: true, get: r => (r.amount_bad ? 'Check' : r.amount_due === null ? '—' : usd(r.amount_due)) },
              { label: 'Status', html: true, get: r => taxStatusPill(r.status) },
              { label: 'Notes', key: 'notes', mute: true }
            ],
            rows: data.filings
          })
        : empty({ icon: 'account_balance', title: 'No tax filings recorded yet',
            note: 'Upcoming filing deadlines and recorded periods will appear here. Tracking only — never files or pays on its own.' }),
        { what: 'your tax filings', icon: 'account_balance' }) })}
  </div>`;
}

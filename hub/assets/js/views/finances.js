/* FINANCES — revenue & P&L, invoices, expenses, vendors, tax & compliance.
   Nothing here has a backing system yet (no accounting/POS integration, no
   client-side invoicing). Drawn as the target design, labelled honestly,
   same treatment Content > Calendar gets for the same reason. Distinct from
   Account > Billing, which is JamBot's own subscription billing OF the
   client, not the client's own books. */

import { pageHead, tiles, block, empty, icon } from '../ui.js';
import { connectorCard, resolveConnectorState } from '../connector-card.js';

async function accountingCard(api) {
  const connRes = api && api.isLive && typeof api.connectorStates === 'function'
    ? await api.connectorStates()
    : { ok: true, byId: { accounting: { id: 'accounting', connected: false } } };
  return connectorCard('accounting', resolveConnectorState(connRes, 'accounting', false));
}

export async function overview({ api }) {
  return `
  ${pageHead({ eyebrow: 'Finances', title: 'Your money, in one place',
    sub: 'Revenue, expenses, profit and cash position for your business.' })}
  ${tiles([
    api.unknownMetric('Revenue this month', { note: 'No payments recorded yet' }, { icon: 'payments' }),
    api.unknownMetric('Expenses this month', { note: 'No expenses recorded yet' }, { icon: 'receipt_long' }),
    api.unknownMetric('Net profit', { note: 'No entries recorded yet' }, { icon: 'trending_up' }),
    api.unknownMetric('Cash position', { note: 'No entries recorded yet' }, { icon: 'account_balance_wallet' })
  ])}
  ${block({ title: 'Recent transactions', icon: 'receipt', body:
    empty({ icon: 'receipt', title: 'No transactions recorded yet', note: 'Payments and expenses recorded for your business will appear here.' }) })}`;
}

export async function pnl({ api } = {}) {
  return `
  ${pageHead({ eyebrow: 'Finances', title: 'Revenue & P&L',
    sub: 'What came in, what went out, and what you kept — month by month.' })}
  ${await accountingCard(api)}`;
}

export async function invoices({ api } = {}) {
  const live = api?.MODE === 'live' || api?.isLive;
  return `
  ${pageHead({ eyebrow: 'Finances', title: 'Invoices',
    sub: 'Send invoices, track who has paid, and chase who hasn’t.',
    actions: live ? [] : [{ label: 'New invoice', kind: 'primary', icon: 'add' }] })}
  ${block({ body: `${empty({ icon: 'receipt_long', title: 'Your invoices live under Payments',
          note: 'Send, track and get paid from Payments › Invoices.' })}
       <div style="text-align:center;padding-bottom:4px">
         <a href="#/payments/invoices" class="btn btn--primary">${icon('open_in_new')}Open Payments › Invoices</a>
       </div>` })}`;
}

export async function expenses({ api } = {}) {
  return `
  ${pageHead({ eyebrow: 'Finances', title: 'Expenses',
    sub: 'Everything spent running the business, categorised automatically.' })}
  ${await accountingCard(api)}`;
}

export async function vendors() {
  return `
  ${pageHead({ eyebrow: 'Finances', title: 'Vendors',
    sub: 'Everyone you buy from — contact details, terms, and what you owe.',
    actions: [{ label: 'Add a vendor', icon: 'add_business' }] })}
  ${block({ body: empty({ icon: 'store', title: 'No vendors added yet',
    note: 'Your supplier list, payment terms, and open bills will appear here once added.' }) })}`;
}

export async function tax() {
  return `
  ${pageHead({ eyebrow: 'Finances', title: 'Tax & compliance',
    sub: 'Sales tax collected, filing deadlines, and what’s due.' })}
  ${block({ body: empty({ icon: 'account_balance', title: 'No tax filings recorded yet',
    note: 'Sales tax totals and upcoming filing deadlines will appear here once recorded. This never files or pays anything on its own.' }) })}`;
}

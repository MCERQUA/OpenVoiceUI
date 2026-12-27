/* Money and quote rules the pages share, each written once: how a dollar figure reads, what is still owed on a
   row (the server's figure, never worked out again here), which quote a job shows, and what an owner can do
   to an invoice or a quote. The buttons carry data-mark; create.js does the work. */
import { dayLabel } from './dates.js';

const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/** $1,000 or $1,234.50: cents only when there are some. Unknown -> '—', never "$0" or "$NaN". */
export function usd(n) {
  if (n === null || n === undefined || n === '' || typeof n === 'boolean' || !Number.isFinite(Number(n))) return '—';
  const v = Number(n);
  const cents = Math.abs(v - Math.round(v)) > 0.004 ? 2 : 0;
  return `${v < 0 ? '-' : ''}$${Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: cents, maximumFractionDigits: 2 })}`;
}

/* Money however it was stored: a number, or money written as text ("1500", "1,500.00", "$1,500"), under the
   names older records used. The same rule and names as the server (services/biz/rules.py). */
const MONEY_TEXT = /^\s*(-)?\s*\$?\s*(-)?((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*$/;
const AMOUNT_NAMES = ['amount', 'total', 'total_amount'];
const CENT_NAMES = ['amount_cents', 'total_cents'];
export const CANCELLED = new Set(['void', 'voided', 'cancelled', 'canceled']);
export function parseMoney(v) {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  if (typeof v !== 'string') return null;
  const m = MONEY_TEXT.exec(v);
  if (!m || (m[1] && m[2])) return null;
  return Number(m[3].replace(/,/g, '')) * (m[1] || m[2] ? -1 : 1);
}
/** {value, bad}: bad = something is written there that cannot be read, which is "check", never $0.
    kind 'estimate' reads 'total' first. */
export function readAmount(d, kind) {
  const names = kind === 'estimate' ? ['total', 'total_amount', 'amount'] : AMOUNT_NAMES;
  for (const [keys, scale] of [[names, 1], [CENT_NAMES, 100]]) {
    for (const k of keys) {
      const v = d?.[k];
      if (v === undefined || v === null || v === '') continue;
      const n = parseMoney(v);
      return n === null ? { value: null, bad: true } : { value: Math.round(n * 100 / scale) / 100, bad: false };
    }
  }
  return { value: null, bad: false };
}
/** How they paid: the stored word and the owner's. */
export const PAY_METHODS = [['cash', 'Cash'], ['check', 'Check'], ['card', 'Card'], ['ach', 'Bank transfer'],
  ['financing', 'Financing'], ['other', 'Other']];
export function payWord(method) {
  const m = String(method ?? '').trim();
  const known = PAY_METHODS.find(([k]) => k === m.toLowerCase());
  return known ? known[1] : m ? m.charAt(0).toUpperCase() + m.slice(1).replace(/_/g, ' ') : '';
}
export const checkAmounts = n => `Check ${n} amount${n === 1 ? '' : 's'} that cannot be read`;

/** Invoice rows + GET /money/balances (the adapter's data, or null when there is none). lost = the read failed: the page
    says that once, above the list, and the cells stay blank. */
export function withBalances(invoices, balances, { money = usd, lost = false } = {}) {
  return invoices.map(inv => {
    const b = balances?.invoices?.[inv.id] || null;
    const stored = inv.stored_status;
    if (!b) return { ...inv, owed_label: CANCELLED.has(stored) || lost ? '—' : 'Not worked out' };
    // 'shown' is the server's word for it: nothing owed and no doubt is paid, whatever status is stored.
    const status = ['paid', 'void', 'check'].includes(b.shown) ? b.shown
      : b.overdue ? 'overdue'
      : stored === 'overdue' ? 'sent'
      : (stored || 'unrecorded');
    const owed_label = status === 'draft' || status === 'void' ? '—'
      : b.check ? 'Check the balance'
      : money(b.owed);
    const due = status === 'void' || status === 'check' ? '—'
      : status !== 'paid' ? inv.due
      : b.paid_on ? `Paid ${dayLabel(b.paid_on)}`
      : stored === 'paid' ? inv.due : 'Paid';
    return { ...inv, status, owed_label, due };
  });
}

/** An invoice's state in an owner's words, [label, tone]: the same on every page and in the sheet a tap opens. */
const INVOICE_STATES = { paid: ['Paid', 'ok'], overdue: ['Overdue', 'bad'], sent: ['Awaiting payment', 'warn'],
  partial: ['Part paid', 'warn'], draft: ['Draft', 'neutral'], void: ['Void', 'neutral'], check: ['Check', 'warn'] };
export const invoiceState = s => INVOICE_STATES[s] || (!s || s === 'unrecorded' ? ['Status not recorded', 'neutral']
  : [String(s).charAt(0).toUpperCase() + String(s).slice(1).replace(/_/g, ' '), 'neutral']);

/** The line under the Finances tile and anywhere else a total is withheld. */
export const checkNote = n => `Check the balance on ${n} invoice${n === 1 ? '' : 's'}`;

/* Which quote a job shows: the accepted one, else the one the customer has, else an expired one, else a draft.
   A declined or replaced price is never shown as the job's price. */
const QUOTE_RANK = { accepted: 0, sent: 1, issued: 1, expired: 2, unrecorded: 3, draft: 4 };
export function quoteForJob(quotes) {
  let best = null;
  for (const q of quotes) {
    if (q.status in QUOTE_RANK && (!best || QUOTE_RANK[q.status] < QUOTE_RANK[best.status])) best = q;
  }
  return best;
}
export function quotesByJob(quotes) {
  const all = new Map();
  for (const q of quotes) {
    if (!q?.job_id) continue;
    if (!all.has(q.job_id)) all.set(q.job_id, []);
    all.get(q.job_id).push(q);
  }
  const out = new Map();
  for (const [job, list] of all) {
    const q = quoteForJob(list);
    if (q) out.set(job, q);
  }
  return out;
}
/** The word beside a job's price when it is not a live or accepted quote. */
export const quoteMark = q => (q.status === 'expired' ? 'expired' : q.status === 'draft' ? 'not sent' : '');

const markButton = (mark, coll, rec, label, name, extra = '') =>
  `<button type="button" class="btn btn--ghost btn--sm" data-mark="${mark}" data-coll="${coll}" data-id="${esc(rec.id)}" data-ver="${esc(rec.version ?? '')}" data-name="${esc(name)}"${extra} aria-label="${esc(`${label}: ${name}`)}">${esc(label)}</button>`;

const actionRow = buttons => (buttons.length
  ? `<div data-row-actions style="display:flex;flex-wrap:wrap;gap:8px;margin-top:6px;white-space:normal">${buttons.join('')}</div>`
  : '');

export function invoiceActions(inv) {
  if (!inv.id || inv.version === null || inv.version === undefined) return '';
  const s = inv.stored_status;
  if (s === 'paid' || CANCELLED.has(s) || inv.status === 'paid' || inv.status === 'void') return '';
  const name = inv.number && inv.number !== '—' ? `invoice ${inv.number}` : 'this invoice';
  const out = [];
  if (s === 'draft' || !s) out.push(markButton('sent', 'invoice', inv, 'Mark as sent', name, inv.issued ? '' : ' data-stamp="1"'));
  out.push(markButton('paid', 'invoice', inv, 'Mark as paid', name));
  return actionRow(out);
}

/* The two columns every invoice list starts with. On a phone's card nothing stands above a figure to name it, so there
   the words come with it: "Invoice INV-7", "$1,000 owed". */
const phoneWord = w => `<span class="only-phone">${w}</span>`;
const oneLine = s => (String(s).length <= 17 ? `<span class="nowrap">${esc(s)}</span>` : esc(s));   // "INV-1040" is not cut at its dash
export const invoiceCell = r => (r.number && r.number !== '—' ? phoneWord('Invoice ') + oneLine(r.number) : '—') + invoiceActions(r);
export const owedCell = r => esc(r.owed_label) + (/\d$/.test(r.owed_label || '') ? phoneWord(' owed') : '');

export function quoteActions(q) {
  if (!q.id || q.version === null || q.version === undefined) return '';
  const name = q.title || 'this quote';
  const can = {
    draft: ['sent', 'accepted', 'declined'], unrecorded: ['sent', 'accepted', 'declined'],
    sent: ['accepted', 'declined'], issued: ['accepted', 'declined'], expired: ['accepted', 'declined'],
    accepted: ['declined'], declined: ['accepted']
  }[q.status] || [];
  const words = { sent: 'Mark as sent', accepted: 'Accepted', declined: 'Declined' };
  return actionRow(can.map(m => markButton(m, 'estimate', q, words[m], name)));
}

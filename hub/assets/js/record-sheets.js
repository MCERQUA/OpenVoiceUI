/* ==========================================================================
   record-sheets.js — tap a lead, contact, job or invoice and see the whole thing in the shared panel
   (detail-sheet.js). A view hands over the rows it drew (in memory only) and puts data-detail="<kind>:<id>" on
   each row. Contacts, jobs and invoices are then read one record at a time (api.recordFile) for the phone, the
   address, the last job and what is owed. A part that could not be read says so; it is never shown as empty.
   ========================================================================== */
import * as api from './api.js';
import { detailSheet, telHref, smsHref, mailHref, mapHref, showPhone, sayPhone } from './detail-sheet.js';
import { outcomeButtons } from './ui.js';
import { dayLabel, waitedFor } from './dates.js';
import { usd, invoiceState, CANCELLED, checkNote } from './money.js';

const BOOK = { lead: new Map(), contact: new Map(), job: new Map(), invoice: new Map() };

/** Keep the rows of one kind so a tap can open them. `key` is the id field (leads: id, the rest: record_id). */
export function remember(kind, list, { add = false } = {}) {
  if (!add) BOOK[kind].clear();
  for (const row of list || []) {
    const id = kind === 'lead' ? row.id : row.record_id;
    if (id !== null && id !== undefined) BOOK[kind].set(String(id), row);
  }
}
export const rowAttr = (kind, id) => (id === null || id === undefined ? '' : ` data-detail="${kind}:${encodeURIComponent(String(id))}"`);

const day = v => dayLabel(v).replace('—', '');
const cap = s => s.charAt(0).toUpperCase() + s.slice(1);

/** What an owner can answer about a lead, as the card and the panel say it. */
export const ANSWER = { booked: { label: 'Booked', tone: 'ok' }, junk: { label: 'Junk', tone: 'neutral' },
  no_answer: { label: 'No answer', tone: 'warn' } };
const leadHead = l => [waiting(l), ANSWER[l.outcome]?.label || l.stage].filter(Boolean).join(' · ');

/** How long a lead has been waiting for an answer: new and not marked = still waiting. */
export function waiting(lead, now = new Date()) {
  const span = waitedFor(lead.at, now);
  if (!span) return '';
  const isNew = String(lead.stage).toLowerCase() === 'new';
  if (isNew && !lead.outcome) return `Waiting ${span}`;
  const asked = span === 'since today' ? 'asked today' : `asked ${span} ago`;
  return lead.outcome === 'no_answer' ? `No answer, ${asked}` : cap(asked);
}

export const contactActions = (phone, email) => [
  telHref(phone) && { label: 'Call', icon: 'call', href: telHref(phone), say: `Call ${sayPhone(phone)}` },
  smsHref(phone) && { label: 'Text', icon: 'sms', kind: 'ghost', href: smsHref(phone), say: `Text ${sayPhone(phone)}` },
  mailHref(email) && { label: 'Email', icon: 'mail', kind: telHref(phone) ? 'ghost' : 'primary', href: mailHref(email) }
].filter(Boolean);

/* Only when both fields are truly empty: text we cannot dial is still the customer's way to be reached, and it is shown. */
const noWay = (phone, email) => (filled(phone) || filled(email) ? null : { label: 'Call back', value: 'No phone or email left' });
export const filled = v => { const t = String(v ?? '').trim(); return t !== '' && t !== '—'; };
const phoneField = phone => ({ label: 'Phone', value: showPhone(phone), href: telHref(phone), copy: true });
const emailField = email => ({ label: 'Email', value: email, href: mailHref(email), copy: true });

function leadModel(l) {
  return {
    title: l.name === '—' ? 'No name given' : l.name,
    sub: leadHead(l),
    actions: contactActions(l.phone, l.email),
    fields: [
      noWay(l.phone, l.email),
      { label: 'What they want', value: l.service },
      { label: 'Message', value: l.message },
      phoneField(l.phone),
      emailField(l.email),
      { label: 'Company', value: l.company },
      { label: 'Address', value: l.address },
      { label: 'Prefers', value: l.prefers },
      { label: 'Came from', value: l.site === '—' ? '' : l.site },
      { label: 'Form', value: l.form },
      { label: 'Received', value: day(l.at) }
    ],
    html: Number.isInteger(l.id) ? `<div class="dsheet__field"><div class="dsheet__lbl">What happened?</div>${outcomeButtons(l)}</div>` : ''
  };
}

/** "What they owe": only from a complete, successful read of this customer's invoices, and only from what the server says
    is still owed on each (`balances`, GET /money/balances), the figure the Invoices page shows. Payments already made
    are off it. One doubtful invoice and there is no total. */
export function owedLine(invoices) {
  if (!invoices) return 'Could not check right now';
  if (invoices.more) return 'Too many invoices to add up here. See Invoices.';
  if (!invoices.invoices.length) return 'No invoices recorded';
  if (!invoices.balances) return 'Could not check right now';
  const said = invoices.invoices.filter(i => !CANCELLED.has(i.stored_status)).map(i => invoices.balances.invoices[i.id]);
  const doubt = said.filter(b => !b || b.check).length;
  if (doubt) return checkNote(doubt);
  const open = said.filter(b => b.unpaid);
  if (!open.length) return 'Nothing unpaid';
  const late = open.filter(b => b.overdue).length;
  return `${usd(open.reduce((n, b) => n + b.owed, 0))} on ${open.length} unpaid invoice${open.length === 1 ? '' : 's'}${late ? `, ${late} overdue` : ''}`;
}

function lastJob(jobs) {
  if (!jobs) return 'Could not check right now';
  const j = jobs.jobs[0];
  if (!j) return 'No jobs recorded';
  return [j.title === '—' ? j.id : j.title, j.status, j.when === '—' ? '' : j.when].filter(x => x && x !== '—').join(' · ');
}

function contactModel(row, file) {
  const d = file?.contact?.data || {};
  const phone = d.phone || (row.phone && row.phone !== '—' ? row.phone : '');
  const address = [d.address, d.city, d.state, d.zip].filter(Boolean).join(', ');
  return {
    title: d.name || row.name,
    sub: d.company_name || (row.company !== '—' ? row.company : ''),
    actions: contactActions(phone, d.email),
    fields: [
      file && file.contact ? noWay(phone, d.email) : null,
      phoneField(phone),
      emailField(d.email),
      { label: 'Address', value: address, href: mapHref(address) },
      ...(file ? [{ label: 'Last job', value: lastJob(file.jobs) }, { label: 'Owes', value: owedLine(file.invoices) }] : []),
      { label: 'Notes', value: d.notes }
    ]
  };
}

function jobModel(row, file) {
  const d = file?.record?.data || {}, c = file?.contact?.data || {};
  const site = d.address || (row.site !== '—' ? row.site : '');
  return {
    title: row.title !== '—' ? row.title : `Job ${row.id}`,
    sub: [row.customer !== '—' ? row.customer : '', row.status !== '—' ? row.status : ''].filter(Boolean).join(' · '),
    actions: [...contactActions(c.phone, c.email),
      ...(row.quote ? [{ label: 'Open quote', icon: 'request_quote', kind: 'ghost', href: row.quote }] : [])],
    fields: [
      { label: 'Site', value: site, href: mapHref(site) },
      phoneField(c.phone),
      emailField(c.email),
      { label: 'Scheduled', value: row.when },
      { label: 'Quoted', value: row.quoted_label },
      { label: 'Job number', value: row.id },
      { label: 'Notes', value: d.notes || d.description }
    ]
  };
}

function invoiceModel(row, file) {
  const c = file?.contact?.data || {};
  const address = [c.address, c.city, c.state, c.zip].filter(Boolean).join(', ');
  const amount = row.amount_bad ? 'Check' : row.amount === null || row.amount === undefined ? 'Not recorded' : usd(row.amount);
  return {
    title: row.to !== '—' ? row.to : 'Invoice',
    sub: [row.number !== '—' ? `Invoice ${row.number}` : '', invoiceState(row.status)[0]].filter(Boolean).join(' · '),
    actions: contactActions(c.phone, c.email),
    fields: [
      { label: 'Still owed', value: row.owed_label },
      { label: 'Amount', value: amount },
      { label: row.status === 'paid' ? 'Paid' : 'Due', value: row.due },
      { label: 'For', value: row.for },
      phoneField(c.phone),
      emailField(c.email),
      { label: 'Address', value: address, href: mapHref(address) }
    ]
  };
}

const MODELS = { lead: leadModel, contact: contactModel, job: jobModel, invoice: invoiceModel };

export async function openRecord(kind, id, doc = globalThis.document) {
  const row = BOOK[kind]?.get(String(id));
  if (!row || !doc) return null;
  const build = MODELS[kind];
  const reads = kind !== 'lead' && api.MODE === 'live';
  const sheet = detailSheet({ ...build(row), note: reads ? 'Getting the rest…' : '' }, doc);
  if (!reads) return sheet;
  const file = await api.recordFile(kind, id);
  const whole = Boolean(file && file.record) && (kind === 'contact'
    ? Boolean(file.jobs && file.invoices) : Boolean(file.contact || !file.record.data?.contact_id));
  sheet.update({ ...build(row, file && file.record ? file : null), note: whole ? '' : 'Some details could not be read right now. Close this and tap again.' });
  return sheet;
}

/** A lead asked for by name (the search): open it even when its row is not among those drawn. */
export function openLead(lead, doc = globalThis.document) {
  if (!BOOK.lead.has(String(lead.id))) BOOK.lead.set(String(lead.id), lead);
  return openRecord('lead', lead.id, doc);
}

let wired = false;
/** One listener for every list: a tap on a row (not on its own buttons or links) opens that record. */
export function wireRecordSheets(doc = globalThis.document) {
  if (wired || !doc) return;
  wired = true;
  /* the heading of an open panel follows the answer just saved */
  doc.addEventListener('jd:lead-outcome', e => {
    const row = BOOK.lead.get(String(e.detail.id));
    if (!row) return;
    row.outcome = e.detail.outcome;
    const head = doc.querySelector?.(`[data-dsheet] [data-lead="${Number(e.detail.id)}"]`)?.closest('[data-dsheet]')?.querySelector('.dsheet__sub');
    if (head) head.textContent = leadHead(row);
  });
  doc.addEventListener('click', e => {
    if (!e.target.closest) return;
    const row = e.target.closest('[data-detail]');
    if (!row) return;
    const own = e.target.closest('a, button, input, select, textarea, label, summary');
    if (own && !own.hasAttribute('data-open-row')) return;
    e.preventDefault();
    const [kind, id] = row.getAttribute('data-detail').split(':');
    openRecord(kind, decodeURIComponent(id), doc);
  });
}

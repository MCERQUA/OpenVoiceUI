/* Tap a calendar entry: time, customer, address (tap for directions), phone (tap to call), notes and the way to the
   job. The list the calendar was drawn from says which entry; the customer and the address are read when it is opened.
   Read only; nothing is stored. */
import { clockTime } from './clock.js';
import { detailSheet, telHref, mapHref, mailHref, showPhone, sayPhone } from './detail-sheet.js';
import { markNext } from './mark.js';
import { esc, tryAgain, signedOut } from './ui.js';

const text = v => (typeof v === 'string' || typeof v === 'number' ? String(v).trim() : '');

export function dayText(date, time) {
  const day = new Date(`${date}T12:00:00`);
  const d = Number.isNaN(day.getTime()) ? text(date)
    : day.toLocaleDateString('en-US', { weekday: 'long', day: 'numeric', month: 'long' });
  const t = clockTime(text(time));
  return t ? `${d}, ${t}` : `${d}, no time set`;
}

/* -> { missing: [words], from: the reads that failed, record, job, contact } */
async function lookUp(id, api) {
  const [kind, rid] = [id.slice(0, id.indexOf(':')), id.slice(id.indexOf(':') + 1)];
  const missing = [], from = [];
  const read = async (collection, key, what) => {
    if (!key) return null;
    const res = await api.getRecord(collection, key);
    if (res.ok) return res.data;
    if (res.status !== 404) { missing.push(what); from.push(res); }
    return null;
  };
  const record = await read(kind, rid, 'the details of this entry');
  const jobId = kind === 'job' ? rid : text(record?.job_id);
  const job = kind === 'job' ? record : await read('job', jobId, 'the job');
  const contact = await read('contact', text(record?.contact_id) || text(job?.contact_id), 'the customer');
  return { missing, from, record, job, jobId, contact };
}

export function entrySheet(item, found) {
  const { missing = [], from = [], record, job, jobId, contact } = found || {};
  const address = text(record?.address) || text(job?.address) || text(contact?.address);
  const phone = text(contact?.phone) || text(record?.phone);
  const email = text(contact?.email);
  const fields = [
    { label: 'When', value: dayText(item.date, item.time) },
    { label: 'Customer', value: text(contact?.name) || text(record?.customer_name) || text(job?.customer_name) },
    { label: 'Address', value: address, href: mapHref(address) },
    { label: 'Phone', value: showPhone(phone), href: telHref(phone) },
    { label: 'Email', value: email, href: mailHref(email) },
    { label: 'Job', value: kindOf(item) === 'job' ? '' : text(job?.title) },
    { label: 'Notes', value: text(record?.notes) || (job !== record ? text(job?.notes) : '') }
  ];
  const actions = [
    { label: 'Call', icon: 'call', href: telHref(phone), say: `Call ${sayPhone(phone)}` },
    { label: 'Directions', icon: 'place', href: mapHref(address), kind: 'ghost' },
    jobId ? { label: 'Open the job', icon: 'construction', href: '#/customers/jobs', kind: 'ghost' } : null
  ].filter(Boolean);
  const html = missing.length
    ? `<div class="note note--warn" data-load-failed><span>${signedOut(from) ? `You are signed out, so ${esc(missing.join(' and '))} can't be shown.`
        : `Can't show ${esc(missing.join(' or '))} right now.`}</span>
        ${signedOut(from) ? tryAgain(from) : '<button type="button" class="btn btn--ghost btn--sm" data-cal-retry>Try again</button>'}</div>`
    : '';
  const sparse = !missing.length && !fields.slice(1).some(f => f.value);
  return { title: item.title, sub: item.type, fields, actions, html,
    note: sparse ? 'No customer, address or notes are on this entry yet.' : '' };
}
const kindOf = item => String(item.id).split(':')[0];

export async function openCalendarEntry(id, api, doc = globalThis.document) {
  const list = await api.get('schedule.items');
  const item = list.ok ? list.data.items.find(i => i.id === id) : null;
  if (!item) {
    return detailSheet({ title: 'Calendar entry', note: list.ok ? 'This entry is no longer on the calendar.'
      : signedOut(list) ? 'You are signed out. Sign in again to see this entry.'
      : 'Can’t show this entry right now. Close this and try again in a minute.',
      html: signedOut(list) ? tryAgain(list) : '' }, doc);
  }
  const first = entrySheet(item, {});
  const sheet = detailSheet({ ...first, note: 'Loading the details…' }, doc);
  const fill = async () => {
    const found = await lookUp(id, api);
    sheet.update(entrySheet(item, found));
    if (found.jobId) sheet.el.querySelector('a[href="#/customers/jobs"]')?.addEventListener('click', () => markNext(`job:${found.jobId}`));
  };
  sheet.el.addEventListener('click', e => { if (e.target.closest('[data-cal-retry]')) fill(); });
  await fill();
  return sheet;
}

export function wireCalendar(doc, api) {
  doc.addEventListener('click', e => {
    const b = e.target.closest?.('[data-cal]');
    if (b) openCalendarEntry(b.getAttribute('data-cal'), api, doc);
  });
}

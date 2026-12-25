/* PLAN > SPAM FOLDER — every website-form entry the spam screen caught, newest first, paged to the end (no cap).
   Tap an item to open everything that was caught (name, email, phone, message, form, site, date, why it was flagged).
   "Not spam" puts a wrongly caught inquiry back into Leads (POST /api/biz/v1/lead/<id>/not-spam: spam -> new only,
   this business only, audited). It is the owner's OWN data behind their own login; nothing here is cached in the browser. */
import { pageHead, block, pill, esc, icon, empty, liveBody, note, failed, partFailed } from '../ui.js';

/** "Fri, Dec 18, 2026, 3:00 AM MST": when it arrived, in plain words, in the business's own time zone when the Hub knows it
    (company profile `timezone`), else the owner's own device time. Not a date -> the stored text as-is (never invented). */
const RECEIVED_FMT = { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' };
export function receivedLabel(iso, tz) {
  if (iso === null || iso === undefined || iso === '') return null;
  const d = new Date(iso);
  if (isNaN(d)) return String(iso);
  if (tz) { try { return new Intl.DateTimeFormat('en-US', { ...RECEIVED_FMT, timeZone: tz }).format(d); } catch (e) { /* unknown zone: device time */ } }
  return new Intl.DateTimeFormat('en-US', RECEIVED_FMT).format(d);
}

const field = (label, v) => `<div class="spamitem__field"><div class="spamitem__lbl">${esc(label)}</div>
  <div class="spamitem__val">${v === null || v === undefined || v === '' ? '<span class="muted">Not given</span>' : esc(v)}</div></div>`;

export function reasonText(it) {
  return it.reason ? `Our spam filter matched “${it.reason}”.` : 'Marked as spam. No reason was stored for this one.';
}

export function spamItemHtml(it, tz = null) {
  const title = it.name || it.email || it.phone || 'Unnamed entry';
  return `<details class="spamitem" data-spam-item="${esc(it.id || '')}">
    <summary class="spamitem__sum">
      <span class="spamitem__icon">${icon('block')}</span>
      <span class="spamitem__main"><span class="spamitem__title">${esc(title)}</span>
        <span class="spamitem__meta">${esc([it.form, it.site, it.when].filter(x => x && x !== '—').join(' · '))}</span></span>
      <span class="spamitem__chev">${icon('expand_more')}</span>
    </summary>
    <div class="spamitem__body">
      ${field('Name', it.name)}${field('Email', it.email)}${field('Phone', it.phone)}
      ${field('Message', it.message)}${field('Form', it.form)}${field('Website', it.site)}
      ${field('Received', receivedLabel(it.received_at, tz))}${field('Why it was flagged', reasonText(it))}
      ${it.notes ? field('Notes', it.notes) : ''}
      <div class="spamitem__actions" data-spam-actions="${esc(it.id || '')}">
        ${it.id ? `<button type="button" class="btn btn--primary btn--sm" data-not-spam="${esc(it.id)}">${icon('undo')}Not spam</button>
        <span class="spamitem__hint">Puts this back in your Leads.</span>` : ''}
      </div>
    </div>
  </details>`;
}

export function spamFolderHtml(data, tz = null) {
  if (!data.items.length) return empty({ icon: 'shield', title: 'Your spam folder is empty',
    note: 'Nothing on your website forms has been caught as spam.' });
  return data.items.map(it => spamItemHtml(it, tz)).join('');
}

export async function spamFolderPage({ api }) {
  const [res, prof] = await Promise.all([api.get('spam.folder'), api.get('business.profile').catch(() => null)]);
  const tz = prof && prof.ok && prof.data && typeof prof.data.timezone === 'string' ? prof.data.timezone : null;
  const n = res && res.ok ? res.data.total : null;
  return `
  ${pageHead({ eyebrow: 'Your plan', title: 'Spam folder',
    sub: 'Everything the spam screen caught on your website forms, newest first. Open one to see what was sent. If something real got caught by mistake, tap Not spam and it goes back into your Leads.',
    actions: [{ label: 'Back to Spam', icon: 'arrow_back', href: '#/plan/spam' }] })}
  ${res?.ok && failed(prof || { ok: false }) ? partFailed('your time zone, so times are in this device’s time,', prof) : ''}
  ${liveBody(res, d => block({
    title: `${d.total} caught as spam`, icon: 'shield', flush: true, cls: 'spamfolder',
    body: `<div class="spamfolder__list" data-spam-folder>${spamFolderHtml(d, tz)}</div>`
  }), { what: 'your spam folder', icon: 'shield' })}
  ${n ? note('Calls flagged as spam are listed on the Spam page under Spam phone calls.') : ''}`;
}

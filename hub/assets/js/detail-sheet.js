/* ==========================================================================
   detail-sheet.js — THE one "tap a thing, see the whole thing" panel. A sheet from the bottom on a phone, a centred
   dialog on a wider screen (reuses the .spop shell). Close button, tap outside, Escape and the phone's Back button all
   close it; the address bar never changes. Nothing is stored.

     const sheet = detailSheet({
       title: 'Name or heading',                      // plain text
       sub: 'Waiting 3 days',                         // plain text, optional
       fields:  [{ label, value, href }],             // plain text; href only tel: sms: mailto: https: or #/…
                                                      //   a field with an empty value is left out
       actions: [{ label, href, icon, kind, say }],   // large buttons; kind 'primary' | 'ghost'; say: spoken name
       html: '',                                      // TRUSTED, already escaped markup, placed under the fields
       onClose() {}
     });
     sheet.update({ sub, fields, actions, html, note })   // redraw in place, e.g. when the full record arrives
     // fields may also say copy: true for a one-tap "Copy" beside the value
     sheet.close()
     closeDetailSheet()

   Only one sheet is open at a time. Values may be personal details: this file writes them to text and to href only
   (never to a title, a data attribute, the address bar or a log).
   ========================================================================== */
import { esc, icon } from './ui.js';
import { dialable, showPhone, telHref, smsHref, sayPhone } from './phone.js';
export { dialable, showPhone, telHref, smsHref, sayPhone };

const SAFE = /^(tel:|sms:|mailto:|https:\/\/|#\/)/i;
const safeHref = h => (typeof h === 'string' && SAFE.test(h) ? h : null);
const out = h => (/^https:/i.test(h) ? ' target="_blank" rel="noopener noreferrer"' : '');

export function mailHref(email) {
  const e = String(email ?? '').trim();
  return /^[^\s@<>"',;:?&#]+@[^\s@<>"',;:?&#]+\.[^\s@<>"',;:?&#]+$/.test(e) ? `mailto:${e}` : null;
}
export const mapHref = address => {
  const a = String(address ?? '').trim();
  return a && a !== '—' ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(a)}` : null;
};

const shown = v => v !== null && v !== undefined && String(v).trim() !== '' && String(v).trim() !== '—';
const listed = fields => (fields || []).filter(f => f && shown(f.value));
const clipboard = () => globalThis.navigator?.clipboard;

export function detailSheetHtml({ title, sub, fields = [], actions = [], html = '', note = '' } = {}, { copying = Boolean(clipboard()) } = {}) {
  const act = actions.filter(a => a && safeHref(a.href)).map(a =>
    `<a class="btn btn--${a.kind === 'ghost' ? 'ghost' : 'primary'} dsheet__act" href="${esc(a.href)}"${a.say ? ` aria-label="${esc(a.say)}"` : ''}${out(a.href)}>${a.icon ? icon(a.icon) : ''}${esc(a.label)}</a>`).join('');
  const rows = listed(fields).map((f, i) => {
    const href = safeHref(f.href);
    const val = href ? `<a class="dsheet__val dsheet__link" href="${esc(href)}"${out(href)}>${esc(f.value)}</a>`
      : `<div class="dsheet__val">${esc(f.value)}</div>`;
    return `<div class="dsheet__field"><div class="dsheet__lbl">${esc(f.label)}</div>${f.copy && copying
      // the button names its row, not the value: nothing personal goes into an attribute
      ? `<div class="dsheet__row">${val}<button type="button" class="btn btn--ghost dsheet__copy" data-dsheet-copy="${i}">Copy</button></div>`
      : val}</div>`;
  }).join('');
  return `
  <div class="spop__panel dsheet" role="dialog" aria-modal="true" aria-labelledby="dsheet-title" tabindex="-1">
    <div class="spop__head">
      <div><h2 id="dsheet-title" class="spop__title">${esc(title || '')}</h2>${sub ? `<p class="dsheet__sub">${esc(sub)}</p>` : ''}</div>
      <button type="button" class="spop__close" data-dsheet-close aria-label="Close">&times;</button>
    </div>
    ${act ? `<div class="dsheet__acts">${act}</div>` : ''}
    ${rows}
    ${html || ''}
    ${note ? `<p class="spop__hint" role="status">${esc(note)}</p>` : ''}
  </div>`;
}

let open = null;

export function closeDetailSheet() { if (open) open.close(); }

export function detailSheet(model = {}, doc = globalThis.document) {
  if (!doc) return null;
  if (open) open.close({ keepEntry: true });
  const win = doc.defaultView || globalThis;
  const returnTo = doc.activeElement;
  // a list row may be drawn anew while the sheet is open (an answer saved, the list read again): remember which record
  const record = returnTo?.closest?.('[data-record]')?.getAttribute('data-record');
  const host = doc.createElement('div');
  host.className = 'spop';
  host.setAttribute('data-dsheet', '1');
  let current = { ...model };
  host.innerHTML = detailSheetHtml(current);

  /* One history entry with the SAME address, so Back closes the sheet and stays on the page. */
  const hasHistory = Boolean(win.history && win.history.pushState);
  if (hasHistory && !(win.history.state && win.history.state.dsheet)) win.history.pushState({ dsheet: 1 }, '');

  let closed = false;
  const finish = () => {
    if (closed) return;
    closed = true;
    if (open === api) open = null;
    host.remove();
    doc.documentElement.classList.remove('dsheet-open');
    win.removeEventListener('popstate', finish);
    win.removeEventListener('hashchange', finish);
    doc.removeEventListener('keydown', onKey);
    if (returnTo && returnTo.isConnected && returnTo.focus) returnTo.focus({ preventScroll: true });
    else if (record) [...doc.querySelectorAll('[data-record]')].find(el => el.getAttribute('data-record') === record)
      ?.querySelector('[data-open-row]')?.focus({ preventScroll: true });
    if (current.onClose) current.onClose();
  };
  const close = ({ keepEntry = false } = {}) => {
    finish();
    if (!keepEntry && hasHistory && win.history.state && win.history.state.dsheet) win.history.back();
  };
  const onKey = e => { if (e.key === 'Escape') close(); };

  host.addEventListener('click', e => {
    const copy = e.target.closest('[data-dsheet-copy]');
    if (copy) {
      const field = listed(current.fields)[Number(copy.getAttribute('data-dsheet-copy'))];
      const say = word => { copy.textContent = word; };
      Promise.resolve().then(() => clipboard().writeText(String(field.value))).then(() => say('Copied'), () => say('Not copied'));
      return;
    }
    if (e.target === host || e.target.closest('[data-dsheet-close]')) { close(); return; }
    const link = e.target.closest('a[href^="#/"]');
    if (link) {             // an in-app link replaces the sheet's own history entry with the new page
      e.preventDefault();
      const to = link.getAttribute('href');
      finish();
      if (hasHistory && win.history.state && win.history.state.dsheet) win.location.replace(to);
      else win.location.hash = to;
    }
  });
  win.addEventListener('popstate', finish);
  win.addEventListener('hashchange', finish);
  doc.addEventListener('keydown', onKey);

  const api = {
    el: host,
    close,
    update(patch) {
      if (closed) return;
      current = { ...current, ...patch };
      const panel = host.querySelector('.spop__panel');
      const top = panel ? panel.scrollTop : 0;
      const had = panel && panel.contains(doc.activeElement);
      host.innerHTML = detailSheetHtml(current);
      const next = host.querySelector('.spop__panel');
      next.scrollTop = top;
      if (had) next.focus({ preventScroll: true });
    }
  };
  open = api;
  doc.body.appendChild(host);
  doc.documentElement.classList.add('dsheet-open');
  host.querySelector('.spop__panel').focus({ preventScroll: true });
  return api;
}

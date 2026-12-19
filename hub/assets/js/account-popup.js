/* ==========================================================================
   account-popup.js — a small pop-up for ONE connected social channel, opened from its row on Social > Accounts.

   Says plainly where the channel comes from and how it ties to posting: accounts are the ones linked in Posties
   (the posting tool), and a post approved in the hub goes to Posties for publishing. The only action is a link out
   to Posties when the server supplied an https connect page; nothing here edits or disconnects a channel.
   No browser storage: the rows are handed over by the view in memory and are gone on reload. Reuses the .spop shell.
   ========================================================================== */
import { esc } from './ui.js';

const safeHttps = u => { try { const x = new URL(String(u)); return x.protocol === 'https:' ? x.href : null; } catch { return null; } };
const PLACEHOLDER = new Set(['', '—', '-', 'social', 'other']);
const real = v => (PLACEHOLDER.has(String(v == null ? '' : v).trim().toLowerCase()) ? '' : String(v).trim());

export const POSTIES_LINE = 'Posts you approve here go to Posties, your posting tool, to be published. The channels listed here are the ones linked in Posties.';

export function accountPopupHtml(acct, connectUrl) {
  const url = safeHttps(connectUrl);
  const fact = (label, v) => `<div class="apop__fact"><div class="apop__lbl">${esc(label)}</div><div class="apop__val">${v ? esc(v) : 'Not shown by Posties'}</div></div>`;
  return `
  <div class="spop__panel" role="dialog" aria-modal="true" aria-labelledby="apop-title" tabindex="-1">
    <div class="spop__head">
      <h2 id="apop-title" class="spop__title">${esc(real(acct.name) || real(acct.platform) || 'Social account')}</h2>
      <button type="button" class="spop__close" data-spop-close aria-label="Close">&times;</button>
    </div>
    <p class="spop__line spop__line--${acct.connected ? 'ok' : 'warn'}">${acct.connected ? 'Connected. Approved posts can go out to this channel.' : 'Not connected right now. Open Posties to link it again.'}</p>
    <div class="apop__facts">
      ${fact('Platform', real(acct.platform))}${fact('Handle', real(acct.handle))}${fact('Last sync', real(acct.synced_label))}
    </div>
    <p class="spop__hint">${esc(POSTIES_LINE)}</p>
    <div class="spop__foot">${url
      ? `<a class="btn btn--primary" href="${esc(url)}" target="_blank" rel="noopener noreferrer" data-apop-posties>Open Posties</a>`
      : `<a class="btn btn--primary" href="#/ask" data-spop-close>Ask your assistant about Posties</a>`}</div>
  </div>`;
}

let ACCTS = new Map();
let CONNECT_URL = null;
/** The view hands over the rows it listed (in memory only). */
export function rememberAccounts(list, connectUrl) {
  ACCTS = new Map((list || []).map(a => [String(a.id), a]));
  CONNECT_URL = connectUrl || null;
}

export function closeAccountPopup(doc = globalThis.document) {
  const n = doc && doc.querySelector ? doc.querySelector('[data-apop]') : null;
  if (n && n.parentNode) n.parentNode.removeChild(n);
}

export function openAccountPopup(id, doc = globalThis.document) {
  const a = ACCTS.get(String(id));
  if (!a || !doc) return false;
  closeAccountPopup(doc);
  const host = doc.createElement('div');
  host.className = 'spop';
  host.setAttribute('data-apop', '1');
  host.addEventListener('click', e => {
    const t = e.target.closest ? e.target.closest('[data-spop-close]') : null;
    if (e.target === host || t) closeAccountPopup(doc);
  });
  host.addEventListener('keydown', e => { if (e.key === 'Escape') closeAccountPopup(doc); });
  doc.body.appendChild(host);
  host.innerHTML = accountPopupHtml(a, CONNECT_URL);
  const panel = host.querySelector('.spop__panel');
  if (panel && panel.focus) panel.focus();
  return true;
}

let wired = false;
/** One document-level listener: any [data-acct-open="<id>"] (click, Enter or Space) opens that channel's pop-up. */
export function wireAccountPopup(doc = globalThis.document) {
  if (wired || !doc) return;
  wired = true;
  const hit = e => (e.target.closest ? e.target.closest('[data-acct-open]') : null);
  doc.addEventListener('click', e => { const t = hit(e); if (t) { e.preventDefault(); openAccountPopup(t.getAttribute('data-acct-open'), doc); } });
  doc.addEventListener('keydown', e => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const t = hit(e);
    if (t) { e.preventDefault(); openAccountPopup(t.getAttribute('data-acct-open'), doc); }
  });
}

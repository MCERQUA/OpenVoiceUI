/* ==========================================================================
   lightbox.js — tap a small picture or video thumbnail and see it large, with its words, in a pop-up, so nobody
   has to leave the Hub (or open Facebook) to see what a post or item was.

   Two ways in, one document-level listener each:
     · [data-lightbox] with data-lb-src, data-lb-kind (image|video), data-lb-title, data-lb-text  (Content feed cards)
     · the shared post feed's picture link (a.jbs-media__open, drawn by /jb/v1/social-approvals.js): its click is
       taken over, and the post's own title and words are read from the card it sits in. The link keeps its href,
       so a modified click (new tab) and a browser with no script still open the full picture.
   Only same-origin /uploads/ and /api/biz/v1/ files are shown. No browser storage; the pop-up lives while open.
   ========================================================================== */
import { esc } from './ui.js';

const safeSrc = u => typeof u === 'string' && (u.startsWith('/uploads/') || u.startsWith('/api/biz/v1/')) && !u.includes('..');

export function lightboxHtml({ src, kind, title, text }) {
  const media = kind === 'video'
    ? `<video class="lbx__media" src="${esc(src)}" controls autoplay playsinline preload="metadata"></video>`
    : `<img class="lbx__media" src="${esc(src)}" alt="${esc(title || 'Picture')}">`;
  return `<div class="spop__panel lbx" role="dialog" aria-modal="true" aria-label="${esc(title || 'Picture')}" tabindex="-1">
    <div class="spop__head">
      <h2 class="spop__title">${esc(title || (kind === 'video' ? 'Video' : 'Picture'))}</h2>
      <button type="button" class="spop__close" data-lbx-close aria-label="Close">&times;</button>
    </div>
    ${media}
    ${text ? `<div class="spop__text">${esc(text)}</div>` : ''}
    <div class="spop__foot"><a class="btn btn--ghost" href="${esc(src)}" target="_blank" rel="noopener noreferrer">Open the original</a></div>
  </div>`;
}

export function closeLightbox(doc = globalThis.document) {
  const n = doc && doc.querySelector ? doc.querySelector('[data-lbx]') : null;
  if (n && n.parentNode) n.parentNode.removeChild(n);
}

export function openLightbox(item, doc = globalThis.document) {
  if (!doc || !item || !safeSrc(item.src)) return false;
  closeLightbox(doc);
  const host = doc.createElement('div');
  host.className = 'spop';
  host.setAttribute('data-lbx', '1');
  host.innerHTML = lightboxHtml(item);
  host.addEventListener('click', e => {
    if (e.target === host || (e.target.closest && e.target.closest('[data-lbx-close]'))) closeLightbox(doc);
  });
  host.addEventListener('keydown', e => { if (e.key === 'Escape') closeLightbox(doc); });
  doc.body.appendChild(host);
  const panel = host.querySelector('.lbx');
  if (panel && panel.focus) panel.focus();
  return true;
}

let wired = false;
export function wireLightbox(doc = globalThis.document) {
  if (wired || !doc) return;
  wired = true;
  doc.addEventListener('click', e => {
    if (e.defaultPrevented || e.button > 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    const t = e.target.closest ? e.target.closest('[data-lightbox]') : null;
    if (t) {
      if (openLightbox({ src: t.getAttribute('data-lb-src'), kind: t.getAttribute('data-lb-kind'),
        title: t.getAttribute('data-lb-title'), text: t.getAttribute('data-lb-text') }, doc)) e.preventDefault();
      return;
    }
    const a = e.target.closest ? e.target.closest('a.jbs-media__open') : null;
    if (!a) return;
    const card = a.closest('.jbs-post') || a.closest('[data-jbs-id]') || a.parentElement;
    const title = card && card.querySelector('.jbs-post__title');
    const cap = card && card.querySelector('.jbs-caption:not(.jbs-caption--none)');
    if (openLightbox({ src: a.getAttribute('href'), kind: 'image', title: title ? title.textContent.trim() : '',
      text: cap ? cap.textContent.trim() : '' }, doc)) e.preventDefault();
  });
}

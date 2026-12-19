/* ==========================================================================
   post-popup.js — a read-only pop-up for ONE social post, opened from a list row.

   Shows the picture, a plain "was it posted?" line, and one tab per platform with THAT platform's own words.
   Editing and approving stay in Social > Approvals (the pop-up links there). No browser storage: the posts
   it shows are handed to it by the view that drew the list (in memory only, gone on reload).
   ========================================================================== */
import { esc } from './ui.js';

const PLATFORM_NAMES = {
  facebook: 'Facebook', instagram: 'Instagram', google_business: 'Google Business', youtube: 'YouTube',
  tiktok: 'TikTok', linkedin: 'LinkedIn', x: 'X'
};
const HEADING_WORDS = [
  ['google_business', ['google business profile', 'google business', 'google my business', 'gbp', 'google']],
  ['facebook', ['facebook', 'fb']],
  ['instagram', ['instagram', 'ig']],
  ['youtube', ['youtube']], ['tiktok', ['tiktok']], ['linkedin', ['linkedin']], ['x', ['twitter', 'x']]
];

export const platformName = p => PLATFORM_NAMES[p] || String(p || '').replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());

/** "FACEBOOK:\n...\n\nINSTAGRAM:\n..." (one shared caption that carries every platform's words, as imported
    posts do) -> { facebook: '...', instagram: '...' }. Returns {} unless at least two labelled parts are found. */
export function splitPlatformCaption(text) {
  const out = {};
  const hits = [];
  const re = /^[ \t]*([A-Za-z][A-Za-z ]{1,22}?)[ \t]*:[ \t]*$/gm;
  let m;
  while ((m = re.exec(String(text || '')))) {
    const word = m[1].trim().toLowerCase();
    const hit = HEADING_WORDS.find(([, words]) => words.includes(word));
    if (hit) hits.push({ key: hit[0], start: m.index, end: m.index + m[0].length });
  }
  if (hits.length < 2) return {};
  hits.forEach((h, i) => {
    const body = String(text).slice(h.end, i + 1 < hits.length ? hits[i + 1].start : undefined).trim();
    if (body && !out[h.key]) out[h.key] = body;
  });
  return Object.keys(out).length >= 2 ? out : {};
}

/** The words one platform will carry: its own text, else its labelled part of the shared caption, else the caption. */
export function wordsFor(post, platform) {
  const own = (post.per_platform || {})[platform] || {};
  const ownText = own.raw_text || [own.hook, own.copy, own.comment_question, own.contact_line].filter(Boolean).join('\n\n');
  if (ownText) return { text: ownText, own: true };
  const parts = splitPlatformCaption(post.caption);
  if (parts[platform]) return { text: parts[platform], own: true };
  return { text: post.caption || '', own: false };
}

/** One honest sentence: was it posted, and what happens next. */
export function postedLine(post) {
  const day = iso => { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }); };
  switch (post.state) {
    case 'published': return { kind: 'ok', text: 'Posted. This post is live.' };
    case 'scheduled': case 'in_postiz': return { kind: 'info', text: post.scheduled_at ? `Not posted yet. It is scheduled to go out ${day(post.scheduled_at)}.` : 'Not posted yet. It is scheduled.' };
    case 'approved': return { kind: 'info', text: 'Not posted yet. Approved, waiting for a date.' };
    case 'expired': return { kind: 'bad', text: `Not posted. Its post-by date${post.post_by ? ` (${day(post.post_by)})` : ''} passed before it was approved. Open it in Approvals and pick a new date to bring it back.` };
    case 'failed': return { kind: 'bad', text: 'Not posted. Something went wrong sending it. Open it in Approvals to try again.' };
    case 'rejected': return { kind: 'neutral', text: 'Not posted. It was turned down.' };
    case 'withdrawn': return { kind: 'neutral', text: 'Not posted. It was taken out of the queue. You can put it back in Approvals.' };
    case 'changes_requested': return { kind: 'warn', text: 'Not posted. Changes were asked for.' };
    case 'awaiting_approval': return { kind: 'warn', text: 'Not posted yet. It is waiting for approval.' };
    default: return { kind: 'neutral', text: 'Not posted yet. This is a draft.' };
  }
}

export function popupHtml(post, active) {
  const plats = post.platforms_raw && post.platforms_raw.length ? post.platforms_raw : ['facebook'];
  const cur = plats.includes(active) ? active : plats[0];
  const w = wordsFor(post, cur);
  const line = postedLine(post);
  const img = (post.media || []).find(m => m.kind === 'image');
  const tabs = plats.length > 1
    ? `<div class="spop__tabs" role="tablist" aria-label="Platform">${plats.map(p =>
        `<button type="button" role="tab" class="spop__tab${p === cur ? ' is-active' : ''}" aria-selected="${p === cur}" data-spop-tab="${esc(p)}">${esc(platformName(p))}</button>`).join('')}</div>`
    : `<div class="spop__one">${esc(platformName(cur))}</div>`;
  return `
  <div class="spop__panel" role="dialog" aria-modal="true" aria-labelledby="spop-title" tabindex="-1">
    <div class="spop__head">
      <h2 id="spop-title" class="spop__title">${esc(post.title)}</h2>
      <button type="button" class="spop__close" data-spop-close aria-label="Close">&times;</button>
    </div>
    <p class="spop__line spop__line--${esc(line.kind)}">${esc(line.text)}</p>
    ${img ? `<img class="spop__img" src="${esc(img.src)}" alt="${esc('Picture for ' + post.title)}">` : ''}
    ${tabs}
    <p class="spop__hint">${plats.length > 1 ? `These are the words for ${esc(platformName(cur))}. Each platform has its own version.` : ''}${w.own || plats.length < 2 ? '' : ' This platform has no separate words yet, so it uses the shared text.'}</p>
    <div class="spop__text">${w.text ? esc(w.text) : 'No words written yet.'}</div>
    <div class="spop__foot"><a class="btn btn--primary" href="#/social/approvals" data-spop-close>Open in Approvals to edit or approve</a></div>
  </div>`;
}

let POSTS = new Map();
/** The view hands over the posts it listed so a row click can find its own (in memory only). */
export function rememberPosts(list) { POSTS = new Map((list || []).map(p => [String(p.id), p])); }

export function openPostPopup(id, doc = globalThis.document) {
  const post = POSTS.get(String(id));
  if (!post || !doc) return false;
  closePostPopup(doc);
  const host = doc.createElement('div');
  host.className = 'spop';
  host.setAttribute('data-spop', '1');
  let active = null;
  const draw = () => { host.innerHTML = popupHtml(post, active); const panel = host.querySelector('.spop__panel'); if (panel && panel.focus) panel.focus(); };
  host.addEventListener('click', e => {
    const t = e.target.closest ? e.target.closest('[data-spop-tab],[data-spop-close]') : null;
    if (e.target === host || (t && t.hasAttribute('data-spop-close'))) return closePostPopup(doc);
    if (t) { active = t.getAttribute('data-spop-tab'); draw(); }
  });
  host.addEventListener('keydown', e => { if (e.key === 'Escape') closePostPopup(doc); });
  doc.body.appendChild(host);
  draw();
  return true;
}

export function closePostPopup(doc = globalThis.document) {
  const n = doc && doc.querySelector ? doc.querySelector('[data-spop]') : null;
  if (n && n.parentNode) n.parentNode.removeChild(n);
}

let wired = false;
/** One document-level listener: any [data-post-open="<id>"] opens that post's pop-up. */
export function wirePostPopup(doc = globalThis.document) {
  if (wired || !doc) return;
  wired = true;
  doc.addEventListener('click', e => {
    const t = e.target.closest ? e.target.closest('[data-post-open]') : null;
    if (t) { e.preventDefault(); openPostPopup(t.getAttribute('data-post-open'), doc); }
  });
  doc.addEventListener('keydown', e => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const t = e.target.closest ? e.target.closest('[data-post-open]') : null;
    if (t) { e.preventDefault(); openPostPopup(t.getAttribute('data-post-open'), doc); }
  });
}

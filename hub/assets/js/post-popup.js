/* ==========================================================================
   post-popup.js — the pop-up for ONE social post, opened from a list row.

   Shows the post the way it will look on the platform: a preview card with the WORDS ABOVE the picture, a plain
   "was it posted?" line, and one tab per platform with THAT platform's own words. The words can be edited right
   in the preview and saved: Save sends them to the business's server (POST /api/biz/v1/soc/posts/<id>/edit, the
   same call Social > Approvals uses; new words make a new version, which the server may send back for approval).
   Approving and changing the day stay in Social > Approvals (the pop-up links there). No browser storage: the
   posts it shows are handed to it by the view that drew the list (in memory only, gone on reload), and an
   unsaved edit lives only while the pop-up is open.
   ========================================================================== */
import { esc } from './ui.js';

/* states in which the server accepts new words (services/biz/packs/social.py EDITABLE) */
export const EDITABLE_STATES = ['draft', 'awaiting_approval', 'changes_requested', 'revised', 'approved'];
export const canEditWords = post => EDITABLE_STATES.includes(String(post && post.state));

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

/** The preview card: who is posting, the WORDS first (an editable box when the post can still change), then the picture. */
export function previewHtml(post, cur, text, { editable } = {}) {
  const img = (post.media || []).find(m => m.kind === 'image');
  const name = platformName(cur);
  const words = editable
    ? `<label class="spop__sr" for="spop-words">Words for ${esc(name)}</label>
       <textarea id="spop-words" class="spop__words" data-spop-words rows="5" placeholder="Write what this post should say">${esc(text)}</textarea>`
    : `<div class="spop__text">${text ? esc(text) : 'No words written yet.'}</div>`;
  return `<div class="spop__fb" data-spop-preview="${esc(cur)}">
      <div class="spop__fbhead"><span class="spop__avatar" aria-hidden="true">${esc((name || 'P').charAt(0))}</span>
        <div><div class="spop__fbname">Your business</div><div class="spop__fbsub">${esc(name)} post${editable ? ' · tap the words to change them' : ''}</div></div></div>
      ${words}
      ${img ? `<img class="spop__img" src="${esc(img.src)}" alt="${esc('Picture for ' + post.title)}">` : ''}
    </div>`;
}

export function popupHtml(post, active, drafts = {}, note = null) {
  const plats = post.platforms_raw && post.platforms_raw.length ? post.platforms_raw : ['facebook'];
  const cur = plats.includes(active) ? active : plats[0];
  const w = wordsFor(post, cur);
  const line = postedLine(post);
  const editable = canEditWords(post);
  const text = Object.prototype.hasOwnProperty.call(drafts, cur) ? drafts[cur] : w.text;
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
    ${tabs}
    <p class="spop__hint">${plats.length > 1 ? `These are the words for ${esc(platformName(cur))}. Each platform has its own version.` : ''}${w.own || plats.length < 2 ? '' : ' This platform has no separate words yet, so it uses the shared text.'}</p>
    ${previewHtml(post, cur, text, { editable })}
    ${editable ? '' : '<p class="spop__hint">These words can no longer be changed here.</p>'}
    <p class="spop__msg${note && note.kind === 'bad' ? ' spop__msg--bad' : ''}" role="status" data-spop-msg${note ? '' : ' hidden'}>${note ? esc(note.text) : ''}</p>
    <div class="spop__foot">
      <a class="btn" href="#/social/approvals" data-spop-close>Approve or change the day</a>
      ${editable ? '<button type="button" class="btn btn--primary" data-spop-save disabled>Save the words</button>' : ''}
    </div>
  </div>`;
}

/** What to send for an edit of ONE platform's words: that platform's own text slot (a post with several platforms keeps a
    version per platform), else the shared caption for a single-platform post. Returns the fields for api.editPost. */
export function editFields(post, platform, words) {
  const w = wordsFor(post, platform);
  const plats = post.platforms_raw && post.platforms_raw.length ? post.platforms_raw : ['facebook'];
  if (w.own || plats.length > 1) {
    const pp = JSON.parse(JSON.stringify(post.per_platform || {}));
    const hashtags = (pp[platform] || {}).hashtags;
    pp[platform] = { raw_text: words };
    if (hashtags !== undefined) pp[platform].hashtags = hashtags;
    return { per_platform: pp };
  }
  return { caption: words };
}

let POSTS = new Map();
/** The view hands over the posts it listed so a row click can find its own (in memory only). */
export function rememberPosts(list) { POSTS = new Map((list || []).map(p => [String(p.id), p])); }

/* api.js is loaded only when Save is pressed, so opening or listing posts never pulls it in early */
const saveToServer = (...a) => import('./api.js').then(m => m.editPost(...a));

export function openPostPopup(id, doc = globalThis.document, save = saveToServer) {
  const post = POSTS.get(String(id));
  if (!post || !doc) return false;
  closePostPopup(doc);
  const host = doc.createElement('div');
  host.className = 'spop';
  host.setAttribute('data-spop', '1');
  let active = null;
  let note = null;
  const drafts = {};
  const current = () => { const plats = post.platforms_raw && post.platforms_raw.length ? post.platforms_raw : ['facebook']; return plats.includes(active) ? active : plats[0]; };
  /* Save is only live when the words differ from what is saved */
  const sync = () => {
    const box = host.querySelector('[data-spop-words]'), btn = host.querySelector('[data-spop-save]');
    if (!box || !btn) return;
    btn.disabled = box.value === wordsFor(post, current()).text;
  };
  const draw = (focusPanel = true) => {
    host.innerHTML = popupHtml(post, active, drafts, note);
    const panel = host.querySelector('.spop__panel');
    if (focusPanel && panel && panel.focus) panel.focus();
    else { const box = host.querySelector('[data-spop-words]'); if (box && box.focus) { box.focus(); try { box.setSelectionRange(box.value.length, box.value.length); } catch (_) { /* not a text box */ } } else if (panel && panel.focus) panel.focus(); }
    sync();
  };
  host.addEventListener('input', e => {
    const box = e.target.closest ? e.target.closest('[data-spop-words]') : null;
    if (box) { drafts[current()] = box.value; sync(); }
  });
  host.addEventListener('click', async e => {
    const t = e.target.closest ? e.target.closest('[data-spop-tab],[data-spop-close],[data-spop-save]') : null;
    if (e.target === host || (t && t.hasAttribute('data-spop-close'))) return closePostPopup(doc);
    if (t && t.hasAttribute('data-spop-save')) {
      const plat = current(), box = host.querySelector('[data-spop-words]');
      if (!box || t.disabled) return;
      const words = box.value;
      const fields = editFields(post, plat, words);
      t.disabled = true; t.textContent = 'Saving';
      const r = await save(post.id, post.version, fields);
      if (!r.ok) { note = { kind: 'bad', text: `Not saved: ${r.error}` }; draw(false); return; }
      if (fields.per_platform) post.per_platform = fields.per_platform; else post.caption = words;
      post.version = r.version != null ? r.version : (Number(post.version) || 1) + 1;
      if (r.state) post.state = r.state;
      delete drafts[plat];
      note = { kind: 'ok', text: 'Saved. The new words are on the server.' };
      draw(false);
      return;
    }
    if (t) { active = t.getAttribute('data-spop-tab'); note = null; draw(); }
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

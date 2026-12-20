/* ==========================================================================
   post-popup.js — the pop-up for ONE social post, opened from a list row.

   Shows the post the way it will look on the platform: a preview card with the WORDS ABOVE the picture, a plain
   "was it posted?" line, and one tab per platform with THAT platform's own words. The words can be edited right
   in the preview and saved: Save sends them to the business's server (POST /api/biz/v1/soc/posts/<id>/edit, the
   same call Social > Approvals uses; new words make a new version, which the server may send back for approval).
   The DAY can be changed or cleared here too (POST /api/biz/v1/soc/posts/<id>/schedule, the same call Approvals uses),
   including on a post whose day has passed. Approving stays in Social > Approvals (the pop-up links there). No browser storage: the
   posts it shows are handed to it by the view that drew the list (in memory only, gone on reload), and an
   unsaved edit lives only while the pop-up is open.
   ========================================================================== */
import { esc } from './ui.js';

/* states in which the server accepts new words (services/biz/packs/social.py EDITABLE) */
export const EDITABLE_STATES = ['draft', 'awaiting_approval', 'changes_requested', 'revised', 'approved'];
export const canEditWords = post => EDITABLE_STATES.includes(String(post && post.state));

/* states in which the server accepts a new / cleared day (services/biz/packs/social.py PRE_PUBLISH; a lapsed post is 'expired') */
export const DATE_STATES = ['draft', 'awaiting_approval', 'changes_requested', 'revised', 'approved', 'expired'];
export const canChangeDate = post => DATE_STATES.includes(String(post && post.state));
/** Has the day on this post already gone by without it being posted? */
export function datePassed(post, now = new Date()) {
  if (!post || post.state === 'published') return false;
  if (post.state === 'expired') return true;
  if (!canChangeDate(post) || !post.scheduled_at) return false;
  const t = Date.parse(post.scheduled_at);
  return Number.isFinite(t) && t < now.getTime();
}
const pad2 = n => String(n).padStart(2, '0');
/** An ISO moment -> the person's own { date: 'YYYY-MM-DD', time: 'HH:MM' } ('' when there is none). */
export function localParts(iso) {
  const d = iso ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return { date: '', time: '' };
  return { date: `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`, time: `${pad2(d.getHours())}:${pad2(d.getMinutes())}` };
}
/** The day + time a person typed (their own clock) -> the ISO moment the server stores, or null. */
export function localIso(date, time) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(date || '')), t = /^(\d{2}):(\d{2})$/.exec(String(time || '09:00'));
  if (!m || !t) return null;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(t[1]), Number(t[2]));
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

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
    case 'expired': return { kind: 'bad', text: `Not posted. Its post-by date${post.post_by ? ` (${day(post.post_by)})` : ''} passed before it was approved. Pick a new date below to bring it back.` };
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

/** The day box: shows the day (flags a passed one) and lets a person change it or clear it. Nothing here but real controls. */
export function dateHtml(post, now = new Date(), draft = null) {
  if (!canChangeDate(post)) return '';
  const lp = draft || localParts(post.scheduled_at);
  const passed = datePassed(post, now);
  const has = Boolean(post.scheduled_at || post.post_by);
  const flag = passed
    ? `<p class="spop__line spop__line--bad" data-spop-passed>The day on this post has passed${post.scheduled_at ? ` (${esc(new Date(post.scheduled_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }))})` : ''}. Pick a new day, or clear it.</p>`
    : '';
  return `<div class="spop__date" data-spop-date>
      <h3 class="spop__sub">${post.scheduled_at ? 'Day it goes out' : 'No day set'}</h3>
      ${flag}
      <div class="spop__when"><div><label class="cform__label" for="spop-day">Day</label>
        <input type="date" id="spop-day" class="cform__ctl" data-spop-day value="${esc(lp.date)}"></div>
        <div><label class="cform__label" for="spop-time">Time</label>
        <input type="time" id="spop-time" class="cform__ctl" data-spop-time value="${esc(lp.time || '09:00')}"></div></div>
      <div class="spop__datebtns"><button type="button" class="btn btn--primary" data-spop-setdate>Save the day</button>
        ${has ? '<button type="button" class="btn" data-spop-cleardate>Clear the day</button>' : ''}</div>
    </div>`;
}

/** A day + time typed on the person's own clock: null when fine, else one plain sentence. A time the clocks skip (spring)
    or repeat (autumn) is refused, never silently shifted. */
export function momentProblem(date, time) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(date || '')), t = /^(\d{2}):(\d{2})$/.exec(String(time || ''));
  if (!m || !t) return 'Pick a day and a time.';
  const d = +m[3], h = +t[1], mi = +t[2], x = new Date(+m[1], +m[2] - 1, d, h, mi);
  if (Number.isNaN(x.getTime()) || x.getHours() !== h || x.getMinutes() !== mi || x.getDate() !== d) return 'That time does not exist on that day because the clocks change. Pick another time.';
  // the same wall time at another instant within 3 hours = the clocks repeat it (whole-hour or half-hour changes alike)
  for (let k = -12; k <= 12; k++) {
    if (!k) continue;
    const y = new Date(x.getTime() + k * 15 * 60000);
    if (y.getFullYear() === x.getFullYear() && y.getMonth() === x.getMonth() && y.getDate() === d && y.getHours() === h && y.getMinutes() === mi) return 'That time happens twice on that day because the clocks change. Pick another time.';
  }
  return null;
}

/** Copy actions: on EVERY post, whatever its state. Each one makes a NEW draft; the original is never changed.
    The answer is announced right here, beside the buttons, and what was typed is kept when it is refused. */
export function againHtml(post, note = null, draft = null) {
  if (!post || !post.id) return '';
  return `<div class="spop__again" data-spop-again>
      <h3 class="spop__sub">Use this post again</h3>
      <div class="spop__datebtns"><button type="button" class="btn" data-spop-reuse>Reuse as a new post</button>
        <button type="button" class="btn" data-spop-remix>Remix with your agent</button></div>
      <div class="spop__when"><div><label class="cform__label" for="spop-rday">Repost on</label>
        <input type="date" id="spop-rday" class="cform__ctl" data-spop-rday value="${esc((draft || {}).date || '')}"></div>
        <div><label class="cform__label" for="spop-rtime">Time</label>
        <input type="time" id="spop-rtime" class="cform__ctl" data-spop-rtime value="${esc((draft || {}).time || '09:00')}"></div></div>
      <div class="spop__datebtns"><button type="button" class="btn" data-spop-repost>Repost on this day</button></div>
      <p class="spop__msg${note && note.kind === 'bad' ? ' spop__msg--bad' : ''}" role="status" aria-live="polite" tabindex="-1" data-spop-again-msg${note ? '' : ' hidden'}>${note ? esc(note.text) : ''}</p>
      <p class="spop__hint">A copy is saved as a new draft with the same words and pictures. It needs approval before it goes out.</p>
    </div>`;
}

export function popupHtml(post, active, drafts = {}, note = null, dateDraft = null, copyDraft = null) {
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
    ${dateHtml(post, new Date(), dateDraft)}
    ${againHtml(post, note && note.where === 'again' ? note : null, copyDraft)}
    <p class="spop__msg${note && note.kind === 'bad' && note.where !== 'again' ? ' spop__msg--bad' : ''}" role="status" data-spop-msg${note && note.where !== 'again' ? '' : ' hidden'}>${note && note.where !== 'again' ? esc(note.text) : ''}</p>
    <div class="spop__foot">
      <a class="btn" href="#/social/approvals" data-spop-close>${canChangeDate(post) ? 'Open in Approvals' : 'Approve or change the day'}</a>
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
const dateToServer = (...a) => import('./api.js').then(m => m.schedulePost(...a));
const copyToServer = (...a) => import('./api.js').then(m => m.reusePost(...a));
const refreshFromServer = (...a) => import('./api.js').then(m => m.refreshPost(...a));
const myZone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (_) { return ''; } };

export function openPostPopup(id, doc = globalThis.document, save = saveToServer, dates = dateToServer, copy = copyToServer, refresh = refreshFromServer) {
  const post = POSTS.get(String(id));
  if (!post || !doc) return false;
  closePostPopup(doc);
  const host = doc.createElement('div');
  host.className = 'spop';
  host.setAttribute('data-spop', '1');
  let active = null;
  let note = null;
  const drafts = {};
  let dateDraft = null;
  let copyDraft = null;     // the day / time typed for a repost, kept when it is refused
  let confirmSaved = null;  // a copy asked while the words had unsaved changes: the person must say "use the saved version"   // what was typed in the Day / Time boxes but not saved (kept when a save is refused)
  const current = () => { const plats = post.platforms_raw && post.platforms_raw.length ? post.platforms_raw : ['facebook']; return plats.includes(active) ? active : plats[0]; };
  /* Save is only live when the words differ from what is saved */
  const sync = () => {
    const box = host.querySelector('[data-spop-words]'), btn = host.querySelector('[data-spop-save]');
    if (!box || !btn) return;
    btn.disabled = box.value === wordsFor(post, current()).text;
  };
  const draw = (focusPanel = true) => {
    host.innerHTML = popupHtml(post, active, drafts, note, dateDraft, copyDraft);
    const panel = host.querySelector('.spop__panel');
    const status = note && note.where === 'again' ? host.querySelector('[data-spop-again-msg]') : null;
    if (status) {
      // the answer to a copy is the thing to see: focus it WITHOUT scrolling, then centre it so the sticky footer never covers it
      if (status.focus) { try { status.focus({ preventScroll: true }); } catch (_) { status.focus(); } }
      const center = () => { if (status.scrollIntoView) { try { status.scrollIntoView({ block: 'center' }); } catch (_) { /* no layout */ } } };
      center();
      // a picture that arrives later changes the layout: while the answer still has focus, bring it back into view
      const behind = () => {
        if (!status.isConnected || (host.ownerDocument || document).activeElement !== status || !status.getBoundingClientRect) return false;
        const r = status.getBoundingClientRect(), vh = (host.ownerDocument.defaultView || window).innerHeight;
        const foot = host.querySelector('.spop__foot'), fr = foot && foot.getBoundingClientRect ? foot.getBoundingClientRect() : null;
        return r.top < 0 || r.bottom > vh || (fr && r.bottom > fr.top);   // any part at or below the footer's top is hidden or covered
      };
      host.querySelectorAll('.spop__img').forEach(img => {
        if (img.complete) return;
        const again = () => { try { if (behind()) center(); } catch (_) { /* layout gone */ } };
        img.addEventListener('load', again, { once: true }); img.addEventListener('error', again, { once: true });
      });
    } else if (focusPanel && panel && panel.focus) panel.focus();
    else { const box = host.querySelector('[data-spop-words]'); if (box && box.focus) { box.focus(); try { box.setSelectionRange(box.value.length, box.value.length); } catch (_) { /* not a text box */ } } else if (panel && panel.focus) panel.focus(); }
    sync();
  };
  host.addEventListener('input', e => {
    const box = e.target.closest ? e.target.closest('[data-spop-words]') : null;
    if (box) { drafts[current()] = box.value; sync(); }
  });
  let moved = false;     // a day was saved or cleared: the list behind re-reads when the pop-up closes
  const done = () => { closePostPopup(doc); if (moved && doc.defaultView && doc.defaultView.dispatchEvent) { try { doc.defaultView.dispatchEvent(new doc.defaultView.HashChangeEvent('hashchange')); } catch (_) { /* no window */ } } };
  host.addEventListener('click', async e => {
    const t = e.target.closest ? e.target.closest('[data-spop-tab],[data-spop-close],[data-spop-save],[data-spop-setdate],[data-spop-cleardate],[data-spop-reuse],[data-spop-remix],[data-spop-repost]') : null;
    if (e.target === host || (t && t.hasAttribute('data-spop-close'))) return done();
    if (t && (t.hasAttribute('data-spop-reuse') || t.hasAttribute('data-spop-remix') || t.hasAttribute('data-spop-repost'))) {
      const mode = t.hasAttribute('data-spop-repost') ? 'repost' : t.hasAttribute('data-spop-remix') ? 'remix' : 'reuse';
      const say = (kind, text) => { note = { kind, text, where: 'again' }; draw(false); };
      const arg = { mode, version: post.version };
      if (mode === 'repost') {
        const dv = (host.querySelector('[data-spop-rday]') || {}).value || '', tv = (host.querySelector('[data-spop-rtime]') || {}).value || '';
        copyDraft = { date: dv, time: tv };
        const iso = localIso(dv, tv);
        if (!iso) return say('bad', 'Pick a day to repost on.');
        const bad = momentProblem(dv, tv);
        if (bad) return say('bad', bad);
        arg.iso = iso; arg.tz = myZone();
      }
      // a copy is made from the SAVED post: words typed but not saved are never silently left out
      const unsaved = Object.keys(drafts).some(p => drafts[p] !== wordsFor(post, p).text);
      if (unsaved && confirmSaved !== mode) {
        confirmSaved = mode;
        return say('bad', 'You changed the words but have not saved them. A copy is made from the saved post. Save the words first, or press this button again to copy the saved version.');
      }
      confirmSaved = null;
      t.disabled = true; t.textContent = 'Saving';
      const r = await copy(post.id, arg);
      if (!r.ok) {
        if (r.status === 409) {
          const f = await refresh(post.id);
          if (f && f.ok) { Object.assign(post, f.post); say('bad', 'This post changed since you opened it. Nothing was copied. The newest words and day are shown above: look them over, then choose again.'); }
          else say('bad', 'This post changed since you opened it. Nothing was copied. Close this and open it again to see the newest version.');
          return;
        }
        return say('bad', r.uncertain ? r.error : `Not copied: ${r.error}`);
      }
      moved = true; copyDraft = null;
      return say('ok', mode === 'remix' ? 'A new draft is saved and your agent was asked to rework the words. It comes back for approval.'
        : mode === 'repost' ? 'A new post is saved for that day. It needs approval before it goes out.' : 'A copy is saved as a new draft.');
    }
    if (t && (t.hasAttribute('data-spop-setdate') || t.hasAttribute('data-spop-cleardate'))) {
      const clearing = t.hasAttribute('data-spop-cleardate');
      let arg;
      if (clearing) arg = { clear: true };
      else {
        const iso = localIso((host.querySelector('[data-spop-day]') || {}).value, (host.querySelector('[data-spop-time]') || {}).value);
        if (!iso) { note = { kind: 'bad', text: 'Pick a day first.' }; draw(false); return; }
        const badMoment = momentProblem((host.querySelector('[data-spop-day]') || {}).value, (host.querySelector('[data-spop-time]') || {}).value);
        if (badMoment) { dateDraft = { date: (host.querySelector('[data-spop-day]') || {}).value || '', time: (host.querySelector('[data-spop-time]') || {}).value || '' }; note = { kind: 'bad', text: badMoment }; draw(false); return; }
        arg = { iso, tz: myZone() };
      }
      t.disabled = true; t.textContent = 'Saving';
      const r = await dates(post.id, arg);
      if (!r.ok) { if (!clearing) dateDraft = { date: (host.querySelector('[data-spop-day]') || {}).value || '', time: (host.querySelector('[data-spop-time]') || {}).value || '' }; note = { kind: 'bad', text: `Day not saved: ${r.error}` }; draw(false); return; }
      post.scheduled_at = r.scheduled_at; post.post_by = r.post_by; dateDraft = null;
      if (r.state) post.state = r.state;
      moved = true;
      note = { kind: 'ok', text: clearing ? 'The day is cleared. It is saved on the server.' : 'The new day is saved on the server.' };
      draw(false);
      return;
    }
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
  host.addEventListener('keydown', e => { if (e.key === 'Escape') done(); });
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

/*
 * social-approvals.js — the post feed: one component, two mounts (contract v1).
 *
 * It draws a business's social posts from the common backend (pack:social, /api/biz/v1/soc, the contract in
 * services/biz/packs/social.py) and lets a signed-in person act on them:
 *
 *   Mount A, the page on the business's desktop (default-pages/post-feed.html):
 *       <div data-jb-soc data-variant="page"></div>
 *       <script src="/jb/v1/social-approvals.js"></script>
 *   Mount B, the Hub (/hub/#/social/approvals): the Hub view leaves <div data-jb-soc data-variant="hub"></div>
 *       and calls jbSoc.mount(el, { variant: 'hub' }).
 *
 * Both mounts read and write the SAME server records, so they are always in step: there is no second copy of
 * the data and nothing is kept in the browser (no localStorage, no sessionStorage, no IndexedDB, no cookies of
 * its own). Every card, every count and every button comes from the server on each load.
 *
 * Three parts, one section (data-mode="feed" | "calendar"; the page offers both with a switch):
 *   the feed      posts by stage, picture first, with Approve / Ask for changes / Edit the words / Change the
 *                 picture (upload a new one, or ask for a new or changed one) / Add a note / Set a date (+ a note)
 *   the calendar  month and week, every post with a date, plus what the scheduler holds once it is connected
 *   the composer  "New post": words, a picture, where, when -> a draft or straight to the owner for approval
 * A post reaches a platform only after the owner approves it: the composer never publishes.
 *
 * API contract used (all same-origin, under /api/biz/v1/soc unless shown):
 *   GET  /posts?view=all                  { posts[], counts{}, you{role}, settings{pause_all, platforms_enabled} }
 *   GET  /posts/<id>                      a post + requests[] + comments[]
 *   POST /posts                           { title, caption, media:[{url,kind}], platforms[], scheduled_at?, tz?, send }
 *   POST /posts/<id>/approve              { version }
 *   POST /posts/<id>/send                 {}
 *   POST /posts/<id>/request-changes      { version, kind, notes }
 *   POST /posts/<id>/comment              { text }
 *   POST /posts/<id>/schedule             { scheduled_at, tz, note? }   note = a schedule note for the team
 *   POST /posts/<id>/edit                 { version, caption } | { version, per_platform }   new words = new version
 *   POST /posts/<id>/media                { version, url, kind, replace_index? }   a new picture = new version
 *   POST /posts/<id>/image-request        { version, mode: 'regenerate'|'edit', notes }   ask for a new picture
 *   POST /posts/<id>/reject               { version, reason }        owner turns a post down (reason required)
 *   POST /posts/<id>/unapprove            {}                         the approver takes it back inside the undo window
 *   POST /posts/<id>/withdraw | /restore  {}                         take a post out / put it back as a draft
 *   POST /posts/<id>/release              {}                         the final click (after_approve = final_click)
 *   POST /posts/approve-bulk              { items:[{id,version}] }   each its own approval
 *   GET  /checks/<id>                     { checks:[{platform, check, level, says}], advisory:true }
 *   GET|PUT /settings                     pause_all (owner), record_version
 *   POST /api/review-links                { post_id, title, caption, captions, media_url }  a customer review link
 *   GET  /api/review-links?post_id=       { links:[{token_id, status, stage, expires_at}] }
 *   GET  /calendar?from=YYYY-MM-DD&to=    { days:{ 'YYYY-MM-DD':[{id,title,state,scheduled_at,tz,platforms,view}] },
 *                                           postiz_items:{ state:'connected'|'not_connected'|'not_synced'|'unknown',
 *                                             says, platforms?, as_of?, items?:[{id, platform, channel_id,
 *                                             state:'scheduled'|'published'|'draft'|'failed', publish_at,
 *                                             preview, url}] } }
 *                                         `days` = posts planned and approved HERE; `postiz_items.items` = what the
 *                                         business's scheduler holds. They are drawn apart ("In your scheduler").
 *   GET  /integrations                    { state?, connected, accounts:[{id,name,platform,handle,status}], says }
 *   POST /api/upload (multipart `file`)   { url:'/uploads/...' }   a picture is on the server before it is shown
 * A platform is offered in the composer only when it is connected (Facebook is always offered: it is the first
 * one wired). A platform or a scheduler that is not connected is SAID, per platform; nothing is ever made up.
 *
 * Look: the JamDash design tokens only (var(--surface), var(--accent), var(--radius) ... from
 * hub/assets/css/jamdash.css) and the same component shapes as the Hub (card, btn, pill, filterbar chip, note,
 * empty). The Hub supplies the tokens itself; the page inlines the same token block. No brand colour is defined
 * here (tests/js/jb-soc.test.js refuses a hex colour in this file's CSS).
 *
 * Actions: a button is drawn only when the server says this person may act (`you.can_approve`, `you.role`,
 * the post's state). Each owner action carries the version it was taken on; a post that changed meanwhile is
 * answered 409 by the server and the card reloads instead of acting on something the person did not see.
 */
(function (global) {
  'use strict';
  if (global.jbSoc && global.jbSoc.contract === 'v1') return;

  var BASE = '/api/biz/v1/soc';
  var POLL_MS = 30000;

  /* The tabs, in the order a person works them. `quiet` tabs are drawn only when they hold something. */
  var VIEWS = [
    ['needs_me', 'Needs you'], ['waiting', 'Waiting on owner'], ['changes', 'Changes'], ['approved', 'Approved'],
    ['scheduled', 'Scheduled'], ['published', 'Published'], ['drafts', 'Drafts'],
    ['problems', 'Problems', true], ['closed', 'Closed', true], ['all', 'All']
  ];
  var PLATFORM = {
    facebook: 'Facebook', instagram: 'Instagram', google_business: 'Google Business', youtube: 'YouTube',
    tiktok: 'TikTok', linkedin: 'LinkedIn', x: 'X'
  };
  /* state -> [pill kind, label]. Kinds are the Hub's verdict pills: always a word, never colour alone. */
  var STAGE = {
    draft: ['neutral', 'Draft'], awaiting_approval: ['warn', 'Waiting for approval'],
    changes_requested: ['warn', 'Changes asked'], revised: ['info', 'Revised'], approved: ['ok', 'Approved'],
    in_postiz: ['info', 'Draft in Postiz'], scheduled: ['info', 'Scheduled'], published: ['ok', 'Published'],
    failed: ['bad', 'Could not post'], drift: ['bad', 'Changed after approval'], rejected: ['bad', 'Turned down'],
    withdrawn: ['neutral', 'Withdrawn'], expired: ['bad', 'Date passed']
  };
  var PRE_PUBLISH = ['draft', 'awaiting_approval', 'changes_requested', 'revised', 'approved'];
  var WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  var CHANGE_KINDS = [['change_text', 'The words'], ['change_image', 'The picture'], ['reschedule', 'The date'],
    ['other', 'Something else']];

  function esc(s) {
    return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  /** Same-origin paths only: a picture or link that is not "/something" is never drawn. */
  function safePath(u) {
    return typeof u === 'string' && /^\/(?!\/)[^\s"'<>\\]*$/.test(u) ? u : null;
  }
  /** Card thumbnails ask the server for a small WebP (~640px); the lightbox, the open-link and downloads keep the full file. */
  function previewSrc(u) {
    return typeof u === 'string' && u.indexOf('/uploads/') === 0 && u.indexOf('?') === -1 ? u + '?w=640' : u;
  }
  function has(list, x) { return (list || []).indexOf(x) !== -1; }
  function plural(n, one, many) { return n + ' ' + (n === 1 ? one : (many || one + 's')); }

  function dayLabel(iso, now) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    now = now || new Date();
    var opts = { month: 'short', day: 'numeric' };
    if (d.getFullYear() !== now.getFullYear()) opts.year = 'numeric';
    return d.toLocaleDateString([], opts);
  }
  function timeLabel(iso, now) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    return dayLabel(iso, now) + ', ' + d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  }

  function pad(n) { return (n < 10 ? '0' : '') + n; }
  /** The local calendar day of a moment, as YYYY-MM-DD (a post shows on the day the person will see it go out). */
  function ymd(d) { return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }
  function fromYmd(s) { var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s || '')); return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null; }
  function addDays(d, n) { return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n); }
  function localParts(iso) {
    var d = iso ? new Date(iso) : null;
    if (!d || isNaN(d.getTime())) return { date: '', time: '' };
    return { date: ymd(d), time: pad(d.getHours()) + ':' + pad(d.getMinutes()) };
  }
  /** A date + time the person typed (their own clock) -> the ISO moment the server stores, or null. */
  function toIso(date, time) {
    var d = fromYmd(date), t = /^(\d{2}):(\d{2})$/.exec(String(time || ''));
    if (!d || !t) return null;
    d.setHours(+t[1], +t[2], 0, 0);
    return isNaN(d.getTime()) ? null : d.toISOString().replace(/\.\d{3}Z$/, 'Z');
  }
  function hourLabel(iso) {
    var d = new Date(iso);
    return isNaN(d.getTime()) ? '' : d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  }
  function tzName() {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || null; } catch (e) { return null; }
  }
  /** The days a calendar view draws: whole weeks (Sunday first) around a month, or the one week of a day. */
  function gridDays(anchor, span) {
    var first, n;
    if (span === 'week') { first = addDays(anchor, -anchor.getDay()); n = 7; }
    else {
      var one = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
      first = addDays(one, -one.getDay());
      var last = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 0);
      n = Math.ceil((one.getDay() + last.getDate()) / 7) * 7;
    }
    var out = [];
    for (var i = 0; i < n; i++) out.push(addDays(first, i));
    return out;
  }
  /** The calendar answer as { 'YYYY-MM-DD' (local day): [item] }, earliest first. Scheduler-side items are drawn
      once each by their scheduler id. The server does NOT send post_id today (#771 emits id, platform, channel_id,
      state, publish_at, preview, url); if it ever does, an item that names one of our posts is not drawn twice. */
  function calendarItems(raw) {
    raw = raw || {};
    var by = {}, seen = {};
    function add(it) {
      var d = new Date(it.at);
      if (isNaN(d.getTime())) return;
      (by[ymd(d)] = by[ymd(d)] || []).push(it);
    }
    Object.keys(raw.days || {}).forEach(function (k) {
      (raw.days[k] || []).forEach(function (r) {
        if (!r || !r.id || seen[r.id]) return;
        seen[r.id] = 1;
        add({ id: String(r.id), title: String(r.title || 'Untitled post'), state: String(r.state || 'draft'),
          at: r.scheduled_at, platforms: r.platforms || [], source: 'post' });
      });
    });
    var pz = raw.postiz_items || {};
    (pz.state === 'connected' && pz.items || []).forEach(function (r) {
      if (!r || (r.post_id && seen[r.post_id]) || seen['scheduler:' + r.id]) return;
      seen['scheduler:' + r.id] = 1;
      var words = String(r.title || r.preview || '').replace(/\s+/g, ' ').trim();
      add({ id: 'scheduler:' + String(r.id || ''), title: words ? (words.length > 90 ? words.slice(0, 89).trim() + '\u2026' : words) : 'Scheduled post',
        state: String(r.state || 'scheduled'), at: r.publish_at || r.scheduled_at, platforms: r.platform ? [String(r.platform)] : [],
        url: /^https:\/\/[^\s"'<>]+$/.test(String(r.url || '')) ? String(r.url) : '', source: 'scheduler' });
    });
    Object.keys(by).forEach(function (k) {
      by[k].sort(function (a, b) { return String(a.at).localeCompare(String(b.at)); });
    });
    return by;
  }
  /** Which accounts are connected, per platform. `known` false = the server could not say (never "not connected"). */
  function channelsOf(raw) {
    if (!raw) return { known: false, byPlatform: {} };
    var by = {};
    (raw.accounts || raw.channels || []).forEach(function (a) {
      if (!a || a.connected === false || (a.connected !== true && a.status && a.status !== 'connected')) return;
      var p = String(a.platform || a.provider || '').toLowerCase().replace(/[^a-z]+/g, '_');
      if (p.indexOf('facebook') === 0) p = 'facebook';
      if (p.indexOf('instagram') === 0) p = 'instagram';
      if (p === 'gmb' || p.indexOf('google') === 0) p = 'google_business';
      if (!PLATFORM[p]) return;
      (by[p] = by[p] || []).push(String(a.name || a.handle || PLATFORM[p]));
    });
    return { known: true, byPlatform: by };
  }
  /** Platforms the composer offers: the connected ones the business has switched on, and Facebook always. */
  function composePlatforms(channels, settings) {
    // ONE list of allowed platforms, from the server (settings.allowed_platforms); Facebook only until it says more.
    var allowed = (settings && settings.allowed_platforms) || ['facebook'];
    var enabled = ((settings && settings.platforms_enabled) || ['facebook']).filter(function (p) { return has(allowed, p); });
    var out = ['facebook'];
    Object.keys((channels && channels.byPlatform) || {}).forEach(function (p) {
      if (p !== 'facebook' && has(enabled, p)) out.push(p);
    });
    return out.filter(function (p) { return has(enabled, p) || p === 'facebook'; });
  }

  // ── the contract, normalised ─────────────────────────────────────────────────────────────────────
  /** One shape for the renderer: a pack post (`content` nested) and a read-only imported row (flat). */
  function normalizeCard(raw) {
    raw = raw || {};
    var c = raw.content || {};
    var readOnly = !!raw.read_only;
    var media = (c.media || raw.media || []).map(function (m) {
      m = m || {};
      return { src: safePath(m.src || m.url), kind: m.kind === 'video' ? 'video' : 'image', alt: String(m.alt || '') };
    }).filter(function (m) { return m.src; });
    var you = raw.you || {};
    return {
      id: String(raw.id || ''), title: String(raw.title || 'Untitled post'),
      state: String(raw.effective_state || raw.state || 'draft'), view: String(raw.view || 'drafts'),
      version: raw.current_version === undefined ? null : raw.current_version,
      caption: String(c.caption || raw.caption || ''), hashtags: c.hashtags || [],
      perPlatform: c.per_platform || {}, platforms: c.platforms || raw.platforms || [], media: media,
      link: safePath(c.link) || null,
      scheduledAt: raw.scheduled_at || null, postBy: raw.post_by || null, approveBy: raw.approve_by || null,
      occasion: raw.occasion || '', note: raw.note || '', nextStep: raw.next_step || '',
      approvals: raw.approvals || [], updatedAt: raw.updated_at || '', readOnly: readOnly,
      role: you.role || null, canApprove: !readOnly && !!you.can_approve, canEdit: !readOnly && !!you.can_edit,
      publishedAt: raw.published_at || null, liveUrl: liveLink(raw.live_url), liveVerified: raw.live_verified === true,
      metrics: cleanMetrics(raw.metrics), postizError: !!raw.postiz_error
    };
  }
  /** The post's own page on the platform, as the server recorded it from the scheduler. https and a known platform only. */
  var LIVE_HOSTS = ['www.facebook.com', 'facebook.com', 'm.facebook.com', 'www.instagram.com', 'instagram.com',
    'www.linkedin.com', 'linkedin.com', 'www.youtube.com', 'youtube.com', 'youtu.be', 'business.google.com',
    'g.page', 'maps.app.goo.gl', 'www.google.com', 'x.com', 'twitter.com', 'www.tiktok.com', 'www.threads.net'];
  function liveLink(u) {
    var m = /^https:\/\/([^\/\s"'<>?#]+)(\/[^\s"'<>]*)?$/.exec(String(u || ''));
    return m && has(LIVE_HOSTS, m[1].toLowerCase()) ? String(u) : null;
  }
  /** The numbers the platform reported for the post. Whole numbers only; anything else is not drawn. */
  function cleanMetrics(m) {
    var out = {}, any = false;
    ['reach', 'likes', 'comments', 'shares', 'clicks'].forEach(function (k) {
      var v = m && m[k];
      if (typeof v === 'number' && isFinite(v) && v >= 0 && Math.floor(v) === v) { out[k] = v; any = true; }
    });
    return any ? out : null;
  }
  function platformName(u) {
    var h = (/^https:\/\/([^\/]+)/.exec(u || '') || [])[1] || '';
    if (/facebook/.test(h)) return 'Facebook';
    if (/instagram/.test(h)) return 'Instagram';
    if (/linkedin/.test(h)) return 'LinkedIn';
    if (/youtu/.test(h)) return 'YouTube';
    if (/google|goo\.gl|g\.page/.test(h)) return 'Google';
    return 'the page';
  }
  /** What the card needs from the list: is this person the one who approved it, may it be released by hand. */
  function annotate(card, by, settings) {
    card.approvedByMe = !!by && (card.approvals || []).some(function (a) { return a && a.by === by; });
    card.releasable = !!settings && settings.after_approve === 'final_click';
    return card;
  }
  function normalizeList(raw) {
    raw = raw || {};
    var by = (raw.you && raw.you.by) || null, settings = raw.settings || {};
    return {
      cards: (raw.posts || []).map(function (p) { return annotate(normalizeCard(p), by, settings); }), counts: raw.counts || {},
      role: (raw.you && raw.you.role) || null, by: by, settings: settings
    };
  }
  /** The words one platform will carry: its own text when it has one, else the shared caption. */
  var HEADINGS = [
    ['google_business', ['google business profile', 'google business', 'google my business', 'gbp', 'google']],
    ['facebook', ['facebook', 'fb']], ['instagram', ['instagram', 'ig']], ['youtube', ['youtube']],
    ['tiktok', ['tiktok']], ['linkedin', ['linkedin']], ['x', ['twitter', 'x']]
  ];
  /** One shared caption that carries every platform's words under headings ("FACEBOOK:" ... "INSTAGRAM:" ...), as
      imported posts do, -> { facebook: '...', instagram: '...' }. {} unless two or more headings are found. */
  function splitCaption(text) {
    text = String(text || '');
    var re = /^[ \t]*([A-Za-z][A-Za-z ]{1,22}?)[ \t]*:[ \t]*$/gm, hits = [], m;
    while ((m = re.exec(text))) {
      var word = m[1].trim().toLowerCase(), hit = null;
      for (var i = 0; i < HEADINGS.length; i++) if (has(HEADINGS[i][1], word)) { hit = HEADINGS[i][0]; break; }
      if (hit) hits.push({ key: hit, start: m.index, end: m.index + m[0].length });
    }
    if (hits.length < 2) return {};
    var out = {}, n = 0;
    hits.forEach(function (h, i) {
      var body = text.slice(h.end, i + 1 < hits.length ? hits[i + 1].start : undefined).trim();
      if (body && !out[h.key]) { out[h.key] = body; n++; }
    });
    return n >= 2 ? out : {};
  }
  function captionFor(card, platform) {
    var p = (card.perPlatform || {})[platform] || {};
    var text = p.raw_text || [p.hook, p.copy, p.comment_question, p.contact_line].filter(Boolean).join('\n\n') ||
      splitCaption(card.caption)[platform] || card.caption || '';
    var tags = p.hashtags !== undefined && p.hashtags !== null ? p.hashtags : card.hashtags;
    return { text: String(text), tags: (tags || []).map(String) };
  }
  /** The words "Edit the words" changes: the shown platform's own text when it has one, else the shared caption. */
  function editTarget(card, U) {
    var plats = card.platforms.length ? card.platforms : ['facebook'];
    var cur = has(plats, (U || {}).platform) ? U.platform : plats[0];
    var own = (card.perPlatform || {})[cur];
    if ((own && Object.keys(own).length) || splitCaption(card.caption)[cur]) return { platform: cur, text: captionFor(card, cur).text };
    return { platform: null, text: card.caption || '' };
  }
  /** A day + time the person typed, on their own clock: null when fine, else one plain sentence. Clocks change on
      some days: a time that does not exist (spring) or happens twice (autumn) is refused, never silently shifted. */
  function momentProblem(date, time) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date || ''), t = /^(\d{2}):(\d{2})$/.exec(time || '');
    if (!m || !t) return 'Pick a day and a time.';
    var d = +m[3], h = +t[1], mi = +t[2], x = new Date(+m[1], +m[2] - 1, d, h, mi), HOUR = 3600000;
    if (isNaN(x.getTime()) || x.getHours() !== h || x.getMinutes() !== mi || x.getDate() !== d) {
      return 'That time does not exist on that day because the clocks change. Pick another time.';
    }
    var a = new Date(x.getTime() - HOUR), b = new Date(x.getTime() + HOUR);
    if ((a.getHours() === h && a.getMinutes() === mi) || (b.getHours() === h && b.getMinutes() === mi)) {
      return 'That time happens twice on that day because the clocks change. Pick another time.';
    }
    return null;
  }
  /** What this person can do to this card now. The server decides; this only reads its answer. */
  function verbsFor(card) {
    if (card.readOnly) return [];
    var v = [], s = card.state, person = card.role && card.role !== 'agent';
    // The customer (business owner or their delegate) approves; the manager side (role 'team') writes and shares.
    var customer = card.role === 'owner' || card.role === 'delegate';
    if (card.canApprove) { v.push('approve'); v.push('reject'); }
    if (person && s === 'approved' && card.approvedByMe) v.push('unapprove');
    if (person && s === 'approved' && card.releasable) v.push('release');
    if (person && has(['draft', 'revised', 'changes_requested'], s)) v.push('send');
    if (person && has(['draft', 'awaiting_approval', 'approved', 'changes_requested', 'revised'], s)) v.push('changes');
    if (person && (has(PRE_PUBLISH, s) || s === 'expired')) v.push('schedule');
    if (person && !customer && card.canEdit) { v.push('edit'); v.push('picture'); }
    if (person && !customer && has(PRE_PUBLISH, s)) v.push('share');
    if (person) v.push('comment');
    if (person && (has(PRE_PUBLISH, s) || s === 'expired')) v.push('withdraw');
    if (person && s === 'withdrawn') v.push('restore');
    // every post, in every state, can be copied: as it is, with a new date, or reworked by the agent
    if (person) { v.push('reuse'); v.push('repost'); v.push('remix'); v.push('repeat'); }
    return v;
  }
  /** The tab a person lands on: what needs them first, else what is in flight, else everything. */
  function firstView(counts, role) {
    counts = counts || {};
    if (counts.needs_me) return 'needs_me';
    if (role !== 'owner' && role !== 'delegate') {
      if (counts.changes) return 'changes';
      if (counts.waiting) return 'waiting';
    }
    return 'all';
  }

  // ── pieces (pure: every value escaped, returns HTML strings) ─────────────────────────────────────
  var IC = {
    check: '<path d="M20 6L9 17l-5-5"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16v4z"/><path d="M13.5 6.5l4 4"/>',
    comment: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1.1-4.6A8 8 0 1 1 21 12z"/>',
    send: '<path d="M4 12l16-8-6 16-3-7-7-1z"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="M21 16l-5-5-8 9"/>',
    play: '<path d="M8 5l11 7-11 7V5z"/>',
    inbox: '<path d="M3 13l3-8h12l3 8v6H3v-6z"/><path d="M3 13h5l1 3h6l1-3h5"/>',
    done: '<path d="M2 12l5 5L18 6"/><path d="M12 17l1 1L23 7"/>',
    lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    alert: '<path d="M12 4l9 16H3l9-16z"/><path d="M12 10v4M12 17v.5"/>',
    history: '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/><path d="M12 8v4l3 2"/>',
    chev: '<path d="M6 9l6 6 6-6"/>',
    prev: '<path d="M15 6l-6 6 6 6"/>', next: '<path d="M9 6l6 6-6 6"/>',
    calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    upload: '<path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/>',
    feed: '<rect x="4" y="4" width="16" height="7" rx="1.5"/><rect x="4" y="14" width="16" height="6" rx="1.5"/>'
  };
  function svg(name) {
    return '<svg class="jbs-i" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' + (IC[name] || '') + '</svg>';
  }
  function pillHtml(kind, label) { return '<span class="jbs-pill jbs-pill--' + kind + '">' + esc(label) + '</span>'; }
  function stagePill(card) {
    var s = STAGE[card.state] || ['neutral', card.state.replace(/_/g, ' ')];
    return pillHtml(s[0], s[1]);
  }
  function emptyHtml(icon, title, note, action) {
    return '<div class="jbs-card jbs-empty">' + svg(icon) + '<div class="jbs-empty__title">' + esc(title) + '</div>' +
      (note ? '<div class="jbs-empty__note">' + esc(note) + '</div>' : '') + (action || '') + '</div>';
  }
  /** A picture that did not go up is kept; `id` '' is the new-post form. */
  function retryHtml(id) {
    return '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-retry="' + (id || 'compose') + '">Try the same file again</button>';
  }

  function noteHtml(text, kind) {
    return '<div class="jbs-note' + (kind ? ' jbs-note--' + kind : '') + '" role="' + (kind === 'bad' ? 'alert' : 'status') +
      '">' + svg(kind === 'bad' || kind === 'warn' ? 'alert' : 'clock') + '<span>' + esc(text) + '</span></div>';
  }

  function tabsHtml(S) {
    var counts = S.counts || {};
    var h = VIEWS.filter(function (v) { return !v[2] || counts[v[0]] || S.view === v[0]; }).map(function (v) {
      var on = S.view === v[0], n = counts[v[0]] || 0;
      return '<button type="button" role="tab" class="jbs-chip' + (on ? ' is-active' : '') + '" aria-selected="' + on +
        '" data-jbs-view="' + v[0] + '">' + esc(v[1]) + '<span class="jbs-chip__count">' + n + '</span></button>';
    }).join('');
    return '<div class="jbs-filterbar" role="tablist" aria-label="Posts by stage">' + h + '</div>';
  }

  function mediaHtml(card, U) {
    var n = card.media.length, i = Math.min(Math.max(((U || {}).slide) || 0, 0), Math.max(n - 1, 0));
    var m = card.media[i];
    if (!m) {
      return '<div class="jbs-media jbs-media--none">' + svg('image') + '<span>No picture yet</span></div>';
    }
    var id = esc(card.id);
    var more = n > 1 ? '<span class="jbs-media__count">' + (i + 1) + ' of ' + n + '</span>' +
      '<button type="button" class="jbs-slide jbs-slide--prev" data-jbs-slide="' + id + '" data-jbs-dir="-1" aria-label="Previous picture"' + (i === 0 ? ' disabled' : '') + '>' + svg('prev') + '</button>' +
      '<button type="button" class="jbs-slide jbs-slide--next" data-jbs-slide="' + id + '" data-jbs-dir="1" aria-label="Next picture"' + (i === n - 1 ? ' disabled' : '') + '>' + svg('next') + '</button>' : '';
    if (m.kind === 'video') {
      return '<div class="jbs-media"><video src="' + esc(m.src) + '" controls preload="metadata" playsinline></video>' +
        more + '</div>';
    }
    return '<div class="jbs-media"><a class="jbs-media__open" href="' + esc(m.src) + '" target="_blank" rel="noopener" aria-label="Open the picture full size">' +
      '<img src="' + esc(previewSrc(m.src)) + '" alt="' + esc(m.alt || ('Picture for ' + card.title)) + '" loading="lazy" decoding="async"></a>' +
      more + '</div>';
  }

  // Use the same hashtag spelling in the feed and the customer's plain-text review.
  function tagLine(tags) {
    return tags.map(function (t) { return t.charAt(0) === '#' ? t : '#' + t; }).join(' ');
  }

  function captionHtml(card, U) {
    var plats = card.platforms.length ? card.platforms : ['facebook'];
    var cur = has(plats, U.platform) ? U.platform : plats[0];
    var cap = captionFor(card, cur);
    var seg = plats.length > 1 ? '<div class="jbs-seg" role="tablist" aria-label="Platform">' + plats.map(function (p) {
      var on = p === cur;
      return '<button type="button" role="tab" class="jbs-seg__btn' + (on ? ' is-active' : '') + '" aria-selected="' + on +
        '" data-jbs-platform="' + esc(p) + '" data-jbs-id="' + esc(card.id) + '">' + esc(PLATFORM[p] || p) + '</button>';
    }).join('') + '</div>' : '<div class="jbs-meta">' + esc(PLATFORM[cur] || cur) + '</div>';
    var hint = plats.length > 1 ? '<p class="jbs-hint jbs-tabhint">Each tab is the words for that platform. Pick one to read it' + (has(verbsFor(card), 'edit') ? '; use Edit the words to change it.' : '.') + '</p>' : '';
    var long = cap.text.length > 320 || cap.text.split('\n').length > 6;
    var body = cap.text
      ? '<p class="jbs-caption' + (long && !U.expanded ? ' is-clamped' : '') + '">' + esc(cap.text) + '</p>'
      : '<p class="jbs-caption jbs-caption--none">No words written for ' + esc(PLATFORM[cur] || cur) + ' yet.</p>';
    var tags = cap.tags.length ? '<p class="jbs-tags">' + esc(tagLine(cap.tags)) + '</p>' : '';
    var toggle = long ? '<button type="button" class="jbs-link" data-jbs-expand="' + esc(card.id) + '" aria-expanded="' +
      !!U.expanded + '">' + (U.expanded ? 'Show less' : 'Read the whole post') + '</button>' : '';
    // like a real Facebook post: the words come first and can be edited right where they are
    if (U.form === 'edit') return seg + hint + formHtml(card, U);
    var editLink = has(verbsFor(card), 'edit') ? '<button type="button" class="jbs-link jbs-link--row" data-jbs-verb="edit" data-jbs-id="' + esc(card.id) + '">' +
      svg('edit') + '<span>Edit the words' + (plats.length > 1 ? ' for ' + esc(PLATFORM[cur] || cur) : '') + '</span></button>' : '';
    return seg + hint + body + toggle + tags + editLink;
  }

  function factsHtml(card, now) {
    var f = [];
    if (card.scheduledAt) f.push([card.state === 'in_postiz' ? 'Planned for' : 'Goes out', timeLabel(card.scheduledAt, now)]);
    else if (card.postBy) f.push(['Post by', dayLabel(card.postBy, now)]);
    if (card.approveBy && card.state === 'awaiting_approval') f.push(['Answer by', dayLabel(card.approveBy, now)]);
    if (card.occasion) f.push(['For', card.occasion]);
    if (card.publishedAt && card.state === 'published') f.push(['Went out', timeLabel(card.publishedAt, now)]);
    var m = card.state === 'published' ? card.metrics : null;
    if (m && m.reach !== undefined) f.push(['Reached', m.reach === 1 ? '1 person' : m.reach + ' people']);
    if (m && m.likes !== undefined) f.push(['Likes', String(m.likes)]);
    if (m && m.comments !== undefined) f.push(['Comments', String(m.comments)]);
    if (m && m.shares) f.push(['Shares', String(m.shares)]);
    if (!f.length) return '';
    return '<dl class="jbs-facts">' + f.map(function (x) {
      return '<div><dt>' + esc(x[0]) + '</dt><dd>' + esc(x[1]) + '</dd></div>';
    }).join('') + '</dl>';
  }

  /** Where the post is live, or that it did not go out. Plain words; the details are the team's. */
  function liveHtml(card) {
    if (card.state === 'failed' && card.postizError) {
      return noteHtml('This post did not go out. Your team has been told and will fix it.', 'warn');
    }
    if (card.state !== 'published' || !card.liveUrl) return '';
    return '<a class="jbs-link jbs-link--row" href="' + esc(card.liveUrl) + '" target="_blank" rel="noopener noreferrer">' +
      svg('send') + '<span>See it on ' + esc(platformName(card.liveUrl)) + '</span></a>' +
      (card.liveVerified ? '' : '<p class="jbs-next"><span>Being checked on the page</span></p>');
  }

  function dateLinkHtml(card, U) {
    if (U.form || !has(verbsFor(card), 'schedule')) return '';
    return '<button type="button" class="jbs-link jbs-link--row" data-jbs-verb="schedule" data-jbs-id="' + esc(card.id) + '">' +
      svg('calendar') + '<span>' + (card.state === 'expired' ? 'Pick a new date' : card.scheduledAt ? 'Change the date' : 'Set a date') + '</span></button>';
  }

  var CADENCE = { weekly: 'Once a week', monthly: 'Once a month', range: 'Once in every range of days' };
  /** The fields of a repeat (new or changing): how often, which range, what time of day, until when. */
  function repeatFields(c, id) {
    c = c || { cadence: 'weekly', window_days: 14, time_from: '09:00', time_to: '12:00', ends_on: '' };
    var opts = ['weekly', 'monthly', 'range'].map(function (k) {
      return '<option value="' + k + '"' + (c.cadence === k ? ' selected' : '') + '>' + esc(CADENCE[k]) + '</option>';
    }).join('');
    return '<label class="jbs-label" for="jbs-rc-' + id + '">How often</label>' +
      '<select id="jbs-rc-' + id + '" name="cadence" class="jbs-select">' + opts + '</select>' +
      '<label class="jbs-label" for="jbs-rd-' + id + '">Days in a range (only for a range)</label>' +
      '<input type="number" id="jbs-rd-' + id + '" name="window_days" min="2" max="366" value="' + esc(String(c.window_days || 14)) + '">' +
      '<p class="jbs-hint">A random day inside each week, month or range is chosen for you when it starts, so the posts do not land on the same day every time.</p>' +
      '<div class="jbs-when"><div><label class="jbs-label" for="jbs-rf-' + id + '">Earliest time</label>' +
      '<input type="time" id="jbs-rf-' + id + '" name="time_from" value="' + esc(c.time_from || '09:00') + '"></div>' +
      '<div><label class="jbs-label" for="jbs-rt-' + id + '">Latest time</label>' +
      '<input type="time" id="jbs-rt-' + id + '" name="time_to" value="' + esc(c.time_to || '12:00') + '"></div></div>' +
      '<label class="jbs-label" for="jbs-re-' + id + '">Stop after this day (empty = until you stop it)</label>' +
      '<input type="date" id="jbs-re-' + id + '" name="ends_on" value="' + esc(c.ends_on || '') + '">';
  }
  function formHtml(card, U) {
    var id = esc(card.id);
    if (U.form === 'changes') {
      return '<form class="jbs-form" data-jbs-form="changes" data-jbs-id="' + id + '">' +
        '<fieldset class="jbs-kinds"><legend>What should change?</legend>' + CHANGE_KINDS.map(function (k, i) {
          return '<label class="jbs-kind"><input type="radio" name="kind" value="' + k[0] + '"' + (i === 0 ? ' checked' : '') +
            '><span>' + esc(k[1]) + '</span></label>';
        }).join('') + '</fieldset>' +
        '<label class="jbs-label" for="jbs-notes-' + id + '">Tell us what you want instead</label>' +
        '<textarea id="jbs-notes-' + id + '" name="notes" rows="3" maxlength="8000" required ' +
        'placeholder="For example: mention the winter special, and use the photo of the finished attic."></textarea>' +
        '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Send the change</button>' +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Cancel</button></div></form>';
    }
    if (U.form === 'repeat') {
      return '<form class="jbs-form" data-jbs-form="repeat" data-jbs-id="' + id + '">' + repeatFields(null, id) +
        '<p class="jbs-hint">The owner approves the repeat once. Posts with the same words then go out on their own; any changed or remixed post comes back for approval. You can pause or stop it any time on the Repeating page.</p>' +
        '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Make it repeat</button>' +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Cancel</button></div></form>';
    }
    if (U.form === 'repost') {
      return '<form class="jbs-form" data-jbs-form="repost" data-jbs-id="' + id + '">' +
        '<div class="jbs-when"><div><label class="jbs-label" for="jbs-rdate-' + id + '">Day</label>' +
        '<input type="date" id="jbs-rdate-' + id + '" name="date" required value="' + esc((U.draft || {}).date || '') + '"></div>' +
        '<div><label class="jbs-label" for="jbs-rtime-' + id + '">Time</label>' +
        '<input type="time" id="jbs-rtime-' + id + '" name="time" required value="' + esc((U.draft || {}).time || '09:00') + '"></div></div>' +
        '<p class="jbs-hint">A new post with the same words and pictures is made for this day. It still needs approval before it goes out.</p>' +
        '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Make the new post</button>' +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Cancel</button></div></form>';
    }
    if (U.form === 'schedule') {
      var lp = localParts(card.scheduledAt);
      return '<form class="jbs-form" data-jbs-form="schedule" data-jbs-id="' + id + '">' +
        '<div class="jbs-when"><div><label class="jbs-label" for="jbs-date-' + id + '">Day</label>' +
        '<input type="date" id="jbs-date-' + id + '" name="date" required value="' + esc(lp.date) + '"></div>' +
        '<div><label class="jbs-label" for="jbs-time-' + id + '">Time</label>' +
        '<input type="time" id="jbs-time-' + id + '" name="time" required value="' + esc(lp.time || '09:00') + '"></div></div>' +
        '<p class="jbs-hint">' + (card.state === 'expired' ? 'A new day brings this post back so it can be approved and sent. ' : '') + 'Your own time. Moving the date does not need a new approval.</p>' +
        '<label class="jbs-label" for="jbs-snote-' + id + '">Note about the date (optional)</label>' +
        '<textarea id="jbs-snote-' + id + '" name="note" rows="2" maxlength="4000" ' +
        'placeholder="For example: post this before the Saturday open house."></textarea>' +
        '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Save the date</button>' +
        (card.scheduledAt || card.postBy ? '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cleardate="' + id + '">Clear the date</button>' : '') +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Cancel</button></div></form>';
    }
    if (U.form === 'edit') {
      var tg = editTarget(card, U);
      return '<form class="jbs-form" data-jbs-form="edit" data-jbs-id="' + id + '">' +
        '<label class="jbs-label" for="jbs-words-' + id + '">' + esc(tg.platform ? 'The words for ' + (PLATFORM[tg.platform] || tg.platform) : 'The words') + '</label>' +
        '<textarea id="jbs-words-' + id + '" name="words" rows="8" maxlength="50000" required>' + esc(tg.text) + '</textarea>' +
        '<p class="jbs-hint">Saving makes a new version. ' + (card.state === 'draft' ? 'It stays a draft.' : 'It goes back to the owner for approval.') + '</p>' +
        '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Save the words</button>' +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Cancel</button></div></form>';
    }
    if (U.form === 'picture') {
      var busyUp = U.uploading;
      return '<div class="jbs-form" data-jbs-picture="' + id + '">' +
        '<div class="jbs-label">Use a different picture</div>' +
        '<label class="jbs-btn jbs-btn--ghost jbs-file' + (busyUp ? ' is-busy' : '') + '">' + svg('upload') +
        '<span>' + (busyUp ? 'Uploading' : 'Upload a picture or video') + '</span>' +
        '<input type="file" accept="image/*,video/mp4,video/quicktime" data-jbs-card-file="' + id + '"' + (busyUp ? ' disabled' : '') + '></label>' +
        '<p class="jbs-hint">It replaces the current picture and goes back to the owner for approval. The old one stays in the history.</p>' +
        '</div>' +
        '<form class="jbs-form" data-jbs-form="picture" data-jbs-id="' + id + '">' +
        '<fieldset class="jbs-kinds"><legend>Or ask for one</legend>' +
        '<label class="jbs-kind"><input type="radio" name="mode" value="regenerate" checked><span>A brand new picture</span></label>' +
        '<label class="jbs-kind"><input type="radio" name="mode" value="edit"><span>Change this picture</span></label></fieldset>' +
        '<label class="jbs-label" for="jbs-pnotes-' + id + '">What should the picture show?</label>' +
        '<textarea id="jbs-pnotes-' + id + '" name="notes" rows="3" maxlength="8000" required ' +
        'placeholder="For example: a finished attic with the truck in the driveway, brighter colours, our logo bottom right."></textarea>' +
        '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Ask for the picture</button>' +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Cancel</button></div></form>';
    }
    if (U.form === 'reject') {
      return '<form class="jbs-form" data-jbs-form="reject" data-jbs-id="' + id + '">' +
        '<label class="jbs-label" for="jbs-why-' + id + '">Why are you turning this post down?</label>' +
        '<textarea id="jbs-why-' + id + '" name="reason" rows="3" maxlength="4000" required ' +
        'placeholder="For example: we do not post prices, and this offer has ended."></textarea>' +
        '<p class="jbs-hint">The post is kept, it just will not go out. Your reason helps the team get the next one right.</p>' +
        '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Turn it down</button>' +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Cancel</button></div></form>';
    }
    if (U.form === 'share') {
      var sh = U.shared;
      return '<div class="jbs-form" data-jbs-share="' + id + '">' +
        '<div class="jbs-label">Send this post to a customer to approve</div>' +
        (sh ? '<p class="jbs-hint">Copy this link and text it. It opens this one post, no sign-in, until ' + esc(dayLabel(sh.expires_at, new Date())) + '. It is shown only now.</p>' + (sh.note ? '<p class="jbs-hint">' + esc(sh.note) + '</p>' : '') +
          '<input type="text" readonly class="jbs-sharelink" value="' + esc(sh.url) + '" aria-label="Review link" data-jbs-select="1">' +
          '<div class="jbs-actions"><button type="button" class="jbs-btn jbs-btn--primary" data-jbs-copy="' + id + '">' + svg('send') + '<span>' + (U.copied ? 'Copied' : 'Copy the link') + '</span></button>' +
          '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Done</button></div>'
          : '<p class="jbs-hint">Makes a private link to a frozen copy of this post. The customer can approve or ask for changes; their answer shows in Notes and history.</p>' +
          '<div class="jbs-actions"><button type="button" class="jbs-btn jbs-btn--primary" data-jbs-mint="' + id + '"' + (U.busy ? ' disabled' : '') + '>' +
          (U.busy === 'share' ? 'Making the link' : 'Make the link') + '</button>' +
          '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Cancel</button></div>') +
        '</div>';
    }
    if (U.form === 'comment') {
      return '<form class="jbs-form" data-jbs-form="comment" data-jbs-id="' + id + '">' +
        '<label class="jbs-label" for="jbs-text-' + id + '">Add a note for the team</label>' +
        '<textarea id="jbs-text-' + id + '" name="text" rows="2" maxlength="4000" required></textarea>' +
        '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Post the note</button>' +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cancel="' + id + '">Cancel</button></div></form>';
    }
    return '';
  }

  /** One plain sentence when this post's own date or queue place cannot change (the server says so); copying always works. */
  function whyLimited(card, verbs) {
    if (has(verbs, 'schedule') && (has(verbs, 'withdraw') || card.state === 'withdrawn')) return '';
    var s = card.state;
    if (s === 'published') return 'This post already went out, so its date cannot change. Reuse, remix or repost it to send it again.';
    if (s === 'rejected') return 'This post was turned down, so it has no date to change. Reuse, remix or repost it to start a new one.';
    if (s === 'withdrawn') return 'This post is out of the queue, so its date cannot change until it is put back. Reuse, remix or repost it to start a new one.';
    if (s === 'failed') return 'This post could not be sent, so its date cannot change. Reuse, remix or repost it to try again.';
    return 'This post is already with the scheduler, so its date cannot change here. Reuse, remix or repost it to make another.';
  }

  /** Someone on the manager side sees no Approve button: say who approves, and what this person can do meanwhile. */
  function whoApproves(card, verbs) {
    if (card.role !== 'team' || card.state !== 'awaiting_approval' || has(verbs, 'approve')) return '';
    return has(verbs, 'changes') ? 'The owner approves this post. You can ask for changes.' : 'The owner approves this post.';
  }

  function actionsHtml(card, U) {
    if (U.form) return '';
    var verbs = verbsFor(card), id = esc(card.id), busy = U.busy, h = [];
    function btn(verb, kind, icon, label, busyLabel) {
      var on = busy === verb;
      return '<button type="button" class="jbs-btn jbs-btn--' + kind + '" data-jbs-verb="' + verb + '" data-jbs-id="' + id + '"' +
        (busy ? ' disabled' : '') + (on ? ' aria-busy="true"' : '') + '>' + svg(icon) + '<span>' + (on ? busyLabel : label) +
        '</span></button>';
    }
    if (has(verbs, 'approve')) h.push(btn('approve', 'primary', 'check', 'Approve', 'Approving'));
    if (has(verbs, 'release')) h.push(btn('release', 'primary', 'send', 'Send to the scheduler', 'Sending'));
    if (has(verbs, 'unapprove')) h.push(btn('unapprove', 'ghost', 'refresh', 'Undo my approval', 'Undoing'));
    if (has(verbs, 'restore')) h.push(btn('restore', 'primary', 'refresh', 'Put it back', 'Putting back'));
    if (has(verbs, 'send')) h.push(btn('send', has(verbs, 'approve') ? 'ghost' : 'primary', 'send', 'Send for approval', 'Sending'));
    if (has(verbs, 'changes')) h.push(btn('changes', 'ghost', 'edit', 'Ask for changes', 'Ask for changes'));
    if (has(verbs, 'picture')) h.push(btn('picture', 'ghost', 'image', 'Change the picture', 'Working'));
    if (has(verbs, 'share')) h.push(btn('share', 'ghost', 'send', 'Send to a customer', 'Send to a customer'));
    if (has(verbs, 'comment')) h.push(btn('comment', 'ghost', 'comment', 'Add a note', 'Add a note'));
    if (has(verbs, 'reject')) h.push(btn('reject', 'ghost', 'alert', 'Turn it down', 'Turn it down'));
    if (has(verbs, 'withdraw')) h.push(btn('withdraw', 'ghost', 'inbox', 'Take it out', 'Taking out'));
    if (has(verbs, 'reuse')) h.push(btn('reuse', 'ghost', 'refresh', 'Reuse as a new post', 'Copying'));
    if (has(verbs, 'repost')) h.push(btn('repost', 'ghost', 'calendar', 'Repost on a new date', 'Repost on a new date'));
    if (has(verbs, 'remix')) h.push(btn('remix', 'ghost', 'edit', 'Remix with your agent', 'Asking'));
    if (has(verbs, 'repeat')) h.push(btn('repeat', 'ghost', 'refresh', 'Repeat this post', 'Repeat this post'));
    if (!h.length) return '';
    var why = whyLimited(card, verbs), who = whoApproves(card, verbs);
    return '<div class="jbs-actions">' + h.join('') + '</div>' + (who ? '<p class="jbs-hint" data-jbs-who>' + esc(who) + '</p>' : '') +
      (why ? '<p class="jbs-hint" data-jbs-why>' + esc(why) + '</p>' : '');
  }

  function threadHtml(card, U, now) {
    var d = U.detail, id = esc(card.id);
    var head = '<button type="button" class="jbs-link jbs-link--row" data-jbs-thread="' + id + '" aria-expanded="' + !!U.thread + '">' +
      svg('history') + '<span>' + (U.thread ? 'Hide notes and history' : 'Notes and history') + '</span></button>';
    if (!U.thread) return head;
    if (U.detailFail) return head + noteHtml('The notes could not be loaded. Try again in a minute.', 'warn');
    if (!d) return head + '<div class="jbs-thread"><div class="jbs-skel jbs-skel--line"></div><div class="jbs-skel jbs-skel--line"></div></div>';
    var rows = [];
    var CH = { warn: 'warn', info: 'info', bad: 'bad' };
    var checks = (U.checks && U.checks.checks) || [];
    var checkHtml = U.checks ? '<div class="jbs-checks"><div class="jbs-label">Checks</div>' + (checks.length ? '<ul>' + checks.map(function (c) {
      return '<li>' + pillHtml(CH[c.level] || 'neutral', c.platform ? (PLATFORM[c.platform] || c.platform) : 'Post') + '<span>' + esc(c.says || '') + '</span></li>';
    }).join('') + '</ul>' : '<p class="jbs-hint">' + svg('check') + ' Nothing to fix.</p>') + '</div>' : '';
    var RL = { pending: ['neutral', 'Not answered yet'], approved: ['ok', 'Customer approved'], changes_requested: ['warn', 'Customer asked for changes'], commented: ['info', 'Customer left a note'] };
    var links = (U.links && U.links.links) || [];
    var linkHtml = links.length ? '<div class="jbs-checks"><div class="jbs-label">Customer review links</div><ul>' + links.map(function (l) {
      var st = RL[l.stage] || ['neutral', String(l.stage || '')];
      return '<li>' + pillHtml(st[0], st[1]) + '<span>' + esc(l.status === 'active' ? 'Open until ' + dayLabel(l.expires_at, now) : l.status === 'revoked' ? 'Closed' : 'Expired') + '</span></li>';
    }).join('') + '</ul></div>' : '';
    (d.requests || []).forEach(function (r) {
      rows.push({ at: r.at, who: 'Change asked', text: r.notes, open: r.state === 'open' });
    });
    (d.comments || []).forEach(function (c) {
      rows.push({ at: c.at, who: c.kind === 'reject_reason' ? 'Turned down' : c.kind === 'schedule_note' ? 'Date note' : 'Note', text: c.text });
    });
    rows.sort(function (a, b) { return String(a.at || '').localeCompare(String(b.at || '')); });
    if (!rows.length) return head + checkHtml + linkHtml + '<div class="jbs-thread jbs-thread--none">No notes on this post yet.</div>';
    return head + checkHtml + linkHtml + '<ol class="jbs-thread">' + rows.map(function (r) {
      return '<li><div class="jbs-thread__h"><b>' + esc(r.who) + '</b>' + (r.open ? pillHtml('warn', 'Open') : '') +
        '<time>' + esc(timeLabel(r.at, now)) + '</time></div><p>' + esc(r.text || '') + '</p></li>';
    }).join('') + '</ol>';
  }

  function cardHtml(card, U, now) {
    U = U || {};
    var id = esc(card.id);
    var badges = stagePill(card) + (card.version && card.version > 1 ? pillHtml('neutral', 'Version ' + card.version) : '') +
      (card.readOnly ? pillHtml('neutral', 'View only') : '');
    var msg = U.fail ? noteHtml(U.fail, 'bad') + (U.unsent && U.unsent.why === U.fail ? retryHtml(id) : '')
      : (U.notice ? noteHtml(U.notice, 'ok') : '');
    var gone = card.state === 'expired' ? noteHtml('This post was not posted. Its must-go-out-by date' + (card.postBy ? ' (' + dayLabel(card.postBy, now) + ')' : '') +
      ' passed before it was approved, so nothing was sent. ' + (has(verbsFor(card), 'schedule') ? 'Pick a new date to bring it back, or take it out.' : 'Ask the team for a new date.'), 'bad') : '';
    var pastDate = card.state !== 'expired' && card.scheduledAt && has(PRE_PUBLISH, card.state) && new Date(card.scheduledAt) < (now || new Date())
      ? noteHtml('The date on this post has passed. ' + (has(verbsFor(card), 'schedule') ? 'Change it or clear it.' : ''), 'warn') : '';
    var next = card.nextStep ? '<p class="jbs-next">' + svg('clock') + '<span>' + esc(card.nextStep) + '</span></p>' : '';
    return '<article class="jbs-card jbs-post" data-jbs-card="' + id + '" data-jbs-state="' + esc(card.state) + '" aria-labelledby="jbs-t-' + id + '">' +
      '<div class="jbs-post__body">' +
      '<header class="jbs-post__head"><h3 class="jbs-post__title" id="jbs-t-' + id + '">' + esc(card.title) + '</h3>' +
      '<div class="jbs-post__badges">' + badges + '</div></header>' +
      gone + pastDate + captionHtml(card, U) + mediaHtml(card, U) + factsHtml(card, now) + liveHtml(card) + dateLinkHtml(card, U) +
      (card.note ? '<p class="jbs-teamnote"><b>From the team</b> ' + esc(card.note) + '</p>' : '') +
      next + msg + actionsHtml(card, U) + (U.form === 'edit' ? '' : formHtml(card, U)) +
      (card.readOnly ? '' : threadHtml(card, U, now)) +
      '</div></article>';
  }

  var EMPTY = {
    needs_me: ['done', 'You are all caught up', 'Nothing is waiting for your approval right now.'],
    waiting: ['inbox', 'Nothing is waiting on the owner', 'Posts sent for approval show here until they are answered.'],
    changes: ['done', 'No changes are open', 'When someone asks for a change, the post shows here until it is fixed.'],
    approved: ['inbox', 'No approved posts yet', 'Approved posts wait here until they are scheduled.'],
    scheduled: ['inbox', 'Nothing is scheduled', 'Approved posts show here once they have a date.'],
    published: ['inbox', 'Nothing has been published yet', 'Posts that went out show here.'],
    drafts: ['inbox', 'No drafts', 'New posts start here before they are sent for approval.'],
    all: ['inbox', 'No posts yet', 'Posts made for this business will show here.']
  };

  function skeletonHtml() {
    var one = '<div class="jbs-card jbs-post jbs-post--skel" aria-hidden="true"><div class="jbs-media jbs-skel"></div>' +
      '<div class="jbs-post__body"><div class="jbs-skel jbs-skel--title"></div><div class="jbs-skel jbs-skel--line"></div>' +
      '<div class="jbs-skel jbs-skel--line"></div><div class="jbs-skel jbs-skel--short"></div></div></div>';
    return '<div class="jbs-list" aria-busy="true"><span class="jbs-sr">Loading your posts</span>' + one + one + '</div>';
  }

  function listHtml(S, now) {
    if (S.gate === 'signin') {
      return emptyHtml('lock', 'Sign in to see your posts', 'Your session has ended. Sign in and this page comes back.',
        '<a class="jbs-btn jbs-btn--primary" href="' + esc(S.signInHref || '/') + '">Sign in</a>');
    }
    if (S.gate === 'off') {
      return emptyHtml('inbox', 'Post approvals are not switched on yet',
        'Ask your team to turn on Social Media for this business. Your posts will show here once it is on.');
    }
    if (S.gate === 'denied') {
      return emptyHtml('lock', 'This page belongs to another business', 'You are signed in, but not to this business.');
    }
    if (S.gate === 'error') {
      return emptyHtml('alert', 'Your posts could not be loaded', 'Nothing is lost. Try again in a minute.',
        '<button type="button" class="jbs-btn jbs-btn--primary" data-jbs-refresh="1">' + svg('refresh') + '<span>Try again</span></button>');
    }
    if (!S.loaded) return skeletonHtml();
    var cards = S.cards.filter(function (c) { return S.view === 'all' || c.view === S.view; });
    var banner = (S.settings && S.settings.pause_all
      ? noteHtml('Posting is paused for this business. Approved posts are held until it is switched back on.', 'warn') : '') +
      (S.settings && S.settings.publisher_mode === 'dry_run' && !S.settings.pause_all
        ? (S.settings.draft_push === true
          ? noteHtml('Approved posts go to Postiz as drafts. Nothing is published until someone schedules it there.', 'ok')
          : noteHtml('Practice mode is on. Approved posts stay here; nothing is sent to Postiz.', 'ok')) : '');
    if (!cards.length) {
      var e = EMPTY[S.view] || EMPTY.all;
      return banner + emptyHtml(e[0], e[1], e[2]);
    }
    var ready = cards.filter(function (c) { return c.canApprove && c.version !== null; });
    var bulk = S.view === 'needs_me' && ready.length > 1
      ? '<div class="jbs-bulk"><button type="button" class="jbs-btn jbs-btn--primary" data-jbs-bulk="1"' + (S.bulkBusy ? ' disabled aria-busy="true"' : '') + '>' +
        svg('done') + '<span>' + (S.bulkBusy ? 'Approving' : 'Approve all ' + ready.length + ' shown') + '</span></button>' +
        (S.bulkNote ? noteHtml(S.bulkNote, S.bulkBad ? 'warn' : 'ok') : '') + '</div>' : (S.bulkNote ? noteHtml(S.bulkNote, S.bulkBad ? 'warn' : 'ok') : '');
    return banner + bulk + '<div class="jbs-list">' + cards.map(function (c) { return cardHtml(c, S.ui[c.id], now); }).join('') + '</div>';
  }

  function modeHtml(S) {
    return '<div class="jbs-seg jbs-modes" role="tablist" aria-label="View">' + [['feed', 'feed', 'Posts'], ['calendar', 'calendar', 'Calendar'], ['repeating', 'refresh', 'Repeating']].map(function (m) {
      var on = S.mode === m[0];
      return '<button type="button" role="tab" class="jbs-seg__btn' + (on ? ' is-active' : '') + '" aria-selected="' + on +
        '" data-jbs-mode="' + m[0] + '">' + svg(m[1]) + '<span>' + m[2] + '</span></button>';
    }).join('') + '</div>';
  }
  function pauseBtn(S) {
    if (!S.loaded || S.gate || S.role !== 'owner') return '';
    var on = !!(S.settings && S.settings.pause_all);
    return '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-pause="' + (on ? 'resume' : 'pause') + '" aria-pressed="' + on + '"' + (S.pauseBusy ? ' disabled' : '') + '>' +
      svg(on ? 'send' : 'lock') + '<span>' + (on ? 'Resume posting' : 'Pause all posting') + '</span></button>';
  }
  function practiceBtn(S) {
    if (!S.loaded || S.gate || S.role !== 'owner' || !S.settings || S.settings.publisher_mode === undefined) return '';
    var on = S.settings.publisher_mode === 'dry_run';
    return '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-practice="1" aria-pressed="' + on + '"' + (S.practiceBusy ? ' disabled' : '') + '>' +
      svg(on ? 'lock' : 'send') + '<span>' + (on ? 'Stop sending to Postiz' : 'Send approved posts to Postiz as drafts') + '</span></button>';
  }
  function canCompose(S) { return S.loaded && !S.gate && S.role && S.role !== 'agent'; }
  function newPostBtn(S) {
    if (!canCompose(S) || (S.compose && S.compose.open)) return '';
    return '<button type="button" class="jbs-btn jbs-btn--primary" data-jbs-compose="">' + svg('plus') + '<span>New post</span></button>';
  }

  /** The body under the head: the calendar, or the stage tabs + the feed. Gates and loading win over both. */
  function bodyHtml(S, now) {
    if (S.gate || !S.loaded) return listHtml(S, now);
    if (S.mode === 'calendar') return calendarHtml(S, now);
    if (S.mode === 'repeating') return seriesHtml(S);
    return tabsHtml(S) + listHtml(S, now);
  }

  function headHtml(S, variant) {
    var stamp = S.loadedAt ? 'Updated ' + new Date(S.loadedAt).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : '';
    var refresh = '<button type="button" class="jbs-btn jbs-btn--ghost jbs-btn--icon" data-jbs-refresh="1" aria-label="Refresh the posts">' +
      svg('refresh') + '</button>';
    var sync = '<div class="jbs-sync"><span class="jbs-sync__stamp' + (S.stale ? ' is-stale' : '') + '" aria-live="polite">' +
      esc(S.stale ? 'Could not refresh. Showing the last copy.' : stamp) + '</span>' + refresh + pauseBtn(S) + practiceBtn(S) + newPostBtn(S) + '</div>';
    var flash = S.flash ? noteHtml(S.flash, 'ok') : '';
    if (variant === 'hub') return '<div class="jbs-head jbs-head--hub">' + sync + '</div>' + flash;
    var n = (S.counts || {}).needs_me || 0;
    var sub = !S.loaded ? 'Approve what goes out for your business.'
      : n ? plural(n, 'post is', 'posts are') + ' waiting for your answer.'
        : 'Nothing goes out until the owner says yes.';
    return '<div class="jbs-head"><div class="jbs-head__titles"><div class="jbs-eyebrow">Social Media</div>' +
      '<h1 class="jbs-title">Your posts</h1><p class="jbs-sub">' + esc(sub) + '</p></div>' + sync + '</div>' +
      (S.loaded && !S.gate ? modeHtml(S) : '') + flash;
  }

  // ── the composer ("New post") ────────────────────────────────────────────────────────────────────
  function composeHtml(S) {
    var C = S.compose;
    if (!C || !C.open || !canCompose(S)) return '';
    var plats = composePlatforms(S.channels, S.settings);
    var media = C.media
      ? '<div class="jbs-pick">' + (C.media.kind === 'video'
        ? '<video src="' + esc(C.media.url) + '" controls preload="metadata" playsinline></video>'
        : '<img src="' + esc(C.media.url) + '" alt="The picture for this post">') +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-unpick="1">Remove the picture</button></div>'
      : '<label class="jbs-btn jbs-btn--ghost jbs-file' + (C.uploading ? ' is-busy' : '') + '">' + svg('upload') +
        '<span>' + (C.uploading ? 'Uploading' : 'Add a picture or video') + '</span>' +
        '<input type="file" accept="image/*,video/mp4,video/quicktime" data-jbs-file="1"' + (C.uploading ? ' disabled' : '') + '></label>';
    var where = plats.map(function (p) {
      var names = ((S.channels && S.channels.byPlatform) || {})[p];
      var hint = names ? names.join(', ') : (S.channels && S.channels.known ? 'Not connected yet' : 'Connection not checked');
      return '<label class="jbs-kind jbs-kind--wide"><input type="checkbox" name="platform" value="' + p + '" checked>' +
        '<span><b>' + esc(PLATFORM[p]) + '</b><small>' + esc(hint) + '</small></span></label>';
    }).join('');
    var fbOff = S.channels && S.channels.known && !S.channels.byPlatform.facebook;
    return '<form class="jbs-card jbs-compose" data-jbs-form="compose" aria-labelledby="jbs-compose-h">' +
      '<h2 class="jbs-compose__h" id="jbs-compose-h">New post</h2>' +
      '<div class="jbs-compose__grid"><div class="jbs-compose__main">' +
      '<label class="jbs-label" for="jbs-c-title">Title</label>' +
      '<input type="text" id="jbs-c-title" name="title" maxlength="300" required autocomplete="off" placeholder="Winter attic special">' +
      '<p class="jbs-hint">A short name so you can find it. Only your team sees it.</p>' +
      '<label class="jbs-label" for="jbs-c-caption">Words</label>' +
      '<textarea id="jbs-c-caption" name="caption" rows="6" maxlength="60000" placeholder="What should the post say?"></textarea>' +
      '</div><div class="jbs-compose__side">' +
      '<div class="jbs-label">Picture</div>' + media +
      (C.uploadFail ? noteHtml(C.uploadFail, 'bad') + (C.unsent ? retryHtml('') : '') : '') +
      '<fieldset class="jbs-kinds"><legend>Where</legend>' + where + '</fieldset>' +
      (fbOff ? '<p class="jbs-hint">Facebook is not connected yet. You can plan the post now; it waits here until Facebook is connected.</p>' : '') +
      '<p class="jbs-hint">More platforms show here as they are connected.</p>' +
      '<div class="jbs-when"><div><label class="jbs-label" for="jbs-c-date">Day</label>' +
      '<input type="date" id="jbs-c-date" name="date" value="' + esc(C.date || '') + '"></div>' +
      '<div><label class="jbs-label" for="jbs-c-time">Time</label>' +
      '<input type="time" id="jbs-c-time" name="time" value="' + esc(C.date ? '09:00' : '') + '"></div></div>' +
      '<p class="jbs-hint">Leave the day empty to decide later.</p>' +
      '</div></div>' +
      (C.fail ? noteHtml(C.fail, 'bad') : '') +
      '<p class="jbs-hint jbs-compose__rule">' + svg('lock') + '<span>Nothing goes out until the owner approves it.</span></p>' +
      '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary" name="send" value="1"' + (C.busy ? ' disabled' : '') + '>' +
      svg('send') + '<span>' + (C.busy === 'send' ? 'Sending' : 'Send for approval') + '</span></button>' +
      '<button type="submit" class="jbs-btn jbs-btn--ghost" name="send" value="0"' + (C.busy ? ' disabled' : '') + '>' +
      (C.busy === 'draft' ? 'Saving' : 'Save as a draft') + '</button>' +
      '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-compose-close="1"' + (C.busy ? ' disabled' : '') + '>Cancel</button></div></form>';
  }

  // ── the calendar ─────────────────────────────────────────────────────────────────────────────────
  function stageKind(state) { return (STAGE[state] || ['neutral'])[0]; }
  function stageLabel(state) { return (STAGE[state] || ['neutral', String(state).replace(/_/g, ' ')])[1]; }

  function connHtml(S) {
    var ch = S.channels || { known: false, byPlatform: {} }, rows = [];
    var plats = ['facebook'].concat(Object.keys(ch.byPlatform).filter(function (p) { return p !== 'facebook'; }));
    plats.forEach(function (p) {
      var names = ch.byPlatform[p];
      rows.push('<li><b>' + esc(PLATFORM[p]) + '</b>' + (names ? pillHtml('ok', 'Connected') + '<span>' + esc(names.join(', ')) + '</span>'
        : !ch.known ? pillHtml('neutral', ch.asked ? 'Not checked' : 'Checking') + '<span>' + (ch.asked ? 'We could not check this just now.' : 'Looking now.') + '</span>'
          : pillHtml('neutral', 'Not connected yet') + '<span>Posts wait here until it is connected.</span>') + '</li>');
    });
    var pz = (S.cal.data && S.cal.data.postiz_items) || {};
    var checked = pz.as_of || pz.synced_at;
    var sync = !S.cal.loaded ? 'Looking for your scheduler…' : S.cal.fail ? 'We could not read your scheduler just now.' : pz.state === 'connected' ? 'In step with your scheduler' + (checked ? ', last checked ' + timeLabel(checked) : '') + '.'
      : pz.state === 'not_synced' ? 'Your account is linked, but its calendar has not been read yet. This calendar shows the posts planned here.'
        : pz.state === 'unknown' ? 'We could not read your scheduler just now. This calendar shows the posts planned here.'
          : 'Your scheduler is not connected yet. This calendar shows the posts planned here.';
    return '<div class="jbs-card jbs-conn"><ul>' + rows.join('') + '</ul><p class="jbs-hint">' + esc(sync) + '</p></div>';
  }

  function calendarHtml(S, now) {
    now = now || new Date();
    var cal = S.cal, days = gridDays(cal.anchor, cal.span), today = ymd(now), month = cal.anchor.getMonth();
    var items = calendarItems(cal.data);
    var title = cal.span === 'week'
      ? days[0].toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' to ' + days[6].toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' })
      : cal.anchor.toLocaleDateString([], { month: 'long', year: 'numeric' });
    var unit = cal.span === 'week' ? 'week' : 'month';
    var bar = '<div class="jbs-cal__bar"><div class="jbs-cal__nav">' +
      '<button type="button" class="jbs-btn jbs-btn--ghost jbs-btn--icon" data-jbs-cal="prev" aria-label="Previous ' + unit + '">' + svg('prev') + '</button>' +
      '<h2 class="jbs-cal__title" aria-live="polite">' + esc(title) + '</h2>' +
      '<button type="button" class="jbs-btn jbs-btn--ghost jbs-btn--icon" data-jbs-cal="next" aria-label="Next ' + unit + '">' + svg('next') + '</button></div>' +
      '<div class="jbs-cal__tools"><button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-cal="today">Today</button>' +
      '<div class="jbs-seg" role="tablist" aria-label="Calendar range">' + [['month', 'Month'], ['week', 'Week']].map(function (x) {
        var on = cal.span === x[0];
        return '<button type="button" role="tab" class="jbs-seg__btn' + (on ? ' is-active' : '') + '" aria-selected="' + on + '" data-jbs-span="' + x[0] + '">' + x[1] + '</button>';
      }).join('') + '</div></div></div>';
    var fail = cal.fail ? noteHtml('The calendar could not be loaded. Try again in a minute.', 'warn') : '';
    var max = cal.span === 'week' ? 6 : 3;
    var grid = '<div class="jbs-cal__grid' + (cal.span === 'week' ? ' jbs-cal__grid--week' : '') + (cal.loaded ? '' : ' is-loading') + '">' +
      WEEKDAYS.map(function (w) { return '<div class="jbs-cal__dow" aria-hidden="true">' + w + '</div>'; }).join('') +
      days.map(function (d) {
        var k = ymd(d), list = items[k] || [];
        var cls = 'jbs-day' + (cal.span === 'month' && d.getMonth() !== month ? ' is-out' : '') + (k === today ? ' is-today' : '') + (k === cal.sel ? ' is-sel' : '');
        var label = d.toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric' }) + ', ' + (list.length ? plural(list.length, 'post') : !cal.loaded ? 'still loading' : cal.fail ? 'not read' : 'no posts');
        return '<button type="button" class="' + cls + '" data-jbs-day="' + k + '" aria-pressed="' + (k === cal.sel) + '" aria-label="' + esc(label) + '">' +
          '<span class="jbs-day__n">' + d.getDate() + '</span>' +
          (list.length ? '<span class="jbs-day__count" aria-hidden="true">' + list.length + '</span>' : '') +
          '<span class="jbs-day__items">' + list.slice(0, max).map(function (it) {
            // a line for one of our own posts opens that post's card (the same card Approvals draws, same role gating)
            var openAttrs = it.source === 'post' ? ' role="button" tabindex="0" data-jbs-evpick="' + esc(it.id) + '" data-jbs-evday="' + k + '" aria-label="' + esc('Open post: ' + it.title) + '"' : ' aria-hidden="true"';
            return '<span class="jbs-ev jbs-ev--' + stageKind(it.state) + '"' + openAttrs + '><b>' + esc(hourLabel(it.at)) + '</b> ' + esc(it.title) + '</span>';
          }).join('') + (list.length > max ? '<span class="jbs-ev jbs-ev--more">' + (list.length - max) + ' more</span>' : '') + '</span></button>';
      }).join('') + '</div>';
    var selDate = fromYmd(cal.sel) || now, sel = items[cal.sel] || [];
    var selTitle = selDate.toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric' });
    var plan = canCompose(S) && !(S.compose && S.compose.open) && cal.sel >= today
      ? '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-compose="' + esc(cal.sel) + '">' + svg('plus') + '<span>Plan a post for this day</span></button>' : '';
    var rows = sel.length ? '<ul class="jbs-agenda__list">' + sel.map(function (it) {
      var open = cal.picked === it.id, mine = it.source === 'post';
      var card = open && mine ? S.cards.filter(function (c) { return c.id === it.id; })[0] : null;
      return '<li class="jbs-ag"><div class="jbs-ag__row"><time class="jbs-ag__time">' + esc(hourLabel(it.at)) + '</time>' +
        '<div class="jbs-ag__main"><div class="jbs-ag__title">' + esc(it.title) + '</div><div class="jbs-ag__meta">' +
        pillHtml(stageKind(it.state), stageLabel(it.state)) + '<span>' + esc((it.platforms || []).map(function (p) { return PLATFORM[p] || p; }).join(', ')) + '</span>' +
        (mine ? '' : pillHtml('neutral', 'In your scheduler')) + '</div></div>' +
        (!mine && it.url ? '<a class="jbs-btn jbs-btn--ghost" href="' + esc(it.url) + '" target="_blank" rel="noopener noreferrer">See the post</a>' : '') +
        (mine ? '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-pick="' + esc(it.id) + '" aria-expanded="' + open + '">' + (open ? 'Close' : 'Open') + '</button>' : '') +
        '</div>' + (open && mine ? (card ? cardHtml(card, S.ui[card.id], now) : noteHtml('This post could not be opened. Refresh and try again.', 'warn')) : '') + '</li>';
    }).join('') + '</ul>' : '<p class="jbs-agenda__none">' + (!cal.loaded ? 'Getting your posts…' : cal.fail ? 'The posts for this day could not be read.' : 'Nothing is planned for this day.') + '</p>';
    var agenda = '<section class="jbs-card jbs-agenda" aria-label="Posts on ' + esc(selTitle) + '"><header class="jbs-agenda__head"><h3>' + esc(selTitle) + '</h3>' + plan + '</header>' + rows + '</section>';
    return bar + fail + grid + agenda + connHtml(S);
  }

  // ── the backend (same-origin, the session the page already has) ──────────────────────────────────
  function SocError(status, body) {
    body = body || {};
    this.name = 'SocError';
    this.status = status;
    this.code = body.code || 'http_' + status;
    this.message = body.error || 'That did not go through. Try again in a minute.';
    this.body = body;
  }
  SocError.prototype = Object.create(Error.prototype);
  SocError.prototype.constructor = SocError;

  function socBackend(fetchImpl) {
    function call(method, path, body) {
      var opts = { method: method, headers: { 'Accept': 'application/json' }, credentials: 'same-origin', cache: 'no-store' };
      if (body !== undefined) {
        opts.headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(body);
      }
      var f = fetchImpl || (typeof global.authFetch === 'function' ? global.authFetch : global.fetch);
      return f(path.charAt(0) === '@' ? path.slice(1) : BASE + path, opts).then(function (resp) {
        return resp.text().then(function (text) {
          var data = null;
          try { data = text ? JSON.parse(text) : null; } catch (e) { data = {}; }
          if (!resp.ok) throw new SocError(resp.status, data);
          return data;
        });
      });
    }
    function enc(s) { return encodeURIComponent(String(s)); }
    return {
      list: function () { return call('GET', '/posts?view=all'); },
      get: function (id) { return call('GET', '/posts/' + enc(id)); },
      approve: function (id, version) { return call('POST', '/posts/' + enc(id) + '/approve', { version: version }); },
      send: function (id) { return call('POST', '/posts/' + enc(id) + '/send', {}); },
      changes: function (id, version, kind, notes) {
        return call('POST', '/posts/' + enc(id) + '/request-changes', { version: version, kind: kind, notes: notes });
      },
      comment: function (id, text) { return call('POST', '/posts/' + enc(id) + '/comment', { text: text }); },
      edit: function (id, version, fields) {
        var b = { version: version };
        Object.keys(fields || {}).forEach(function (k) { b[k] = fields[k]; });
        return call('POST', '/posts/' + enc(id) + '/edit', b);
      },
      media: function (id, version, m, replaceIndex) {
        var b = { version: version, url: m.url, kind: m.kind, made_how: 'upload' };
        if (typeof replaceIndex === 'number') b.replace_index = replaceIndex;
        return call('POST', '/posts/' + enc(id) + '/media', b);
      },
      imageRequest: function (id, version, mode, notes) {
        return call('POST', '/posts/' + enc(id) + '/image-request', { version: version, mode: mode, notes: notes });
      },
      reject: function (id, version, reason) { return call('POST', '/posts/' + enc(id) + '/reject', { version: version, reason: reason }); },
      unapprove: function (id) { return call('POST', '/posts/' + enc(id) + '/unapprove', {}); },
      withdraw: function (id) { return call('POST', '/posts/' + enc(id) + '/withdraw', {}); },
      reuse: function (id, body) { return call('POST', '/posts/' + enc(id) + '/reuse', body || {}); },
      series: function (sort, state) { return call('GET', '/series?sort=' + enc(sort || 'next') + (state ? '&state=' + enc(state) : '')); },
      seriesMake: function (body) { return call('POST', '/series', body); },
      seriesTick: function () { return call('POST', '/series/tick', {}); },
      seriesOp: function (id, op, body) { return call('POST', '/series/' + enc(id) + '/' + op, body || {}); },
      seriesBulk: function (ids, action) { return call('POST', '/series/bulk', { ids: ids, action: action }); },
      restore: function (id) { return call('POST', '/posts/' + enc(id) + '/restore', {}); },
      release: function (id) { return call('POST', '/posts/' + enc(id) + '/release', {}); },
      approveBulk: function (items) { return call('POST', '/posts/approve-bulk', { items: items }); },
      checks: function (id) { return call('GET', '/checks/' + enc(id)); },
      settings: function () { return call('GET', '/settings'); },
      saveSettings: function (body) { return call('PUT', '/settings', body); },
      reviewLinks: function (id) { return call('GET', '@/api/review-links?post_id=' + enc(id)); },
      mintReviewLink: function (body) { return call('POST', '@/api/review-links', body); },
      clearDate: function (id) { return call('POST', '/posts/' + enc(id) + '/schedule', { clear: true }); },
      schedule: function (id, iso, tz, note) {
        var b = { scheduled_at: iso };
        if (tz) b.tz = tz;
        if (note) b.note = note;
        return call('POST', '/posts/' + enc(id) + '/schedule', b);
      },
      create: function (body) { return call('POST', '/posts', body); },
      calendar: function (from, to) { return call('GET', '/calendar?from=' + enc(from) + '&to=' + enc(to)); },
      integrations: function () { return call('GET', '/integrations'); },
      /** The picture goes to the server first; the page only ever shows the server's own URL for it. */
      upload: function (file) {
        var fd = new global.FormData();
        fd.append('file', file, file.name);
        var f = fetchImpl || (typeof global.authFetch === 'function' ? global.authFetch : global.fetch);
        // Refused for a reason a pause can cure (sign-in being renewed, a limit, no room): try again by itself.
        function send(tries) {
          return f('/api/upload', { method: 'POST', body: fd, credentials: 'same-origin' }).then(function (resp) {
            if ([401, 429, 507].indexOf(resp.status) < 0 || tries >= 2) return resp;
            return new Promise(function (go) { global.setTimeout(go, [5000, 15000][tries]); }).then(function () { return send(tries + 1); });
          });
        }
        return send(0).then(function (resp) {
          return resp.text().then(function (text) {
            var data = {};
            try { data = text ? JSON.parse(text) : {}; } catch (e) { data = {}; }
            var url = safePath(data.url);
            if (!resp.ok || !url || url.indexOf('/uploads/') !== 0) throw new SocError(resp.status, { error: data.error || 'The picture did not upload. Try again.' });
            return { url: url, kind: /^video\//.test(file.type || '') ? 'video' : 'image' };
          });
        });
      }
    };
  }

  function repeatBody(val) {
    var b = { cadence: val('cadence') || 'weekly', time_from: val('time_from') || '09:00', time_to: val('time_to') || val('time_from') || '09:00' };
    if (b.cadence === 'range') b.window_days = parseInt(val('window_days'), 10) || 14;
    if (val('ends_on')) b.ends_on = val('ends_on');
    if (tzName()) b.tz = tzName();
    return b;
  }

  // ── the Repeating page: every repeat, organised, with its controls ───────────────────────────────
  var SSTATE = { active: ['ok', 'Running'], paused: ['warn', 'Paused'], ended: ['neutral', 'Turned off'] };
  function sDay(iso) {
    var d = iso ? new Date(iso) : null;
    if (!d || isNaN(d.getTime())) return '';
    return d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }) + ', ' + d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  }
  function cadenceText(c) {
    var t = c.cadence === 'range' ? 'Once in every ' + (c.window_days || '?') + ' days' : (CADENCE[c.cadence] || c.cadence);
    t += c.pick === 'fixed' ? ', on a set day' : ', on a random day';
    if (c.time_from && c.time_to && c.time_from !== c.time_to) t += ' between ' + c.time_from + ' and ' + c.time_to;
    else if (c.time_from) t += ' at ' + c.time_from;
    return t + (c.ends_on ? ', until ' + c.ends_on : ', until stopped');
  }
  function seriesCardHtml(c, SU, role) {
    var id = esc(c.id), st = SSTATE[c.state] || ['neutral', c.state], busy = SU.busy === c.id, f = SU.formId === c.id ? SU.form : null;
    var person = role && role !== 'agent';
    function b(op, kind, icon, label) {
      return '<button type="button" class="jbs-btn jbs-btn--' + kind + '" data-jbs-sact="' + op + '" data-jbs-sid="' + id + '"' + (SU.busy ? ' disabled' : '') + '>' + svg(icon) + '<span>' + label + '</span></button>';
    }
    var next = c.state !== 'active' ? (c.state === 'paused' ? 'Paused. Nothing is queued.' : 'Turned off. Nothing is queued.')
      : c.next_at ? 'Next: ' + sDay(c.next_at) + (c.next && c.next.state ? ' (' + String(c.next.state).replace(/_/g, ' ') + ')' : '')
        : c.skip_next ? 'The next one is skipped.' : 'A day is picked when the next window starts.';
    var last = c.last_posted && c.last_posted.length ? 'Last posted: ' + c.last_posted.map(function (x) { return sDay(x.at); }).join(' | ') : 'Not posted yet.';
    var acts = [];
    if (person) {
      if (!c.approved && (role === 'owner' || role === 'delegate')) acts.push(b('approve', 'primary', 'check', 'Approve this repeat'));
      if (c.state === 'active') {
        acts.push(b('pause', 'ghost', 'lock', 'Pause'));
        acts.push(b('reroll', 'ghost', 'refresh', 'Pick another day'));
        acts.push(b('datebox', 'ghost', 'calendar', 'Pick the date'));
        acts.push(b('skip', 'ghost', 'inbox', 'Skip the next one'));
        acts.push(b('remixnext', 'ghost', 'edit', 'Remix the next one'));
      } else acts.push(b('resume', 'primary', 'send', 'Turn it back on'));
      acts.push(b('changebox', 'ghost', 'edit', 'Change how often'));
      if (c.state !== 'ended') acts.push(b('off', 'ghost', 'alert', 'Turn the repeat off'));
      if (!c.source_changed) {                       // copies are of the words SHOWN here; if the post moved on, say so instead
        acts.push(b('copy-reuse', 'ghost', 'refresh', 'Reuse as a new post'));
        acts.push(b('copy-remix', 'ghost', 'edit', 'Remix with your agent'));
        acts.push(b('copy-repost', 'ghost', 'calendar', 'Repost on a new date'));
      }
    }
    var form = '';
    if (f === 'change') form = '<form class="jbs-form" data-jbs-sform="update" data-jbs-sid="' + id + '">' + repeatFields(c, id) +
      '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Save the change</button><button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-sact="closeform" data-jbs-sid="' + id + '">Cancel</button></div></form>';
    if (f === 'approve') {
      var pv = c.preview || {}, per = pv.per_platform || {};
      var copies = Object.keys(per).map(function (k) { var t = per[k] && (per[k].raw_text || [per[k].hook, per[k].copy].filter(Boolean).join('\n\n')); return t ? '<p class="jbs-caption"><strong>' + esc(PLATFORM[k] || k) + '</strong><br>' + esc(t) + '</p>' : ''; }).join('');
      var pics = (pv.media || []).map(function (m) { return m.src && /^\/|^https?:/.test(m.src) ? '<img class="jbs-series__pic" alt="" src="' + esc(previewSrc(m.src)) + '">' : ''; }).join('');
      form = '<div class="jbs-form" data-jbs-spreview="' + id + '"><div class="jbs-label">This is exactly what will repeat</div>' +
        '<p class="jbs-caption">' + esc(pv.caption || '') + '</p>' + copies + pics +
        ((pv.hashtags || []).length ? '<p class="jbs-hint">' + esc(pv.hashtags.join(' ')) + '</p>' : '') + (pv.link ? '<p class="jbs-hint">' + esc(pv.link) + '</p>' : '') +
        '<p class="jbs-hint">Goes to ' + esc((pv.platforms || []).map(function (p) { return PLATFORM[p] || p; }).join(', ') || 'no platform yet') + '. Posts with these exact words go out under your approval. Changed or remixed posts come back to you.</p>' +
        '<div class="jbs-actions"><button type="button" class="jbs-btn jbs-btn--primary" data-jbs-sact="approvego" data-jbs-sid="' + id + '"' + (SU.busy ? ' disabled' : '') + '>Approve exactly this</button>' +
        '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-sact="closeform" data-jbs-sid="' + id + '">Cancel</button></div></div>';
    }
    if (f === 'date') form = '<form class="jbs-form" data-jbs-sform="date" data-jbs-sid="' + id + '"><div class="jbs-when"><div><label class="jbs-label" for="jbs-sd-' + id + '">Day</label>' +
      '<input type="date" id="jbs-sd-' + id + '" name="date" required value="' + esc((SU.draft || {}).date || '') + '"></div><div><label class="jbs-label" for="jbs-st-' + id + '">Time</label><input type="time" id="jbs-st-' + id + '" name="time" required value="' + esc((SU.draft || {}).time || '09:00') + '"></div></div>' +
      '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Use this date</button><button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-sact="closeform" data-jbs-sid="' + id + '">Cancel</button></div></form>';
    if (f === 'repost') form = '<form class="jbs-form" data-jbs-sform="repost" data-jbs-sid="' + id + '"><div class="jbs-when"><div><label class="jbs-label" for="jbs-sp-' + id + '">Day</label>' +
      '<input type="date" id="jbs-sp-' + id + '" name="date" required value="' + esc((SU.draft || {}).date || '') + '"></div><div><label class="jbs-label" for="jbs-spt-' + id + '">Time</label><input type="time" id="jbs-spt-' + id + '" name="time" required value="' + esc((SU.draft || {}).time || '09:00') + '"></div></div>' +
      '<div class="jbs-actions"><button type="submit" class="jbs-btn jbs-btn--primary">Make the new post</button><button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-sact="closeform" data-jbs-sid="' + id + '">Cancel</button></div></form>';
    return '<article class="jbs-card jbs-series" data-jbs-scard="' + id + '">' +
      '<div class="jbs-series__head">' + (person ? '<label class="jbs-schk"><input type="checkbox" data-jbs-ssel="' + id + '"' + (SU.sel[c.id] ? ' checked' : '') + '><span class="jbs-sr">Select ' + esc(c.title) + '</span></label>' : '') +
      '<h3 class="jbs-post__title">' + esc(c.title) + '</h3>' + pillHtml(st[0], st[1]) + pillHtml(c.approved ? 'ok' : 'warn', c.approved ? 'Approved by the owner' : 'Needs the owner\'s approval') + '</div>' +
      '<p class="jbs-hint">' + esc(cadenceText(c)) + (c.platforms && c.platforms.length ? '. ' + esc(c.platforms.map(function (p) { return PLATFORM[p] || p; }).join(', ')) : '') + '</p>' +
      '<p class="jbs-series__next">' + esc(next) + '</p><p class="jbs-hint">' + esc(last) + '</p>' +
      (c.warning ? noteHtml(c.warning, 'warn') : '') + (c.source_changed ? noteHtml('The post this repeat came from was edited after the repeat was made. This card still shows the words the repeat uses (version ' + esc(String(c.source_version)) + '). To reuse, remix or repost the newer words, open the post itself.', 'warn') : '') + (c.caption ? '<p class="jbs-caption">' + esc(c.caption) + '</p>' : '') +
      (SU.fail && SU.failId === c.id ? noteHtml(SU.fail, 'warn') : '') + (SU.note && SU.noteId === c.id ? noteHtml(SU.note, 'ok') : '') +
      (acts.length ? '<div class="jbs-actions"' + (busy ? ' aria-busy="true"' : '') + '>' + acts.join('') + '</div>' : '') + form + '</article>';
  }
  function seriesHtml(S) {
    var SU = S.series;
    if (!SU.loaded) return skeletonHtml();
    if (SU.error) return emptyHtml('alert', 'Your repeating posts could not be loaded', 'Nothing is lost. Try again in a minute.',
      '<button type="button" class="jbs-btn jbs-btn--primary" data-jbs-sact="reload">' + svg('refresh') + '<span>Try again</span></button>');
    var cnt = SU.counts || {}, role = S.role;
    var tickNote = SU.tickNote ? noteHtml(SU.tickNote, 'warn') : '';
    var sorts = [['next', 'Next date'], ['status', 'Status'], ['platform', 'Platform']].map(function (m) {
      return '<button type="button" class="jbs-seg__btn' + (SU.sort === m[0] ? ' is-active' : '') + '" aria-pressed="' + (SU.sort === m[0]) + '" data-jbs-ssort="' + m[0] + '"><span>' + m[1] + '</span></button>';
    }).join('');
    var head = '<div class="jbs-series__bar"><div class="jbs-seg" role="group" aria-label="Sort the repeats">' + sorts + '</div>' +
      '<span class="jbs-hint">' + esc(plural(cnt.active || 0, 'running', 'running') + ', ' + (cnt.paused || 0) + ' paused, ' + (cnt.ended || 0) + ' turned off') + '</span></div>';
    var ids = Object.keys(SU.sel).filter(function (k) { return SU.sel[k]; });
    var bulk = role && role !== 'agent' && SU.items.length ? '<div class="jbs-actions jbs-series__bulk">' +
      ['pause:Pause selected', 'resume:Turn selected back on', 'off:Turn selected off'].map(function (x) {
        var kv = x.split(':');
        return '<button type="button" class="jbs-btn jbs-btn--ghost" data-jbs-sbulk="' + kv[0] + '"' + (ids.length && !SU.busy ? '' : ' disabled') + '>' + esc(kv[1] + (ids.length ? ' (' + ids.length + ')' : '')) + '</button>';
      }).join('') + '</div>' : '';
    var warn = cnt.too_repetitive ? noteHtml(plural(cnt.too_repetitive, 'repeat has', 'repeats have') + ' gone out with the same words several times in a row. Remix the next one, or pause it.', 'warn') : '';
    if (!SU.items.length) return head + emptyHtml('refresh', 'Nothing repeats yet', 'Open any post and press Repeat this post. It goes out once a week, a month or a range of days, on a day picked for you.');
    var out = [], lastGroup = null;
    SU.items.forEach(function (c) {
      var g = SU.sort === 'status' ? (SSTATE[c.state] || [0, c.state])[1] : SU.sort === 'platform' ? ((c.platforms || [])[0] ? (PLATFORM[c.platforms[0]] || c.platforms[0]) : 'No platform') : null;
      if (g !== null && g !== lastGroup) out.push('<h2 class="jbs-sgroup">' + esc(g) + '</h2>');
      lastGroup = g;
      out.push(seriesCardHtml(c, SU, role));
    });
    return head + tickNote + warn + bulk + (SU.flash ? noteHtml(SU.flash, 'ok') : '') + '<div class="jbs-list">' + out.join('') + '</div>';
  }

  // ── the controller (state + actions; no DOM, so it runs under test) ──────────────────────────────
  function createController(backend, render, opts) {
    opts = opts || {};
    var now0 = opts.now || new Date();
    var S = {
      view: opts.view || null, cards: [], counts: {}, role: null, settings: {}, ui: {}, loaded: false, gate: null,
      loadedAt: null, stale: false, signInHref: opts.signInHref || '/',
      mode: opts.mode === 'calendar' || opts.mode === 'repeating' ? opts.mode : 'feed', flash: null,
      series: { loaded: false, items: [], counts: {}, sort: 'next', sel: {}, form: null, busy: null, error: false, note: null, fail: null },
      channels: { known: false, byPlatform: {} }, compose: { open: false },
      cal: { span: 'month', anchor: new Date(now0.getFullYear(), now0.getMonth(), 1), sel: ymd(now0), data: null, loaded: false, fail: false, picked: null }
    };
    function ui(id) { return S.ui[id] || (S.ui[id] = {}); }
    function draw() { render(S); }
    function gateOf(err) {
      if (err.status === 401) return 'signin';
      if (err.status === 403) return 'denied';
      if (err.status === 404 && has(['pack_not_enabled', 'unknown_collection'], err.code)) return 'off';
      return 'error';
    }
    function busyAny() {
      return S.compose.open || Object.keys(S.ui).some(function (k) { return S.ui[k].busy || S.ui[k].form || S.ui[k].uploading; });
    }
    function loadChannels() {
      if (!backend.integrations) { S.channels.asked = true; return Promise.resolve(); }
      return backend.integrations().then(function (raw) { S.channels = channelsOf(raw); S.channels.asked = true; },
        function () { S.channels = { known: false, byPlatform: {}, asked: true }; });
    }
    function loadCalendar() {
      if (!backend.calendar) return Promise.resolve();
      var days = gridDays(S.cal.anchor, S.cal.span);
      return backend.calendar(ymd(addDays(days[0], -1)), ymd(addDays(days[days.length - 1], 1))).then(function (raw) {
        S.cal.data = raw || {}; S.cal.loaded = true; S.cal.fail = false;
      }, function () { S.cal.loaded = true; S.cal.fail = true; });
    }
    /** Everything the calendar and the composer read beside the list. Never rejects. */
    function loadSide() {
      var needChannels = !S.channels.known || S.mode === 'calendar';
      return Promise.all([S.mode === 'calendar' ? loadCalendar() : Promise.resolve(), needChannels ? loadChannels() : Promise.resolve()]);
    }
    function load(quiet) {
      if (!quiet) { S.loaded = false; S.gate = null; draw(); }
      return backend.list().then(function (raw) {
        var n = normalizeList(raw);
        S.cards = n.cards; S.counts = n.counts; S.role = n.role; S.settings = n.settings; S.by = n.by;
        S.loaded = true; S.gate = null; S.stale = false; S.loadedAt = Date.now();
        if (!S.view) S.view = firstView(S.counts, S.role);
        draw();
        return loadSide().then(draw);
      }, function (err) {
        if (quiet && S.loaded && gateOf(err) === 'error') { S.stale = true; draw(); return; }   // keep what is on screen
        S.loaded = false; S.gate = gateOf(err); draw();
      });
    }
    /** A background refresh never redraws under a person who is typing or mid-tap. */
    function poll() { return busyAny() ? Promise.resolve() : load(true); }
    function card(id) { return S.cards.filter(function (c) { return c.id === id; })[0]; }
    function put(raw) {
      var c = annotate(normalizeCard(raw), S.by, S.settings);
      S.cards = S.cards.map(function (x) { return x.id === c.id ? c : x; });
      return c;
    }
    function recount() {
      return backend.list().then(function (raw) {
        var n = normalizeList(raw);
        S.cards = n.cards; S.counts = n.counts; S.settings = n.settings; S.loadedAt = Date.now(); S.stale = false;
      }, function () { /* the card itself is already the server's answer; counts catch up on the next load */ })
        .then(function () { return S.mode === 'calendar' ? loadCalendar() : null; });
    }
    var DONE = {
      approve: 'Approved. Thank you.', send: 'Sent to the owner for approval.',
      changes: 'Your change was sent to the team.', comment: 'Your note was added.', schedule: 'The date is saved.',
      edit: 'The new words are saved.', picture: 'Your picture request was sent to the team.',
      cleardate: 'The date is cleared.',
      media: 'The new picture is saved.', reject: 'The post was turned down. It is kept, and will not go out.',
      unapprove: 'Your approval is taken back.', withdraw: 'The post is taken out. You can put it back.',
      restore: 'The post is back as a draft.', release: 'Sent to the scheduler.',
      reuse: 'A copy is saved as a new draft.', repost: 'A new post is saved for that day. It needs approval before it goes out.',
      remix: 'A new draft is made and your agent was asked to rework the words. It comes back for approval.'
    };
    function act(id, verb, extra) {
      var c = card(id), u = ui(id);
      if (!c || u.busy) return Promise.resolve();
      extra = extra || {};
      var p;
      if (verb === 'approve') p = backend.approve(id, c.version);
      else if (verb === 'send') p = backend.send(id);
      else if (verb === 'changes') p = backend.changes(id, c.version, extra.kind || 'change_text', extra.notes);
      else if (verb === 'comment') p = backend.comment(id, extra.text);
      else if (verb === 'cleardate') p = backend.clearDate(id);
      else if (verb === 'schedule') p = backend.schedule(id, extra.when, tzName(), extra.note);
      else if (verb === 'edit') {
        var tg = editTarget(c, u), words = String(extra.words || '');
        if (tg.platform) {
          var pp = JSON.parse(JSON.stringify(c.perPlatform || {}));
          pp[tg.platform] = { raw_text: words, hashtags: (pp[tg.platform] || {}).hashtags };
          if (pp[tg.platform].hashtags === undefined) delete pp[tg.platform].hashtags;
          p = backend.edit(id, c.version, { per_platform: pp });
        } else p = backend.edit(id, c.version, { caption: words });
      }
      else if (verb === 'picture') p = backend.imageRequest(id, c.version, extra.mode === 'edit' ? 'edit' : 'regenerate', extra.notes);
      else if (verb === 'media') p = backend.media(id, c.version, extra.media, c.media.length ? Math.min(u.slide || 0, c.media.length - 1) : undefined);
      else if (verb === 'reject') p = backend.reject(id, c.version, extra.reason);
      else if (verb === 'reuse') p = backend.reuse(id, { mode: 'reuse', version: c.version });
      else if (verb === 'repost') p = backend.reuse(id, { mode: 'repost', version: c.version, scheduled_at: extra.when, tz: tzName() });
      else if (verb === 'remix') p = backend.reuse(id, { mode: 'remix', version: c.version, notes: extra.notes });
      else if (verb === 'unapprove' || verb === 'withdraw' || verb === 'restore' || verb === 'release') p = backend[verb](id);
      else return Promise.resolve();
      u.busy = verb; u.fail = null; u.notice = null; draw();
      return p.then(function (raw) {
        u.busy = null; u.form = null; u.notice = DONE[verb]; u.detail = null;
        if (raw && raw.id) put(raw);
        return recount().then(function () {
          if (u.thread) openThread(id, true);
          draw();
        });
      }, function (err) {
        u.busy = null;
        if (err.status === 409 && err.code === 'stale_version') {
          u.form = null;
          u.fail = 'This post changed while you were looking at it. Here is the newest version.';
          return recount().then(draw);
        }
        if (err.status === 401) { S.loaded = false; S.gate = 'signin'; draw(); return; }
        u.fail = err.message; draw();
      });
    }
    function openThread(id, keep) {
      var u = ui(id);
      if (!keep) u.thread = !u.thread;
      if (!u.thread) { draw(); return Promise.resolve(); }
      u.detailFail = false; draw();
      var side = [];
      if (backend.checks) side.push(backend.checks(id).then(function (r) { u.checks = r || null; }, function () { u.checks = null; }));
      if (backend.reviewLinks) side.push(backend.reviewLinks(id).then(function (r) { u.links = r || null; }, function () { u.links = null; }));
      return Promise.all([backend.get(id).then(function (raw) { u.detail = raw || {}; },
        function () { u.detailFail = true; })].concat(side)).then(draw);
    }
    function calGo(fn) {
      fn(); S.cal.loaded = false; S.cal.picked = null; draw();
      return loadCalendar().then(draw);
    }
    function create(fields, send) {
      var C = S.compose;
      if (C.busy) return Promise.resolve();
      var title = String(fields.title || '').trim();
      if (!title) { C.fail = 'Give the post a short title.'; draw(); return Promise.resolve(); }
      if (!(fields.platforms || []).length) { C.fail = 'Choose where the post should go.'; draw(); return Promise.resolve(); }
      var body = { title: title, caption: String(fields.caption || '').trim(), platforms: fields.platforms, send: !!send };
      if (C.media) body.media = [{ url: C.media.url, kind: C.media.kind }];
      if (fields.date) {
        var when = toIso(fields.date, fields.time || '09:00');
        if (!when) { C.fail = 'That day or time does not look right.'; draw(); return Promise.resolve(); }
        body.scheduled_at = when;
        if (tzName()) body.tz = tzName();
      }
      C.busy = send ? 'send' : 'draft'; C.fail = null; draw();
      return backend.create(body).then(function (made) {
        var approver = S.role === 'owner' || S.role === 'delegate';
        var mine = approver && !!(made && made.you && made.you.can_approve);
        S.compose = { open: false };
        // the server decides who may approve; a post is not approved by the person who wrote it unless it says so
        S.flash = !send ? 'Saved as a draft.' : mine ? 'Saved. It is waiting for your approval.'
          : approver ? 'Sent for approval. A post you wrote is approved by another owner.' : 'Sent to the owner for approval.';
        if (fields.date) {
          var d = fromYmd(fields.date);
          S.cal.sel = fields.date;
          S.cal.anchor = S.cal.span === 'week' ? d : new Date(d.getFullYear(), d.getMonth(), 1);
        }
        if (S.mode === 'feed') S.view = send ? (S.role === 'owner' || S.role === 'delegate' ? 'all' : 'waiting') : 'drafts';
        return recount().then(draw);
      }, function (err) {
        C.busy = null;
        if (err.status === 401) { S.loaded = false; S.gate = 'signin'; draw(); return; }
        C.fail = err.message; draw();
      });
    }
    function upload(file) {
      var C = S.compose;
      if (!C.open || C.uploading || !file) return Promise.resolve();
      C.uploading = true; C.uploadFail = null; C.unsent = null; draw();
      return backend.upload(file).then(function (m) { C.uploading = false; C.media = m; draw(); },
        function (err) { C.uploading = false; C.uploadFail = err.message; C.unsent = { file: file }; draw(); });
    }
    /** A new picture for a post: on the server first (/api/upload), then attached as a new version. */
    function replacePicture(id, file) {
      var u = ui(id);
      if (!file || u.uploading || u.busy) return Promise.resolve();
      u.uploading = true; u.fail = null; u.notice = null; draw();
      return backend.upload(file).then(function (m) {
        u.uploading = false;
        return act(id, 'media', { media: m });
      }, function (err) { u.uploading = false; u.fail = err.message; u.unsent = { file: file, why: err.message }; draw(); });
    }
    function retryUpload(id) {
      if (id === 'compose') { var c = S.compose.unsent; return c ? upload(c.file) : Promise.resolve(); }
      var n = ui(id).unsent;
      return n ? replacePicture(id, n.file) : Promise.resolve();
    }
    function bulkApprove() {
      if (S.bulkBusy) return Promise.resolve();
      var items = S.cards.filter(function (c) { return (S.view === 'all' || c.view === S.view) && c.canApprove && c.version !== null; })
        .map(function (c) { return { id: c.id, version: c.version }; });
      if (!items.length) return Promise.resolve();
      S.bulkBusy = true; S.bulkNote = null; draw();
      return backend.approveBulk(items).then(function (r) {
        var ok = (r && r.approved) || 0, bad = items.length - ok;
        S.bulkBusy = false; S.bulkBad = bad > 0;
        S.bulkNote = ok + ' approved.' + (bad ? ' ' + bad + ' could not be approved; open them to see why.' : '');
        return recount().then(draw);
      }, function (err) { S.bulkBusy = false; S.bulkBad = true; S.bulkNote = err.message; draw(); });
    }
    /** target: 'pause' or 'resume' = the state the clicked button promised. Never a blind flip of whatever is stored now. */
    function togglePause(target) {
      if (S.pauseBusy || !backend.settings) return Promise.resolve();
      S.pauseBusy = true; draw();
      return backend.settings().then(function (st) {
        var cur = !!(st && (st.pause_all !== undefined ? st.pause_all : (st.settings || {}).pause_all));
        var rv = st && (st.record_version !== undefined ? st.record_version : (st.settings || {}).record_version);
        var want = target === 'pause' ? true : target === 'resume' ? false : !cur;
        if (want === cur) return null;
        var body = { pause_all: want };
        if (rv !== undefined) body.record_version = rv;
        return backend.saveSettings(body);
      }).then(function () {
        S.pauseBusy = false; S.flash = null;
        return recount().then(function () {
          S.flash = S.settings.pause_all ? 'Posting is paused. Nothing goes out until you resume.' : 'Posting is back on.';
          draw();
        });
      }, function (err) { S.pauseBusy = false; S.flash = err.message; draw(); });
    }
    function togglePractice() {
      if (S.practiceBusy || !backend.settings) return Promise.resolve();
      S.practiceBusy = true; draw();
      return backend.settings().then(function (st) {
        var src = st && st.publisher_mode !== undefined ? st : (st && st.settings) || {};
        var rv = st && (st.record_version !== undefined ? st.record_version : (st.settings || {}).record_version);
        var body = { publisher_mode: src.publisher_mode === 'dry_run' ? 'off' : 'dry_run' };
        if (rv !== undefined) body.record_version = rv;
        return backend.saveSettings(body);
      }).then(function () {
        S.practiceBusy = false; S.flash = null;
        return recount().then(function () {
          S.flash = S.settings.publisher_mode !== 'dry_run' ? 'Practice mode is off.'
            : S.settings.draft_push === true ? 'Approved posts now go to Postiz as drafts.'
            : 'Practice mode is on. Approved posts stay here: sending drafts to Postiz is not switched on for this business yet.';
          draw();
        });
      }, function (err) { S.practiceBusy = false; S.flash = err.message; draw(); });
    }
    function mintShare(id) {
      var c = card(id), u = ui(id);
      if (!c || u.busy) return Promise.resolve();
      var LIM = 50000, cut = false;
      function fit(t) {
        t = String(t || '');
        if (t.length <= LIM) return t;
        // The review service counts Unicode characters, including in the shared fallback.
        var chars = Array.from(t);
        if (chars.length <= LIM) return t;
        cut = true;
        return chars.slice(0, LIM).join('');
      }
      var caps = {}, tooLong = false;
      (c.platforms.length ? c.platforms : ['facebook']).forEach(function (p) {
        var cap = captionFor(c, p);
        if (!cap.tags.length) { caps[p] = fit(cap.text); return; }
        caps[p] = [cap.text, tagLine(cap.tags)].filter(Boolean).join('\n\n');
        // Match the receiver's character limit without slicing off a hashtag or splitting a Unicode character.
        if (Array.from(caps[p]).length > LIM) tooLong = true;
      });
      if (tooLong) {
        u.fail = 'The caption and hashtags exceed 50,000 characters. Shorten them before making a review link.';
        draw(); return Promise.resolve();
      }
      var body = { post_id: c.id, title: c.title.slice(0, 200), caption: fit(c.caption), captions: caps };
      var urls = c.media.map(function (m) { return m.src; }).filter(function (x) { return x && x.indexOf('/uploads/') === 0; }).slice(0, 10);
      if (urls.length) { body.media_urls = urls; body.media_url = urls[0]; }
      if (c.version !== null && c.version !== undefined) body.version = c.version;
      var skipped = c.media.length - urls.length;
      u.busy = 'share'; u.fail = null; draw();
      return backend.mintReviewLink(body).then(function (r) {
        u.busy = null;
        var origin = (global.location && global.location.origin) || '';
        u.shared = { url: origin + safePath(r.link_path || ''), expires_at: r.expires_at,
          note: cut ? 'The caption was longer than ' + LIM + ' characters, so the link shows the first ' + LIM + '.'
            : (skipped > 0 ? skipped + ' picture' + (skipped === 1 ? ' is' : 's are') + ' not on this server and not in the link.' : '') };
        draw();
      }, function (err) { u.busy = null; u.fail = err.message; draw(); });
    }
    function loadSeries() {
      var SU = S.series;
      if (!backend.series) return Promise.resolve();
      return backend.series(SU.sort).then(function (raw) {
        SU.items = (raw && raw.series) || []; SU.counts = (raw && raw.counts) || {}; SU.loaded = true; SU.error = false;
        Object.keys(SU.sel).forEach(function (k) { if (!SU.items.some(function (c) { return c.id === k; })) delete SU.sel[k]; });
      }, function (err) { if (err.status === 401) { S.loaded = false; S.gate = 'signin'; } SU.loaded = true; SU.error = true; });
    }
    /** Opening the page is a deliberate act: it asks the server to open any window that is due (a write), then reads. */
    function openRepeating() {
      var SU = S.series;
      var t = backend.seriesTick ? backend.seriesTick().then(function (r) { SU.tickNote = r && r.partial ? 'Some repeats could not open their next window just now. They try again when you refresh.' : null; }, function () { SU.tickNote = null; }) : Promise.resolve();
      return t.then(loadSeries);
    }
    /** Turn a post into a repeat (the owner approves it once on the Repeating page). */
    function makeSeries(postId, body) {
      var u = ui(postId);
      if (!backend.seriesMake || u.busy) return Promise.resolve();
      u.busy = 'repeat'; u.fail = null; draw();
      var pc = card(postId);
      return backend.seriesMake(Object.assign({ post_id: postId, version: pc ? pc.version : undefined }, body)).then(function () {
        u.busy = null; u.form = null; u.notice = 'It repeats now. The owner approves it once on the Repeating page; then it runs on its own.';
        return recount().then(function () { return loadSeries(); }).then(draw);
      }, function (err) {
        u.busy = null;
        if (err.status === 401) { S.loaded = false; S.gate = 'signin'; draw(); return; }
        u.fail = err.message; draw();
      });
    }
    var SDONE = { approvego: 'The repeat is approved. Posts with the same words go out under it.', pause: 'Paused. Nothing more is queued until you turn it back on.',
      resume: 'Turned back on. A day is picked now.', off: 'Turned off. The repeat and its history are kept.', reroll: 'A new day is picked.',
      date: 'That date is set for the next post.', skip: 'The next one is skipped.', remixnext: 'Your agent was asked to rework the next post. It comes back for approval.',
      update: 'The repeat is changed.', reuse: 'A copy is saved as a new draft.', remix: 'A new draft is made and your agent was asked to rework the words.',
      repost: 'A new post is saved for that day. It needs approval before it goes out.' };
    function seriesAct(id, op, extra) {
      var SU = S.series, c = SU.items.filter(function (x) { return x.id === id; })[0];
      extra = extra || {};
      if (!c || SU.busy) return Promise.resolve();
      if (op === 'datebox' || op === 'changebox' || op === 'copy-repost' || op === 'approve') { SU.form = { datebox: 'date', changebox: 'change', 'copy-repost': 'repost', approve: 'approve' }[op]; SU.draft = null; SU.formId = id; SU.fail = null; draw(); return Promise.resolve(); }
      if (op === 'closeform') { SU.form = null; draw(); return Promise.resolve(); }
      var p;
      if (op === 'approvego') p = backend.seriesOp(id, 'approve', { content_hash: c.preview && c.preview.content_hash });
      else if (op === 'pause') p = backend.seriesOp(id, 'state', { state: 'paused' });
      else if (op === 'resume') p = backend.seriesOp(id, 'state', { state: 'active' });
      else if (op === 'off') p = backend.seriesOp(id, 'state', { state: 'ended' });
      else if (op === 'skip') p = backend.seriesOp(id, 'skip-next');
      else if (op === 'reroll') p = backend.seriesOp(id, 'reroll');
      else if (op === 'date') p = backend.seriesOp(id, 'reroll', { scheduled_at: extra.when });
      else if (op === 'remixnext') p = backend.seriesOp(id, 'remix-next');
      else if (op === 'update') p = backend.seriesOp(id, 'update', extra.body || {});
      else if (op === 'copy-reuse') p = backend.reuse(c.source_post, { mode: 'reuse', version: c.source_version });
      else if (op === 'copy-remix') p = backend.reuse(c.source_post, { mode: 'remix', version: c.source_version });
      else if (op === 'repost') p = backend.reuse(c.source_post, { mode: 'repost', version: c.source_version, scheduled_at: extra.when, tz: tzName() });
      else return Promise.resolve();
      var key = op.indexOf('copy-') === 0 ? op.slice(5) : op;
      SU.busy = id; SU.fail = null; SU.note = null; draw();
      return p.then(function () {
        SU.busy = null; SU.form = null; SU.note = SDONE[key] || 'Done.'; SU.noteId = id;
        return Promise.all([loadSeries(), recount()]).then(draw);
      }, function (err) {
        SU.busy = null;
        if (err.status === 401) { S.loaded = false; S.gate = 'signin'; draw(); return; }
        SU.fail = err.message; SU.failId = id; draw();
      });
    }
    function seriesBulk(action) {
      var SU = S.series, ids = Object.keys(SU.sel).filter(function (k) { return SU.sel[k]; });
      if (!ids.length || SU.busy || !backend.seriesBulk) return Promise.resolve();
      SU.busy = 'bulk'; draw();
      return backend.seriesBulk(ids, action).then(function (r) {
        SU.busy = null; SU.sel = {};
        var bad = ((r && r.results) || []).filter(function (x) { return !x.ok; }).length;
        SU.flash = ((r && r.changed) || 0) + (bad ? ' changed, ' + bad + ' could not be.' : ' changed.');
        return loadSeries().then(draw);
      }, function (err) { SU.busy = null; SU.flash = err.message; draw(); });
    }
    return {
      state: S, load: load, poll: poll, act: act, openThread: openThread, create: create, upload: upload,
      replacePicture: replacePicture, retryUpload: retryUpload, bulkApprove: bulkApprove, togglePause: togglePause, togglePractice: togglePractice, mintShare: mintShare,
      slide: function (id, dir) { var u = ui(id), c = card(id); if (!c) return; u.slide = Math.min(Math.max((u.slide || 0) + dir, 0), c.media.length - 1); draw(); },
      copied: function (id) { ui(id).copied = true; draw(); },
      setMode: function (m) {
        S.mode = m === 'calendar' || m === 'repeating' ? m : 'feed'; S.flash = null; draw();
        if (S.mode === 'repeating') return openRepeating().then(draw);
        return S.mode === 'calendar' ? loadCalendar().then(draw) : Promise.resolve();
      },
      loadSeries: function () { return openRepeating().then(draw); },
      seriesFail: function (id, msg, draft) { var SU = S.series; SU.fail = msg; SU.failId = id; SU.draft = draft || null; draw(); },
      makeSeries: makeSeries, seriesAct: seriesAct, seriesBulk: seriesBulk,
      seriesSort: function (k) { S.series.sort = k; return loadSeries().then(draw); },
      seriesSelect: function (id, on) { S.series.sel[id] = !!on; draw(); },
      calMove: function (dir) {
        return calGo(function () {
          var a = S.cal.anchor;
          S.cal.anchor = S.cal.span === 'week' ? addDays(a, 7 * dir) : new Date(a.getFullYear(), a.getMonth() + dir, 1);
          if (S.cal.span === 'week') S.cal.sel = ymd(S.cal.anchor);
          else {
            // month view: the old selected day belongs to the month we left; select the 1st (today in the current month)
            var n = opts.now || new Date();
            S.cal.sel = S.cal.anchor.getFullYear() === n.getFullYear() && S.cal.anchor.getMonth() === n.getMonth() ? ymd(n) : ymd(S.cal.anchor);
          }
        });
      },
      calToday: function () {
        return calGo(function () {
          var n = opts.now || new Date();
          S.cal.sel = ymd(n);
          S.cal.anchor = S.cal.span === 'week' ? n : new Date(n.getFullYear(), n.getMonth(), 1);
        });
      },
      calSpan: function (span) {
        return calGo(function () {
          var sel = fromYmd(S.cal.sel) || S.cal.anchor;
          S.cal.span = span === 'week' ? 'week' : 'month';
          S.cal.anchor = S.cal.span === 'week' ? sel : new Date(sel.getFullYear(), sel.getMonth(), 1);
        });
      },
      calSelect: function (k) { S.cal.sel = k; S.cal.picked = null; draw(); },
      calOpen: function (k, id) { S.cal.sel = k; S.cal.picked = id; draw(); },
      calPick: function (id) { S.cal.picked = S.cal.picked === id ? null : id; draw(); },
      openCompose: function (date) { S.compose = { open: true, date: date || '' }; S.flash = null; draw(); return loadChannels().then(draw); },
      closeCompose: function () { S.compose = { open: false }; draw(); },
      unpick: function () { S.compose.media = null; draw(); },
      setView: function (v) { S.view = v; S.flash = null; draw(); },
      setPlatform: function (id, p) { ui(id).platform = p; draw(); },
      expand: function (id) { var u = ui(id); u.expanded = !u.expanded; draw(); },
      formFail: function (id, msg, draft) { var u = ui(id); u.fail = msg; u.draft = draft || null; draw(); },
      openForm: function (id, form) { var u = ui(id); u.form = form; u.fail = null; u.notice = null; u.draft = null; draw(); },
      closeForm: function (id) { var u = ui(id); u.form = null; u.shared = null; u.copied = false; draw(); }
    };
  }

  // ── the look: JamDash tokens and JamDash component shapes, nothing else ──────────────────────────
  var CSS = [
    '.jbs{color:var(--ink);font:400 15px/1.55 var(--font-body);-webkit-font-smoothing:antialiased}',
    '.jbs *,.jbs *::before,.jbs *::after{box-sizing:border-box}',
    '.jbs button{font:inherit;color:inherit;border:0;background:none;cursor:pointer}',
    '.jbs textarea{font:inherit;color:inherit}',
    '.jbs a:focus-visible,.jbs button:focus-visible,.jbs textarea:focus-visible,.jbs input:focus-visible{outline:2px solid var(--accent);outline-offset:2px}',
    '.jbs-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}',
    '.jbs-i{width:20px;height:20px;flex:none;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}',
    /* page head: the Hub's .page__head */
    '.jbs-head{display:flex;align-items:flex-start;gap:18px;flex-wrap:wrap;margin-bottom:24px}',
    '.jbs-head--hub{margin-bottom:12px;justify-content:flex-end}',
    '.jbs-head__titles{flex:1;min-width:240px}',
    '.jbs-eyebrow{font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--on-secondary-container);margin-bottom:6px}',
    '.jbs-title{font-family:var(--font-display);font-size:28px;font-weight:700;line-height:1.15;letter-spacing:-.02em;color:var(--primary);margin:0}',
    '.jbs-sub{color:var(--on-surface-variant);margin:6px 0 0;font-size:15px;max-width:74ch}',
    /* the toolbar wraps onto more rows on a phone; it never runs off the left edge (Pause all posting was clipped at 390px) */
    '.jbs-sync{display:flex;align-items:center;justify-content:flex-end;flex-wrap:wrap;gap:10px;margin-left:auto;min-width:0;max-width:100%}',
    '.jbs-sync__stamp{font-size:13px;color:var(--outline);font-variant-numeric:tabular-nums;white-space:nowrap}',
    '.jbs-sync__stamp.is-stale{color:var(--warn)}',
    /* card: the Hub's .card */
    '.jbs-card{background:var(--surface);border:1px solid var(--outline-variant);border-radius:var(--radius);box-shadow:var(--shadow-card)}',
    /* buttons: the Hub's .btn (8px radius, 44px touch) */
    '.jbs-btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;padding:10px 18px;border-radius:var(--radius-control);font-size:14px;font-weight:600;min-height:44px;white-space:nowrap;text-decoration:none;transition:background .15s var(--ease-ui),border-color .15s var(--ease-ui),color .15s var(--ease-ui)}',
    '.jbs .jbs-btn--primary{background:var(--primary);color:var(--on-primary)}',
    '.jbs .jbs-btn--primary:hover{background:var(--primary-hover)}',
    '.jbs .jbs-btn--ghost{background:var(--surface);border:1px solid var(--border-control);color:var(--primary)}',
    '.jbs .jbs-btn--ghost:hover{border-color:var(--accent);color:var(--on-secondary-container);background:var(--accent-hover-bg)}',
    '.jbs-btn--icon{padding:0;width:44px;min-width:44px;flex:none}',
    '.jbs-sync .jbs-btn{max-width:100%;white-space:normal;text-align:center}',
    '.jbs .jbs-btn[disabled]{opacity:.55;cursor:not-allowed}',
    '.jbs-link{display:inline-flex;align-items:center;gap:8px;min-height:44px;padding:0;font-size:13.5px;font-weight:600;color:var(--on-secondary-container)}',
    '.jbs .jbs-link{color:var(--on-secondary-container)}',
    '.jbs-link:hover{text-decoration:underline}',
    /* pills: the Hub's .pill verdict set */
    '.jbs-pill{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:var(--radius-pill);font-size:12px;font-weight:700;letter-spacing:.03em;white-space:nowrap;text-transform:uppercase}',
    '.jbs-pill--ok{background:var(--ok-bg);color:var(--ok)}.jbs-pill--warn{background:var(--warn-bg);color:var(--warn)}',
    '.jbs-pill--bad{background:var(--bad-bg);color:var(--bad)}.jbs-pill--info{background:var(--accent-tint);color:var(--on-secondary-container)}',
    '.jbs-pill--neutral{background:var(--surface-container);color:var(--on-surface-variant)}',
    /* stage tabs: the Hub's .filterbar + .chip */
    '.jbs-filterbar{display:flex;flex-wrap:wrap;gap:4px;padding:4px;border-radius:var(--radius-control);max-width:100%;box-sizing:border-box;background:var(--surface);border:1px solid var(--outline-variant);box-shadow:var(--shadow-card);margin-bottom:20px}',
    '.jbs-filterbar::-webkit-scrollbar{display:none}',
    '.jbs .jbs-chip{padding:8px 14px;border-radius:6px;font-size:13.5px;font-weight:600;color:var(--on-surface-variant);white-space:nowrap;min-height:44px;display:flex;align-items:center;gap:7px;scroll-snap-align:start;transition:background .15s var(--ease-ui),color .15s var(--ease-ui)}',
    '.jbs .jbs-chip:hover{background:var(--accent-hover-bg);color:var(--primary)}',
    '.jbs .jbs-chip.is-active{background:var(--primary);color:var(--on-primary)}',
    '.jbs-chip__count{background:var(--surface-container-high);color:var(--on-surface-variant);border-radius:var(--radius-pill);padding:1px 7px;font-size:12px;font-weight:700;font-variant-numeric:tabular-nums}',
    '.jbs-chip.is-active .jbs-chip__count{background:rgba(128,128,128,.22);color:inherit}',
    /* note + empty: the Hub's .note and .empty */
    '.jbs-note{display:flex;align-items:flex-start;gap:10px;background:var(--accent-tint);border:1px solid var(--secondary-fixed-dim);color:var(--on-secondary-container);border-radius:var(--radius-control);padding:10px 14px;font-size:13.5px;margin:0 0 12px}',
    '.jbs-note--warn{background:var(--warn-bg);border-color:var(--warn);color:var(--warn)}',
    '.jbs-note--bad{background:var(--bad-bg);border-color:var(--bad);color:var(--bad)}',
    '.jbs-note--ok{background:var(--ok-bg);border-color:var(--ok);color:var(--ok)}',
    '.jbs-empty{padding:44px 24px;text-align:center;color:var(--outline);display:flex;flex-direction:column;align-items:center;gap:6px}',
    '.jbs-empty>.jbs-i{width:38px;height:38px;opacity:.55;margin-bottom:6px}',
    '.jbs-empty__title{font-weight:600;color:var(--on-surface-variant);font-size:15px}',
    '.jbs-empty__note{font-size:13.5px;max-width:46ch}',
    '.jbs-empty .jbs-btn{margin-top:12px}',
    /* the post card reads like a real Facebook post: words above, picture below */
    '.jbs-list{display:flex;flex-direction:column;gap:16px}',
    '.jbs-post{display:grid;grid-template-columns:minmax(0,1fr);overflow:hidden}',
    '.jbs-media{position:relative;display:block;background:var(--surface-container);border-radius:var(--radius-control);overflow:hidden}',
    '.jbs-media img,.jbs-media video{width:100%;height:auto;max-height:70vh;object-fit:contain;display:block}',
    '.jbs-media--none{aspect-ratio:4/3}',
    '.jbs-media--none{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;color:var(--on-surface-variant);font-size:13.5px}',
    '.jbs-media--none .jbs-i{width:32px;height:32px;opacity:.6}',
    '.jbs .jbs-slide{position:absolute;top:50%;transform:translateY(-50%);width:44px;height:44px;border-radius:var(--radius-pill);background:var(--surface);color:var(--primary);display:inline-flex;align-items:center;justify-content:center;box-shadow:var(--shadow-card)}',
    '.jbs-slide--prev{left:10px}.jbs-slide--next{right:10px}.jbs .jbs-slide[disabled]{opacity:.4}',
    '.jbs-media__open{display:block;width:100%;height:100%}',
    '.jbs-bulk{display:flex;flex-direction:column;gap:8px;margin:0 0 16px}',
    '.jbs-checks{display:flex;flex-direction:column;gap:6px}.jbs-checks ul{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:6px}',
    '.jbs-checks li{display:flex;gap:8px;align-items:center;font-size:13.5px;color:var(--on-surface-variant);flex-wrap:wrap}',
    '.jbs-sharelink{width:100%;min-height:44px;border-radius:var(--radius-control);border:1px solid var(--border-control);background:var(--surface);color:var(--on-surface);padding:10px 12px;font:inherit;font-size:15px}',
    '.jbs-media__count{position:absolute;right:10px;bottom:10px;background:var(--primary);color:var(--on-primary);border-radius:var(--radius-pill);padding:2px 9px;font-size:12px;font-weight:700}',
    '.jbs-post__body{padding:var(--card-pad-sm);display:flex;flex-direction:column;gap:12px;min-width:0}',
    '.jbs-post__head{display:flex;flex-direction:column;gap:8px}',
    '.jbs-post__title{font-family:var(--font-display);font-size:18px;font-weight:700;letter-spacing:-.015em;line-height:1.25;color:var(--primary);margin:0;overflow-wrap:anywhere}',
    '.jbs-post__badges{display:flex;align-items:center;gap:6px;flex-wrap:wrap}',
    '.jbs-facts{display:flex;flex-wrap:wrap;gap:6px 20px;margin:0}',
    '.jbs-facts div{display:flex;gap:6px;font-size:13.5px}',
    '.jbs-facts dt{color:var(--outline)}.jbs-facts dd{margin:0;font-weight:600;color:var(--on-surface)}',
    '.jbs-meta{font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--outline)}',
    /* platform switch: the Hub's .theme-seg */
    '.jbs-seg{display:inline-flex;flex-wrap:wrap;gap:6px;padding:4px;background:var(--surface-container-low);border:1px solid var(--outline-variant);border-radius:var(--radius-control);align-self:flex-start;max-width:100%}',
    '.jbs .jbs-seg__btn{display:inline-flex;align-items:center;padding:0 14px;min-height:44px;border-radius:6px;font-size:13.5px;font-weight:600;color:var(--on-surface-variant);transition:background .15s var(--ease-ui),color .15s var(--ease-ui)}',
    '.jbs .jbs-seg__btn:hover{background:var(--accent-hover-bg);color:var(--primary)}',
    '.jbs .jbs-seg__btn.is-active{background:var(--primary);color:var(--on-primary)}',
    '.jbs-caption{margin:0;font-size:16px;line-height:1.6;color:var(--on-surface);white-space:pre-wrap;overflow-wrap:anywhere;max-width:68ch}',
    '.jbs-caption.is-clamped{display:-webkit-box;-webkit-line-clamp:6;-webkit-box-orient:vertical;overflow:hidden}',
    '.jbs-caption--none{color:var(--outline);font-size:14px}',
    '.jbs-tags{margin:0;font-size:14px;color:var(--on-secondary-container);overflow-wrap:anywhere}',
    '.jbs-teamnote{margin:0;font-size:13.5px;color:var(--on-surface-variant);border-left:3px solid var(--outline-variant);padding-left:10px}',
    '.jbs-teamnote b{display:block;font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--outline)}',
    '.jbs-next{display:flex;gap:8px;align-items:flex-start;margin:0;font-size:13.5px;color:var(--on-surface-variant)}',
    '.jbs-next .jbs-i{width:18px;height:18px;margin-top:2px}',
    '.jbs-post .jbs-note{margin:0}',
    '.jbs-actions{display:flex;flex-direction:column;gap:8px}',
    /* forms */
    '.jbs-form{display:flex;flex-direction:column;gap:10px;padding:14px;border-radius:var(--radius-control);background:var(--surface-container-low);border:1px solid var(--outline-variant)}',
    '.jbs-label,.jbs-kinds legend{font-size:13.5px;font-weight:700;color:var(--on-surface);padding:0}',
    '.jbs-kinds{border:0;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:8px}',
    '.jbs-kinds legend{margin-bottom:8px;width:100%}',
    '.jbs-kind{position:relative;display:inline-flex}',
    '.jbs-kind input{position:absolute;inset:0;opacity:0;margin:0;cursor:pointer}',
    '.jbs-kind span{display:inline-flex;align-items:center;min-height:44px;padding:0 14px;border-radius:var(--radius-control);border:1px solid var(--border-control);background:var(--surface);font-size:13.5px;font-weight:600;color:var(--on-surface-variant)}',
    '.jbs-kind input:checked+span{background:var(--primary);border-color:var(--primary);color:var(--on-primary)}',
    '.jbs-kind input:focus-visible+span{outline:2px solid var(--accent);outline-offset:2px}',
    '.jbs-form textarea{width:100%;min-height:88px;resize:vertical;border-radius:var(--radius-control);border:1px solid var(--border-control);background:var(--surface);padding:10px 12px;font-size:16px;line-height:1.5}',
    '.jbs-form textarea::placeholder{color:var(--outline)}',
    /* notes and history */
    '.jbs-link--row{align-self:flex-start}',
    '.jbs-thread{list-style:none;margin:0;padding:0 0 0 14px;border-left:1px solid var(--outline-variant);display:flex;flex-direction:column;gap:12px}',
    '.jbs-thread--none{font-size:13.5px;color:var(--outline)}',
    '.jbs-thread__h{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:13px}',
    '.jbs-thread__h time{color:var(--outline);margin-left:auto}',
    '.jbs-thread p{margin:2px 0 0;font-size:14px;color:var(--on-surface-variant);white-space:pre-wrap;overflow-wrap:anywhere}',
    '.jbs-form input[type=date],.jbs-form input[type=time],.jbs-compose input[type=text],.jbs-compose input[type=date],.jbs-compose input[type=time],.jbs-compose textarea{width:100%;min-height:44px;border-radius:var(--radius-control);border:1px solid var(--border-control);background:var(--surface);color:var(--on-surface);padding:10px 12px;font:inherit;font-size:16px;line-height:1.5}',
    '.jbs-compose textarea{min-height:150px;resize:vertical}',
    '.jbs-compose input::placeholder,.jbs-compose textarea::placeholder{color:var(--outline)}',
    '.jbs-when{display:grid;grid-template-columns:repeat(auto-fit,minmax(138px,1fr));gap:10px}',
    '.jbs-when>div{display:flex;flex-direction:column;gap:6px;min-width:0}',
    '.jbs-hint{margin:0;font-size:13px;color:var(--outline)}',
    '.jbs-select{width:100%;min-height:44px;padding:8px 10px;border:1px solid var(--outline-variant);border-radius:var(--radius-control);background:var(--surface);color:var(--ink);font:inherit}',
    '.jbs-series{display:flex;flex-direction:column;gap:10px;padding:16px}',
    '.jbs-series__head{display:flex;align-items:center;flex-wrap:wrap;gap:10px}',
    '.jbs-series__head .jbs-post__title{flex:1;min-width:160px;margin:0}',
    '.jbs-series__next{margin:0;font-weight:600;color:var(--ink)}',
    '.jbs-series__pic{max-width:160px;max-height:160px;border-radius:var(--radius-control);object-fit:cover}',
    '.jbs-series__bar{display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:12px}',
    '.jbs-series__bulk{flex-direction:row;flex-wrap:wrap;margin-bottom:12px}',
    '.jbs-sgroup{font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--on-secondary-container);margin:18px 0 6px}',
    '.jbs-schk{display:inline-flex;align-items:center;justify-content:center;min-width:44px;min-height:44px}',
    '.jbs-schk input{width:20px;height:20px}',
    /* head extras */
    '.jbs-modes{margin:0 0 20px}',
    '.jbs-modes .jbs-seg__btn{gap:8px}',
    '.jbs-head+.jbs-note,.jbs-modes+.jbs-note{margin-bottom:16px}',
    /* composer */
    '.jbs-compose{padding:var(--card-pad-sm);display:flex;flex-direction:column;gap:14px;margin-bottom:20px}',
    '.jbs-compose__h{font-family:var(--font-display);font-size:18px;font-weight:700;letter-spacing:-.015em;color:var(--primary);margin:0}',
    '.jbs-compose__grid{display:grid;grid-template-columns:minmax(0,1fr);gap:16px}',
    '.jbs-compose__main,.jbs-compose__side{display:flex;flex-direction:column;gap:8px;min-width:0}',
    '.jbs-compose .jbs-label{margin-top:6px}',
    '.jbs-compose__rule{display:flex;align-items:center;gap:8px}',
    '.jbs-compose__rule .jbs-i{width:18px;height:18px}',
    '.jbs-file{position:relative;align-self:flex-start;cursor:pointer}',
    '.jbs-file input{position:absolute;inset:0;opacity:0;cursor:pointer;width:100%}',
    '.jbs-file.is-busy{opacity:.55}',
    '.jbs-file:focus-within{outline:2px solid var(--accent);outline-offset:2px}',
    '.jbs-pick{display:flex;flex-direction:column;gap:8px;align-items:flex-start}',
    '.jbs-pick img,.jbs-pick video{width:100%;max-height:240px;object-fit:cover;border-radius:var(--radius-control);border:1px solid var(--outline-variant);display:block}',
    '.jbs-kind--wide span{flex-direction:column;align-items:flex-start;justify-content:center;gap:0;padding:6px 14px;min-height:52px}',
    '.jbs-kind--wide small{font-size:12px;font-weight:500;opacity:.85}',
    /* calendar */
    '.jbs-cal__bar{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:14px}',
    '.jbs-cal__nav{display:flex;align-items:center;gap:8px}',
    '.jbs-cal__tools{display:flex;align-items:center;gap:8px;flex-wrap:wrap}',
    '.jbs-cal__title{font-family:var(--font-display);font-size:18px;font-weight:700;letter-spacing:-.015em;color:var(--primary);margin:0;min-width:9ch;text-align:center;white-space:nowrap}',
    '.jbs-cal__grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:1px;background:var(--outline-variant);border:1px solid var(--outline-variant);border-radius:var(--radius);overflow:hidden;margin:0 var(--jbs-cal-bleed,0px) 16px}',
    '.jbs-cal__grid.is-loading{opacity:.6}',
    '.jbs-cal__dow{background:var(--surface-table-head);padding:8px 0;text-align:center;font-size:12px;font-weight:700;letter-spacing:.02em;text-transform:uppercase;color:var(--on-surface-variant)}',
    '.jbs .jbs-day{position:relative;display:flex;flex-direction:column;align-items:center;gap:2px;min-height:60px;padding:6px 2px;background:var(--surface);text-align:left;min-width:0;transition:background .15s var(--ease-ui)}',
    '@media (hover:hover){.jbs .jbs-day:hover{background:var(--accent-hover-bg)}}',
    '.jbs .jbs-day.is-out{background:var(--ground)}',
    '.jbs .jbs-day.is-out .jbs-day__n{color:var(--outline)}',
    '.jbs .jbs-day.is-sel,.jbs .jbs-day.is-sel:hover{background:var(--accent-tint);box-shadow:inset 0 0 0 2px var(--accent)}',
    '.jbs .jbs-day:focus-visible{outline-offset:-2px}',
    '.jbs-day__n{font-size:13.5px;font-weight:600;color:var(--on-surface);font-variant-numeric:tabular-nums;width:26px;height:26px;display:inline-flex;align-items:center;justify-content:center;border-radius:var(--radius-pill)}',
    '.jbs-day.is-today .jbs-day__n{background:var(--accent-deep);color:var(--on-accent)}',
    '.jbs-day__count{min-width:20px;height:20px;padding:0 6px;border-radius:var(--radius-pill);background:var(--accent-tint);color:var(--on-secondary-container);font-size:12px;font-weight:700;display:inline-flex;align-items:center;justify-content:center}',
    '.jbs-day__items{display:none;flex-direction:column;gap:3px;min-width:0}',
    '.jbs-ev{display:block;font-size:12px;line-height:1.35;padding:2px 6px;border-radius:4px;border-left:3px solid var(--outline);background:var(--surface-container-low);color:var(--on-surface);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    '.jbs-ev[data-jbs-evpick]{cursor:pointer;min-height:44px;display:flex;align-items:center;gap:4px}',
    '.jbs-ev[data-jbs-evpick]:hover{filter:brightness(.96)}',
    '.jbs-ev b{font-weight:700;font-variant-numeric:tabular-nums}',
    '.jbs-ev--ok{border-left-color:var(--ok);background:var(--ok-bg)}.jbs-ev--warn{border-left-color:var(--warn);background:var(--warn-bg)}',
    '.jbs-ev--bad{border-left-color:var(--bad);background:var(--bad-bg)}.jbs-ev--info{border-left-color:var(--accent);background:var(--accent-tint)}',
    '.jbs-ev--more{border-left-color:transparent;background:none;color:var(--outline);font-weight:600}',
    '.jbs-agenda{padding:var(--card-pad-sm);margin-bottom:16px}',
    '.jbs-agenda__head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px}',
    '.jbs-agenda__head h3{font-family:var(--font-display);font-size:16px;font-weight:700;letter-spacing:-.015em;color:var(--primary);margin:0}',
    '.jbs-agenda__none{margin:0;padding:18px 0 8px;color:var(--outline);font-size:14px}',
    '.jbs-agenda__list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column}',
    '.jbs-ag{padding:12px 0;border-top:1px solid var(--outline-variant);display:flex;flex-direction:column;gap:12px}',
    '.jbs-ag__row{display:flex;align-items:center;gap:12px;flex-wrap:wrap}',
    '.jbs-ag__time{font-size:13.5px;font-weight:700;color:var(--on-surface);font-variant-numeric:tabular-nums;min-width:68px}',
    '.jbs-ag__main{flex:1;min-width:180px}',
    '.jbs-ag__title{font-weight:600;color:var(--on-surface);overflow-wrap:anywhere}',
    '.jbs-ag__meta{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:13px;color:var(--on-surface-variant);margin-top:4px}',
    '.jbs-conn{padding:var(--card-pad-sm);display:flex;flex-direction:column;gap:10px}',
    '.jbs-conn ul{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}',
    '.jbs-conn li{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:13.5px;color:var(--on-surface-variant)}',
    '.jbs-conn li b{color:var(--on-surface);min-width:9ch}',
    /* loading: space is held, so nothing jumps when the posts arrive */
    '.jbs-skel{background:var(--surface-container);border-radius:6px;animation:jbs-pulse 1.4s ease-in-out infinite}',
    '.jbs-skel--title{height:22px;width:60%}.jbs-skel--line{height:14px;width:100%}.jbs-skel--short{height:14px;width:40%}',
    '.jbs-media.jbs-skel{border-radius:0}',
    '@keyframes jbs-pulse{0%,100%{opacity:1}50%{opacity:.55}}',
    '@media (prefers-reduced-motion:reduce){.jbs-skel{animation:none}.jbs *{transition:none!important}}',
    /* wider than a phone: buttons sit in a row; wider still: picture beside the words */
    '@media (min-width:560px){.jbs-actions{flex-direction:row;flex-wrap:wrap}.jbs-post__head{flex-direction:row;align-items:flex-start;justify-content:space-between;gap:12px}.jbs-post__badges{justify-content:flex-end;flex:none;max-width:50%}}',
    '@media (min-width:700px){.jbs .jbs-day{min-height:112px;align-items:stretch;gap:4px;padding:6px}.jbs-cal__title{font-size:20px}.jbs-cal__dow{font-size:12px;letter-spacing:.06em}.jbs-cal__grid--week .jbs-day{min-height:230px}.jbs-day__items{display:flex}.jbs-day__count{display:none}.jbs-compose__grid{grid-template-columns:minmax(0,1.4fr) minmax(0,1fr);gap:24px}.jbs-compose{padding:var(--card-pad)}.jbs-agenda,.jbs-conn{padding:var(--card-pad)}}',
    '@media (min-width:860px){.jbs-post{max-width:620px;margin-left:auto;margin-right:auto;width:100%}.jbs-post__body{padding:var(--card-pad)}}'
  ].join('');

  function addStyle(doc) {
    if (doc.getElementById('jbs-style')) return;
    var st = doc.createElement('style');
    st.id = 'jbs-style';
    st.textContent = CSS;
    (doc.head || doc.documentElement).appendChild(st);
  }

  function mount(el, opts) {
    opts = opts || {};
    if (el.getAttribute('data-jbs-mounted')) return el.__jbSoc || null;
    el.setAttribute('data-jbs-mounted', '1');
    var doc = el.ownerDocument || global.document;
    var variant = opts.variant || el.getAttribute('data-variant') || 'page';
    addStyle(doc);
    el.classList.add('jbs');
    el.setAttribute('data-jbs-variant', variant);
    el.innerHTML = '<div data-jbs-slot="head"></div><div data-jbs-slot="compose"></div>' +
      '<section data-jbs-slot="body" aria-label="Posts"></section>';
    var head = el.querySelector('[data-jbs-slot="head"]'), compose = el.querySelector('[data-jbs-slot="compose"]'),
      body = el.querySelector('[data-jbs-slot="body"]');
    /* What a person typed survives a redraw: fields are keyed by their form and name, read before, put back after. */
    function fieldKey(f) {
      var form = f.closest && f.closest('[data-jbs-form]');
      if (!form || !f.name || f.type === 'file') return null;
      return form.getAttribute('data-jbs-form') + '|' + (form.getAttribute('data-jbs-id') || '') + '|' + f.name +
        (f.type === 'radio' || f.type === 'checkbox' ? '|' + f.value : '');
    }
    function typed() {
      var out = {};
      Array.prototype.forEach.call(el.querySelectorAll('[data-jbs-form] input,[data-jbs-form] textarea'), function (f) {
        var k = fieldKey(f);
        if (k) out[k] = (f.type === 'radio' || f.type === 'checkbox') ? { checked: f.checked } : { value: f.value };
      });
      return out;
    }
    function retype(saved) {
      Array.prototype.forEach.call(el.querySelectorAll('[data-jbs-form] input,[data-jbs-form] textarea'), function (f) {
        var v = saved[fieldKey(f)];
        if (!v) return;
        if ('checked' in v) f.checked = v.checked; else f.value = v.value;
      });
    }
    function render(S) {
      var active = doc.activeElement, sel = null;
      if (active && el.contains(active)) {
        sel = active.id ? '#' + active.id : null;
        ['view', 'mode', 'day', 'span', 'cal'].forEach(function (k) {
          var v = active.getAttribute('data-jbs-' + k);
          if (!sel && v !== null) sel = '[data-jbs-' + k + '="' + v + '"]';
        });
      }
      var saved = typed();
      head.innerHTML = headHtml(S, variant);
      compose.innerHTML = composeHtml(S);
      body.innerHTML = bodyHtml(S);
      retype(saved);
      if (sel) { var again = el.querySelector(sel); if (again && again.focus) again.focus(); }
      el.setAttribute('data-jbs-ready', S.loaded || S.gate ? '1' : '0');
      // state for a host page or a test to read. Never a name the click handler acts on: a click that lands on
      // nothing would climb to this element, redraw, and swallow the form submit under the finger.
      el.setAttribute('data-jbs-at-view', S.view || '');
      el.setAttribute('data-jbs-at-mode', S.mode);
    }
    var here = (global.location && global.location.pathname) || '/';
    var ctl = createController(opts.backend || socBackend(), render, {
      view: opts.view || el.getAttribute('data-view') || null,
      mode: opts.mode || el.getAttribute('data-mode') || 'feed',
      signInHref: opts.signInHref || ('/?redirect=' + encodeURIComponent(variant === 'hub' ? '/hub/' : here))
    });
    function cssId(id) { return global.CSS && global.CSS.escape ? global.CSS.escape(id) : id; }
    function focusIn(sel) { var f = el.querySelector(sel); if (f && f.focus) f.focus(); }
    el.addEventListener('click', function (e) {
      var t = e.target.closest && e.target.closest('[data-jbs-view],[data-jbs-verb],[data-jbs-platform],[data-jbs-expand],[data-jbs-cancel],[data-jbs-thread],[data-jbs-refresh],[data-jbs-mode],[data-jbs-compose],[data-jbs-compose-close],[data-jbs-unpick],[data-jbs-cal],[data-jbs-span],[data-jbs-evpick],[data-jbs-day],[data-jbs-pick],[data-jbs-slide],[data-jbs-bulk],[data-jbs-pause],[data-jbs-practice],[data-jbs-cleardate],[data-jbs-mint],[data-jbs-copy],[data-jbs-sact],[data-jbs-ssort],[data-jbs-sbulk],[data-jbs-retry]');
      if (!t || t === el || !el.contains(t)) return;
      var d = t.dataset;
      if (d.jbsSact) return d.jbsSact === 'reload' ? ctl.loadSeries() : ctl.seriesAct(d.jbsSid, d.jbsSact);
      if (d.jbsSsort) return ctl.seriesSort(d.jbsSsort);
      if (d.jbsSbulk) return ctl.seriesBulk(d.jbsSbulk);
      if (d.jbsView) return ctl.setView(d.jbsView);
      if (d.jbsMode) return ctl.setMode(d.jbsMode);
      if (d.jbsPlatform) return ctl.setPlatform(d.jbsId, d.jbsPlatform);
      if (d.jbsExpand) return ctl.expand(d.jbsExpand);
      if (d.jbsCancel) return ctl.closeForm(d.jbsCancel);
      if (d.jbsThread) return ctl.openThread(d.jbsThread);
      if (d.jbsRefresh) return ctl.load(!!ctl.state.loaded);
      if (d.jbsComposeClose) return ctl.closeCompose();
      if (d.jbsUnpick) return ctl.unpick();
      if (d.jbsCal === 'today') return ctl.calToday();
      if (d.jbsCal) return ctl.calMove(d.jbsCal === 'next' ? 1 : -1);
      if (d.jbsSpan) return ctl.calSpan(d.jbsSpan);
      if (d.jbsEvpick) {
        ctl.calOpen(d.jbsEvday, d.jbsEvpick);
        var opened = el.querySelector('[data-jbs-card="' + cssId(d.jbsEvpick) + '"]');
        if (opened && opened.scrollIntoView) opened.scrollIntoView({ block: 'start', behavior: 'auto' });
        return;
      }
      if (d.jbsDay) return ctl.calSelect(d.jbsDay);
      if (d.jbsPick) return ctl.calPick(d.jbsPick);
      if (d.jbsSlide) return ctl.slide(d.jbsSlide, +d.jbsDir || 1);
      if (d.jbsBulk) return ctl.bulkApprove();
      if (d.jbsRetry) return ctl.retryUpload(d.jbsRetry);
      if (d.jbsCleardate) return ctl.act(d.jbsCleardate, 'cleardate');
      if (d.jbsPause) return ctl.togglePause(d.jbsPause === 'pause' || d.jbsPause === 'resume' ? d.jbsPause : undefined);
      if (d.jbsPractice) return ctl.togglePractice();
      if (d.jbsMint) return ctl.mintShare(d.jbsMint);
      if (d.jbsCopy) {
        var box = el.querySelector('[data-jbs-share="' + cssId(d.jbsCopy) + '"] input');
        if (box && global.navigator && global.navigator.clipboard) global.navigator.clipboard.writeText(box.value).then(function () { ctl.copied(d.jbsCopy); }, function () { box.select(); });
        else if (box) box.select();
        return;
      }
      if (t.hasAttribute('data-jbs-compose')) {
        ctl.openCompose(d.jbsCompose || '');
        focusIn('#jbs-c-title');
        if (compose.scrollIntoView) compose.scrollIntoView({ block: 'start', behavior: 'auto' });
        return;
      }
      if (d.jbsVerb === 'changes' || d.jbsVerb === 'comment' || d.jbsVerb === 'repeat' || d.jbsVerb === 'repost' || d.jbsVerb === 'schedule' || d.jbsVerb === 'edit' || d.jbsVerb === 'picture' || d.jbsVerb === 'reject' || d.jbsVerb === 'share') {
        ctl.openForm(d.jbsId, d.jbsVerb);
        focusIn('[data-jbs-card="' + cssId(d.jbsId) + '"] ' + ((d.jbsVerb === 'schedule' || d.jbsVerb === 'repost') ? 'input[type=date]' : d.jbsVerb === 'repeat' ? 'select' : 'textarea'));
        return;
      }
      if (d.jbsVerb) ctl.act(d.jbsId, d.jbsVerb);
    });
    // the calendar is a grid: the arrow keys move between days, a week at a time up and down
    el.addEventListener('keydown', function (e) {
      var step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
      var t = e.target;
      if ((e.key === 'Enter' || e.key === ' ') && t && t.getAttribute && t.getAttribute('data-jbs-evpick')) { e.preventDefault(); t.click(); return; }
      if (!step || !t || !t.getAttribute || !t.getAttribute('data-jbs-day')) return;
      var days = Array.prototype.slice.call(el.querySelectorAll('[data-jbs-day]'));
      var to = days[days.indexOf(t) + step];
      if (!to) return;
      e.preventDefault();
      to.focus();
    });
    el.addEventListener('change', function (e) {
      var f = e.target;
      if (f && f.getAttribute && f.getAttribute('data-jbs-ssel')) { ctl.seriesSelect(f.getAttribute('data-jbs-ssel'), !!f.checked); return; }
      if (f && f.getAttribute && f.getAttribute('data-jbs-file') && f.files && f.files[0]) ctl.upload(f.files[0]);
      else if (f && f.getAttribute && f.getAttribute('data-jbs-card-file') && f.files && f.files[0]) ctl.replacePicture(f.getAttribute('data-jbs-card-file'), f.files[0]);
    });
    el.addEventListener('submit', function (e) {
      var sf = e.target;
      if (sf && sf.getAttribute && sf.getAttribute('data-jbs-sform')) {
        e.preventDefault();
        var sid = sf.getAttribute('data-jbs-sid'), sk = sf.getAttribute('data-jbs-sform');
        var sval = function (name) { var x = sf.querySelector('[name="' + name + '"]'); return x ? x.value : ''; };
        if (sk === 'update') ctl.seriesAct(sid, 'update', { body: repeatBody(sval) });
        else {
          var sbad2 = momentProblem(sval('date'), sval('time'));
          if (sbad2) { ctl.seriesFail(sid, sbad2, { date: sval('date'), time: sval('time') }); return; }
          var sw = toIso(sval('date'), sval('time')); if (sw) ctl.seriesAct(sid, sk, { when: sw });
        }
        return;
      }
      var f = e.target;
      if (!f || !f.getAttribute || !f.getAttribute('data-jbs-form')) return;
      e.preventDefault();
      var id = f.getAttribute('data-jbs-id'), kind = f.getAttribute('data-jbs-form');
      function val(name) { var x = f.querySelector('[name="' + name + '"]'); return x ? x.value : ''; }
      if (kind === 'compose') {
        var plats = Array.prototype.map.call(f.querySelectorAll('input[name="platform"]:checked'), function (x) { return x.value; });
        var send = !(e.submitter && e.submitter.value === '0');
        ctl.create({ title: val('title'), caption: val('caption'), platforms: plats, date: val('date'), time: val('time') }, send);
      } else if (kind === 'schedule') {
        var sbad = momentProblem(val('date'), val('time'));
        if (sbad) { ctl.formFail(id, sbad, { date: val('date'), time: val('time') }); return; }
        var when = toIso(val('date'), val('time'));
        if (when) ctl.act(id, 'schedule', { when: when, note: val('note').trim() });
      } else if (kind === 'repeat') {
        ctl.makeSeries(id, repeatBody(val));
      } else if (kind === 'repost') {
        var rbad = momentProblem(val('date'), val('time'));
        if (rbad) { ctl.formFail(id, rbad, { date: val('date'), time: val('time') }); return; }
        var rwhen = toIso(val('date'), val('time'));
        if (rwhen) ctl.act(id, 'repost', { when: rwhen });
      } else if (kind === 'reject') {
        var why = val('reason').trim();
        if (why) ctl.act(id, 'reject', { reason: why });
      } else if (kind === 'edit') {
        var words = val('words');
        if (words.trim()) ctl.act(id, 'edit', { words: words });
      } else if (kind === 'picture') {
        var md = f.querySelector('input[name="mode"]:checked');
        var pn = val('notes').trim();
        if (pn) ctl.act(id, 'picture', { mode: md ? md.value : 'regenerate', notes: pn });
      } else if (kind === 'changes') {
        var k = f.querySelector('input[name="kind"]:checked');
        var notes = val('notes').trim();
        if (notes) ctl.act(id, 'changes', { kind: k ? k.value : 'change_text', notes: notes });
      } else {
        var text = val('text').trim();
        if (text) ctl.act(id, 'comment', { text: text });
      }
    });
    /* In step with the other mount: reload when the tab comes back, and every 30 s while it is open. */
    function onVis() { if (!doc.hidden && el.isConnected !== false) ctl.poll(); }
    doc.addEventListener('visibilitychange', onVis);
    var timer = global.setInterval ? global.setInterval(function () {
      if (el.isConnected === false) { global.clearInterval(timer); doc.removeEventListener('visibilitychange', onVis); return; }
      if (!doc.hidden) ctl.poll();
    }, POLL_MS) : null;
    ctl.load(false);
    el.__jbSoc = ctl;
    return ctl;
  }

  function autoMount() {
    var nodes = global.document.querySelectorAll('[data-jb-soc]');
    Array.prototype.forEach.call(nodes, function (n) { mount(n); });
  }

  global.jbSoc = {
    contract: 'v1', VIEWS: VIEWS, PLATFORM: PLATFORM, STAGE: STAGE, CSS: CSS, esc: esc, safePath: safePath,
    normalizeCard: normalizeCard, normalizeList: normalizeList, captionFor: captionFor, verbsFor: verbsFor, editTarget: editTarget, annotate: annotate,
    firstView: firstView, cardHtml: cardHtml, listHtml: listHtml, tabsHtml: tabsHtml, headHtml: headHtml,
    momentProblem: momentProblem, bodyHtml: bodyHtml, calendarHtml: calendarHtml, composeHtml: composeHtml, connHtml: connHtml,
    gridDays: gridDays, calendarItems: calendarItems, channelsOf: channelsOf, composePlatforms: composePlatforms,
    ymd: ymd, toIso: toIso, localParts: localParts,
    socBackend: socBackend, createController: createController, mount: mount, SocError: SocError
  };
  if (!global.document || !global.document.querySelectorAll) return;          // loaded for tests: no page
  if (global.document.readyState === 'loading') global.document.addEventListener('DOMContentLoaded', autoMount);
  else autoMount();
})(typeof window !== 'undefined' ? window : globalThis);

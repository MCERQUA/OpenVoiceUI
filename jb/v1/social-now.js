/*
 * social-now.js -- "Time to post": what a person has to do about approved social posts, and what goes out by itself.
 *
 *   <div data-jb-soc-now></div>          (the Hub's social screens put it under their tabs)
 *
 * Reads GET /api/biz/v1/soc/due once a minute while the page is open:
 *   to_post  approved by the owner, not out yet. "now" = its time has come (or the scheduler could not post it): the exact
 *            words per platform to copy, the pictures to save, and "I posted it". Later ones are behind one button.
 *   coming   goes out by itself on its day: move it, or take it out. Asked is not done: it says "being taken out" until
 *            the server has read it back.
 * Nothing to do and nothing coming = nothing is drawn. The server decides everything; this draws its answer.
 *
 * FAIL-OPEN: a server without this route (404) draws nothing. No browser storage. Design tokens only.
 */
(function (global) {
  'use strict';
  var BASE = '/api/biz/v1/soc', POLL_MS = 60000;
  var PLATFORM = { facebook: 'Facebook', instagram: 'Instagram', google_business: 'Google Business', youtube: 'YouTube',
    tiktok: 'TikTok', linkedin: 'LinkedIn', x: 'X' };
  var OPEN = { facebook: 'https://www.facebook.com/', instagram: 'https://www.instagram.com/', google_business: 'https://business.google.com/',
    youtube: 'https://studio.youtube.com/', tiktok: 'https://www.tiktok.com/', linkedin: 'https://www.linkedin.com/', x: 'https://x.com/' };
  var TO_DO = ['hand', 'draft', 'failed'];

  function esc(s) {
    return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function has(list, x) { return (list || []).indexOf(x) !== -1; }
  function name(p) { return PLATFORM[p] || p; }
  /** Same-origin paths only: a picture that is not "/something" is never drawn. */
  function safePath(u) { return typeof u === 'string' && /^\/(?!\/)[^\s"'<>\\]*$/.test(u) ? u : null; }
  function small(u) { return u.indexOf('/uploads/') === 0 && u.indexOf('?') === -1 ? u + '?w=640' : u; }
  function when(iso, now) {
    var d = iso ? new Date(iso) : null;
    if (!d || isNaN(d.getTime())) return '';
    now = now || new Date();
    var time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    if (d.toDateString() === now.toDateString()) return 'today, ' + time;
    var o = { weekday: 'short', month: 'short', day: 'numeric' };
    if (d.getFullYear() !== now.getFullYear()) o.year = 'numeric';
    return d.toLocaleDateString([], o) + ', ' + time;
  }
  function posts(n) { return n + (n === 1 ? ' post' : ' posts'); }
  /** A file name a person finds back in their downloads. */
  function fileName(title, i, src) {
    var ext = (/\.([a-z0-9]{2,4})(?:\?|$)/i.exec(src) || [])[1];
    return (String(title || 'post').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40) || 'post') +
      '-' + (i + 1) + (ext ? '.' + ext.toLowerCase() : '');
  }
  /** A day + time typed on this person's own clock. null when fine, else one plain sentence. */
  function momentProblem(date, time, now) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date || ''), t = /^(\d{2}):(\d{2})$/.exec(time || '');
    if (!m || !t) return 'Pick a day and a time.';
    var x = new Date(+m[1], +m[2] - 1, +m[3], +t[1], +t[2]);
    if (isNaN(x.getTime()) || x.getHours() !== +t[1] || x.getMinutes() !== +t[2] || x.getDate() !== +m[3]) {
      return 'That time does not exist on that day because the clocks change. Pick another time.';
    }
    return x <= (now || new Date()) ? 'Pick a day and time that has not passed yet.' : null;
  }

  // ── drawing (pure: every value escaped, returns HTML strings) ────────────────────────────────────
  function btn(act, attrs, label, kind, busy) {
    return '<button type="button" class="jbn-btn jbn-btn--' + (kind || 'ghost') + '" data-jbn="' + act + '" ' + attrs + (busy ? ' disabled' : '') + '>' + label + '</button>';
  }
  function at(c, p) { return 'data-id="' + esc(c.id) + '"' + (p ? ' data-platform="' + esc(p) + '"' : ''); }

  function picturesHtml(c) {
    var ms = (c.media || []).map(function (m) { return { src: safePath(m && (m.src || m.url)), video: !!m && m.kind === 'video', alt: (m && m.alt) || '' }; })
      .filter(function (m) { return m.src; });
    if (!ms.length) return '';
    return '<div class="jbn-pics">' + ms.map(function (m, i) {
      var what = (m.video ? 'video' : 'picture') + (ms.length > 1 ? ' ' + (i + 1) : '');
      return '<figure>' + (m.video ? '<video src="' + esc(m.src) + '" controls preload="metadata" playsinline></video>'
        : '<img src="' + esc(small(m.src)) + '" alt="' + esc(m.alt || 'Picture for ' + c.title) + '" loading="lazy">') +
        '<a class="jbn-btn jbn-btn--ghost" href="' + esc(m.src) + '" download="' + esc(fileName(c.title, i, m.src)) + '">Save the ' + what + '</a></figure>';
    }).join('') + '</div><p class="jbn-hint">On a phone you can also hold the picture and save it to your photos.</p>';
  }

  function platformHtml(c, p, S, now) {
    var n = esc(name(p.platform)), busy = S.busy;
    if (p.status === 'posted') {
      return '<div class="jbn-plat is-done"><p>Posted on ' + n + (p.at ? ', ' + esc(when(p.at, now)) : '') + '</p>' +
        btn('undo', at(c, p.platform), 'Undo', 'ghost', busy) + '</div>';
    }
    if (p.status === 'published') return '<div class="jbn-plat is-done"><p>Went out on ' + n + (p.at ? ', ' + esc(when(p.at, now)) : '') + '</p></div>';
    if (!has(TO_DO, p.status)) return '<div class="jbn-plat is-done"><p>' + n + ' goes out by itself</p></div>';
    var note = p.status === 'failed' ? '<p class="jbn-note jbn-note--warn">This did not go out on ' + n + '. ' + esc(p.reason || '') + '</p>'
      : p.status === 'draft' ? '<p class="jbn-note">There is a draft of this in the scheduler, but nobody scheduled it.</p>' : '';
    return '<div class="jbn-plat"><h4>' + n + '</h4>' + note +
      (p.words ? '<p class="jbn-words" data-jbn-words="' + esc(c.id + ':' + p.platform) + '" tabindex="0">' + esc(p.words) + '</p>'
        : '<p class="jbn-hint">No words are written for ' + n + '.</p>') +
      '<div class="jbn-acts">' + (p.words ? btn('copy', at(c, p.platform), S.copied === c.id + ':' + p.platform ? 'Copied' : 'Copy the words', 'ghost', false) : '') +
      (OPEN[p.platform] ? '<a class="jbn-btn jbn-btn--ghost" href="' + OPEN[p.platform] + '" target="_blank" rel="noopener noreferrer">Open ' + n + '</a>' : '') +
      btn('posted', at(c, p.platform), busy === 'posted:' + c.id + ':' + p.platform ? 'Saving' : 'I posted it on ' + n, 'primary', busy) + '</div></div>';
  }

  function postHtml(c, S, now) {
    var line = c.when === 'no_date' ? 'No day picked' : (c.failed ? 'Planned for ' : c.when === 'now' ? 'Its time was ' : 'Its day is ') + when(c.scheduled_at, now);
    return '<article class="jbn-post" data-jbn-post="' + esc(c.id) + '"><header><h3>' + esc(c.title) + '</h3><p class="jbn-when">' + esc(line) + '</p></header>' +
      '<div class="jbn-body">' + picturesHtml(c) + '<div class="jbn-plats">' + (c.platforms || []).map(function (p) { return platformHtml(c, p, S, now); }).join('') + '</div></div></article>';
  }

  function comingHtml(c, S, now) {
    var ps = c.platforms || [], auto = ps.filter(function (p) { return !has(TO_DO.concat(['posted', 'published']), p.status); });
    var list = (auto.length ? auto : ps).map(function (p) { return name(p.platform); }).join(' and ');
    var mine = ps.filter(function (p) { return has(TO_DO, p.status); }).map(function (p) { return name(p.platform); }).join(' and ');
    var asked = c.recall, late = ps.some(function (p) { return p.status === 'unconfirmed'; });
    var says = asked ? (asked.then === 'withdrawn' ? 'Being taken out. It will not be posted.' : asked.scheduled_at ? 'Being moved to ' + when(asked.scheduled_at, now) + '.'
      : 'Being taken out of the schedule.') : late ? 'Its time has passed and the scheduler has not confirmed it yet. Look at the page before you post it again.'
      : c.waiting ? 'It is put into the schedule a few minutes after the approval.' : '';
    var f = S.form && S.form.id === c.id ? S.form : null, acts = '';
    if (f && f.kind === 'move') {
      acts = '<form class="jbn-form" data-jbn-form="move" data-id="' + esc(c.id) + '"><label>Day<input type="date" name="date" value="' + esc(f.date) + '" required></label>' +
        '<label>Time<input type="time" name="time" value="' + esc(f.time) + '" required></label><div class="jbn-acts"><button type="submit" class="jbn-btn jbn-btn--primary"' + (S.busy ? ' disabled' : '') + '>Move it</button>' +
        btn('cancel', '', 'Cancel', 'ghost', false) + '</div></form>';
    } else if (f && f.kind === 'out') {
      acts = '<p class="jbn-hint">Take it out of the schedule. What then?</p><div class="jbn-acts">' + btn('keep', at(c), 'Keep it, no longer by itself', 'ghost', S.busy) +
        btn('drop', at(c), 'Do not post it at all', 'ghost', S.busy) + btn('cancel', '', 'Leave it in', 'ghost', false) + '</div>';
    } else if (!asked && !c.waiting && !late) {
      acts = '<div class="jbn-acts">' + btn('move', at(c), 'Change the day', 'ghost', S.busy) + btn('out', at(c), 'Take it out', 'ghost', S.busy) + '</div>';
    }
    return '<li><p class="jbn-row"><b>' + esc(c.title) + '</b><span>' + esc(when(c.scheduled_at, now)) + ' on ' + esc(list) + '</span></p>' +
      (says ? '<p class="jbn-hint' + (late ? ' is-warn' : '') + '">' + esc(says) + '</p>' : '') +
      (mine && !c.waiting ? '<p class="jbn-hint">On ' + esc(mine) + ' you post it yourself. It is ready here when its time comes.</p>' : '') + acts + '</li>';
  }

  function html(S, now) {
    var d = S.data;
    if (!d) return '';
    var nowList = (d.to_post || []).filter(function (c) { return c.when === 'now'; });
    var later = (d.to_post || []).filter(function (c) { return c.when !== 'now' && !has((d.coming || []).map(function (x) { return x.id; }), c.id); });
    var coming = d.coming || [];
    var h = '';
    if (S.say) h += '<p class="jbn-note jbn-note--' + S.say.kind + '" role="status">' + esc(S.say.text) + (S.say.undo ? ' ' + btn('undo', at(S.say.undo, S.say.undo.platform), 'Undo', 'ghost', S.busy) : '') + '</p>';
    if (nowList.length) {
      h += '<section aria-label="Time to post"><h2>Time to post <span class="jbn-count">' + nowList.length + '</span></h2>' +
        '<p class="jbn-sub">Approved, and its time has come. Copy the words, save the picture, post it, then say so here.</p>' +
        nowList.map(function (c) { return postHtml(c, S, now); }).join('') + '</section>';
    }
    if (coming.length) {
      h += '<section aria-label="Going out by itself"><button type="button" class="jbn-fold" data-jbn="fold" data-id="coming" aria-expanded="' + !!S.open.coming + '"><b>Going out by itself</b><span>' + posts(coming.length) +
        ', next ' + esc(when(coming[0].scheduled_at, now)) + '</span></button>' + (S.open.coming ? '<ul class="jbn-list">' + coming.map(function (c) { return comingHtml(c, S, now); }).join('') + '</ul>' : '') + '</section>';
    }
    if (later.length) {
      var dated = later.filter(function (c) { return c.when === 'later'; });
      h += '<section aria-label="Approved, to post yourself"><button type="button" class="jbn-fold" data-jbn="fold" data-id="later" aria-expanded="' + !!S.open.later + '"><b>Approved, yours to post</b><span>' + posts(later.length) +
        (dated.length ? ', next ' + esc(when(dated[0].scheduled_at, now)) : ', no day picked yet') + '</span></button>' + (S.open.later ? later.map(function (c) { return postHtml(c, S, now); }).join('') : '') + '</section>';
    }
    return h;
  }

  // ── the server ───────────────────────────────────────────────────────────────────────────────────
  function backend(fetchImpl) {
    function call(method, path, body) {
      var o = { method: method, headers: { 'Accept': 'application/json' }, credentials: 'same-origin', cache: 'no-store' };
      if (body !== undefined) { o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
      var f = fetchImpl || (typeof global.authFetch === 'function' ? global.authFetch : global.fetch);
      return f(BASE + path, o).then(function (r) {
        return r.text().then(function (t) {
          var data = {};
          try { data = t ? JSON.parse(t) : {}; } catch (e) { data = {}; }
          if (r.ok) return data;
          var err = new Error(data.error || 'That did not go through. Try again in a minute.');
          err.status = r.status; err.code = data.code;
          throw err;
        });
      });
    }
    return {
      due: function () { return call('GET', '/due'); },
      post: function (id, what, body) { return call('POST', '/posts/' + encodeURIComponent(id) + '/' + what, body); }
    };
  }

  /** Copy for real: true only when the browser says it did. */
  function copyText(text) {
    var nav = global.navigator, doc = global.document;
    function old() {
      var ta = doc.createElement('textarea'), ok = false;
      ta.value = text; ta.setAttribute('readonly', ''); ta.style.position = 'fixed'; ta.style.top = '0'; ta.style.opacity = '0';
      doc.body.appendChild(ta); ta.select(); ta.setSelectionRange(0, text.length);
      try { ok = doc.execCommand('copy'); } catch (e) { ok = false; }
      doc.body.removeChild(ta);
      return ok;
    }
    if (nav && nav.clipboard && nav.clipboard.writeText) return nav.clipboard.writeText(text).then(function () { return true; }, function () { return old(); });
    return Promise.resolve(old());
  }

  function controller(el, opts) {
    var api = opts.backend || backend(opts.fetch), S = { data: null, open: {}, busy: null, say: null, form: null, copied: null };
    function draw() {
      if (el.innerHTML !== undefined) el.innerHTML = html(S, opts.now && opts.now());
      el.hidden = !el.innerHTML;
    }
    function find(id) {
      var d = S.data || {}, all = (d.to_post || []).concat(d.coming || []);
      for (var i = 0; i < all.length; i++) if (all[i].id === id) return all[i];
      return null;
    }
    function load() {
      return api.due().then(function (d) {
        if (S.form || S.busy) return;                       // never redraw under a person's hands
        S.data = d; draw();
      }, function (e) {
        if (!S.data) { S.data = null; draw(); }            // an older server, no pack, or signed out: draw nothing
        return e;
      });
    }
    function act(key, run, done) {
      if (S.busy) return Promise.resolve();
      S.busy = key; S.say = null; draw();
      return run().then(function (r) { S.busy = null; S.form = null; S.say = done(r); return load(); }, function (e) {
        S.busy = null;
        S.say = { kind: 'warn', text: e.status === 409 && e.code === 'stale_version' ? 'This post changed since you opened it. The new version is shown now.' : e.message };
        S.form = null;
        return load();
      }).then(draw);
    }
    function posted(id, platform, undo) {
      var c = find(id) || (S.say && S.say.undo && S.say.undo.id === id ? S.say.undo : null);
      if (!c) return Promise.resolve();
      return act('posted:' + id + ':' + platform, function () {
        return api.post(id, 'posted', { version: c.version, platform: platform, undo: undo ? true : undefined });
      }, function () {
        return undo ? { kind: 'info', text: 'Put back. It is not marked as posted on ' + name(platform) + '.' }
          : { kind: 'ok', text: '"' + c.title + '" is marked as posted on ' + name(platform) + '.', undo: { id: id, version: c.version, platform: platform, title: c.title } };
      });
    }
    function takeOut(id, body, text) {
      var c = find(id);
      if (!c) return Promise.resolve();
      body.version = c.version;
      return act('out:' + id, function () { return api.post(id, 'unschedule', body); }, function (r) {
        return { kind: r.may_be_too_late ? 'warn' : 'info', text: r.may_be_too_late ? r.says : text };
      });
    }
    function onClick(e) {
      var b = e.target && e.target.closest ? e.target.closest('[data-jbn]') : null;
      if (!b || b.disabled) return undefined;
      var what = b.getAttribute('data-jbn'), id = b.getAttribute('data-id'), p = b.getAttribute('data-platform');
      if (what === 'fold') { S.open[id] = !S.open[id]; draw(); return undefined; }
      if (what === 'cancel') { S.form = null; draw(); return undefined; }
      if (what === 'posted') return posted(id, p, false);
      if (what === 'undo') return posted(id, p, true);
      if (what === 'keep') return takeOut(id, { then: 'approved' }, 'It is being taken out of the schedule. That takes a few minutes.');
      if (what === 'drop') return takeOut(id, { then: 'withdrawn' }, 'It is being taken out. It will not be posted.');
      if (what === 'out') { S.form = { id: id, kind: 'out' }; draw(); return undefined; }
      if (what === 'move') {
        var c = find(id), d = c && c.scheduled_at ? new Date(c.scheduled_at) : new Date();
        function two(n) { return (n < 10 ? '0' : '') + n; }
        S.form = { id: id, kind: 'move', date: d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate()), time: two(d.getHours()) + ':' + two(d.getMinutes()) };
        draw(); return undefined;
      }
      if (what === 'copy') {
        var item = find(id), pl = item && item.platforms.filter(function (x) { return x.platform === p; })[0];
        if (!pl) return undefined;
        return copyText(pl.words).then(function (ok) {
          S.copied = ok ? id + ':' + p : null;
          S.say = ok ? null : { kind: 'warn', text: 'This browser did not let the page copy. Press and hold the words to copy them.' };
          draw();
          if (ok) global.setTimeout(function () { S.copied = null; if (!S.form && !S.busy) draw(); }, 4000);
        });
      }
      return undefined;
    }
    function onSubmit(e) {
      var f = e.target && e.target.closest ? e.target.closest('[data-jbn-form="move"]') : null;
      if (!f) return undefined;
      e.preventDefault();
      var date = f.elements.date.value, time = f.elements.time.value, bad = momentProblem(date, time, opts.now && opts.now());
      if (S.form) { S.form.date = date; S.form.time = time; }
      if (bad) { S.say = { kind: 'warn', text: bad }; draw(); return undefined; }
      var m = date.split('-'), t = time.split(':'), tz = '';
      try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (err) { tz = ''; }
      return takeOut(f.getAttribute('data-id'), { then: 'approved', scheduled_at: new Date(+m[0], m[1] - 1, +m[2], +t[0], +t[1]).toISOString(), tz: tz },
        'It is being moved. That takes a few minutes.');
    }
    return { S: S, load: load, draw: draw, onClick: onClick, onSubmit: onSubmit };
  }

  function mount(el, opts) {
    if (!el) return null;
    if (el.__jbn) return el.__jbn;
    opts = opts || {};
    var doc = el.ownerDocument || global.document;
    if (doc && doc.head && !doc.getElementById('jbn-css')) {
      var st = doc.createElement('style');
      st.id = 'jbn-css'; st.textContent = CSS;
      doc.head.appendChild(st);
    }
    el.classList.add('jbn');
    el.hidden = true;
    var ctl = el.__jbn = controller(el, opts), timer = null;
    el.addEventListener('click', ctl.onClick);
    el.addEventListener('submit', ctl.onSubmit);
    function tick() {
      if (el.isConnected === false) { global.clearInterval(timer); doc.removeEventListener('visibilitychange', seen); return; }
      if (!doc.hidden) ctl.load();
    }
    function seen() { if (!doc.hidden) tick(); }
    if (opts.poll !== false) { timer = global.setInterval(tick, POLL_MS); doc.addEventListener('visibilitychange', seen); }
    ctl.load();
    return ctl;
  }

  var CSS = [
    '.jbn{color:var(--ink);font:400 15px/1.55 var(--font-body);display:flex;flex-direction:column;gap:12px;margin:0 0 20px}',
    '.jbn[hidden]{display:none}',
    '.jbn *{box-sizing:border-box}',
    '.jbn section{background:var(--surface);border:1px solid var(--outline-variant);border-radius:var(--radius);box-shadow:var(--shadow-card);padding:16px}',
    '.jbn h2{font-family:var(--font-display);font-size:20px;font-weight:700;color:var(--primary);margin:0;display:flex;align-items:center;gap:8px}',
    '.jbn h3{font-family:var(--font-display);font-size:17px;font-weight:700;color:var(--primary);margin:0;overflow-wrap:anywhere}',
    '.jbn h4{font-size:14px;font-weight:700;color:var(--primary);margin:0 0 6px}',
    '.jbn p{margin:0}',
    '.jbn-count{background:var(--primary);color:var(--on-primary);border-radius:var(--radius-pill);padding:2px 10px;font-size:13px}',
    '.jbn .jbn-sub{color:var(--on-surface-variant);margin-top:4px}',
    '.jbn-post{border-top:1px solid var(--outline-variant);padding-top:16px;margin-top:16px}',
    '.jbn-when{color:var(--on-surface-variant);font-size:14px}',
    '.jbn-body{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;margin-top:12px}',
    '.jbn-pics{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px;align-items:start}',
    '.jbn-pics figure{margin:0;display:flex;flex-direction:column;gap:8px}',
    '.jbn-pics img,.jbn-pics video{width:100%;height:auto;max-height:320px;object-fit:contain;display:block;background:var(--surface-container);border-radius:var(--radius-control)}',
    '.jbn .jbn-hint{color:var(--on-surface-variant);font-size:13.5px}.jbn .jbn-hint.is-warn{color:var(--warn)}',
    '.jbn-plats{display:flex;flex-direction:column;gap:16px;min-width:0}',
    '.jbn-plat.is-done{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;color:var(--on-surface-variant)}',
    '.jbn-words{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--surface-container);border-radius:var(--radius-control);padding:12px;max-height:260px;overflow:auto;-webkit-user-select:text;user-select:text}',
    '.jbn-acts{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}',
    '.jbn-btn{display:inline-flex;align-items:center;justify-content:center;min-height:44px;padding:10px 16px;border-radius:var(--radius-control);font:600 14px/1.2 var(--font-body);text-align:center;text-decoration:none;cursor:pointer;border:1px solid transparent}',
    '.jbn .jbn-btn--primary{background:var(--primary);color:var(--on-primary)}.jbn .jbn-btn--primary:hover{background:var(--primary-hover)}',
    '.jbn .jbn-btn--ghost{background:var(--surface);border-color:var(--border-control);color:var(--primary)}.jbn .jbn-btn--ghost:hover{border-color:var(--accent);background:var(--accent-hover-bg)}',
    '.jbn-btn[disabled]{opacity:.55;cursor:not-allowed}',
    '.jbn a:focus-visible,.jbn button:focus-visible,.jbn input:focus-visible,.jbn-words:focus-visible{outline:2px solid var(--accent);outline-offset:2px}',
    '.jbn .jbn-note{background:var(--accent-tint);border:1px solid var(--secondary-fixed-dim);color:var(--on-secondary-container);border-radius:var(--radius-control);padding:10px 14px;font-size:14px;margin-bottom:8px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}',
    '.jbn .jbn-note--warn{background:var(--warn-bg);border-color:var(--warn);color:var(--warn)}.jbn .jbn-note--ok{background:var(--ok-bg);border-color:var(--ok);color:var(--ok)}',
    '.jbn-fold{display:flex;align-items:center;justify-content:space-between;gap:4px 12px;flex-wrap:wrap;width:100%;min-height:44px;padding:0;background:none;border:0;font:inherit;color:var(--primary);text-align:left;cursor:pointer}',
    '.jbn-fold span{color:var(--on-surface-variant);font-size:14px}',
    '.jbn-list{list-style:none;margin:8px 0 0;padding:0}.jbn-list li{border-top:1px solid var(--outline-variant);padding:12px 0}',
    '.jbn-row{display:flex;justify-content:space-between;gap:4px 12px;flex-wrap:wrap}.jbn-row b{overflow-wrap:anywhere}.jbn-row span{color:var(--on-surface-variant)}',
    '.jbn-form{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-end;margin-top:10px}.jbn-form label{display:flex;flex-direction:column;gap:4px;font-size:13.5px;font-weight:600}',
    '.jbn-form input{min-height:44px;font:inherit;font-size:16px;padding:8px 12px;border:1px solid var(--border-control);border-radius:var(--radius-control);background:var(--surface);color:var(--ink)}',
    '@media (min-width:900px){.jbn-body{grid-template-columns:minmax(220px,320px) minmax(0,1fr)}.jbn-body>.jbn-plats:first-child{grid-column:1/-1}.jbn-body>.jbn-hint{grid-row:2;grid-column:1}.jbn-body>.jbn-plats{grid-row:1/span 2;grid-column:2}.jbn-body>.jbn-plats:first-child{grid-row:1}}'
  ].join('\n');

  global.jbSocNow = { mount: mount, html: html, controller: controller, backend: backend, copyText: copyText, fileName: fileName, momentProblem: momentProblem, CSS: CSS };
}(typeof window !== 'undefined' ? window : globalThis));

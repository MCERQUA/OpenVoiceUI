/*
 * feed.js — the card feed renderer, contract v1 (feed app phase 2, step 3).
 *
 * One renderer for both feed backends, which share one card contract (feed app design section 2):
 *   - a business's own feed: GET /api/biz/v1/feed (routes/biz_feed.py), through jb.feed in /jb/v1/jb.js
 *   - Mike's operator feed:  GET /api/mesh/cards/v1/items (host blueprint), through jbFeed.meshBackend()
 *
 * A business's Home page draws its feed with two lines (the shell injects jb.js on registered pages; feed.js
 * loads it itself when it is missing):
 *
 *   <div data-jb-feed></div>
 *   <script src="/jb/v1/feed.js"></script>
 *
 * Or by hand:  jbFeed.mount(el, { backend: jbFeed.bizBackend() })
 *
 * Every card and every count comes from the server on each load. Nothing is kept in the browser: no
 * localStorage, no sessionStorage, no IndexedDB, no cookies of its own. A source the server could not read
 * (unreachable / refused) is said on the page, never drawn as "nothing happened".
 *
 * Actions: the buttons a card shows are the card's own `verbs` (the server decides). Each tap sends one
 * idempotency key; a failed tap keeps that key, so "Tap to retry" can never act twice. On the business backend
 * an action also sends If-Match: <state_version>; a stale one (409) reloads the card instead of overwriting.
 */
(function (global) {
  'use strict';
  if (global.jbFeed && global.jbFeed.contract === 'v1') return;

  var VIEWS = [['needs', 'Needs you'], ['recent', 'Recent'], ['favorites', 'Saved'], ['done', 'Done'], ['all', 'All']];
  var LIMIT = 30;

  function esc(s) {
    return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  /** Same-origin paths only: a card link or media url that is not "/something" is not drawn. */
  function safePath(u) {
    return typeof u === 'string' && /^\/(?!\/)[^\s"'<>\\]*$/.test(u) ? u : null;
  }
  function when(iso, now) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    now = now || new Date();
    var hm = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    if (d.toDateString() === now.toDateString()) return hm;
    return d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' ' + hm;
  }
  function initials(a) {
    a = String(a || '');
    var w = a.replace(/[^A-Za-z ]/g, '').split(' ').filter(Boolean);
    return ((w[0] || '?')[0] + ((w[1] || '')[0] || '')).toUpperCase();
  }
  function has(list, x) { return (list || []).indexOf(x) !== -1; }

  // ── the contract, normalised: both backends' answers become {cards, next, counts, sources} ──────────
  function normalizeList(raw) {
    raw = raw || {};
    var next = raw.next_cursor !== undefined ? raw.next_cursor : raw.next;
    return {
      cards: raw.cards || raw.items || [],
      next: next === undefined ? null : next,
      counts: raw.counts || {},
      sources: raw.sources || null,
      header: raw.header || null
    };
  }
  function normalizeAct(raw) {
    raw = raw || {};
    return {
      card: raw.card || raw.item || null,
      receipt: raw.receipt || (raw.action && raw.action.receipt) || null,
      replayed: !!(raw.replayed || raw.duplicate)
    };
  }
  /** Does this card belong in this view after an action? (the server's own view rules, design section 2) */
  function inView(card, view) {
    var mine = card.mine || {}, done = !!mine.archived_at;
    if (view === 'done') return done;
    if (view === 'favorites') return !!mine.favorite;
    if (done) return false;
    if (view === 'needs') return !!card.needs_you;
    return true;
  }

  // ── what a card looks like (pure: returns HTML strings, every value escaped) ────────────────────
  var IC = {
    check: '<path d="M20 6L9 17l-5-5"/>',
    comment: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1.1-4.6A8 8 0 1 1 21 12z"/>',
    star: '<path d="M12 3l2.8 5.7 6.2.9-4.5 4.4 1 6.2L12 17.3 6.5 20.2l1-6.2L3 9.6l6.2-.9z"/>',
    archive: '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v10a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9M10 13h4"/>',
    restore: '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/>',
    open: '<path d="M14 4h6v6"/><path d="M10 14L20 4"/><path d="M19 13v6a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h6"/>',
    upd: '<path d="M12 8v4l3 2"/><circle cx="12" cy="12" r="9"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>'
  };
  function svg(name) { return '<svg class="jbf-i" viewBox="0 0 24 24" aria-hidden="true">' + IC[name] + '</svg>'; }

  function pill(c) {
    if (c.kind === 'decision') return ['jbf-p-blue', 'Decision'];
    if (c.needs_you && (c.kind === 'approval' || has(c.verbs, 'approve'))) return ['jbf-p-amber', 'Waiting for you'];
    if (has(c.flags, 'needs-check')) return ['jbf-p-amber', 'Needs your check'];
    return ({
      delivered: ['jbf-p-blue', 'Delivered - check it'], confirmed: ['jbf-p-blue', 'Done'],
      in_progress: ['jbf-p-amber', 'In progress'], open: ['jbf-p-grey', 'Open'], closed: ['jbf-p-grey', 'Closed'],
      withdrawn: ['jbf-p-grey', 'Withdrawn'], info: ['jbf-p-grey', 'Update']
    })[c.status] || ['jbf-p-grey', String(c.status || 'Update')];
  }
  function approveLabel(c) {
    if (c.kind === 'approval' || c.kind === 'decision') return 'Approve';
    return 'Confirm done';
  }
  function chips(c) {
    var h = [];
    if (c.owner) h.push('<span class="jbf-chip">' + esc(c.owner) + '</span>');
    if (c.update_count) {
      h.push('<span class="jbf-chip">' + svg('upd') + '<span>' + c.update_count + ' update' +
        (c.update_count === 1 ? '' : 's') + '</span></span>');
    }
    (c.mine && c.mine.folders || []).forEach(function (f) { h.push('<span class="jbf-chip">' + esc(f) + '</span>'); });
    if (has(c.flags, 'archived')) h.push('<span class="jbf-chip">Put away</span>');
    if (has(c.flags, 'held-needs-brief')) h.push('<span class="jbf-chip jbf-warn">Being prepared for you</span>');
    return h.length ? '<div class="jbf-chips">' + h.join('') + '</div>' : '';
  }
  function media(c) {
    return (c.media || []).map(function (m) {
      var u = safePath(m && m.url);
      if (!u) return '';
      if (m.type === 'image') return '<div class="jbf-media"><img loading="lazy" alt="" src="' + esc(u) + '"></div>';
      if (m.type === 'audio') return '<div class="jbf-media"><audio controls preload="none" src="' + esc(u) + '"></audio></div>';
      if (m.type === 'video') return '<div class="jbf-media"><video controls playsinline preload="metadata" src="' + esc(u) + '"></video></div>';
      return '';
    }).join('');
  }
  function bar(c) {
    var v = c.verbs || [], mine = c.mine || {}, h = [];
    if (has(v, 'approve')) {
      h.push('<button type="button" class="jbf-act jbf-primary" data-jbf-verb="approve" data-jbf-id="' + esc(c.id) + '">' +
        svg('check') + '<span>' + approveLabel(c) + '</span></button>');
    }
    if (has(v, 'reject')) {
      h.push('<button type="button" class="jbf-act" data-jbf-verb="reject" data-jbf-id="' + esc(c.id) + '"><span>Reject</span></button>');
    }
    if (has(v, 'close_withdrawn')) {
      h.push('<button type="button" class="jbf-act" data-jbf-verb="close_withdrawn" data-jbf-id="' + esc(c.id) +
        '"><span>Close the withdrawn part</span></button>');
    }
    var link = safePath(c.source && c.source.url);
    if (link) h.push('<a class="jbf-act" href="' + esc(link) + '" data-jbf-link="1">' + svg('open') + '<span class="jbf-lbl">Open</span></a>');
    h.push('<span class="jbf-sp"></span>');
    if (has(v, 'comment')) {
      h.push('<button type="button" class="jbf-act" data-jbf-open="' + esc(c.id) + '" aria-label="Comment">' + svg('comment') +
        '<span class="jbf-lbl">Comment</span></button>');
    }
    if (has(v, 'favorite')) {
      h.push('<button type="button" class="jbf-act' + (mine.favorite ? ' jbf-on' : '') + '" data-jbf-verb="' +
        (mine.favorite ? 'unfavorite' : 'favorite') + '" data-jbf-id="' + esc(c.id) + '" aria-label="' +
        (mine.favorite ? 'Remove from saved' : 'Save') + '">' + svg('star') + '<span class="jbf-lbl">Save</span></button>');
    }
    if (has(v, 'archive')) {
      var done = !!mine.archived_at;
      h.push('<button type="button" class="jbf-act" data-jbf-verb="' + (done ? 'unarchive' : 'archive') + '" data-jbf-id="' +
        esc(c.id) + '" aria-label="' + (done ? 'Bring back' : 'Done') + '">' + svg(done ? 'restore' : 'archive') +
        '<span class="jbf-lbl">' + (done ? 'Bring back' : 'Done') + '</span></button>');
    }
    return '<div class="jbf-bar">' + h.join('') + '</div>';
  }
  function updates(c, now) {
    var ups = (c.updates || []).slice().reverse();
    if (!ups.length) return '<div class="jbf-muted">No updates yet.</div>';
    return '<div class="jbf-tl">' + ups.map(function (u) {
      return '<div class="jbf-ev"><div class="jbf-ev-h"><span>' + esc(u.by) + '</span><span class="jbf-muted">' +
        esc(when(u.at, now)) + '</span></div><p>' + esc(u.text) + '</p>' +
        (u.full === false ? '<div class="jbf-muted">(shortened)</div>' : '') + '</div>';
    }).join('') + '</div>';
  }
  /** The plain-words blocks a card may carry: a decision (Mike's feed) or a prepared brief. */
  function brief(c) {
    var d = c.decision, b = c.brief, rows;
    if (c.kind === 'decision' && d) {
      rows = [['Why it is yours', d.why_you], ['If you approve', d.approve], ['If you reject', d.reject], ['My recommendation', d.recommendation, 1]];
    } else if (b) {
      rows = [['What this is', b.what], ['Why it is in front of you', b.why_you], ['What your buttons do', b.your_move], ['Recommendation', b.recommendation, 1]];
    } else {
      return '';
    }
    return '<div class="jbf-brief">' + rows.filter(function (r) { return r[1]; }).map(function (r) {
      return '<div' + (r[2] ? ' class="jbf-rec"' : '') + '><b>' + r[0] + '</b>' + esc(r[1]) + '</div>';
    }).join('') + '</div>';
  }
  function compose(c) {
    if (!has(c.verbs, 'comment')) return '';
    return '<div class="jbf-compose"><textarea rows="2" data-jbf-text="' + esc(c.id) + '" placeholder="Write a comment"></textarea>' +
      '<button type="button" class="jbf-act jbf-primary" data-jbf-verb="comment" data-jbf-id="' + esc(c.id) + '">Send</button></div>';
  }
  function cardHtml(c, ui) {
    ui = ui || {};
    var p = pill(c), open = ui.open === c.id, fail = ui.fails && ui.fails[c.id];
    return '<article class="jbf-card' + (c.unread ? ' jbf-unread' : '') + (open ? ' jbf-open' : '') + '" data-jbf-card="' + esc(c.id) + '">' +
      '<div class="jbf-who"><div class="jbf-l"><div class="jbf-av" aria-hidden="true">' + esc(initials(c.author)) + '</div>' +
      '<span class="jbf-name">' + esc(c.author) + '</span><span class="jbf-muted">' + esc(when(c.at, ui.now)) + '</span></div>' +
      '<span class="jbf-pill ' + p[0] + '"><i></i>' + esc(p[1]) + '</span></div>' +
      '<h3 class="jbf-title" data-jbf-open="' + esc(c.id) + '">' + esc(c.title) + '</h3>' +
      '<div class="jbf-body" data-jbf-open="' + esc(c.id) + '">' + esc(c.body) + '</div>' +
      (c.thread && c.thread.final && (c.thread.members || []).length ?
        '<div class="jbf-landed"><b>Where it landed</b>' + esc(c.thread.final) + '</div>' : '') +
      (open ? brief(c) : '') + media(c) + chips(c) +
      (open ? '<div class="jbf-sec"><h4>Updates</h4>' + updates(c, ui.now) + '</div>' + compose(c) : '') +
      bar(c) +
      (fail ? '<div class="jbf-fail">Didn\'t go through. <button type="button" data-jbf-retry="' + esc(c.id) +
        '">Tap to retry</button></div>' : '') +
      '</article>';
  }
  var EMPTY = {
    needs: ['Nothing waits for you', 'Things to approve and values to check show up here.'],
    recent: ['Quiet for 48 hours', ''], favorites: ['Nothing saved yet', 'Tap the star on any card to keep it here.'],
    done: ['Nothing put away', ''], all: ['No cards yet', '']
  };
  var SOURCE_LABEL = { records: 'Your records', course: 'Your Brand Launch Course', canvas: 'Your pages',
    social: 'Social posts being prepared', promises: 'Follow-ups', deliverables: 'Things delivered to you' };
  /** Sources that could not be read are said up front; sources not connected yet are listed quietly. */
  function sourceNotes(sources) {
    if (!sources) return '';
    var bad = [], later = [];
    Object.keys(sources).forEach(function (k) {
      var s = sources[k] || {};
      var label = SOURCE_LABEL[k] || k;
      if (s.status === 'unreachable' || s.status === 'refused') bad.push('<li><b>' + esc(label) + ':</b> ' + esc(s.reason) + '</li>');
      else if (s.status === 'not_connected' || s.status === 'sandbox') later.push(esc(label));
      if (s.truncated) bad.push('<li><b>' + esc(label) + ':</b> ' + esc(s.reason) + '</li>');
    });
    return (bad.length ? '<div class="jbf-note jbf-warnbox" role="status"><b>Not everything could be shown</b><ul>' + bad.join('') + '</ul></div>' : '') +
      (later.length ? '<div class="jbf-note jbf-muted">Not connected yet: ' + later.join(', ') + '.</div>' : '');
  }
  /** The business-logo header: only when the server sent this business's own logo path; nothing otherwise. */
  function headerHtml(state) {
    var h = state.header;
    if (!h || typeof h.logo !== 'string' || !/^\/(uploads|pages)\//.test(h.logo) || h.logo.indexOf('..') !== -1) return '';
    var px = Math.max(24, Math.min(parseInt(h.logo_height, 10) || 44, 160));
    return '<div class="jbf-brand"><img class="jbf-logo" src="' + esc(h.logo) + '" alt="' + esc(h.name || 'Business logo') +
      '" style="height:' + px + 'px" data-jbf-logo="1"></div>';
  }
  function tabsHtml(state) {
    return VIEWS.map(function (v) {
      var n = state.counts[v[0]];
      return '<button type="button" role="tab" class="jbf-tab' + (state.view === v[0] ? ' jbf-tab-on' : '') +
        '" aria-selected="' + (state.view === v[0]) + '" data-jbf-view="' + v[0] + '">' + v[1] +
        (n !== undefined && n !== null ? ' <span class="jbf-n">' + esc(n) + '</span>' : '') + '</button>';
    }).join('');
  }
  function listHtml(state) {
    var ui = { open: state.open, fails: state.fails, now: state.now };
    var body;
    if (state.error) {
      body = '<div class="jbf-empty"><b>The feed could not be loaded</b>' + esc(state.error) + '</div>';
    } else if (!state.cards.length) {
      var e = EMPTY[state.view] || EMPTY.all;
      body = '<div class="jbf-empty"><b>' + e[0] + '</b>' + esc(e[1]) + '</div>';
    } else {
      body = state.cards.map(function (c) { return cardHtml(c, ui); }).join('') +
        (state.next !== null && state.next !== undefined ? '<button type="button" class="jbf-more" data-jbf-more="1">Show more</button>' : '');
    }
    return sourceNotes(state.sources) + body;
  }

  // ── backends ────────────────────────────────────────────────────────────────────────────────────
  function FeedError(status, code, message) {
    this.name = 'FeedError';
    this.status = status;
    this.code = code || 'http_' + status;
    this.message = message || ('Request failed (' + status + ')');
  }
  FeedError.prototype = Object.create(Error.prototype);

  /** The business backend: /api/biz/v1/feed through jb.feed (If-Match + idem). */
  function bizBackend(jbRef) {
    function sdk() {
      var j = jbRef || global.jb;
      if (!j || !j.feed) throw new FeedError(0, 'sdk_missing', 'The page SDK (/jb/v1/jb.js) is not loaded');
      return j;
    }
    function wrap(p) {
      return p.catch(function (e) {
        throw new FeedError(e && e.status || 0, e && e.code || 'network', e && e.message || 'Could not reach the server');
      });
    }
    return {
      name: 'biz',
      list: function (view, cursor, limit) {
        return wrap(sdk().feed.list({ view: view, cursor: cursor || undefined, limit: limit })).then(normalizeList);
      },
      get: function (id) { return wrap(sdk().feed.get(id)); },
      act: function (card, verb, opts) {
        opts = opts || {};
        return wrap(sdk().feed.act(card.id, verb, card.state_version || 0,
          { idem: opts.idem, folders: opts.folders, text: opts.text }))
          .then(normalizeAct);
      },
      idem: function () { return sdk().feed.idem(); }
    };
  }

  /** Mike's operator feed (host blueprint). opts.fetch: the page's own fetch with its session refresh. */
  function meshBackend(opts) {
    opts = opts || {};
    var base = opts.base || '/api/mesh/cards/v1';
    var f = opts.fetch || function (u, o) { return global.fetch(u, o); };
    function call(method, path, body) {
      var o = { method: method, credentials: 'same-origin', cache: 'no-store', headers: { 'Accept': 'application/json' } };
      if (body !== undefined) { o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
      return Promise.resolve(f(base + path, o)).then(function (r) {
        return r.text().then(function (t) {
          var j = null;
          try { j = t ? JSON.parse(t) : null; } catch (e) { j = null; }
          if (!r.ok || !j || j.ok === false) {
            var er = (j && j.error) || {};
            throw new FeedError(r.status, er.code, er.message);
          }
          return j;
        });
      }, function () { throw new FeedError(0, 'network', 'Could not reach the server'); });
    }
    return {
      name: 'mesh',
      list: function (view, cursor, limit) {
        return call('GET', '/items?view=' + encodeURIComponent(view) + '&cursor=' + (cursor || 0) + '&limit=' + (limit || LIMIT))
          .then(normalizeList);
      },
      get: function (id) { return call('GET', '/items/' + encodeURIComponent(id)).then(function (j) { return j.item; }); },
      act: function (card, verb, o) {
        o = o || {};
        return call('POST', '/items/' + encodeURIComponent(card.id) + '/actions', { verb: verb, text: o.text, idem: o.idem })
          .then(normalizeAct);
      },
      idem: function () {
        try { if (global.crypto && global.crypto.randomUUID) return global.crypto.randomUUID(); } catch (e) { /* old */ }
        return 'k' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
      }
    };
  }

  // ── the controller: state + what each tap does (no DOM, so it is tested on its own) ─────────────────
  function createController(backend, onChange) {
    var S = { view: 'needs', cards: [], next: null, counts: {}, sources: null, header: null, open: null, fails: {}, error: null,
      loading: false, toast: null, now: null };
    function changed() { if (onChange) onChange(S); }
    function say(t) { S.toast = t; changed(); }
    function load(reset) {
      var cursor = reset ? 0 : (S.next || 0);
      S.loading = true;
      return backend.list(S.view, cursor, LIMIT).then(function (r) {
        S.cards = reset ? r.cards : S.cards.concat(r.cards);
        S.next = r.next; S.counts = r.counts; S.sources = r.sources; S.header = r.header || null; S.error = null; S.loading = false;
        S.now = new Date();
        changed();
        return S;
      }, function (e) {
        S.loading = false;
        S.error = e && e.status === 401 ? 'Your session ended. Sign in again.' :
          (e && e.status === 403 ? 'This feed belongs to another business.' : 'Try again in a moment.');
        changed();
        return S;
      });
    }
    function setView(v) {
      if (!VIEWS.some(function (x) { return x[0] === v; })) return Promise.resolve(S);
      S.view = v; S.cards = []; S.next = null; S.open = null;
      return load(true);
    }
    function find(id) { for (var i = 0; i < S.cards.length; i++) if (S.cards[i].id === id) return i; return -1; }
    function put(card) {
      var i = find(card.id);
      if (i === -1) return;
      if (inView(card, S.view)) S.cards[i] = card; else S.cards.splice(i, 1);
    }
    function refreshCounts() {
      return backend.list(S.view, 0, 1).then(function (r) { S.counts = r.counts; S.sources = r.sources; changed(); }, function () {});
    }
    var LABEL = { approve: 'Approved', reject: 'Rejected', favorite: 'Saved', unfavorite: 'Removed from saved',
      archive: 'Moved to Done', unarchive: 'Brought back', comment: 'Sent' };
    function act(id, verb, extra) {
      var i = find(id);
      if (i === -1) return Promise.resolve(null);
      var card = S.cards[i];
      var prev = S.fails[id];
      var key = prev && prev.verb === verb ? prev.idem : backend.idem();      // a retry re-sends the SAME key
      var opts = Object.assign({}, extra || {}, { idem: key });
      delete S.fails[id];
      return backend.act(card, verb, opts).then(function (r) {
        if (r.card) put(r.card);
        say(LABEL[verb] || 'Saved');
        refreshCounts();
        return r;
      }, function (e) {
        if (e && e.status === 409) {
          // stale: someone acted first. Show the card as it is now; never overwrite it.
          return backend.get(id).then(function (fresh) { put(fresh); say('This changed since you opened it. Here is the latest.'); return null; },
            function () { say('This changed since you opened it.'); return null; });
        }
        if (!e || !e.status || e.status >= 500) {
          S.fails[id] = { verb: verb, idem: key, extra: extra };
          say('Didn\'t go through');
          return null;
        }
        say(e.message || 'Not done');
        return null;
      });
    }
    function retry(id) {
      var f = S.fails[id];
      return f ? act(id, f.verb, f.extra) : Promise.resolve(null);
    }
    function toggle(id) {
      S.open = S.open === id ? null : id;
      changed();
      var i = find(id);
      if (S.open && i !== -1 && S.cards[i].unread && has(S.cards[i].verbs, 'read')) act(id, 'read');
    }
    return { state: S, load: load, setView: setView, act: act, retry: retry, toggle: toggle };
  }

  // ── the page part ───────────────────────────────────────────────────────────────────────────────
  var CSS = [
    '.jbf{--jbf-bg:var(--jb-bg,var(--bg,#0b0f17));--jbf-card:var(--jb-surface,var(--surface,#141a24));',
    '--jbf-raise:var(--jb-surface-2,var(--surface-2,#1b2330));--jbf-line:var(--jb-border,var(--border,#222b3a));',
    '--jbf-text:var(--jb-text,var(--text,#e6ebf2));--jbf-muted:var(--jb-muted,var(--text-muted,#8b95a7));',
    '--jbf-blue:var(--jb-accent,var(--accent,#3b82f6));--jbf-amber:#f59e0b;--jbf-r:var(--jb-radius,20px);',
    'color:var(--jbf-text);font:15px/22px var(--jb-font,Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif);max-width:720px;margin:0 auto}',
    '@media (prefers-color-scheme:light){.jbf:not([data-jbf-dark]){--jbf-bg:var(--jb-bg,var(--bg,#f4f6fa));--jbf-card:var(--jb-surface,var(--surface,#fff));',
    '--jbf-raise:var(--jb-surface-2,var(--surface-2,#eef2f8));--jbf-line:var(--jb-border,var(--border,#dfe5ee));',
    '--jbf-text:var(--jb-text,var(--text,#0f172a));--jbf-muted:var(--jb-muted,var(--text-muted,#5b6578))}}',
    '.jbf *{box-sizing:border-box}.jbf button,.jbf a{font:inherit;color:inherit}',
    '.jbf-i{width:18px;height:18px;stroke:currentColor;fill:none;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex:none}',
    '.jbf-brand{display:flex;align-items:center;padding:12px 16px 0}.jbf-logo{display:block;width:auto;max-width:100%;object-fit:contain}',
    '.jbf-top{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:12px 16px 8px}',
    '.jbf-top h2{margin:0;font-size:24px;line-height:30px;font-weight:700;letter-spacing:-.02em}',
    '.jbf-iconbtn{width:44px;height:44px;border-radius:12px;border:1px solid var(--jbf-line);background:var(--jbf-card);display:inline-flex;align-items:center;justify-content:center;color:var(--jbf-muted);cursor:pointer}',
    '.jbf-tabs{display:flex;gap:8px;overflow-x:auto;padding:0 16px 8px;scrollbar-width:none}',
    '.jbf-tab{flex:none;min-height:44px;padding:0 14px;border-radius:999px;border:1px solid var(--jbf-line);background:var(--jbf-card);color:var(--jbf-muted);font-size:13px;font-weight:600;cursor:pointer}',
    '.jbf-tab-on{background:var(--jbf-blue);border-color:var(--jbf-blue);color:#fff}.jbf-n{opacity:.8;font-weight:500}',
    '.jbf-list{padding:8px 16px 24px;display:flex;flex-direction:column;gap:12px}',
    '.jbf-card{background:var(--jbf-card);border:1px solid var(--jbf-line);border-radius:var(--jbf-r);padding:16px;position:relative;box-shadow:0 4px 18px -6px rgba(0,0,0,.25)}',
    '.jbf-unread::before{content:"";position:absolute;left:-1px;top:22px;width:4px;height:22px;border-radius:0 4px 4px 0;background:var(--jbf-blue)}',
    '.jbf-who{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px}',
    '.jbf-l{display:flex;align-items:center;gap:10px;min-width:0}',
    '.jbf-av{width:32px;height:32px;border-radius:50%;background:var(--jbf-raise);border:1px solid var(--jbf-line);display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:700;color:var(--jbf-blue);flex:none}',
    '.jbf-name{font-size:14px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    '.jbf-muted{color:var(--jbf-muted);font-size:12px}',
    '.jbf-pill{flex:none;min-height:24px;padding:0 10px;border-radius:999px;font-size:11px;font-weight:600;display:inline-flex;align-items:center;gap:6px}',
    '.jbf-pill i{width:6px;height:6px;border-radius:50%;background:currentColor}',
    '.jbf-p-blue{background:rgba(59,130,246,.12);color:var(--jbf-blue)}.jbf-p-amber{background:rgba(245,158,11,.14);color:var(--jbf-amber)}',
    '.jbf-p-grey{background:rgba(75,85,99,.16);color:var(--jbf-muted)}',
    '.jbf-title{font-size:17px;line-height:24px;font-weight:600;margin:0 0 6px;cursor:pointer}',
    '.jbf-body{color:var(--jbf-muted);font-size:14px;line-height:21px;white-space:pre-line;cursor:pointer;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}',
    '.jbf-open .jbf-body{display:block;-webkit-line-clamp:unset}',
    '.jbf-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px}',
    '.jbf-chip{min-height:26px;padding:0 9px;border-radius:8px;border:1px solid var(--jbf-line);color:var(--jbf-muted);font-size:11px;display:inline-flex;align-items:center;gap:5px}',
    '.jbf-chip .jbf-i{width:13px;height:13px}.jbf-warn{color:var(--jbf-amber)}',
    '.jbf-landed{margin-top:12px;border-radius:12px;border:1px solid var(--jbf-line);border-left:4px solid var(--jbf-blue);padding:10px 12px;font-size:13px}',
    '.jbf-landed b{display:block;font-size:10px;letter-spacing:.08em;text-transform:uppercase;color:var(--jbf-blue)}',
    '.jbf-media{margin-top:12px;border-radius:14px;overflow:hidden;border:1px solid var(--jbf-line)}',
    '.jbf-media img,.jbf-media video{display:block;width:100%;max-height:420px;object-fit:cover;background:#000}.jbf-media audio{width:100%}',
    '.jbf-bar{display:flex;align-items:center;gap:6px;margin-top:14px;padding-top:12px;border-top:1px solid var(--jbf-line);flex-wrap:wrap}',
    '.jbf-sp{flex:1}',
    '.jbf-act{min-width:44px;min-height:44px;padding:0 12px;border-radius:12px;border:1px solid var(--jbf-line);background:var(--jbf-raise);color:var(--jbf-muted);display:inline-flex;align-items:center;justify-content:center;gap:6px;font-size:13px;font-weight:600;cursor:pointer;text-decoration:none}',
    '.jbf-on{color:var(--jbf-blue)}.jbf-on .jbf-i{fill:currentColor}',
    '.jbf-primary{background:var(--jbf-blue);border-color:var(--jbf-blue);color:#fff}',
    '.jbf-act[disabled]{opacity:.6}.jbf-lbl{display:none}@media (min-width:600px){.jbf-lbl{display:inline}}',
    '.jbf-sec{margin-top:16px;padding-top:12px;border-top:1px solid var(--jbf-line)}',
    '.jbf-sec h4{margin:0 0 10px;font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--jbf-muted)}',
    '.jbf-tl{padding-left:14px;border-left:1px solid var(--jbf-line)}.jbf-ev{margin-bottom:12px}',
    '.jbf-ev-h{display:flex;gap:8px;font-size:12px;font-weight:600}.jbf-ev p{margin:2px 0 0;font-size:14px;color:var(--jbf-muted);white-space:pre-wrap}',
    '.jbf-brief{margin-top:12px;display:grid;gap:8px}.jbf-brief div{border-radius:12px;border:1px solid var(--jbf-line);padding:10px 12px;font-size:14px}',
    '.jbf-brief b{display:block;font-size:10px;letter-spacing:.08em;text-transform:uppercase;color:var(--jbf-muted)}',
    '.jbf-rec{border-left:4px solid var(--jbf-blue)!important}.jbf-rec b{color:var(--jbf-blue)}',
    '.jbf-compose{display:flex;gap:8px;margin-top:12px;align-items:flex-end}.jbf-compose textarea{flex:1;min-height:44px;border-radius:12px;border:1px solid var(--jbf-line);background:var(--jbf-bg);color:var(--jbf-text);font:inherit;padding:10px 12px}',
    '.jbf-fail{margin-top:10px;font-size:13px;color:var(--jbf-amber)}',
    '.jbf-fail button{background:none;border:0;color:var(--jbf-blue);font-weight:600;min-height:44px;cursor:pointer}',
    '.jbf-more{margin:4px auto 0;min-height:44px;padding:0 20px;border-radius:12px;border:1px solid var(--jbf-line);background:var(--jbf-card);font-weight:600;cursor:pointer}',
    '.jbf-empty{text-align:center;color:var(--jbf-muted);padding:48px 16px}.jbf-empty b{display:block;color:var(--jbf-text);font-size:17px;margin-bottom:6px}',
    '.jbf-note{font-size:13px;padding:10px 12px;border-radius:12px}.jbf-note ul{margin:6px 0 0;padding-left:18px}',
    '.jbf-warnbox{border:1px solid var(--jbf-amber);color:var(--jbf-text)}',
    '.jbf-toast{position:fixed;left:50%;bottom:20px;transform:translateX(-50%);z-index:60;background:var(--jbf-raise);border:1px solid var(--jbf-line);border-radius:12px;padding:10px 16px;font-size:14px;display:none;max-width:92vw}',
    '.jbf-toast-on{display:block}'
  ].join('');

  function addStyle(doc) {
    if (doc.getElementById('jbf-style')) return;
    var st = doc.createElement('style');
    st.id = 'jbf-style';
    st.textContent = CSS;
    (doc.head || doc.documentElement).appendChild(st);
  }

  function mount(el, opts) {
    opts = opts || {};
    var doc = el.ownerDocument || global.document;
    addStyle(doc);
    var backend = opts.backend || bizBackend();
    el.classList.add('jbf');
    el.innerHTML = '<div class="jbf-brandslot"></div><div class="jbf-top"><h2>' + esc(opts.title || 'Your feed') + '</h2>' +
      '<button type="button" class="jbf-iconbtn" data-jbf-refresh="1" aria-label="Refresh">' + svg('refresh') + '</button></div>' +
      '<div class="jbf-tabs" role="tablist"></div><section class="jbf-list" aria-live="polite"></section>' +
      '<div class="jbf-toast" role="status"></div>';
    var tabs = el.querySelector('.jbf-tabs'), list = el.querySelector('.jbf-list'), toast = el.querySelector('.jbf-toast');
    var timer = null;
    var brandSlot = el.querySelector('.jbf-brandslot');
    function render(S) {
      brandSlot.innerHTML = headerHtml(S);
      var lg = brandSlot.querySelector('img');
      if (lg) lg.addEventListener('error', function () { brandSlot.innerHTML = ''; });
      tabs.innerHTML = tabsHtml(S);
      list.innerHTML = listHtml(S);
      if (S.toast) {
        toast.textContent = S.toast; toast.classList.add('jbf-toast-on'); S.toast = null;
        clearTimeout(timer); timer = setTimeout(function () { toast.classList.remove('jbf-toast-on'); }, 2600);
      }
      el.setAttribute('data-jbf-ready', '1');
      el.setAttribute('data-jbf-view', S.view);
    }
    var ctl = createController(backend, render);
    el.addEventListener('click', function (e) {
      var t = e.target.closest('[data-jbf-view],[data-jbf-verb],[data-jbf-open],[data-jbf-retry],[data-jbf-more],[data-jbf-refresh]');
      if (!t || !el.contains(t)) return;
      var d = t.dataset;
      if (d.jbfView) { ctl.setView(d.jbfView); return; }
      if (d.jbfVerb) {
        var card = ctl.state.cards.filter(function (c) { return c.id === d.jbfId; })[0];
        var extra;
        if (d.jbfVerb === 'comment') {
          var ta = el.querySelector('textarea[data-jbf-text="' + d.jbfId + '"]');
          var txt = ta ? ta.value.trim() : '';
          if (!txt) return;
          extra = { text: txt };
        }
        var ask = { approve: card && (card.kind === 'decision' && card.decision ? 'Approve? ' + card.decision.approve : 'Approve: ' + card.title + '?'),
          reject: card && card.decision ? 'Reject? ' + card.decision.reject : null,
          close_withdrawn: 'Close the withdrawn part of this card?' }[d.jbfVerb];
        if (ask && global.confirm && !global.confirm(ask)) return;
        t.disabled = true;
        ctl.act(d.jbfId, d.jbfVerb, extra);
        return;
      }
      if (d.jbfOpen) { ctl.toggle(d.jbfOpen); return; }
      if (d.jbfRetry) { ctl.retry(d.jbfRetry); return; }
      if (d.jbfMore) { ctl.load(false); return; }
      if (d.jbfRefresh) { ctl.load(true); }
    });
    doc.addEventListener('visibilitychange', function () { if (!doc.hidden) ctl.load(true); });
    if (opts.view) ctl.state.view = opts.view;
    ctl.load(true);
    return ctl;
  }

  function autoMount() {
    var doc = global.document;
    var nodes = doc.querySelectorAll('[data-jb-feed]');
    if (!nodes.length) return;
    function go() {
      Array.prototype.forEach.call(nodes, function (n) {
        if (n.getAttribute('data-jbf-mounted')) return;
        n.setAttribute('data-jbf-mounted', '1');
        mount(n, { title: n.getAttribute('data-title') || undefined, view: n.getAttribute('data-view') || undefined });
      });
    }
    if (global.jb && global.jb.feed) { go(); return; }
    var s = doc.createElement('script');                 // the shell normally injects jb.js; load it if it did not
    s.src = '/jb/v1/jb.js';
    s.onload = go;
    s.onerror = function () {
      Array.prototype.forEach.call(nodes, function (n) {
        n.textContent = 'The feed could not load the page SDK (/jb/v1/jb.js).';
      });
    };
    (doc.head || doc.documentElement).appendChild(s);
  }

  var api = {
    contract: 'v1', VIEWS: VIEWS, esc: esc, safePath: safePath, normalizeList: normalizeList, normalizeAct: normalizeAct,
    inView: inView, pill: pill, cardHtml: cardHtml, listHtml: listHtml, headerHtml: headerHtml, tabsHtml: tabsHtml, sourceNotes: sourceNotes,
    bizBackend: bizBackend, meshBackend: meshBackend, createController: createController, mount: mount, FeedError: FeedError
  };
  global.jbFeed = api;
  if (!global.document || !global.document.querySelectorAll) return;      // loaded for tests: no page
  if (global.document.readyState === 'loading') global.document.addEventListener('DOMContentLoaded', autoMount);
  else autoMount();
})(typeof window !== 'undefined' ? window : this);

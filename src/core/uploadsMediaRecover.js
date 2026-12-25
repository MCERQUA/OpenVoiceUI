/* uploadsMediaRecover.js — an owner's /uploads/ pictures and videos come back after their session went stale.
 *
 * Classic script on purpose: routes/canvas.py inlines this file into every private canvas page it serves to a
 * verified viewer, and the app shell imports it for its own media (src/app.js). One source for both.
 *
 * Why (SEC-062): with uploads auth enforced, a media element (<img>, <video>, <audio>, <source>) sends cookies only.
 * It is let in by the owner-media cookie (ovu_upload_assets, 12 h) or a live Clerk __session (~60 s). When the grant
 * lapses or stops verifying (it is signed with a per-instance key, so a recreated container refuses every grant
 * it handed out) and the __session token in the cookie has expired, the server answers 401. That is correct and
 * stays correct: an expired session gets no media. What was missing is the way back: nothing on the page noticed,
 * so the owner's pictures and videos stayed broken until a manual reload (measured: 18 owner rows, reason
 * session-expired, upload_cookie invalid, enforce_action 401).
 *
 * What it does, once per element per page load:
 *   1. A /uploads/ media element on this origin fails to load.
 *   2. Probe the same URL (HEAD, same-origin cookies). Only a 401 is an auth problem; a 404 or a network error is
 *      left alone, so a missing file never triggers a re-auth. A 2xx means a grant landed meanwhile: just retry.
 *   3. On 401, ask the server for a fresh owner-media grant: POST /api/uploads/grant with a fresh Clerk token
 *      (the shell's own Clerk, or the parent shell's via the existing request-auth-token bridge). The server
 *      mints only for a session that verifies right now, so this cannot widen access.
 *   4. Granted: load the element again (a video keeps its position). Refused, on a top-level page: go through
 *      the sign-in shell once (/?redirect=<this page>), which refreshes the session and comes straight back;
 *      the return trip carries a marker in the URL so it never bounces twice. Nothing is stored in the browser.
 *      A page somebody has already clicked or typed in is never left: its pictures wait for the next load.
 */
(function (root) {
  'use strict';
  var MARK = 'ovu_media_reauth';

  function install(win, opts) {
    opts = opts || {};
    if (!win || win.__ovuUploadsMediaRecover) return win && win.__ovuUploadsMediaRecover;
    var doc = win.document;
    var loc = win.location;
    var tried = typeof WeakSet === 'function' ? new WeakSet() : null;
    var triedList = [];
    var granting = null;
    var bounced = false;
    var touched = false;

    // Someone who has clicked or typed in this page may lose work when it is left: then it never goes to sign-in by itself.
    ['pointerdown', 'keydown', 'input'].forEach(function (t) {
      doc.addEventListener(t, function () { touched = true; }, true);
    });

    // A return trip from the sign-in bounce: remember it for this page load and clean the URL.
    try {
      var here = new win.URL(loc.href);
      if (here.searchParams.has(MARK)) {
        bounced = true;
        here.searchParams.delete(MARK);
        if (win.history && win.history.replaceState) {
          win.history.replaceState(win.history.state, '', here.pathname + here.search + here.hash);
        }
      }
    } catch (e) { /* old browser: no bounce marker, no harm */ }

    function seen(el) {
      if (tried) { if (tried.has(el)) return true; tried.add(el); return false; }
      if (triedList.indexOf(el) !== -1) return true;
      triedList.push(el); return false;
    }

    function mediaOf(el) {
      // The element that loads the bytes and the element to reload: a <source> reloads its parent media.
      if (!el || !el.tagName) return null;
      var tag = String(el.tagName).toUpperCase();
      if (tag === 'IMG' || tag === 'VIDEO' || tag === 'AUDIO') return { el: el, media: el };
      if (tag === 'SOURCE' && el.parentNode && /^(VIDEO|AUDIO)$/i.test(el.parentNode.tagName || '')) {
        return { el: el, media: el.parentNode };
      }
      return null;
    }

    function uploadsUrl(el) {
      var raw = (el.getAttribute && el.getAttribute('src')) || el.currentSrc || el.src || '';
      if (!raw) return null;
      try {
        var u = new win.URL(raw, loc.href);
        if (u.origin !== loc.origin || u.pathname.indexOf('/uploads/') !== 0) return null;
        return u.href;
      } catch (e) { return null; }
    }

    function parentToken() {
      // A canvas page in the shell's iframe: ask the shell for a fresh Clerk token (existing bridge).
      // Only the app at this address is asked and believed, not another site's window around the page.
      return new Promise(function (resolve) {
        if (!win.parent || win.parent === win) { resolve(null); return; }
        var done = false;
        function onMsg(e) {
          if (done || e.source !== win.parent || e.origin !== loc.origin || !e.data || e.data.type !== 'auth-token' || !e.data.token) return;
          done = true; win.removeEventListener('message', onMsg); resolve(e.data.token);
        }
        win.addEventListener('message', onMsg);
        try { win.parent.postMessage({ type: 'canvas-action', action: 'request-auth-token' }, loc.origin); } catch (e) { /* ignore */ }
        win.setTimeout(function () {
          if (done) return;
          done = true; win.removeEventListener('message', onMsg); resolve(win._canvasAuthToken || null);
        }, opts.tokenWaitMs || 4000);
      });
    }

    function freshToken() {
      if (typeof opts.getToken === 'function') {
        return Promise.resolve().then(opts.getToken).catch(function () { return null; });
      }
      return parentToken();
    }

    function grant() {
      // One grant request at a time for the whole page: a gallery that fails 14 pictures at once asks once.
      if (granting) return granting;
      granting = freshToken().then(function (t) {
        return win.fetch('/api/uploads/grant', {
          method: 'POST', credentials: 'same-origin',
          headers: t ? { Authorization: 'Bearer ' + t } : {}
        });
      }).then(function (r) { return !!(r && r.ok); }, function () { return false; });
      granting.then(function () { win.setTimeout(function () { granting = null; }, 0); });
      return granting;
    }

    function reload(m) {
      if (m.media === m.el && String(m.el.tagName).toUpperCase() === 'IMG') {
        var s = m.el.getAttribute('src');
        m.el.removeAttribute('src');
        m.el.setAttribute('src', s);
        return;
      }
      var media = m.media;
      var at = 0;
      try { at = media.currentTime || 0; } catch (e) { at = 0; }
      if (m.el === media) {
        var src = media.getAttribute('src');
        media.removeAttribute('src');
        media.setAttribute('src', src);
      }
      if (typeof media.load === 'function') media.load();
      if (at > 0 && media.addEventListener) {
        media.addEventListener('loadedmetadata', function () {
          try { media.currentTime = at; } catch (e) { /* ignore */ }
        }, { once: true });
      }
    }

    function signInOnce() {
      if (bounced || touched || (win.parent && win.parent !== win) || opts.noBounce) return false;
      bounced = true;
      var back;
      try {
        var u = new win.URL(loc.href);
        u.searchParams.set(MARK, '1');
        back = u.pathname + u.search + u.hash;
      } catch (e) { return false; }
      loc.replace('/?redirect=' + encodeURIComponent(back));
      return true;
    }

    function recover(m, url) {
      return win.fetch(url, { method: 'HEAD', credentials: 'same-origin', cache: 'no-store' })
        .then(function (r) { return r.status; }, function () { return 0; })
        .then(function (status) {
          if (status >= 200 && status < 300) { reload(m); return 'reloaded'; }
          if (status !== 401) return 'left-alone';        // missing file, server error, offline: not ours
          return grant().then(function (ok) {
            if (ok) { reload(m); return 'granted'; }
            return signInOnce() ? 'sign-in' : 'refused';
          });
        });
    }

    function onError(e) {
      var m = mediaOf(e && e.target);
      if (!m) return;
      var url = uploadsUrl(m.el);
      if (!url || seen(m.el)) return;
      var p = recover(m, url);
      if (opts.onOutcome) p.then(function (o) { opts.onOutcome(o, url); });
    }

    // Media errors do not bubble: listen in the capture phase.
    doc.addEventListener('error', onError, true);
    var api = { recover: recover, grant: grant, MARK: MARK };
    win.__ovuUploadsMediaRecover = api;
    return api;
  }

  root.ovuInstallUploadsMediaRecover = install;
})(typeof globalThis !== 'undefined' ? globalThis : this);

/* Visitor review page (issue #769). No HTML sinks anywhere: every server value goes in through textContent or
   a checked attribute. No browser storage of any kind and no cookies: the server is the only record. */
(function () {
  'use strict';
  var API_POST = '/api/review/v1/post';
  var API_ACTION = '/api/review/v1/action';
  var MAX = 2000;
  var state = { token: '', postId: '', busy: false };

  function $(id) { return document.getElementById(id); }
  function setText(el, s) { el.textContent = s == null ? '' : String(s); }
  function status(s) { var el = $('status'); el.hidden = false; el.textContent = ''; var p = document.createElement('p'); setText(p, s); el.appendChild(p); }

  function tokenFromFragment() {
    var m = /^#t=([A-Za-z0-9_-]{32,128})$/.exec(String(window.location.hash || ''));
    return m ? m[1] : '';
  }

  function sameOriginMediaUrl(u) {
    // Only this server's signed review-media URL is ever used as a media source.
    return typeof u === 'string' && /^\/api\/review\/v1\/media\?id=rl_[0-9a-f]{16}&exp=[0-9]{1,12}&sig=[0-9a-f]{64}(?:&n=[0-9]{1,2})?$/.test(u) ? u : '';
  }

  function stageLabel(s) {
    return { pending: 'Waiting for your answer', approved: 'You approved this post',
             changes_requested: 'You asked for changes', commented: 'You left a comment' }[s] || '';
  }

  function render(d) {
    state.postId = String(d.post_id || '');
    setText($('title'), d.title || 'Your post');
    if (d.expires_at) {
      var t = new Date(d.expires_at);
      setText($('expires'), (typeof d.version === 'number' ? 'Version ' + d.version + '. ' : '') + (isNaN(t) ? '' : 'This link works until ' + t.toLocaleString()));
    }
    var media = $('media');
    media.textContent = '';
    var list = (d.media_items && d.media_items.length) ? d.media_items : (d.media ? [d.media] : []);
    list.forEach(function (m) {
      var src = m ? sameOriginMediaUrl(m.url) : '';
      if (src) {
        var el;
        if (m.type === 'video') { el = document.createElement('video'); el.controls = true; el.playsInline = true; el.preload = 'metadata'; }
        else { el = document.createElement('img'); el.alt = 'Post image'; }
        el.src = src;
        el.className = 'media';
        media.appendChild(el);
      } else if (m && m.unavailable) {
        var p = document.createElement('p'); p.className = 'muted'; setText(p, 'A picture for this post could not be shown.'); media.appendChild(p);
      }
    });
    var caps = $('captions');
    caps.textContent = '';
    var any = false;
    var c = d.captions || {};
    Object.keys(c).forEach(function (k) {
      any = true;
      var h = document.createElement('h2'); setText(h, k);
      var body = document.createElement('p'); body.className = 'caption'; setText(body, c[k]);
      caps.appendChild(h); caps.appendChild(body);
    });
    if (!any && d.caption) {
      var one = document.createElement('p'); one.className = 'caption'; setText(one, d.caption); caps.appendChild(one);
    }
    setText($('stage'), stageLabel(d.stage));
    $('status').hidden = true;
    $('post').hidden = false;
  }

  function errorText(r, j) {
    if (j && typeof j.error === 'string') return j.error;
    if (r && r.status === 429) return 'Too many tries. Please wait a while and try again.';
    return 'Something went wrong. Please try again.';
  }

  function load() {
    if (!state.token) { status('This review link is incomplete. Please ask for a new link.'); return; }
    fetch(API_POST, { method: 'GET', headers: { 'X-Review-Token': state.token }, credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer' })
      .then(function (r) { return r.json().catch(function () { return null; }).then(function (j) { return { r: r, j: j }; }); })
      .then(function (x) { if (x.r.ok && x.j) render(x.j); else status(errorText(x.r, x.j)); })
      .catch(function () { status('Could not load the post. Please check your connection and try again.'); });
  }

  function send(action) {
    if (state.busy) return;
    var comment = $('comment').value || '';
    if (comment.length > MAX) { setText($('msg'), 'Please keep the comment under ' + MAX + ' characters.'); return; }
    if (action === 'comment' && !comment.trim()) { setText($('msg'), 'Please write a comment first.'); return; }
    state.busy = true;
    setText($('msg'), 'Sending...');
    fetch(API_ACTION, {
      method: 'POST', credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer',
      headers: { 'Content-Type': 'application/json', 'X-Review-Token': state.token },
      body: JSON.stringify({ post_id: state.postId, action: action, comment: comment })
    })
      .then(function (r) { return r.json().catch(function () { return null; }).then(function (j) { return { r: r, j: j }; }); })
      .then(function (x) {
        if (x.r.ok && x.j && x.j.ok) {
          setText($('stage'), stageLabel(x.j.stage));
          setText($('msg'), action === 'approve' ? 'Thanks, approved.' : action === 'changes_requested' ? 'Thanks, your changes were sent.' : 'Thanks, your comment was sent.');
          $('comment').value = '';
          setText($('count'), '0 / ' + MAX);
        } else {
          setText($('msg'), errorText(x.r, x.j));
        }
      })
      .catch(function () { setText($('msg'), 'Could not send. Please check your connection and try again.'); })
      .then(function () { state.busy = false; });
  }

  document.addEventListener('DOMContentLoaded', function () {
    state.token = tokenFromFragment();
    // Take the token out of the address bar and this history entry at once (shared or shoulder-surfed devices).
    if (window.location.hash && window.history && typeof window.history.replaceState === 'function') {
      try { window.history.replaceState(null, '', window.location.pathname); } catch (e) { /* keep going */ }
    }
    $('comment').addEventListener('input', function () { setText($('count'), $('comment').value.length + ' / ' + MAX); });
    $('approve').addEventListener('click', function () { send('approve'); });
    $('changes').addEventListener('click', function () { send('changes_requested'); });
    $('commentBtn').addEventListener('click', function () { send('comment'); });
    load();
  });
})();

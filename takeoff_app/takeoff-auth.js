/* takeoff-auth.js — keeps the standalone Takeoff System (/takeoff/) signed in on the business's host.
 * Mirrors hub/_ovu/hub-auth.js while preserving /takeoff/?job=... on sign-in redirect.
 */
(function () {
  'use strict';
  var cfg = globalThis.JAMBOT_TAKEOFF || {};
  if (!cfg.auth || !cfg.clerkPublishableKey) return;

  function backToSignIn() {
    var back = location.pathname + location.search + location.hash;
    location.replace('/?redirect=' + encodeURIComponent(back.indexOf('/takeoff/') === 0 ? back : '/takeoff/'));
  }
  function writeCookie(token) {
    document.cookie = '__session=' + token + '; path=/; Max-Age=2592000; SameSite=Lax; Secure';
  }
  async function token() {
    try { return (globalThis.Clerk && Clerk.session) ? await Clerk.session.getToken() : null; } catch (e) { return null; }
  }
  async function sync() {
    var t = await token();
    if (t) writeCookie(t);
    return t;
  }
  globalThis.authFetch = async function (url, opts) {
    opts = Object.assign({}, opts || {});
    opts.credentials = 'same-origin';
    var t = await token();
    if (t) opts.headers = Object.assign({}, opts.headers || {}, { Authorization: 'Bearer ' + t });
    return fetch(url, opts);
  };

  var s = document.createElement('script');
  s.async = true;
  s.crossOrigin = 'anonymous';
  s.dataset.clerkPublishableKey = cfg.clerkPublishableKey;
  s.src = 'https://cdn.jsdelivr.net/npm/@clerk/clerk-js@5/dist/clerk.browser.js';
  s.onload = async function () {
    try { await Clerk.load(); } catch (e) { return; }
    if (!Clerk.session) { backToSignIn(); return; }
    await sync();
    setInterval(sync, 50000);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) sync(); });
  };
  document.head.appendChild(s);
})();

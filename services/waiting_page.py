"""What a browser gets for a canvas page it asks for without a valid sign-in.

The sign-in cookie lives about a minute and the app renews it, so the one who meets this is mostly the owner: a
moment too early after a start, or just after a phone woke up. A tab of its own goes to /?redirect=<page> and comes
back. Inside a frame the app must not be loaded into itself, so the frame gets a small page: it asks the app (the
message canvas pages send) for a fresh sign-in, also from a frame inside a page, and looks after 1, 2 and 4 seconds
whether the page opens now. It loads the same address again, so the query and the #... part stay.

After 7 seconds there is a button, "Try again", and the page keeps looking quietly for about two more minutes.
"Please sign in again" is said only when the app answers that nobody is signed in. When the page was loaded again
four times and still did not open, only the button goes on. Where the page around the frame is another page of ours
in its own tab, a button that leads to the sign-in comes back to that page.

The page holds nothing of the page that was asked for, and it is the same whether such a page exists or not.
"""
from urllib.parse import quote

from flask import Response, redirect, request

_FRAMES = ('iframe', 'frame')
_LONGEST_ADDRESS = 2048

FRAME_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Signing in</title>
<style>
body{margin:0;min-height:100vh;display:flex;flex-direction:column;align-items:center;justify-content:center;
background:#14161a;color:#e6e6e6;font:16px system-ui,sans-serif;text-align:center}
a{display:none;margin-top:1em;padding:.7em 1.4em;border-radius:8px;background:#e6e6e6;color:#14161a;
text-decoration:none}
</style></head>
<body>
<p id="say">Signing you in&hellip;</p>
<a id="again" href="/" target="_top">Sign in again</a>
<script>
(function () {
  // /?redirect= for an address of ours. A very long question part is left out: a web server turns such down.
  function signIn(at) {
    var whole = '/?redirect=' + encodeURIComponent(at.pathname + at.search + at.hash);
    return whole.length > 2048 ? '/?redirect=' + encodeURIComponent(at.pathname + at.hash) : whole;
  }
  var back = signIn(location);
  if (window.top === window) {
    location.replace(back);
    return;
  }
  var again = document.getElementById('again');
  // For a page somebody wanted, the link leads back to it; for the app's own screens to the start page.
  if (!again.hasAttribute('data-start')) again.href = back;
  var waits = [1000, 2000, 4000, 8000, 16000, 32000, 64000];
  var tried = 0;
  var leaving = false;
  var heard = false;      // the app has sent a sign-in
  var signedOut = false;  // the app says that nobody is signed in
  var given = false;      // four loads did not open the page: only the button goes on
  var ask = { type: 'canvas-action', action: 'request-auth-token' };
  function show(sentence, button) {
    document.getElementById('say').textContent = sentence;
    again.textContent = button;
    again.style.display = 'inline-block';
  }
  // Loads this address again, at most four times in a row: the count stays in the history entry.
  function load() {
    if (leaving || given) return;
    var seen = history.state || {};
    var loads = Date.now() - (seen.passAt || 0) < 120000 ? seen.passLoads : 0;
    if (loads >= 4) { given = true; show('This page did not open.', 'Try again'); return; }
    leaving = true;
    history.replaceState({ passLoads: loads + 1, passAt: Date.now() }, '');
    location.reload();
  }
  // Also straight to the app: the page around this one may be another page, not the app.
  function send() {
    window.parent.postMessage(ask, location.origin);
    if (window.parent !== window.top) window.top.postMessage(ask, location.origin);
  }
  // Ask the app for a fresh sign-in, and see whether it has renewed the cookie meanwhile.
  function look() {
    if (given) return;
    send();
    fetch(location.href, { method: 'HEAD', cache: 'no-store', credentials: 'same-origin' })
      .then(function (answer) { if (answer.ok) load(); }, function () {});
  }
  function later() {
    if (tried >= waits.length) return;
    setTimeout(function () {
      tried += 1;
      if (tried === 3 && !signedOut && !given) show('Still signing you in\u2026', 'Try again');
      look();
      later();
    }, waits[tried]);
  }
  // With nobody signed in, or no word from the app, the link goes its way: through the sign-in.
  // Around this page may be another page of ours in its own tab, not the app (which is at "/"). The link then leads
  // back to that page. A page that is not ours is not left: the sign-in opens in a new tab.
  function keepOuterPage() {
    try {
      if (window.top.location.pathname !== '/') again.href = signIn(window.top.location);
    } catch (e) { again.target = '_blank'; }
  }
  again.addEventListener('click', function (e) {
    if (signedOut || !heard) { keepOuterPage(); return; }
    e.preventDefault();
    history.replaceState(null, '');
    location.reload();
  });
  window.addEventListener('message', function (e) {
    if (e.origin !== location.origin || (e.source !== window.parent && e.source !== window.top)) return;
    if (!e.data) return;
    if (e.data.type === 'auth-signed-out') {
      signedOut = true;
      show('Please sign in again.', 'Sign in again');
      return;
    }
    if (e.data.type !== 'auth-token' || !e.data.token) return;
    heard = true;
    signedOut = false;
    document.cookie = '__session=' + e.data.token + '; path=/; Max-Age=2592000; SameSite=Lax; Secure';
    load();
  });
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') look();
  });
  send();
  later();
})();
</script>
</body></html>
"""

# The desktop, the file explorer and the terminal: the button opens the start page.
OWN_SCREEN_PAGE = FRAME_PAGE.replace('<a id="again" ', '<a id="again" data-start ')


def _sign_in_address():
    """/?redirect= with the address that was asked for, its query included.

    At most 2048 characters, so that the headers of the answer fit a web server in front with a 4 KB buffer (else
    502). A query that would make it longer is left out; a path that is too long by itself leads to the start page."""
    asked = quote(request.path)
    if request.query_string:
        whole = '/?redirect=' + quote(asked + '?' + request.query_string.decode('latin-1'), safe='/')
        if len(whole) <= _LONGEST_ADDRESS:
            return whole
    whole = '/?redirect=' + quote(asked, safe='/')
    return whole if len(whole) <= _LONGEST_ADDRESS else '/'


def _waiting(page):
    return Response(page, status=401, mimetype='text/html',
                    headers={'Cache-Control': 'no-store', 'CDN-Cache-Control': 'no-store'})


def signed_out_page(own_screen):
    """The answer for a canvas page asked for without a valid sign-in, or None for the plain 401.

    own_screen: the desktop, the file explorer or the terminal. The caller has already found no valid sign-in.
    """
    dest = request.headers.get('Sec-Fetch-Dest', '')
    # The app's service worker (static/sw.js) hands a page load on as "empty", frame and tab alike; only a page load
    # says "navigate", a script's own request never does. So it counts as not said, and the small page finds out.
    if dest == 'empty' and request.headers.get('Sec-Fetch-Mode') == 'navigate':
        dest = ''
    if own_screen:
        return redirect(_sign_in_address()) if dest == 'document' else _waiting(OWN_SCREEN_PAGE)
    if not request.headers.get('Accept', '').startswith('text/html'):
        return None
    program = 'X-Agent-Key' in request.headers or 'Authorization' in request.headers
    # A frame, or a browser that does not say what it loads: the small page finds out itself
    if request.method == 'GET' and not program and (dest in _FRAMES or not dest):
        return _waiting(FRAME_PAGE)
    return redirect(_sign_in_address())

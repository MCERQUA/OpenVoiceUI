"""What a browser gets for a canvas page it asks for without a valid sign-in.

The sign-in cookie lives about a minute and the app renews it, so the one who meets this is mostly the owner: a
moment too early after a start, or just after a phone woke up. A tab of its own goes to /?redirect=<page> and comes
back. Inside a frame the app must not be loaded into itself, so the frame gets a small page: it asks the app around
it for a fresh sign-in (the message canvas pages send), looks after 1, 2 and 4 seconds whether the page opens now,
then says "Please sign in again" with a button. It keeps looking quietly for about two more minutes, and takes a
fresh sign-in whenever the app sends one. It loads the same address again, so the query and the #... part stay.

The page holds nothing of the page that was asked for, and it is the same whether such a page exists or not.
"""
from urllib.parse import quote

from flask import Response, redirect, request

_FRAMES = ('iframe', 'frame')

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
  var back = '/?redirect=' + encodeURIComponent(location.pathname + location.search + location.hash);
  if (window.top === window) {
    location.replace(back);
    return;
  }
  var again = document.getElementById('again');
  // For a page somebody wanted, the button leads back to it; for the app's own screens to the start page.
  if (!again.hasAttribute('data-start')) again.href = back;
  var waits = [1000, 2000, 4000, 8000, 16000, 32000, 64000];
  var tried = 0;
  var leaving = false;
  var ask = { type: 'canvas-action', action: 'request-auth-token' };
  function show() {
    document.getElementById('say').textContent = 'Please sign in again.';
    again.style.display = 'inline-block';
  }
  // Loads this address again, at most four times in two minutes: the count stays in the history entry.
  function load() {
    if (leaving) return;
    var seen = history.state || {};
    var loads = Date.now() - (seen.passAt || 0) < 120000 ? seen.passLoads : 0;
    if (loads >= 4) { show(); return; }
    leaving = true;
    history.replaceState({ passLoads: loads + 1, passAt: Date.now() }, '');
    location.reload();
  }
  // Ask the app for a fresh sign-in, and see whether it has renewed the cookie meanwhile.
  function look() {
    window.parent.postMessage(ask, location.origin);
    if (window.parent !== window.top) window.top.postMessage(ask, location.origin);
    fetch(location.href, { method: 'HEAD', cache: 'no-store', credentials: 'same-origin' })
      .then(function (answer) { if (answer.ok) load(); }, function () {});
  }
  function later() {
    if (tried >= waits.length) return;
    setTimeout(function () {
      tried += 1;
      if (tried === 3) show();
      look();
      later();
    }, waits[tried]);
  }
  window.addEventListener('message', function (e) {
    if (e.origin !== location.origin || (e.source !== window.parent && e.source !== window.top)) return;
    if (!e.data || e.data.type !== 'auth-token' || !e.data.token) return;
    document.cookie = '__session=' + e.data.token + '; path=/; Max-Age=2592000; SameSite=Lax; Secure';
    load();
  });
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') look();
  });
  window.parent.postMessage(ask, location.origin);
  if (window.parent !== window.top) window.top.postMessage(ask, location.origin);
  later();
})();
</script>
</body></html>
"""

# The desktop, the file explorer and the terminal: the button opens the start page.
OWN_SCREEN_PAGE = FRAME_PAGE.replace('<a id="again" ', '<a id="again" data-start ')


def _sign_in_address():
    """/?redirect= with the address that was asked for, its query included."""
    asked = quote(request.path)
    if request.query_string:
        asked += '?' + request.query_string.decode('latin-1')
    return '/?redirect=' + quote(asked, safe='/')


def _waiting(page):
    return Response(page, status=401, mimetype='text/html',
                    headers={'Cache-Control': 'no-store', 'CDN-Cache-Control': 'no-store'})


def signed_out_page(own_screen):
    """The answer for a canvas page asked for without a valid sign-in, or None for the plain 401.

    own_screen: the desktop, the file explorer or the terminal. The caller has already found no valid sign-in.
    """
    dest = request.headers.get('Sec-Fetch-Dest', '')
    if own_screen:
        return redirect(_sign_in_address()) if dest == 'document' else _waiting(OWN_SCREEN_PAGE)
    if not request.headers.get('Accept', '').startswith('text/html'):
        return None
    program = 'X-Agent-Key' in request.headers or 'Authorization' in request.headers
    # A frame, or a browser that does not say what it loads: the small page finds out itself
    if request.method == 'GET' and not program and (dest in _FRAMES or not dest):
        return _waiting(FRAME_PAGE)
    return redirect(_sign_in_address())

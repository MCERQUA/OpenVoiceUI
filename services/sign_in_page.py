"""What a browser gets for a protected address that is not below /api/, without a valid sign-in.

The sign-in cookie lives about a minute and the app renews it, so this is mostly the owner whose cookie has just
run out. A page load goes to /?redirect=<path>: the app signs in and comes back, as for canvas pages and the
Hub. Inside a frame that would load the whole app in its own frame, so a frame gets a small page that asks the
app around it for a fresh sign-in (the message canvas pages send) and loads again. Everything else (scripts,
pictures, style sheets, writes) gets 401, never a page.
"""
from urllib.parse import quote

from flask import Response, jsonify, redirect, request

_FRAMES = ('iframe', 'frame', 'embed', 'object')   # Sec-Fetch-Dest of a page load inside another page

# Waits 3, 10, 30 and 60 seconds before loading again (the app renews the cookie every 50), then offers a link.
# The count lives in the history entry, so it survives the reload and starts over after five minutes.
FRAME_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Signing in</title></head>
<body style="font:16px system-ui,sans-serif;padding:1.5em">
<p id="say">Signing you back in&hellip;</p>
<script>
(function () {
  var back = '/?redirect=' + encodeURIComponent(location.pathname + location.search + location.hash);
  if (window.top === window) { location.replace(back); return; }
  var seen = history.state || {};
  var tries = Date.now() - (seen.signInAt || 0) < 300000 ? (seen.signInTries || 0) : 0;
  var waits = [3000, 10000, 30000, 60000];
  if (tries >= waits.length) {
    var say = document.getElementById('say');
    say.textContent = 'Your sign-in ran out. ';
    var link = document.createElement('a');
    link.href = back;
    link.target = '_top';
    link.textContent = 'Sign in again';
    say.appendChild(link);
    return;
  }
  var done = false;
  function again() {
    if (done) return;
    done = true;
    history.replaceState({ signInTries: tries + 1, signInAt: Date.now() }, '');
    location.reload();
  }
  window.addEventListener('message', function (e) {
    if (e.origin !== location.origin || (e.source !== window.parent && e.source !== window.top)) return;
    if (!e.data || e.data.type !== 'auth-token' || !e.data.token) return;
    document.cookie = '__session=' + e.data.token + '; path=/; Max-Age=2592000; SameSite=Lax; Secure';
    again();
  });
  var ask = { type: 'canvas-action', action: 'request-auth-token' };
  window.parent.postMessage(ask, location.origin);
  if (window.parent !== window.top) window.top.postMessage(ask, location.origin);
  setTimeout(again, waits[tries]);
})();
</script>
</body></html>
"""


def _asked_for():
    path = quote(request.path, safe="/-._~!$&'()*+,;=:@")
    query = request.query_string.decode('latin-1')
    return f'{path}?{query}' if query else path


def signed_out_answer():
    """The answer for this request. The caller has already found no valid sign-in."""
    dest = request.headers.get('Sec-Fetch-Dest', '')
    # an older browser sends no Sec-Fetch-Dest: the small page finds out itself whether it is framed
    page_load = request.method in ('GET', 'HEAD') and (
        dest == 'document' or dest in _FRAMES
        or (not dest and 'text/html' in request.headers.get('Accept', '')))
    if not page_load:
        return jsonify({'error': 'Unauthorized', 'code': 'auth_required'}), 401
    if dest == 'document':
        return redirect('/?redirect=' + quote(_asked_for(), safe='/'))
    return Response(FRAME_PAGE, status=401, mimetype='text/html', headers={'Cache-Control': 'no-store'})

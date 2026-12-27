"""The app's canvas for browser tests of the ready-made pages, built from the app's own sources.

The shell is the one of src/ui/AppShell.js, so the app's fixed buttons stand where they stand in the app, styled by
the stylesheets of index.html, around the iframe with the app's sandbox. A page gets the padding of
services/canvas_styles.py injected as the server does it. hide() and 'pause-music' are cut out of src/app.js.
APP_ROOT=<checkout> serves another checkout (to see the tests fail).
"""
import os
import re
from pathlib import Path

from flask import Response, send_from_directory

from services.canvas_styles import base_css_for

ROOT = Path(os.environ.get('APP_ROOT') or Path(__file__).resolve().parent.parent)
SIZES = {
    'upright': dict(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True),
    'lying': dict(viewport={'width': 844, 'height': 390}, is_mobile=True, has_touch=True),
    'small': dict(viewport={'width': 360, 'height': 640}, is_mobile=True, has_touch=True),
    'desktop': dict(viewport={'width': 1280, 'height': 800}),
}
# the app's own buttons that lie over the canvas
CHROME = ('#canvas-menu-button', '#console-button', '#transcript-button', '.settings-tab', '#issue-report-btn',
          '.user-avatar-btn', '.controls-left .edge-tab', '.controls-right .edge-tab')


def cut(text, start, end):
    """The piece of `text` from `start` up to and with `end`; '' when the app has no such code."""
    i = text.find(start)
    return text[i:text.index(end, i) + len(end)] if i >= 0 else ''


def host_page():
    """The app's shell around an empty canvas, with the app's own hide() and pause-music code."""
    app_js = (ROOT / 'src' / 'app.js').read_text()
    canvas = app_js[app_js.index('window.CanvasControl = {'):]
    hide = cut(canvas, '            hide() {', '\n            },')
    pause_music = cut(canvas, "case 'pause-music': {", '\n                        }')
    styles = re.findall(r'<link rel="stylesheet" href="([^"]+)"', (ROOT / 'index.html').read_text())
    links = ''.join(f'<link rel="stylesheet" href="/{href}">' for href in styles)
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">{links}</head><body>
<script type="module">
import {{ inject }} from '/src/ui/AppShell.js';
inject();
// the signed-in corner button is made at run time, with this class
document.getElementById('auth-section').insertAdjacentHTML('beforeend', '<button class="user-avatar-btn">&#9881;</button>');
// the transcript panel opens over the pages on purpose and is closed by the person
document.getElementById('transcript-panel')?.style.setProperty('display', 'none');
window.musicCalls = [];
window.musicPlayer = {{ currentPlaylist: 'generated', pause() {{ musicCalls.push('pause'); }}, stop() {{ musicCalls.push('stop'); }} }};
window.addEventListener('message', event => {{
  if (!event.data || event.data.type !== 'canvas-action' || event.origin !== location.origin) return;
  switch (event.data.action) {{ {pause_music} }}
}});
window.CanvasControl = {{
  container: document.getElementById('canvas-container'), iframe: document.getElementById('canvas-iframe'), isVisible: false,
{hide}
  show() {{ this.container.style.display = 'block'; this.isVisible = true; document.body.classList.add('canvas-active'); }},
  openPage(page) {{ this.iframe.src = '/pages/' + page; this.show(); }},
}};
</script></body></html>"""


def add_app_routes(app):
    """The routes of the frame itself; the caller adds the /api stand-ins its pages need."""
    @app.route('/')
    def host():
        return Response(host_page(), mimetype='text/html')

    @app.route('/src/<path:name>')
    def src(name):
        return send_from_directory(ROOT / 'src', name)

    @app.route('/static/<path:name>')
    def static_file(name):
        return send_from_directory(ROOT / 'static', name)

    @app.route('/pages/_shared/<name>')
    def shared(name):
        return send_from_directory(ROOT / 'canvas-shared', name)

    @app.route('/pages/<name>.html')
    def page(name):
        html = (ROOT / 'default-pages' / f'{name}.html').read_bytes()
        css = base_css_for(None)
        html = html.replace(b'</head>', css + b'</head>', 1) if b'</head>' in html else css + html
        return Response(html, mimetype='text/html')


class App:
    """One browser window with the app's shell, at one of the SIZES."""

    def __init__(self, browser, url, size):
        self.size = size
        self.context = browser.new_context(service_workers='block', **SIZES[size])
        self.page = self.context.new_page()
        self.errors = []
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.page.route(re.compile(r'^https?://(?!127\.0\.0\.1[:/])'), lambda r: r.abort())
        self.page.goto(url + '/')
        self.page.wait_for_function('window.CanvasControl')
        self.page.evaluate('document.fonts.ready')
        self.frame = None

    def open(self, name, ready=None):
        self.page.evaluate(f"CanvasControl.openPage('{name}.html')")
        # without `ready`, any page will do: some only send on to another one
        want = f"p.endsWith('/{name}.html')" if ready else "p.startsWith('/pages/')"
        self.page.wait_for_function(f"(p => {want})(document.getElementById('canvas-iframe').contentWindow.location.pathname || '')")
        self.frame = self.page.query_selector('#canvas-iframe').content_frame()
        self.frame.wait_for_load_state('load')
        if ready:
            self.frame.wait_for_function(ready, timeout=20000)
        return self.frame

    def press(self, selector):
        target = self.frame.locator(selector).first
        target.tap(timeout=5000) if self.size != 'desktop' else target.click(timeout=5000)

    def shot(self, name):
        if os.environ.get('SHOTS'):
            self.page.screenshot(path=str(Path(os.environ['SHOTS']) / f'{name}-{self.size}.png'))

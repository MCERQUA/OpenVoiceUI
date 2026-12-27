"""Every ready-made page of default-pages/, opened in the app's canvas (tests/canvas_frame.py) at four sizes.

A control must be somewhere a finger gets to: on screen, or in a box (or a page) that can be scrolled to it, and
not under one of the app's own buttons. The pages are found by themselves, so a new page is checked without
being listed. KNOWN below holds what older pages still get wrong: an entry that stops being true fails too, so
the table only gets shorter. Only what a page shows when it opens is looked at, with no data behind it.
Skipped without playwright or a browser. APP_ROOT=<checkout> serves another checkout; FAULTS=<file> writes what
was found, one JSON line per page and size.
"""
import json
import os
import threading
import time

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Flask, jsonify, request  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from tests.canvas_frame import ROOT, SIZES, App, add_app_routes  # noqa: E402

PAGES = sorted(p.stem for p in (ROOT / 'default-pages').glob('*.html'))
# these have none, and are not to be given any
NEVER_KNOWN = ('beat-game', 'dance-stage', 'dj-booth', 'sing-along')

# (page, size): {control: why a finger does not get to it}
KNOWN = {
    ('desktop', 'lying'): {'start-btn': 'under the app: console-button'},
    ('desktop', 'desktop'): {'start-btn': 'under the app: console-button'},
    ('file-explorer', 'upright'): {'start-btn': 'under the app: console-button'},
    ('file-explorer', 'lying'): {'AI Music': 'under the app: controls-left', 'All Agent Files': 'under the app: controls-left', 'Business': 'under the app: controls-left', 'Canvas Pages': 'under the app: controls-left', 'Date Modified': 'under the app: canvas-button', 'Memory': 'under the app: controls-left', 'Music': 'under the app: controls-left', 'My Files': 'under the app: controls-left', 'Transcripts': 'under the app: controls-left', 'Uploads': 'under the app: controls-left', 'Websites': 'under the app: controls-left', 'start-btn': 'under the app: console-button'},
    ('file-explorer', 'small'): {'Name ▲': 'under the app: call-button', 'Size': 'under the app: music-button', 'start-btn': 'under the app: console-button'},
    ('file-explorer', 'desktop'): {'All Agent Files': 'under the app: wake-button', 'Business': 'under the app: wake-button', 'Memory': 'under the app: controls-left', 'Transcripts': 'under the app: controls-left', 'start-btn': 'under the app: console-button'},
    ('grid-creator', 'upright'): {'Back': 'under the app: canvas-menu-button'},
    ('grid-creator', 'lying'): {'Back': 'under the app: canvas-menu-button'},
    ('grid-creator', 'small'): {'Back': 'under the app: canvas-menu-button'},
    ('grid-creator', 'desktop'): {'Back': 'under the app: canvas-menu-button'},
    ('image-splitter', 'upright'): {'← Back': 'under the app: canvas-menu-button'},
    ('image-splitter', 'lying'): {'← Back': 'under the app: canvas-menu-button'},
    ('image-splitter', 'small'): {'← Back': 'under the app: canvas-menu-button'},
    ('image-splitter', 'desktop'): {'← Back': 'under the app: canvas-menu-button'},
    ('terminal', 'upright'): {'reconnect': 'under the app: auth-section'},
    ('terminal', 'lying'): {'reconnect': 'under the app: auth-section'},
    ('terminal', 'small'): {'reconnect': 'under the app: auth-section'},
    ('terminal', 'desktop'): {'reconnect': 'under the app: auth-section'},
}


def stand_in_app():
    app = Flask(__name__)
    add_app_routes(app)

    @app.route('/api/<path:path>', methods=['GET', 'POST', 'PUT', 'DELETE'])
    def api(path):
        if path == 'canvas/manifest':
            return jsonify(pages={}, categories={}, uncategorized=[], recently_viewed=[])
        if path == 'suno' and request.args.get('action') == 'list':
            return jsonify(songs=[])
        return jsonify({})

    return app


# the kind of fault ('off screen' or 'under the app') with what lies there, by the control's name
AUDIT = """() => {
  const frame = document.getElementById('canvas-iframe'), doc = frame.contentDocument, win = frame.contentWindow;
  const controls = 'button, input, select, textarea, a[href], [onclick], [role=button], label.switch';
  const name = e => (e.id || e.getAttribute('aria-label') || e.title || e.textContent.trim().replace(/\\s+/g, ' ').slice(0, 30)
    || e.tagName.toLowerCase() + '.' + e.className);
  const scrolls = (n, axis) => {
    const s = win.getComputedStyle(n)['overflow' + axis], more = axis === 'Y' ? n.scrollHeight > n.clientHeight : n.scrollWidth > n.clientWidth;
    if (n === doc.scrollingElement) {
      const both = [doc.documentElement, doc.body].map(x => win.getComputedStyle(x)['overflow' + axis]);
      return more && !both.includes('hidden');
    }
    return more && /auto|scroll/.test(s);
  };
  // a drawer that is put away: it, or what holds it, was moved wholly out of the picture
  const putAway = e => {
    for (let n = e; n && n !== doc.body; n = n.parentElement) {
      const r = n.getBoundingClientRect(), s = win.getComputedStyle(n);
      if (s.transform !== 'none' && (r.right <= 0 || r.bottom <= 0 || r.left >= win.innerWidth || r.top >= win.innerHeight)) return true;
      if (s.position !== 'static' && (r.right <= -200 || r.left <= -2000)) return true;
    }
    return false;
  };
  const found = {};
  const top = doc.scrollingElement;
  for (const e of doc.querySelectorAll(controls)) {
    if (!e.getClientRects().length || e.type === 'hidden') continue;
    let opacity = 1;
    for (let n = e; n; n = n.parentElement) opacity *= +win.getComputedStyle(n).opacity;
    const box = e.getBoundingClientRect();
    if (win.getComputedStyle(e).visibility === 'hidden' || (opacity < 0.05 && !e.disabled) || box.width < 2 || box.height < 2 || putAway(e)) continue;
    const moved = [];
    const chain = [];
    for (let n = e.parentElement; n && n !== top && n !== doc.body; n = n.parentElement) chain.push(n);
    chain.push(top);
    for (const n of chain) {
      const down = scrolls(n, 'Y'), along = scrolls(n, 'X');
      if (!down && !along) continue;
      const r = e.getBoundingClientRect();
      const o = n === top ? { top: 0, left: 0, width: win.innerWidth, height: win.innerHeight } : n.getBoundingClientRect();
      moved.push([n, n.scrollTop, n.scrollLeft]);
      if (down) n.scrollTop += r.top + r.height / 2 - (o.top + o.height / 2);
      if (along) n.scrollLeft += r.left + r.width / 2 - (o.left + o.width / 2);
    }
    const r = e.getBoundingClientRect(), at = frame.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    let fault = '';
    if (x < 0 || y < 0 || x >= win.innerWidth || y >= win.innerHeight) fault = 'off screen';
    else {
      for (const [px, py] of [[x, y], [r.left + 3, r.top + 3], [r.right - 3, r.top + 3], [r.left + 3, r.bottom - 3], [r.right - 3, r.bottom - 3]]) {
        if (px < 0 || py < 0 || px >= win.innerWidth || py >= win.innerHeight) continue;
        const over = document.elementFromPoint(px + at.left, py + at.top);
        if (over && over !== frame) {
          const what = over.closest('button') || over.closest('.settings-tab, [id]') || over;
          fault = 'under the app: ' + (what.id || what.className);
          break;
        }
      }
    }
    for (const [n, t, l] of moved.reverse()) { n.scrollTop = t; n.scrollLeft = l; }
    if (fault) found[name(e)] = fault;
  }
  return found;
}"""


@pytest.fixture(scope='module')
def server():
    srv = make_server('127.0.0.1', 0, stand_in_app(), threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{srv.server_port}'
    srv.shutdown()


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(args=['--mute-audio'])
        except Exception as exc:
            pytest.skip(f'no browser: {exc}')
        yield b
        b.close()


@pytest.fixture(params=SIZES)
def app(request, browser, server):
    opened = App(browser, server, request.param)
    yield opened
    opened.context.close()


@pytest.mark.parametrize('name', PAGES)
def test_every_control_can_be_reached(app, name):
    app.open(name)
    time.sleep(1.5)
    found = app.page.evaluate(AUDIT)
    if os.environ.get('FAULTS'):
        with open(os.environ['FAULTS'], 'a') as out:
            out.write(json.dumps([name, app.size, found]) + '\n')
    known = KNOWN.get((name, app.size), {})
    new = {k: v for k, v in found.items() if k not in known}
    assert not new, f'{name}, {app.size}: a finger does not get to {new}'
    gone = {k: v for k, v in known.items() if k not in found}
    assert not gone, f'{name}, {app.size}: no longer true, take it out of KNOWN: {gone}'


def test_the_known_faults_are_about_pages_that_exist():
    assert not [k for k in KNOWN if k[0] not in PAGES or k[1] not in SIZES]
    assert not [k for k in KNOWN if k[0] in NEVER_KNOWN]

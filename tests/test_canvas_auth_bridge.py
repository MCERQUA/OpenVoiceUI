"""The scripts put into every canvas page: a sign-in pass is taken only from the app around the page, and
what the page tells the app goes to the app's own address only (2026-12-24).

The bridge kept an `auth-token` from any window that sent one, and everything it sent went to whoever had
the page in a frame.

Runs the scripts of a really served page under node, with windows that keep the browser's rule: a message
with a target address reaches only a window of that address. Fails on a routes/canvas.py without the change.
"""
import json
import re
import shutil
import subprocess

import pytest

_SCRIPTS_RE = re.compile(rb'<script id="canvas-(?:error-bridge|nav-helpers|auth-bridge)">(.*?)</script>', re.S)

_HARNESS = r"""
const vm = require('vm');
const scripts = JSON.parse(process.argv[2]);
const APP = 'https://app.example', OUT = 'https://outside.example';

// A page of ours; `around` is the address of the window that has it in a frame.
function open(around) {
  const arrived = [], listeners = {}, asked = [];
  const parent = { postMessage: (m, target) => { if (target === '*' || target === around) arrived.push(m); } };
  const page = {
    parent, location: { origin: APP }, navigator: { userActivation: { isActive: true } },
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    fetch: (url, opts) => asked.push((opts.headers || {}).Authorization || null),
  };
  page.window = page;
  vm.createContext(page);
  for (const s of scripts) vm.runInContext(s, page);
  return {
    parent, page, arrived,
    hear: (token, origin, source) => listeners.message.forEach((fn) => fn({ data: { type: 'auth-token', token }, origin, source })),
    reject: () => listeners.unhandledrejection.forEach((fn) => fn({ reason: 'broken' })),
    sends: () => { page.authFetch('/api/thing'); return asked.pop(); },
  };
}

const out = {};
const own = open(APP);
out.asksTheApp = own.arrived.map((m) => m.action);
out.withoutPass = own.sends();
own.hear('bad', OUT, {});                    // a website shown inside the page
own.hear('bad', APP, {});                    // another window of ours, not the one around the page
own.hear('bad', OUT, own.parent);            // the window around the page now shows somebody else
own.hear('bad', 'null', own.parent);
out.afterWrongOnes = own.sends();
own.hear('first', APP, own.parent);
out.afterTheApp = own.sends();
own.hear('second', APP, own.parent);
out.afterRenewal = own.sends();
own.hear('bad', OUT, {});
out.afterWrongOneAgain = own.sends();

const talk = (p) => { p.arrived.length = 0; p.page.nav('invoices'); p.page.speak('hello'); p.page.onerror('oops', 'x', 1, 1); p.reject(); };
talk(own);
out.toldTheApp = own.arrived.map((m) => m.action || m.type);

const foreign = open(OUT);                   // an outside website has our page in a frame
out.asksAnOutsidePage = foreign.arrived.slice();
foreign.hear('bad', OUT, foreign.parent);
out.passFromAnOutsidePage = foreign.sends();
talk(foreign);
out.toldAnOutsidePage = foreign.arrived.slice();
console.log(JSON.stringify(out));
"""


@pytest.fixture()
def scripts(tmp_path, monkeypatch):
    import routes.canvas as canvas
    (tmp_path / 'report.html').write_text('<html><head></head><body><p>Report</p></body></html>')
    monkeypatch.setattr(canvas, 'CANVAS_PAGES_DIR', tmp_path)
    monkeypatch.setattr(canvas, 'CANVAS_REQUIRE_AUTH', False)
    from app import create_app
    app, _ = create_app(config_override={'TESTING': True})
    if 'canvas' not in app.blueprints:
        app.register_blueprint(canvas.canvas_bp)
    r = app.test_client().get('/pages/report.html')
    assert r.status_code == 200
    found = [m.decode() for m in _SCRIPTS_RE.findall(r.data)]
    assert len(found) == 3, 'expected the error bridge, the nav helpers and the auth bridge'
    return found


def test_page_takes_a_pass_only_from_the_app_around_it(scripts, tmp_path):
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    harness = tmp_path / 'harness.js'
    harness.write_text(_HARNESS)
    proc = subprocess.run([node, str(harness), json.dumps(scripts)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)

    # the app: asked at once, its pass is used, a renewed one replaces it
    assert out['asksTheApp'] == ['request-auth-token']
    assert out['withoutPass'] is None
    assert out['afterTheApp'] == 'Bearer first'
    assert out['afterRenewal'] == 'Bearer second'
    assert out['toldTheApp'] == ['navigate', 'speak', 'canvas-error', 'canvas-error']

    # everybody else
    assert out['afterWrongOnes'] is None, 'took a pass that did not come from the app'
    assert out['afterWrongOneAgain'] == 'Bearer second', 'somebody else replaced the pass of the app'
    assert out['passFromAnOutsidePage'] is None
    assert out['asksAnOutsidePage'] == [], 'asked an outside website for the pass'
    assert out['toldAnOutsidePage'] == [], 'an outside website around the page got what was meant for the app'

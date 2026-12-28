// fresh-page.test.js: after an update an open page loads itself again, but never while it is in use.
//   node tests/js/fresh-page.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const src = fs.readFileSync(path.join(__dirname, '..', '..', 'src', 'app.js'), 'utf8');
const at = src.indexOf('const FreshPage = window.FreshPage = {');
const code = src.slice(at, src.indexOf('\n        };\n', at) + 12);
assert(at > 0 && src.includes('if (v) FreshPage.start(v);'));

function page() {
  const p = { now: 0, reloads: 0, asked: 0, version: { commit: 'aaa', date: '1' }, media: [], fields: [], frame: null, on: {} };
  const listen = (kind, f) => { p.on[kind] = f; };
  const ctx = {
    Date: { now: () => p.now }, setInterval() {}, Promise,
    fetch: async () => { p.asked++; if (p.during) p.during(); return { ok: !!p.version, json: async () => p.version }; },
    document: {
      hidden: false, addEventListener: listen, getElementById: () => p.frame,
      querySelectorAll: (q) => (q.startsWith('audio') ? p.media : p.fields),
    },
    addEventListener: listen, location: { reload() { p.reloads++; } }, ModeManager: { inCall: () => !!p.call },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  ctx.window.FreshPage.start({ commit: 'aaa', date: '1' });
  p.check = (back) => ctx.window.FreshPage.check(back);
  return p;
}
const updated = () => { const p = page(); p.version = { commit: 'bbb', date: '2' }; p.now = 130000; return p; };

(async () => {
  let p = updated();
  await p.check(false);
  assert.strictEqual(p.reloads, 1, 'two quiet minutes after an update: again');

  p = updated(); p.version = { commit: 'aaa', date: '1' };
  await p.check(true);
  assert.strictEqual(p.reloads, 0, 'no update: nothing');

  p = updated(); p.now = 5000;
  await p.check(false);
  assert.strictEqual(p.asked, 0, 'used just now: not even asked');
  await p.check(true);
  assert.strictEqual(p.reloads, 1, 'the person comes back to the tab: at once');

  const busy = {
    'a call': (x) => { x.call = true; },
    'music': (x) => { x.media = [{ paused: false, muted: false }]; },
    'half a sentence typed': (x) => { x.fields = [{ value: 'dear' }]; },
    'an open page': (x) => { x.frame = { offsetParent: {}, src: '/pages/quote.html' }; },
    'a click while it asked': (x) => { x.during = () => { x.now += 1; x.on.pointerdown(); }; },
    'a call that began while it asked': (x) => { x.during = () => { x.call = true; }; },
    'a server that does not answer': (x) => { x.version = null; },
    'a server that does not know its version': (x) => { x.version = { commit: 'unknown' }; },
  };
  for (const [what, make] of Object.entries(busy)) {
    p = updated(); make(p);
    await p.check(true);
    assert.strictEqual(p.reloads, 0, what);
  }

  p = updated(); p.frame = { offsetParent: {}, src: '/pages/desktop.html?t=1' };
  await p.check(true);
  assert.strictEqual(p.reloads, 1, 'the desktop is no work in progress');
  console.log('fresh-page ok');
})().catch((e) => { console.error(e); process.exit(1); });

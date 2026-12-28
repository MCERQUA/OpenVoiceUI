// late-sign-in.test.js: a sign-in script that comes late or fails once must not leave the app saying
// "No authentication configured", and the account appears by itself when the script arrives.
//
//   node tests/js/late-sign-in.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const ROOT = path.join(__dirname, '..', '..');
const src = fs.readFileSync(path.join(ROOT, 'src', 'app.js'), 'utf8');
const html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');

const at = src.indexOf('window.AuthModule = {');
const code = src.slice(at, src.indexOf('\n        };\n', at) + 12);
const from = html.indexOf('// Only load Clerk if a key');
const loader = html.slice(from, html.indexOf('</script>', from));

function app({ key, arrivesAt, failsFirst }) {
  let now = 0;
  const timers = [];
  const tags = [];
  let button = '';
  const node = () => ({ style: {}, dataset: {}, classList: { add() {}, remove() {} }, appendChild() {}, addEventListener() {} });
  const user = { firstName: 'Sam', imageUrl: '' };
  const ctx = {
    console: { log() {}, warn() {}, error() {} }, URLSearchParams, URL, setInterval() {}, clearInterval() {},
    setTimeout(f, ms) { timers.push({ at: now + (ms || 0), f }); },
    safeRedirectTarget: () => null, TranscriptPanel: {}, CONFIG: { serverUrl: '' },
    location: { search: '', origin: 'x', hash: '' },
    document: {
      getElementById: (id) => (id === 'user-button' ? { set innerHTML(v) { button = v; } } : node()),
      createElement: () => node(), querySelector: () => null, addEventListener() {}, body: node(),
      head: {
        appendChild(t) {
          tags.push(now);
          if (failsFirst && tags.length === 1) {
            timers.push({ at: now + 1000, f: () => t.onerror && t.onerror() });
            return;
          }
          timers.push({ at: Math.max(now + 100, arrivesAt || 0), f: () => { ctx.Clerk = { load: async () => {}, user, addListener() {} }; } });
        },
      },
    },
  };
  ctx.window = ctx;
  ctx.globalThis = ctx;
  ctx.AGENT_CONFIG = key ? { clerkPublishableKey: 'pk_test_x' } : {};
  vm.createContext(ctx);
  vm.runInContext(loader, ctx);
  vm.runInContext(code, ctx);
  ctx.AuthModule._checkAllowlist = async () => true;
  ctx.AuthModule._syncSessionCookie = () => {};
  ctx.AuthModule.init();
  return {
    tags,
    button: () => button,
    async until(ms) {
      for (;;) {
        for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r));
        timers.sort((a, b) => a.at - b.at);
        if (!timers.length || timers[0].at > ms) { now = ms; return; }
        const t = timers.shift();
        now = t.at;
        t.f();
      }
    },
  };
}

const cases = {
  'no key: local mode, as before': async () => {
    const a = app({ key: false });
    await a.until(20000);
    assert.match(a.button(), /No authentication configured/);
    assert.strictEqual(a.tags.length, 0);
  },
  'script in time: the account': async () => {
    const a = app({ key: true, arrivesAt: 2000 });
    await a.until(5000);
    assert.match(a.button(), /Sam/);
  },
  'script after 25 s: honest words first, then the account': async () => {
    const a = app({ key: true, arrivesAt: 25000 });
    await a.until(12000);
    assert.doesNotMatch(a.button(), /No authentication configured|Local Mode/);
    assert.match(a.button(), /still loading/);
    await a.until(30000);
    assert.match(a.button(), /Sam/);
    assert.strictEqual(a.tags.length, 1);
  },
  'script fails once: fetched again, then the account': async () => {
    const a = app({ key: true, failsFirst: true });
    await a.until(16000);
    assert.strictEqual(a.tags.length, 2);
    assert.match(a.button(), /Sam/);
  },
  'script never comes: after the wait the menu says reload': async () => {
    const a = app({ key: true, arrivesAt: 600000 });
    await a.until(12000);
    assert.match(a.button(), /still loading/);
    await a.until(310000);
    assert.doesNotMatch(a.button(), /still loading/);
    assert.match(a.button(), /reload the page to try again/i);
  },
};

(async () => {
  let failed = 0;
  for (const [name, f] of Object.entries(cases)) {
    try { await f(); console.log('PASS ' + name); }
    catch (e) { failed++; console.log('FAIL ' + name + '\n     ' + String(e && e.stack).slice(0, 400)); }
  }
  process.exit(failed ? 1 : 0);
})();

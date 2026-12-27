// upload-patience.test.js: a refused photo goes again by itself, and what stays missing is named.
//
//   node tests/js/upload-patience.test.js
//
// An owner who sends a large batch from a phone must not lose a photo. The page functions are cut out
// of the HTML and driven with a fake server, a fake clock and a few lines of fake DOM. No browser, no deps.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.join(__dirname, '..', '..');
const page = (name) => fs.readFileSync(path.join(ROOT, 'default-pages', name), 'utf8');

let failed = 0;
async function check(name, fn) {
  try { await fn(); console.log('PASS ' + name); }
  catch (e) { failed++; console.log('FAIL ' + name + '\n     ' + (e && e.stack)); }
}

// A top-level function of a page: from its name to the first line that is just "}" (or its one line).
function fn(src, name) {
  const at = src.search(new RegExp('^(async )?function ' + name + '\\(', 'm'));
  assert.ok(at >= 0, name + ' not found');
  const firstLine = src.slice(at, src.indexOf('\n', at));
  if (firstLine.endsWith('}')) return firstLine;
  return src.slice(at, src.indexOf('\n}\n', at) + 2);
}

function clock() {
  const timers = [];
  const c = {
    now: 0,
    setTimeout(f, ms) { const t = { at: c.now + (ms || 0), f }; timers.push(t); return t; },
    clearTimeout(t) { const i = timers.indexOf(t); if (i >= 0) timers.splice(i, 1); },
    // run every timer in order, letting promises settle in between
    async run(limit = 100000) {
      for (let n = 0; n < limit; n++) {
        await new Promise((r) => setImmediate(r));
        if (!timers.length) return;
        timers.sort((a, b) => a.at - b.at);
        const t = timers.shift();
        c.now = Math.max(c.now, t.at);
        t.f();
      }
      throw new Error('the page never came to rest');
    },
  };
  return c;
}

class El {
  constructor(tag) { this.tag = tag; this.children = []; this.style = {}; this.parent = null; this._text = ''; }
  set textContent(t) { this.children = []; this._text = String(t); }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join('\n'); }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  insertBefore(c) { c.parent = this; this.children.unshift(c); return c; }
  setAttribute() {}
  append(...cs) { cs.forEach((c) => this.appendChild(c)); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); }
  find(test) { return test(this) ? this : this.children.map((c) => c.find(test)).find(Boolean); }
}

// bulk-image-uploader's queue, one-request uploads and waiting, against `answer(n, now)`.
function uploader(answer) {
  const src = page('bulk-image-uploader.html');
  const time = clock();
  const queue = new El('div');
  const qList = queue.appendChild(new El('div'));
  const state = new Map();
  const log = { requests: 0, inFlight: 0, most: 0, stored: [] };
  class XHR {
    constructor() { this.upload = {}; }
    open(method, url) { this.url = url; } setRequestHeader() {}
    abort() { if (this.done) return; this.aborted = true; log.inFlight--; if (this.onabort) this.onabort(); }
    send(body) {
      const name = typeof body === 'string' ? JSON.parse(body).name
        : /filename="([^"]*)"/.exec(Buffer.from(body).toString('latin1'))[1];
      log.requests++; log.inFlight++; log.most = Math.max(log.most, log.inFlight);
      time.setTimeout(() => {
        if (this.aborted) return;
        this.done = true;
        log.inFlight--;
        const got = answer(name, time.now, this.url);
        if (!got) return this.onerror();   // the line dropped
        const [status, json] = got;
        this.status = status;
        this.responseText = typeof json === 'string' ? json : JSON.stringify(json);
        if (status === 200) log.stored.push(name);
        this.onload();
      }, 200);
    }
  }
  const window = {};
  window.parent = window;
  const sandbox = {
    window, XMLHttpRequest: XHR, TextEncoder, crypto: globalThis.crypto, console,
    setTimeout: time.setTimeout, clearTimeout: time.clearTimeout, Date: { now: () => time.now },
    document: { createElement: (t) => new El(t) },
    $: (id) => {
      if (id === 'queue') return queue;
      if (id === 'qList') return qList;
      if (id === 'missing') return queue.find((e) => e.id === 'missing') || null;
      if (id.startsWith('qi')) return state.has(+id.slice(2)) ? { remove: () => state.delete(+id.slice(2)) } : null;
      return null;
    },
    setQI: (id, pct, st, msg) => state.set(id, { st, msg }),
    renderThrottled() {}, updateStorThrottled() {}, updQCt() {}, ext: () => 'jpg', cat: () => 'img',
  };
  vm.createContext(sandbox);
  vm.runInContext([
    'var ups=[], files=[], CHUNK_OVER=90*1024*1024, CHUNK_SIZE=8*1024*1024;',
    'const MAX_CONCURRENT=3; let activeUploads=0; const pendingQueue=[];',
    fn(src, 'enqueue'), fn(src, 'drainQueue'), fn(src, 'readIntoMemory'), fn(src, 'multipartBody'),
    src.slice(src.indexOf('// ── A refused or lost upload ──'), src.indexOf('function uploadChunked(')),
    fn(src, 'curable'), fn(src, 'upload'), fn(src, 'uploadChunked'), fn(src, 'cancelQ'),
  ].join('\n'), sandbox);
  const add = (n) => {
    for (let i = 1; i <= n; i++) {
      const bytes = new TextEncoder().encode('photo ' + i);
      state.set(i, { st: 'up' });
      sandbox.enqueue({ name: `IMG_${i}.jpg`, type: 'image/jpeg', size: bytes.length,
                        arrayBuffer: async () => bytes.buffer }, i);
    }
  };
  const box = () => queue.find((e) => e.id === 'missing');
  const button = () => box() && box().find((e) => e.tag === 'button');
  const count = (st) => [...state.values()].filter((v) => v.st === st).length;
  return { sandbox, time, log, add, box, button, count, state };
}

const OK = (name) => [200, { url: '/uploads/' + name, original_name: name }];
const SIGN_IN = [401, { error: 'Please sign in, your file is still here', code: 'auth_required' }];

// ---------------------------------------------------------------- app shell
function panel(statuses, time) {
  const src = fs.readFileSync(path.join(ROOT, 'src', 'app.js'), 'utf8');
  const start = src.indexOf('window.TranscriptPanel = {');
  const sandbox = { window: {}, console, setTimeout: time.setTimeout };
  vm.createContext(sandbox);
  vm.runInContext(src.slice(start, src.indexOf('window.ActionConsole = {', start)), sandbox);
  const p = sandbox.window.TranscriptPanel;
  p.uploadFile = async (file) => {
    const status = statuses.length ? statuses.shift() : 200;
    if (status !== 200) throw Object.assign(new Error('refused ' + status), { status });
    return { name: file.name };
  };
  return p;
}

// The app's chat panel with only as much page as staging and Send touch.
const refusal = (status) => Object.assign(new Error('refused ' + status), { status });
function appShell(time, extra = {}) {
  const src = fs.readFileSync(path.join(ROOT, 'src', 'app.js'), 'utf8');
  const start = src.indexOf('window.TranscriptPanel = {');
  const input = { value: '', focus() {} };
  const said = [], sent = [];
  const window = { ModeManager: { clawdbotMode: { sendMessage: (text) => sent.push({ text }) } } };
  const sandbox = Object.assign({
    window, console: { log() {}, warn() {}, error() {} }, setTimeout: time.setTimeout,
    document: { getElementById: (id) => (id === 'tp-text-input' ? input : null), querySelector: () => null },
  }, extra);
  vm.createContext(sandbox);
  vm.runInContext(src.slice(start, src.indexOf('window.ActionConsole = {', start)), sandbox);
  const p = window.TranscriptPanel;
  p.addMessage = (who, text) => said.push(text);
  p.isVisible = true;
  return { p, input, said, sent };
}

(async () => {
  await check('40 photos against a limit of 5 a minute: all arrive by themselves, three at a time', async () => {
    let window_ = -1, used = 0;
    const u = uploader((name, now) => {
      const minute = Math.floor(now / 60000);
      if (minute !== window_) { window_ = minute; used = 0; }
      return used++ < 5 ? OK(name) : [429, '<p>Too Many Requests</p>'];
    });
    u.add(40);
    await u.time.run();
    assert.strictEqual(new Set(u.log.stored).size, 40, 'arrived: ' + u.log.stored.length);
    assert.strictEqual(u.log.stored.length, 40, 'a photo was sent twice');
    assert.strictEqual(u.count('ok'), 40);
    assert.ok(u.log.most <= 3, 'more than three at once: ' + u.log.most);
    assert.ok(!u.box(), 'still says something is missing: ' + (u.box() && u.box().textContent));
  });

  await check('refused for good: every missing file is named, and one tap sends them again', async () => {
    let signedIn = false;
    const u = uploader((name) => (signedIn ? OK(name) : SIGN_IN));
    u.add(6);
    await u.time.run();
    assert.ok(u.time.now > 4 * 60000, 'gave up after only ' + u.time.now + ' ms');
    const said = u.box().textContent;
    assert.ok(/6 files are not uploaded/.test(said), said);
    for (let i = 1; i <= 6; i++) assert.ok(said.includes(`IMG_${i}.jpg`), 'not named: IMG_' + i);
    assert.ok(said.includes('Please sign in, your file is still here'), said);
    signedIn = true;
    u.button().onclick();
    await u.time.run();
    assert.strictEqual(u.count('ok'), 6);
    assert.ok(!u.box(), 'the notice stayed');
  });

  await check('a file that is too large is not retried, only named', async () => {
    const u = uploader(() => [413, { error: 'Too large without sign-in', code: 'anon_too_large' }]);
    u.add(1);
    await u.time.run();
    assert.strictEqual(u.log.requests, 1);
    assert.ok(u.box().textContent.includes('IMG_1.jpg'));
  });

  await check('a file removed from the list while waiting is not sent', async () => {
    let open = false;
    const u = uploader((name) => (open ? OK(name) : SIGN_IN));
    u.add(5);
    u.time.setTimeout(() => { u.sandbox.cancelQ(2); open = true; }, 1000);
    await u.time.run();
    assert.ok(!u.log.stored.includes('IMG_2.jpg'), u.log.stored.join());
    assert.strictEqual(u.log.stored.length, 4);
  });

  await check('app shell: a refusal a pause can cure is tried again; another error is not', async () => {
    const time = clock();
    const results = [];
    panel([401, 429, 200], time)._uploadPatiently({ name: 'a.jpg' }).then((r) => results.push(r), (e) => results.push(e));
    await time.run();
    assert.strictEqual(results[0].name, 'a.jpg');
    panel([415, 200], time)._uploadPatiently({ name: 'b.exe' }).then((r) => results.push(r), (e) => results.push(e));
    await time.run();
    assert.strictEqual(results[1].status, 415);
  });

  await check('app shell: several files share the patience, and the ones refused are marked', async () => {
    const time = clock();
    const p = panel(Array(100).fill(401), time);
    let results;
    p.uploadBulkFiles([{ name: 'a.jpg' }, { name: 'b.jpg' }, { name: 'c.jpg' }]).then((r) => { results = r; });
    await time.run();
    assert.strictEqual(results.map((r) => r.name).join(), 'a.jpg,b.jpg,c.jpg');
    assert.ok(results.every((r) => r.error));
    assert.ok(time.now <= 110000, 'waited once per file: ' + time.now);
  });

  await check('website-setup: authUpload tries a refused upload again', async () => {
    const time = clock();
    const statuses = [429, 401, 200];
    const sandbox = { setTimeout: time.setTimeout, _authHeaders: () => ({}),
                      fetch: async () => ({ status: statuses.shift() }) };
    vm.createContext(sandbox);
    vm.runInContext(fn(page('website-setup.html'), 'authUpload'), sandbox);
    let got;
    sandbox.authUpload('/api/upload', {}).then((r) => { got = r.status; });
    await time.run();
    assert.strictEqual(got, 200);
  });

  // ---------------------------------------------------------------- the app: files that are staged
  const picture = (name) => ({ original_name: name, url: '/uploads/' + name, type: 'image', path: '/u/' + name });
  const names = (list) => (list || []).map((f) => f.name).join();

  await check('app: of several files the missing ones stay staged, the others are sent', async () => {
    const a = appShell(clock());
    a.p.uploadFile = async (f) => { if (f.name === 'b.jpg') throw refusal(415); return picture(f.name); };
    a.p._stageBulkFiles([{ name: 'a.jpg' }, { name: 'b.jpg' }, { name: 'c.jpg' }]);
    a.input.value = 'look';
    await a.p.sendText();
    assert.strictEqual(a.sent.length, 1);
    assert.ok(a.sent[0].text.includes('a.jpg') && a.sent[0].text.includes('c.jpg'), a.sent[0].text);
    assert.strictEqual(names(a.p._pendingBulkFiles), 'b.jpg');
    assert.ok(a.said.some((t) => t.startsWith('Not uploaded: b.jpg')), a.said.join(' | '));
  });

  await check('app: when none of several goes up, text and files stay and nothing is sent', async () => {
    const a = appShell(clock());
    a.p.uploadFile = async () => { throw refusal(415); };
    a.p._stageBulkFiles([{ name: 'a.jpg' }, { name: 'b.jpg' }]);
    a.input.value = 'look';
    await a.p.sendText();
    assert.strictEqual(a.sent.length, 0);
    assert.strictEqual(a.input.value, 'look');
    assert.strictEqual(names(a.p._pendingBulkFiles), 'a.jpg,b.jpg');
    assert.strictEqual(a.p._attachSending, false);
  });

  await check('app: one staged file that failed is tried once more by Send, and stays if that fails too', async () => {
    for (const second of [true, false]) {
      const a = appShell(clock());
      let calls = 0;
      a.p.uploadFile = async () => { if (++calls === 1 || !second) throw refusal(415); return picture('a.jpg'); };
      const staged = { file: { name: 'a.jpg' } };
      a.p._pendingFile = a.p._chipFor = staged;
      a.p._uploadStaged(staged).catch(() => {});
      await new Promise((r) => setImmediate(r));
      a.input.value = 'look';
      await a.p.sendText();
      assert.strictEqual(calls, 2);
      assert.strictEqual(a.sent.length, second ? 1 : 0);
      assert.strictEqual(a.p._pendingFile, second ? null : staged);
      assert.strictEqual(a.input.value, second ? '' : 'look');
    }
  });

  await check('app: the upload that starts on attach waits out a refusal too', async () => {
    const time = clock();
    const a = appShell(time);
    let calls = 0, got;
    a.p.uploadFile = async () => { if (++calls === 1) throw refusal(429); return picture('a.jpg'); };
    a.p._uploadStaged({ file: { name: 'a.jpg' } }).then((r) => { got = r; });
    await time.run();
    assert.strictEqual(got && got.original_name, 'a.jpg');
  });

  await check('app: the sign-in is renewed before trying again whenever that can cure the refusal', async () => {
    const cases = [
      [401, { code: 'auth_required' }, true], [429, { code: 'anon_daily_limit' }, true],
      [507, { code: 'anon_disk_low' }, true], [413, { code: 'anon_too_large' }, true],
      [413, { error: 'File too large' }, false], [415, {}, false],
    ];
    for (const [status, body, cured] of cases) {
      const time = clock();
      let calls = 0, renewed = 0, got;
      const a = appShell(time, {
        AuthModule: { refreshSessionCookie: async () => { renewed++; } },
        FormData: class { append() {} },
        fetch: async () => (calls++ ? { ok: true, status: 200, json: async () => ({ name: 'sent' }) }
          : { ok: false, status, text: async () => JSON.stringify(body) }),
      });
      a.p._uploadPatiently({ name: 'a.jpg', size: 3 }).then((r) => { got = r.name; }, (e) => { got = e.status; });
      await time.run();
      assert.strictEqual(got, cured ? 'sent' : status, status + ' ' + JSON.stringify(body));
      assert.strictEqual(renewed, cured ? 1 : 0, 'renewed for ' + status + ' ' + JSON.stringify(body));
    }
  });

  // ---------------------------------------------------------------- the bulk uploader: what a pause can cure
  const video = { name: 'IMG_1.mov', type: 'video/quicktime', size: 91 * 1024 * 1024,
                  slice: () => ({ arrayBuffer: async () => new ArrayBuffer(4) }) };
  const sendVideo = (u) => { u.state.set(1, { st: 'up' }); u.sandbox.enqueue(video, 1); return u.time.run(); };
  const STARTED = [200, { upload_id: 'u1' }];
  const STORED = [200, { url: '/uploads/clip.mov', original_name: 'IMG_1.mov' }];

  await check('over 90 MB: a refused start is waited out', async () => {
    for (const status of [401, 429, 507]) {
      const u = uploader((name, now, url) => (!url.endsWith('start') ? STORED
        : now < 30000 ? [status, { error: 'not now' }] : STARTED));
      await sendVideo(u);
      assert.strictEqual(u.count('ok'), 1, status + ': ' + (u.box() && u.box().textContent));
    }
  });

  await check('over 90 MB: no room in the middle of the file is waited out', async () => {
    const u = uploader((name, now, url) => (url.endsWith('start') ? STARTED
      : now < 60000 ? [507, { error: 'Not enough storage space for this file' }] : STORED));
    await sendVideo(u);
    assert.strictEqual(u.count('ok'), 1, u.box() && u.box().textContent);
  });

  await check('no room for a while (507): the photo waits and goes up', async () => {
    const u = uploader((name, now) => (now < 30000 ? [507, { error: 'no room', code: 'anon_disk_low' }] : OK(name)));
    u.add(1);
    await u.time.run();
    assert.strictEqual(u.count('ok'), 1, u.box() && u.box().textContent);
  });

  await check('a dropped line for a while: the photo waits and goes up', async () => {
    const u = uploader((name, now) => (now < 30000 ? null : OK(name)));
    u.add(1);
    await u.time.run();
    assert.strictEqual(u.count('ok'), 1, u.box() && u.box().textContent);
  });

  await check('an answer that is not the server\'s: the photo is named and kept', async () => {
    const u = uploader(() => [200, '<html>hotel wifi</html>']);
    u.add(1);
    await u.time.run();
    assert.ok(u.box() && u.box().textContent.includes('IMG_1.jpg'));
  });

  // ---------------------------------------------------------------- the other pages
  // fetch that gives these statuses one after the other; 200 answers `body`.
  const server = (statuses, body) => async () => {
    const status = statuses.shift();
    const answer = status === 200 ? body : { error: 'not now' };
    return { status, ok: status === 200, json: async () => answer, text: async () => JSON.stringify(answer) };
  };
  const run = (name, functions, globals) => {
    // uploadStatus (the line on the screen) has its own test: upload-shows-progress.test.js
    const sandbox = Object.assign({ window: {}, FormData: class { append() {} }, File: class {},
      uploadStatus: () => ({ again() {}, done() {} }) }, globals);
    vm.createContext(sandbox);
    vm.runInContext(functions.map((f) => fn(page(name), f)).join('\n'), sandbox);
    return sandbox;
  };
  const CURABLE = () => [429, 401, 507, 200];

  await check('desktop: a refused wallpaper goes again by itself', async () => {
    const time = clock(), applied = [], shown = [];
    const s = run('desktop.html', ['uploadWallpaper'], {
      setTimeout: time.setTimeout, fetch: server(CURABLE(), { url: '/uploads/w.jpg' }),
      optimizeWallpaperImage: async (f) => f, readIntoMemory: async (f) => f, applyWallpaper: (url) => applied.push(url),
      saveState() {}, document: { querySelectorAll: () => [] }, showConfirmModal: (m) => shown.push(m),
    });
    s.uploadWallpaper({ name: 'w.jpg' });
    await time.run();
    assert.strictEqual(applied.join(), '/uploads/w.jpg', shown.join());
  });

  await check('grid creator: a refused picture goes again; a dropped line names the file', async () => {
    const time = clock(), added = [], els = {};
    const $ = (id) => (els[id] = els[id] || { textContent: '', value: '', appendChild() {} });
    const globals = {
      setTimeout: time.setTimeout, fetch: server(CURABLE(), { filename: 'a.jpg', url: '/uploads/a.jpg' }), $,
      addRef: (name) => added.push(name), renderRefs() {}, readIntoMemory: async (f) => f,
      document: { createElement: () => ({ style: {} }) },
    };
    const s = run('grid-creator.html', ['uploadRefs'], globals);
    s.uploadRefs([{ name: 'a.jpg' }]);
    await time.run();
    assert.strictEqual(added.join(), 'a.jpg', $('refHint').textContent);
    s.fetch = async () => { throw new TypeError('Failed to fetch'); };
    s.uploadRefs([{ name: 'b.jpg' }]);
    await time.run();
    assert.ok($('refHint').textContent.includes('b.jpg'), $('refHint').textContent);
  });

  await check('image splitter: Save on one cell goes again by itself', async () => {
    const time = clock(), said = [];
    const s = run('image-splitter.html', ['uploadAnswerError', 'saveCellToUploads'], {
      setTimeout: time.setTimeout, fetch: server(CURABLE(), { url: '/uploads/c1.png' }),cellToBlob: async () => 1, makeCellCanvas: () => 1,
      cellFilename: () => 'c1.png', fmt: () => ({ mime: 'image/png' }), setStatus: (m) => said.push(m),
    });
    const button = { textContent: 'Save' };
    s.saveCellToUploads({ idx: 1 }, 1, button);
    await time.run();
    assert.ok(/Saved/.test(button.textContent), said.join(' | '));
  });

  await check('image splitter: uploading the chosen cells waits out a refusal', async () => {
    const time = clock(), said = [], statuses = CURABLE();
    class XHR {
      open() {} setRequestHeader() {}
      send() {
        this.status = statuses.shift();
        this.responseText = this.status === 200 ? '{"url":"/uploads/c1.png"}' : '{"error":"not now"}';
        time.setTimeout(() => this.onload(), 1);
      }
    }
    const s = run('image-splitter.html', ['uploadAnswerError', 'refusalText', 'uploadCellsToWorkspace'], {
      setTimeout: time.setTimeout, XMLHttpRequest: XHR, sourceImg: {}, getCellRects: () => [{ idx: 1 }],
      selectedRects: (all) => all, cellToBlob: async () => 1, makeCellCanvas: () => 1, cellFilename: () => 'c1.png',
      fmt: () => ({ mime: 'image/png', ext: 'png' }), setStatus: (m) => said.push(m),
    });
    s.uploadCellsToWorkspace();
    await time.run();
    assert.ok(/^Uploaded all 1 cells/.test(said[said.length - 1]), said.join(' | '));
  });

  await check('website-setup: no room (507) is waited out like a limit', async () => {
    const time = clock();
    const s = run('website-setup.html', ['authUpload'], {
      setTimeout: time.setTimeout, _authHeaders: () => ({}), fetch: server(CURABLE(), {}),
    });
    let got;
    s.authUpload('/api/upload', {}).then((r) => { got = r.status; });
    await time.run();
    assert.strictEqual(got, 200);
  });

  await check('website-setup: an answer that is not JSON, or a dropped line, names the file and offers it again', async () => {
    const notJson = async () => ({ ok: false, status: 429, json: async () => JSON.parse('<p>') });
    const captive = async () => ({ ok: true, status: 200, json: async () => JSON.parse('<p>') });
    const dropped = async () => { throw new TypeError('Failed to fetch'); };
    for (const [how, authUpload] of [['not JSON', notJson], ['200, not JSON', captive], ['dropped', dropped]]) {
      for (const [send, args] of [['handleUpload', (f) => ['logo', f]], ['handleBulkUpload', (f) => [[f]]]]) {
        const failures = [], told = [];
        const s = run('website-setup.html', [send], {
          authUpload, readIntoMemory: async (f) => f, uploadFailed: (m, again) => failures.push([m, again]),
          toast: (m) => told.push(m), formData: { images: { logo: {}, gallery: [] } }, showUploadPreview() {},
          scheduleSave() {}, renderGallery() {},
        });
        await s[send](...args({ name: 'IMG_7.jpg' }));
        assert.strictEqual(failures.length, 1, send + ', ' + how + ': ' + told.join());
        assert.ok(failures[0][0].includes('IMG_7.jpg'), failures[0][0]);
        assert.ok(!/JSON|token/.test(failures[0][0]), 'the owner reads a parse error: ' + failures[0][0]);
        assert.ok(!told.some((m) => /^Uploaded/.test(m)), told.join());
        failures[0][1]();
        await new Promise((r) => setImmediate(r));
        assert.strictEqual(failures.length, 2, 'Try again did nothing: ' + send);
      }
    }
  });

  await check('post page: a refused picture goes again by itself', async () => {
    for (const first of [401, 429, 507]) {
      const time = clock(), statuses = [first, 200];
      const sandbox = { console, location: { pathname: '/pages/post-feed.html' }, setTimeout: time.setTimeout,
                        clearTimeout: time.clearTimeout, FormData: class { append() {} } };
      sandbox.window = sandbox;
      vm.createContext(sandbox);
      vm.runInContext(fs.readFileSync(path.join(ROOT, 'jb', 'v1', 'social-approvals.js'), 'utf8'), sandbox);
      const answer = async () => {
        const status = statuses.shift();
        return { status, ok: status === 200, text: async () => JSON.stringify({ url: '/uploads/a.jpg' }) };
      };
      let got;
      sandbox.jbSoc.socBackend(answer).upload({ name: 'a.jpg', type: 'image/jpeg' })
        .then((m) => { got = m.url; }, (e) => { got = e.message; });
      await time.run();
      assert.strictEqual(got, '/uploads/a.jpg', first + ': ' + got);
    }
  });

  await check('removing files that are being sent frees their places for the rest', async () => {
    const u = uploader(OK);
    u.add(6);
    u.time.setTimeout(() => [1, 2, 3].forEach((id) => u.sandbox.cancelQ(id)), 100);
    await u.time.run();
    assert.strictEqual(u.log.stored.join(), 'IMG_4.jpg,IMG_5.jpg,IMG_6.jpg');
  });

  await check('one file refused every time stops waiting, also while others keep arriving', async () => {
    const u = uploader(OK);
    let waited = 0;
    for (let i = 0; i < 25; i++) {
      if (u.sandbox.tryLater({ name: 'a.jpg' }, 1, 'not now')) waited++;
      u.sandbox.sent(99);   // another file got through: the queue's own patience starts over
    }
    assert.strictEqual(waited, 20);
  });

  await check('an answer without a file address is not "done"', async () => {
    const u = uploader(() => [200, {}]);
    u.add(1);
    await u.time.run();
    assert.strictEqual(u.count('ok'), 0);
    const said = u.box() && u.box().textContent;
    assert.ok(said && said.includes('IMG_1.jpg') && said.includes('did not arrive'), said);
  });

  await check('over 90 MB: the server stays full: its own words are shown and the file is kept', async () => {
    const full = 'There is no room left on the server. Please tell your assistant. Your file is still here';
    for (const where of ['chunk/start', 'chunk']) {
      const u = uploader((name, now, url) => (url.endsWith(where) ? [507, { error: full, received: 0 }] : STARTED));
      await sendVideo(u);
      const said = u.box() && u.box().textContent;
      assert.ok(said && said.includes(full) && said.includes('IMG_1.mov'), where + ': ' + said);
      assert.ok(u.button(), where + ': no way to send it again');
    }
  });

  await check('grid creator: an answer without a file name says the file did not arrive', async () => {
    for (const json of [async () => ({}), async () => JSON.parse('<p>')]) {
      const time = clock(), added = [], els = {};
      const $ = (id) => (els[id] = els[id] || { textContent: '', value: '', appendChild() {} });
      const s = run('grid-creator.html', ['uploadRefs'], {
        setTimeout: time.setTimeout, fetch: async () => ({ status: 200, ok: true, json }), $,
        addRef: (name) => added.push(name), renderRefs() {}, readIntoMemory: async (f) => f,
        document: { createElement: () => ({ style: {} }) },
      });
      s.uploadRefs([{ name: 'b.jpg' }]);
      await time.run();
      assert.strictEqual(added.length, 0);
      assert.ok($('refHint').textContent.includes('b.jpg: the file did not arrive'), $('refHint').textContent);
    }
  });

  if (failed) { console.log(`\n${failed} failed`); process.exit(1); }
  console.log('\nall passed');
})();

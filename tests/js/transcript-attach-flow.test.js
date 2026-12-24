// transcript-attach-flow.test.js — attaching a photo to a chat message (src/app.js TranscriptPanel + ClawdbotMode)
//
//   node tests/js/transcript-attach-flow.test.js
//   APP_SRC=/path/to/app.js node tests/js/transcript-attach-flow.test.js        # another copy
//
// Mike on his phone, 2026-12-05 (test-dev 16:35-16:37Z): "very slow, doesnt show any processing ... then
// the message disapears with the image still attached if you send another message then theres no image and
// the agent doesnt know whats going on". Measured in the logs and in mobile Chromium:
//   * the photo went up only when Send was pressed, with nothing on screen while it did: the text box
//     emptied at once, the chip stayed, no bubble for ~8 s;
//   * a second line sent in that window went first, without the photo;
//   * the photo message then arrived mid-reply, went to /interject (text only, no image_path), and the
//     comms-brain gateway cannot steer, so it was dropped while the server answered "queued".
// What must hold now:
//   1. attach -> thumbnail on the chip and the upload STARTS at once, with progress on the chip;
//   2. send while it uploads -> text and chip stay, the box is locked, a second send does nothing;
//   3. upload done -> ONE message to the agent with text + image_path; only then the chip clears;
//   4. upload fails -> nothing vanishes and nothing rides along: text and chip stay, Send retries;
//   5. a removed attachment never decorates the next message;
//   6. a message with image_path that arrives mid-reply waits for the reply and goes as its own turn
//      (never /interject); an interjection the server reports delivered:false is sent the same way.
//
// No browser, no deps: TranscriptPanel is cut out of app.js and driven with a fake DOM and a fake XHR;
// ClawdbotMode's _queueAfterRun/_flushAfterRun are sliced out and run with fake timers. On an app.js
// without the change the first case FAILS (no upload until Send).

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { uiModules } = require('./app-harness.js');

const APP = process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js');
const SRC = fs.readFileSync(APP, 'utf8');

let failed = 0;
async function check(name, fn) {
  try { await fn(); console.log('PASS ' + name); }
  catch (e) { failed++; console.log('FAIL ' + name + '\n     ' + (e && e.message)); }
}
const tick = async (n = 6) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };

// ---------- fake DOM ----------
function el(extra = {}) {
  const classes = new Set();
  return Object.assign({
    value: '', textContent: '', readOnly: false, disabled: false, src: '', style: { display: 'none' },
    focus() {}, removeAttribute(a) { if (a === 'src') this.src = ''; },
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
      toggle: (c, on) => { if (on === undefined) on = !classes.has(c); if (on) classes.add(c); else classes.delete(c); },
    },
  }, extra);
}

function loadPanel() {
  const start = SRC.indexOf('window.TranscriptPanel = {');
  const end = SRC.indexOf('window.ActionConsole = {', start);
  if (start < 0 || end < 0) throw new Error('TranscriptPanel block not found in ' + APP);
  const els = {
    'tp-text-input': el(), 'tp-file-preview': el(), 'tp-file-name': el(), 'tp-file-thumb': el(),
    'tp-file-status': el(), 'tp-file-input': el(),
  };
  const sendBtn = el(); const clearBtn = el();
  const xhrs = []; const fetches = []; const sent = [];
  class FakeXHR {
    constructor() { this.upload = {}; xhrs.push(this); }
    open(m, u) { this.method = m; this.url = u; }
    send(body) { this.body = body; }
    progress(l, t) { this.upload.onprogress && this.upload.onprogress({ lengthComputable: true, loaded: l, total: t }); }
    finish(status, obj) { this.status = status; this.responseText = JSON.stringify(obj); this.onload(); }
  }
  class RecordingFormData { constructor() { this.entries = []; } append(n, v, f) { this.entries.push({ n, v, f }); } }
  const sandbox = {
    window: { CONFIG: { serverUrl: '' }, ...uiModules() },
    document: {
      getElementById: (id) => els[id] || null,
      querySelector: (q) => (q.includes('tp-send-btn') ? sendBtn : q.includes('tp-file-clear') ? clearBtn : null),
    },
    URL: { createObjectURL: () => 'blob:local-preview' },
    Blob, FormData: RecordingFormData, XMLHttpRequest: FakeXHR,
    console: { log() {}, warn() {}, error() {} },
    setTimeout, clearTimeout,
    fetch: (url, opts) => { fetches.push({ url, opts }); return Promise.resolve({ ok: true, json: async () => ({}) }); },
  };
  sandbox.window.ModeManager = { clawdbotMode: { sendMessage: (text, opts) => sent.push({ text, opts }) } };
  vm.createContext(sandbox);
  vm.runInContext(SRC.slice(start, end), sandbox, { filename: APP });
  const panel = sandbox.window.TranscriptPanel;
  panel.isVisible = true;
  return { panel, els, sendBtn, clearBtn, xhrs, fetches, sent };
}

function photo(name = 'IMG_1.png') {
  const bytes = new Uint8Array(2048).fill(7);
  return { name, type: 'image/png', size: bytes.length, arrayBuffer: async () => bytes.buffer.slice(0) };
}
const OK = { type: 'image', path: '/app/runtime/uploads/IMG_1__ab.png', url: '/uploads/IMG_1__ab.png',
             url_full: 'https://t.example/uploads/IMG_1__ab.png', original_name: 'IMG_1.png' };

// ---------- ClawdbotMode after-run queue ----------
function sliceMethod(name) {
  const re = new RegExp('\\n\\s+' + name + '\\(([^)]*)\\)\\s*\\{');
  const m = re.exec(SRC);
  if (!m) return null;
  let i = m.index + m[0].length - 1, depth = 0;
  for (; i < SRC.length; i++) {
    const c = SRC[i];
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) break; }
    else if (c === '`' || c === '"' || c === "'") { const q = c; for (i++; i < SRC.length && SRC[i] !== q; i++) if (SRC[i] === '\\') i++; }
    else if (c === '/' && SRC[i + 1] === '/') { while (i < SRC.length && SRC[i] !== '\n') i++; }
  }
  return { args: m[1], body: SRC.slice(m.index + m[0].length, i) };
}
function loadQueue() {
  const q = sliceMethod('_queueAfterRun');
  const f = sliceMethod('_flushAfterRun');
  if (!q || !f) throw new Error('_queueAfterRun/_flushAfterRun not found in app.js');
  const timers = []; let now = 1e6;
  const sandbox = {
    console: { log() {} },
    Date: { now: () => now },
    setTimeout: (fn, ms) => { timers.push({ fn, at: now + ms }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].fn = null; },
    TranscriptPanel: { added: [], addMessage(r, t, o) { this.added.push({ r, t, o }); } },
    ActionConsole: { addEntry() {} },
  };
  vm.createContext(sandbox);
  const cm = vm.runInContext(`({
    sent: [], shown: [], callbacks: { onMessage() {} }, audioQueue: [],
    displayMessage(r, t) { this.shown.push(t); },
    sendMessage(text, opts) { this.sent.push({ text, opts }); },
    _queueAfterRun(${q.args}) {${q.body}},
    _flushAfterRun(${f.args}) {${f.body}},
  })`, sandbox);
  const advance = (ms) => {
    const until = now + ms;
    for (;;) {
      let next = null;
      for (const t of timers) if (t.fn && t.at <= until && (!next || t.at < next.at)) next = t;
      if (!next) break;
      now = next.at; const fn = next.fn; next.fn = null; fn();
    }
    now = until;
  };
  return { cm, advance, panel: sandbox.TranscriptPanel };
}

(async () => {
  await check('attach: thumbnail on the chip and the upload starts at once, with progress', async () => {
    const { panel, els, xhrs, sent } = loadPanel();
    panel._stageFile(photo());
    assert.strictEqual(els['tp-file-thumb'].src, 'blob:local-preview', 'no thumbnail on the chip');
    assert.strictEqual(els['tp-file-preview'].style.display, 'flex');
    await tick();
    assert.strictEqual(xhrs.length, 1, 'upload did not start on attach (it waited for Send)');
    assert.ok(xhrs[0].url.endsWith('/api/upload'));
    xhrs[0].progress(40, 100);
    assert.match(els['tp-file-status'].textContent, /40%/);
    assert.strictEqual(sent.length, 0);
  });

  await check('send while uploading: text + chip stay, box locked, a second send does nothing; then ONE message with the image', async () => {
    const { panel, els, xhrs, sent, sendBtn } = loadPanel();
    panel._stageFile(photo());
    await tick();
    els['tp-text-input'].value = 'Give these to host';
    const p1 = panel.sendText();
    await tick();
    assert.strictEqual(els['tp-text-input'].value, 'Give these to host', 'text vanished while the photo was still uploading');
    assert.strictEqual(els['tp-text-input'].readOnly, true, 'box not locked while sending');
    assert.strictEqual(sendBtn.disabled, true);
    assert.strictEqual(els['tp-file-preview'].style.display, 'flex', 'chip gone before the send');
    await panel.sendText();                       // Mike's second tap / second line
    assert.strictEqual(sent.length, 0, 'a message went out ahead of (or without) the photo');
    assert.strictEqual(xhrs.length, 1, 'a second upload started');
    xhrs[0].finish(200, OK);
    await p1;
    assert.strictEqual(sent.length, 1);
    assert.match(sent[0].text, /^Give these to host\n\[IMAGE SAVED: \/app\/runtime\/uploads\/IMG_1__ab\.png/);
    assert.strictEqual(sent[0].opts.image_path, OK.path, 'the agent did not get image_path');
    assert.strictEqual(sent[0].opts.imageUrl, '/uploads/IMG_1__ab.png', 'bubble should show the server copy');
    assert.strictEqual(els['tp-file-preview'].style.display, 'none', 'chip not cleared after a successful send');
    assert.strictEqual(els['tp-text-input'].value, '');
    assert.strictEqual(els['tp-text-input'].readOnly, false);
    assert.strictEqual(panel._pendingFile, null);
  });

  await check('upload done before Send: the send goes out at once', async () => {
    const { panel, els, xhrs, sent } = loadPanel();
    panel._stageFile(photo());
    await tick();
    xhrs[0].finish(200, OK);
    await tick();
    assert.match(els['tp-file-status'].textContent, /Ready/);
    els['tp-text-input'].value = 'here it is';
    await panel.sendText();
    assert.strictEqual(sent.length, 1);
    assert.strictEqual(sent[0].opts.image_path, OK.path);
    assert.strictEqual(xhrs.length, 1, 'uploaded twice');
  });

  await check('upload fails: text and chip stay with an error, Send retries, nothing rides along', async () => {
    const { panel, els, xhrs, sent } = loadPanel();
    panel._stageFile(photo());
    await tick();
    xhrs[0].finish(500, { error: 'disk full' });
    await tick();
    assert.match(els['tp-file-status'].textContent, /fail/i);
    els['tp-text-input'].value = 'look at this';
    const p = panel.sendText();
    await tick();
    assert.strictEqual(xhrs.length, 2, 'Send did not retry the failed upload');
    xhrs[1].finish(500, { error: 'disk full' });
    await p;
    assert.strictEqual(sent.length, 0, 'sent without the photo');
    assert.strictEqual(els['tp-text-input'].value, 'look at this', 'text vanished on failure');
    assert.strictEqual(els['tp-text-input'].readOnly, false);
    assert.strictEqual(els['tp-file-preview'].style.display, 'flex', 'attachment vanished on failure');
    assert.ok(els['tp-file-status'].classList.contains('error'));
    const p2 = panel.sendText();
    await tick();
    xhrs[2].finish(200, OK);
    await p2;
    assert.strictEqual(sent.length, 1);
    assert.strictEqual(sent[0].opts.image_path, OK.path);
  });

  await check('a removed attachment never decorates the next message', async () => {
    const { panel, els, xhrs, sent } = loadPanel();
    panel._stageFile(photo());
    await tick();
    xhrs[0].finish(200, OK);
    await tick();
    panel.clearFile();
    els['tp-text-input'].value = 'just text';
    await panel.sendText();
    assert.strictEqual(sent.length, 1);
    assert.strictEqual(sent[0].text, 'just text');
    assert.ok(!sent[0].opts.image_path && !sent[0].opts.imageUrl, JSON.stringify(sent[0].opts));
    assert.strictEqual(els['tp-text-input'].value, '');
  });

  await check('mid-reply photo message waits for the reply, then goes as its own turn with image_path', async () => {
    const { cm, advance, panel } = loadQueue();
    cm._fetchAbortController = {};                // a reply is streaming
    cm._queueAfterRun('here is the photo', { image_path: '/app/runtime/uploads/p.png', imageUrl: '/uploads/p.png' });
    assert.strictEqual(panel.added.length, 1, 'not shown when queued');
    assert.strictEqual(panel.added[0].o.imageUrl, '/uploads/p.png');
    advance(5000);
    assert.strictEqual(cm.sent.length, 0, 'sent into the running reply');
    cm._fetchAbortController = null;
    cm.isPlaying = true;                           // reply audio still playing
    advance(1000);
    assert.strictEqual(cm.sent.length, 0, 'sent over the reply audio');
    cm.isPlaying = false;
    advance(400);
    assert.strictEqual(cm.sent.length, 1);
    assert.strictEqual(cm.sent[0].opts.image_path, '/app/runtime/uploads/p.png');
    assert.strictEqual(cm.sent[0].opts.skipDisplay, true, 'would be shown twice');
  });

  await check('sendMessage: image_path mid-reply never goes to /interject; delivered:false is re-sent as a turn', async () => {
    const at = SRC.indexOf('async sendMessage(text, opts = {}) {');
    const body = SRC.slice(at, SRC.indexOf('// Wait for previous send to finish unwinding after abort', at));
    const img = body.indexOf('} else if (opts.image_path) {');
    const ij = body.indexOf("convPath('interject')");
    assert.ok(img > 0 && ij > img, 'no image_path branch ahead of the /interject call');
    assert.ok(/else if \(opts\.image_path\) \{[\s\S]{0,600}?this\._queueAfterRun\(text, opts\);\s*return;/.test(body),
      'image branch does not queue + return');
    assert.ok(/data\.delivered === false\)\s*\{\s*this\._queueAfterRun\(text, \{ \.\.\.opts, skipDisplay: true \}\);/.test(body),
      'delivered:false is not re-sent');
  });

  console.log(failed ? `\n${failed} FAILED` : '\nall attach-flow checks passed');
  process.exit(failed ? 1 : 0);
})();

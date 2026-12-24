// Both callers of /api/conversation/interject must send an undelivered message as the next turn.
// The real `.then` bodies are cut out of src/app.js and run with stand-ins.  node tests/js/<this file>
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const APP = process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js');
const SRC = fs.readFileSync(APP, 'utf8');

function thenBody(source) {
    const at = SRC.indexOf(`source: '${source}' }),`);
    assert.ok(at > 0, `caller ${source} not found`);
    const open = '.then(data => {';
    const start = SRC.indexOf(open, at) + open.length;
    const end = SRC.indexOf('}).catch(() => {', start);
    assert.ok(start > at && end > start, `caller ${source}: no .then body`);
    return SRC.slice(start, end);
}

function run(source, data, { streaming = false } = {}) {
    const queued = [], shown = [], timers = [];
    const cm = {
        _queueAfterRun: (text, opts) => queued.push([text, opts]),
        displayMessage: (role, text) => shown.push([role, text]),
        callbacks: { onMessage: () => {} },
    };
    const self = Object.assign({ _fetchAbortController: streaming ? {} : null }, cm);
    const fn = new Function('data', 'text', 'transcript', 'opts', 'ModeManager', 'ActionConsole',
        'TranscriptPanel', 'window', 'setTimeout', 'console', thenBody(source));
    fn.call(self, data, 'words', 'words', {}, { clawdbotMode: cm }, { addEntry: () => {} },
        { addMessage: (role, text) => shown.push([role, text]) }, {}, (f) => timers.push(f), { log: () => {} });
    return { queued, shown, timers, self };
}

const UNDELIVERED = { ok: true, lane: 'fast_lane', action: 'not_delivered', response: null, delivered: false };
const ANSWERED = { ok: true, lane: 'fast_lane', action: 'fast_lane', response: 'Done.' };

let failed = 0;
function check(name, fn) {
    try { fn(); console.log('ok   ' + name); } catch (e) { failed++; console.log('FAIL ' + name + ': ' + e.message); }
}

for (const source of ['clawdbot-sendMessage', 'voice-handleUserTranscript']) {
    check(`${source}: delivered:false is sent once as the next turn, not shown twice`, () => {
        const r = run(source, UNDELIVERED);
        assert.deepStrictEqual(r.queued, [['words', { skipDisplay: true }]]);
        assert.deepStrictEqual(r.shown, []);
    });
    check(`${source}: a fast answer is shown and nothing is re-sent`, () => {
        const r = run(source, ANSWERED);
        assert.deepStrictEqual(r.queued, []);
        assert.ok(r.shown.some(([role]) => role === 'assistant'));
    });
}
check('voice-handleUserTranscript: waits until its own stream has closed', () => {
    const r = run('voice-handleUserTranscript', UNDELIVERED, { streaming: true });
    assert.deepStrictEqual(r.queued, []);
    r.self._fetchAbortController = null;
    r.timers.shift()();
    assert.strictEqual(r.queued.length, 1);
});

process.exit(failed ? 1 : 0);

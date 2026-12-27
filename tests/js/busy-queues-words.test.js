// A turn that ends with "busy" keeps the words: they are queued and sent again after 5, 15 and 30 seconds.
// Only after that the person is asked to try again. A hang-up while waiting drops what was spoken.
//   node tests/js/busy-queues-words.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const APP = process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js');
const SRC = fs.readFileSync(APP, 'utf8');

function method(name) {
    const re = new RegExp(`\\n {12}${name}\\(([^)\\n]*)\\) \\{\\n`);
    const m = re.exec(SRC);
    assert.ok(m, `method ${name} not found`);
    const from = m.index + m[0].length;
    const end = SRC.indexOf('\n            }', from);
    return { args: m[1].split(',').map((a) => a.trim()).filter(Boolean), body: SRC.slice(from, end) };
}

// the whole "if (data.type === 'error') { ... }" block of the stream reader
function errorBranch() {
    const a = SRC.indexOf("if (data.type === 'error') {");
    assert.ok(a > 0, 'error branch not found');
    let depth = 0;
    for (let i = SRC.indexOf('{', a); i < SRC.length; i++) {
        if (SRC[i] === '{') depth++;
        else if (SRC[i] === '}' && --depth === 0) return SRC.slice(a, i + 1);
    }
    throw new Error('error branch does not close');
}

function world(hungUp) {
    const timers = [], queued = [], notSent = [];
    const env = {
        setTimeout: (f, ms) => timers.push({ f, ms }),
        TranscriptPanel: { markNotSent: (text, why) => notSent.push([text, why]) },
    };
    const self = {
        _waitTicket: (spoken) => () => (spoken && hungUp.value ? 'the call had ended' : null),
        _queueAfterRun: (text, opts) => queued.push({ text, opts }),
    };
    const m = method('_retryBusy');
    const inner = new Function(...Object.keys(env), ...m.args, m.body);
    const retry = (text, opts) => inner.call(self, ...Object.values(env), text, opts);
    return { retry, timers, queued, notSent };
}

// 1: the words wait, then are queued as they were
{
    const hungUp = { value: false };
    const w = world(hungUp);
    assert.strictEqual(w.retry('call the supplier', { spoken: true, imageUrl: 'x.png' }), true);
    assert.deepStrictEqual(w.timers.map((t) => t.ms), [5000]);
    assert.strictEqual(w.queued.length, 0);
    w.timers[0].f();
    assert.deepStrictEqual(w.queued, [{ text: 'call the supplier',
        opts: { spoken: true, imageUrl: 'x.png', _busyCount: 1, skipDisplay: true } }]);
}
// 2: longer waits, and an end after three
{
    const w = world({ value: false });
    assert.strictEqual(w.retry('a', { _busyCount: 1 }), true);
    assert.strictEqual(w.retry('a', { _busyCount: 2 }), true);
    assert.strictEqual(w.retry('a', { _busyCount: 3 }), false);
    assert.deepStrictEqual(w.timers.map((t) => t.ms), [15000, 30000]);
}
// 3: hung up while waiting: spoken words are dropped and shown so, typed words still go
{
    const hungUp = { value: false };
    const w = world(hungUp);
    w.retry('spoken words', { spoken: true });
    w.retry('typed words', {});
    hungUp.value = true;
    w.timers.forEach((t) => t.f());
    assert.deepStrictEqual(w.notSent, [['spoken words', 'not sent, the call had ended']]);
    assert.deepStrictEqual(w.queued.map((q) => q.text), ['typed words']);
}
// 4: the hidden greeting trigger is not queued
{
    const w = world({ value: false });
    assert.strictEqual(w.retry('__session_start__', {}), false);
    assert.strictEqual(w.timers.length, 0);
}
// 5: the stream reader sends again only when the server says nothing was started; otherwise it asks the person
for (const [queuedIt, code, asks, more] of [
    [true, 'busy', 0, { resend: true }], [false, 'busy', 1, { resend: true }], [true, 'budget', 1, {}],
    [true, 'busy', 0, { resend: false, started: false }], [true, 'busy', 0, { resend: false, started: true }],
    [true, 'busy', 0, {}],
]) {
    const said = [], logged = [], asked = [];
    const env = {
        data: { type: 'error', code, ...more }, text: 'call the supplier', opts: { spoken: true }, turn: { over: false },
        window: {}, console: { error: () => {} },
        ActionConsole: { addEntry: (kind, message) => logged.push(message) },
        TranscriptPanel: { removeThinking: () => {} },
        FaceModule: { setMood: () => {} },
        StatusModule: { update: () => {} },
    };
    const self = {
        _voiceActive: false, stt: null, callbacks: {},
        addSystemMessage: (message) => said.push(message),
        _retryBusy: (text, opts) => { asked.push([text, opts.spoken]); return queuedIt; },
    };
    new Function(...Object.keys(env), errorBranch()).call(self, ...Object.values(env));
    const sends = code === 'busy' && more.resend === true;
    assert.strictEqual(asked.length, sends ? 1 : 0, `${code} ${JSON.stringify(more)}: _retryBusy calls`);
    if (code === 'busy' && !sends) {
        const line = more.started ? /check what was already done/i : /try again/i;
        assert.strictEqual(said.filter((s) => line.test(s)).length, 1, `${JSON.stringify(more)}: the honest line`);
    } else {
        assert.strictEqual(said.filter((s) => /try again/i.test(s)).length, asks, `${code} queued=${queuedIt}`);
    }
    // the queued notice stands in the chat too, not only in the action log
    if (queuedIt && sends) assert.ok(said.some((s) => /queued/i.test(s)), 'the chat says queued');
}
// 6: a message sent again says so, so the server logs the words once
assert.ok(SRC.includes('...(opts._busyCount ? { busy_resend: true } : {}),'), 'the resend is marked');
console.log('OK busy-queues-words');

// A message sent while a reply is still coming goes to /api/conversation/interject. What the server could
// not deliver is sent as the next turn, once - and never after a hang-up, an agent change or a session
// reset, even when the server's answer arrives after it.
// The real methods and both real callers are cut out of src/app.js and run with stand-ins and fake timers.
//   node tests/js/interject-not-delivered.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const APP = process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js');
const SRC = fs.readFileSync(APP, 'utf8');

// a method of a class or object written at the file's usual depth: "name(args) {" ... its closing brace
function method(name, after = 0) {
    const re = new RegExp(`\\n {12}(?:async )?${name}\\(([^)\\n]*)\\) \\{\\n`, 'g');
    re.lastIndex = after;
    const m = re.exec(SRC);
    assert.ok(m, `method ${name} not found`);
    const from = m.index + m[0].length;
    const end = SRC.indexOf('\n            }', from);
    return { args: m[1], body: SRC.slice(from, end) };
}

// from the line that takes the ticket to the end of the fetch chain of one caller
function caller(source) {
    const post = SRC.indexOf(`source: '${source}' }),`);
    assert.ok(post > 0, `caller ${source} not found`);
    const ticket = SRC.lastIndexOf('const stillWanted', post);
    const start = ticket > 0 && post - ticket < 800 ? ticket : SRC.lastIndexOf('fetch(', post);
    const tail = SRC.indexOf('}).catch(() => {', post);
    return SRC.slice(start, SRC.indexOf('});', tail + 3) + 3);
}

const timers = [];
const fakeSet = (f) => { timers.push(f); return timers.length; };
const fakeClear = (id) => { if (id) timers[id - 1] = null; };
function runTimers(rounds = 8) {
    for (let r = 0; r < rounds; r++) {
        const due = timers.map((f, i) => [f, i]).filter(([f]) => f);
        for (const [f, i] of due) { if (timers[i]) { timers[i] = null; f(); } }
    }
}
const tick = () => new Promise((resolve) => setImmediate(resolve));
const quiet = { log: () => {}, warn: () => {}, error: () => {} };
const stubs = () => ({
    ActionConsole: { addEntry: () => {} }, TranscriptPanel: { addMessage: () => {} }, console: quiet,
    setTimeout: fakeSet, clearTimeout: fakeClear, convPath: (x) => `/api/conversation/${x}`,
});

function build(names) {
    const env = stubs();
    env.window = {};
    env.fetch = () => new Promise(() => {});
    const make = (m) => new Function(...Object.keys(env), `return function (${m.args}) {${m.body}\n};`)(...Object.values(env));
    const out = {};
    for (const [name, after] of names) out[name] = make(method(name, after));
    return out;
}

function mode() {
    const names = [['_queueAfterRun'], ['_flushAfterRun'], ['_waitTicket'], ['dropWaiting'], ['stopVoiceInput']];
    const cm = Object.assign(build(names), {
        sent: [], config: { serverUrl: '' }, audioQueue: [], callbacks: { onMessage: () => {} },
        displayMessage: () => {}, stopAudio: () => {}, stt: { stop: () => {} },
        _fetchAbortController: { abort: () => {} },        // a reply is in flight
    });
    cm.sendMessage = (text) => cm.sent.push(text);
    return cm;
}

// one of the two callers, with the server's answer held back until answer() is called
async function call(source, cm) {
    let answer;
    const env = stubs();
    env.window = {};
    env.fetch = () => new Promise((resolve) => { answer = (data) => resolve({ json: async () => data }); });
    const self = source === 'clawdbot-sendMessage' ? cm : {
        config: { serverUrl: '' }, _fetchAbortController: cm._fetchAbortController,
        callbacks: { onTranscript: () => {} },
    };
    const names = ['text', 'transcript', 'opts', 'ModeManager', 'cm', ...Object.keys(env)];
    new Function(...names, caller(source))
        .call(self, 'words', 'words', {}, { clawdbotMode: cm }, cm, ...Object.values(env));
    return {
        self,
        answer: async (data) => { answer(data); for (let i = 0; i < 5; i++) await tick(); },
    };
}

const UNDELIVERED = { ok: true, lane: 'fast_lane', action: 'not_delivered', response: null, delivered: false };
const replyEnds = (cm, c) => { cm._fetchAbortController = null; c.self._fetchAbortController = null; runTimers(); };

let failed = 0;
async function check(name, fn) {
    timers.length = 0;
    try { await fn(); console.log('ok   ' + name); } catch (e) { failed++; console.log('FAIL ' + name + ': ' + e.message); }
}

(async () => {
    for (const source of ['clawdbot-sendMessage', 'voice-handleUserTranscript']) {
        await check(`${source}: no hang-up, it goes out once, after the reply`, async () => {
            const cm = mode(), c = await call(source, cm);
            await c.answer(UNDELIVERED);
            runTimers();
            assert.deepStrictEqual(cm.sent, [], 'sent while the reply was still in flight');
            replyEnds(cm, c);
            assert.deepStrictEqual(cm.sent, ['words']);
        });
        await check(`${source}: hang-up after the answer, nothing goes out`, async () => {
            const cm = mode(), c = await call(source, cm);
            await c.answer(UNDELIVERED);
            cm.stopVoiceInput();
            replyEnds(cm, c);
            assert.deepStrictEqual(cm.sent, []);
        });
        await check(`${source}: the answer arrives after the hang-up, nothing goes out`, async () => {
            const cm = mode(), c = await call(source, cm);
            cm.stopVoiceInput();
            await c.answer(UNDELIVERED);
            replyEnds(cm, c);
            assert.deepStrictEqual(cm.sent, []);
        });
    }
    await check('what a hang-up dropped never goes out with a later message', async () => {
        const cm = mode();
        cm._queueAfterRun('old', { skipDisplay: true });
        cm.stopVoiceInput();
        cm._fetchAbortController = null;
        cm._queueAfterRun('new', { skipDisplay: true });
        runTimers();
        assert.deepStrictEqual(cm.sent, ['new']);
    });
    await check('the second caller waits for its own reply, even when the other mode is idle', async () => {
        const cm = mode(), c = await call('voice-handleUserTranscript', cm);
        cm._fetchAbortController = null;
        await c.answer(UNDELIVERED);
        runTimers();
        assert.deepStrictEqual(cm.sent, []);
        replyEnds(cm, c);
        assert.deepStrictEqual(cm.sent, ['words']);
    });
    await check('a typed message without a call is still sent', async () => {
        const cm = mode();
        cm._voiceActive = false;
        const c = await call('clawdbot-sendMessage', cm);
        await c.answer(UNDELIVERED);
        replyEnds(cm, c);
        assert.deepStrictEqual(cm.sent, ['words']);
    });
    await check('a message queued after a hang-up goes out: the drop is not permanent', async () => {
        const cm = mode();
        cm.stopVoiceInput();
        const c = await call('clawdbot-sendMessage', cm);
        await c.answer(UNDELIVERED);
        replyEnds(cm, c);
        assert.deepStrictEqual(cm.sent, ['words']);
    });

    // every other way the agent or the session changes
    function changer(name, profileNow, after = 0) {
        const cm = mode(), env = stubs();
        env.window = { ModeManager: { clawdbotMode: cm }, _activeProfileData: { id: profileNow }, _gatewayState: {} };
        env.ModeManager = env.window.ModeManager;
        env.document = { getElementById: () => null };
        env.fetch = () => new Promise(() => {});
        env.CONFIG = { serverUrl: '' };
        const m = method(name, after);
        const AsyncFunction = (async () => {}).constructor;
        const fn = new AsyncFunction(...Object.keys(env), ...m.args.split(',').filter(Boolean), m.body);
        const self = {
            _profiles: [], addEntry: () => {}, stt: { stop: () => {} }, stopAnalyserAnimation: () => {},
            callbacks: { onDisconnect: () => {} },
        };
        return { cm, run: (...a) => { fn.call(self, ...Object.values(env), ...a).catch(() => {}); } };
    }
    async function queuedThen(change, args = []) {
        change.cm._queueAfterRun('words', { skipDisplay: true });
        change.run(...args);
        change.cm._fetchAbortController = null;
        runTimers();
        return change.cm.sent;
    }
    await check('another agent is chosen: what waits is dropped', async () => {
        assert.deepStrictEqual(await queuedThen(changer('switchAgent', 'one'), ['two']), []);
    });
    await check('the same agent is applied again: what waits still goes', async () => {
        assert.deepStrictEqual(await queuedThen(changer('switchAgent', 'one'), ['one']), ['words']);
    });
    await check('session reset: what waits is dropped', async () => {
        assert.deepStrictEqual(await queuedThen(changer('resetSession', 'one')), []);
    });
    await check('the other call class hangs up: what waits is dropped', async () => {
        const at = SRC.indexOf('class VoiceConversation {');
        assert.deepStrictEqual(await queuedThen(changer('disconnect', 'one', at)), []);
    });

    process.exit(failed ? 1 : 0);
})();

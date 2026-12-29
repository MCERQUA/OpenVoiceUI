// A message sent while a reply is still coming goes to /api/conversation/interject. What the server could
// not deliver is sent as the next turn, once. A hang-up drops what was SPOKEN (typed words and pictures
// still go); a change of agent or session that worked drops everything that waits, and nothing waiting is
// sent while that change runs. Whatever is dropped is marked at that message in the transcript.
// The real methods, both real callers and all four switch/reset paths are run with stand-ins and fake timers.
//   node tests/js/interject-not-delivered.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { uiModules } = require('./app-harness.js');

const APP = process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js');
const SRC = fs.readFileSync(APP, 'utf8');
const UI = path.join(path.dirname(APP), 'ui');

// a method of a class or object written at the file's usual depth: "name(args) {" ... its closing brace
function method(name, after = 0) {
    const re = new RegExp(`\\n {12}(?:async )?${name}\\(([^)\\n]*)\\) \\{\\n`, 'g');
    re.lastIndex = after;
    const m = re.exec(SRC);
    assert.ok(m, `method ${name} not found`);
    const from = m.index + m[0].length;
    const end = SRC.indexOf('\n            }', from);
    return { args: m[1], body: SRC.slice(from, end), async: m[0].includes('async ') };
}

function between(start, stop) {
    const a = SRC.indexOf(start);
    assert.ok(a >= 0, `not found: ${start}`);
    const b = SRC.indexOf(stop, a);
    assert.ok(b > a, `not found: ${stop}`);
    return SRC.slice(a, b);
}

// from the line that takes the ticket to the end of the fetch chain of one caller
function caller(source) {
    const post = SRC.indexOf(`source: '${source}' }),`);
    assert.ok(post > 0, `caller ${source} not found`);
    const start = SRC.lastIndexOf('const droppedSince', post);
    assert.ok(start > 0 && post - start < 800, `caller ${source} takes no ticket`);
    const tail = SRC.indexOf('}).catch(() => {', post);
    return SRC.slice(start, SRC.indexOf('});', tail + 3) + 3);
}

const timers = [];
const fakeSet = (f) => { timers.push(f); return timers.length; };
const fakeClear = (id) => { if (id) timers[id - 1] = null; };
function runTimers(rounds = 12) {
    for (let r = 0; r < rounds; r++) {
        const due = timers.map((f, i) => [f, i]).filter(([f]) => f);
        for (const [, i] of due) { const f = timers[i]; if (f) { timers[i] = null; f(); } }
    }
}
const tick = () => new Promise((resolve) => setImmediate(resolve));
const settle = async () => { for (let i = 0; i < 10; i++) await tick(); };
const quiet = { log: () => {}, warn: () => {}, error: () => {} };
const node = () => ({ className: '', innerHTML: '', textContent: '', children: [], appendChild(n) { this.children.push(n); } });
const AsyncFunction = (async () => {}).constructor;

function make(name, env, after = 0) {
    const m = method(name, after);
    const Kind = m.async ? AsyncFunction : Function;
    const inner = new Kind(...Object.keys(env), ...m.args.split(',').map((a) => a.trim()).filter(Boolean), m.body);
    return function (...args) {
        const count = m.args.split(',').filter((a) => a.trim()).length;
        args.length = count;
        return inner.call(this, ...Object.values(env), ...args);
    };
}

// the real transcript panel methods over a minimal page
function transcript() {
    const env = { document: { createElement: node }, console: quiet, window: uiModules() };
    const at = SRC.indexOf('window.TranscriptPanel');
    const panel = { messages: node(), userName: 'me', agentName: 'agent', isVisible: true, removeThinking: () => {} };
    panel.addMessage = make('addMessage', env, at > 0 ? at : 0);
    panel.markNotSent = make('markNotSent', env);
    return panel;
}
// [words, mark or null] for every message of the person
const shown = (panel) => panel.messages.children
    .filter((m) => m._said)
    .map((m) => [m._said, m.children.map((c) => c.textContent).join('|') || null]);
const marks = (panel) => Object.fromEntries(shown(panel));

const HUNG_UP = 'not sent, the call had ended';
const AGENT = 'not sent, the agent was changed';
const RESET = 'not sent, the session was reset';

function mode() {
    const panel = transcript();
    const env = {
        ActionConsole: { addEntry: () => {} }, TranscriptPanel: panel, console: quiet,
        setTimeout: fakeSet, clearTimeout: fakeClear, convPath: (x) => `/api/conversation/${x}`,
        window: { _activeProfileData: { id: 'one' }, _gatewayState: {} }, fetch: () => new Promise(() => {}),
    };
    const cm = {};
    env.window.ModeManager = { clawdbotMode: cm };
    env.ModeManager = env.window.ModeManager;
    Object.assign(cm, {
        sent: [], sentOpts: [], panel, env, config: { serverUrl: '' }, audioQueue: [], _heldSpeech: [],
        callbacks: { onMessage: () => {} }, displayMessage: () => {}, stopAudio: () => {}, _unlockAudio: () => {},
        stt: { stop: () => {}, resetProcessing: () => {}, _micMuted: false },
        _openMic: () => {}, _wakeAgain: () => {},          // who gets the microphone after a call: listen-mode.test.js
        _voiceActive: true,                                // in a call
        _fetchAbortController: { abort: () => {} },        // a reply is in flight
        _holdSpeechEnabled: () => false,
        _hearsWhileThinking: () => true,
    });
    for (const name of ['_queueAfterRun', '_flushAfterRun', '_waitTicket', 'dropWaiting', 'changeTarget',
        '_flushHeldSpeech', 'stopVoiceInput']) cm[name] = make(name, env);
    // the real start of sendMessage (what it does before looking at the reply in flight), then "sent"
    const head = method('sendMessage').body.split('// ── Interrupt vs Steer')[0];
    const send = new Function(...Object.keys(env), 'text', 'opts', `${head}\nthis.sent.push(text); this.sentOpts.push(opts);`);
    cm.sendMessage = function (text, opts = {}) { send.call(this, ...Object.values(env), text, opts); };
    return cm;
}

// one of the two callers, with the server's answer held back until answer() is called
async function call(source, cm, opts = {}) {
    let answer;
    const env = { ...cm.env, fetch: () => new Promise((resolve) => { answer = (data) => resolve({ json: async () => data }); }) };
    const self = source === 'clawdbot-sendMessage' ? cm : {
        config: { serverUrl: '' }, _fetchAbortController: cm._fetchAbortController,
        callbacks: { onTranscript: () => {} },
    };
    const names = ['text', 'transcript', 'opts', 'cm', ...Object.keys(env)];
    new Function(...names, caller(source)).call(self, 'words', 'words', opts, cm, ...Object.values(env));
    cm.panel.addMessage('user', 'words');
    return { self, answer: async (data) => { answer(data); await settle(); } };
}

const UNDELIVERED = { ok: true, lane: 'fast_lane', action: 'not_delivered', response: null, delivered: false };
const replyEnds = (cm, c) => { cm._fetchAbortController = null; if (c) c.self._fetchAbortController = null; runTimers(); };

let failed = 0;
async function check(name, fn) {
    timers.length = 0;
    try { await fn(); console.log('ok   ' + name); } catch (e) { failed++; console.log('FAIL ' + name + ': ' + e.message); }
}

// the four ways the agent or the session is changed, each with its server answer held back
function server() {
    const s = {};
    s.fetch = () => new Promise((resolve) => { s.answer = async (ok) => {
        resolve({ ok, status: ok ? 200 : 500, json: async () => (ok ? { ok: true, old: 'a', new: 'b' } : { ok: false, error: 'no' }) });
        await settle();
    }; });
    return s;
}
function moduleClass(file, name, env) {
    const code = fs.readFileSync(path.join(UI, file), 'utf8')
        .replace(/^import .*$/gm, '').replace(/^export default .*$/gm, '').replace(/^export /gm, '');
    return new Function(...Object.keys(env), `${code}\nreturn ${name};`)(...Object.values(env));
}
function moduleEnv(cm, s) {
    return {
        window: cm.env.window, fetch: s.fetch, console: quiet, eventBus: { emit: () => {}, on: () => {} },
        setTimeout: () => 0, document: { getElementById: () => null },
    };
}
const PATHS = {
    'agent select': [AGENT, (cm, s, agent = 'two') => {
        const env = { ...cm.env, fetch: s.fetch, document: { getElementById: () => null }, CONFIG: { serverUrl: '' } };
        env.window.applyProfile = () => {};
        make('switchAgent', env).call({ _profiles: [], _updateDeleteBtn: () => {} }, agent);
    }],
    'profile cards': [AGENT, (cm, s, agent = 'two') => {
        const Cls = moduleClass('ProfileSwitcher.js', 'ProfileSwitcher', moduleEnv(cm, s));
        new Cls()._activate(agent);
    }],
    'action console reset': [RESET, (cm, s) => {
        const env = { ...cm.env, fetch: s.fetch, CONFIG: { serverUrl: '' } };
        make('resetSession', env).call({ addEntry: () => {} });
    }],
    'session control reset': [RESET, (cm, s) => {
        const Cls = moduleClass('SessionControl.js', 'SessionControl', moduleEnv(cm, s));
        new Cls()._executeReset();
    }],
};

// typed, spoken and held words waiting
function waiting() {
    const cm = mode();
    cm._queueAfterRun('typed', {});
    cm.panel.addMessage('user', 'spoken');
    cm._queueAfterRun('spoken', { skipDisplay: true, spoken: true });
    cm.panel.addMessage('user', 'held');
    cm._heldSpeech = ['held'];
    return cm;
}
// while the change runs the reply ends, held speech gets its turn and something new is typed
function meanwhile(cm) {
    cm._fetchAbortController = null;
    runTimers();
    cm._flushHeldSpeech();
    cm.sendMessage('during');
    runTimers();
}

(async () => {
    for (const source of ['clawdbot-sendMessage', 'voice-handleUserTranscript']) {
        const spoken = source === 'clawdbot-sendMessage' ? { skipDisplay: true, spoken: true } : {};
        await check(`${source}: no hang-up, it goes out once, after the reply`, async () => {
            const cm = mode(), c = await call(source, cm, spoken);
            await c.answer(UNDELIVERED);
            runTimers();
            assert.deepStrictEqual(cm.sent, [], 'sent while the reply was still in flight');
            replyEnds(cm, c);
            assert.deepStrictEqual(cm.sent, ['words']);
            assert.strictEqual(marks(cm.panel).words, null);
        });
        await check(`${source}: spoken, hang-up after the answer: dropped and marked`, async () => {
            const cm = mode(), c = await call(source, cm, spoken);
            await c.answer(UNDELIVERED);
            cm.stopVoiceInput();
            replyEnds(cm, c);
            assert.deepStrictEqual(cm.sent, []);
            assert.strictEqual(marks(cm.panel).words, HUNG_UP);
        });
        await check(`${source}: spoken, the answer arrives after the hang-up: dropped and marked`, async () => {
            const cm = mode(), c = await call(source, cm, spoken);
            cm.stopVoiceInput();
            await c.answer(UNDELIVERED);
            replyEnds(cm, c);
            assert.deepStrictEqual(cm.sent, []);
            assert.strictEqual(marks(cm.panel).words, HUNG_UP);
        });
    }
    for (const when of ['after', 'before']) {
        await check(`typed, the answer arrives ${when === 'after' ? 'before' : 'after'} the hang-up: still sent, no mark`, async () => {
            const cm = mode(), c = await call('clawdbot-sendMessage', cm);
            if (when === 'before') cm.stopVoiceInput();
            await c.answer(UNDELIVERED);
            if (when === 'after') cm.stopVoiceInput();
            replyEnds(cm, c);
            assert.deepStrictEqual(cm.sent, ['words']);
            assert.strictEqual(marks(cm.panel).words, null);
        });
    }
    await check('hang-up: typed words and pictures that wait still go, spoken and held ones do not', async () => {
        const cm = waiting();
        cm._queueAfterRun('picture', { image_path: '/x.png' });
        cm.stopVoiceInput();
        replyEnds(cm);
        assert.deepStrictEqual(cm.sent, ['typed', 'picture']);
        assert.deepStrictEqual(marks(cm.panel), { typed: null, spoken: HUNG_UP, held: HUNG_UP, picture: null });
    });
    await check('no call was on: stopping the voice input drops nothing', async () => {
        const cm = mode();
        cm._voiceActive = false;
        cm._queueAfterRun('push to talk', { spoken: true });
        cm.stopVoiceInput();
        replyEnds(cm);
        assert.deepStrictEqual(cm.sent, ['push to talk']);
    });
    await check('what a hang-up dropped never goes out with a later message', async () => {
        const cm = mode();
        cm._queueAfterRun('old', { spoken: true });
        cm.stopVoiceInput();
        cm._queueAfterRun('new', {});
        replyEnds(cm);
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
        assert.strictEqual(cm.sentOpts[0].spoken, true, 'not marked as speech');
    });
    await check('the other call class hangs up: only speech is dropped', async () => {
        const cm = mode();
        cm._queueAfterRun('typed', {});
        cm._queueAfterRun('spoken', { spoken: true });
        const at = SRC.indexOf('class VoiceConversation {');
        make('disconnect', cm.env, at).call({ stt: { stop: () => {} }, stopAnalyserAnimation: () => {}, callbacks: { onDisconnect: () => {} } });
        replyEnds(cm);
        assert.deepStrictEqual(cm.sent, ['typed']);
    });

    await check('the mark sits at its own message, not at the newest one', async () => {
        const panel = transcript();
        panel.addMessage('user', 'first');
        panel.addMessage('user', 'second');
        panel.markNotSent('first', HUNG_UP);
        assert.deepStrictEqual(shown(panel), [['first', HUNG_UP], ['second', null]]);
    });
    await check('speech shown in pieces and sent as one is marked, without a second copy', async () => {
        const panel = transcript();
        panel.addMessage('user', 'one two');
        panel.addMessage('user', 'three');
        panel.markNotSent('one two three', HUNG_UP);
        assert.deepStrictEqual(shown(panel), [['one two', null], ['three', HUNG_UP]]);
        assert.strictEqual(panel.messages.children.length, 2, 'written a second time');
    });
    await check('the same words dropped twice are marked at both messages', async () => {
        const panel = transcript();
        panel.addMessage('user', 'yes');
        panel.addMessage('user', 'yes');
        panel.markNotSent('yes', HUNG_UP);
        panel.markNotSent('yes', HUNG_UP);
        assert.deepStrictEqual(shown(panel), [['yes', HUNG_UP], ['yes', HUNG_UP]]);
    });
    await check('a message that is not on screen is written there with its mark', async () => {
        const panel = transcript();
        panel.addMessage('user', 'other');
        panel.markNotSent('gone', RESET);
        assert.deepStrictEqual(shown(panel), [['other', null], ['gone', RESET]]);
    });

    // every place where speech enters sendMessage says so
    const heard = (fn) => { const cm = mode(), got = []; cm.sendMessage = (t, o) => got.push([t, !!o?.spoken]); fn(cm); return got; };
    await check('speech is marked: the call listener', async () => {
        const body = between('this.stt.onResult = (transcript) => {', '\n                };').split('\n').slice(1).join('\n');
        assert.deepStrictEqual(heard((cm) => {
            cm._heard = { text: 'hello', shown: true };   // the words stand on the screen already
            new Function('transcript', 'console', 'ActionConsole', body).call(cm, 'hello', quiet, cm.env.ActionConsole);
        }), [['hello', true]]);
    });
    await check('speech is marked: held speech', async () => {
        assert.deepStrictEqual(heard((cm) => {
            cm._fetchAbortController = null; cm._heldSpeech = ['hello']; cm._flushHeldSpeech();
        }), [['hello', true]]);
    });
    for (const holding of [true, false]) {
        await check(`speech is marked: push to talk (button ${holding ? 'held again' : 'released'})`, async () => {
            assert.deepStrictEqual(heard((cm) => {
                const stt = { _pttHolding: holding, stop: () => {}, resetProcessing: () => {}, pttMute: () => {} };
                make('_endStandalone', { ...cm.env, clearTimeout: () => {} })
                    .call({ _standalone: {}, pttMode: false }, stt, 'hello');
            }), [['hello', true]]);
        });
    }

    for (const [name, [mark, change]] of Object.entries(PATHS)) {
        await check(`${name}: nothing goes while it runs; when it worked all is dropped and marked`, async () => {
            const cm = waiting(), s = server();
            change(cm, s);
            meanwhile(cm);
            assert.deepStrictEqual(cm.sent, [], 'sent before the answer');
            await s.answer(true);
            runTimers();
            assert.deepStrictEqual(cm.sent, []);
            assert.deepStrictEqual(marks(cm.panel), { typed: mark, spoken: mark, held: mark, during: mark });
        });
        await check(`${name}: when it failed all of it still goes, to the agent as it was`, async () => {
            const cm = waiting(), s = server();
            change(cm, s);
            meanwhile(cm);
            await s.answer(false);
            runTimers();
            assert.deepStrictEqual([...cm.sent].sort(), ['during', 'held', 'spoken', 'typed']);
            assert.ok(Object.values(marks(cm.panel)).every((m) => m === null), 'marked although sent');
            assert.strictEqual(cm.env.window._gatewayState.gateway_agent_id, undefined, 'routing changed');
        });
        for (const [kind, opts] of [['typed', {}], ['spoken', { skipDisplay: true, spoken: true }]]) {
            await check(`${name}: a late answer for ${kind} words is not sent, and marked`, async () => {
                const cm = mode(), c = await call('clawdbot-sendMessage', cm, opts), s = server();
                change(cm, s);
                await s.answer(true);
                await c.answer(UNDELIVERED);
                replyEnds(cm, c);
                assert.deepStrictEqual(cm.sent, []);
                assert.strictEqual(marks(cm.panel).words, mark);
            });
        }
    }
    for (const name of ['agent select', 'profile cards']) {
        await check(`${name}: the same agent applied again drops nothing`, async () => {
            const cm = waiting(), s = server();
            PATHS[name][1](cm, s, 'one');
            await s.answer(true);
            replyEnds(cm);
            assert.ok(cm.sent.includes('typed') && cm.sent.includes('spoken'), cm.sent.join());
        });
    }
    await check('switched by one path and back by the other: that is a change too', async () => {
        const cm = mode(), s = server();
        PATHS['profile cards'][1](cm, s, 'two');
        await s.answer(true);
        cm._queueAfterRun('for two', {});
        PATHS['agent select'][1](cm, s, 'one');
        await s.answer(true);
        replyEnds(cm);
        assert.deepStrictEqual(cm.sent, []);
    });
    await check('the change request itself fails (network): waiting words are released', async () => {
        const cm = waiting();
        await cm.changeTarget('x', async () => { throw new Error('offline'); }).catch(() => {});
        replyEnds(cm);
        assert.ok(cm.sent.includes('typed'), cm.sent.join());
    });

    // the retry after a lost connection waits too
    function retry(cm, opts) {
        const code = between('const retryDropped', '}, delay);') + '}, delay);';
        const env = { ...cm.env, FaceModule: { setMood: () => {} }, StatusModule: { update: () => {} } };
        cm.panel.addMessage('user', 'again');
        new Function(...Object.keys(env), 'opts', 'text', 'retryCount', 'delay', code)
            .call(cm, ...Object.values(env), opts, 'again', 0, 1);
        cm._fetchAbortController = null;
    }
    await check('retry with nothing changed: sent', async () => {
        const cm = mode(); retry(cm, {}); runTimers();
        assert.deepStrictEqual(cm.sent, ['again']);
    });
    await check('retry after an agent change: not sent, marked', async () => {
        const cm = mode(); retry(cm, {});
        await cm.changeTarget('the agent was changed', async () => true);
        runTimers();
        assert.deepStrictEqual(cm.sent, []);
        assert.strictEqual(marks(cm.panel).again, AGENT);
    });
    await check('retry of speech after a hang-up: not sent, marked', async () => {
        const cm = mode(); retry(cm, { spoken: true }); cm.stopVoiceInput(); runTimers();
        assert.deepStrictEqual(cm.sent, []);
        assert.strictEqual(marks(cm.panel).again, HUNG_UP);
    });

    process.exit(failed ? 1 : 0);
})();

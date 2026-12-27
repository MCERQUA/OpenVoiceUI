// push-to-talk-off.test.js: switching push-to-talk off opens the microphone only where somebody expects it
//
//   node tests/js/push-to-talk-off.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/push-to-talk-off.test.js      (an older copy: it must fail there)
//
// Without a call the browser's own recogniser began to listen when push-to-talk was switched off: into the room, and
// against the wake word. Now it listens afterwards in a call and in listen mode, and nowhere else.
'use strict';
const assert = require('assert');
const { check, finish } = require('./app-harness.js');
const { room } = require('./voice-room.js');

const start = ({ voice = 1, ...opts } = {}) => {
    const r = room(opts);
    r.answers(['Good morning. What can I do for you?', voice], ['Okay.', 0.5]);
    return r;
};
const tap = async (r) => { r.w.PTTButton._toggleMode(); await r.app.advance(500); };      // a short tap on the button
const wake = async (r) => { await r.w.toggleWakeWord(); await r.app.advance(500); };
const end = async (r) => { await r.app.tapTalk(); await r.app.advance(1000); };
const open = (r) => r.recognizers.filter((x) => x.on && !x.shut)
    .map((x) => (x === r.w.wakeDetector.recognition ? 'wake word' : 'call')).join(' and ') || 'nobody';

check('without a call: the microphone stays shut, and the next tap on Talk starts a call', async () => {
    const before = {
        'a fresh page': async () => {},
        'after a call': async (r) => { await r.call(3000); await end(r); },
        'after a message by holding': async (r) => { await tap(r); await r.hold('send it to bob'); await r.app.advance(8000); await tap(r); },
    };
    for (const [name, act] of Object.entries(before)) {
        const r = start();
        await act(r);
        await tap(r);
        await tap(r);
        await r.app.advance(1000);
        assert.strictEqual(open(r), 'nobody', name);
        const n = r.app.sent().length;
        r.says('what is on the list');
        await r.app.advance(4000);
        assert.strictEqual(r.app.sent().length, n, `${name}: sent from the room`);
        await r.call(3000);
        assert.ok(r.cm._voiceActive, `${name}: Talk started no call`);
        assert.ok(await r.alive(), name);
    }
});

check('the wake word was on: it listens again afterwards, alone', async () => {
    const r = start();
    await wake(r);
    assert.strictEqual(open(r), 'wake word');
    await tap(r);
    assert.strictEqual(open(r), 'nobody');
    await tap(r);
    assert.strictEqual(open(r), 'wake word');
});

check('in a call it hears him again, whether push-to-talk was switched on before the call or in it', async () => {
    for (const when of ['before', 'in']) {
        const r = start();
        if (when === 'before') await tap(r);
        await r.call(3000);
        if (when === 'in') await tap(r);
        assert.strictEqual(open(r), 'nobody', when);
        await tap(r);
        assert.strictEqual(open(r), 'call', when);
        assert.ok(await r.alive(), when);
        await end(r);
        assert.strictEqual(open(r), 'nobody', `${when}, after the call`);
        assert.strictEqual(r.recognizers.length, 2);
    }
});

check('the same with a speech provider that refuses to start while it is muted; without a call it is not started', async () => {
    const r = start();
    r.cm.stt = { isListening: false, _micMuted: false, starts: 0,
        async start() { if (this._micMuted) return false; this.starts++; return (this.isListening = true); },
        stop() { this.isListening = this._micMuted = false; }, mute() {}, resume() {}, resetProcessing() {},
        pttMute() { this._micMuted = true; }, pttUnmute() { this._micMuted = false; } };
    await tap(r);
    await tap(r);
    assert.strictEqual(r.cm.stt.starts, 0, 'without a call');
    await tap(r);
    await r.call(3000);
    assert.strictEqual(r.cm.stt.starts, 0, 'muted');
    await tap(r);
    assert.strictEqual(r.cm.stt.starts, 1, 'the call does not listen');
});

check('the wake word was on, then push-to-talk, then a call: the call has the microphone alone, the wake word after it', async () => {
    const r = start();
    await wake(r);
    await tap(r);
    await r.call(3000);
    await tap(r);
    assert.strictEqual(open(r), 'call');
    assert.ok(await r.alive());
    await end(r);
    assert.strictEqual(open(r), 'wake word');
});

check('the call ends while push-to-talk is on: the wake word waits until it is switched off', async () => {
    const r = start();
    await wake(r);
    await r.call(3000);
    await tap(r);
    await end(r);
    assert.strictEqual(open(r), 'nobody');
    await r.hold('send it to bob');
    await r.app.advance(8000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob']);
    await tap(r);
    assert.strictEqual(open(r), 'wake word');
});

check('the wake word listens already (a goodbye switches it on): it goes on listening', async () => {
    const r = start();
    await wake(r);
    await tap(r);
    await r.w.wakeDetector.start();
    await tap(r);
    r.w.wakeDetector.recognition.leave(10, false);      // its own loop: it ends and begins again
    await r.app.advance(1000);
    assert.strictEqual(open(r), 'wake word');
});

check('switched off while the voice sounds: shut until the voice is over', async () => {
    for (const when of ['before', 'in']) {
        const r = start({ voice: 6 });
        if (when === 'before') await tap(r);
        await r.call(1500);
        if (when === 'in') await tap(r);
        await tap(r);
        assert.strictEqual(r.voice, 1);
        assert.strictEqual(open(r), 'nobody', when);
        await r.app.advance(6000);
        assert.ok(await r.alive(), when);
    }
});

check('listen mode was chosen while push-to-talk was on: switched off, it writes down, and shuts with the mode', async () => {
    for (const first of ['listen mode', 'a call']) {
        const r = start(), heard = [];
        r.w.ListenPanel.addFinal = (text) => heard.push(text);
        if (first === 'a call') { await r.call(3000); await end(r); }
        await tap(r);
        const handler = r.stt.onResult;
        r.w.ModeSelector.select('listen');
        r.w.ModeSelector.select('listen');
        await r.app.advance(500);
        await tap(r);
        r.says('what is on the list');
        await r.app.advance(4000);
        assert.deepStrictEqual(heard, ['what is on the list']);
        assert.deepStrictEqual(r.app.sent(), []);
        r.w.ModeSelector.select('normal');
        await r.app.advance(1000);
        assert.strictEqual(open(r), 'nobody', `first ${first}`);
        assert.strictEqual(r.stt.onResult, handler);
        await r.call(3000);
        assert.ok(await r.alive(), `the call after it, first ${first}`);
    }
});

check('he hangs up before the browser has given the microphone: it does not stay open', async () => {
    const r = start();
    await tap(r);
    await r.call(3000);
    let given = 0;
    r.w.navigator.mediaDevices.getUserMedia = () => new Promise((ok) => r.later(() => { given++; ok({ getTracks: () => [{ stop() { given--; } }] }); }, 1000));
    r.w.PTTButton._toggleMode();
    await r.app.advance(300);
    await end(r);
    await r.app.advance(2000);
    assert.strictEqual(open(r), 'nobody');
    assert.strictEqual(given, 0, 'the microphone was not given back');
});

check('the recogniser is still stopping (after a hold, after the end of a call): the call hears him all the same', async () => {
    const r = start({ stopLag: 700 });
    await tap(r);
    await r.call(3000);
    await r.hold('send it to bob');
    r.w.PTTButton._toggleMode();
    await r.app.advance(5000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob']);
    assert.ok(await r.alive(), 'after a hold');
    await r.app.advance(4000);
    assert.strictEqual(open(r), 'call');
    await r.app.tapTalk();          // End, and at once Talk again
    await r.call(3000);
    assert.ok(r.cm._voiceActive, 'the new call has ended by itself');
    assert.ok(await r.alive(), 'in the next call');
    assert.deepStrictEqual(r.app.cards(), []);
});

finish();

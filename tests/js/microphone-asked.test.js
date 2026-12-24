// microphone-asked.test.js: what he does while the browser still asks for the microphone counts
//
//   node tests/js/microphone-asked.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/microphone-asked.test.js      (an older copy: it must fail there)
//
// The browser asks "Allow the microphone?" and waits for him. Meanwhile he may end the call, begin another one, or tap
// something else. Afterwards the one thing he wanted last has the microphone, and nothing else keeps it open.
'use strict';
const assert = require('assert');
const { cut, check, finish } = require('./app-harness.js');
const { room } = require('./voice-room.js');

const PANEL = `<div id="listen-panel"></div><div id="listen-transcript"></div><span id="listen-word-count"></span>
<button id="listen-save-btn"></button><button id="listen-send-btn"></button><button id="listen-talk-btn"></button>`;
// r.lines: how many microphone lines the page keeps open. r.asked(): how often it is asking him now
const start = () => {
    const r = room({ html: PANEL, pieces: (run) => run(cut('        window.ListenPanel = {', '        // ===== PUSH-TO-TALK BUTTON =====')) });
    const waiting = [];
    r.lines = 0;
    r.asked = () => waiting.length;
    r.w.navigator.mediaDevices.getUserMedia = () => new Promise((ok, no) => waiting.push((allow) => {
        if (!allow) return no(Object.assign(new Error('no'), { name: 'NotAllowedError' }));
        const track = { live: true, stop() { if (track.live) { track.live = false; r.lines--; } } };
        r.lines++;
        ok({ getTracks: () => [track] });
    }));
    r.allows = async (yes = true) => { waiting.splice(0).forEach((f) => f(yes)); await r.app.advance(3000); };
    r.answers(['Good morning. What can I do for you?', 1], ['Okay.', 0.5]);
    return r;
};
const talk = async (r, ms = 2300) => { await r.app.tapTalk(); await r.app.advance(ms); };      // two quick taps are one
const mode = async (r, name, ms = 900) => { r.w.ModeSelector.select(name); await r.app.advance(ms); };
const wake = async (r) => { r.w.toggleWakeWord(); await r.app.advance(500); };
const tap = async (r) => { r.w.PTTButton._toggleMode(); await r.app.advance(500); };            // a short tap on push-to-talk
const open = (r) => r.recognizers.filter((x) => x.on && !x.shut)
    .map((x) => (x === r.w.wakeDetector.recognition ? 'wake word' : 'shared')).join(' and ') || 'nobody';
const writes = async (r) => { r.says('two by four'); await r.app.advance(4000); return r.app.doc.getElementById('listen-transcript').textContent; };

check('Talk, and End while the browser asks: allowed afterwards, nothing stays open', async () => {
    const r = start();
    await talk(r);
    await talk(r);
    await r.allows();
    assert.deepStrictEqual([r.cm._voiceActive, open(r), r.lines], [false, 'nobody', 0]);
});

check('Talk, End, Talk while it asks: the call hears him, and with its end the microphone is given back', async () => {
    const r = start();
    await talk(r);
    await talk(r);
    await talk(r);
    await r.allows();
    assert.deepStrictEqual([r.cm._voiceActive, open(r), r.lines], [true, 'shared', 1]);
    assert.ok(await r.alive());
    await r.app.advance(3000);
    await talk(r);
    assert.deepStrictEqual([r.cm._voiceActive, open(r), r.lines], [false, 'nobody', 0]);
});

check('Talk, End, then Listen mode while it asks: it writes, and with it the microphone is given back', async () => {
    const r = start();
    await talk(r);
    await talk(r);
    await mode(r, 'listen');
    await r.allows();
    assert.strictEqual(await writes(r), 'two by four');
    assert.deepStrictEqual([open(r), r.lines], ['shared', 1]);
    await mode(r, 'normal');
    assert.deepStrictEqual([open(r), r.lines], ['nobody', 0]);
});

check('Listen mode, left, and chosen again while it asks: one line; left again: none', async () => {
    const r = start();
    await mode(r, 'listen');
    await mode(r, 'normal');
    await mode(r, 'listen');
    await r.allows();
    assert.strictEqual(await writes(r), 'two by four');
    await mode(r, 'normal');
    assert.deepStrictEqual([open(r), r.lines], ['nobody', 0]);
});

check('the wake word, then Talk while it asks: the call hears him, and the wake word listens after it', async () => {
    const r = start();
    await wake(r);
    assert.strictEqual(r.asked(), 1);
    await talk(r);
    await r.allows();
    assert.strictEqual(open(r), 'shared');
    assert.ok(await r.alive());
    await r.app.advance(3000);
    await talk(r);
    assert.deepStrictEqual([open(r), r.lines, r.app.cards()], ['wake word', 0, []]);
});

check('the wake word, then Listen mode or push-to-talk while it asks: the same', async () => {
    const listen = start();
    await wake(listen);
    await mode(listen, 'listen');
    await listen.allows();
    assert.strictEqual(await writes(listen), 'two by four');
    await mode(listen, 'normal');
    assert.deepStrictEqual([open(listen), listen.lines, listen.app.cards()], ['wake word', 0, []]);

    const ptt = start();
    await wake(ptt);
    await tap(ptt);
    await ptt.allows();
    assert.strictEqual(open(ptt), 'nobody');
    await tap(ptt);
    await ptt.allows();
    assert.deepStrictEqual([open(ptt), ptt.lines, ptt.app.cards()], ['wake word', 0, []]);
});

check('the wake word, a call that ends again, all while it asks: the wake word listens', async () => {
    const r = start();
    await wake(r);
    await talk(r);
    await talk(r);
    await r.allows();
    assert.deepStrictEqual([r.cm._voiceActive, open(r), r.lines, r.app.cards()], [false, 'wake word', 0, []]);
});

check('the wake word, then Talk, and he does not allow it: one card, and it is about the call', async () => {
    const r = start();
    await wake(r);
    await talk(r);
    await r.allows(false);
    assert.deepStrictEqual([r.cm._voiceActive, open(r), r.w.wakeDetector.isListening, r.asked()], [false, 'nobody', false, 0]);
    assert.strictEqual(r.app.cards().length, 1);
    assert.match(r.app.cards()[0], /tap Talk/i);
});

finish();

// listen-mode.test.js: Listen mode writes down what is said, also where it meets a call, the wake word or push-to-talk
//
//   node tests/js/listen-mode.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/listen-mode.test.js      (an older copy: it must fail there)
//
// The page makes a recogniser object at once, and the one for calls as soon as the server has said which speech service is
// set. Listen mode used the first one. So there were two, each start pushed the other out, and nobody was heard. Now
// calls, push-to-talk and Listen mode share one.
'use strict';
const assert = require('assert');
const { cut, check, finish } = require('./app-harness.js');
const { room, sound } = require('./voice-room.js');

const PANEL = `<div id="listen-panel"></div><div id="listen-transcript"></div><span id="listen-word-count"></span>
<button id="listen-save-btn"></button><button id="listen-send-btn"></button><button id="listen-talk-btn"></button>`;
const start = (opts = {}) => {
    const pieces = (run) => {
        run(cut('        window.ListenPanel = {', '        // ===== PUSH-TO-TALK BUTTON ====='));
        if (opts.terminal) run(`{ ${cut('                const _wakeOnLoad = ', '\n            }\n')} }`);     // it listens for the wake word by itself
    };
    const r = room({ html: PANEL, pieces, browser: { URLSearchParams, _serverProfile: { stt: { wake_on_load: true } } }, ...opts });
    r.answers(['Good morning. What can I do for you?', 1], ['Okay.', 0.5]);
    return r;
};
const mode = async (r, name, ms = 900) => { r.w.ModeSelector.select(name); await r.app.advance(ms); };
const tap = async (r) => { r.w.PTTButton._toggleMode(); await r.app.advance(500); };      // a short tap on push-to-talk
const wake = async (r) => { await r.w.toggleWakeWord(); await r.app.advance(500); };
const end = async (r) => { await r.app.tapTalk(); await r.app.advance(1000); };
const open = (r) => r.recognizers.filter((x) => x.on && !x.shut)
    .map((x) => (x === r.w.wakeDetector.recognition ? 'wake word' : 'shared')).join(' and ') || 'nobody';
const panel = (r) => r.app.doc.getElementById('listen-transcript').textContent;
// he says it, it stands in the panel once, and nothing is sent
const writes = async (r, words) => {
    const n = r.app.sent().length;
    r.w.ListenPanel.clear();
    r.says(words);
    await r.app.advance(4000);
    assert.strictEqual(panel(r), words);
    assert.deepStrictEqual(r.app.sent().slice(n), []);
};

check('it writes down and shuts with the mode; a call after it hears him, with the same recogniser', async () => {
    const r = start();
    await mode(r, 'listen');
    await writes(r, 'two by four');
    await mode(r, 'normal');
    assert.strictEqual(open(r), 'nobody');
    await r.call(3000);
    assert.ok(await r.alive());
    assert.strictEqual(r.recognizers.length, 2);      // this one and the wake word's
});

check('the wake word waits until it is over, also when a call comes in between', async () => {
    for (const then of ['normal again', 'a call', 'push-to-talk', 'push-to-talk was on before']) {
        const r = start();
        await wake(r);
        if (then === 'push-to-talk was on before') await tap(r);
        await mode(r, 'listen');
        if (then === 'push-to-talk was on before') { assert.strictEqual(open(r), 'nobody'); await tap(r); }
        assert.strictEqual(open(r), 'shared', then);
        await writes(r, 'two by four');
        if (then === 'a call') { await r.call(3000); assert.ok(await r.alive()); await end(r); }
        if (then === 'push-to-talk') { await tap(r); await mode(r, 'normal'); assert.strictEqual(open(r), 'nobody'); await tap(r); }
        await mode(r, 'normal');
        assert.strictEqual(open(r), 'wake word', then);
    }
});

check('in a call it writes down and sends nothing; afterwards the call hears him and shows his words at once', async () => {
    const r = start();
    await r.call(3000);
    await mode(r, 'listen');
    await mode(r, 'listen');                            // tapped twice in the picker
    await writes(r, 'two by four');
    await mode(r, 'normal');
    r.says('what is on the list');
    await r.app.advance(2200);                          // written down, and the pause before sending is not over
    assert.deepStrictEqual([r.shown().filter((t) => t === 'what is on the list').length, r.app.sent()], [1, []]);
    await r.app.advance(4000);
    assert.deepStrictEqual(r.app.sent(), ['what is on the list']);
    assert.strictEqual(r.recognizers.length, 2);
});

check('the mode picker is only opened and closed in a call: his words still show at once', async () => {
    const r = start();
    await r.call(3000);
    await mode(r, 'normal');
    r.says('what is on the list');
    await r.app.advance(2200);
    assert.strictEqual(r.shown().filter((t) => t === 'what is on the list').length, 1);
});

check('the call ends while it is on: it goes on writing, and the wake word waits for it', async () => {
    const r = start();
    await wake(r);
    await r.call(3000);
    await mode(r, 'listen');
    await end(r);
    assert.ok(!r.cm._voiceActive);
    assert.strictEqual(open(r), 'shared');
    await writes(r, 'two by four');
    await mode(r, 'normal');
    assert.strictEqual(open(r), 'wake word');
});

check('a call that starts while it is on ends it: he talks to the assistant, and what he said before stays in the panel', async () => {
    const r = start();
    r.app.answers = [r.answer(['Good morning.', 1], { think: 3000 }), r.answer(['Okay.', 0.5])];
    await mode(r, 'listen');
    r.says('two by four');
    await r.app.advance(1700);                          // written down a moment ago
    await r.call(6000);
    assert.deepStrictEqual([r.cm._voiceActive, r.w.ModeSelector.currentMode, panel(r)], [true, 'normal', 'two by four']);
    assert.ok(await r.alive());
    await mode(r, 'normal');
    assert.ok(await r.alive());
    assert.deepStrictEqual(r.app.sent(), ['are you there', 'are you there']);
    assert.strictEqual(r.recognizers.length, 2);
});

check('the assistant speaks while it is on: shut as long as the voice sounds, then it writes on; after Stop as well', async () => {
    for (const how of ['to the end', 'Stop', 'Stop, more of the answer is on its way', 'Stop, a streamed voice']) {
        const r = start(), stop = how !== 'to the end';
        r.app.answers = [r.answer(['Twelve boards.', 3], { pcm: how.includes('streamed') })];
        if (how.includes('more')) r.app.answers[0].splice(4, 0, 9000);      // the voice is there, the end of the answer is not
        await mode(r, 'listen');
        r.app.type('how many');
        await r.app.advance(1200);
        assert.deepStrictEqual([r.voice, open(r)], [1, 'nobody'], how);
        if (stop) r.w.ModeManager.stopAll();
        await r.app.advance(stop ? 600 : 4000);
        assert.deepStrictEqual([r.voice, r.openWhileVoice], [0, 0], how);
        await writes(r, 'two by four');
    }
});

check('chosen while the voice sounds: it opens with the end of the voice', async () => {
    const r = start();
    r.answers(['Twelve boards.', 3]);
    r.app.type('how many');
    await r.app.advance(1200);
    await mode(r, 'listen');
    assert.deepStrictEqual([r.voice, open(r)], [1, 'nobody']);
    await r.app.advance(3000);
    await writes(r, 'two by four');
});

check('the assistant says something and works on without a word: Listen mode writes on, also when it is chosen only then', async () => {
    for (const chosen of ['before', 'then']) for (const pcm of [false, true]) {
        const r = start();
        r.app.answers = [[250, { type: 'delta', text: 'Let me look.' }, sound(2, pcm), 10000, sound(2, pcm), 60000, { type: 'text_done', response: 'Let me look.' }, 'end']];
        if (chosen === 'before') await mode(r, 'listen');
        r.app.type('how many');
        await r.app.advance(2300);
        if (chosen === 'then') await mode(r, 'listen', 100);
        for (const nth of [1, 2]) {
            await r.app.advance(1100);
            assert.deepStrictEqual([r.voice, open(r)], [0, 'shared'], `chosen ${chosen}, after piece ${nth}`);
            await writes(r, 'two by four');
            await r.app.advance(nth === 1 ? 5900 : 0);       // the second piece is over
        }
        assert.deepStrictEqual([r.overs, r.openWhileVoice], [2, 0]);
    }
});

check('a piece of the voice never says that it is over: Listen mode does not wait for it', async () => {
    const r = start();
    r.answers(['Twelve boards.', 2]);
    r.noEnd = true;
    await mode(r, 'listen');
    r.app.type('how many');
    await r.app.advance(20500);
    await writes(r, 'two by four');
});

check('left while the voice sounds in a call: the microphone stays shut for it, and then the call hears him', async () => {
    const r = start();
    r.answers(['Good morning.', 6], ['Okay.', 0.5]);
    await r.call(1500);
    await mode(r, 'listen');
    await mode(r, 'normal');
    assert.deepStrictEqual([r.voice, open(r)], [1, 'nobody']);
    assert.ok(r.stt.isProcessing, 'a provider that keeps its line open goes by this');
    await r.app.advance(6000);
    assert.ok(await r.alive());
});

check('the assistant speaks of its own accord and he begins to listen just then: the wake word stays away until it is over', async () => {
    const r = start();
    r.app.type('good morning');                         // the browser lets the page sound after that
    await r.app.advance(4000);
    await wake(r);
    r.cm._handleProactiveMessage({ text: 'The roof is done.', audio: btoa('3'), audio_format: 'wav' });
    await r.app.advance(1000);
    assert.deepStrictEqual([r.voice, open(r)], [1, 'nobody']);
    await mode(r, 'listen');
    assert.deepStrictEqual([r.voice, open(r)], [1, 'nobody']);
    await r.app.advance(4000);
    assert.strictEqual(open(r), 'shared');
    await writes(r, 'two by four');
    await mode(r, 'normal');
    assert.strictEqual(open(r), 'wake word');
});

check('push-to-talk on and off in it; left with push-to-talk on, the microphone stays shut in the next call', async () => {
    const r = start();
    await mode(r, 'listen');
    await tap(r);
    assert.strictEqual(open(r), 'nobody');
    await tap(r);
    await writes(r, 'two by four');
    await tap(r);
    await mode(r, 'normal');
    await r.call(3000);
    assert.deepStrictEqual([r.cm._voiceActive, open(r)], [true, 'nobody']);
    await r.hold('send it to bob');
    await r.app.advance(6000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob']);
});

check('the wake button in a call and in it: nobody loses the microphone, and the wake word listens afterwards', async () => {
    for (const [where, says] of [['a call', 'The wake word cannot listen during a call. It starts when the call is over.'],
        ['listen', 'The wake word cannot listen while Listen mode is on. It starts when that is over.']]) {
        const r = start(), call = where === 'a call';
        await (call ? r.call(3000) : mode(r, 'listen'));
        for (const nth of [1, 2]) {
            await wake(r);
            assert.deepStrictEqual([open(r), r.w.wakeDetector.isListening, r.app.notes()], ['shared', false, [says]], `${where}, tap ${nth}`);
        }
        await (call ? r.alive().then(assert.ok) : writes(r, 'two by four'));
        await (call ? end(r) : mode(r, 'normal'));
        assert.strictEqual(open(r), 'wake word', where);
        await wake(r);
        assert.strictEqual(open(r), 'nobody', 'off again');
    }
});

check('a page that listens for the wake word by itself: at once, or after what he has begun meanwhile', async () => {
    const alone = start({ terminal: true });
    await alone.app.advance(4000);
    assert.strictEqual(open(alone), 'wake word');

    const call = start({ terminal: true });
    await call.call(5000);
    assert.strictEqual(open(call), 'shared');
    assert.ok(await call.alive());
    await end(call);
    assert.strictEqual(open(call), 'wake word');

    const held = start({ terminal: true });
    await tap(held);
    await held.app.advance(4000);
    assert.strictEqual(open(held), 'nobody');
    await tap(held);
    assert.strictEqual(open(held), 'wake word');
});

check('he changes his mind while the browser still asks for the microphone: that counts', async () => {
    const asked = () => {
        const r = start(), media = r.w.navigator.mediaDevices, get = media.getUserMedia;
        media.getUserMedia = () => new Promise((ok) => { r.later(() => ok(get()), 3000); });
        return r;
    };
    const left = asked();
    await mode(left, 'listen');
    await mode(left, 'normal', 5000);
    assert.strictEqual(open(left), 'nobody');

    const back = asked();
    await mode(back, 'listen');
    await mode(back, 'normal');
    await mode(back, 'listen', 5000);
    await writes(back, 'two by four');

    const muted = asked();
    await mode(muted, 'listen');
    await tap(muted);
    await muted.app.advance(5000);
    assert.strictEqual(open(muted), 'nobody');
    await mode(muted, 'normal');
    await muted.call(5000);
    assert.deepStrictEqual([muted.cm._voiceActive, open(muted)], [true, 'nobody']);
});

check('chosen before the page has its recogniser: it begins as soon as that is there', async () => {
    const r = start({ early: (w) => w.ModeSelector.select('listen') });
    await r.app.advance(900);
    assert.strictEqual(open(r), 'shared');
    await writes(r, 'two by four');
    await mode(r, 'normal');
    assert.strictEqual(open(r), 'nobody');
    assert.strictEqual(r.recognizers.length, 2);

    const held = start({ early: (w) => { w.PTTButton._toggleMode(); w.PTTButton._activateMic(); } });
    await held.app.advance(900);
    held.w.PTTButton._releaseMic();
    await held.app.advance(900);
    assert.strictEqual(open(held), 'nobody');
    await held.hold('send it to bob');
    await held.app.advance(6000);
    assert.deepStrictEqual([held.app.sent(), held.recognizers.length], [['send it to bob'], 2]);

    const muted = start({ early: (w) => w.PTTButton._toggleMode() });
    await muted.call(3000);
    assert.deepStrictEqual([muted.cm._voiceActive, open(muted)], [true, 'nobody']);
    await tap(muted);
    assert.ok(await muted.alive());
});

finish();

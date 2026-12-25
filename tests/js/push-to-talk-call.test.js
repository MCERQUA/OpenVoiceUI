// push-to-talk-call.test.js: what is said while the push-to-talk button is held during a call gets through
//
//   node tests/js/push-to-talk-call.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/push-to-talk-call.test.js      (an older copy: it must fail there)
//
// The browser's own recogniser was muted before it handed over what it had heard, and words from a muted microphone
// are dropped: held during a call, the button sent nothing. Now it hands over first and is muted then. It waits for
// the words that are written down only after the button was let go.
'use strict';
const assert = require('assert');
const { check, finish, cut } = require('./app-harness.js');
const { room, sound } = require('./voice-room.js');

// a call after the assistant's first words. ptt: push-to-talk is switched on 'before' the call or 'in' it, or not at
// all (false: hands-free, and a key is held)
const inCall = async ({ ptt = 'before', text = 'Good morning. What can I do for you?', ...opts } = {}) => {
    const r = room(opts);
    r.w._interruptionEnabled = true;
    r.answers([text, 1], ['Okay.', 0.5]);
    if (ptt === 'before') r.w.PTTButton._toggleMode();
    await r.call(3000);
    if (ptt === 'in') { r.w.PTTButton._toggleMode(); await r.app.advance(500); }
    return r;
};
// sent once, on the screen once, and the next hold works too
const through = async (r, ...words) => {
    assert.deepStrictEqual(r.app.sent(), words);
    for (const w of new Set(words)) assert.strictEqual(r.shown().filter((t) => t === w).length, 1, `on the screen: ${JSON.stringify(r.shown())}`);
    await r.hold('are you there');
    await r.app.advance(5000);
    assert.deepStrictEqual(r.app.sent().slice(words.length), ['are you there'], 'the next hold');
    assert.strictEqual(r.recognizers.length, 2);
    assert.strictEqual(r.openWhileVoice, 0);
};

check('the words are complete before he lets go', async () => {
    const r = await inCall();
    await r.hold('send it to bob', 2000);
    await r.app.advance(5000);
    await through(r, 'send it to bob');
});

check('he lets go right after the last word: the text that comes only then is sent', async () => {
    for (const stopLag of [300, 900, 3000]) {
        const r = await inCall({ stopLag });
        await r.hold('send it to bob');
        assert.deepStrictEqual(r.app.sent(), []);
        await r.app.advance(8000);
        assert.deepStrictEqual(r.app.sent(), ['send it to bob'], `${stopLag} ms`);
        assert.strictEqual(r.listens(), 0, 'the microphone is shut again');
    }
});

check('he lets go in the middle of a word: what was heard is sent', async () => {
    const r = await inCall();
    await r.hold('call the supplier', 620);
    await r.app.advance(5000);
    await through(r, 'call the supp');
});

check('the recogniser stops without a final text, or never says that it stopped', async () => {
    for (const opts of [{ finals: false }, { stopLag: Infinity }]) {
        const r = await inCall(opts);
        await r.hold('send it to bob', 1400);
        await r.app.advance(8000);
        assert.deepStrictEqual(r.app.sent(), ['send it to bob'], JSON.stringify(opts));
    }
});

check('pressed again while the first words are still being written down: one message with both', async () => {
    const r = await inCall({ ptt: 'in' });
    await r.hold('send it to bob');
    await r.app.advance(50);
    r.w.PTTButton._activateMic();
    await r.app.advance(900);
    r.says('and to jim');
    await r.app.advance(750);
    r.w.PTTButton._releaseMic();
    await r.app.advance(5000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob and to jim']);
    r.says('who is at the door');                              // without the button: not for the assistant
    await r.app.advance(4000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob and to jim']);
});

check('the recogniser breaks off while he holds: what it had heard is kept', async () => {
    const broken = async () => {
        const r = await inCall();
        r.w.PTTButton._activateMic();
        await r.app.advance(100);
        r.says('send it to bob');
        await r.app.advance(1350);
        r.stt.recognition.leave(10, false);
        await r.app.advance(100);
        return r;
    };
    const r = await broken();
    r.w.PTTButton._releaseMic();                               // lets go before it is there again: nothing to wait for
    await r.app.advance(10);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob']);
    const q = await broken();
    await q.app.advance(500);
    q.says('and to jim');
    await q.app.advance(750);
    q.w.PTTButton._releaseMic();
    await q.app.advance(4000);
    assert.deepStrictEqual(q.app.sent(), ['send it to bob and to jim']);
});

check('the recogniser stops after every pause, as on a phone: the whole hold is heard', async () => {
    for (const call of [true, false]) {
        const r = room({ short: true });
        r.answers(['Good morning.', 1], ['Okay.', 0.5]);
        r.w.PTTButton._toggleMode();
        if (call) await r.call(3000);
        r.w.PTTButton._activateMic();
        await r.app.advance(100);
        r.says('send it to bob');
        await r.app.advance(2600);
        r.says('and to jim');
        await r.app.advance(750);
        r.w.PTTButton._releaseMic();
        await r.app.advance(5000);
        assert.deepStrictEqual(r.app.sent(), ['send it to bob and to jim'], call ? 'in a call' : 'without a call');
    }
});

check('a key held in a hands-free call: sent, and afterwards the call hears him without a key', async () => {
    const r = await inCall({ ptt: false });
    await r.hold('send it to bob');
    await r.app.advance(5000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob']);
    assert.ok(await r.alive());
    await r.app.advance(3000);
    await r.hold('', 700);                                    // held without a word
    await r.app.advance(1500);
    assert.ok(await r.alive(), 'deaf after a hold without a word');
});

check('what he said just before he took the key goes along', async () => {
    const r = await inCall({ ptt: false });
    r.says('call the supplier');
    await r.app.advance(1500);
    await r.hold('and ask for the price');
    await r.app.advance(5000);
    assert.deepStrictEqual(r.app.sent(), ['call the supplier and ask for the price']);
});

check('push-to-talk is switched on or off right after he let go: his words still go out', async () => {
    for (const ms of [1000, 2000]) {                            // not yet written down, and written down already
        const on = await inCall({ ptt: false });
        await on.hold('send it to bob', ms);
        on.w.PTTButton._toggleMode();
        await on.app.advance(5000);
        assert.deepStrictEqual(on.app.sent(), ['send it to bob'], 'switched on');
        assert.strictEqual(on.listens(), 0, 'open though push-to-talk is on');
        const off = await inCall({ ptt: 'in' });
        await off.hold('send it to bob', ms);
        off.w.PTTButton._toggleMode();
        await off.app.advance(5000);
        assert.deepStrictEqual(off.app.sent(), ['send it to bob'], 'switched off');
        assert.ok(await off.alive());
    }
});

check('he hangs up in the middle of his words: they go out neither then nor with the next call', async () => {
    for (const held of [true, false]) {
        const r = await inCall({ ptt: false });
        if (held) r.w.PTTButton._activateMic();
        r.says('send it to bob');
        await r.app.advance(1900);
        await r.app.tapTalk();
        if (held) r.w.PTTButton._releaseMic();
        await r.app.advance(3000);
        assert.deepStrictEqual(r.app.sent(), [], 'after the call');
        await r.call(4000);
        r.says('yes please');
        await r.app.advance(4000);
        assert.deepStrictEqual(r.app.sent(), ['yes please']);
    }
});

check('while he holds it is him, whatever the assistant said last', async () => {
    const r = await inCall({ text: 'If that is fine, just say yes.' });
    r.answers(['Then just say yes.', 1], ['Okay.', 0.5]);
    await r.hold('and now');
    let done = false;
    r.afterVoice(50, async () => { await 0; r.w.PTTButton._activateMic(); r.later(() => r.says('yes'), 60); r.later(() => { r.w.PTTButton._releaseMic(); done = true; }, 700); });
    await r.app.advance(8000);
    assert.ok(done);
    assert.deepStrictEqual(r.app.sent(), ['and now', 'yes']);
});

check('the voice does not cut in while he holds: it waits, and sounds when he said nothing', async () => {
    for (const pcm of [false, true]) {
        const r = await inCall();
        const voices = r.overs;
        r.app.answers = [r.answer(['That is on its way.', 1], { think: 1500, pcm }), r.answer(['Okay.', 0.5], { pcm })];
        await r.hold('send it to bob');
        await r.app.advance(700);                              // sent; the answer is on its way
        await r.hold('and tell him to call me back today', 3000);
        assert.strictEqual(r.voice + r.overs - voices, 0, 'the voice began while he held');
        await r.app.advance(8000);
        assert.deepStrictEqual(r.app.sent(), ['send it to bob', 'and tell him to call me back today'], pcm ? 'streamed' : 'in pieces');
        const before = r.overs;
        r.app.answers = [r.answer(['That is on its way.', 1], { think: 1500, pcm })];
        await r.hold('one more thing');
        await r.app.advance(700);
        await r.hold('', 3000);
        assert.strictEqual(r.voice, 0);
        await r.app.advance(3000);
        assert.strictEqual(r.overs, before + 1, 'the answer was never read out');
        assert.strictEqual(r.openWhileVoice, 0);
    }
});

// A profile without interruption_enabled: he cannot cut the voice off. The answer comes in two pieces with five seconds
// between them; he presses ms after the end of the first one (before it: a negative number) and holds until the next one
// is there.
const heldInPause = async ({ ptt = false, pcm, words, ms = 700, hold = 5200, heard }) => {
    const r = await inCall({ ptt });
    r.w._interruptionEnabled = false;
    r.app.answers = [[250, { type: 'delta', text: 'Let me look that up. ' }, sound(2, pcm), 6500, sound(1.5, pcm),
        { type: 'text_done', response: 'Let me look that up. The offer is four thousand.' }, 30, 'end'], r.answer(['Okay.', 0.5])];
    if (ptt) await r.hold('what does it cost'); else r.says('what does it cost');
    for (let i = 0; i < 100 && !r.voice; i++) await r.app.advance(50);
    await r.app.advance(2000 + ms);
    r.voices = r.overs;
    if (heard) r.later(() => r.burst(heard), 300);
    await r.hold(words, hold);
    return r;
};
check('he may not cut the voice off, and holds in the pause before its next piece: the rest is spoken, his words go out after it, and he is heard', async () => {
    for (const pcm of [true, false]) for (const ptt of ['before', false]) for (const words of ['and ask bob about friday', '']) {
        const why = `${pcm ? 'streamed' : 'in pieces'}, ${ptt ? 'push-to-talk on' : 'a key in a hands-free call'}, ${words || 'without a word'}`;
        const r = await heldInPause({ ptt, pcm, words });
        assert.strictEqual(r.voice + r.overs - r.voices, 0, 'the voice cut in: ' + why);
        for (let i = 0; i < 80 && r.overs === r.voices; i++) await r.app.advance(50);
        assert.deepStrictEqual([r.overs - r.voices, r.app.sent()], [1, ['what does it cost']], 'the rest was not spoken: ' + why);
        await r.app.advance(5000);
        const all = ['what does it cost', words].filter(Boolean);
        assert.deepStrictEqual(r.app.sent(), all, why);
        if (words) assert.strictEqual(r.shown().filter((t) => t === words).length, 1, why);
        assert.strictEqual(r.openWhileVoice, 0, why);
        if (ptt) { await r.hold('are you there'); await r.app.advance(4000); assert.deepStrictEqual(r.app.sent().slice(all.length), ['are you there'], why); }
        else assert.ok(await r.alive(), 'the call is deaf: ' + why);
    }
});

check('he may not cut the voice off, and holds while it sounds: his words go out after the answer, the voice itself does not', async () => {
    for (const pcm of [true, false]) {
        const his = await heldInPause({ pcm, ms: -900, words: 'and ask bob about friday' });
        await his.app.advance(7000);
        assert.deepStrictEqual(his.app.sent(), ['what does it cost', 'and ask bob about friday']);
        const voice = await heldInPause({ pcm, ms: -900, words: '', heard: 'let me look that up' });
        await voice.app.advance(7000);
        assert.deepStrictEqual(voice.app.sent(), ['what does it cost']);
        assert.ok(await voice.alive());
        for (const [ms, words, hold] of [[100, 'up', 900], [700, 'look that up']]) {      // the voice was over before he pressed
            const again = await heldInPause({ pcm, ms, words, hold });
            await again.app.advance(11000);
            assert.deepStrictEqual(again.app.sent(), ['what does it cost', words], `${ms} ms after the voice`);
        }
    }
});

check('the release never arrives: after five minutes the hold ends by itself, its words are sent, and the microphone is shut', async () => {
    for (const call of [true, false]) for (const short of [true, false]) {      // short: a phone stops after every pause
        const r = room({ short }), why = `${call ? 'in a call' : 'without a call'}${short ? ', a phone' : ''}`;
        r.answers(['Good morning.', 1], ['Okay.', 0.5]);
        r.w.PTTButton._toggleMode();
        if (call) await r.call(3000);
        r.w.PTTButton._activateMic();
        await r.app.advance(100);
        r.says('send it to bob');
        await r.app.advance(298000);
        assert.deepStrictEqual([r.app.sent(), r.stt._pttHolding], [[], true], 'the hold ended too early ' + why);
        await r.app.advance(8000);
        assert.deepStrictEqual([r.app.sent(), r.stt._pttHolding, r.listens()], [['send it to bob'], false, 0], why);
        await r.hold('are you there');
        await r.app.advance(8000);
        assert.deepStrictEqual(r.app.sent(), ['send it to bob', 'are you there'], 'the next hold ' + why);
    }
});

check('an earlier hold does not end a later one', async () => {
    const r = await inCall();
    await r.hold('send it to bob');
    await r.app.advance(295000);
    r.w.PTTButton._activateMic();
    await r.app.advance(100);
    r.says('and one more thing');
    await r.app.advance(9000);                                  // five minutes after the first press
    r.says('call jim');
    await r.app.advance(600);
    r.w.PTTButton._releaseMic();
    await r.app.advance(5000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob', 'and one more thing call jim']);
});

check('a hold without a word and without a call, then Talk: the call hears him, whether or not the release arrived', async () => {
    for (const released of [true, false]) {
        const r = room();
        r.answers(['Good morning.', 1], ['Okay.', 0.5]);
        r.w.PTTButton._activateMic();
        await r.app.advance(700);
        if (released) r.w.PTTButton._releaseMic();
        await r.call(9000);
        assert.ok(await r.alive(), `released: ${released}`);
        await r.app.advance(3000);
        await r.hold('send it to bob');
        await r.app.advance(9000);
        assert.deepStrictEqual(r.app.sent(), ['are you there', 'send it to bob']);
        assert.ok(await r.alive(), `after a hold in the call, released: ${released}`);
    }
});

check('the key is let go in another window: that counts', async () => {
    const heard = {};
    const r = await inCall({ ptt: false, browser: { addEventListener: (type, fn) => { heard[type] = fn; } },
        pieces: (run) => run(cut('        window.PTTHotkey = {', '        window.PTTHotkey.init();')) });
    r.w.PTTHotkey._bindListeners();
    r.w.PTTHotkey._held = true;
    r.w.PTTHotkey._press();
    r.says('send it to bob');
    await r.app.advance(1300);
    heard.blur?.();
    await r.app.advance(4000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob']);
    assert.strictEqual(r.w.PTTHotkey._held, false);
});

check('ten holds: every message once, nothing heard while the voice sounds, the same two recognisers', async () => {
  for (const ptt of ['before', 'in']) {
    const r = await inCall({ ptt });
    const said = ['send it to bob', 'yes please', 'no', 'and then the second one', 'okay', 'stop', 'shall we do it tomorrow', 'sure', 'one more', 'thank you'];
    for (const words of said) {
        await r.hold(words, words.split(' ').length * 250 + (words.length % 3) * 400);
        await r.app.advance(4500);
        assert.strictEqual(r.listens(), 0, 'the microphone is open without the button');
    }
    assert.deepStrictEqual(r.app.sent(), said);
    assert.deepStrictEqual(r.shown().filter((t) => said.includes(t)), said);
    assert.strictEqual(r.openWhileVoice, 0);
    assert.strictEqual(r.recognizers.length, 2);
    assert.strictEqual(r.app.dots(), 0);
  }
});

// guards: these must not change
check('without a call: the message goes, and the microphone is given back', async () => {
    const r = room();
    r.answers(['Okay.', 0.5]);
    r.w.PTTButton._toggleMode();
    await r.hold('send it to bob');
    await r.app.advance(8000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob']);
    assert.strictEqual(r.listens(), 0);
    await r.hold('', 500);
    await r.app.advance(8000);
    assert.strictEqual(r.listens(), 0);
    assert.strictEqual(r.recognizers.length, 2);
});

check('the microphone drops out for a moment while he holds: what he says after it is heard', async () => {
    const r = await inCall();
    r.trouble = 'audio-capture';
    r.w.PTTButton._activateMic();
    await r.app.advance(700);
    r.trouble = null;
    await r.app.advance(500);
    r.says('send it to bob');
    await r.app.advance(1000);
    r.w.PTTButton._releaseMic();
    await r.app.advance(5000);
    assert.deepStrictEqual(r.app.sent(), ['send it to bob']);
});

check('a hold that the microphone refuses is not tried again and again', async () => {
    const r = room();
    r.trouble = 'not-allowed';
    r.w.PTTButton._toggleMode();
    await r.hold('hello', 3000);
    assert.strictEqual(r.stt.recognition.starts, 1);
});

finish();

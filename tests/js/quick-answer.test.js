// quick-answer.test.js: whoever answers the assistant at once is heard, and the assistant never answers itself
//
//   node tests/js/quick-answer.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/quick-answer.test.js      (an older copy: it must fail there)
//
// The microphone opened 1.1 s after the voice, and whatever was handed over within the next seconds was thrown away
// as a possible echo: a quick "yes please" was lost, and the call heard nothing any more until it was ended. Now the
// microphone opens with the end of the voice, and the words decide (src/core/ownVoice.js).
'use strict';
const assert = require('assert');
const { check, finish, moduleCode } = require('./app-harness.js');
const { room, sound } = require('./voice-room.js');

const box = {};
new Function('window', moduleCode('src/core/ownVoice.js', 'own'))(box);
const isOwnVoice = box.own?.isOwnVoice || (() => { throw new Error('src/core/ownVoice.js is missing'); });
const Q = 'Good morning. Do you want me to send the estimate to Oak Street today?';

// ---- the words ----
check('its own words right after the voice are the voice: whole, in part, with a word misheard', () => {
    for (const heard of ['good morning do you want me to send the estimate to oak street today', 'send the estimate to oak street today',
        'Good morning, do you want me to', 'do you want me to send the estimate to old street today', 'you want me to send estimate to oak street today',
        'today', 'Oak Street today', 'street today']) assert.ok(isOwnVoice(heard, Q, 600, 1000), heard);
});

const ENDS = ['day', 'to day', 'street to day', 'oak street to day', 'treat today', 'streets today', 'eet today', 'oak street'];
check('the end of its own voice is the voice, also cut off, in two pieces or misheard: before anybody can have begun', () => {
    for (const heard of ENDS) assert.ok(isOwnVoice(heard, Q, 150, 1000), heard);
    for (const heard of ['ay yes', 'just say yes']) assert.ok(isOwnVoice(heard, 'If that is fine, just say yes.', 150, 1000), heard);
    for (const heard of ['yes', 'no', 'stop', 'not today', 'monday', 'call him', 'send it', 'today please']) assert.ok(!isOwnVoice(heard, Q, 150, 1000), heard);
    assert.ok(!isOwnVoice('ok', 'Shall I write it into the book?', 150, 1000));
    assert.ok(!isOwnVoice('sure', 'Is that the right measure?', 150, 1000));
    // a word written down in two is that word as long as the word itself is; everything else may be an answer now
    for (const heard of ['to day', 'street to day', 'oak street to day']) assert.ok(isOwnVoice(heard, Q, 900, 1000), heard);
    assert.ok(!isOwnVoice('here', 'Shall they bring it there?', 700, 1000));
    assert.ok(!isOwnVoice('all', 'Which of them shall I call?', 700, 1000));
});

check('one in four words may be misheard, not one in three', () => {
    const said = 'The crew starts at eight and the truck is ready for the roof on Oak Street.';
    const heard = (...wrong) => 'crew starts at eight and the truck is ready'.split(' ').map((w, i) => (wrong.includes(i) ? 'zebra' : w)).join(' ');
    assert.ok(isOwnVoice(heard(1, 4), said, 600, 1000));
    assert.ok(!isOwnVoice(heard(1, 4, 6), said, 600, 1000));
    assert.ok(!isOwnVoice('crew zebra at eight and zebra truck', said, 600, 1000));      // two of seven
});

check('an answer is the person, also when it takes up the words of the question', () => {
    for (const heard of ['yes please', 'yes', 'no', 'oak street', 'send it to oak street', 'yes send the estimate to oak street today',
        'no do not send the estimate to oak street today', 'send the estimate to oak street today please', 'send the estimate to oak street instead',
        'send the estimate to oak street today and call bob', 'send the estimate to oak street today at noon', 'good morning', 'send it tomorrow']) assert.ok(!isOwnVoice(heard, Q, 600, 1000), heard);
});

check('nobody says seven words in a second: what comes later is the person, word for word', () => {
    const again = 'send the estimate to oak street today';
    assert.ok(isOwnVoice(again, Q, 1800, 1000));
    assert.ok(!isOwnVoice(again, Q, 1900, 1000));
});

check('a no counts at once, a yes with the last words of the voice only after a second', () => {
    for (const no of ['stop', 'no', 'wait', 'cancel it', 'never mind', "Don't"]) assert.ok(!isOwnVoice(no, `If you do not want it, say ${no}.`, 300, 1000), no);
    for (const yes of ['yes', 'yes please', 'okay', 'text him']) {
        assert.ok(isOwnVoice(yes, `Then just say ${yes}.`, 900, 1000), yes + ' at once');
        assert.ok(!isOwnVoice(yes, `Then just say ${yes}.`, 1100, 1000), yes + ' later');
        assert.ok(!isOwnVoice(yes, 'Shall I do it now?', 300, 1000), yes + ' to another question');
    }
});

check('numbers, signs, links and code are compared as they sound', () => {
    assert.ok(isOwnVoice('that is 2 rolls and 5 bags', 'That is **two** rolls & five bags.', 500, 1000));
    assert.ok(isOwnVoice('here is the plan', 'Here is [the plan](https://example.com/a-long-name?x=1)', 500, 1000));
    assert.ok(isOwnVoice('it is ready now', 'It is ready: ```npm run build``` now', 500, 1000));
    assert.ok(!isOwnVoice('', Q, 100, 1000));
    assert.ok(!isOwnVoice('today', '', 100, 1000));
});

// ---- the call ----
const after = async (ms, words, { text = Q, how = 'says', ...opts } = {}) => {
    const r = room(opts);
    r.answers([text, 1]);
    r.afterVoice(ms, () => r[how](words));
    await r.call(8000);
    return r;
};

check('"yes please" 100, 300 and 800 ms after the voice is sent and stands on the screen, once', async () => {
    for (const ms of [100, 300, 800]) {
        const r = await after(ms, 'yes please');
        assert.deepStrictEqual(r.app.sent(), ['yes please'], ms + ' ms');
        assert.strictEqual(r.shown().filter((t) => t === 'yes please').length, 1);
    }
});

check('repeating the question, with or without another word, is sent in full', async () => {
    for (const words of ['send the estimate to oak street today', 'send the estimate to elm street today', 'yes send the estimate to oak street today']) {
        assert.deepStrictEqual((await after(300, words)).app.sent(), [words]);
    }
});

check('its own voice is neither sent nor shown as his words, nothing hangs, and the call hears on', async () => {
    for (const words of ['good morning do you want me to send the estimate to oak street today', 'send the estimate to oak street today', 'today']) {
        for (const ms of [250, 600]) {
            const r = await after(ms, words, { how: 'burst' });
            assert.deepStrictEqual(r.app.sent(), [], words);
            assert.ok(!r.shown().includes(words), 'shown as his words: ' + words);
            assert.strictEqual(r.app.dots(), 0);
            assert.strictEqual(r.app.dot(), 'listening');
            assert.ok(await r.alive(), 'the call is deaf after: ' + words);
        }
    }
});

check('cut-off ends of the voice are not sent; a profile can give a loudspeaker more time that lags more than it says', async () => {
    const more = { profile: { stt: { tts_echo_cooldown_ms: 2000 } } };
    for (const words of ENDS) {
        assert.deepStrictEqual((await after(150, words, { how: 'burst' })).app.sent(), [], words);
        assert.deepStrictEqual((await after(1300, words, { how: 'burst', ...more })).app.sent(), [], words + ' with more time');
    }
    for (const [ms, words] of [[700, 'day'], [100, 'yes please'], [100, 'stop']]) {
        assert.deepStrictEqual((await after(ms, words, ms === 700 ? { how: 'burst' } : more)).app.sent(), [words]);
    }
});

check('its last word and then his answer go out together', async () => {
    const r = room();
    r.answers([Q, 1]);
    r.afterVoice(100, () => r.burst('today'));
    r.afterVoice(900, 'yes please');
    await r.call(8000);
    assert.deepStrictEqual(r.app.sent(), ['today yes please']);
    assert.ok(r.shown().includes('today yes please'), JSON.stringify(r.shown()));
});

check('the voice ends with "yes": a yes at once is not taken, said again it is; a stop always is', async () => {
    const text = 'I can send it now. If that is fine, just say yes.';
    const r = await after(200, 'yes', { text });
    assert.deepStrictEqual(r.app.sent(), []);
    r.says('yes');
    await r.app.advance(3000);
    assert.deepStrictEqual(r.app.sent(), ['yes']);
    assert.deepStrictEqual((await after(900, 'yes', { text })).app.sent(), ['yes']);
    assert.deepStrictEqual((await after(100, 'stop', { text: 'I am still going through the list. Should I stop?' })).app.sent(), ['stop']);
});

check('after a short "Okay." nothing he says in the next seconds is lost', async () => {
    for (const ms of [100, 700, 1200, 1700, 2300]) {
        const r = await after(ms, 'and what is on the list', { text: 'Okay.' });
        assert.deepStrictEqual(r.app.sent(), ['and what is on the list'], ms + ' ms');
    }
});

const LONG = 'I have three things for you today. First the roof on Oak Street, then the offer for Dana, and then the crew for Friday. Shall I go on with the list?';
const speaks = async (r) => { for (let i = 0; i < 100 && !r.voice; i++) await r.app.advance(100); assert.ok(r.voice, 'no voice'); };
check('Stop during a call, at the answer or at the side: the voice is off, and what he says next is sent, once', async () => {
    for (const pcm of [false, true]) for (const typed of [true, false]) for (const [at, ms] of [[1200, 100], [3500, 700], [1200, 2900]]) {
        const r = room(), why = `${pcm ? 'one stream' : 'pieces'}, Stop ${typed ? 'at the answer' : 'at the side'} after ${at} ms, words ${ms} ms later`;
        r.app.answers = [r.answer(['Good morning.', 1], { pcm }), r.answer([LONG, 3, 3], { pcm }), r.answer(['Okay.', 0.5], { pcm })];
        await r.call(6000);
        if (typed) { r.app.doc.getElementById('tp-text-input').value = 'what is on the list'; r.w.TranscriptPanel.sendText(); } else r.says('what is on the list');
        await speaks(r);
        await r.app.advance(at);
        if (typed) r.app.doc.querySelector('.tp-send-btn').dispatchEvent({ type: 'click', detail: 1 }); else r.w.ModeManager.stopAll();
        assert.strictEqual(r.voice, 0, why);
        r.later(() => r.says('no the other one'), ms);
        await r.app.advance(8000);
        assert.deepStrictEqual(r.app.sent(), ['what is on the list', 'no the other one'], why);
        assert.strictEqual(r.shown().filter((t) => t === 'no the other one').length, 1, why);
        assert.strictEqual(r.openWhileVoice, 0, why);
        assert.ok(await r.alive(), 'the call is deaf: ' + why);
    }
});

check('Stop at the side without a call: the voice is off, no microphone opens, and the app does not say that it listens', async () => {
    const r = room();
    r.app.answers = [r.answer([LONG, 3, 3], { pcm: true })];
    r.app.doc.getElementById('tp-text-input').value = 'what is on the list';
    r.w.TranscriptPanel.sendText();
    await speaks(r);
    await r.app.advance(3500);
    r.w.ModeManager.stopAll();
    await r.app.advance(3000);
    assert.deepStrictEqual([r.voice, r.listens(), r.app.dot()], [0, 0, 'idle']);
});

check('Stop while more of the answer is on its way: the rest is written, not spoken, and does not cut him off', async () => {
    for (const steers of [false, true]) {      // true: the assistant takes his words into the reply that is running
        const r = room(), piece = (text, s) => [{ type: 'delta', text }, { type: 'audio', audio: btoa(String(s)), audio_format: 'wav' }];
        r.app.answers = [r.answer(['Good morning.', 1]), [250, ...piece('First the roof. ', 3), 2500, ...piece('Then the offer. ', 3), 3000, ...piece('The other one it is.', 1),
            { type: 'text_done', response: 'First the roof. Then the offer. The other one it is.' }, 'end'], r.answer(['Okay.', 0.5])];
        r.app.other = (url) => (/interject/.test(url) ? Promise.resolve({ ok: true, json: async () => ({ delivered: steers, lane: 'steer' }) }) : undefined);
        await r.call(6000);
        r.says('what is on the list');
        await speaks(r);
        await r.app.advance(800);
        r.w.ModeManager.stopAll();
        assert.strictEqual(r.w.document.getElementById('stop-button').style.display, 'none');
        const voices = r.overs;
        r.later(() => r.says('no the other one'), 100);
        await r.app.advance(12000);
        const steered = r.app.posts.filter((p) => /interject/.test(p.url)).map((p) => p.body.message);
        assert.deepStrictEqual([steered, r.app.sent().slice(1)], [['no the other one'], steers ? [] : ['no the other one']]);
        assert.strictEqual(r.overs - voices, 1, 'only the answer to it is spoken');
        assert.ok(r.shown().includes('First the roof. Then the offer. The other one it is.'), JSON.stringify(r.shown()));
        assert.strictEqual(r.openWhileVoice, 0);
        assert.ok(await r.alive());
    }
});

check('the microphone stays shut while a long voice sounds', async () => {
    const r = room();
    r.answers([Q, 65]);
    r.afterVoice(300, 'yes please');
    await r.call(72000);
    assert.strictEqual(r.openWhileVoice, 0);
    assert.deepStrictEqual(r.app.sent(), ['yes please']);
});

check('one piece of the voice failed: the microphone waits for the end of the others', async () => {
    for (const type of ['tts_error', 'no_audio', 'error']) for (const ms of [[], [200]]) {      // right behind it: it does not sound yet
        const r = room();
        r.app.answers = [[250, { type: 'text_done', response: Q }, sound(3), ...ms, { type }, 'end']];
        r.afterVoice(300, 'yes please');
        await r.call(9000);
        assert.strictEqual(r.openWhileVoice, 0, `${type} ${ms}`);
        assert.deepStrictEqual(r.app.sent(), ['yes please'], `${type} ${ms}`);
    }
});

// He asks, the answer begins with one piece of the voice, and then the assistant works on for two minutes without a word.
const works = async (seconds, { pcm, then = [], noEnd = false, ...opts } = {}) => {
    const r = room(opts);
    r.app.answers = [r.answer(['Good morning.', 1]), [250, { type: 'delta', text: Q }, sound(seconds, pcm), ...then, 120000, { type: 'text_done', response: Q }, 'end'],
        r.answer(['Okay.', 0.5])];
    r.app.other = (url) => (/interject/.test(url) ? Promise.resolve({ ok: true, json: async () => ({ delivered: true, lane: 'steer' }) }) : undefined);
    await r.call(5000);
    r.noEnd = noEnd;
    r.says('what is on the list');
    await speaks(r);
    return r;
};
// ms until the microphone is open; then it hears
const untilOpen = async (r) => { let ms = 0; for (; !r.listens() && ms < 90000; ms += 50) await r.app.advance(50); await r.app.advance(60); return ms; };
const handedOver = (r) => r.app.posts.filter((p) => /interject/.test(p.url)).map((p) => p.body.message);

check('one sentence, then silent work: he is heard 20 seconds after it began at the latest, also when it never says that it is over', async () => {
    for (const pcm of [false, true]) for (const noEnd of [false, true]) {
        const r = await works(2, { pcm, noEnd }), why = `${pcm ? 'streamed' : 'in pieces'}${noEnd ? ', no end' : ''}`;
        const ms = await untilOpen(r);
        assert.ok(ms <= 20000, `${why}: open after ${ms} ms`);
        r.says('never mind call bob instead');
        await r.app.advance(4000);
        assert.deepStrictEqual(handedOver(r), ['never mind call bob instead'], why);
        assert.strictEqual(r.openWhileVoice, 0, why);
        r.noEnd = false;
        await r.app.advance(120000);
        assert.ok(await r.alive(), 'deaf after the work: ' + why);
    }
});

check('a longer voice, then silent work: the microphone opens as soon as the loudspeaker is silent', async () => {
    for (const [name, seconds, opts] of [['in pieces', 25, {}], ['streamed', 25, { pcm: true }], ['streamed, it goes on after a pause', 2, { pcm: true, then: [15000, sound(10, true)] }]]) {
        const r = await works(seconds, { lag: 300, ...opts });
        await r.app.advance(16000);
        await untilOpen(r);
        const after = r.app.now() - r.overAt;
        assert.ok(!r.voice && after >= 300 && after < 450, `${name}: ${r.voice ? 'in the middle of the voice' : after + ' ms after it'}`);
        assert.strictEqual(r.openWhileVoice, 0, name);
        r.burst('oak street today');                           // the end of that voice, written down late
        await r.app.advance(3000);
        r.says('call bob instead');
        await r.app.advance(3000);
        assert.deepStrictEqual(handedOver(r), ['call bob instead'], name);
    }
});

check('the answer goes on after five seconds: the microphone stays shut in between, and opens at the end', async () => {
    for (const pcm of [false, true]) {
        const r = await works(2, { pcm, then: [7000, sound(2, pcm)] });
        await r.app.advance(2000);
        for (let ms = 0; ms < 6900; ms += 100) {
            await r.app.advance(100);
            assert.strictEqual(r.listens(), 0, `open ${ms} ms after the first piece`);
        }
        await untilOpen(r);
        assert.deepStrictEqual([r.overs, r.voice, r.openWhileVoice], [3, 0, 0]);
    }
});

check('something fails after the first piece, or that one cannot be played, while the assistant works on: he is heard at once', async () => {
    for (const type of ['tts_error', 'no_audio', 'error']) for (const seconds of [2, 'broken']) {
        const r = seconds === 2 ? await works(2, { then: [5000, { type }] }) : room();
        if (seconds !== 2) {
            r.app.answers = [[250, { type: 'delta', text: Q }, sound(seconds), 5000, { type }, 120000, 'end']];
            await r.call(300);
        }
        const ms = await untilOpen(r);
        assert.ok(ms <= 5100, `${type}, ${seconds}: open after ${ms} ms`);
    }
});

check('the sound system is interrupted in the middle of a long voice, by a phone call: he does not wait for the end of it', async () => {
    const r = await works(60);
    await r.app.advance(5000);
    r.cm._audioCtx.state = 'interrupted';
    const ms = 5000 + await untilOpen(r);
    assert.ok(ms <= 20000, `open after ${ms} ms`);
});

// The sound is interrupted (a phone call, another app) and goes on from where it was. For each: how the answer comes, when the
// interruption begins (ms after the voice) and how long it lasts.
const held = async (events, from, lasts) => {
    const r = room();
    r.app.answers = [events, r.answer(['Okay.', 0.5])];
    await r.call(0);
    for (let i = 0; i < 100 && !r.voice; i++) await r.app.advance(50);
    assert.ok(r.voice, 'no voice');
    await r.app.advance(from);
    r.cm._audioCtx.state = 'interrupted';
    await r.app.advance(lasts);
    return r;
};
check('the sound is interrupted when the answer has just ended, and goes on: nothing of its own voice is sent, then he is heard', async () => {
    const all = { type: 'text_done', response: Q };
    for (const pcm of [false, true]) for (const [name, events, from, lasts] of [
        ['at the check 2 s after the answer', [250, all, sound(8, pcm), 30, 'end'], 1500, 1500],
        ['for 15 s', [250, all, sound(8, pcm), 30, 'end'], 1500, 15000],
        ['before the answer has ended, for 2 s', [250, all, sound(4, pcm), 3000, 'end'], 1000, 2000],
        ...['tts_error', 'no_audio', 'error'].map((type) => [type, [250, all, sound(4, pcm), 1500, { type }, 'end'], 1000, 4000]),
    ]) {
        const why = `${name}, ${pcm ? 'streamed' : 'in pieces'}`, r = await held(events, from, lasts);
        assert.strictEqual(r.listens(), 0, 'open while the sound stands still: ' + why);
        r.cm._audioCtx.state = 'running';
        assert.ok(r.voice, 'the voice does not go on: ' + why);
        r.later(() => r.burst('send the estimate to oak street today'), 400);       // what an open microphone would hear
        r.afterVoice(300, 'yes please');
        await r.app.advance(12000);
        assert.deepStrictEqual([r.app.sent(), r.openWhileVoice], [['yes please'], 0], why);
        assert.ok(await r.alive(), 'the call is deaf: ' + why);
    }
});

check('the browser lets no sound begin: he does not wait for a voice that never came', async () => {
    const r = room();
    r.app.answers = [[250, { type: 'text_done', response: Q }, sound(8), 30, 'end'], r.answer(['Okay.', 0.5])];
    await r.call(0);
    Object.assign(r.cm._audioCtx, { state: 'suspended', resume: () => new Promise(() => {}) });      // Chrome: no answer at all
    await r.app.advance(400);
    assert.strictEqual(r.listens(), 0);
    const ms = await untilOpen(r);
    assert.ok(ms <= 2500, `open after ${ms} ms`);
    r.says('call bob instead');
    await r.app.advance(4000);
    assert.deepStrictEqual(r.app.sent(), ['call bob instead']);
});

check('the sound stays interrupted: he is heard after 20 seconds at the latest, and the rest of that voice does not come back', async () => {
    for (const pcm of [false, true]) for (const [seconds, from] of [[8, 1500], [60, 1500], [60, 21000]]) {
        const why = `${seconds} s, ${pcm ? 'streamed' : 'in pieces'}, after ${from} ms`;
        const r = await held([250, { type: 'text_done', response: Q }, sound(seconds, pcm), 30, 'end'], from, 0);
        const ms = await untilOpen(r);
        assert.ok(ms > 5000 && ms <= 20000, `${why}: open after ${ms} ms`);
        r.says('call bob instead');
        await r.app.advance(1500);
        r.cm._audioCtx.state = 'running';                                             // in the middle of his pause
        await r.app.advance(200);
        assert.strictEqual(r.voice, 0, 'the voice goes on into the open microphone: ' + why);
        await r.app.advance(6000);
        assert.deepStrictEqual([r.app.sent(), r.openWhileVoice], [['call bob instead'], 0], why);
        assert.ok(await r.alive(), 'the call is deaf: ' + why);
    }
});

// The state says "running" and the clock of the sound system does not go right. How the voice comes: in one piece, streamed
// at once, or streamed in pieces of half a second.
const WAYS = { 'in one piece': (s) => [sound(s)], 'streamed': (s) => [sound(s, true)],
    'streamed bit by bit': (s) => Array.from({ length: s * 2 }, () => [sound(0.5, true), 10]).flat() };
// pace: how fast the clock goes from `from` ms after the beginning on. Gives back ms from the beginning until he is heard.
const clock = async (way, seconds, from, pace, { limit = 200000 } = {}) => {
    const r = room();
    r.app.answers = [[250, { type: 'text_done', response: Q }, ...WAYS[way](seconds), 30, 'end'], r.answer(['Okay.', 0.5])];
    await r.call(0);
    if (!from) r.cm._audioCtx.pace = pace;
    for (let i = 0; i < 100 && !r.cm._ttsPlaying; i++) await r.app.advance(20);
    assert.ok(r.cm._ttsPlaying, 'no voice');
    const zero = r.app.now();
    if (from) { await r.app.advance(from); r.cm._audioCtx.pace = pace; }
    while (!r.listens() && r.app.now() - zero < limit) await r.app.advance(50);
    r.opened = r.app.now() - zero;
    await r.app.advance(60);                    // then it hears
    return r;
};
const heardThen = async (r, why) => {
    r.says('call bob instead');
    await r.app.advance(1500);
    r.cm._audioCtx.pace = 1;                    // the clock goes again, in the middle of his pause
    await r.app.advance(200);
    assert.strictEqual(r.voice, 0, 'the voice goes on into the open microphone: ' + why);
    await r.app.advance(6000);
    assert.deepStrictEqual([r.app.sent(), r.openWhileVoice], [['call bob instead'], 0], why);
    assert.ok(await r.alive(), 'the call is deaf: ' + why);
};
check('the clock of the sound system stands still from the start: he is heard after 20 seconds', async () => {
    for (const way of Object.keys(WAYS)) for (const seconds of [8, 70]) {
        const r = await clock(way, seconds, 0, 0), why = `${way}, ${seconds} s`;
        assert.ok(r.opened > 19000 && r.opened <= 20200, `${why}: open after ${r.opened} ms`);
        await heardThen(r, why);
    }
});

check('the clock stops in the middle: he is heard at the second look, 40 seconds after the beginning at the latest', async () => {
    for (const way of Object.keys(WAYS)) for (const seconds of [8, 70]) {
        const r = await clock(way, seconds, 3000, 0), why = `${way}, ${seconds} s`;
        assert.ok(r.opened > 19000 && r.opened <= 40200, `${why}: open after ${r.opened} ms`);
        await heardThen(r, why);
    }
});

check('the clock goes too slowly: he is heard 20 seconds after the voice should have been over, whatever the clock says', async () => {
    for (const way of Object.keys(WAYS)) for (const [seconds, from, pace] of [[8, 0, 0.05], [8, 3000, 0.05], [30, 0, 0.3], [70, 25000, 0.2]]) {
        const r = await clock(way, seconds, from, pace), why = `${way}, ${seconds} s, ${pace} from ${from} ms on`;
        assert.ok(r.opened > 19000 && r.opened <= (seconds + 20) * 1000 + 300, `${why}: open after ${r.opened} ms`);
        await heardThen(r, why);
    }
});

check('a voice of 70 seconds is spoken whole, also with breaks of 15 seconds between two looks: the microphone opens at its end', async () => {
    for (const way of Object.keys(WAYS)) for (const breaks of [[], [22000], [2000, 25000]]) {      // the second: ms after the first
        const r = room(), why = `${way}, ${breaks.length} breaks`;
        r.app.answers = [[250, { type: 'text_done', response: Q }, ...WAYS[way](70), 30, 'end'], r.answer(['Okay.', 0.5])];
        await r.call(0);
        for (let i = 0; i < 100 && !r.voice; i++) await r.app.advance(20);
        const zero = r.app.now(), whole = 70000 + breaks.length * 15000;
        for (const from of breaks) {
            await r.app.advance(from);
            r.cm._audioCtx.state = 'interrupted';
            await r.app.advance(15000);
            r.cm._audioCtx.state = 'running';
        }
        while (!r.listens() && r.app.now() - zero < 200000) await r.app.advance(50);
        assert.ok(Math.abs(r.overAt - zero - whole) < 200, `${why}: the voice was over after ${r.overAt - zero} ms`);
        assert.ok(r.app.now() - r.overAt < 200, `${why}: open ${r.app.now() - r.overAt} ms after it`);
        assert.strictEqual(r.openWhileVoice, 0, why);
        await r.app.advance(60);
        assert.ok(await r.alive(), 'the call is deaf: ' + why);
    }
});

check('a sound clock that goes in steps: a voice that ends right after a look is spoken whole', async () => {
    for (const seconds of [20.15, 20.2]) for (let shift = 0; shift < 0.3; shift += 0.05) {      // where in a step it begins
        const r = room();
        r.answers([Q, seconds]);
        await r.call(0);
        Object.assign(r.cm._audioCtx, { grain: 0.3, time: r.cm._audioCtx.time + shift });
        for (let i = 0; i < 200 && !r.voice; i++) await r.app.advance(10);
        const zero = r.app.now();
        await untilOpen(r);
        assert.ok(Math.abs(r.overAt - zero - seconds * 1000) < 20, `${seconds} s, ${shift}: over after ${r.overAt - zero} ms`);
    }
});

check('a voice outside a call whose clock stands still: Listen mode and a call begun meanwhile hear him all the same', async () => {
    for (const how of ['listen', 'call']) for (const at of [5000, 30000]) {
        const r = room(), why = `${how} after ${at} ms`;
        await r.call(3000);
        await r.app.tapTalk();                                      // the call is over; the sound system is there now
        await r.app.advance(1000);
        r.cm._audioCtx.pace = 0;
        r.cm.playAudio(btoa('8'), 'wav');                           // a pushed message
        await r.app.advance(at);
        r.app.answers = [r.answer(['Good morning.'])];
        if (how === 'listen') r.w.ModeSelector.select('listen'); else await r.app.tapTalk();
        await r.app.advance(21000);
        if (how === 'listen') assert.ok(r.listens() && !r.stt.isProcessing, 'deaf: ' + why);
        else assert.ok(await r.alive(), 'the call is deaf: ' + why);
    }
});

check('the voice was over long before the microphone opened: his words are his, also when they are its last ones', async () => {
    const r = await works(2);
    await untilOpen(r);
    r.says('oak street today');
    await r.app.advance(4000);
    assert.deepStrictEqual(handedOver(r), ['oak street today']);
    const silent = await works(2, { noEnd: true });            // the voice never says that it is over
    await untilOpen(silent);
    silent.says('today');
    await silent.app.advance(4000);
    assert.deepStrictEqual(handedOver(silent), ['today']);
    const late = room();                                       // the answer is closed five seconds after the voice
    late.app.answers = [[250, { type: 'delta', text: Q }, sound(1), 6000, { type: 'text_done', response: Q }, 'end'], late.answer(['Okay.', 0.5])];
    await late.call(1000);
    await untilOpen(late);
    late.says('oak street today');
    await late.app.advance(4000);
    assert.deepStrictEqual(late.app.sent(), ['oak street today']);
});

check('the voice goes on before the microphone is open: it stays shut', async () => {
    const r = room({ lag: 400 });
    r.answers([Q, 1]);
    r.afterVoice(200, () => r.cm.playAudio(btoa('2'), 'wav'));      // a pushed message
    await r.call(8000);
    assert.strictEqual(r.openWhileVoice, 0);
    assert.ok(await r.alive());
});

check('a loudspeaker that lags behind: the microphone waits until it is silent', async () => {
    const r = room({ lag: 300 });
    r.answers([Q, 1]);
    let at = 0;
    r.afterVoice(0, () => { at = r.stt.recognition.starts; });
    r.afterVoice(280, () => { at = r.stt.recognition.starts - at; });
    r.afterVoice(400, 'yes please');
    await r.call(8000);
    assert.strictEqual(at, 0, 'open before the loudspeaker was silent');
    assert.deepStrictEqual(r.app.sent(), ['yes please']);
});

check('a recogniser that tells no time keeps its pause; the words decide there too, and it listens on', async () => {
    const other = () => {
        const r = room();
        Object.defineProperty(r.stt, 'heardAt', { get: () => undefined, set() {} });
        r.answers([Q, 2]);
        return r;
    };
    const r = other();
    let starts = 0, later = 0;
    r.afterVoice(0, () => { starts = r.stt.recognition.starts; });
    r.afterVoice(1050, () => { later = r.stt.recognition.starts; });
    r.afterVoice(1300, () => r.burst('send the estimate to oak street today'));
    await r.call(7000);
    assert.strictEqual(later, starts, 'open before its pause was over');
    assert.deepStrictEqual(r.app.sent(), []);
    assert.ok(await r.alive());
    const q = other();
    q.afterVoice(1200, () => q.burst('yes please'));
    await q.call(7000);
    assert.deepStrictEqual(q.app.sent(), ['yes please']);
    // taken for the voice when it was written down, for him when it was complete: then it stands on the screen too
    const late = other();
    late.afterVoice(2400, () => late.burst('today'));
    await late.call(9000);
    assert.deepStrictEqual(late.app.sent(), ['today']);
    assert.strictEqual(late.shown().filter((t) => t === 'today').length, 1, JSON.stringify(late.shown()));
});

check('ten turns: every message once, nothing heard while the voice sounds, the same two recognisers', async () => {
    const r = room();
    const turns = Array.from({ length: 10 }, (_, i) => [`That is step ${i + 1}. Shall I go on with it?`, 0.8 + (i % 3), 0.4]);
    r.answers([Q, 1], ...turns);
    const said = ['yes please', 'yes', 'go on with it', 'no', 'and then the second one', 'okay', 'stop', 'shall we do it tomorrow', 'sure', 'thank you'];
    said.forEach((words, i) => r.afterVoice([100, 300, 800, 1500, 2500][i % 5], words, 1 + 2 * i));
    await r.call(90000);
    assert.deepStrictEqual(r.app.sent(), said);
    assert.strictEqual(r.openWhileVoice, 0);
    assert.strictEqual(r.recognizers.length, 2);
});

finish();

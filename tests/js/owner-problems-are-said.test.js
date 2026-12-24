// Every problem is said on the screen, in words a contractor understands, and it is true.
//   node tests/js/owner-problems-are-said.test.js        (APP_SRC=/path/app.js = another copy)
//
// Before: the app wrote its problems into a hidden box. A refused microphone looked like a running call (button lit,
// green dot). A server that was away, too many requests, a cut line and a phone without internet all said "agent
// restarted"; a busy assistant said nothing; a stream error left the thinking dots for ever; a cut answer left an empty
// bubble. A hiccup at sign-in told a paying owner that he was on a waiting list.
'use strict';
const assert = require('assert');
const { SRC, cut, makeApp, moduleCode, check, finish } = require('./app-harness.js');
const { room } = require('./voice-room.js');

// Words that belong to the makers of the app, and code numbers. (The server's name for the assistant's bubble is not a note.)
const SHOP_TALK = /\b[1-5]\d\d\b|openclaw|clawdbot|hermes|openrouter|groq|deepgram|gateway|provider|\bmodel\b|\bagent\b|\bapi\b|http|stream|token|session|null|undefined|\berror\b|exception|[[\]{}<>]/i;
const EMOJI = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/u;
const plain = (t) => { assert.ok(!SHOP_TALK.test(t), 'shop talk: ' + t); assert.ok(!EMOJI.test(t), 'emoji: ' + t); };

const ANSWER = [{ type: 'delta', text: 'You have ' }, { type: 'delta', text: 'two jobs.' }, { type: 'text_done', response: 'You have two jobs.' }, { type: 'no_audio' }];

// ── an answer that does not come ──────────────────────────────────────────────────────────────────────────
const KINDS = {
    'the server has a fault (500)': [{ status: 500 }, /problem on its side/],
    'the server is away (502)': [{ status: 502 }, /cannot reach its server/],
    'too many messages (429)': [{ status: 429 }, /Too many messages .*Wait a minute/],
    'signed out (401)': [{ status: 401 }, /You are signed out/],
    'too long (413)': [{ status: 413 }, /too long/],
    'the assistant is busy': [[{ type: 'error', code: 'busy' }], /busy right now/],
    'the assistant ran out of room': [[{ type: 'error', code: 'budget' }], /ran out of room/],
    'the assistant had a problem': [[{ type: 'action', action: { type: 'tool', phase: 'start', name: 'x' } }, { type: 'error', code: 'gateway' }], /assistant had a problem/],
    'it took too long for the server': [[{ type: 'heartbeat', elapsed: 9 }, { type: 'error', code: 'timeout' }], /longer than the app can wait/],
    'the line closed before the answer': [[{ type: 'handshake', ms: 1 }, 'end'], /connection was cut.*may still show up/],
    'the line broke': [[{ type: 'handshake', ms: 1 }, 'break'], /connection was cut.*may still show up/],
    'nothing came for five minutes': [[{ type: 'handshake', ms: 1 }, 'silence'], /Nothing came back for 5 minutes.*may still show up/],
    'an empty answer': [[{ type: 'text_done', response: null }], /sent nothing back/],
};
for (const [name, [plan, words]] of Object.entries(KINDS)) {
    check(`not answered, ${name}: said in the transcript, which opens; no dots, no empty bubble, nothing spoken`, async () => {
        const a = makeApp();
        a.w.TranscriptPanel.hide();
        a.answers = [plan];
        a.type('what is on today');
        await a.advance(310000);
        const said = a.notes().join(' | ');
        assert.match(said, /^Your message was not answered\. /, 'the owner reads: ' + JSON.stringify(said));
        assert.match(said, words);
        plain(said);
        assert.equal(a.notes().length, 1, 'one line, not ' + a.notes().length);
        assert.equal(a.w.TranscriptPanel.isVisible, true, 'the transcript stayed closed');
        assert.equal(a.dots(), 0, 'the thinking dots are still there');
        assert.deepEqual(a.bubbles(), ['what is on today'], 'bubbles: ' + JSON.stringify(a.bubbles()));
        assert.equal(a.dot(), 'idle');
        assert.deepEqual(a.spoken, []);
        assert.equal(!!a.button('Try again'), !/too long/.test(said), 'Try again');
    });
}

check('no internet: says so', async () => {
    const a = makeApp({ online: false });
    a.answers = ['offline'];
    a.type('hello there');
    await a.advance(1000);
    assert.match(a.notes().join('|'), /^Your message was not answered\. You have no internet connection right now\.$/);
});

check('the answer broke off in the middle: what was read stays, and it says "not fully answered"', async () => {
    const a = makeApp();
    a.answers = [[{ type: 'delta', text: 'Monday: call ' }, { type: 'delta', text: 'the supplier' }, 'break']];
    a.type('plan my week');
    await a.advance(1000);
    assert.deepEqual(a.bubbles(), ['plan my week', 'Monday: call the supplier']);
    assert.match(a.notes().join('|'), /^Your message was not fully answered\. The connection was cut/);
});

check('the first words show at once, not only with the second piece', async () => {
    const a = makeApp();
    a.answers = [[{ type: 'delta', text: 'You have two jobs.' }, 'silence']];
    a.type('jobs?');
    await a.advance(1000);
    assert.deepEqual(a.bubbles(), ['jobs?', 'You have two jobs.']);
});

check('typed, but too short for the server: says so instead of thinking for ever', async () => {
    const a = makeApp();
    a.answers = [[{ type: 'filtered', reason: 'garbage_stt' }, { type: 'text_done', response: '' }]];
    a.type('5');
    await a.advance(1000);
    assert.match(a.notes().join('|'), /^Your message was not answered\. It is too short/);
    assert.equal(a.dots(), 0);
    const b = makeApp();                      // the same from the microphone is noise: dropped without a word
    b.answers = [[{ type: 'filtered', reason: 'garbage_stt' }, { type: 'text_done', response: '' }]];
    b.cm.sendMessage('.', { skipDisplay: true, spoken: true });
    await b.advance(1000);
    assert.deepEqual([b.notes().length, b.dots()], [0, 0]);
});

// ── Try again ─────────────────────────────────────────────────────────────────────────────────────────────
check('Try again sends the same text once: two taps, one message; the picture goes along; the line goes away', async () => {
    const a = makeApp();
    a.answers = [{ status: 502 }, ANSWER];
    a.type('what is on today', { image_path: '/uploads/roof.jpg' });
    await a.advance(1000);
    const b = a.button('Try again');
    assert.ok(b, 'no Try again button');
    b.click(); b.click();
    await a.advance(5000);
    assert.deepEqual(a.sent(), ['what is on today', 'what is on today']);
    assert.equal(a.posts.filter((p) => p.url.includes('stream=1'))[1].body.image_path, '/uploads/roof.jpg');
    assert.deepEqual(a.bubbles(), ['what is on today', 'You have two jobs.'], 'the question must not show twice');
    assert.deepEqual(a.notes(), []);
});

check('never by itself: an hour later nothing was sent again', async () => {
    const a = makeApp();
    a.answers = [{ status: 502 }];
    a.type('what is on today');
    await a.advance(3600000);
    assert.equal(a.sent().length, 1);
});

check('signed out while the phone slept: Try again fetches a fresh sign-in first; Sign in again loads the page', async () => {
    const a = makeApp();
    a.answers = [{ status: 401 }, ANSWER];
    a.type('what is on today');
    await a.advance(1000);
    a.button('Try again').click();
    await a.advance(1000);
    assert.equal(a.w.AuthModule.fresh, 1);
    assert.deepEqual(a.bubbles(), ['what is on today', 'You have two jobs.']);
    const b = makeApp();
    b.answers = [{ status: 401 }];
    b.type('what is on today');
    await b.advance(1000);
    b.button('Sign in again').click();
    assert.equal(b.reloads, 1);
});

// ── work that goes on is not a failure ────────────────────────────────────────────────────────────────────
check('a long task: ten minutes of signs of life, then the answer. No line, and the dots stay until then', async () => {
    const a = makeApp();
    const beats = [];
    for (let i = 1; i <= 60; i++) beats.push(10000, { type: 'heartbeat', elapsed: i * 10 });
    a.answers = [[...beats, ...ANSWER]];
    a.type('do the big job');
    await a.advance(590000);
    assert.deepEqual([a.dots(), a.notes().length], [1, 0]);
    await a.advance(20000);
    assert.deepEqual(a.bubbles(), ['do the big job', 'You have two jobs.']);
    assert.deepEqual([a.dots(), a.notes().length], [0, 0]);
});

check('waiting for the job before, or a second try at the server: said under the dots, not a failure', async () => {
    const a = makeApp();
    a.answers = [[{ type: 'queued' }, 1000, { type: 'retrying' }, 1000, ...ANSWER]];
    a.type('and one more thing');
    await a.advance(500);
    assert.match(a.doc.body.querySelector('.tp-tool-status').textContent, /finishing the job before this one/);
    await a.advance(5000);
    assert.deepEqual([a.bubbles().pop(), a.dots(), a.notes().length], ['You have two jobs.', 0, 0]);
});

check('a first part, then more work: the first part stays, the dots say that it goes on, the rest follows', async () => {
    const a = makeApp();
    a.answers = [[{ type: 'delta', text: 'I am looking ' }, { type: 'delta', text: 'into it.' }, { type: 'text_interim', response: 'I am looking into it.' },
        { type: 'subagents_working' }, 5000, { type: 'delta', text: 'Done: 3 bids.' }, { type: 'text_done', response: 'Done: 3 bids.' }, { type: 'no_audio' }]];
    a.type('get me bids');
    await a.advance(1000);
    assert.deepEqual([a.bubbles()[1], a.dots()], ['I am looking into it.', 1]);
    await a.advance(10000);
    assert.deepEqual(a.bubbles(), ['get me bids', 'I am looking into it.', 'Done: 3 bids.']);
    assert.deepEqual([a.dots(), a.notes().length], [0, 0]);
});

check('the answer comes later (deferred): a passing line, the closed transcript stays closed, no Try again', async () => {
    const a = makeApp();
    a.w.TranscriptPanel.hide();
    a.answers = [[{ type: 'text_done', response: '', deferred: true }, { type: 'no_audio', deferred: true }]];
    a.type('book the crew');
    await a.advance(1000);
    assert.equal(a.w.TranscriptPanel.isVisible, false);
    a.w.TranscriptPanel.show();
    assert.match(a.notes().join('|'), /^Still working on it\. The answer will show up here/);
    assert.equal(a.button('Try again'), null);
    assert.equal(a.dots(), 0);
});

check('an answer that only does something (opens a page) or needs no words is not "nothing came back"', async () => {
    for (const response of ['[CANVAS:morning-brief]', 'NO_REPLY']) {
        const a = makeApp();
        a.answers = [[{ type: 'text_done', response }, { type: 'no_audio' }]];
        a.type('open the brief');
        await a.advance(1000);
        assert.deepEqual([a.notes().length, a.dots()], [0, 0], response);
    }
});

// ── a new message, a hang-up ──────────────────────────────────────────────────────────────────────────────
check('a new message cuts the spoken answer: a line under what was said; a complete answer gets no extra bubble', async () => {
    const a = makeApp();
    a.answers = [[{ type: 'delta', text: 'First ' }, { type: 'delta', text: 'half' }, 'silence'], ANSWER];
    a.type('one');
    await a.advance(500);
    a.cm._ttsPlaying = true;
    a.type('two');
    await a.advance(1000);
    assert.equal(a.bubbles()[1], 'First halfStopped here, because you sent a new message.');
    assert.equal(a.bubbles().length, 4);
    const b = makeApp();
    b.answers = [[{ type: 'delta', text: 'All of it.' }, { type: 'text_done', response: 'All of it.' }, 'silence'], ANSWER];
    b.type('one');
    await b.advance(500);
    b.type('two');
    await b.advance(1000);
    assert.deepEqual(b.bubbles(), ['one', 'All of it.', 'two', 'You have two jobs.']);
});

check('in a call the app tries twice by itself (as before) and says so once; then the line with Try again', async () => {
    const a = makeApp();
    a.answers = [ANSWER];
    await a.tapTalk();
    a.answers = [{ status: 502 }];
    a.type('what is on today');
    await a.advance(1000);
    assert.deepEqual(a.notes(), ["That did not get through. I'm trying again."]);
    await a.advance(30000);
    assert.equal(a.sent().length, 3);
    assert.deepEqual(a.notes(), ['Your message was not answered. The app cannot reach its server right now.']);
});

check('hanging up while the answer is on its way: said, without opening anything', async () => {
    const a = makeApp();
    a.answers = [ANSWER];
    await a.tapTalk();
    await a.advance(5000);
    a.answers = [[{ type: 'handshake', ms: 1 }, 'silence']];
    a.type('what is on today');
    await a.advance(1000);
    a.w.TranscriptPanel.hide();
    await a.tapTalk();
    assert.deepEqual([a.lit(), a.dot(), a.w.TranscriptPanel.isVisible], [false, 'idle', false]);
    a.w.TranscriptPanel.show();
    assert.match(a.notes().join('|'), /You ended the call before the answer came/);
});

check('words that could not be handed to the running answer (server fault): said, with Try again', async () => {
    const a = makeApp();
    a.answers = [[{ type: 'handshake', ms: 1 }, 'silence']];
    a.type('one');
    await a.advance(500);
    a.other = (url) => (url.includes('interject') ? Promise.resolve({ ok: false, status: 502, json: async () => ({}) }) : undefined);
    a.type('two');
    await a.advance(500);
    assert.match(a.notes().join('|'), /^Your message may not have reached the assistant\.$/);
    assert.ok(a.button('Try again'));
});

// ── the microphone ────────────────────────────────────────────────────────────────────────────────────────
const CARD = "I can't hear you yet. Allow the microphone for this page, then tap Talk again. Or type below.";
const ended = (a) => {
    assert.deepEqual([a.lit(), a.dot(), a.cm._voiceActive, a.stt.isListening], [false, 'idle', false, false], 'button lit, dot, call on, listening');
    assert.equal(a.doc.getElementById('thought-bubbles').classList.contains('active'), false);
    assert.equal(a.dots(), 0);
    assert.equal(a.doc.getElementById('error-message').classList.contains('visible'), false, '"One moment..." is not true here');
};
for (const [mic, words] of [['denied', CARD], ['missing', /No microphone was found\. Connect one/],
    ['broken', /The microphone did not start\. Try again, or type below/], ['nosr', /This browser cannot turn speech into words\. Open this page in Chrome, or type below/]]) {
    check(`microphone ${mic}: the call does not begin, the button says Talk again and one card stays`, async () => {
        const a = makeApp({ mic });
        a.w.TranscriptPanel.hide();
        await a.tapTalk();
        assert.equal(a.cards().length, 1, 'no card on the screen');
        if (typeof words === 'string') assert.equal(a.cards()[0], words); else assert.match(a.cards()[0], words);
        plain(a.cards()[0]);
        ended(a);
        assert.equal(a.w.TranscriptPanel.isVisible, true, '"type below" needs the box');
        await a.advance(600000);
        assert.equal(a.cards().length, 1, 'the card must stay');
        await a.tapTalk(); await a.tapTalk();
        assert.equal(a.cards().length, 1, 'cards must not stack');
        ended(a);
        a.button('Type instead').click();
        assert.equal(a.cards().length, 0);
        assert.equal(a.doc.activeElement?.id, 'tp-text-input');
    });
}

check('the browser says the page is allowed: then another app has the microphone, and the card says that', async () => {
    const a = makeApp({ mic: 'taken', permission: 'granted' });
    await a.tapTalk();
    assert.deepEqual(a.cards().length, 1);
    assert.match(a.cards()[0], /Another app may be using the microphone/);
});

check('Try again after allowing it: the call runs, the card is gone, and the recognizer is still the same one', async () => {
    const a = makeApp({ mic: 'denied' });
    a.answers = [ANSWER];
    await a.tapTalk();
    a.mic = 'ok';
    a.button('Try again').click();
    await a.advance(3000);
    assert.deepEqual([a.cards().length, a.lit(), a.cm._voiceActive, a.stt.isListening], [0, true, true, true]);
    const made = a.recognizers.length;
    await a.tapTalk(); await a.advance(3000); await a.tapTalk(); await a.advance(3000);
    assert.equal(a.recognizers.length, made, 'speech recognition was made anew');
    assert.equal(a.cm._voiceActive, true);
});

// a call that is on (ptt: with push-to-talk on); trouble: from now on every start of the recognizer fails
const inCall = async ({ ptt = false, ...opts } = {}) => {
    const a = makeApp(opts);
    a.answers = [ANSWER];
    if (ptt) a.w.PTTButton._setPTT(true);
    await a.tapTalk(); await a.advance(5000);
    return a;
};
const trouble = (a, error) => { a.speechError = error; a.stt.recognition.stop(); };
const goesOn = (a, why) => assert.deepEqual([a.cm._voiceActive, a.lit(), a.stt.isListening], [true, true, true], `call on, button lit, listening: ${why}`);

check('a running call gets over single microphone errors, however many there are in a long call', async () => {
    for (const err of ['audio-capture', 'not-allowed']) {
        const a = await inCall();
        for (const ms of [6500, 6500, 6500, 6500, 6500, 3000, 9000]) {      // the last two follow each other more quickly
            a.stt.recognition.onerror({ error: err });
            for (let t = 0; t < ms; t += 500) {
                await a.advance(500);
                assert.deepEqual(a.cards(), [], err);
            }
            goesOn(a, err);
        }
    }
});

check('no microphone for a while during a call: a card says why, the call goes on, and the card goes by itself', async () => {
    for (const [err, words] of [['audio-capture', /No microphone was found\. I keep trying/], ['not-allowed', /Allow the microphone for this page, then tap Try again/],
        ['service-not-allowed', /does not let this page use speech/]]) {
        const a = await inCall(), made = a.recognizers.length;
        a.errorAfter = err === 'audio-capture' ? 900 : 30;      // it seems to be open for a moment each time
        trouble(a, err);
        await a.advance(1500);
        assert.deepEqual(a.cards(), [], 'a short break is not worth a word');
        await a.advance(3500);
        for (let s = 5; s < 15; s++) {
            assert.equal(a.cards().length, 1, `${err}, second ${s}`);
            goesOn(a, err);
            await a.advance(1000);
        }
        assert.match(a.cards()[0], words);
        assert.equal(!!a.button('Try again'), err === 'not-allowed', 'Try again: only where he has to allow something');
        assert.doesNotMatch(a.cards()[0], /tap Talk/, 'that would end the call');
        plain(a.cards()[0]);
        a.speechError = null;
        await a.advance(4000);
        assert.deepEqual(a.cards(), [], 'the microphone is back, the card is still there');
        a.say('hello again');
        await a.advance(3000);
        assert.deepEqual(a.sent(), ['hello again']);
        goesOn(a, err);
        assert.equal(a.recognizers.length, made);
    }
});

check('he closes that card: it does not come back for the same trouble, and it goes with the call', async () => {
    const a = await inCall();
    trouble(a, 'audio-capture');
    await a.advance(5000);
    a.button('Type instead').click();
    await a.advance(20000);
    assert.deepEqual(a.cards(), []);
    goesOn(a, 'closed');
    a.speechError = null;
    await a.advance(5000);
    trouble(a, 'audio-capture');
    await a.advance(5000);
    assert.equal(a.cards().length, 1, 'new trouble');
    a.w.ModeManager.endCall();
    assert.deepEqual(a.cards(), [], 'nobody keeps trying any more');
    ended(a);
});

check('listen mode goes on without a microphone as well', async () => {
    const a = makeApp(), heard = [];
    a.w.ListenPanel.addFinal = (text) => heard.push(text);
    a.w.ModeSelector.select('listen');
    await a.advance(1000);
    trouble(a, 'audio-capture');
    await a.advance(8000);
    assert.match(a.cards().join('|'), /^I can't hear you right now\. No microphone was found/);
    assert.deepEqual([a.w.ModeSelector.currentMode, a.stt.isListening], ['listen', true]);
    a.speechError = null;
    await a.advance(4000);
    assert.deepEqual(a.cards(), []);
    a.say('two by four');
    await a.advance(3000);
    assert.deepEqual(heard, ['two by four']);
});

check('the button is held in a call and there is no microphone: said at once, the call goes on, the next hold works', async () => {
    const a = await inCall({ ptt: true });
    a.speechError = 'audio-capture';
    a.w.PTTButton._activateMic();
    await a.advance(100);
    const button = a.button('Type instead');
    await a.advance(1500);
    assert.ok(button && a.button('Type instead') === button, 'the card is drawn again and again while he holds');
    a.w.PTTButton._releaseMic();
    await a.advance(5000);
    assert.deepEqual(a.cards(), ["I can't hear you yet. No microphone was found. Connect one, then hold the button again. Or type below."]);
    assert.deepEqual([a.cm._voiceActive, a.lit()], [true, true]);
    a.speechError = null;
    a.w.PTTButton._activateMic();
    await a.advance(300);
    a.say('send it to bob');
    await a.advance(700);
    a.w.PTTButton._releaseMic();
    await a.advance(3000);
    assert.deepEqual([a.sent(), a.cards()], [['send it to bob'], []]);
});

check('push-to-talk is switched off in a call and the microphone does not open: it keeps trying until it does', async () => {
    for (const [mic, words, permission] of [['missing', /No microphone was found\. I keep trying/], ['broken', /does not answer\. I keep trying/],
        ['taken', /Another app may be using the microphone\. I keep trying/, 'granted']]) {
        const a = await inCall({ ptt: true, permission });
        a.mic = mic;
        a.w.PTTButton._setPTT(false);
        await a.advance(6000);
        assert.equal(a.cards().length, 1, mic);
        assert.match(a.cards()[0], words);
        assert.deepEqual([a.cm._voiceActive, a.lit()], [true, true], mic);
        const { mediaDevices } = a.w.navigator, open = mediaDevices.getUserMedia;
        let asked = 0;
        mediaDevices.getUserMedia = () => new Promise((ok) => { asked++; a.w.setTimeout(() => ok({ getTracks: () => [{ stop() {} }] }), 5000); });
        a.mic = 'ok';
        await a.advance(6000);
        assert.ok(asked <= 1, `${mic}: asked ${asked} times while the browser had not answered yet`);
        mediaDevices.getUserMedia = open;
        await a.advance(3000);
        assert.deepEqual(a.cards(), [], mic);
        goesOn(a, mic);
    }
});

check('the same, and the microphone is not allowed: the browser is asked again only when he says so', async () => {
    const a = await inCall({ ptt: true });
    a.mic = 'denied';
    a.w.PTTButton._setPTT(false);
    await a.advance(1000);
    const asked = a.gum;
    await a.advance(20000);
    assert.equal(a.gum, asked);
    assert.deepEqual(a.cards(), ["I can't hear you right now. Allow the microphone for this page, then tap Try again. Or type below."]);
    a.button('Try again').click();
    await a.advance(1000);
    assert.deepEqual([a.gum, a.cards().length], [asked + 1, 1], 'still not allowed: the card comes back');
    a.mic = 'ok';
    a.button('Try again').click();
    await a.advance(5000);
    assert.deepEqual(a.cards(), []);
    goesOn(a, 'allowed now');
});

check('the speech service does not answer: said once, the call goes on trying', async () => {
    const a = makeApp();
    a.answers = [ANSWER];
    await a.tapTalk(); await a.advance(5000);
    a.speechError = 'network';
    a.stt.recognition.stop();
    await a.advance(60000);
    assert.equal(a.notes().filter((n) => /can't hear you right now/.test(n)).length, 1);
    assert.deepEqual([a.cards().length, a.cm._voiceActive], [0, true]);
    a.notes().forEach(plain);
});

check('push-to-talk with the microphone refused: the same card, and holding the button again is the way back', async () => {
    const a = makeApp({ mic: 'denied' });
    a.w.PTTButton._setPTT(true);
    a.w.PTTButton._activateMic();
    await a.advance(200);
    a.w.PTTButton._releaseMic();
    await a.advance(8000);
    assert.deepEqual(a.cards(), ["I can't hear you yet. Allow the microphone for this page, then hold the button again. Or type below."]);
    a.button('Try again').click();
    await a.advance(200);
    assert.equal(a.cards().length, 1, 'still refused: the card comes back');
    a.mic = 'ok';
    a.button('Try again').click();
    await a.advance(200);
    assert.deepEqual([a.cards().length, a.notes()], [0, ['The microphone works now. Hold the button and speak.']]);
    const b = makeApp({ mic: 'nosr' });
    b.w.PTTButton._activateMic();
    await b.advance(200);
    assert.match(b.cards().join('|'), /cannot turn speech into words/);
});

check('wake word with the microphone refused: the card; blocked by push-to-talk: a line that says what to do', async () => {
    const a = makeApp({ mic: 'denied' });
    await a.w.toggleWakeWord();
    await a.advance(200);
    assert.deepEqual(a.cards(), ["I can't hear you yet. Allow the microphone for this page, then turn the wake word on again. Or type below."]);
    const b = makeApp();
    b.w.PTTButton._setPTT(true);
    await b.w.toggleWakeWord();
    assert.match(b.notes().join('|'), /wake word cannot listen while push-to-talk is on/);
    const c = makeApp();                      // switching it on and off again is no problem at all
    await c.w.toggleWakeWord(); await c.w.toggleWakeWord();
    assert.deepEqual([c.cards().length, c.notes().length], [0, 0]);
});

check('quick taps on the wake button: it listens, the button is lit, and nobody asks for the microphone he has allowed', async () => {
    const r = room(), { mediaDevices } = r.w.navigator, open = mediaDevices.getUserMedia;
    mediaDevices.getUserMedia = async () => { await new Promise((ok) => r.later(ok, 200)); return open(); };     // a browser takes a moment
    const tap = async (ms) => { r.w.toggleWakeWord(); await r.app.advance(ms); };
    const is = (on, when) => assert.deepEqual([r.app.cards(), r.w.document.getElementById('wake-button').classList.contains('listening'), r.w.wakeDetector.isListening, r.listens(), r.recognizers.length],
        [[], on, on, on ? 1 : 0, 1], when);
    await tap(80); await tap(5000);
    is(true, 'a second tap while the microphone is opening');
    await tap(80); await tap(5000);
    is(true, 'off, and on again while it is still stopping');
    await tap(5000);
    is(false, 'off');
    const b = makeApp({ mic: 'broken' });                      // a start that really fails is said, and it is not a permission
    await b.w.toggleWakeWord();
    await b.advance(200);
    assert.deepEqual([b.cards(), b.w.wakeDetector.isListening], [["I can't hear you yet. The microphone did not start. Try again, or type below."], false]);
});

check('listen mode with the microphone refused, or it does not start and gives no reason: the card, and back to normal mode', async () => {
    for (const [mic, says] of [['denied', /then start listening again/], ['broken', /^I can't hear you yet\. The microphone did not start\./]]) {
        const a = makeApp({ mic });
        a.w.ModeSelector.select('listen');
        await a.advance(200);
        assert.equal(a.w.ModeSelector.currentMode, 'normal');
        await a.advance(5000);
        assert.match(a.cards().join('|'), says);        // it stays until he has read it
    }
});

check('a call with push-to-talk on is a call: the button ends it, and push-to-talk stays on', async () => {
    const a = makeApp();
    a.answers = [ANSWER];
    a.w.PTTButton._setPTT(true);
    await a.tapTalk(); await a.advance(5000);
    assert.deepEqual([a.lit(), a.cm._voiceActive, a.cards().length], [true, true, 0]);
    await a.tapTalk();
    assert.deepEqual([a.lit(), a.cm._voiceActive, a.dot(), a.stt._micMuted], [false, false, 'idle', true]);
});

check('a call that ends normally leaves the button dark and the dot grey', async () => {
    const a = makeApp();
    a.answers = [ANSWER];
    await a.tapTalk(); await a.advance(5000);
    assert.equal(a.lit(), true);
    await a.tapTalk();
    ended(a);
    assert.deepEqual([a.cards().length, a.notes().length], [0, 0]);
});

// ── a song that is not made ──────────────────────────────────────────────────────────────────────────────────────────
// Before: the page itself spoke a fixed sentence ("Heads up, that song didn't go through."), and a banner showed the raw
// text of the song service. Now it is written, and the assistant says it (tests/test_suno_submit_rejection.py).
const reply = (body, status = 200) => async () => ({ ok: status < 400, status, json: async () => { if (body === null) throw new SyntaxError('not JSON'); return body; } });

// order: what the server answers when a song is ordered
function withSongs(order, opts = {}) {
    let played = 0;
    const a = makeApp({
        ...opts,
        browser: { URLSearchParams, Audio: class { constructor() { played++; } async play() {} } },
        pieces: (run) => {
            run(moduleCode('src/core/songJobs.js', '_songs') + '\nvar SongJobs = _songs.SongJobs;', 'songJobs.js');
            run(cut('        // ===== SUNO AI SONG GENERATION MODULE =====', '        // ===== VISUALIZER MODULE =====').replace('const SunoModule', 'var SunoModule'), 'songs');
        },
    });
    a.other = (url) => (!/\/api\/suno/.test(url) ? undefined : /action=active/.test(url) ? reply({ jobs: [] })() : order());
    a.songs = a.w.SunoModule;
    a.songs.init();
    a.w.TranscriptPanel.hide();
    a.aloud = () => a.posts.filter((p) => /tts/.test(p.url)).length + played;
    a.banner = () => { const b = a.doc.getElementById('suno-status'); return b.style.display === 'none' ? null : b.textContent; };
    return a;
}
const ORDERS = [
    ['Your song "Roof Song"', (m) => m.generate('a song for the crew | title:Roof Song')],
    ['Your song', (m) => m.generate('a song for the crew')],
    ['Your jingle "Birchwater"', (m) => m.generateJingle('Birchwater')],
];

check('a song the server refuses: written, the transcript opens, the reason is for the record only, the page speaks nothing', async () => {
    for (const [name, order] of ORDERS) {
        const a = withSongs(reply({ action: 'error', response: 'Suno: The current credits are insufficient. Please top up.' }));
        order(a.songs);
        await a.advance(2000);
        const line = `${name} was not made. Ask the assistant about it.`;
        assert.deepEqual(a.notes(), [line]);
        assert.equal(a.banner(), line);
        plain(line);
        assert.equal(a.w.TranscriptPanel.isVisible, true, 'the transcript stayed closed');
        assert.match(a.w.ActionConsole.lines.join(), /credits are insufficient/);
        await a.advance(60000);
        assert.equal(a.aloud(), 0, 'the page spoke');
        assert.equal(a.banner(), null, 'the banner stays');
    }
});

check('an order that does not get through: the line says why and what to do', async () => {
    const lost = async () => { throw new TypeError('Failed to fetch'); };
    for (const [answer, online, words] of [
        [lost, false, /was not ordered\. You have no internet connection right now\. Ask for it again later\.$/],
        [lost, true, /may not have been ordered\. The app cannot reach its server right now\. Ask for it again later\.$/],
        [reply(null, 502), true, /may not have been ordered\. The app cannot reach its server/],
        [reply({ error: 'x' }, 500), true, /was not ordered\. The app had a problem on its side\./],
        [reply({ error: 'x' }, 429), true, /was not ordered\. Too many messages .* Then ask for it again\.$/],
        [reply({ error: 'x' }, 401), true, /was not ordered\. You are signed out\. Sign in again, then ask for it once more\.$/],
    ]) {
        for (const [name, order] of ORDERS) {
            const a = withSongs(answer, { online });
            order(a.songs);
            await a.advance(60000);
            assert.equal(a.notes().length, 1, JSON.stringify(a.notes()));
            assert.ok(a.notes()[0].startsWith(name + ' '), a.notes()[0]);
            assert.match(a.notes()[0], words);
            plain(a.notes()[0]);
            assert.equal(a.aloud(), 0, 'the page spoke');
        }
    }
});

check('a song that fails while it is made, or is ready: written once, not spoken; another page only writes it down', async () => {
    const a = withSongs(reply({ action: 'generating', job_id: 'mine' }));
    a.songs.generate('a song for the crew | title:Roof Song');
    await a.advance(1000);
    for (let i = 0; i < 2; i++) a.songs.jobs.onFrame({ event: 'failed', job_id: 'mine', reason: 'SENSITIVE_WORD_ERROR' });
    assert.deepEqual(a.notes(), ['Your song "Roof Song" was not made. Ask the assistant about it.']);
    assert.equal(a.w.TranscriptPanel.isVisible, true);
    const b = withSongs(reply({}));
    b.songs.jobs.onFrame({ event: 'failed', job_id: 'other', title: 'Truck Song', kind: 'song' });
    b.songs.jobs.onFrame({ event: 'done', job_id: 'third', title: 'Van Song', kind: 'song' });
    assert.equal(b.w.TranscriptPanel.isVisible, false, 'it opened on a page that did not ask');
    b.w.TranscriptPanel.show();
    assert.deepEqual(b.notes(), ['Your song "Truck Song" was not made. Ask the assistant about it.']);
    assert.deepEqual(b.bubbles(), ['Song ready: "Van Song"']);
    const c = withSongs(reply({ action: 'generating', job_id: 'mine' }));
    c.songs.generate('a song for the crew | title:Roof Song');
    await c.advance(1000);
    c.songs.jobs.onFrame({ event: 'done', job_id: 'mine' });
    assert.deepEqual(c.bubbles(), ['Your song "Roof Song" is ready. Just say play it to hear it.']);
    for (const page of [a, b, c]) { await page.advance(60000); assert.equal(page.aloud(), 0, 'the page spoke'); }
});

check('the page has no sentence of its own for the voice', async () => {
    assert.doesNotMatch(SRC, /api\/tts\/generate|speechSynthesis|SpeechSynthesisUtterance/);
    assert.doesNotMatch(SRC, /VoiceSession|\/adapters\//);      // ten fixed greetings are in there; the app does not load them
});

// ── the list of faces ───────────────────────────────────────────────────────────────────────────────────────────────
// Before: asked for at every start, before the sign-in was there (a sure 401), for a line that no page has any more. And
// the panel called a list that did not come "No faces registered", and a photo the server refused "Photo saved".
check('the private list of faces is asked for when he opens it; not loaded is not "none", not saved is not "saved"', async () => {
    const a = makeApp({
        html: '<div id="face-panel"><ul id="fp-face-list"></ul><div id="fp-status"></div></div><button id="face-button"></button>',
        pieces: (run) => run(cut('        // ===== FACE RECOGNITION MODULE =====', '        // ===== MODE SELECTOR (mode-button) ====='), 'faces'),
    });
    let status = 401;
    a.other = (url) => (/\/api\/faces/.test(url) ? reply(status === 200 ? { faces: [{ name: 'Dana', photo_count: 2 }] } : { error: 'x' }, status)() : undefined);
    const text = (id) => a.doc.getElementById(id).textContent;
    const open = async () => { a.w.FacePanel.hide(); a.w.FacePanel.show(); await a.settle(); };
    await a.advance(5000);
    assert.deepEqual(a.posts.filter((p) => /api\/faces/.test(p.url)), [], 'asked for at the start');
    await open();
    assert.equal(text('fp-face-list'), 'The list could not be loaded just now. Close this and open it again.');
    await a.w.FacePanel._savePhoto('Dana', 'data:,x');
    assert.equal(text('fp-status'), 'The photo was not saved. Please try again.');
    status = 200;                                                                // signed in by now
    await open();
    assert.match(text('fp-face-list'), /Dana.*2 photos/);
    await a.w.FacePanel._savePhoto('Dana', 'data:,x');
    assert.equal(text('fp-status'), 'Photo saved');
});

check('a name in the faces panel is shown letter for letter, and its cross removes just that one', async () => {
    const a = makeApp({
        html: '<div id="face-panel"><ul id="fp-face-list"></ul><div id="fp-status"></div></div><button id="face-button"></button>',
        pieces: (run) => run(cut('        // ===== FACE PANEL (Edge Tab) =====', '        // ===== MODE SELECTOR (mode-button) ====='), 'faces'),
    });
    const names = ["Sean O'Neil", 'Dana "Dee" & Co', '<b>Sam</b>', "x');alert(1);('", '"><img src=x onerror=alert(1)>', '&#39;'];
    const gone = [];
    a.other = (url, init) => { if (init?.method === 'DELETE') gone.push(url); return /\/api\/faces/.test(url) ? reply({ faces: names.map((name) => ({ name, photo_count: 1 })) })() : undefined; };
    a.w.FacePanel.show();
    await a.settle();
    const rows = a.doc.getElementById('fp-face-list').children;
    assert.deepEqual(rows.map((li) => li.children[0].textContent), names);
    assert.deepEqual(rows.map((li) => [li.children.map((e) => e.tagName).join(), li.children[0].children.length]), names.map(() => ['SPAN,SPAN,BUTTON', 0]), 'a name became a tag');
    a.w.confirm = () => true;
    for (const cross of rows.map((li) => li.children[2])) {
        assert.equal(cross.getAttribute('onclick'), 'FacePanel.deleteFace(this.dataset.name)', 'a name stands in the code');
        await a.w.FacePanel.deleteFace(cross.dataset.name);
    }
    assert.deepEqual(gone, names.map((name) => `/api/faces/${encodeURIComponent(name)}`));
});

// ── every line of the app itself ──────────────────────────────────────────────────────────────────────────
check('all lines the app writes: plain words, or kept for the record only', async () => {
    const calls = [...SRC.matchAll(/this\.addSystemMessage\(((?:'(?:[^'\\]|\\.)*'|`[^`]*`))([^;]*);/g)];
    assert.ok(calls.length >= 9, 'found only ' + calls.length);
    let shown = 0;
    for (const [, text, rest] of calls) {
        if (/quiet: true/.test(rest)) continue;
        shown++;
        plain(text.slice(1, -1).replace(/\\'/g, "'"));
    }
    assert.ok(shown >= 5, 'shown: ' + shown);
    assert.equal((SRC.match(/addSystemMessage\(lostMsg\)|One moment — reconnecting…'\);/g) || []).length, 0, 'untrue causes are still there');
});

check('all kinds of failure and all cards: plain words', async () => {
    const { w } = makeApp();
    for (const k of w.OwnerNotice.FAILURE_KINDS) for (const partly of [false, true]) plain(w.OwnerNotice.answerText(k, { partly }).text);
    for (const k of ['refused', 'missing', 'taken', 'unsupported', 'service', 'unknown']) {
        for (const s of ['call', 'ptt', 'wake', 'listen']) for (const apple of [false, true]) plain(w.OwnerNotice.micText(k, s, apple));
    }
});

// ── the sign-in check ─────────────────────────────────────────────────────────────────────────────────────
{
    let status = 200, offline = false, token = 'made-up';
    const gates = [];
    const page = makeApp();
    const Clerk = { session: { getToken: async () => token } };
    const fetch = async () => { if (offline) throw new Error('offline'); return { status, ok: status < 300 }; };
    const auth = new Function('Clerk', 'fetch', 'CONFIG', 'console', 'document', 'window', 'location',
        'return {' + cut('async _checkAllowlist() {', 'async getToken()') + '}')(Clerk, fetch, { serverUrl: '' }, { warn() {} }, page.doc, page.w, {});
    for (const [s, want] of [[200, true], [403, false], [401, null], [429, null], [500, null], [502, null]]) {
        check(`sign-in check answers ${s}: ${want === null ? 'could not check' : want ? 'may in' : 'may not'}`, async () => {
            status = s;
            assert.equal(await auth._checkAllowlist(), want);
        });
    }
    check('sign-in check without internet, or before the sign-in is ready: could not check', async () => {
        offline = true;
        assert.equal(await auth._checkAllowlist(), null);
        offline = false; status = 200; token = null;
        assert.equal(await auth._checkAllowlist(), null);
    });
    check('both ways to sign in tell "could not check" from "may not"', async () => {
        assert.equal(SRC.split('allowed === null').length, 3);
    });
    check('"could not check" says so and offers Try again; the refusal promises no waiting list and shows the address as text', async () => {
        page.w.AGENT_CONFIG = { clientName: 'Birch & <b>Water</b>' };
        auth._showAuthErrorGate();
        const e = page.doc.getElementById('auth-error-gate');
        assert.match(e.textContent, /We could not check your sign-in/);
        assert.ok(e.textContent.includes('Birch & <b>Water</b>'), 'the name of his business');
        assert.ok(e.querySelectorAll('button').some((b) => b.textContent === 'Try again'));
        auth._showWaitlistGate({ primaryEmailAddress: { emailAddress: 'a<img src=x onerror=boom()>@example.com' } });
        const g = page.doc.getElementById('waitlist-gate');
        assert.ok(!/waitlist|waiting list|reach out|in development/i.test(g.textContent), g.textContent);
        assert.match(g.textContent, /This sign-in cannot open this app/);
        assert.deepEqual(g.querySelectorAll('button').map((b) => b.textContent), ['Sign out', 'Try again']);
        assert.equal(g.querySelectorAll('img, b').length, 0);
        assert.ok(g.textContent.includes('a<img src=x onerror=boom()>@example.com'));
        gates.push(e, g);
    });
}

finish();

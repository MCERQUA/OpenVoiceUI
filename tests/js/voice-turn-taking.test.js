// voice-turn-taking.test.js — when a spoken turn ends, and that no word around a reply is lost.
//
//   node tests/js/voice-turn-taking.test.js
//
// Runs the real DeepgramStreamingSTT and WebSpeechSTT on a fake clock.
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const { room } = require('./voice-room.js');

const DIR = process.env.PROVIDERS || path.join(__dirname, '..', '..', 'src', 'providers');

function clock() {
  let now = 1e6, seq = 0;
  const timers = new Map();
  const add = (fn, ms, every) => { timers.set(++seq, { at: now + Math.max(0, ms || 0), fn, every }); return seq; };
  return {
    now: () => now,
    setTimeout: (fn, ms) => add(fn, ms),
    setInterval: (fn, ms) => add(fn, ms, ms),
    clear: (id) => { timers.delete(id); },
    async advance(ms) {
      const end = now + ms;
      for (;;) {
        for (let i = 0; i < 6; i++) await null;
        const next = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at || a[0] - b[0])[0];
        if (!next) break;
        const [id, t] = next;
        now = Math.max(now, t.at);
        if (t.every) t.at = now + t.every; else timers.delete(id);
        t.fn();
      }
      now = end;
      for (let i = 0; i < 6; i++) await null;
    },
  };
}

function sandboxFor(c, extra) {
  const D = class extends Date { static now() { return c.now(); } };
  const box = {
    console: { log() {}, warn() {}, error() {} }, Date: D, URLSearchParams,
    setTimeout: c.setTimeout, clearTimeout: c.clear, setInterval: c.setInterval, clearInterval: c.clear,
    navigator: { userAgent: 'test', mediaDevices: { getUserMedia: async () => ({ active: true, getTracks: () => [{ stop() {} }] }) } },
    fetch: async () => ({ ok: true, json: async () => ({ token: 't' }) }),
    ...extra,
  };
  box.globalThis = box;
  vm.createContext(box);
  return box;
}
const source = (f) => fs.readFileSync(path.join(DIR, f), 'utf8').replace(/^import .*$/gm, '').replace(/^export \{[^}]*\};?\s*$/m, '');

async function deepgram() {
  const c = clock();
  const sockets = [];
  class WS {
    constructor() { this.readyState = 0; this.audio = []; this.asked = []; sockets.push(this); }
    addEventListener() {}
    send(d) { if (typeof d === 'string') this.asked.push(JSON.parse(d).type); else this.audio.push(new Int16Array(d)[0]); }
    close() { this.readyState = 3; }
    open() { this.readyState = 1; this.onopen({}); }
    say(transcript, o = {}) {
      this.onmessage({ data: JSON.stringify({ type: 'Results', is_final: !o.interim, speech_final: !!o.end, start: o.start, channel: { alternatives: [{ transcript, words: o.words }] } }) });
    }
    event(type) { this.onmessage({ data: JSON.stringify({ type }) }); }
  }
  Object.assign(WS, { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 });
  const box = sandboxFor(c, {
    WebSocket: WS, window: { location: { origin: 'http://test' } },
    AudioContext: class {
      constructor() { this.state = 'running'; this.destination = {}; }
      resume() { return Promise.resolve(); } close() { return Promise.resolve(); }
      createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
      createScriptProcessor() { return { connect() {}, disconnect() {}, onaudioprocess: null }; }
    },
    WebSpeechSTT: class { constructor() { throw new Error('fell back to WebSpeech'); } },
  });
  vm.runInContext(source('DeepgramStreamingSTT.js') + '\nglobalThis.C = DeepgramStreamingSTT;', box);
  const stt = new box.C({ serverUrl: 'http://test' });
  const sent = [], shown = [];
  stt.onResult = (t) => sent.push(t);
  stt.onListenFinal = (t, o) => shown.push([t, !!(o && o.tail)]);
  const p = stt.start();
  await c.advance(5);
  sockets[0].open();
  await c.advance(5);
  assert.strictEqual(await p, true);
  const hear = (v) => stt._processorNode.onaudioprocess({ inputBuffer: { getChannelData: () => new Float32Array(4096).fill(v) } });
  return { c, stt, ws: sockets[0], sent, shown, hear, sockets };
}

function webspeech() {
  const c = clock();
  const engines = [];
  class SR { constructor() { engines.push(this); } start() {} stop() {} abort() { this.aborted = true; } }
  const box = sandboxFor(c, { window: { SpeechRecognition: SR } });
  vm.runInContext(source('WebSpeechSTT.js') + '\nglobalThis.C = WebSpeechSTT;', box);
  const stt = new box.C();
  const sent = [];
  stt.onResult = (t) => sent.push(t);
  return { c, stt, sent, engines, start: async () => { await stt.start(); return (words, final) => {
    const r = [{ transcript: words }]; r.isFinal = final;
    engines[0].onresult({ resultIndex: 0, results: [r] });
  }; } };
}

const cases = [];
const check = (name, fn) => cases.push([name, fn]);

check('Deepgram: a pause of 3 seconds does not end the turn, 3.5 seconds do', async () => {
  const r = await deepgram();
  r.ws.say('I would like', { end: true });          // Deepgram: 500 ms of quiet
  await r.c.advance(500); r.ws.event('UtteranceEnd');
  await r.c.advance(2000);                          // 3.0 s of quiet
  assert.deepStrictEqual(r.sent, []);
  r.ws.say('two more', { interim: true });
  await r.c.advance(400);
  r.ws.say('two more quotes', { end: true });
  await r.c.advance(2900);
  assert.deepStrictEqual(r.sent, []);
  await r.c.advance(200);
  assert.deepStrictEqual(r.sent, ['I would like two more quotes']);
});

check('Deepgram: the silence setting counts, and an older longer accumulation setting still does', async () => {
  const r = await deepgram();
  r.stt.silenceDelayMs = 1500;
  r.ws.say('short pause please', { end: true });
  await r.c.advance(950); assert.deepStrictEqual(r.sent, []);
  await r.c.advance(100); assert.deepStrictEqual(r.sent, ['short pause please']);
  r.stt.resetProcessing();
  r.stt.accumulationDelayMs = 3000;
  r.ws.say('longer pause please', { end: true });
  await r.c.advance(2900); assert.strictEqual(r.sent.length, 1);
  await r.c.advance(200); assert.strictEqual(r.sent.length, 2);
});

check('Deepgram: a voice heard again just before the end holds the turn open; noise does not for ever', async () => {
  const r = await deepgram();
  r.ws.say('the address is', { end: true });
  await r.c.advance(2900);
  r.ws.event('SpeechStarted');
  await r.c.advance(900);
  r.ws.say('twelve main street', { end: true });
  await r.c.advance(3100);
  assert.deepStrictEqual(r.sent, ['the address is twelve main street']);
  r.stt.resetProcessing();
  r.ws.say('noisy room here', { end: true });
  for (let i = 0; i < 20; i++) { await r.c.advance(500); r.ws.event('SpeechStarted'); }
  assert.strictEqual(r.sent[1], 'noisy room here');
});

check('Deepgram: words that never became final are asked for, and sent even if no answer comes', async () => {
  const r = await deepgram();
  r.ws.say('call him back', { interim: true });
  await r.c.advance(3500);
  assert.ok(r.ws.asked.includes('Finalize'));
  r.ws.say('call him back today');
  assert.deepStrictEqual(r.sent, ['call him back today']);
  r.stt.resetProcessing();
  r.ws.say('and tell me', { interim: true });
  await r.c.advance(4300);
  assert.strictEqual(r.sent[1], 'and tell me');
});

check('Deepgram: said just before the reply sounds: kept, shown, and sent with what follows', async () => {
  const r = await deepgram();
  r.ws.say('one more thing', { end: true });
  await r.c.advance(300);
  r.stt.mute();
  assert.ok(r.ws.asked.includes('Finalize'));
  r.ws.say('about the roof');                       // the words Deepgram still owed
  await r.c.advance(6000);
  r.ws.say('this is the reply itself');             // later: not him
  assert.deepStrictEqual(r.sent, []);
  assert.deepStrictEqual(r.shown.map(([, tail]) => tail), [false, true]);
  r.stt.resume();
  await r.c.advance(1000);
  r.ws.say('is it done', { end: true });
  await r.c.advance(3100);
  assert.deepStrictEqual(r.sent, ['one more thing about the roof is it done']);
});

check('Deepgram: owed words that come 6 seconds after the reply began are kept; dropped ones are not', async () => {
  for (const drop of [false, true]) {
    const r = await deepgram();
    for (let i = 0; i < 8; i++) r.hear(0.1);         // two seconds of audio
    r.ws.say('one more thing', { end: true, start: 0 });
    await r.c.advance(300);
    if (drop) r.stt.dropWords();
    r.stt.mute();
    await r.c.advance(6000);
    r.ws.say('about the roof', { start: 1.2 });
    r.ws.say('from later on', { start: 2.5 });       // no audio of this was sent
    r.stt.resume();
    await r.c.advance(1000);
    r.ws.say('is it done', { end: true, start: 2.6 });
    await r.c.advance(3100);
    assert.deepStrictEqual(r.sent, [drop ? 'is it done' : 'one more thing about the roof is it done']);
  }
});

check('Deepgram: the first word after the reply is not lost, the reply itself is not sent', async () => {
  const r = await deepgram();
  r.stt.mute();
  r.hear(0.1); await r.c.advance(256); r.hear(0.1);
  await r.c.advance(300);
  const over = r.c.now();
  await r.c.advance(256); r.hear(0.5);
  await r.c.advance(44);
  assert.deepStrictEqual(r.ws.audio, []);
  r.stt.resume({ since: over });
  assert.strictEqual(r.ws.audio.length, 1);
  assert.ok(r.ws.audio[0] > 16000);
});

check('Deepgram: speech is written down while the assistant thinks (after resetProcessing)', async () => {
  const r = await deepgram();
  r.ws.say('what is the weather', { end: true });
  await r.c.advance(3100);
  r.stt.resetProcessing();
  r.ws.say('in Toronto I mean', { end: true });
  await r.c.advance(3100);
  assert.deepStrictEqual(r.sent, ['what is the weather', 'in Toronto I mean']);
});

check('Deepgram: nothing is sent after hang-up, and listen mode words can be dropped', async () => {
  const r = await deepgram();
  r.ws.say('never mind then', { end: true });
  r.stt.dropWords();
  await r.c.advance(5000);
  r.ws.say('good bye then', { end: true });
  r.stt.stop();
  await r.c.advance(5000);
  assert.deepStrictEqual(r.sent, []);
});

check('Deepgram: a final that comes after its interim words were taken brings no word twice', async () => {
  const r = await deepgram();
  r.ws.say('check the gate', { interim: true, start: 1 });
  r.stt.mute();
  await r.c.advance(900);
  r.stt.resume();
  await r.c.advance(100);
  r.ws.say('check the gate', { start: 1 });
  await r.c.advance(4000);
  assert.deepStrictEqual(r.sent, ['check the gate']);
  r.stt.resetProcessing();
  r.ws.say('call the roofer', { interim: true, start: 9 });
  await r.c.advance(4300);                          // sent as it was heard
  assert.strictEqual(r.sent[1], 'call the roofer');
  r.stt.resetProcessing();
  r.ws.say('call the roofer', { start: 9 });
  await r.c.advance(4000);
  assert.strictEqual(r.sent.length, 2);
  r.ws.say('and the painter', { start: 14 });
  await r.c.advance(4000);
  assert.deepStrictEqual(r.sent.slice(2), ['and the painter']);
});

check('Deepgram: he goes on while the last words are being asked for; an empty final loses nothing', async () => {
  const r = await deepgram();
  r.ws.say('the first part', { interim: true, start: 1 });
  await r.c.advance(3501);
  r.ws.event('SpeechStarted');
  await r.c.advance(200);
  r.ws.say('the first part', { start: 1 });
  assert.deepStrictEqual(r.sent, []);
  r.ws.say('and the second', { start: 5, end: true });
  await r.c.advance(3100);
  assert.deepStrictEqual(r.sent, ['the first part and the second']);
  r.stt.resetProcessing();
  r.ws.say('please call bob', { interim: true, start: 12 });
  await r.c.advance(3600);
  r.ws.say('', { start: 12 });
  await r.c.advance(4000);
  assert.strictEqual(r.sent[1], 'please call bob');
});

check('Deepgram: the block in which the voice ends is cut there; listen mode words that come late are not sent', async () => {
  const r = await deepgram();
  r.stt.mute();
  await r.c.advance(400); r.hear(0.5);              // from 144 to 400 ms
  await r.c.advance(100);
  const bytes = []; const send = r.ws.send.bind(r.ws);
  r.ws.send = (d) => { if (typeof d !== 'string') bytes.push(d.byteLength); send(d); };
  r.stt.resume({ since: r.c.now() - 260 });         // the voice was over at 240 ms
  assert.deepStrictEqual(bytes, [160 * 32]);
  for (let i = 0; i < 8; i++) r.hear(0.1);          // two seconds
  r.ws.say('two by four', { interim: true, start: 0.5 });
  r.stt.dropWords();
  r.ws.say('two by four', { start: 0.5 });
  await r.c.advance(5000);
  assert.deepStrictEqual(r.sent, []);
  r.ws.say('what is on the list', { start: 2.5, end: true });
  await r.c.advance(3100);
  assert.deepStrictEqual(r.sent, ['what is on the list']);
});

check('Deepgram: a late final that is worded otherwise brings only what was said after the words that were sent', async () => {
  const at = (...w) => w.map(([word, start, end]) => ({ word, start, end }));
  for (const [first, until, then, words, rest] of [
    ['one hundred', 1.8, '100 dollars', at(['100', 1, 1.8], ['dollars', 1.9, 2.4]), 'dollars'],
    ['call back', 1.8, 'please call back today', at(['please', 0.6, 0.9], ['call', 1, 1.3], ['back', 1.4, 1.8], ['today', 1.9, 2.3]), 'today'],
    ['send it', 0, 'send it now', undefined, 'now'],
  ]) {
    const r = await deepgram();
    r.ws.say(first, { interim: true, start: 0.5, words: until ? at([first, 1, until]) : undefined });
    await r.c.advance(4300);
    r.stt.resetProcessing();
    r.ws.say(then, { start: 0.5, words });
    await r.c.advance(4000);
    assert.deepStrictEqual(r.sent, [first, rest]);
  }
});

check('Deepgram: what was recorded in listen mode while the connection was away is not sent later', async () => {
  const r = await deepgram();
  r.ws.readyState = 0;                              // connecting again
  r.hear(0.5);
  r.stt.dropWords();
  r.ws.audio.length = 0;
  r.ws.open();
  assert.deepStrictEqual(r.ws.audio, []);
});

check('Deepgram: what the app refuses as its own voice is refused in the browser engine behind it too', async () => {
  const r = await deepgram();
  r.stt.onListenFinal = (text) => (text === 'shall I send it' ? false : undefined);
  r.stt._fallback = {};
  r.stt._syncFallbackCallbacks();
  assert.strictEqual(r.stt._fallback.onListenFinal('shall I send it'), false);
  r.ws.say('shall I send it', { start: 1 });
  r.ws.say('no wait', { start: 3 });
  await r.c.advance(4000);
  assert.deepStrictEqual(r.sent, ['no wait']);
});

check('WebSpeech: words are kept when the recogniser ends by itself, and none are sent after hang-up', async () => {
  const w = webspeech();
  const says = await w.start();
  says('please bring', true);
  says('blue', false);
  w.engines[0].onend();
  await w.c.advance(3600);
  assert.deepStrictEqual(w.sent, ['please bring blue']);
  w.stt.resetProcessing();
  w.stt.stop();
  says('good bye', true);
  await w.c.advance(5000);
  assert.strictEqual(w.sent.length, 1);
});

check('WebSpeech: 3.5 seconds by default, and words from before the reply are kept', async () => {
  const w = webspeech();
  const says = await w.start();
  says('hello there', true);
  await w.c.advance(3400); assert.deepStrictEqual(w.sent, []);
  await w.c.advance(200); assert.deepStrictEqual(w.sent, ['hello there']);
  w.stt.resetProcessing();
  says('and also', false);
  w.stt.mute();
  says('the reply', true);
  await w.c.advance(5000);
  assert.strictEqual(w.sent.length, 1);
  w.stt.resume();
  await w.c.advance(3600);
  assert.deepStrictEqual(w.sent, ['hello there', 'and also']);
});

check('app: words said while the assistant thinks are heard and handed over; the reply is not broken off', async () => {
  for (const takes of [true, false]) {
    const r = room();
    r.app.answers = [r.answer(['Good morning.', 1]), r.answer(['It is sunny.', 2], { think: 9000 }), r.answer(['Okay.', 0.5])];
    r.app.other = (url) => (/interject/.test(url) ? Promise.resolve({ ok: true, json: async () => ({ delivered: takes, lane: 'steer' }) }) : undefined);
    await r.call(6000);
    r.says('what is the weather');
    await r.app.advance(3500);
    r.says('in Toronto I mean');
    await r.app.advance(20000);
    const handed = r.app.posts.filter((p) => /interject/.test(p.url)).map((p) => p.body.message);
    assert.deepStrictEqual(handed, ['in Toronto I mean']);
    assert.deepStrictEqual(r.app.sent(), takes ? ['what is the weather'] : ['what is the weather', 'in Toronto I mean']);
    assert.ok(r.shown().includes('It is sunny.'));
    assert.strictEqual(r.openWhileVoice, 0);
  }
});

check('app: words that end between the written reply and its voice wait: the voice is heard first, every time', async () => {
  const r = room();
  const late = (text) => [250, { type: 'delta', text }, { type: 'text_done', response: text }, 5000, r.answer([text, 2])[3], 30, 'end'];
  r.app.answers = [r.answer(['Good morning.', 1]), late('First.'), r.answer(['Okay.', 1]), late('Second.'), r.answer(['Okay.', 1])];
  await r.call(6000);
  for (const [ask, more] of [['what is the weather', 'in Toronto I mean'], ['what is on the list', 'for tomorrow I mean']]) {
    const voices = r.overs, before = r.app.sent().length;
    r.says(ask);
    await r.app.advance(3500);
    r.says(more);
    await r.app.advance(3500);
    assert.deepStrictEqual(r.app.sent().slice(before), [ask]);
    await r.app.advance(12000);
    assert.deepStrictEqual(r.app.sent().slice(before), [ask, more]);
    assert.strictEqual(r.overs - voices, 2, 'both replies are spoken');
  }
});

check('app: a voice that takes 25 seconds is still heard before the words that wait for it', async () => {
  const r = room();
  r.app.answers = [r.answer(['Good morning.', 1]),
    [250, { type: 'delta', text: 'First.' }, { type: 'text_done', response: 'First.' }, 25000, r.answer(['First.', 2])[3], 30, 'end'], r.answer(['Okay.', 1])];
  await r.call(6000);
  const voices = r.overs;
  r.says('what is the weather');
  await r.app.advance(3500);
  r.says('in Toronto I mean');
  await r.app.advance(34000);
  assert.ok(!r.app.posts.some((p) => /abort/.test(p.url)), 'the reply was broken off');
  assert.deepStrictEqual(r.app.sent(), ['what is the weather', 'in Toronto I mean']);
  assert.strictEqual(r.overs - voices, 2, 'both replies are spoken');
});

check('app: a spoken status before the answer does not let new words cancel the answer', async () => {
  const r = room();
  const v = (text, s) => r.answer([text, s])[3];
  r.app.answers = [r.answer(['Good morning.', 1]), [250, { type: 'text_interim', text: 'One moment.' }, v('One moment.', 1), 36000,
    { type: 'delta', text: 'It is done.' }, { type: 'text_done', response: 'It is done.' }, 5500, v('It is done.', 2), 30, 'end'], r.answer(['Okay.', 1])];
  r.app.other = (url) => (/interject/.test(url) ? Promise.resolve({ ok: true, json: async () => ({ delivered: true, lane: 'steer' }) }) : undefined);
  await r.call(6000);
  const voices = r.overs;
  r.says('is it done');
  await r.app.advance(36500);
  r.says('and the other one');
  await r.app.advance(25000);
  assert.ok(!r.app.posts.some((p) => /abort/.test(p.url)), 'the answer was cancelled');
  assert.deepStrictEqual(r.app.sent(), ['is it done', 'and the other one']);
  assert.strictEqual(r.overs - voices, 3, 'status, answer and the answer to the other one are spoken');
});

check('app: an interjection the server refuses goes after the reply; one that failed is marked, not repeated', async () => {
  for (const status of [409, 502]) {
    const r = room();
    r.app.answers = [r.answer(['Good morning.', 1]), r.answer(['It is sunny.', 2], { think: 9000 }), r.answer(['Okay.', 0.5])];
    r.app.other = (url) => (/interject/.test(url) ? Promise.resolve({ ok: false, status, json: async () => ({ error: 'failure' }) }) : undefined);
    const marked = [];
    r.w.TranscriptPanel.markNotSent = (text) => marked.push(text);
    await r.call(6000);
    r.says('what is the weather');
    await r.app.advance(3500);
    r.says('in Toronto I mean');
    await r.app.advance(20000);
    assert.deepStrictEqual([r.app.sent().slice(1), marked], status === 409 ? [['in Toronto I mean'], []] : [[], ['in Toronto I mean']]);
  }
});

check('app: the end of its own voice is not hung on to words from before the reply', async () => {
  for (const lag of [200, 350, 500]) {
    const r = room();
    r.app.answers = [r.answer(['Good morning. Shall I send it?', 1], { think: 2500 }), r.answer(['Okay.', 1])];
    r.afterVoice(lag, () => r.burst('shall I send it'));
    await r.call(400);
    r.says('hello there');
    await r.app.advance(8500);
    assert.deepStrictEqual(r.app.sent(), ['hello there']);
  }
  for (const before of [true, false]) {             // and he goes on speaking right after it
    const r = room({ quiet: 3500 });
    r.app.answers = [r.answer(['Good morning. Shall I send it?', 1], { think: 2500 }), r.answer(['Okay.', 1])];
    r.afterVoice(350, () => r.burst('shall I send it'));
    r.afterVoice(1300, 'no wait');
    await r.call(400);
    if (before) r.says('hello there');
    await r.app.advance(12000);
    assert.deepStrictEqual(r.app.sent(), [before ? 'hello there no wait' : 'no wait']);
  }
});

check('app: its own last words are left out too when the recogniser ends before they are final', async () => {
  const r = room({ quiet: 3500 });
  r.app.answers = [r.answer(['Good morning. Shall I send it?', 1], { think: 2500 }), r.answer(['Okay.', 1])];
  r.afterVoice(350, () => { const s = r.stt.recognition; s.show(['shall', 'I', 'send', 'it'], false); s.leave(10, false); });
  r.afterVoice(1500, 'no wait');
  await r.call(400);
  r.says('hello there');
  await r.app.advance(13000);
  assert.deepStrictEqual(r.app.sent(), ['hello there no wait']);
});

check('app: words that wait for a voice that does not come go out 45 seconds after the first of them', async () => {
  const r = room();
  r.app.answers = [r.answer(['Good morning.', 1]), [250, { type: 'delta', text: 'First.' }, { type: 'text_done', response: 'First.' }, 90000, 'end'], r.answer(['Okay.', 1])];
  await r.call(6000);
  r.says('what is the weather');
  await r.app.advance(6000);
  r.says('in Toronto');
  await r.app.advance(10000);
  r.says('and Montreal');
  await r.app.advance(30000);
  assert.deepStrictEqual(r.app.sent(), ['what is the weather']);
  await r.app.advance(10000);
  assert.deepStrictEqual(r.app.sent(), ['what is the weather', 'in Toronto and Montreal']);
});

(async () => {
  let failed = 0;
  for (const [name, fn] of cases) {
    try { await fn(); console.log('PASS  ' + name); } catch (e) { failed++; console.log('FAIL  ' + name + '\n      ' + e.message.split('\n').slice(0, 12).join('\n      ')); }
  }
  console.log(`\n${cases.length - failed}/${cases.length} passed`);
  process.exit(failed ? 1 : 0);
})();

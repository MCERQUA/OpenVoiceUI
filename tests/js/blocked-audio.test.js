// blocked-audio.test.js — words the browser refuses to play are tried once, wait, and play once
//
//   node tests/js/blocked-audio.test.js
//   APP_SRC=/path/to/app.js node tests/js/blocked-audio.test.js
//
// A voice pushed to a page nobody had touched, with sound blocked, started thousands of play
// attempts in seconds: the refusal revoked the chunk's blob URL and put the chunk back in the
// queue, the revoked element then fired onerror, and onerror played the queue again.
//
// It also covers the answer to a sender that asked (push_app_control): "delivered" only when the
// voice started; blocked, it says that the words wait and must not be sent again.
//
// Runs the REAL queue methods of ClawdbotMode, sliced out of src/app.js, against a fake
// <audio> that behaves as Chromium does: refused play() rejects, and revoking the URL of an
// element that is still loading fires its error event.

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const APP = process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js');
const SRC = fs.readFileSync(APP, 'utf8');

// A method of ClawdbotMode: from its line to the closing brace at the same indent.
function method(name) {
  const m = new RegExp('\\n {12}(async )?' + name + '\\([^\\n]*\\{\\n[\\s\\S]*?\\n {12}\\}\\n').exec(SRC);
  return m ? m[0] : '';        // absent on an app.js without the change
}
const METHODS = ['_blockedWhy', '_handleProactiveMessage', 'handleMessage', 'playAudio', 'playNextAudio', 'stopAudio', '_showAudioBlockedBanner',
  '_playBlockedAudio', '_forgetBlockedAudio', '_tooOld', '_trimPushes', '_dropPieces', '_schedulePcmChunk', '_pcmBase64ToBytes'].map(method).join('');

const tick = () => new Promise((r) => setTimeout(r, 0));
const settle = async () => { for (let i = 0; i < 30; i++) await tick(); };

function world() {
  const w = { allowed: false, attempts: [], played: [], banner: null, listeners: {} };
  const urls = new Map();
  class FakeAudio {
    constructor(url) { this.url = url; this.words = urls.get(url); this.loading = true; }
    play() {
      w.attempts.push(this.words);
      if (w.attempts.length > 50) return new Promise(() => {});   // end a runaway loop
      const fail = (name) => Promise.reject(Object.assign(new Error(name), { name }));
      if (!w.allowed) return fail('NotAllowedError');
      this.loading = false;
      if (this.words === 'broken') { setTimeout(() => this.onerror?.({}), 0); return fail('NotSupportedError'); }
      w.played.push(this.words);
      setTimeout(() => this.onended?.(), 0);
      return Promise.resolve();
    }
    pause() {}
  }
  const ctx = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms || 0, 0)), clearTimeout,
    Audio: FakeAudio,
    URL: {
      createObjectURL: (blob) => { const u = 'blob:' + urls.size; urls.set(u, blob); return u; },
      revokeObjectURL: (u) => {
        const el = w.elements.find((e) => e.url === u);
        if (el && el.loading) { el.loading = false; setTimeout(() => el.onerror?.({}), 0); }
      },
    },
    document: {
      addEventListener: (type, fn) => { (w.listeners[type] = w.listeners[type] || new Set()).add(fn); },
      removeEventListener: (type, fn) => { w.listeners[type]?.delete(fn); },
    },
    navigator: {}, AgentActivityChip: { show() {}, handleTag() {} }, WaveformModule: { setAmplitude() {} },
    window: { _pushChannel: { ack: (id, r) => w.acks.push(r), dropped: (id, why) => w.drops.push(`${id} ${why}`) } },
    ActionConsole: { addEntry: (kind, line) => { if (line.startsWith('Not spoken')) w.lines.push(line); } },
    Date: { now: () => w.now },
    isNewProactivePush: () => true, isNewMusicPush: () => false,
    openCanvasUrlTag() {}, openBrowseTag() {}, runBrowseActionTags() {},
  };
  w.acks = []; w.drops = []; w.lines = []; w.now = 1e12;
  w.elements = [];
  ctx.Audio = class extends FakeAudio { constructor(u) { super(u); w.elements.push(this); } };
  vm.createContext(ctx);
  const Mode = vm.runInContext(`(class { ${METHODS} })`, ctx);
  const cm = Object.assign(new Mode(), {
    audioQueue: [], isPlaying: false, callbacks: { onSpeaking() {}, onListening() {} },
    base64ToBlob: (b64) => { if (b64 === '*damaged*') throw new Error('not base64'); return b64; },
    _pcmBase64ToWavBase64: (b64) => { if (b64 === '*damaged*') throw new Error('not base64'); return b64; },
    _holding: () => false, _quickEar: () => false, _voiceEnds() {}, _voiceLasts() {},
    _settleAfterReply() {}, _unlockAudio() {},
    config: {}, displayMessage() {}, _pushWakeGuard: () => ({ pause: () => false }),
    _showTTSErrorBanner(msg, label, action) { w.banner = { msg, label, action }; },
    _clearTTSErrorBanner() { w.banner = null; },
  });
  w.cm = cm; w.ctx = ctx;
  cm.callbacks.onMessage = () => {};
  // Words pushed by a sender that waits for the answer.
  w.push = async (audio) => {
    cm.handleMessage({ type: 'proactive_message', id: 'p' + w.acks.length, ack: true, text: 'words', audio });
    await settle();
  };
  // The person touches the page somewhere else than the banner.
  w.touch = async () => {
    w.allowed = true;
    for (const fn of [...(w.listeners.click || [])]) fn({ target: { closest: () => null } });
    await settle();
  };
  return w;
}

let failed = 0;
async function check(name, fn) {
  try { await fn(); console.log('ok   ' + name); } catch (e) { failed++; console.log('FAIL ' + name + ': ' + e.message); }
}
function same(got, want, what) {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    throw new Error(`${what}: got ${JSON.stringify(got).slice(0, 200)}, want ${JSON.stringify(want)}`);
  }
}
async function blockedPair() {
  const w = world();
  w.cm.playAudio('one'); await settle();
  w.cm.playAudio('two'); await settle();      // a later piece must not try the blocked one again
  return w;
}

(async () => {
  await check('a blocked chunk is tried once and waits', async () => {
    const w = await blockedPair();
    same(w.attempts.length, 1, 'play attempts');
    same(w.banner?.label, '🔊 Play Audio', 'banner button');
  });
  await check('a touch plays everything once, in order', async () => {
    const w = await blockedPair();
    await w.touch(); await w.touch();
    same(w.played, ['one', 'two'], 'played');
    same(w.banner, null, 'banner');
  });
  await check('the banner button plays everything once, in order', async () => {
    const w = await blockedPair();
    w.allowed = true; w.banner.action(); await settle();
    same(w.played, ['one', 'two'], 'played');
  });
  await check('a broken chunk is skipped', async () => {
    const w = world(); w.allowed = true;
    w.cm.playAudio('broken'); w.cm.playAudio('two'); await settle();
    same(w.attempts, ['broken', 'two'], 'attempts');
    same(w.played, ['two'], 'played');
  });
  await check('stop drops the waiting words and the banner', async () => {
    const w = await blockedPair();
    w.cm.stopAudio();
    await w.touch();
    same(w.played, [], 'played');
    same(w.banner, null, 'banner');
    w.cm.playAudio('three'); await settle();
    same(w.played, ['three'], 'the next voice');
  });
  await check('the answer is ok only once the voice has started', async () => {
    const w = world(); w.allowed = true;
    await w.push('one');
    same(w.acks, [{ ok: true }], 'answer');
  });
  await check('blocked: the answer is not ok and says the words wait', async () => {
    const w = world();
    await w.push('one'); await w.push('two');
    same(w.acks.map((a) => a.ok), [false, false], 'answers');
    for (const a of w.acks) {
      if (!/touches the screen.*do not send them again/.test(a.why)) throw new Error('why: ' + a.why);
    }
    await w.touch();
    same(w.acks.length, 2, 'one answer each, also after the touch');
  });
  await check('a voice that cannot be played, or none, is not delivered', async () => {
    const w = world(); w.allowed = true;
    await w.push('broken'); await w.push(null);
    same(w.acks.map((a) => a.ok), [false, false], 'answers');
    w.ctx.window.TranscriptPanel = { textMode: true, addMessage() {} };
    await w.push('one');
    same(w.acks.map((a) => a.ok), [false, false, false], 'answers in text mode');
  });
  const MINUTE = 60 * 1000;
  async function pushed(w, id, words) {          // a push that asks for no answer
    w.cm.handleMessage({ type: 'proactive_message', id, text: 'words', audio: words });
    await settle();
  }
  await check('words older than 10 minutes at the touch are not spoken, and that is said', async () => {
    const w = world();
    await pushed(w, 'a', 'one');
    w.now += 9 * MINUTE; await pushed(w, 'b', 'two');
    w.now += 2 * MINUTE; await w.touch();
    same(w.played, ['two'], 'played');
    same(w.drops, ['a old'], 'told the server');
    same(w.lines.length, 1, 'console lines');
  });
  await check('nine minutes is not too old', async () => {
    const w = world();
    await pushed(w, 'a', 'one');
    w.now += 9 * MINUTE; await w.touch();
    same(w.played, ['one'], 'played');
    same(w.drops, [], 'drops');
  });
  await check('at most the newest three pushed messages wait', async () => {
    const w = world();
    for (const n of ['1', '2', '3', '4', '5']) await pushed(w, 'p' + n, n);
    same(w.drops, ['p1 newer', 'p2 newer'], 'told the server');
    await w.touch();
    same(w.played, ['3', '4', '5'], 'played');
  });
  await check('a reply in many pieces keeps its beginning', async () => {
    const w = world();
    for (const n of ['a', 'b', 'c', 'd', 'e']) { w.cm.playAudio(n); await settle(); }
    for (const n of ['1', '2', '3', '4']) await pushed(w, 'p' + n, n);
    await w.touch();
    same(w.played, ['a', 'b', 'c', 'd', 'e', '2', '3', '4'], 'played');
  });
  await check('the age limit holds for a reply too', async () => {
    const w = world();
    w.cm.playAudio('a'); await settle();
    w.now += 11 * MINUTE; await w.touch();
    same(w.played, [], 'played');
    same(w.lines.length, 1, 'console lines');
    same(w.drops, [], 'nothing to tell the server');
  });
  await check('waiting words dropped by stop are said, one line per message', async () => {
    const w = world();
    await pushed(w, 'a', 'one'); await pushed(w, 'b', 'two');
    w.cm.stopAudio();
    same(w.drops, ['a stopped', 'b stopped'], 'told the server');
    same(w.lines.length, 2, 'console lines');
  });
  await check('stopping a voice that never waited says nothing', async () => {
    const w = world(); w.allowed = true;
    w.cm.isPlaying = true; await pushed(w, 'a', 'one');
    w.cm.stopAudio();
    same([w.drops, w.lines], [[], []], 'drops');
  });
  // Every message that asks gets an answer, also when nothing can be played.
  const ask = async (w, audio, more = {}) => {
    w.cm.handleMessage({ type: 'proactive_message', id: 'q', ack: true, text: 'words', audio, ...more });
    await settle();
  };
  const PCM = { audio_format: 'pcm_s16le' };
  function pcmWorld(state) {                     // a page with an AudioContext, as raw PCM needs one
    const w = world();
    w.ctx.atob = atob; w.started = 0;
    w.cm._audioCtx = {
      state, currentTime: 0, destination: {}, resume: async () => { if (w.allowed) w.cm._audioCtx.state = 'running'; },
      createBuffer: (c, n) => ({ duration: 0, getChannelData: () => new Float32Array(n) }),
      createBufferSource: () => ({ connect() {}, start() { w.started++; } }),
    };
    return w;
  }
  await check('a push without words is answered', async () => {
    const w = world();
    await ask(w, 'one', { text: ' ' });
    same(w.acks, [{ ok: false, why: 'the message has no words' }], 'answers');
  });
  await check('damaged audio is answered and does not stop the next words', async () => {
    const w = world(); w.allowed = true;
    await ask(w, '*damaged*'); await ask(w, 'two');
    same(w.acks.map((a) => a.ok), [false, true], 'answers');
    same(w.played, ['two'], 'played');
  });
  await check('damaged PCM is answered, without and with an AudioContext', async () => {
    const w = world(); w.allowed = true;
    await ask(w, '*damaged*', PCM);
    same(w.acks.map((a) => a.ok), [false], 'without');
    const v = pcmWorld('running');
    await ask(v, '*damaged*', PCM);
    same(v.acks.map((a) => a.ok), [false], 'with');
  });
  await check('PCM that starts is answered as heard', async () => {
    const w = pcmWorld('running');
    await ask(w, 'AAAAAA==', PCM);
    same([w.started, w.acks], [1, [{ ok: true }]], 'started, answers');
  });
  await check('blocked PCM is answered: it waits, and it keeps its age and its push', async () => {
    const w = pcmWorld('suspended');
    await ask(w, 'AAAAAA==', PCM);
    same(w.acks.length, 1, 'answers');
    same([w.acks[0].ok, /do not send them again/.test(w.acks[0].why)], [false, true], 'answer');
    w.now += 11 * MINUTE; await w.touch();
    same(w.drops, ['q old'], 'told the server');
  });
  process.exit(failed ? 1 : 0);
})();

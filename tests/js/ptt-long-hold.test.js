// ptt-long-hold.test.js — one push-to-talk hold is one message, however long and with pauses
//
//   node tests/js/ptt-long-hold.test.js
//   STT_DIR=/path/to/src/providers node tests/js/ptt-long-hold.test.js     # other copies
//
// The three speech inputs that record first and send afterwards (GroqSTT, DeepgramSTT, ExternalSTT)
// share one loop that ends a recording after a pause, or after 45 seconds. Both belong to hands-free
// listening. While the talk button is held they must not end anything: the recording ends when the
// button is let go. A hold whose release never arrives ends after maxHoldMs, with its words sent.
//
// Runs the REAL provider files with a made-up clock, microphone level, recorder and server.

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const DIR = process.env.STT_DIR || path.join(__dirname, '..', '..', 'src', 'providers');
let bad = 0;
const check = (name, ok, more) => { if (!ok) bad++; console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok || !more ? '' : '  ' + more)); };

function world(file, cls) {
  let now = 1000, level = 0, seq = 0;
  const timers = new Map(), sent = [], results = [], stops = [];
  class Recorder {
    constructor(stream) { this.stream = stream; this.state = 'inactive'; this.from = 0; }
    start() { if (this.state !== 'inactive') throw new Error('start on a running recorder'); this.state = 'recording'; this.from = now; }
    stop() {
      if (this.state !== 'recording') throw new Error('stop on a stopped recorder');
      this.state = 'inactive'; const part = { from: this.from, to: now }; stops.push(part);
      Promise.resolve().then(() => { this.ondataavailable({ data: { size: 100000, part } }); return this.onstop(); });
    }
  }
  const box = {
    console: { log() {}, error() {}, warn() {} },
    Date: { now: () => now },
    setTimeout: (fn, ms) => { timers.set(++seq, { at: now + ms, fn }); return seq; },
    clearTimeout: (id) => timers.delete(id),
    requestAnimationFrame: (fn) => { timers.set(++seq, { at: now + 16, fn }); return seq; },
    cancelAnimationFrame: (id) => timers.delete(id),
    navigator: { mediaDevices: { getUserMedia: async () => ({ active: true, getTracks: () => [{ stop() {} }], getAudioTracks: () => [{}] }) } },
    MediaRecorder: Recorder,
    AudioContext: class {
      constructor() { this.state = 'running'; }
      createMediaStreamSource() { return { connect() {} }; }
      createAnalyser() { return { frequencyBinCount: 4, getByteFrequencyData: (a) => a.fill(level) }; }
      resume() {} close() { return Promise.resolve(); }
    },
    Blob: class { constructor(parts) { this.parts = parts; this.size = parts.reduce((n, p) => n + p.size, 0); } },
    FormData: class { constructor() { this.v = {}; } append(k, v) { this.v[k] = v; } },
    fetch: async (url, o) => {
      const parts = o.body.v.audio.parts.map((p) => p.part); sent.push(parts);
      const t = parts.map((p) => 'words ' + p.from + '-' + p.to).join(' ');
      return { ok: true, status: 200, json: async () => ({ transcript: t, success: true }) };
    },
  };
  box.window = box; box.window.location = { origin: 'http://app.test' }; box.window.AGENT_CONFIG = {};
  vm.createContext(box);
  const src = fs.readFileSync(path.join(DIR, file), 'utf8').replace(/^export .*$/m, '') + '\nthis.__cls = ' + cls + ';';
  vm.runInContext(src, box, { filename: file });
  const stt = new box.__cls();
  stt.onResult = (t) => results.push(t);
  const settle = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };
  async function pass(ms) {            // the made-up clock: timers in order, promises after each
    const end = now + ms;
    for (;;) {
      let id = null, t = null;
      for (const [k, v] of timers) if (v.at <= end && (!t || v.at < t.at)) { id = k; t = v; }
      if (!t) break;
      now = Math.max(now, t.at); timers.delete(id); t.fn(); await settle();
    }
    now = end; await settle();
  }
  return { stt, pass, sent, results, stops, say: async (ms) => { level = 200; await pass(ms); level = 0; }, quiet: (ms) => pass(ms), settle, at: () => now };
}

async function one(file, cls) {
  const n = (s) => cls + ': ' + s;
  // push-to-talk mode on, then a hold: words, three seconds of quiet, more words
  let w = world(file, cls);
  await w.stt.start(); w.stt.pttMute(); await w.pass(500); w.sent.length = 0; w.stops.length = 0;
  let from = w.at();
  w.stt.pttActivate(); await w.quiet(2500); await w.say(2000); await w.quiet(3000); await w.say(2000);
  check(n('nothing is sent while the button is held'), w.stops.length === 0 && w.sent.length === 0, JSON.stringify(w.stops));
  w.stt.pttRelease(); await w.pass(1500);
  check(n('one message with everything said'), w.sent.length === 1 && w.results.length === 1 && w.sent[0][0].from === from && w.sent[0][0].to >= from + 9000, JSON.stringify([w.sent, w.results]));
  await w.say(3000); await w.quiet(6000);
  check(n('after letting go the microphone stays off'), w.sent.length === 1 && w.stt._micMuted === true);

  // a hold over 45 seconds
  w = world(file, cls);
  await w.stt.start(); w.stt.pttMute(); await w.pass(500); w.sent.length = 0; w.stops.length = 0; from = w.at();
  w.stt.pttActivate(); await w.say(70000);
  check(n('70 seconds of speech in one hold are not cut'), w.stops.length === 0, JSON.stringify(w.stops));
  w.stt.pttRelease(); await w.pass(1500);
  check(n('and arrive as one message'), w.results.length === 1 && w.sent[0][0].to - from >= 70000, JSON.stringify(w.sent));

  // the release never arrives
  w = world(file, cls);
  await w.stt.start(); w.stt.pttMute(); await w.pass(500); w.sent.length = 0; w.stops.length = 0;
  w.stt.pttActivate(); await w.say(2000); await w.quiet(w.stt.maxHoldMs || 300000);
  check(n('a hold without a release ends by itself, words sent'), w.stops.length === 1 && w.results.length === 1 && w.stt._pttHolding === false, JSON.stringify([w.stops, w.results.length]));

  // hands-free listening as before: a pause ends the turn, long speech goes out in parts of 45 seconds
  w = world(file, cls);
  await w.stt.start(); await w.quiet(500); await w.say(2000); await w.quiet(w.stt.silenceDelayMs + 5000);
  check(n('hands-free: a pause ends the turn'), w.results.length === 1 && w.stops.length === 1, JSON.stringify([w.stops, w.results]));
  await w.say(50000);
  check(n('hands-free: long speech is cut after 45 seconds and goes on'), w.stops.length === 2 && w.stt.mediaRecorder.state === 'recording', JSON.stringify(w.stops));

  // push-to-talk switched off in the middle of a hold: hands-free works as if nothing had been
  w = world(file, cls);
  await w.stt.start(); w.stt.pttMute(); await w.pass(500); w.stt.pttActivate(); await w.quiet(1000); w.stt.pttUnmute(); await w.settle(); w.stops.length = 0;
  await w.say(50000);
  check(n('push-to-talk switched off: the 45 second cut is back'), w.stops.length === 1, JSON.stringify(w.stops));
  await w.pass(400000);
  check(n('and no late timer switches the microphone off'), w.stt._micMuted === false);

  // the call ends in the middle of a hold and the release never arrives: the next hands-free call works
  w = world(file, cls);
  await w.stt.start(); w.stt.pttMute(); await w.pass(500); w.stt.pttActivate(); await w.quiet(1000); w.stt.stop(); await w.pass(500);
  await w.stt.start(); await w.quiet(500); w.results.length = 0;
  await w.say(2000); await w.quiet(w.stt.silenceDelayMs + 5000);
  check(n('a call ended during a hold: the next call hears a turn'), w.results.length === 1, JSON.stringify(w.results));
}

(async () => {
  for (const [f, c] of [['GroqSTT.js', 'GroqSTT'], ['DeepgramSTT.js', 'DeepgramSTT'], ['ExternalSTT.js', 'ExternalSTT']]) await one(f, c);
  console.log(bad ? bad + ' failed' : 'all passed');
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.error('FAIL', e); process.exit(1); });

// typed-reply-status.test.js — after a typed message the status does not stay on SPEAKING
//
//   node tests/js/typed-reply-status.test.js
//   APP_SRC=/path/to/app.js node tests/js/typed-reply-status.test.js
//
// The first words of a reply set the status to 'speaking'. Only onListening took it back, and that
// runs when the voice has finished or a call is open. A typed message in text mode has neither, so
// the status stayed 'speaking' until a reload and the 3D character would not dance or sing.
//
// Runs the REAL end of sendMessage (its finally block), _settleAfterReply, the STOP button's
// stopAudio and the real drain in playNextAudio, sliced out of src/app.js.
const fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert');
const src = fs.readFileSync(process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js'), 'utf8');

function block(open) {                 // from an opening brace to just past its partner
  let d = 0;
  for (let i = open; i < src.length; i++) {
    const c = src[i];
    if (c === '{') d++;
    else if (c === '}') { if (--d === 0) return src.slice(open, i + 1); }
    else if (c === '"' || c === "'" || c === '`') { for (i++; src[i] !== c; i++) if (src[i] === '\\') i++; }
    else if (c === '/' && src[i + 1] === '/') while (src[i] !== '\n') i++;
  }
  throw new Error('unbalanced');
}
const at = (marker, from = 0) => { const i = src.indexOf(marker, from); assert(i >= 0, 'not in app.js: ' + marker); return i; };
const cls = at('class ClawdBotMode');
const FINALLY = block(at('{', src.lastIndexOf('} finally {', at('this._streamingResponseActive = false;', at('if (_inactivityTimer) clearTimeout(_inactivityTimer);\n                    this._sending = false;'))) + 2));
const DRAIN = block(at('{', at('async playNextAudio()', cls) + 20));
const BANNER = '            _showAudioBlockedBanner(base64, format, piece = { at: Date.now() }) {';
const BLOCKED = block(at(BANNER) + BANNER.length - 1);
const STOP_BTN = block(at('{', src.lastIndexOf('stopAll()', at("STOP AUDIO - muting TTS"))));
const settleAt = src.indexOf('_settleAfterReply() {');
const SETTLE = settleAt < 0 ? '{ return false; }' : block(src.indexOf('{', settleAt));   // absent = the old app

function world(over = {}) {
  const classes = new Set();
  const timers = [];
  const ctx = {
    console: { log() {}, warn() {} }, window: {}, document: { getElementById: () => ({ style: {}, classList: { add() {} } }), addEventListener() {} },
    setTimeout: (fn, ms) => { const t = { fn, ms, on: true }; timers.push(t); return t; }, clearTimeout: (t) => { if (t) t.on = false; },
    MusicModule: { duck() {} }, WaveformModule: { setAmplitude() {} },
    FaceModule: { mood: 'neutral', setMood(m) { this.mood = m; } },
  };
  ctx.StatusModule = { dot: { classList: { contains: (c) => classes.has(c) } }, text: '',
    update(s, l) { classes.clear(); classes.add('status-dot'); classes.add(s); this.text = l; } };
  vm.createContext(ctx);
  const fn = (args, body, kind = '') => vm.runInContext(`(${kind} function(${args})${body})`, ctx);
  const own = {};
  const mode = Object.assign({ audioQueue: [], isPlaying: false, _voiceActive: false, _drainTimer: null, _pcmActiveCount: 0,
    _fetchAbortController: own, _streamingResponseActive: true, stt: { resume() {} }, _quickEar: () => false, _wantsMic() { return this._voiceActive; }, stopped: 0,
    _voiceEnds() {}, _soundsFor() { return this.isPlaying ? 1000 : 0; },
    callbacks: { onListening() { ctx.StatusModule.update('listening', 'LISTENING'); } },
    stopAudio() { this.audioQueue = []; this.isPlaying = false; this._drainTimer = null; this.stopped++; } }, over);
  mode._settleAfterReply = fn('', SETTLE);
  mode.playNextAudio = fn('', DRAIN, 'async');
  ctx.StatusModule.update('speaking', 'SPEAKING');           // what the first words of a reply do
  return { ctx, mode, timers, status: () => [...classes].find((c) => c !== 'status-dot'),
    end(controller = own) { fn('_inactivityTimer, _localAbortController, isSystemTrigger', FINALLY).call(mode, null, controller, false); },
    run(ms) { for (const t of timers.splice(0)) if (t.on && t.ms <= ms) t.fn(); } };
}

const cases = {
  'text mode, no sound: READY when the answer is complete'() {
    const w = world(); w.end(); assert.equal(w.status(), 'idle'); assert.equal(w.ctx.FaceModule.mood, 'neutral');
  },
  'his voice is still playing: stays SPEAKING until it is over'() {
    const w = world({ isPlaying: true, _pcmActiveCount: 1 }); w.end(); assert.equal(w.status(), 'speaking');
    w.mode._pcmActiveCount = 0; w.mode.playNextAudio(); assert.equal(w.status(), 'speaking'); w.run(800); assert.equal(w.status(), 'listening');
  },
  'waiting for the next piece of his voice: stays SPEAKING'() {
    const w = world({ isPlaying: true }); w.mode.playNextAudio(); w.end(); assert.equal(w.status(), 'speaking'); w.run(800); assert.equal(w.status(), 'listening');
  },
  'in a call: the call path decides, as before'() {
    const w = world({ _voiceActive: true }); w.end(); assert.equal(w.status(), 'speaking'); w.run(2000); assert.equal(w.status(), 'listening');
  },
  'a newer message is already running: its status is left alone'() {
    const w = world(); w.mode._fetchAbortController = { newer: true }; w.end(); assert.equal(w.status(), 'speaking');
  },
  'reconnecting or an error text is not overwritten'() {
    const w = world(); w.ctx.StatusModule.update('thinking', 'RECONNECTING...'); w.end(); assert.equal(w.ctx.StatusModule.text, 'RECONNECTING...');
  },
  'the browser blocks his voice: READY, not SPEAKING'() {
    const w = world({ isPlaying: true, _fetchAbortController: null, _showTTSErrorBanner() {}, _trimPushes() {} }); w.ctx.AgentActivityChip = { show() {} };
    vm.runInContext(`(function(base64, format, piece = {})${BLOCKED})`, w.ctx).call(w.mode, 'x', 'mp3'); assert.equal(w.status(), 'idle'); assert.equal(w.mode.audioQueue.length, 1);
  },
  'the stop button after a typed message: READY'() {
    const w = world({ isPlaying: true, _fetchAbortController: null });
    vm.runInContext(`(function()${STOP_BTN})`, w.ctx).call({ clawdbotMode: w.mode }); assert.equal(w.mode.stopped, 1); assert.equal(w.status(), 'idle');
  },
};
let bad = 0;
for (const [name, run] of Object.entries(cases)) { try { run(); console.log('ok   ' + name); } catch (e) { bad++; console.log('FAIL ' + name + '\n     ' + e.message.split('\n').slice(0, 4).join(' ')); } }
process.exit(bad ? 1 : 0);

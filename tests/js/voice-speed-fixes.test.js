// voice-speed-fixes.test.js — verifies OpenVoiceUI click-to-talk & TTS streaming speed fixes:
//   Fix 1: Parallel Call-button startup (stt.start() does not wait behind _sendGreetingTrigger()),
//          echo suppression preserved during active playback, greeting barge-in, and
//          provider-aware _getTtsEchoCooldownMs (600ms Deepgram, 1000ms quick-ear WebSpeech,
//          2500ms otherwise; onListening now stamps _voiceOverAt via _voiceEnds()).
//   Fix 2: Raw PCM WebAudio gapless scheduling + automatic WAV fallback on ClawdBotMode & TTSPlayer.
//   Silence timers: 3500 ms in every engine.
//
// Run:
//   node tests/js/voice-speed-fixes.test.js
//   APP_SRC=... WEBSPEECH_SRC=... DEEPGRAM_SRC=... TTSPLAYER_SRC=... node tests/js/voice-speed-fixes.test.js

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.join(__dirname, '..', '..');
const APP_PATH = process.env.APP_SRC || path.join(ROOT, 'src', 'app.js');
const WEBSPEECH_PATH = process.env.WEBSPEECH_SRC || path.join(ROOT, 'src', 'providers', 'WebSpeechSTT.js');
const DEEPGRAM_PATH = process.env.DEEPGRAM_SRC || path.join(ROOT, 'src', 'providers', 'DeepgramStreamingSTT.js');
const TTSPLAYER_PATH = process.env.TTSPLAYER_SRC || path.join(ROOT, 'src', 'providers', 'TTSPlayer.js');

const APP_SRC = fs.readFileSync(APP_PATH, 'utf8');

function braceBlock(src, from) {
  let depth = 0;
  for (let i = from; i < src.length; i++) {
    const c = src[i];
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) return i + 1; }
    else if (c === '"' || c === "'" || c === '`') {
      const q = c;
      for (i++; i < src.length && src[i] !== q; i++) if (src[i] === '\\') i++;
    } else if (c === '/' && src[i + 1] === '/') {
      while (i < src.length && src[i] !== '\n') i++;
    } else if (c === '/' && src[i + 1] === '*') {
      for (i += 2; i < src.length && !(src[i] === '*' && src[i + 1] === '/'); i++);
      i++;
    }
  }
  throw new Error('unbalanced block at ' + from);
}

function sliceMethod(src, sigRegex) {
  const m = sigRegex.exec(src);
  if (!m) return null;
  const open = m.index + m[0].length - 1;
  return src.slice(m.index, braceBlock(src, open)).trim();
}

function sliceArrow(src, marker, after = 0) {
  const at = src.indexOf(marker, after);
  if (at < 0) throw new Error('marker not found in app.js: ' + marker);
  const open = src.indexOf('{', at + marker.length - 1);
  return src.slice(open, braceBlock(src, open));
}

function loadProviderClasses() {
  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    navigator: { userAgent: 'node', mediaDevices: { getUserMedia: async () => ({ active: true, getTracks: () => [] }) } },
    window: { location: { origin: 'http://localhost:5001' } },
    fetch: async () => ({ ok: true, json: async () => ({ token: 'tok' }) }),
    setTimeout, clearTimeout, setInterval, clearInterval, Date,
    atob: (s) => Buffer.from(s, 'base64').toString('binary'),
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
    URL: { createObjectURL: () => 'blob:fake', revokeObjectURL() {} },
    Blob: class FakeBlob { constructor(parts, opts) { this.parts = parts; this.type = opts?.type; } },
    Audio: class FakeAudio { constructor(url) { this.url = url; } play() { return Promise.resolve(); } pause() {} },
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
  };
  vm.createContext(sandbox);
  const wsCode = fs.readFileSync(WEBSPEECH_PATH, 'utf8')
    .replace(/^export\s+\{[^}]*\};?\s*$/m, '') + '\nglobalThis.WebSpeechSTT = WebSpeechSTT;';
  vm.runInContext(wsCode, sandbox, { filename: WEBSPEECH_PATH });

  const dgCode = fs.readFileSync(DEEPGRAM_PATH, 'utf8')
    .replace(/^import\s+\{[^}]*\}\s+from\s+['"][^'"]+['"];?\s*$/m, '')
    .replace(/^export\s+\{[^}]*\};?\s*$/m, '') + '\nglobalThis.DeepgramStreamingSTT = DeepgramStreamingSTT;';
  vm.runInContext(dgCode, sandbox, { filename: DEEPGRAM_PATH });

  const tpCode = fs.readFileSync(TTSPLAYER_PATH, 'utf8')
    .replace(/^export\s+class\s+TTSPlayer/m, 'class TTSPlayer')
    .replace(/^export\s+default\s+TTSPlayer;?\s*$/m, '') + '\nglobalThis.TTSPlayer = TTSPlayer;';
  vm.runInContext(tpCode, sandbox, { filename: TTSPLAYER_PATH });

  return {
    WebSpeechSTT: sandbox.WebSpeechSTT,
    DeepgramStreamingSTT: sandbox.DeepgramStreamingSTT,
    TTSPlayer: sandbox.TTSPlayer,
    sandbox,
  };
}

function makeFakeAudioContext() {
  const scheduled = [];
  const ctx = {
    state: 'running',
    currentTime: 10.0,
    destination: { kind: 'dest' },
    async resume() { this.state = 'running'; },
    createGain() { return { gain: { value: 1 }, connect() {} }; },
    createAnalyser() { return { fftSize: 256, smoothingTimeConstant: 0.3, frequencyBinCount: 128, connect() {}, getByteFrequencyData() {} }; },
    createBuffer(channels, length, sampleRate) {
      const data = new Float32Array(length);
      return {
        numberOfChannels: channels,
        length,
        sampleRate,
        duration: length / sampleRate,
        getChannelData: () => data,
      };
    },
    createBufferSource() {
      const src = {
        buffer: null,
        onended: null,
        startedAt: null,
        stopped: false,
        connect() {},
        start(when = 0) { this.startedAt = when; scheduled.push(this); },
        stop() { this.stopped = true; },
      };
      return src;
    },
    scheduled,
  };
  return ctx;
}

function buildClawdbotHarness({ profile = {}, sttKind = 'deepgram', usingFallback = false, audioCtx = undefined } = {}) {
  const { WebSpeechSTT, DeepgramStreamingSTT } = loadProviderClasses();
  const events = [];
  let now = 1_000_000;
  const stub = new Proxy({}, { get: () => () => {} });
  const doc = {
    getElementById: () => ({ style: {}, classList: { add() {}, remove() {} }, remove() {} }),
    addEventListener() {},
    removeEventListener() {},
  };

  let stt;
  if (sttKind === 'deepgram') {
    stt = new DeepgramStreamingSTT();
    stt._usingFallback = usingFallback;
  } else {
    stt = new WebSpeechSTT();
  }
  stt.start = async () => { events.push('stt.start'); stt.isListening = true; return true; };
  stt.stop = () => { events.push('stt.stop'); stt.isListening = false; };
  stt.mute = () => { events.push('stt.mute'); stt.isProcessing = true; };
  stt.resume = () => { events.push('stt.resume'); stt.isProcessing = false; };
  stt.resetProcessing = () => { events.push('stt.resetProcessing'); stt.isProcessing = false; };

  const wakeDetector = {
    isListening: true,
    stop() { events.push('wake.stop'); this.isListening = false; },
  };

  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    Date: { now: () => now },
    setTimeout, clearTimeout,
    atob: (s) => Buffer.from(s, 'base64').toString('binary'),
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
    window: {
      _activeProfileData: profile,
      wakeDetector,
      AudioContext: function () { return audioCtx === undefined ? makeFakeAudioContext() : audioCtx; },
      HaloSmokeFace: stub,
      BigHeadFace: stub,
      TranscriptPanel: { textMode: false, addMessage() {}, showThinking() {}, removeThinking() {}, finalizeStreaming() {} },
    },
    document: doc,
    FaceModule: stub,
    StatusModule: { update(s, t) { events.push(`status:${s}:${t}`); } },
    WaveformModule: stub,
    MusicModule: stub,
    TranscriptPanel: { addMessage() {}, showThinking() {}, removeThinking() {}, finalizeStreaming() {} },
    ActionConsole: { addEntry() {} },
    AgentActivityChip: stub,
    DeepgramStreamingSTT,
    WebSpeechSTT,
    fetch: () => Promise.resolve({ ok: true, json: async () => ({}) }),
    convPath: (p) => `/api/conversation/${p}`,
  };
  vm.createContext(sandbox);

  const startSrc = sliceMethod(APP_SRC, /\n\s+async startVoiceInput\(\)\s*\{/);
  // What startVoiceInput() and the callbacks call today, sliced from the real source.
  const earSrc = sliceMethod(APP_SRC, /\n\s+_ear\(\)\s*\{/);
  const quickEarSrc = sliceMethod(APP_SRC, /\n\s+_quickEar\(\)\s*\{/);
  const holdingSrc = sliceMethod(APP_SRC, /\n\s+_holding\(\)\s*\{/);
  const voiceEndsSrc = sliceMethod(APP_SRC, /\n\s+_voiceEnds\(at = Date\.now\(\) \+ Math\.min\(0, this\._voiceLeft\(\)\)\)\s*\{/);
  const voiceLastsSrc = sliceMethod(APP_SRC, /\n\s+_voiceLasts\(ms, clock = \(\) => Date\.now\(\)\)\s*\{/);
  const speakerLagSrc = sliceMethod(APP_SRC, /\n\s+_speakerLag\(\)\s*\{/);
  const soundsForSrc = sliceMethod(APP_SRC, /\n\s+_soundsFor\(\)\s*\{/);
  const soundHeldSrc = sliceMethod(APP_SRC, /\n\s+_soundHeld\(\)\s*\{/);
  const clockGoesSrc = sliceMethod(APP_SRC, /\n\s+_clockGoes\(\)\s*\{/);
  const guardMicSrc = sliceMethod(APP_SRC, /\n\s+_guardMic\([^)]*\)\s*\{/);
  const wantsMicSrc = sliceMethod(APP_SRC, /\n\s+_wantsMic\(\)\s*\{/);
  const shutMicSrc = sliceMethod(APP_SRC, /\n\s+_shutMic\(\)\s*\{/);
  const callWithoutMicSrc = sliceMethod(APP_SRC, /\n\s+_callWithoutMic\(\)\s*\{/);
  const tooOldSrc = sliceMethod(APP_SRC, /\n\s+_tooOld\([^)]*\)\s*\{/);
  const dropPiecesSrc = sliceMethod(APP_SRC, /\n\s+_dropPieces\([^)]*\)\s*\{/);
  const blockedWhySrc = sliceMethod(APP_SRC, /\n\s+_blockedWhy\(\)\s*\{/);
  const forgetBlockedSrc = sliceMethod(APP_SRC, /\n\s+_forgetBlockedAudio\(\)\s*\{/);
  const trimPushesSrc = sliceMethod(APP_SRC, /\n\s+_trimPushes\(\)\s*\{/);
  const holdSpeechEnabledSrc = sliceMethod(APP_SRC, /\n\s+_holdSpeechEnabled\(\)\s*\{/);
  const hearsWhileThinkingSrc = sliceMethod(APP_SRC, /\n\s+_hearsWhileThinking\(\)\s*\{/);
  const cooldownSrc = sliceMethod(APP_SRC, /\n\s+_getTtsEchoCooldownMs\(\)\s*\{/);
  const pcmBytesSrc = sliceMethod(APP_SRC, /\n\s+_pcmBase64ToBytes\([^)]*\)\s*\{/);
  const pcmWavSrc = sliceMethod(APP_SRC, /\n\s+_pcmBase64ToWavBase64\([^)]*\)\s*\{/);
  // `piece = { at: Date.now() }` default contains a `)`, so [^)]* would stop early.
  const schedPcmSrc = sliceMethod(APP_SRC, /\n\s+async _schedulePcmChunk\(.*\)\s*\{/);
  const playAudioSrc = sliceMethod(APP_SRC, /\n\s+playAudio\([^)]*\)\s*\{/);
  const stopAudioSrc = sliceMethod(APP_SRC, /\n\s+stopAudio\(\)\s*\{/);
  const cbAt = APP_SRC.indexOf('this.clawdbotMode.setCallbacks({');
  const onListeningBody = sliceArrow(APP_SRC, 'onListening: () => {', cbAt);
  const onSpeakingBody = sliceArrow(APP_SRC, 'onSpeaking: () => {', cbAt);

  if (!startSrc) throw new Error('startVoiceInput not found');

  const clsSrc = `
    class HarnessCM {
      constructor(stt) {
        this.config = { serverUrl: 'http://localhost:5001' };
        this.stt = stt;
        this.audioQueue = [];
        this.currentAudio = null;
        this.currentSource = null;
        this._audioCtx = null;
        this._pcmScheduledSources = [];
        this._pcmNextTime = 0;
        this._pcmActiveCount = 0;
        this._greetingInFlight = false;
        this.isPlaying = false;
        this._ttsPlaying = false;
        this._voiceActive = false;
        this._fetchAbortController = null;
        this._heldSpeech = [];
        this._ttsEchoCooldownUntil = 0;
        this.sent = [];
        this.callbacks = {};
        // State the real constructor sets.
        this._startingSession = false;
        this._lastCallToggle = 0;
        this._sessionGreeted = false;
        this._ttsGuardTimer = null;
        this._analyser = null;
        this._drainTimer = null;
        this._openTimer = null;
        this._audioBlocked = false;
        this._wordsHeld = false;
        this._streamingResponseActive = false;
        this._said = '';
        this._voiceOverAt = 0;
        this._voiceLeft = () => 0;
        this._voiceLook = { at: 0, left: 0 };
        this._voiceBy = 0;
        this._heard = { text: '', shown: false };
        this._textDoneReceived = false;
        this._hushed = null;
        this._speechKind = null;
        this._speechErrors = [];
        this._speechNoted = false;
      }
      _flushHeldSpeech() {}
      _clearTTSErrorBanner() {}
      _showAudioBlockedBanner(b64, fmt) { this.blocked = { b64, fmt }; }
      displayMessage() {}
      addSystemMessage() {}
      playNextAudio() { this._playNextCalls = (this._playNextCalls || 0) + 1; }
      sendMessage(text) { this.sent.push(text); }
      ${startSrc}
      ${earSrc || ''}
      ${quickEarSrc || ''}
      ${holdingSrc || ''}
      ${voiceEndsSrc || ''}
      ${voiceLastsSrc || ''}
      ${speakerLagSrc || ''}
      ${soundsForSrc || ''}
      ${soundHeldSrc || ''}
      ${clockGoesSrc || ''}
      ${guardMicSrc || ''}
      ${wantsMicSrc || ''}
      ${shutMicSrc || ''}
      ${callWithoutMicSrc || ''}
      ${tooOldSrc || ''}
      ${dropPiecesSrc || ''}
      ${blockedWhySrc || ''}
      ${forgetBlockedSrc || ''}
      ${trimPushesSrc || ''}
      ${holdSpeechEnabledSrc || ''}
      ${hearsWhileThinkingSrc || ''}
      ${cooldownSrc || ''}
      ${pcmBytesSrc || ''}
      ${pcmWavSrc || ''}
      ${schedPcmSrc || ''}
      ${playAudioSrc || ''}
      ${stopAudioSrc || ''}
    }
    globalThis.HarnessCM = HarnessCM;
  `;
  vm.runInContext(clsSrc, sandbox, { filename: 'HarnessCM.js' });

  const cm = new sandbox.HarnessCM(stt);
  const mm = { clawdbotMode: cm };
  cm.callbacks = {
    onListening: vm.runInContext(`(function () ${onListeningBody})`, sandbox).bind(mm),
    onSpeaking: vm.runInContext(`(function () ${onSpeakingBody})`, sandbox).bind(mm),
    onMessage() {},
    onError() {},
  };

  return {
    cm, stt, events, sandbox,
    getNow: () => now,
    advanceNow: (ms) => { now += ms; },
  };
}

const cases = [];
const test = (name, fn) => cases.push({ name, fn });
function assert(cond, msg) { if (!cond) throw new Error(msg); }

// ── Fix 1: Call-click parallel startup + echo suppression + echo cooldown ────

test('Fix 1: Call click starts stt.start() immediately without waiting on greeting', async () => {
  const h = buildClawdbotHarness({ sttKind: 'deepgram' });
  let resolveGreeting;
  h.cm._sendGreetingTrigger = () => {
    h.events.push('greeting.start');
    return new Promise((r) => { resolveGreeting = r; });
  };

  const raceResult = await Promise.race([
    h.cm.startVoiceInput().then(() => 'completed'),
    new Promise((r) => setTimeout(() => r('blocked-on-greeting'), 150)),
  ]);
  assert(raceResult === 'completed',
    `startVoiceInput() blocked behind _sendGreetingTrigger() (${raceResult}; events=${JSON.stringify(h.events)})`);

  // stt.start() MUST have run while greeting is STILL unresolved!
  assert(h.events.includes('stt.start'), `stt.start() did not run before greeting finished: ${h.events}`);
  assert(h.events.indexOf('wake.stop') < h.events.indexOf('stt.start'), 'wake word must stop before stt.start()');
  assert(h.cm._ttsPlaying === false, 'mic must NOT be locked by _ttsPlaying during pre-audio greeting wait');
  assert(h.cm._greetingInFlight === true, '_greetingInFlight should be true while greeting is pending');
  assert(h.cm._startingSession === false, '_startingSession must clear once STT starts');

  // If greeting audio starts playing later, echo suppression mutes mic cleanly
  h.cm.callbacks.onSpeaking();
  assert(h.cm._ttsPlaying === true, 'onSpeaking must set _ttsPlaying=true during active playback');
  assert(h.events.includes('stt.mute'), 'onSpeaking must call stt.mute() during active playback');

  resolveGreeting();
  await new Promise((r) => setImmediate(r));
  assert(h.cm._greetingInFlight === false, '_greetingInFlight must clear when greeting resolves');
});

test('Fix 1 rollback: conversation.parallel_call_start=false keeps legacy serial wait', async () => {
  const h = buildClawdbotHarness({ profile: { conversation: { parallel_call_start: false } }, sttKind: 'deepgram' });
  let greetingDone = false;
  h.cm._sendGreetingTrigger = async () => {
    h.events.push('greeting.start');
    await new Promise((r) => setTimeout(r, 20));
    greetingDone = true;
    h.events.push('greeting.end');
  };

  await h.cm.startVoiceInput();
  assert(greetingDone === true, 'legacy serial mode must await greeting');
  assert(h.events.indexOf('greeting.end') < h.events.indexOf('stt.start'),
    `legacy mode must start STT after greeting: ${h.events}`);
});

test('Fix 1: _getTtsEchoCooldownMs is 600ms on Deepgram streaming, 1000ms on quick-ear WebSpeech / fallback, 2500ms otherwise', async () => {
  // WebSpeech stamps heardAt on every new word, which makes it a quick ear: 1000 ms. Without an engine that does: 2500 ms.
  // Active Deepgram streaming -> 600ms
  const dg = buildClawdbotHarness({ sttKind: 'deepgram', usingFallback: false });
  assert(typeof dg.cm._getTtsEchoCooldownMs === 'function', '_getTtsEchoCooldownMs missing');
  assert(dg.cm._getTtsEchoCooldownMs() === 600, `expected 600ms on Deepgram, got ${dg.cm._getTtsEchoCooldownMs()}`);
  // onListening no longer sets _ttsEchoCooldownUntil: it calls _voiceEnds()
  // instead, which stamps _voiceOverAt when the voice has
  // ended. onSpeaking clears _voiceOverAt.
  dg.cm.callbacks.onSpeaking();
  assert(dg.cm._voiceOverAt === null, 'onSpeaking must clear _voiceOverAt while the voice is playing');
  dg.cm.callbacks.onListening();
  assert(dg.cm._voiceOverAt === dg.getNow(),
    `onListening must mark the voice over at now via _voiceEnds(), got ${dg.cm._voiceOverAt}`);
  assert(dg.cm._ttsEchoCooldownUntil === 0,
    'onListening must not set the legacy _ttsEchoCooldownUntil field');
  assert(dg.cm._getTtsEchoCooldownMs() === 600, 'cooldown must stay 600ms after onListening');

  // Deepgram fallen back, but no fallback engine attached yet: _ear() is
  // still the Deepgram instance, which has no heardAt -> 2500ms
  const dgFb = buildClawdbotHarness({ sttKind: 'deepgram', usingFallback: true });
  assert(dgFb.cm._getTtsEchoCooldownMs() === 2500, `expected 2500ms on fallback without an engine, got ${dgFb.cm._getTtsEchoCooldownMs()}`);

  // Fallback engine attached (real WebSpeechSTT): _ear() returns it and it is
  // a quick ear -> 1000ms
  dgFb.stt._fallback = new dgFb.sandbox.WebSpeechSTT();
  assert(dgFb.cm._getTtsEchoCooldownMs() === 1000, `expected 1000ms on WebSpeech fallback, got ${dgFb.cm._getTtsEchoCooldownMs()}`);

  // WebSpeech directly -> 1000ms (quick ear)
  const ws = buildClawdbotHarness({ sttKind: 'webspeech' });
  assert(ws.cm._getTtsEchoCooldownMs() === 1000, `expected 1000ms on WebSpeech, got ${ws.cm._getTtsEchoCooldownMs()}`);

  // Profile override
  const ov = buildClawdbotHarness({ profile: { stt: { tts_echo_cooldown_ms: 900 } }, sttKind: 'deepgram' });
  assert(ov.cm._getTtsEchoCooldownMs() === 900, `expected override 900ms, got ${ov.cm._getTtsEchoCooldownMs()}`);
});

test('Fix 1: greeting barge-in path exists in sendMessage and bypasses hold_speech_while_thinking', () => {
  assert(APP_SRC.includes("this._abortReason = 'greeting-barge-in'"), 'greeting barge-in abort missing in sendMessage');
  assert(APP_SRC.includes('(this._holdSpeechEnabled() || voiceComes) && this._fetchAbortController && !this._greetingInFlight'),
    'stt.onResult must allow barge-in during greeting even when hold_speech_while_thinking is true');
  assert(APP_SRC.includes('pcm_stream: true'), 'sendMessage POST body must advertise pcm_stream: true');
});

// ── Fix 2: Frontend raw PCM WebAudio scheduling & automatic WAV fallback ─────

test('Fix 2: ClawdBotMode schedules consecutive PCM chunks gaplessly and stops cleanly', async () => {
  const fakeCtx = makeFakeAudioContext();
  const h = buildClawdbotHarness({ audioCtx: fakeCtx });
  h.cm._audioCtx = fakeCtx;

  // Two 100ms chunks at 24000Hz = 2400 samples = 4800 bytes each
  const buf1 = Buffer.alloc(4800);
  buf1.writeInt16LE(16384, 0); // +0.5
  const buf2 = Buffer.alloc(4800);
  buf2.writeInt16LE(-16384, 0); // -0.5

  h.cm.playAudio(buf1.toString('base64'), 'pcm_s16le', 24000);
  h.cm.playAudio(buf2.toString('base64'), 'pcm_s16le', 24000);
  await new Promise((r) => setImmediate(r));

  assert(fakeCtx.scheduled.length === 2, `expected 2 scheduled PCM buffers, got ${fakeCtx.scheduled.length}`);
  const s0 = fakeCtx.scheduled[0];
  const s1 = fakeCtx.scheduled[1];
  assert(Math.abs(s0.buffer.getChannelData(0)[0] - 0.5) < 0.001, 'sample 0 decode mismatch');
  assert(Math.abs(s1.buffer.getChannelData(0)[0] + 0.5) < 0.001, 'sample 1 decode mismatch');
  assert(Math.abs(s1.startedAt - (s0.startedAt + 0.1)) < 1e-6,
    `second chunk must start seamlessly at s0+0.1s (got s0=${s0.startedAt}, s1=${s1.startedAt})`);

  // Finish playback -> triggers playNextAudio() drain
  s0.onended();
  assert(!h.cm._playNextCalls, 'must not drain while chunk 2 is still playing');
  s1.onended();
  assert(h.cm._playNextCalls === 1, 'must call playNextAudio() when final PCM chunk finishes');

  // Stop clears active scheduled sources
  h.cm.playAudio(buf1.toString('base64'), 'pcm_s16le', 24000);
  await new Promise((r) => setImmediate(r));
  h.cm.stopAudio();
  assert(fakeCtx.scheduled[2].stopped === true, 'stopAudio must stop scheduled PCM source');
  assert(h.cm._pcmActiveCount === 0, 'stopAudio must reset _pcmActiveCount');
});

test('Fix 2: PCM falls back to valid WAV blob queue when AudioContext is unavailable', () => {
  const h = buildClawdbotHarness({ audioCtx: null });
  h.cm._audioCtx = null;

  const pcm = Buffer.alloc(480);
  pcm.writeInt16LE(1000, 0);
  h.cm.playAudio(pcm.toString('base64'), 'pcm_s16le', 24000);

  assert(h.cm.audioQueue.length === 1, `expected 1 WAV fallback item, got ${h.cm.audioQueue.length}`);
  assert(h.cm.audioQueue[0].format === 'wav', `expected format=wav, got ${h.cm.audioQueue[0].format}`);
  const wav = Buffer.from(h.cm.audioQueue[0].base64, 'base64');
  assert(wav.slice(0, 4).toString('ascii') === 'RIFF', 'fallback header missing RIFF');
  assert(wav.slice(8, 12).toString('ascii') === 'WAVE', 'fallback header missing WAVE');
  assert(wav.readUInt32LE(24) === 24000, 'fallback WAV sample rate mismatch');
  assert(wav.readUInt32LE(40) === 480, 'fallback WAV data size mismatch');
});

test('Fix 2: TTSPlayer.queuePcmChunk schedules PCM via AudioContext and falls back cleanly', async () => {
  const { TTSPlayer, sandbox } = loadProviderClasses();
  const fakeCtx = makeFakeAudioContext();
  sandbox.window.AudioContext = function () { return fakeCtx; };
  const tp = new TTSPlayer();
  const pcm = Buffer.alloc(4800);
  await tp.queuePcmChunk(pcm.toString('base64'), 24000);
  assert(fakeCtx.scheduled.length === 1, 'TTSPlayer must schedule PCM buffer on AudioContext');
  tp.stop();
  assert(fakeCtx.scheduled[0].stopped === true, 'TTSPlayer.stop must stop scheduled PCM source');
});

// ── Silence timers ────────────────────────────────────────────

test('every engine waits for 3.5 s of quiet unless the profile says otherwise', () => {
  const { WebSpeechSTT, DeepgramStreamingSTT } = loadProviderClasses();
  const ws = new WebSpeechSTT();
  const dg = new DeepgramStreamingSTT();
  assert(ws.silenceDelayMs === 3500, `expected 3500ms, got ${ws.silenceDelayMs}`);
  assert(dg.silenceDelayMs === 3500, `expected 3500ms, got ${dg.silenceDelayMs}`);
});

(async () => {
  let failed = 0;
  for (const c of cases) {
    try {
      await c.fn();
      console.log('PASS  ' + c.name);
    } catch (e) {
      failed++;
      console.log('FAIL  ' + c.name + '\n      ' + e.message);
    }
  }
  console.log(`\n${cases.length - failed}/${cases.length} passed`);
  process.exit(failed ? 1 : 0);
})();

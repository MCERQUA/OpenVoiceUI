// voice-room.js: a spoken call on the REAL classes of src/app.js (app-harness.js) with a fake clock. In the room: the
// app's voice, which sounds for as long as a test says, and a person who says one word after the other. The microphone
// hears only while it is started. As in Chrome, stop() still gives the words that are on their way, abort() does not, and
// a recogniser that starts pushes out the one that is running.
'use strict';
const { makeApp } = require('./app-harness.js');

const WORD = 250;     // ms per spoken word
const LAG = 300;      // ms until a heard word is written down
const PAUSE = 450;    // ms of silence until the words are final
const OPENS = 50;     // ms from start() until it hears

// a piece of the voice as the server sends it, so many seconds long; pcm: one of a streamed voice
const sound = (seconds, pcm) => (pcm ? { type: 'audio', audio: btoa('\0'.repeat(48000 * seconds)), audio_format: 'pcm_s16le', sample_rate: 24000 }
    : { type: 'audio', audio: btoa(String(seconds)), audio_format: 'wav' });

// lag      ms the loudspeaker is behind
// stopLag  ms from stop() to the last words and the end; Infinity: it never ends
// finals   false: after stop() it ends without a final text
// short    it ends by itself after every pause, as on a phone
// quiet    the silence setting: ms without a word until his words are sent
// The rest goes to makeApp.
function room({ quiet = 1400, lag = 0, stopLag = 300, finals = true, short = false, ...opts } = {}) {
    const r = { recognizers: [], voice: 0, overs: 0, openWhileVoice: 0, trouble: null, noEnd: false };
    let app, after = [];
    const now = () => app.now();
    const later = (fn, ms) => app.w.setTimeout(fn, ms);

    class SpeechRecognition {
        constructor() { r.recognizers.push(this); this.starts = 0; this.on = false; this.words = []; this.results = []; }
        start() {
            if (this.on) throw Object.assign(new Error('already started'), { name: 'InvalidStateError' });
            r.recognizers.forEach((x) => x.fail('aborted'));
            Object.assign(this, { on: true, shut: false, words: [], results: [], hears: now() + OPENS });
            this.starts++;
            if (r.voice) r.openWhileVoice++;
            if (r.trouble) later(() => this.fail(r.trouble), 30);      // r.trouble: the microphone does not work now
        }
        fail(error) { if (this.on) { this.on = false; this.onerror?.({ error }); this.onend?.(); } }
        stop() { if (this.on && !this.shut) this.leave(stopLag, finals); }
        abort() { this.words = []; this.gone = this.on; this.leave(10, false); }
        leave(ms, last) {
            if (!this.on) return;
            const session = this.starts;
            this.shut = true;
            later(() => {
                if (!this.on || this.starts !== session) return;
                if (last && !this.gone) this.final();
                this.on = this.gone = false;
                this.onend?.();
            }, ms);
        }
        hear(word) {
            if (!this.on || this.gone) return;
            this.words.push(this.shut ? word.slice(0, Math.ceil(word.length / 2)) : word);    // stopped in the middle of it
            const words = this.words.slice(), all = this.words;
            later(() => { if (this.on && !this.gone && this.words === all) this.show(words, false); }, LAG);
            app.w.clearTimeout(this.pause);
            this.pause = later(() => { if (this.on && !this.shut) { this.final(); if (short) this.leave(60, false); } }, LAG + PAUSE);
        }
        final() { const words = this.words; this.words = []; if (words.length) this.show(words, true); }
        show(words, isFinal) {
            const last = this.results[this.results.length - 1];
            const i = last && !last.isFinal ? this.results.length - 1 : this.results.length;
            this.results[i] = Object.assign([{ transcript: (i ? ' ' : '') + words.join(' ') }], { isFinal });
            this.onresult?.({ resultIndex: i, results: this.results });
        }
    }

    // a piece of the voice is its length in seconds; the sound system counts how many pieces sound now. r.noEnd: it does
    // not say when a piece is over. A state other than "running" (a phone call): the voice and the clock stand still, and go
    // on from there with "running". A piece that is stopped meanwhile says so only then, as in Chrome. pace: how fast the
    // clock and the voice go while the state is "running": 1, slower, or 0. grain: the clock shows steps of so many seconds.
    class AudioContext {
        constructor() { Object.assign(this, { is: 'running', goes: 1, time: 0, since: now(), pieces: new Set(), destination: {}, outputLatency: lag / 1000 }); }
        get speed() { return this.is === 'running' ? this.goes : 0; }
        get state() { return this.is; }
        set state(v) { this.change({ is: v }); }
        set pace(v) { this.change({ goes: v }); }
        change(how) {
            this.pieces.forEach((s) => s.pause());
            Object.assign(this, { time: this.clock, since: now() }, how);
            [...this.pieces].forEach((s) => s.go());
        }
        get clock() { return this.time + (now() - this.since) * this.speed / 1000; }
        get currentTime() { return this.grain ? Math.floor(this.clock / this.grain) * this.grain : this.clock; }
        async resume() {}
        createAnalyser() { return { connect() {}, frequencyBinCount: 4 }; }
        decodeAudioData(bytes, ok, no) {
            const duration = Number(Buffer.from(bytes).toString());
            if (duration > 0) ok({ duration }); else no(new Error('no piece of a voice'));
        }
        createBuffer(channels, samples, rate) { return { duration: samples / rate, getChannelData: () => new Float32Array(samples) }; }
        createBufferSource() {
            const ctx = this;
            const silent = () => { if (s.sounds) { s.sounds = false; r.voice--; app.w.clearTimeout(s.timer); } };
            const over = () => { const did = s.sounds; s.done = true; silent(); if (did && !r.voice) { r.overs++; r.overAt = now(); } };
            const tell = () => {
                ctx.pieces.delete(s);
                s.onended?.();
                if (!r.voice) after = after.filter((x) => (--x.parts > 0 ? true : (later(x.fn, x.ms), false)));
            };
            const s = { connect() {}, sounds: false, pause: silent, go() {
                if (!ctx.speed) return;
                if (s.done) { if (s.stopped) tell(); return; }
                s.sounds = true;
                r.voice++;
                r.openWhileVoice += r.recognizers.filter((x) => x.on && !x.shut).length;
                s.timer = later(r.noEnd ? over : s.stop, (s.end - ctx.clock) * 1000 / ctx.speed);
            }, start(at = 0) {
                s.end = Math.max(at, ctx.clock) + s.buffer.duration;
                ctx.pieces.add(s);
                s.go();
            }, stop() {
                if (s.done) return;
                over();
                s.stopped = true;
                if (ctx.speed) tell();
            } };
            return s;
        }
    }

    app = makeApp({ ...opts, browser: { ...opts.browser, AudioContext, SpeechRecognition } });
    if (app.stt) app.stt.silenceDelayMs = quiet;
    delete app.cm.playAudio;   // the real one: the voice is wanted here
    const says = (text, { word = WORD } = {}) => text.split(' ').forEach((w, i) => later(() => {
        const ears = r.recognizers.filter((x) => x.on && !x.shut && now() >= x.hears);
        later(() => ears.forEach((x) => x.hear(w)), word);
    }, i * word));
    // one answer of the assistant: its words and how long each piece of its voice is (seconds)
    const answer = ([text, ...voice], { think = 250, pcm = false } = {}) => [think, { type: 'delta', text }, { type: 'text_done', response: text },
        ...voice.map((s) => sound(s, pcm)), ...(voice.length ? [] : [{ type: 'no_audio' }]), 30, 'end'];

    return Object.assign(r, {
        app, w: app.w, cm: app.cm, stt: app.stt, says, later, answer,
        // what the assistant answers next: [text, seconds, seconds ...] each
        answers: (...list) => { app.answers = list.map((x) => answer(x)); },
        // ms after the voice (after its n-th end from now) the person says something, or a function runs
        afterVoice: (ms, what, n = 1) => { after.push({ ms, parts: n, fn: typeof what === 'string' ? () => says(what) : what }); },
        // words that are in the microphone at once: the app's own voice, written down late
        burst: (text) => r.recognizers.filter((x) => x.on && !x.shut).forEach((x) => { x.words = []; x.show(text.split(' '), true); }),
        // the push-to-talk button is held while he speaks and for ms from the first word on
        hold: async (words, ms = words.split(' ').length * WORD) => {
            app.w.PTTButton._activateMic();
            await app.advance(100);
            if (words) says(words);
            await app.advance(ms);
            app.w.PTTButton._releaseMic();
        },
        shown: () => app.bubbles(),
        listens: () => r.recognizers.filter((x) => x.on && !x.shut).length,
        call: async (ms) => { await app.tapTalk(); await app.advance(ms); },
        // does the call still hear him?
        alive: async () => { const n = app.sent().length; says('are you there'); await app.advance(4000); return app.sent().slice(n).join('|') === 'are you there'; },
    });
}

module.exports = { room, sound };

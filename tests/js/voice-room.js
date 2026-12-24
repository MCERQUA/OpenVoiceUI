// voice-room.js: a spoken call on the REAL classes of src/app.js (app-harness.js) with a fake clock. In the room: the
// app's voice, which sounds for as long as a test says, and a person who says one word after the other. The microphone
// hears only while it is started. As in Chrome, stop() still gives the words that are on their way, abort() does not.
'use strict';
const { makeApp } = require('./app-harness.js');

const WORD = 250;     // ms per spoken word
const LAG = 300;      // ms until a heard word is written down
const PAUSE = 450;    // ms of silence until the words are final
const OPENS = 50;     // ms from start() until it hears

// lag: how many ms the loudspeaker is behind. The rest goes to makeApp.
function room({ lag = 0, ...opts } = {}) {
    const r = { recognizers: [], voice: 0, overs: 0, openWhileVoice: 0, log: [] };
    let app, after = [];
    const now = () => app.now();
    const later = (fn, ms) => app.w.setTimeout(fn, ms);

    class SpeechRecognition {
        constructor() { r.recognizers.push(this); this.starts = 0; this.on = false; this.words = []; this.results = []; }
        start() {
            if (this.on) throw Object.assign(new Error('already started'), { name: 'InvalidStateError' });
            Object.assign(this, { on: true, shut: false, words: [], results: [], hears: now() + OPENS });
            this.starts++;
            if (r.voice) r.openWhileVoice++;
        }
        stop() { this.leave(300, true); }
        abort() { this.words = []; this.gone = this.on; this.leave(10, false); }
        leave(ms, last) {
            if (!this.on || (this.shut && last)) return;
            this.shut = true;
            later(() => {
                if (!this.on) return;
                if (last && !this.gone) this.final();
                this.on = this.gone = false;
                this.onend?.();
            }, ms);
        }
        hear(word) {
            if (!this.on || this.gone) return;
            this.words.push(word);
            const words = this.words.slice(), all = this.words;
            later(() => { if (this.on && !this.gone && this.words === all) this.show(words, false); }, LAG);
            app.w.clearTimeout(this.pause);
            this.pause = later(() => { if (this.on && !this.shut) this.final(); }, LAG + PAUSE);
        }
        final() { const words = this.words; this.words = []; if (words.length) this.show(words, true); }
        show(words, isFinal) {
            const last = this.results[this.results.length - 1];
            const i = last && !last.isFinal ? this.results.length - 1 : this.results.length;
            this.results[i] = Object.assign([{ transcript: (i ? ' ' : '') + words.join(' ') }], { isFinal });
            this.onresult?.({ resultIndex: i, results: this.results });
        }
    }

    // a piece of the voice is its length in seconds; the sound system counts how many pieces sound now
    class AudioContext {
        constructor() { this.state = 'running'; this.destination = {}; this.outputLatency = lag / 1000; }
        get currentTime() { return now() / 1000; }
        async resume() {}
        createAnalyser() { return { connect() {}, frequencyBinCount: 4 }; }
        decodeAudioData(bytes, ok) { ok({ duration: Number(Buffer.from(bytes).toString()) }); }
        createBuffer(channels, samples, rate) { return { duration: samples / rate, getChannelData: () => new Float32Array(samples) }; }
        createBufferSource() {
            const s = { connect() {}, start(at = 0) {
                r.voice++;
                r.openWhileVoice += r.recognizers.filter((x) => x.on && !x.shut).length;
                s.timer = later(s.stop, Math.max(0, at - this.currentTime || 0) * 1000 + s.buffer.duration * 1000);
            }, stop() {
                if (s.done) return;
                s.done = true; r.voice--; app.w.clearTimeout(s.timer);
                if (!r.voice) { r.overs++; r.overAt = now(); }
                s.onended?.();
                if (!r.voice) after = after.filter((x) => (--x.parts > 0 ? true : (later(x.fn, x.ms), false)));
            } };
            s.start = s.start.bind(this);
            return s;
        }
    }

    app = makeApp({ ...opts, browser: { ...opts.browser, AudioContext, SpeechRecognition } });
    delete app.cm.playAudio;   // the real one: the voice is wanted here
    const says = (text, { word = WORD } = {}) => text.split(' ').forEach((w, i) => later(() => {
        const ears = r.recognizers.filter((x) => x.on && !x.shut && now() >= x.hears);
        later(() => ears.forEach((x) => x.hear(w)), word);
    }, i * word));

    return Object.assign(r, {
        app, w: app.w, cm: app.cm, stt: app.stt, says, later,
        // what the assistant answers next: its words and how long each piece of its voice is (seconds)
        answers: (...list) => { app.answers = list.map(([text, ...voice]) => [250, { type: 'delta', text }, { type: 'text_done', response: text },
            ...voice.map((s) => ({ type: 'audio', audio: btoa(String(s)), audio_format: 'wav' })), ...(voice.length ? [] : [{ type: 'no_audio' }]), 30, 'end']); },
        // ms after the voice (after its n-th end from now) the person says something, or a function runs
        afterVoice: (ms, what, n = 1) => { after.push({ ms, parts: n, fn: typeof what === 'string' ? () => says(what) : what }); },
        // words that are in the microphone at once: the app's own voice, written down late
        burst: (text) => r.recognizers.filter((x) => x.on && !x.shut).forEach((x) => { x.words = []; x.show(text.split(' '), true); }),
        shown: () => app.bubbles(),
        call: async (ms) => { await app.tapTalk(); await app.advance(ms); },
        // does the call still hear him?
        alive: async () => { const n = app.sent().length; says('are you there'); await app.advance(4000); return app.sent().slice(n).join('|') === 'are you there'; },
    });
}

module.exports = { room };

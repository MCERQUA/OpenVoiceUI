/*
 * SongKit: one song of /api/suno for canvas pages. <script src="/pages/_shared/song-kit.js"></script>
 *
 * SongKit.load(filename) -> kit. Never rejects; kit.ok false with kit.error when nothing is known. A part that is not
 *   there is null: file, bpm, cue (the cue sheet), lyrics {lines, words, source, offset}, stems {name: url}, midi,
 *   coverImages, dry, recovered, speech, secondVersion, wav, video. kit.raw is the server's answer.
 * kit.has(part), kit.price(part) -> {free, credits, label} | null, kit.buying(part)
 * kit.buy(part, clickEvent) -> fresh kit. The only paid call here. part: stems | stems_all | lyrics | midi |
 *   cover_image | wav | video. The clicked button must show price.label, and one click buys once.
 *
 * player = new SongKit.Player({context, output})
 * await player.load({name: url}) -> {loaded, failed}; unload(); play(); pause(); seek(s); setLoop(a, b); setLoop(null)
 * await player.setRate(r, {keepPitch}); setVolume(name, 0..1); player.volume; time; duration; playing; rate; loop
 * player.onended
 *
 * SongKit.beatAt(sheet, t) -> index of the last beat at or before t, -1 before the first
 * SongKit.nextBeat(sheet, t) -> {index, time, inBar} | null; SongKit.sectionAt(sheet, t) -> section | null
 * SongKit.onBeat(clock, sheet, fn, {ahead}) -> stop(). clock: a Player, or anything with time, rate, playing, loop
 *   (and context, an AudioContext, to be woken on time).
 *   fn({index, time, inBar, in}): `in` is the seconds left until the beat is heard (below 0: late). With `ahead`
 *   seconds, fn is called that much early, to schedule a sound at context.currentTime + in.
 */
(function (root) {
  'use strict';
  const PRICES = { lyrics: 0.5, stems: 10, stems_all: 50 };     // used when a `missing` note names no number
  const ORDERS = {
    stems: { action: 'stem_separate' }, stems_all: { action: 'stem_separate', type: 'split_stem' },
    lyrics: { action: 'timestamped_lyrics' }, midi: { action: 'midi' }, cover_image: { action: 'cover_image' },
    wav: { action: 'wav_convert' }, video: { action: 'music_video' },
  };
  const inFlight = new Map(), usedClicks = new WeakSet();
  const options = { pollMs: 5000, pollTries: 120 };
  const list = a => (a && a.length ? a : null);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  // the whole price: "110 credits" does not show "10 credits"
  const shows = (text, label) => ` ${text}`.toLowerCase().split(label).slice(0, -1).some(before => !/[\d.,]$/.test(before));

  async function suno(body) {
    const r = await fetch('/api/suno', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin',
      body: JSON.stringify(body),
    });
    return r.json();
  }

  function makeKit(filename, d, error) {
    const a = d || {};
    const ly = a.lyrics;
    const kit = {
      ok: !!d, error: d ? '' : String(error || 'No answer'), filename, title: a.title || filename, raw: d || null,
      file: a.file || null, bpm: a.bpm || null, cue: (a.cue && a.cue.sheet) || null,
      lyrics: ly ? { lines: list(ly.lines), words: list(ly.words), source: ly.source || '', offset: Number(ly.offset) || 0 } : null,
      stems: a.stems && Object.keys(a.stems).length ? a.stems : null,
      midi: list(a.midi), coverImages: list(a.cover_images), dry: list(a.dry), recovered: list(a.recovered),
      speech: list(a.speech), secondVersion: a.second_version || null, wav: a.wav || null, video: a.video || null,
      missing: Object.fromEntries((a.missing || []).map(m => [m.part, { action: m.action, note: m.note }])),
    };
    kit.has = part => {
      const s = kit.stems || {}, all = !!(s.drums && s.bass);
      if (part === 'stems') return !!(s.vocal && (s.instrumental || all));
      if (part === 'stems_all') return all;
      return !!({ lyrics: kit.lyrics, midi: kit.midi, cover_image: kit.coverImages, wav: kit.wav, video: kit.video, cue: kit.cue })[part];
    };
    kit.price = part => {
      if (kit.has(part)) return { free: true, credits: 0, label: 'free' };
      if (!kit.ok || !ORDERS[part]) return null;
      const note = (kit.missing[part === 'stems_all' ? 'stems' : part] || {}).note || '';
      if (/^free\b/.test(note)) return { free: true, credits: 0, label: 'free' };
      const m = note.match(part === 'stems_all' ? /(\d+(?:\.\d+)?) all stems/ : /(\d+(?:\.\d+)?) credits?/);
      const credits = m ? Number(m[1]) : (PRICES[part] ?? null);
      return { free: false, credits, label: credits === null ? 'paid' : `${credits} credits` };
    };
    kit.buying = part => inFlight.has(`${filename}\n${part}`);
    kit.buy = (part, event) => buy(kit, part, event);
    return kit;
  }

  async function load(filename) {
    try {
      const r = await fetch(`/api/suno?action=song_kit&filename=${encodeURIComponent(filename)}`,
        { cache: 'no-store', credentials: 'same-origin' });
      const d = await r.json();
      return d && d.action === 'song_kit' ? makeKit(filename, d) : makeKit(filename, null, d && (d.response || d.error));
    } catch (e) { return makeKit(filename, null, e.message); }
  }

  function buy(kit, part, event) {
    if (kit.has(part)) return Promise.resolve(kit);
    const no = why => Promise.reject(new Error(`Nothing was ordered: ${why}`));
    if (!event || !event.isTrusted || event.type !== 'click') return no('it needs a click by the person.');
    if (usedClicks.has(event)) return no('that click was already used.');
    const key = `${kit.filename}\n${part}`, price = kit.price(part);
    if (!price) return no(`${part} cannot be ordered for this song.`);
    const button = event.target && event.target.closest && event.target.closest('button, [role="button"]');
    if (!button || !shows(button.textContent, price.label)) return no(`the button does not show "${price.label}".`);
    usedClicks.add(event);
    if (!inFlight.has(key)) inFlight.set(key, order(kit.filename, part).finally(() => inFlight.delete(key)));
    return inFlight.get(key);
  }

  async function order(filename, part) {
    let d = await suno({ ...ORDERS[part], filename });
    const stems = ORDERS[part].action === 'stem_separate';
    for (let n = 0; ; n++) {
      if (d.action === 'error' || d.action === 'failed' || d.refused) {
        throw Object.assign(new Error(d.response || d.reason || 'The order failed.'), { code: d.code || '' });
      }
      if (d.action === 'complete' || d.status === 'complete' || d.action === 'timestamped_lyrics') break;
      const id = stems ? d.task_id : d.job_id;
      if (!id || n >= options.pollTries) throw new Error('Not ready yet. Ask again later: a running order is not paid twice.');
      await sleep(options.pollMs);
      try {
        const next = await suno(stems ? { action: 'stem_result', task_id: id, filename } : { action: 'status', job_id: id });
        if (next.status === 'not_found') throw new Error('gone');
        d = { task_id: d.task_id, job_id: d.job_id, ...next };
      } catch (e) { if (e.message === 'gone') throw new Error('The server lost track of the order.'); }
    }
    const fresh = await load(filename);
    if (!fresh.has(part)) throw new Error('The order finished, but the result is not saved yet.');
    return fresh;
  }

  /* ── time ─────────────────────────────────────────────── */
  function beatAt(sheet, t) {
    const b = (sheet && sheet.beats) || [];
    let lo = 0, hi = b.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (b[mid] <= t) lo = mid + 1; else hi = mid; }
    return lo - 1;
  }
  const inBar = (sheet, i) => (((i - (sheet.downbeat || 0)) % 4) + 4) % 4;
  function nextBeat(sheet, t) {
    const i = beatAt(sheet, t) + 1, b = (sheet && sheet.beats) || [];
    return i < b.length ? { index: i, time: b[i], inBar: inBar(sheet, i) } : null;
  }
  const sectionAt = (sheet, t) => ((sheet && sheet.sections) || []).find(s => t >= s.t0 && t < s.t1) || null;

  function onBeat(clock, sheet, fn, { ahead = 0 } = {}) {
    const beats = (sheet && sheet.beats) || [];
    let prev = null, timer = null, node = null, stopped = false;
    // The audio thread wakes us when there is a running context: page timers are delayed by tens of milliseconds.
    const wake = ms => {
      const c = clock.context;
      if (!c || c.state !== 'running' || !c.createConstantSource) { timer = setTimeout(tick, ms); return; }
      node = c.createConstantSource();
      node.offset.value = 0;
      node.connect(c.destination);
      node.onended = () => { node.disconnect(); tick(); };
      node.start();
      node.stop(c.currentTime + ms / 1000);
    };
    const tick = () => {
      let wait = 50;
      if (clock.playing && beats.length) {
        const rate = clock.rate || 1, loop = clock.loop, now = clock.time, pos = now + ahead * rate;
        if (prev !== null && loop && pos < prev - 0.05 && now >= loop.a - 0.2) prev = loop.a - 0.001;
        else if (prev === null || pos < prev - 0.05 || pos > prev + 0.5) prev = pos - 0.03;
        const upto = pos + 0.002 * rate;
        for (let i = beatAt(sheet, prev) + 1; i < beats.length && beats[i] <= upto; i++) {
          if (loop && now < loop.b && beats[i] >= loop.b - 0.001) break;     // the loop turns before it
          fn({ index: i, time: beats[i], inBar: inBar(sheet, i), in: (beats[i] - now) / rate });
        }
        prev = Math.max(prev, upto);
        const next = beats[beatAt(sheet, prev) + 1];
        if (next !== undefined) wait = Math.min(wait, (next - pos) / rate * 1000);
        if (loop && loop.b > now) wait = Math.min(wait, (loop.b - now) / rate * 1000 + 1);
      } else prev = null;
      if (!stopped) wake(Math.max(1, wait));
    };
    tick();
    return () => { stopped = true; clearTimeout(timer); if (node) node.onended = null; };
  }

  /* ── pitch-keeping speed ──────────────────────────────── */
  // Overlap-add (WSOLA). Every channel of every stem is cut at the same places, so the stems stay sample-aligned.
  async function stretch(channels, rate, { hop = 1024, seek = 384 } = {}) {
    const len = Math.max(...channels.map(c => c.length)), outLen = Math.ceil(len / rate);
    const guide = new Float32Array(len);
    for (const c of channels) for (let i = 0; i < c.length; i++) guide[i] += c[i];
    const win = Float32Array.from({ length: 2 * hop }, (_, i) => 0.5 - 0.5 * Math.cos(Math.PI * i / hop));
    const outs = channels.map(() => new Float32Array(outLen));
    const score = (ref, at, step) => {
      let dot = 0, energy = 1e-9;
      for (let i = 0; i < hop; i += step) { const x = guide[at + i] || 0; dot += x * (guide[ref + i] || 0); energy += x * x; }
      return dot / Math.sqrt(energy);
    };
    let prev = null;
    for (let k = 0, o = 0; o < outLen; k++, o += hop) {
      const nominal = Math.max(0, Math.round((o + hop) * rate - hop));
      let at = nominal;
      if (prev !== null) {
        const ref = prev + hop;
        let best = score(ref, nominal, 4);
        for (let d = -seek; d <= seek; d += 4) { const s = score(ref, nominal + d, 4); if (s > best) { best = s; at = nominal + d; } }
        const coarse = at;
        best = score(ref, coarse, 2);
        for (let d = -3; d <= 3; d++) { const s = score(ref, coarse + d, 2); if (s > best) { best = s; at = coarse + d; } }
      }
      for (let c = 0; c < channels.length; c++) {
        const src = channels[c], out = outs[c], n = Math.min(2 * hop, outLen - o);
        for (let i = 0; i < n; i++) out[o + i] += (src[at + i] || 0) * (k === 0 && i < hop ? 1 : win[i]);
      }
      prev = at;
      if (k % 256 === 255) await sleep(0);
    }
    return outs;
  }

  /* ── stems on one clock ───────────────────────────────── */
  class Player {
    constructor({ context, output, lead = 0.05 } = {}) {
      this.context = context || new (root.AudioContext || root.webkitAudioContext)();
      this._out = this.context.createGain();
      this._out.connect(output || this.context.destination);
      this._lead = lead;
      this._tracks = []; this._volumes = {}; this._sources = [];
      this._pos = 0; this._at = 0; this._rate = 1; this._keep = false; this._loop = null;
      this._loadNo = 0; this._rateNo = 0; this._wanted = 1;
      this.playing = false; this.onended = null; this.duration = 0;
    }

    async load(urls) {
      this.unload();
      const no = this._loadNo;
      const got = await Promise.all(Object.entries(urls).map(async ([name, url]) => {
        try {
          const r = await fetch(url, { credentials: 'same-origin' });
          if (!r.ok) throw new Error(r.status);
          return [name, await this.context.decodeAudioData(await r.arrayBuffer())];
        } catch (e) { return [name, null]; }
      }));
      const out = { loaded: got.filter(g => g[1]).map(g => g[0]), failed: got.filter(g => !g[1]).map(g => g[0]) };
      if (no !== this._loadNo) return { loaded: [], failed: [], stale: true };
      const tracks = got.filter(g => g[1]).map(([name, buffer]) => {
        const gain = this.context.createGain();
        gain.gain.value = this._volumes[name] ?? 1;
        gain.connect(this._out);
        return { name, buffer, slow: null, slowRate: 0, gain };
      });
      while (this._keep && this._wanted !== 1 && no === this._loadNo && tracks.some(t => t.slowRate !== this._wanted)) {
        await this._stretch(tracks, this._wanted);
      }
      if (no !== this._loadNo) return { loaded: [], failed: [], stale: true };
      this._tracks = tracks;
      this.duration = Math.max(0, ...tracks.map(t => t.buffer.duration));
      return out;
    }

    unload() {
      this._loadNo++;
      this._stop();
      for (const t of this._tracks) t.gain.disconnect();
      this._tracks = []; this.duration = 0; this._pos = 0; this._loop = null; this.playing = false;
    }

    async _stretch(tracks, rate) {
      const todo = tracks.filter(t => t.slowRate !== rate);
      if (!todo.length) return;
      const channels = [];
      for (const t of tracks) for (let c = 0; c < t.buffer.numberOfChannels; c++) channels.push(t.buffer.getChannelData(c));
      const outs = await stretch(channels, rate);
      if (rate !== this._wanted) return;       // another speed was asked for meanwhile
      let n = 0;
      for (const t of tracks) {
        const count = t.buffer.numberOfChannels;
        const slow = this.context.createBuffer(count, Math.ceil(t.buffer.length / rate), t.buffer.sampleRate);
        for (let c = 0; c < count; c++) slow.copyToChannel(outs[n++].subarray(0, slow.length), c);
        t.slow = slow; t.slowRate = rate;
      }
    }

    get _slow() { return this._keep && this._rate !== 1; }

    _position(at) {
      if (!this.playing) return this._pos;
      let p = this._pos + (at - this._at) * this._rate;
      const l = this._loop;
      if (l && p >= l.b && this._pos < l.b) p = l.a + (p - l.a) % (l.b - l.a);
      return Math.min(p, this.duration);
    }
    // the context time of the sample being heard now
    _heard() {
      const c = this.context, stamp = c.getOutputTimestamp && c.getOutputTimestamp();
      if (stamp && stamp.performanceTime > 0) {
        return Math.min(c.currentTime, stamp.contextTime + (performance.now() - stamp.performanceTime) / 1000);
      }
      return c.currentTime - (c.outputLatency || 0);
    }
    // a little below the start position until the first sample is out
    get time() { return this._position(this._heard()); }
    get rate() { return this._rate; }
    get loop() { return this._loop; }
    get volume() { return this._out.gain.value; }
    set volume(v) { this._out.gain.value = v; }

    _setLoopOn(source) {
      const l = this._loop, k = this._slow ? this._rate : 1;
      source.loop = !!l;
      if (l) { source.loopStart = l.a / k; source.loopEnd = l.b / k; }
    }

    _start() {
      this._stop();
      const at = this.context.currentTime + this._lead, slow = this._slow, k = slow ? this._rate : 1;
      let longest = null;
      this._sources = this._tracks.map(t => {
        const s = this.context.createBufferSource();
        s.buffer = slow ? t.slow : t.buffer;
        s.playbackRate.value = slow ? 1 : this._rate;
        this._setLoopOn(s);
        s.connect(t.gain);
        s.start(at, Math.min(this._pos / k, s.buffer.duration));
        if (!longest || s.buffer.duration > longest.buffer.duration) longest = s;
        return s;
      });
      this._at = at; this.playing = true;
      if (longest) longest.onended = () => {
        this._stop(); this.playing = false; this._pos = this.duration;
        if (this.onended) this.onended();
      };
    }

    _stop() {
      for (const s of this._sources) { s.onended = null; try { s.stop(); } catch (e) { /* not started */ } s.disconnect(); }
      this._sources = [];
    }

    play() {
      if (this.context.state === 'suspended' && this.context.resume) this.context.resume().catch(() => {});
      if (this.playing || !this._tracks.length) return;
      if (this._pos >= this.duration - 0.01) this._pos = 0;
      this._start();
    }

    pause() {
      if (!this.playing) return;
      const heard = this._heard();
      if (heard > this._at) this._pos = Math.max(0, this._position(heard));
      this.playing = false;
      this._stop();
    }

    seek(t) {
      const l = this._loop;
      this._pos = Math.max(0, Math.min(t, this.duration));
      if (l && this._pos >= l.b) this._pos = l.a;
      if (this.playing) this._start();
    }

    setLoop(a, b) {
      const now = this.playing ? Math.max(0, this._position(this.context.currentTime)) : this._pos;
      if (a && typeof a === 'object') { b = a.b; a = a.a; }
      const end = Math.min(b, this.duration || b);
      this._loop = a !== null && a !== undefined && end - a > 0.05 ? { a: Math.max(0, a), b: end } : null;
      if (this._loop && now >= this._loop.b) { this.seek(this._loop.a); return; }
      if (!this.playing) return;
      if (this.context.currentTime > this._at) { this._pos = now; this._at = this.context.currentTime; }
      this._sources.forEach(s => this._setLoopOn(s));
    }

    async setRate(rate, { keepPitch = false } = {}) {
      const r = Math.max(0.25, Math.min(4, Number(rate) || 1)), no = ++this._rateNo;
      this._wanted = r;
      if (keepPitch && r !== 1 && this._tracks.length) await this._stretch(this._tracks, r);
      if (no !== this._rateNo) return;
      const wasSlow = this._slow;
      const willBeSlow = keepPitch && r !== 1;
      // never before the start already scheduled: the anchor would no longer match the sound
      const when = Math.max(this._at, this.context.currentTime + (wasSlow || willBeSlow ? 0 : 0.02));
      if (this.playing) { this._pos = Math.max(0, this._position(when)); this._at = when; }
      this._rate = r; this._keep = keepPitch;
      if (!willBeSlow) for (const t of this._tracks) { t.slow = null; t.slowRate = 0; }
      if (!this.playing) return;
      if (wasSlow || willBeSlow) this._start();
      else for (const s of this._sources) s.playbackRate.setValueAtTime(r, when);
    }

    setVolume(name, v) {
      this._volumes[name] = Math.max(0, Math.min(1, v));
      const t = this._tracks.find(x => x.name === name);
      if (t) t.gain.gain.value = this._volumes[name];
    }
  }

  const SongKit = { load, Player, beatAt, nextBeat, sectionAt, onBeat, stretch, options };
  if (typeof module === 'object' && module.exports) module.exports = SongKit;
  else root.SongKit = SongKit;
})(typeof globalThis === 'object' ? globalThis : this);

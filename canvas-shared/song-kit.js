/*
 * SongKit: one song of /api/suno for canvas pages. <script src="/pages/_shared/song-kit.js"></script>
 *
 * SongKit.load(filename) -> kit. Never rejects; kit.ok false with kit.error when nothing is known. A part that is not
 *   there is null: file, bpm, cue (the cue sheet), lyrics {lines, words, source, offset}, stems {name: url}, midi,
 *   coverImages, dry, recovered, speech, secondVersion, wav, video. kit.raw is the server's answer.
 * kit.has(part), kit.price(part) -> {free, credits, label} | null, kit.buying(part)
 *   'lyrics' is any saved timing, lines too; 'words' is a time for each word, and its price is null when there is
 *   nothing to add to the saved lines.
 * kit.buy(part, clickEvent) -> fresh kit. The only paid call here. part: stems | stems_all | lyrics | words | midi |
 *   cover_image | wav | video. The clicked button must show price.label, and one click buys once.
 *
 * player = new SongKit.Player({context, output})
 * await player.load({name: url}) -> {loaded, failed}; unload(); play(); pause(); seek(s); setLoop(a, b); setLoop(null)
 * await player.setRate(r, {keepPitch}); setVolume(name, 0..1); player.volume; time; duration; playing; rate; loop
 * player.onended
 * play({lead}): this one start waits `lead` seconds, not the constructor's.
 * await player.brake(seconds): slows to a stop like a record, then paused; time is where it stopped. seek, setLoop or
 *   setRate during it ends the braking there and leaves the song paused, as pause does; play goes on from there.
 * With keepPitch a start, a seek and each new lap of a loop begin with the song itself from that point, after a fade
 *   of 1 ms: nothing from before the point is heard.
 * setRate while a song plays leaves no silence: the old sound runs on until the new one starts, 30 ms later, and they
 *   cross over 10 ms. time follows what is heard.
 * player.positionAt(contextTime): song position at that moment of the audio clock.
 * player.heard: the moment on the audio clock being heard now (output latency taken off); time is the position then.
 * player.names: the loaded tracks; player.buffers: {name: AudioBuffer} as decoded, for reading only.
 * player.output: the node it plays into; may be set while playing.
 *
 * SongKit.beatAt(sheet, t) -> index of the last beat at or before t, -1 before the first
 * SongKit.nextBeat(sheet, t) -> {index, time, inBar} | null; SongKit.sectionAt(sheet, t) -> section | null
 * SongKit.onBeat(clock, sheet, fn, {ahead}) -> stop(). clock: a Player, or anything with time, rate, playing, loop
 *   (and context, an AudioContext, to be woken on time).
 *   fn({index, time, inBar, in}): `in` is the seconds left until the beat is heard (below 0: late). With `ahead`
 *   seconds, fn is called that much early, to schedule a sound at context.currentTime + in.
 *
 * In the app's canvas (the frame #canvas-iframe):
 * - <html> gets the class in-app, and --app-top / --app-side say how much room the app's own buttons take. A page
 *   keeps its controls inside that; both are 0 outside the app.
 * - a song that starts (a Player, or an <audio>/<video> of the page) pauses the app's own music player.
 * - when the app closes the canvas, SongKit.onAway(fn) is called, then every Player and media element is paused and
 *   their audio clocks suspended. While the canvas is closed nothing starts: a song asked for then stays paused.
 * SongKit.away() -> the canvas is closed just now.
 */
(function (root) {
  'use strict';
  // seconds of slowed sound: the first piece (a background tab's timers run once a second), the first one after a
  // loop change (it has to be ready within 30 ms), the others, and how much is kept ready
  const FIRST = 1.2, REJOIN = 0.2, CHUNK = 2, AHEAD = 20;
  const PRICES = { lyrics: 0.5, words: 0.5, stems: 10, stems_all: 50 };     // used when a `missing` note names no number
  const ORDERS = {
    stems: { action: 'stem_separate' }, stems_all: { action: 'stem_separate', type: 'split_stem' },
    lyrics: { action: 'timestamped_lyrics' }, midi: { action: 'midi' }, cover_image: { action: 'cover_image' },
    wav: { action: 'wav_convert' }, video: { action: 'music_video' },
  };
  ORDERS.words = ORDERS.lyrics;       // 'lyrics': any saved lines will do; 'words': each word has its time
  const orderKey = (filename, part) => `${filename}\n${part === 'words' ? 'lyrics' : part}`;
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
      if (part === 'words') return !!(kit.lyrics && kit.lyrics.words);
      return !!({ lyrics: kit.lyrics, midi: kit.midi, cover_image: kit.coverImages, wav: kit.wav, video: kit.video, cue: kit.cue })[part];
    };
    kit.price = part => {
      if (kit.has(part)) return { free: true, credits: 0, label: 'free' };
      if (!kit.ok || !ORDERS[part]) return null;
      const wanted = kit.missing[{ stems_all: 'stems', words: 'lyrics' }[part] || part];
      if (part === 'words' && kit.lyrics && !wanted) return null;     // the server has nothing to add to these lines
      const note = (wanted || {}).note || '';
      if (/^free\b/.test(note)) return { free: true, credits: 0, label: 'free' };
      const m = note.match(part === 'stems_all' ? /(\d+(?:\.\d+)?) all stems/ : /(\d+(?:\.\d+)?) credits?/);
      const credits = m ? Number(m[1]) : (PRICES[part] ?? null);
      return { free: false, credits, label: credits === null ? 'paid' : `${credits} credits` };
    };
    kit.buying = part => inFlight.has(orderKey(filename, part));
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
    const key = orderKey(kit.filename, part), price = kit.price(part);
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
  // The slowed song is cut in steps of `hop` output samples, and a step needs only where the one before was cut
  // (`seed`): any stretch of it can be made on its own and joins the next without a mark.
  const HOP = 1024, SEEK = 384;
  const CROSS = 0.01;               // seconds of crossfade from the old sound to the new at a change of speed
  const IN = 48, OUT = 96;          // samples of fade where a run starts and a lap ends, so neither clicks
  const FADE = Float32Array.from({ length: 2 * HOP }, (_, i) => 0.5 - 0.5 * Math.cos(Math.PI * i / HOP));
  let guide = new Float32Array(0);

  // Writes slowed samples v0 .. v0+n of every channel to outs[c] from `to` on. `join` is {floor} for a fresh start
  // at source sample `floor` (a seek, a new lap): nothing before it is read, so it cannot be heard. The source is
  // copied as it is for at least half a step, then blended into the stretch. Else `join` is joinAt() of the piece
  // before. All the state a step needs is in `join`, so any stretch of one run can be made on its own.
  function render(channels, outs, to, v0, n, rate, join) {
    const k0 = Math.floor(v0 / HOP), k1 = Math.floor((v0 + n - 1) / HOP);
    const nominal = k => Math.max(0, Math.round((k + 1) * HOP * rate - HOP));
    const fresh = join.seed === undefined, floor = join.floor;
    const head = fresh ? v0 : join.head;                                     // where the run began, for its fade in
    const hold = fresh ? Math.floor((v0 + HOP / 2 - 1) / HOP) : join.hold;   // the last step that only copies
    const seed = fresh ? floor - (v0 - k0 * HOP) - HOP : join.seed;
    const piece = { v0, n, k0, seed, floor, head, hold, cuts: [] };
    // the channels summed, for as much of the song as these steps can look at
    const lo = Math.min(piece.seed + HOP, nominal(k0) - SEEK - 4);
    const hi = Math.max(piece.seed + 2 * HOP, nominal(k1) + SEEK + 4 + 2 * HOP);
    if (guide.length < hi - lo) guide = new Float32Array(hi - lo);
    guide.fill(0);
    for (const c of channels) for (let i = Math.max(0, lo), end = Math.min(c.length, hi); i < end; i++) guide[i - lo] += c[i];
    const score = (ref, at, step) => {
      let dot = 0, energy = 1e-9;
      for (let i = 0; i < HOP; i += step) { const x = guide[at - lo + i] || 0; dot += x * (guide[ref - lo + i] || 0); energy += x * x; }
      return dot / Math.sqrt(energy);
    };
    let prev = piece.seed;
    for (let k = k0; k <= k1; k++) {
      const want = Math.max(floor, nominal(k)), ref = prev + HOP;
      let at = ref;
      if (k > hold) {
        let best = score(ref, want, 4);
        at = want;
        for (let d = -SEEK; d <= SEEK; d += 4) {
          if (want + d < floor) continue;
          const s = score(ref, want + d, 4); if (s > best) { best = s; at = want + d; }
        }
        const coarse = at;
        best = score(ref, coarse, 2);
        for (let d = -3; d <= 3; d++) {
          if (coarse + d < floor) continue;
          const s = score(ref, coarse + d, 2); if (s > best) { best = s; at = coarse + d; }
        }
      }
      const from = Math.max(v0, k * HOP), end = Math.min(v0 + n, (k + 1) * HOP);
      for (let c = 0; c < channels.length; c++) {
        const src = channels[c], out = outs[c];
        for (let v = from; v < end; v++) {
          const i = v - k * HOP;
          out[to + v - v0] = (src[ref + i] || 0) * FADE[HOP + i] + (src[at + i] || 0) * FADE[i];
        }
      }
      piece.cuts.push(at);
      prev = at;
    }
    for (let v = v0; v < Math.min(v0 + n, head + IN); v++) for (const out of outs) out[to + v - v0] *= (v - head) / IN;
    return piece;
  }
  // what carries `piece` on at slowed sample v, when it runs up to or across v: the cut before, and its start
  const joinAt = (piece, v) => {
    const i = Math.floor(v / HOP) - 1 - piece.k0;
    return { seed: i < 0 ? piece.seed : piece.cuts[i], floor: piece.floor, head: piece.head, hold: piece.hold };
  };

  async function stretch(channels, rate) {
    const outLen = Math.ceil(Math.max(...channels.map(c => c.length)) / rate);
    const outs = channels.map(() => new Float32Array(outLen));
    for (let v = 0, piece = null; v < outLen; v += piece.n) {
      piece = render(channels, outs, v, v, Math.min(256 * HOP, outLen - v), rate, piece ? joinAt(piece, v) : { floor: 0 });
      await sleep(0);
    }
    return outs;
  }

  /* ── inside the app's canvas ──────────────────────────── */
  const players = new Set(), leavers = [];
  const framed = () => !!root.parent && root.parent !== root;
  // the app hides the canvas with display:none, which takes the frame's boxes away
  function away() {
    try { const f = root.frameElement; return !!f && !f.getClientRects().length; } catch (e) { return false; }
  }
  function quietApp() {
    if (framed()) root.parent.postMessage({ type: 'canvas-action', action: 'pause-music' }, root.location.origin);
  }
  function leave() {
    for (const fn of leavers) { try { fn(); } catch (e) { console.error(e); } }
    const clocks = new Set();
    for (const p of players) { p.pause(); clocks.add(p.context); }
    for (const m of root.document.querySelectorAll('audio, video')) m.pause();
    // what a page plays past the players (pads, clicks, an echo's tail) stops with the clock
    for (const c of clocks) if (c.state === 'running' && c.suspend) c.suspend().catch(() => {});
  }
  const onAway = fn => { leavers.push(fn); };
  if (root.document && root.addEventListener) {
    let inApp = false;
    try { inApp = !!root.frameElement && root.frameElement.id === 'canvas-iframe'; } catch (e) { /* another site's frame */ }
    const style = root.document.createElement('style');
    // Over the frame: side tabs 44px wide, corner buttons that end 50px from the edges, and along the top, between the
    // corners, the settings tab and the report button (the lower one ends 38px down). Narrow upright phones: 50px.
    style.textContent = ':root{--app-top:0px;--app-side:0px}:root.in-app{--app-top:40px;--app-side:52px}'
      + '@media (orientation:portrait) and (max-width:768px){:root.in-app{--app-side:50px}}';
    root.document.head.appendChild(style);
    if (inApp) root.document.documentElement.classList.add('in-app');
    root.addEventListener('message', e => {
      if (e.origin !== root.location.origin || e.source !== root.parent || !e.data || e.data.type !== 'canvas-hidden') return;
      leave();
    });
    root.document.addEventListener('play', e => { if (away()) e.target.pause(); else if (!e.target.muted) quietApp(); }, true);
  }

  /* ── stems on one clock ───────────────────────────────── */
  class Player {
    constructor({ context, output, lead = 0.05 } = {}) {
      this.context = context || new (root.AudioContext || root.webkitAudioContext)();
      this._out = this.context.createGain();
      this._to = output || this.context.destination;
      this._out.connect(this._to);
      this._braking = null;
      this._lead = lead;
      this._tracks = []; this._volumes = {}; this._plain = [];
      this._faders = []; this._leaving = []; this._changed = -1;
      // at another speed with the same pitch: the slowed pieces scheduled, how many samples of them since _at
      this._chunks = []; this._made = 0; this._last = null; this._before = null; this._timer = null;
      this._pos = 0; this._at = 0; this._rate = 1; this._keep = false; this._loop = null;
      this._loadNo = 0;
      this.playing = false; this.onended = null; this.duration = 0;
    }

    async load(urls) {
      this.unload();
      players.add(this);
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
        return { name, buffer, gain };
      });
      this._tracks = tracks;
      this.duration = Math.max(0, ...tracks.map(t => t.buffer.duration));
      return out;
    }

    unload() {
      this._loadNo++;
      const brake = this._braking;
      this._stop();
      if (brake) brake.done();
      this._before = null;
      for (const t of this._tracks) t.gain.disconnect();
      this._tracks = []; this.duration = 0; this._pos = 0; this._loop = null; this.playing = false;
    }

    get _slow() { return this._keep && this._rate !== 1; }

    _position(at) {
      if (!this.playing) return this._pos;
      const brake = this._braking;
      if (brake && at > brake.at) {                    // the speed falls evenly to nothing
        const t = Math.min(at - brake.at, brake.length);
        return this._wrap(brake.pos + this._rate * (t - t * t / (2 * brake.length)), brake.pos, this._loop);
      }
      let pos = this._pos, start = this._at, loop = this._loop, rate = this._rate;
      let old = this._before;
      if (old && at < start) {                         // still on what was scheduled before
        while (old.before && at < old.before.end) old = old.before;
        pos = old.pos; start = old.at; loop = old.loop; rate = old.rate; at = Math.min(at, old.end);
      } else if (this._slow) {
        const made = this._at + this._made / this.context.sampleRate;
        if (made < this.context.currentTime) at = Math.min(at, made);      // run out: no further than there was sound
      }
      return this._wrap(pos + (at - start) * rate, pos, loop);
    }
    // how position goes with time as it is, to hold on to until `end`
    _mapping(end) {
      for (let o = this._before; o; o = o.before) if (o.before && o.before.end < this.context.currentTime - 2) o.before = null;
      return { pos: this._pos, at: this._at, loop: this._loop, rate: this._rate, end, before: this._before };
    }
    _wrap(p, from, loop) {
      if (loop && p >= loop.b && from < loop.b) p = loop.a + (p - loop.a) % (loop.b - loop.a);
      return Math.min(p, this.duration);
    }
    positionAt(contextTime) { return this._position(contextTime); }
    get heard() { return this._heard(); }
    get names() { return this._tracks.map(t => t.name); }
    get buffers() { return Object.fromEntries(this._tracks.map(t => [t.name, t.buffer])); }
    get output() { return this._to; }
    set output(node) { this._out.disconnect(); this._to = node; this._out.connect(node); }
    // the names two pages used before there were public ones; remove with the next version
    get _sources() { return this._plain.concat(...this._chunks.map(c => c.sources)); }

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
      const l = this._loop;
      source.loop = !!l;
      if (l) { source.loopStart = l.a; source.loopEnd = l.b; }
    }

    _finish() {
      const brake = this._braking;
      this._stop(); this.playing = false; this._pos = this.duration;
      if (this.onended) this.onended();
      if (brake) brake.done();
    }

    _start(lead = this._lead) {
      this._stop();
      this._before = null;
      this._run(this.context.currentTime + lead, FIRST);
    }

    // one run of sound from _pos at context time `at`, through faders of its own
    _run(at, seconds) {
      this._faders = this._tracks.map(t => { const g = this.context.createGain(); g.connect(t.gain); return g; });
      if (this._slow) { this._startSlow(at, null, seconds); return; }
      let longest = null;
      this._plain = this._tracks.map((t, i) => {
        const s = this.context.createBufferSource();
        s.buffer = t.buffer;
        s.playbackRate.value = this._rate;
        this._setLoopOn(s);
        s.connect(this._faders[i]);
        s.start(at, Math.min(this._pos, s.buffer.duration));
        s.startsAt = at;
        if (!longest || s.buffer.duration > longest.buffer.duration) longest = s;
        return s;
      });
      this._at = at; this.playing = true;
      if (longest) longest.onended = () => this._finish();
    }

    // Slowed with the same pitch: only the next AHEAD seconds exist, made CHUNK by CHUNK and dropped once heard.
    // _at is a whole sample, and sample m from there is at song position _position(_at + m / sampleRate).
    _startSlow(from, last, seconds = FIRST) {
      const sr = this.context.sampleRate;
      this._made = 0; this._last = last;
      const chunk = this._render(seconds);
      this._at = Math.ceil(Math.max(from, this.context.currentTime + Math.min(this._lead, 0.02)) * sr - 1e-6) / sr;
      this.playing = true;
      this._schedule(chunk);
      clearTimeout(this._timer);
      this._timer = setTimeout(() => this._pump(), 0);
    }

    // where the song ends, in samples from _at (never, inside a loop)
    _end() {
      const l = this._loop;
      if (l && this._pos < l.b) return Infinity;
      return Math.max(1, Math.round((this.duration - this._pos) / this._rate * this.context.sampleRate));
    }

    // the next `seconds` of slowed sound, not yet scheduled
    _render(seconds) {
      const sr = this.context.sampleRate, rate = this._rate, l = this._loop;
      const m = this._made, n = Math.max(1, Math.min(Math.round(seconds * sr), this._end() - m));
      const buffers = this._tracks.map(t => this.context.createBuffer(t.buffer.numberOfChannels, n, sr));
      const src = [], outs = [];
      this._tracks.forEach((t, i) => {
        for (let c = 0; c < t.buffer.numberOfChannels; c++) {
          src.push(t.buffer.getChannelData(c)); outs.push(buffers[i].getChannelData(c));
        }
      });
      let last = this._last;
      const pieces = [];
      for (let done = 0, count; done < n; done += count) {
        const at = m + done;
        let start = 0, stop = Infinity, song = this._pos, lap = 0;
        if (l && this._pos < l.b) {                    // lap ends are each rounded from the exact value: no drift
          const first = (l.b - this._pos) / rate * sr, length = (l.b - l.a) / rate * sr;
          lap = Math.max(0, Math.floor((at - first) / length));
          while (Math.round(first + lap * length) <= at) lap++;
          stop = Math.round(first + lap * length);
          if (lap) { start = Math.round(first + (lap - 1) * length); song = l.a; }
        }
        const v = Math.round(song / rate * sr) + at - start;
        count = Math.min(stop - at, n - done);
        const join = last && !(lap && at === start) && last.v0 + last.n + 2 >= v && last.v0 <= v
          ? joinAt(last, v) : { floor: Math.round(song * sr + (at - start) * rate) };
        last = render(src, outs, done, v, count, rate, join);
        // the end of a lap fades out: the next one starts somewhere else in the song
        for (let j = Math.max(done, stop - OUT - m); j < done + count; j++) for (const out of outs) out[j] *= (stop - 1 - m - j) / OUT;
        last.m = at;
        this._last = last;
        pieces.push(last);
      }
      return { m, n, buffers, pieces };
    }

    _schedule(chunk) {
      const sr = this.context.sampleRate, at = this._at + chunk.m / sr;
      chunk.sources = this._tracks.map((t, i) => {
        const s = this.context.createBufferSource();
        s.buffer = chunk.buffers[i];
        s.connect(this._faders[i]);
        s.start(at);
        s.startsAt = at;
        return s;
      });
      delete chunk.buffers;
      this._made = chunk.m + chunk.n;
      chunk.last = this._made >= this._end();
      this._chunks.push(chunk);
      chunk.sources[0].onended = () => {
        this._drop(chunk);
        if (chunk.last) this._finish();
        else this._pump();
      };
    }

    // A change between speeds that cannot be ramped: the old sound runs on until the new one starts, and they cross.
    _switch(rate, keep) {
      const sr = this.context.sampleRate, now = this.context.currentTime;
      // a finger on a slider: little is made ahead for each value. Never in a hidden tab, whose timers come once a second.
      const quick = now - this._changed < 0.25 && !(typeof document === 'object' && document.hidden);
      this._changed = now;
      // a run that has not started yet is replaced, at the same moment
      const at = this._at - now > 0.012 ? this._at : Math.ceil((now + 0.03) * sr) / sr;
      const pos = Math.max(0, this._position(at));
      if (at > this._at) this._before = this._mapping(at);
      this._pos = pos; this._at = at;
      clearTimeout(this._timer);
      const old = { sources: this._plain.concat(...this._chunks.map(x => x.sources)), faders: this._faders };
      for (const s of old.sources) s.onended = null;
      this._plain = []; this._chunks = []; this._made = 0; this._last = null;
      this._rate = rate; this._keep = keep;
      this._run(at, REJOIN);
      this._leave(old, this._at);
      if (this._leaving.length) {
        for (const f of this._faders) {
          f.gain.setValueAtTime(0, this._at);
          f.gain.linearRampToValueAtTime(1, this._at + CROSS);
        }
      }
      if (!this._slow) return;
      clearTimeout(this._timer);
      if (!quick && this._made < this._end()) this._schedule(this._render(FIRST - REJOIN));   // timers can be a second late
      this._timer = setTimeout(() => this._pump(), quick ? 60 : 0);
    }

    // fades the sound of an earlier run out from `at`; what would only start after it is not heard at all
    _leave(run, at) {
      const drop = s => { s.onended = null; try { s.stop(); } catch (e) { /* ended */ } s.disconnect(); };
      const sounds = run.sources.some(s => s.startsAt < at - 1e-6);
      const stay = sounds ? run.sources.filter(s => s.startsAt < at + CROSS) : [];
      for (const s of run.sources) if (!stay.includes(s)) drop(s);
      if (!stay.length) { for (const f of run.faders) f.disconnect(); return; }
      const leaving = { sources: stay, faders: run.faders };
      this._leaving.push(leaving);
      for (const f of run.faders) {
        f.gain.setValueAtTime(1, at);
        f.gain.linearRampToValueAtTime(0, at + CROSS);
      }
      let sounding = stay.length;
      for (const s of stay) {
        s.onended = () => {
          s.disconnect();
          if (--sounding) return;
          for (const f of leaving.faders) f.disconnect();
          this._leaving = this._leaving.filter(x => x !== leaving);
        };
        s.stop(at + CROSS);
      }
    }

    _drop(chunk) {
      for (const s of chunk.sources) { s.onended = null; s.disconnect(); }
      this._chunks = this._chunks.filter(c => c !== chunk);
    }

    _pump() {
      clearTimeout(this._timer);
      if (!this.playing || !this._slow || this._braking) return;
      const c = this.context, sr = c.sampleRate;
      let wait = 200;
      if (this._made < this._end() && this._at + this._made / sr - c.currentTime < AHEAD) {
        const before = c.currentTime, started = performance.now();
        const chunk = this._render(CHUNK);
        const now = c.state === 'running' ? Math.max(c.currentTime, before + (performance.now() - started) / 1000) : c.currentTime;
        const due = this._at + chunk.m / sr;
        if (due < now + 0.005) {                       // not ready in time: the song goes on a moment later
          const pos = this._position(due);
          this._before = this._mapping(due);
          this._pos = pos;
          this._at = Math.ceil((now + 0.03) * sr) / sr;
          for (const piece of chunk.pieces) piece.m -= chunk.m;
          chunk.m = 0;
        }
        this._schedule(chunk);
        wait = 0;
      }
      this._timer = setTimeout(() => this._pump(), wait);
    }

    // Takes back what is scheduled from sample `m` (context time `at`) on. Returns the piece that plays up to there.
    _cut(m, at) {
      let last = null;
      for (const chunk of this._chunks) for (const p of chunk.pieces) if (p.m < m && p.m + p.n >= m) last = p;
      for (const chunk of [...this._chunks]) {
        if (chunk.m >= m) { for (const s of chunk.sources) { s.onended = null; s.stop(); } this._drop(chunk); }
        else if (chunk.m + chunk.n > m) { for (const s of chunk.sources) s.stop(at); chunk.last = false; }
      }
      return last;
    }

    // The loop changed while slowed: what is scheduled from a moment on is made again, joined to what plays now.
    _replan(loop) {
      const sr = this.context.sampleRate;
      const scheduled = Math.round(this._at * sr);
      const frame = Math.max(scheduled, Math.ceil((this.context.currentTime + 0.03) * sr));
      const at = frame / sr, m = frame - scheduled;
      const pos = m ? Math.max(0, this._position(at)) : this._pos;
      const last = this._cut(m, at);
      if (m) this._before = this._mapping(at);
      this._loop = loop;
      this._pos = loop && pos >= loop.b ? loop.a : pos;
      this._startSlow(at, pos === this._pos ? last : null, REJOIN);
    }

    brake(seconds = 1) {
      if (!this.playing) return Promise.resolve();
      if (this._braking) return this._braking.promise;
      const sr = this.context.sampleRate, length = Math.max(0.05, seconds);
      const scheduled = Math.round(this._at * sr);
      const frame = Math.max(scheduled, Math.ceil((this.context.currentTime + 0.06) * sr));
      const at = frame / sr, m = frame - scheduled;
      if (this._slow && m > this._made) { this.pause(); return Promise.resolve(); }      // nothing is sounding
      const brake = { at, length, pos: Math.max(0, this._position(at)) };
      brake.promise = new Promise(done => { brake.done = done; });
      let sources = this._plain;
      if (this._slow) {
        // one piece that holds all the braking gets through, joined to what plays now
        this._last = this._cut(m, at);
        this._made = m;
        const chunk = this._render(length / 2 + 0.1);
        this._schedule(chunk);
        chunk.last = false;
        sources = chunk.sources;
        clearTimeout(this._timer);
      }
      this._braking = brake;
      const over = () => {
        if (this._braking !== brake) return;
        const pos = this._position(at + length);
        if (pos >= this.duration - 0.001) { this._finish(); return; }
        this._stop(); this.playing = false; this._pos = pos;
        brake.done();
      };
      for (const s of sources) {
        const speed = this._slow ? 1 : this._rate;
        s.onended = null;
        s.playbackRate.setValueAtTime(speed, at);
        s.playbackRate.linearRampToValueAtTime(0, at + length);
        s.stop(at + length);
      }
      const longest = sources.reduce((a, b) => (b.buffer.duration > a.buffer.duration ? b : a));
      longest.onended = over;
      return brake.promise;
    }

    // ends the braking where it has got to: paused
    _endBrake() {
      if (this._braking) this.pause();
    }

    _stop() {
      clearTimeout(this._timer);
      for (const s of this._plain) { s.onended = null; try { s.stop(); } catch (e) { /* not started */ } s.disconnect(); }
      this._plain = [];
      for (const run of this._leaving) for (const s of run.sources) { s.onended = null; try { s.stop(); } catch (e) { /* ended */ } s.disconnect(); }
      for (const g of this._faders.concat(...this._leaving.map(x => x.faders))) g.disconnect();
      this._faders = []; this._leaving = [];
      this._braking = null;
      for (const chunk of [...this._chunks]) { for (const s of chunk.sources) { s.onended = null; s.stop(); } this._drop(chunk); }
      this._made = 0; this._last = null;
    }

    play({ lead } = {}) {
      if (away()) return;
      if (this.context.state === 'suspended' && this.context.resume) this.context.resume().catch(() => {});
      this._endBrake();
      if (this.playing || !this._tracks.length) return;
      if (this._pos >= this.duration - 0.01) this._pos = 0;
      quietApp();
      this._start(lead);
    }

    pause() {
      if (!this.playing) return;
      const heard = this._heard(), brake = this._braking;
      if (heard > this._at || this._before) this._pos = Math.max(0, this._position(heard));
      this.playing = false;
      this._stop();
      if (brake) brake.done();
    }

    seek(t) {
      this._endBrake();
      const l = this._loop;
      this._pos = Math.max(0, Math.min(t, this.duration));
      if (l && this._pos >= l.b) this._pos = l.a;
      if (this.playing) this._start();
    }

    setLoop(a, b) {
      this._endBrake();
      const now = this.playing ? Math.max(0, this._position(this.context.currentTime)) : this._pos;
      if (a && typeof a === 'object') { b = a.b; a = a.a; }
      const end = Math.min(b, this.duration || b);
      const loop = a !== null && a !== undefined && end - a > 0.05 ? { a: Math.max(0, a), b: end } : null;
      if (loop && now >= loop.b) { this._loop = loop; this.seek(loop.a); return; }
      if (this.playing && this._slow) {
        const old = this._loop;
        if ((loop && `${loop.a} ${loop.b}`) !== (old && `${old.a} ${old.b}`)) this._replan(loop);
        return;
      }
      this._loop = loop;
      if (!this.playing) return;
      if (this.context.currentTime > this._at) { this._pos = now; this._at = this.context.currentTime; }
      this._plain.forEach(s => this._setLoopOn(s));
    }

    async setRate(rate, { keepPitch = false } = {}) {
      this._endBrake();
      const r = Math.max(0.25, Math.min(4, Number(rate) || 1));
      const wasSlow = this._slow;
      const willBeSlow = keepPitch && r !== 1;
      if (wasSlow && willBeSlow && r === this._rate) return;
      if (!this.playing) { this._rate = r; this._keep = keepPitch; return; }
      if (wasSlow || willBeSlow) { this._switch(r, keepPitch); return; }
      // never before the start already scheduled: the anchor would no longer match the sound
      const when = Math.max(this._at, this.context.currentTime + 0.02);
      const pos = Math.max(0, this._position(when));
      if (when > this._at) this._before = this._mapping(when);
      this._pos = pos; this._at = when;
      this._rate = r; this._keep = keepPitch;
      for (const s of this._plain) s.playbackRate.setValueAtTime(r, when);
    }

    setVolume(name, v) {
      this._volumes[name] = Math.max(0, Math.min(1, v));
      const t = this._tracks.find(x => x.name === name);
      if (t) t.gain.gain.value = this._volumes[name];
    }
  }

  const SongKit = { load, Player, beatAt, nextBeat, sectionAt, onBeat, stretch, options, away, onAway };
  if (typeof module === 'object' && module.exports) module.exports = SongKit;
  else root.SongKit = SongKit;
})(typeof globalThis === 'object' ? globalThis : this);

// song-kit.test.js — the logic of canvas-shared/song-kit.js, without a browser: ordering, missing parts, time, speed.
//
//   node tests/js/song-kit.test.js            (KIT=<file> runs it against another copy)
const path = require('path');
const SongKit = require(process.env.KIT || path.join(__dirname, '..', '..', 'canvas-shared', 'song-kit.js'));

let failed = 0;
const check = (name, ok, got) => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  -> ' + JSON.stringify(got)}`);
  if (!ok) failed++;
};
const sleep = ms => new Promise(r => setTimeout(r, ms));

// The server's `missing` notes; tests/test_song_kit.py checks them against the real ones.
const MISSING = [
  ['cue', '', 'made after a song is saved'], ['lyrics', 'timestamped_lyrics', 'paid once, then saved'],
  ['stems', 'stem_separate', 'paid: 10 credits vocal + instrumental, 50 all stems'], ['midi', 'midi', 'paid; needs stems first'],
].map(([part, action, note]) => ({ part, action, note }));
const bare = { action: 'song_kit', title: 'T', stems: {}, midi: [], cover_images: [], cue: null, lyrics: null, missing: MISSING };
const full = { ...bare, stems: { vocal: '/v', instrumental: '/i' }, missing: [] };

function server(answers) {
  const posts = [];
  let saved = bare;
  global.fetch = async (url, init) => {
    if (!init.method) return { json: async () => saved };
    const body = JSON.parse(init.body);
    posts.push(body);
    await sleep(5);
    if (body.action === 'stem_result') saved = full;
    return { json: async () => answers(body) };
  };
  return posts;
}
const click = (text, trusted = true) => {
  const button = { textContent: text };
  return { type: 'click', isTrusted: trusted, target: { closest: () => button } };
};
const refused = p => p.then(() => false, e => /Nothing was ordered/.test(e.message));
const stemsServer = body => (body.action === 'stem_separate'
  ? { action: 'generating', task_id: 't1' } : { action: 'complete', stems: full.stems });

async function ordering() {
  SongKit.options.pollMs = 5;
  let posts = server(stemsServer);
  let kit = await SongKit.load('a.mp3');
  check('missing parts are null', kit.ok && kit.cue === null && kit.lyrics === null && kit.stems === null && kit.midi === null, kit);
  check('price comes from the missing note', kit.price('stems').label === '10 credits' && kit.price('stems_all').credits === 50, kit.price('stems'));
  check('loading orders nothing', posts.length === 0, posts);
  check('no click: refused', await refused(kit.buy('stems')), posts);
  check('a script-made click: refused', await refused(kit.buy('stems', click('10 credits', false))), posts);
  check('a key event: refused', await refused(kit.buy('stems', { ...click('10 credits'), type: 'keydown' })), posts);
  check('price not on the button: refused', await refused(kit.buy('stems', click('Karaoke'))), posts);
  check('a bigger price that ends the same: refused', await refused(kit.buy('stems', click('Karaoke 110 credits'))), posts);
  check('refusals sent nothing', posts.length === 0, posts);

  const one = click('Karaoke 10 credits');
  const [a, b] = [kit.buy('stems', one), kit.buy('stems', click('Karaoke 10 credits'))];
  check('the same click twice: refused', await refused(kit.buy('stems', one)), posts);
  const got = await a; await b;
  check('two clicks while it runs: one order', posts.filter(p => p.action === 'stem_separate').length === 1, posts);
  check('it polls until the stems are there', posts.some(p => p.action === 'stem_result' && p.task_id === 't1') && got.has('stems'), posts);
  const before = posts.length;
  await got.buy('stems', click('free'));
  check('a saved part is free: no order', posts.length === before && got.price('stems').free, posts.slice(before));

  posts = server(() => ({ action: 'error', response: 'no ids', code: 'stem_ids_missing' }));
  kit = await SongKit.load('b.mp3');
  const why = await kit.buy('stems', click('10 credits')).catch(e => e.code);
  check('a refusal of the server reaches the page', why === 'stem_ids_missing' && !kit.buying('stems'), why);
}

// slowed: where a lap or a seek starts
function joins() {
  const sr = 48000, rate = 0.8, A = 2.013, B = 4.5, a = Math.round(A * sr);
  class Gain { constructor() { this.gain = { value: 1 }; } connect() {} disconnect() {} }
  class Buf { constructor(c, n) { this.numberOfChannels = c; this.length = n; this.duration = n / sr; this.d = Array.from({ length: c }, () => new Float32Array(n)); } getChannelData(c) { return this.d[c]; } }
  const context = { sampleRate: sr, currentTime: 0, destination: new Gain(), createGain: () => new Gain(), createBuffer: (c, n) => new Buf(c, n) };
  const play = (song, pos, loop, pieces) => {
    const p = new SongKit.Player({ context }), b = new Buf(1, 6 * sr), out = [];
    b.d[0].set(Float32Array.from({ length: b.length }, (_, i) => song(i)));
    Object.assign(p, { _tracks: [{ name: 'x', buffer: b, gain: new Gain() }], duration: 6, _pos: pos, _rate: rate, _keep: true, _loop: loop, _made: 0, _last: null });
    for (const s of pieces) { const c = p._render(s); for (const v of c.buffers[0].d[0]) out.push(v); p._made = c.m + c.n; }
    return out;
  };
  const loop = { a: A, b: B };
  const lap = k => Math.round((B - 1) / rate * sr + k * (B - A) / rate * sr);
  const peak = (x, from, n) => x.slice(from, from + n).reduce((m, v) => Math.max(m, Math.abs(v)), 0);
  const step = (x, from, to) => { let m = 0; for (let i = from + 1; i < to; i++) m = Math.max(m, Math.abs(x[i] - x[i - 1])); return m; };
  const whole = [16], cut = [1.2, 0.2, 2, (lap(1) + 10 - lap(0)) / sr, 0.001, 2, 2, 2];

  const before = i => (i < a ? (i * 7919 % 1000) / 1000 - 0.5 : 0);        // noise up to the point, silence from it
  let out = play(before, 1, loop, cut);
  check('slowed: no lap starts with sound from before the loop', [0, 1, 2].every(k => peak(out, lap(k), 4096) === 0), [0, 1, 2].map(k => peak(out, lap(k), 4096)));
  check('slowed: nor does a seek', peak(play(before, A, null, [1.2]), 0, 4096) === 0);

  const hit = i => (i >= a && i < a + 480 ? 0.8 * Math.sin(2 * Math.PI * 1000 * (i - a) / sr) : 0);
  const worst = (x, from) => { let w = 0; for (let i = 48; i < 480; i++) w = Math.max(w, Math.abs(x[from + i] - hit(a + i))); return w; };
  out = play(hit, 1, loop, cut);
  check('slowed: a hit on the loop point comes whole and on time', [0, 1, 2].every(k => worst(out, lap(k)) < 1e-4), [0, 1, 2].map(k => worst(out, lap(k))));
  check('slowed: and after a seek', worst(play(hit, A, null, [1.2]), 0) < 1e-4);

  const sine = i => 0.5 * Math.sin(2 * Math.PI * 440 * i / sr);
  out = play(sine, 1, loop, cut);
  const usual = step(out, 3000, lap(0) - 3000);
  check('slowed: a lap join does not click', [0, 1, 2].every(k => step(out, lap(k) - 200, lap(k) + 4096) < 1.1 * usual), [0, 1, 2].map(k => step(out, lap(k) - 200, lap(k) + 4096) / usual));
  const sought = play(sine, 1.0037, null, [1.2]);
  check('slowed: a seek does not click', Math.max(Math.abs(sought[0]), step(sought, 0, 4096)) < 1.1 * usual, sought[0]);
  const one = play(sine, 1, loop, whole);
  check('slowed: laps are the same however the pieces are cut', out.every((v, i) => v === one[i]), out.findIndex((v, i) => v !== one[i]));
}

// a change of speed with the same pitch, on a clock that records what each source and fader was told
async function changes() {
  const sr = 48000;
  function rig() {
    const context = { sampleRate: sr, currentTime: 10, state: 'running', outputLatency: 0 };
    const sources = [];
    const gain = () => ({ gain: { value: 1, setValueAtTime() {}, linearRampToValueAtTime() {} }, connect() {}, disconnect() {} });
    Object.assign(context, {
      destination: gain(), createGain: gain,
      createBuffer: (c, n) => { const d = Array.from({ length: c }, () => new Float32Array(n)); return { numberOfChannels: c, length: n, duration: n / sr, getChannelData: i => d[i] }; },
      createBufferSource: () => {
        const s = { from: null, until: Infinity, onended: null, connect() {}, disconnect() {},
          playbackRate: { value: 1, setValueAtTime() {}, linearRampToValueAtTime() {} },
          start(at) { s.from = at; sources.push(s); },
          stop(at) { s.until = at === undefined ? context.currentTime : at; } };
        return s;
      },
    });
    const p = new SongKit.Player({ context });
    const buffer = context.createBuffer(1, 30 * sr);
    Object.assign(p, { _tracks: [{ name: 'x', buffer, gain: gain() }], duration: 30 });
    const end = s => Math.min(s.until, s.from + (s.buffer ? s.buffer.duration : 0));
    const to = t => {
      context.currentTime = t;
      for (let i = 0; i < 12 && p.playing && p._slow; i++) p._pump();          // what its timer does
      for (const s of sources) if (!s.done && end(s) <= t) { s.done = true; if (s.onended) s.onended(); }
    };
    // is some source sounding at every moment between a and b
    const holes = (a, b) => { let n = 0; for (let t = a; t < b; t += 0.0005) if (!sources.some(s => s.from <= t + 1e-6 && end(s) > t)) n++; return n * 0.5; };
    const alive = () => sources.filter(s => !s.done && end(s) > context.currentTime).length;
    const sounding = () => sources.filter(s => s.from <= context.currentTime && end(s) > context.currentTime).length;
    return { context, p, to, holes, alive, sounding, sources, end };
  }
  // the position runs on, never back and never faster than the faster of the speeds
  const runs = (p, a, b, fastest) => {
    let last = p.positionAt(a);
    for (let t = a + 0.001; t < b; t += 0.001) { const v = p.positionAt(t); if (v < last - 1e-4 || v > last + fastest * 0.001 + 1e-4) return { t, from: last, to: v }; last = v; }
    return null;
  };
  const start = async (rate, keep) => { const r = rig(); await r.p.setRate(rate, { keepPitch: keep }); r.p.play(); r.to(10.5); r.to(12); return r; };

  for (const [name, a, b] of [['slowed to slowed', [0.95, true], [0.8, true]], ['full speed to slowed', [1, false], [0.8, true]], ['slowed to full speed', [0.8, true], [1, true]],
    ['keep pitch switched off', [0.8, true], [0.8, false]], ['keep pitch switched on', [0.8, false], [0.8, true]]]) {
    const r = await start(a[0], a[1]), before = r.p.positionAt(12);
    await r.p.setRate(b[0], { keepPitch: b[1] });
    check(`${name}: no silence`, r.holes(12, 12.6) === 0, `${r.holes(12, 12.6)} ms`);
    check(`${name}: the position runs on`, runs(r.p, 12, 12.6, 1) === null && Math.abs(r.p.positionAt(12.02) - before - 0.02 * a[0]) < 1e-3, runs(r.p, 12, 12.6, 1));
    check(`${name}: the old speed holds until the new sound`, Math.abs(r.p.positionAt(12.5) - r.p.positionAt(12.4) - 0.1 * b[0]) < 1e-3);
    r.to(12.1);
    check(`${name}: the old sound is gone`, r.sources.filter(s => !s.done && s.from < 12 && r.end(s) > 12.1).length === 0);
  }

  let r = await start(0.9, true);
  let worst = null, most = 0, took = 0, t = 12;
  for (let i = 0; i < 60; i++) {                       // a finger on the tempo slider: a change every 16 ms
    const before = performance.now();
    await r.p.setRate(0.7 + (i % 30) / 100, { keepPitch: true });
    took = Math.max(took, i ? performance.now() - before : 0);
    worst = worst || runs(r.p, t, t + 0.016, 1);
    r.to(t += 0.016);
    most = Math.max(most, r.sounding());
  }
  check('a slider: no silence', r.holes(12, t) === 0, r.holes(12, t));
  check('a slider: no pile of sources', most <= 2, `${most} sounding at once`);
  check('a slider: the position runs on', worst === null, worst);
  check('a slider: the last value wins', r.p.rate === 0.99 && Math.abs(r.p.positionAt(t + 0.5) - r.p.positionAt(t + 0.4) - 0.099) < 1e-3, r.p.rate);
  console.log(`      a change of speed while a slider moves, slowest: ${took.toFixed(1)} ms`);
  r.p.pause();
  check('a slider: pause leaves nothing sounding', r.alive() === 0, r.alive());

  r = await start(0.9, true);
  global.document = { hidden: true };
  await r.p.setRate(0.8, { keepPitch: true }); r.to(12.05); await r.p.setRate(0.85, { keepPitch: true });
  delete global.document;
  check('in a hidden tab two quick changes still leave over a second made', r.holes(12.05, 13.2) === 0, `${r.holes(12.05, 13.2)} ms`);

  r = rig(); await r.p.setRate(0.9, { keepPitch: true }); r.p.play({ lead: 0.5 });
  r.to(10.2); await r.p.setRate(0.8, { keepPitch: true });
  check('during the lead: it starts at the same moment, once', r.sources.filter(s => !s.done && r.end(s) > 10.6 && s.from < 10.6).length === 1 && r.holes(10.5, 10.8) === 0 && r.p.positionAt(10.5) === 0, r.p.positionAt(10.5));

  r = await start(0.8, true); r.p.setLoop(2, 4); r.to(12.2); r.to(14);
  const was = r.p.positionAt(14);
  await r.p.setRate(0.9, { keepPitch: true });
  let inside = true;
  for (let u = 14; u < 20; u += 0.01) inside = inside && r.p.positionAt(u) >= 2 - 1e-6 && r.p.positionAt(u) <= 4;
  check('in a loop: no silence, stays inside, no jump', r.holes(14, 14.6) === 0 && inside && Math.abs(r.p.positionAt(14.02) - was - 0.016) < 1e-3);

  r = await start(0.8, true); r.p.seek(29.5); r.to(12.3);
  let ended = 0; r.p.onended = () => ended++;
  await r.p.setRate(0.9, { keepPitch: true });
  for (let u = 12.3; u < 14; u += 0.01) r.to(u);
  check('in the last second: ends once, at the end', ended === 1 && !r.p.playing && r.p.time === 30, [ended, r.p.playing, r.p.time]);

  r = await start(0.8, true); r.p.brake(1); r.to(12.3);
  await r.p.setRate(0.9, { keepPitch: true });
  check('during a brake: paused, nothing sounding', !r.p.playing && r.alive() === 0 && r.p.rate === 0.9, r.alive());
}

async function wordTiming() {
  const lines = { lines: [{ t0: 1, t1: 2 }], source: 'manual' };
  const linesOnly = { ...full, lyrics: lines, missing: [{ part: 'lyrics', action: 'timestamped_lyrics', note: 'paid once' }] };
  const timed = { ...full, lyrics: { ...lines, words: [{ word: 'a', startS: 1, endS: 2 }] } };
  let answer = linesOnly;
  const posts = [];
  global.fetch = async (url, init) => {
    if (!init.method) return { json: async () => answer };
    posts.push(JSON.parse(init.body));
    await sleep(5);
    answer = timed;
    return { json: async () => ({ action: 'timestamped_lyrics' }) };
  };
  const kit = await SongKit.load('c.mp3');
  check('lines are lyrics, not words', kit.has('lyrics') && !kit.has('words') && kit.price('lyrics').free, kit.price('lyrics'));
  check('words have a price', kit.price('words') && kit.price('words').label === '0.5 credits', kit.price('words'));
  await kit.buy('lyrics', click('free'));
  check('lines already there: nothing ordered for them', posts.length === 0, posts);
  check('words are not ordered as free', await refused(kit.buy('words', click('free'))), posts);
  const order = kit.buy('words', click('Word timing: 0.5 credits'));
  check('the order shows as running under both names', kit.buying('words') && kit.buying('lyrics'));
  const got = await order;
  check('words are really ordered, once', posts.length === 1 && posts[0].action === 'timestamped_lyrics' && got.has('words'), posts);
  answer = { ...full, lyrics: { ...lines, source: 'suno' } };
  const nothingMore = await SongKit.load('d.mp3');
  check('nothing to add to these lines: no price', nothingMore.price('words') === null, nothingMore.price('words'));
}

async function nothingThere() {
  for (const [name, fetch] of [
    ['the network is down', async () => { throw new Error('offline'); }],
    ['no such song', async () => ({ json: async () => ({ action: 'error', response: 'No song named x' }) })],
    ['not JSON', async () => ({ json: async () => { throw new Error('bad'); } })],
    ['an empty answer', async () => ({ json: async () => ({ action: 'song_kit' }) })],
  ]) {
    global.fetch = fetch;
    let kit = null;
    try { kit = await SongKit.load('x.mp3'); } catch (e) { /* must not happen */ }
    check(`load does not throw when ${name}`, !!kit && kit.cue === null && kit.stems === null && kit.lyrics === null && !kit.has('stems'), kit);
  }
}

const SHEET = { downbeat: 1, beats: Array.from({ length: 40 }, (_, i) => 0.5 + i * 0.25), sections: [{ t0: 0, t1: 4, kind: 'verse' }, { t0: 4, t1: 9, kind: 'hook' }] };
async function time() {
  check('beat number', SongKit.beatAt(SHEET, 0.49) === -1 && SongKit.beatAt(SHEET, 0.5) === 0 && SongKit.beatAt(SHEET, 1.01) === 2, [SongKit.beatAt(SHEET, 1.01)]);
  const n = SongKit.nextBeat(SHEET, 0.5);
  check('next beat and place in the bar', n.index === 1 && n.time === 0.75 && n.inBar === 0, n);
  check('after the last beat', SongKit.nextBeat(SHEET, 99) === null && SongKit.nextBeat(null, 0) === null, 0);
  check('section at a time', SongKit.sectionAt(SHEET, 4).kind === 'hook' && SongKit.sectionAt(SHEET, 9.5) === null, 0);

  // a clock that runs at 1.5x, then jumps back, then loops
  let start = performance.now(), from = 0;
  const clock = {
    playing: true, rate: 1.5, loop: null,
    get time() {
      let t = from + (performance.now() - start) / 1000 * this.rate;
      const l = this.loop;
      if (l && t >= l.b) t = l.a + (t - l.a) % (l.b - l.a);
      return t;
    },
  };
  const seen = [];
  const stop = SongKit.onBeat(clock, SHEET, b => seen.push({ i: b.index, err: (clock.time - b.time) * 1000, in: b.in }));
  await sleep(1600);                                   // song time 0 .. 2.4: beats 0 .. 7
  const worst = Math.max(...seen.map(s => Math.abs(s.err)));
  console.log(`      beat callback error, worst of ${seen.length}: ${worst.toFixed(1)} ms of song time`);
  check('every beat once, in order', seen.map(s => s.i).join() === [0, 1, 2, 3, 4, 5, 6, 7].join(), seen.map(s => s.i));
  check('a beat is called within 20 ms', worst < 20, worst);
  seen.length = 0; from = 0.45; start = performance.now();
  await sleep(250);
  check('a jump back calls the beats again, nothing is burst', seen.map(s => s.i).join() === '0,1', seen.map(s => s.i));
  seen.length = 0; from = 1.0; start = performance.now(); clock.loop = { a: 1.0, b: 1.5 };
  await sleep(1000);                                   // 1.5 s of song time in a loop of two beats
  const order = seen.map(s => s.i).join();
  check('in a loop the beats go round', /^2,3,2,3,2,3(,2)?$/.test(order), order);
  seen.length = 0; clock.playing = false;
  await sleep(200);
  check('paused: silent', seen.length === 0, seen);
  stop();
}

async function speed() {
  const sr = 24000, n = sr * 6;
  const tone = Float32Array.from({ length: n }, (_, i) => 0.4 * Math.sin(2 * Math.PI * 220 * i / sr));
  const ticks = new Float32Array(n);
  for (let t = sr / 2; t < n - sr / 2; t += sr / 2) for (let i = 0; i < 120; i++) ticks[t + i] = Math.sin(2 * Math.PI * 2000 * i / sr);
  const [out, a, b] = await SongKit.stretch([tone, ticks, ticks.slice()], 0.7);
  check('a 70 % speed is 1/0.7 as long', Math.abs(out.length - n / 0.7) <= 1, out.length);
  let crossings = 0;
  for (let i = sr; i < sr * 5; i++) if (out[i - 1] < 0 && out[i] >= 0) crossings++;
  check('the pitch stays (220 Hz)', Math.abs(crossings / 4 - 220) < 3, crossings / 4);
  check('two stems are cut alike', a.every((x, i) => x === b[i]), 0);
  let worst = 0, found = 0;
  for (let k = 1; k <= 10; k++) {
    const at = k * 0.5 / 0.7 * sr;
    let i = Math.round(at - sr * 0.1);
    while (i < at + sr * 0.1 && Math.abs(a[i]) < 0.25) i++;
    if (i < at + sr * 0.1) { found++; worst = Math.max(worst, Math.abs(i - at) / sr * 1000 * 0.7); }
  }
  console.log(`      slowed click against song time, worst: ${worst.toFixed(1)} ms`);
  check('every click is still where the song clock says (25 ms)', found === 10 && worst < 25, [found, worst]);
}

(async () => {
  await ordering(); await wordTiming(); await nothingThere(); joins(); await changes(); await time(); await speed();
  console.log(failed ? `${failed} FAILED` : 'all passed');
  process.exit(failed ? 1 : 0);
})();

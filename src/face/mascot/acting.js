/**
 * Acting: what JamBot does with his body when there is no music: standing, listening, thinking, talking.
 *
 * Talking follows the VOICE (hands move on the stressed syllables and rest in the pauses) and the WORDS (a question opens the
 * hands, "you" goes to you, a no shakes the head, a number is counted). The big recorded gestures (laugh, proud, finger guns ...)
 * only come when the words call for them: he laughs at something funny and at nothing else.
 */
import { makePose, zero, layer, mix, PoseSpring } from './pose.js?v=3';

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const sm = (u) => { u = clamp(u, 0, 1); return u * u * (3 - 2 * u); };
const R = (a, b) => a + Math.random() * (b - a);
const pickOf = (a, not) => { const l = a.length > 1 ? a.filter((x) => x !== not) : a; return l[Math.floor(Math.random() * l.length)]; };
const wander = (t, s) => Math.sin(t * 0.9 + s) * 0.5 + Math.sin(t * 0.53 + s * 2.3) * 0.32 + Math.sin(t * 1.37 + s * 4.1) * 0.18;

function hand(o, k, w, x, y, z, el, nx, ny, nz, dx, dy, dz, cu, pt) {
  o[k + 'w'] = w; o[k + 'x'] = x; o[k + 'y'] = y; o[k + 'z'] = z; o[k + 'el'] = el; o[k + 'nx'] = nx; o[k + 'ny'] = ny; o[k + 'nz'] = nz;
  o[k + 'dx'] = dx; o[k + 'dy'] = dy; o[k + 'dz'] = dz; o[k + 'cu'] = cu; o[k + 'pt'] = pt || 0;
}

/** Where hands rest. m = the standing leg (+1 left). */
export const RESTS = {
  sides() {},
  hip(o, m) { hand(o, m > 0 ? 'L_' : 'R_', 1, 0.105, -0.375, 0.05, 0.75, -1, 0.1, -0.2, -0.75, -0.35, 0.55, 0.35); },
  front(o) { hand(o, 'L_', 1, -0.185, -0.42, 0.205, 0.3, 0, 0.1, -1, -0.8, -0.5, 0.05, 0.25); hand(o, 'R_', 1, -0.175, -0.4, 0.245, 0.3, 0, 0.1, -1, -0.8, -0.5, 0.05, 0.3); },
  low(o, m) { hand(o, m > 0 ? 'R_' : 'L_', 1, 0.03, -0.37, 0.215, 0.2, -0.85, 0.3, -0.2, -0.25, 0.05, 1, 0.35); },
  ready(o) { hand(o, 'L_', 1, -0.05, -0.345, 0.27, 0.28, -0.75, 0.45, -0.3, -0.35, 0.15, 1, 0.25); hand(o, 'R_', 1, -0.05, -0.355, 0.26, 0.28, -0.75, 0.45, -0.3, -0.35, 0.15, 1, 0.25); },
};

/** Talking gestures: (o, m, k) writes the held shape at size k; `beat` = how far the hand drops on a stressed syllable. */
export const GESTURES = {
  open: { beat: 0.035, f(o, m, k) { hand(o, m > 0 ? 'L_' : 'R_', 1, 0.1 + 0.07 * k, -0.25 + 0.05 * k, 0.33, 0.3, 0.1, 0.85, 0.3, 0.35, 0.15, 0.9, 0); o.s2y -= 3 * m; o.hz += 2 * m; } },
  both: { beat: 0.035, f(o, m, k) { hand(o, 'L_', 1, 0.1 + 0.06 * k, -0.25 + 0.04 * k, 0.32, 0.3, 0, 0.8, 0.35, 0.3, 0.15, 0.9, 0); hand(o, 'R_', 1, 0.09 + 0.06 * k, -0.265 + 0.04 * k, 0.32, 0.3, 0, 0.8, 0.35, 0.3, 0.15, 0.9, 0); o.s2x -= 1.5; void m; } },
  chop: { beat: 0.06, f(o, m, k) { hand(o, m > 0 ? 'L_' : 'R_', 1, 0.0, -0.2 + 0.04 * k, 0.36, 0.32, -1, 0.05, 0, -0.1, 0.35, 1, 0.05); o.hx += 2; } },
  frame: { beat: 0.045, f(o, m, k) { hand(o, 'L_', 1, 0.0 + 0.04 * k, -0.22, 0.36, 0.3, -1, 0, 0, 0, 0.25, 1, 0.05); hand(o, 'R_', 1, 0.0 + 0.04 * k, -0.22, 0.36, 0.3, -1, 0, 0, 0, 0.25, 1, 0.05); void m; } },
  pinch: { beat: 0.04, f(o, m, k) { hand(o, m > 0 ? 'L_' : 'R_', 1, 0.03, -0.15 + 0.03 * k, 0.35, 0.35, -0.4, -0.3, 0.8, -0.05, 0.85, 0.5, 0.5); o.hx += 2; } },
  aside: { beat: 0.03, f(o, m, k) { hand(o, m > 0 ? 'L_' : 'R_', 1, 0.2 + 0.05 * k, -0.22, 0.25, 0.35, 0.1, 0.7, 0.5, 0.8, 0.1, 0.4, -0.05); o.s2y += 5 * m; o.hy += 7 * m; o.hz -= 2 * m; } },
  shrug: { beat: 0.01, f(o, m, k) { hand(o, 'L_', 1, 0.17, -0.25, 0.25, 0.15, 0, 1, 0.15, 0.75, 0.05, 0.55, -0.1); hand(o, 'R_', 1, 0.17, -0.25, 0.25, 0.15, 0, 1, 0.15, 0.75, 0.05, 0.55, -0.1); o.shl += 9 * k; o.shr += 9 * k; o.hz += 6 * m; } },
  question: { beat: 0.02, f(o, m, k) { hand(o, m > 0 ? 'L_' : 'R_', 1, 0.13, -0.24, 0.32, 0.25, 0, 0.95, 0.2, 0.45, 0.1, 0.8, -0.05); o.hz += 6.5 * m; o.pz += 0.01; o.s2x += 2; o.nx -= 2 * k; } },
  you: { beat: 0.03, f(o, m, k) { hand(o, m > 0 ? 'L_' : 'R_', 1, 0.05, -0.17, 0.4 + 0.03 * k, 0.25, 0, 0.9, 0, 0, 0.12, 1, 0.05); o.s2y -= 5 * m; o.pz += 0.008; } },
  me: { beat: 0.012, f(o, m) { hand(o, m > 0 ? 'L_' : 'R_', 1, -0.15, -0.165, 0.215, 0.32, 0, 0, -1, -0.95, 0.3, 0, 0.05); o.hx += 2; } },
  no: { beat: 0.02, shake: 1, f(o, m, k) { hand(o, m > 0 ? 'L_' : 'R_', 1, 0.02, -0.16, 0.36, 0.35, -0.2, -0.3, 0.9, -0.1, 0.9, 0.3, -0.05); o.s2x -= 2 * k; } },
  yes: { beat: 0.03, nod: 1, f(o, m, k) { hand(o, m > 0 ? 'L_' : 'R_', 0.9, 0.04, -0.28 + 0.03 * k, 0.32, 0.25, -0.6, 0.7, 0, -0.1, 0.15, 1, 0.1); } },
  count: { beat: 0.045, f(o, m) { hand(o, m > 0 ? 'L_' : 'R_', 1, 0.02, -0.12, 0.33, 0.35, 0, 0, 1, 0.05, 1, 0.15, 0.95, 1); } },
  chin: { beat: 0, f(o, m) { const a = m > 0 ? 'L_' : 'R_', b = m > 0 ? 'R_' : 'L_'; hand(o, a, 1, -0.115, -0.025, 0.3, 0.12, 0.1, 0.1, -1, -0.35, 0.9, 0, 0.7, 0.5); hand(o, b, 1, -0.13, -0.27, 0.235, 0.2, 0, 0.2, -1, -1, 0.05, 0.1, 0.35); o.hz += 4 * m; o.hy += 5 * m; } },
};
const NEUTRAL = ['open', 'both', 'chop', 'frame', 'pinch', 'aside', 'open'];

/** words -> gesture and / or a recorded clip. First match wins; a sentence that matches nothing gets ordinary hand movement. */
const CUES = [
  [/\b(ha(ha)+|lol|lmao|rofl|hilarious|cracks? me up|that'?s funny|too funny|just kidding|good one)\b|😂|🤣|😆/i, { clip: 'laugh' }],
  [/^(hey|hi|hello|yo|what'?s up|good (morning|afternoon|evening)|welcome)\b/i, { clip: 'greet' }],
  [/\b(good ?bye|bye|see (you|ya)|talk (to you )?(soon|later)|take care|catch you later)\b/i, { clip: 'wave_bye' }],
  [/\b(nailed it|crushed it|all done|it'?s live|we did it|mission accomplished|boom)\b|🎉|💪/i, { clip: 'proud', g: 'both' }],
  [/\b(you got it|let'?s (do it|go|roll)|no problem|sure thing|on it|my man)\b/i, { clip: 'finger_guns', g: 'you' }],
  [/\b(yes sir|aye|roger|at your service)\b/i, { clip: 'salute', g: 'yes' }],
  [/\b(i('m| am) not sure|i don'?t know|no idea|hard to say|who knows|maybe|not certain|could be either)\b/i, { g: 'shrug' }],
  [/\b(no|nope|not|don'?t|can'?t|won'?t|never|unfortunately|sorry)\b/i, { g: 'no', soft: 0.6 }],
  [/^(yes|yeah|yep|absolutely|exactly|right|correct|definitely|of course|sure|perfect|great)\b/i, { g: 'yes' }],
  [/^(one|two|three|first|second|third|step \w+|number \w+|\d+[.)])\b/i, { g: 'count' }],
  [/\b(important|remember|the key|one thing|heads up|careful|note that|idea)\b/i, { g: 'count', clip: 'point_up', rare: 1 }],
  [/\?\s*$/, { g: 'question' }],
  [/\b(i|me|my|i'll|i've|i'm)\b/i, { g: 'me', soft: 0.35 }],
  [/\b(you|your|you're|you'll)\b/i, { g: 'you', soft: 0.45 }],
  [/\b(all|every|whole|everything|both|between|bigger|huge|entire)\b/i, { g: 'both', soft: 0.7 }],
];
/** The cue of one sentence (pure; `r` = a number 0..1 that decides the soft ones). null = ordinary talking. */
export function cueFor(sentence, r) {
  const t = String(sentence || '').trim(); if (!t) return null;
  for (const [re, c] of CUES) if (re.test(t) && (!c.soft || r < c.soft)) return c;
  return null;
}
export function splitSentences(text) {
  const out = []; let at = 0;
  for (const m of String(text || '').matchAll(/[^.!?\n]+[.!?]*\s*|\n+/g)) { const s = m[0]; if (s.trim().length > 1) out.push({ at, text: s.trim() }); at += s.length; }
  return out;
}

export class Acting {
  constructor() {
    this.o = makePose(); this.g = makePose(); this.t1 = makePose(); this.t2 = makePose(); this.out = new PoseSpring(); this.out2 = null;
    this.time = 0; this.leg = Math.random() < 0.5 ? 1 : -1; this.legX = this.leg; this.legFrom = this.leg; this.legT = 1; this.nextLeg = R(4, 8);
    this.rest = 'sides'; this.restPrev = 'sides'; this.restK = 1; this.nextRest = R(6, 14); this.restM = 1; this.restPM = 1;
    this.ges = null; this.lastG = ''; this.nextG = 0; this.side = 1; this.env = 0; this.slow = 0; this.accent = 0; this.quiet = 0; this.was = '';
    this.nodT = 9; this.nextNod = 3; this.words = { key: '', list: [], i: 0, t: 0, n: 0 }; this.clipAt = {}; this.lastClip = -99; this.wantClip = ''; this.seed = Math.random() * 10; this.stateT = 0;
  }

  /** the voice, 0..1; `text` = what he is saying */
  _speech(dt, amp, text) {
    this.env += (amp - this.env) * Math.min(1, dt * (amp > this.env ? 22 : 9)); this.slow += (this.env - this.slow) * Math.min(1, dt * 1.6);
    const up = this.env > this.slow * 1.3 + 0.05; if (up && this.accent < 0.25) this.accent = 1; else this.accent *= Math.exp(-dt * 6.5);
    this.quiet = this.env < 0.05 ? this.quiet + dt : 0;
    const W = this.words, key = String(text || '').slice(0, 24);
    if (key !== W.key) { W.key = key; W.i = 0; W.t = 0; W.n = 0; W.list = []; }
    if (text && text.length !== W.n) { W.n = text.length; W.list = splitSentences(text); }
    if (this.quiet < 0.3) W.t += dt;
    // about 15 characters a second: which sentence are we in
    const pos = W.t * 15, nx = W.list[W.i]; if (nx && pos >= nx.at) { W.i++; return nx.text; }
    return '';
  }

  _start(name, dur) { if (!GESTURES[name]) return; if (Math.random() < 0.55) this.side = -this.side; this.ges = { name, m: this.side, t: 0, dur: dur || R(0.9, 1.9), k: R(0.5, 1.15) }; this.lastG = name; }

  /** may this recorded clip play now? big gestures stay rare */
  _clip(name) {
    if (!name || this.time - this.lastClip < 9 || this.time - (this.clipAt[name] === undefined ? -99 : this.clipAt[name]) < (name === 'laugh' ? 20 : 40)) return false;
    this.clipAt[name] = this.time; this.lastClip = this.time; this.wantClip = name; return true;
  }

  /** s: { state: idle|listening|thinking|speaking, amp, text, busy (a clip owns the body) }.  Returns the eased Pose. */
  step(dt, s) {
    this.time += dt; const t = this.time, o = zero(this.o); this.wantClip = '';
    if (s.state !== this.was) { this.was = s.state; this.stateT = 0; this.ges = null; this.nextG = s.state === 'speaking' ? 0.15 : 0.4; this.nextNod = R(1.5, 3); if (s.state === 'speaking') { this.words.t = 0; this.words.i = 0; } this.nextRest = Math.min(this.nextRest, R(0.3, 1.2)); }
    this.stateT += dt; const talk = s.state === 'speaking', think = s.state === 'thinking', listen = s.state === 'listening';

    // ── standing: the weight is on one leg, and changes now and then ──
    this.nextLeg -= dt; if (this.nextLeg <= 0) { this.legFrom = this.legX; this.leg = -this.leg; this.legT = 0; this.nextLeg = talk ? R(3.5, 8) : R(6, 15); }
    if (this.legT < 1) this.legT = Math.min(1, this.legT + dt / 1.15); this.legX = this.legFrom + (this.leg - this.legFrom) * sm(this.legT);
    const L = this.legX, w1 = wander(t * 0.7, this.seed), w2 = wander(t * 0.6, this.seed + 4), fr = this.leg > 0 ? 'R_' : 'L_', fs = fr === 'L_' ? 1 : -1;
    o.px += 0.034 * L + 0.006 * w1; o.pz += 0.005 * w2; o.prz += 2.6 * L + 0.4 * w1; o.s1z -= 2 * L; o.s2z -= 1.3 * L; o.hz += 0.8 * L; o.pry += 2.2 * L; o.s2y -= 1.6 * L; o.py -= 0.005;
    o[fr + 'sx'] += 0.022 * fs; o[fr + 'sz'] += 0.045; o[fr + 'fy'] += 9; o.shl += 0.8 * w2; o.shr -= 0.8 * w2;

    // ── where the hands rest ──
    this.nextRest -= dt; if (this.nextRest <= 0) {
      const list = talk ? ['ready', 'ready', 'low', 'sides'] : listen ? ['front', 'low', 'sides', 'front', 'hip'] : think ? ['sides', 'low'] : ['sides', 'sides', 'front', 'hip', 'low'];
      this.restPrev = this.rest; this.restPM = this.restM; this.rest = pickOf(list, this.rest); this.restM = this.leg; this.restK = 0; this.nextRest = talk ? R(4, 9) : R(9, 24);
    }
    this.restK = Math.min(1, this.restK + dt / 0.7);
    zero(this.t1); zero(this.t2); RESTS[this.restPrev](this.t1, this.restPM); RESTS[this.rest](this.t2, this.restM);
    layer(o, mix(this.g, this.t1, this.t2, sm(this.restK)), 1);

    // ── nods ──
    this.nodT += dt; const nod = (dur, deg, n) => (this.nodT < dur ? deg * Math.sin(Math.PI * this.nodT / dur) * Math.max(0, Math.sin(Math.PI * 2 * n * this.nodT / dur - 0.5) + 0.4) : 0);

    if (talk) {
      const line = this._speech(dt, s.amp || 0, s.text), A = this.accent, E = this.env;
      let cue = null;
      if (line) { cue = cueFor(line, Math.random()); if (cue && cue.clip && !(cue.rare && Math.random() < 0.6) && !s.busy && this._clip(cue.clip)) this.ges = null; else if (cue && cue.g) this._start(cue.g, R(1.1, 2)); }
      this.nextG -= dt;
      // an ordinary gesture starts on a stressed syllable, and not every one
      if (!this.ges && this.nextG <= 0 && A > 0.9) { if (Math.random() < 0.7) this._start(pickOf(NEUTRAL, this.lastG)); this.nextG = R(0.4, 1.5); }
      o.hx += 2.6 * A * E * 1.6; o.nx += 1.5 * A * E; o.s2x += 1.2 * A * E; o.hy += 5 * w1; o.hz += 3.2 * w2; o.pz += 0.006; o.s1x += 1.2;
    } else if (listen) {
      this.nextNod -= dt; if (this.nextNod <= 0) { this.nodT = 0; this.nextNod = R(3.5, 8); }
      o.hz += 4.5 * wander(t * 0.25, this.seed + 1); o.s1x += 2.5; o.nx += 1.5 + nod(1.1, 5, 2); o.hx += nod(1.1, 4, 2); o.hy += 3 * w1;
    } else if (think) {
      if (!this.ges && this.stateT > 0.35 && !s.busy) this._start('chin', 60);
      o.hy += 7 * wander(t * 0.4, this.seed); o.hz += 2.5 * w2;
    } else { o.hy += 2.5 * w1; o.hz += 2 * w2; }

    if (this.ges) {
      const G = this.ges, D = GESTURES[G.name]; G.t += dt;
      const hold = talk ? G.dur : 1e9, e = sm(G.t / 0.22) * (1 - sm((G.t - hold) / 0.45));
      if ((talk || think) && !(think && s.busy) && !(G.t > hold + 0.45)) {
        const g = zero(this.g); D.f(g, G.m, G.k); const drop = D.beat * (this.accent - 0.35) * (talk ? 1 : 0);
        for (const k of ['L_', 'R_']) if (g[k + 'w'] > 0) { g[k + 'y'] -= drop; g[k + 'z'] += drop * 0.35; g[k + 'x'] += 0.008 * wander(t * 2.2, k === 'L_' ? 1 : 6); g[k + 'y'] += 0.008 * wander(t * 1.8, k === 'L_' ? 3 : 8); }
        if (D.shake) g.hy += 9 * Math.sin(G.t * 9.5) * Math.max(0, 1 - G.t / 1.1); if (D.nod) g.hx += 6 * Math.max(0, Math.sin(G.t * 9)) * Math.max(0, 1 - G.t / 1);
        layer(o, g, e);
      } else this.ges = null;
    }
    return this.out.step(o, dt, 0.62);
  }
}

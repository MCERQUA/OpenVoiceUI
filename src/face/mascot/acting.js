/**
 * Acting: what JamBot does with his body when there is no music: standing, listening, thinking, talking.
 *
 * Talking follows the VOICE (hands move on the stressed syllables and rest in the pauses; how loud and how long a sentence is decides which
 * gesture and how big) and the WORDS (a question opens the
 * hands, "you" goes to you, a no shakes the head, a number is counted). The big recorded gestures (laugh, proud, finger guns ...)
 * only come when the words call for them: he laughs at something funny and at nothing else.
 */
import { makePose, zero, layer, mix, PoseSpring } from './pose.js?v=6';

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

/** Talking hands: fingers relaxed and still (one curl for all of them; opening and closing them with every gesture read as squeezing). What
 *  moves is the arm, from shoulder and elbow, and the palm, which the forearm turns. */
const LOOSE = 0.05;
/** one hand of a talking gesture; p = how far the palm is turned up: 0 it looks at the other hand, 1 up */
function free(o, k, x, y, z, el, p, dx, dy, dz) { hand(o, k, 1, x, y, z, el, -0.95 * (1 - p) + 0.05 * p, 0.12 + 0.83 * p, 0.05 + 0.25 * p, dx, dy, dz, LOOSE); o[k + 'lo'] = 1; }
const lead = (m) => (m > 0 ? 'L_' : 'R_'), other = (m) => (m > 0 ? 'R_' : 'L_');
/** Talking gestures: (o, m, k, u, v) writes the shape at size k, u seconds after it began, v = 0..1 another number each time; it goes on moving while
 *  it is held. `beat` = how far the hand drops on a stressed syllable (m). `m` = the hand that leads; the other one rests where it is. */
export const GESTURES = {
  // offering: comes up edge first, and the palm turns up on the way out
  open: { beat: 0.05, f(o, m, k, u, v) { const p = sm((u - 0.12) / 0.45); free(o, lead(m), 0.04 + (0.1 + 0.05 * v) * p * k, -0.27 + 0.06 * k * p, 0.29 + 0.05 * p, 0.28, p, 0.1 + 0.3 * p, 0.12, 0.95); o.s2y -= 3 * m * p; o.hz += 2 * m * p; } },
  both: { beat: 0.045, f(o, m, k, u, v) { const p = sm((u - 0.08) / 0.5), q = sm((u - 0.2) / 0.5); free(o, lead(m), 0.03 + 0.15 * p * k, -0.27 + 0.07 * p * k, 0.29 + 0.04 * p, 0.3, p, 0.1 + 0.35 * p, 0.14, 0.9); free(o, other(m), 0.03 + 0.12 * q * k, -0.29 + 0.06 * q * k, 0.29 + 0.03 * q, 0.28, q, 0.1 + 0.35 * q, 0.12, 0.9); o.s2x -= 1.5 * p; void v; } },
  // explaining: the hand goes round in front of him, out and over, once in a good second
  roll: { beat: 0.025, f(o, m, k, u, v) { const a = u * (5 + v) - 1.2, e = sm(u / 0.4), c = Math.cos(a), n = Math.sin(a); free(o, lead(m), 0.05 + 0.05 * c * k * e, -0.22 + 0.04 * n * k * e, 0.32 + 0.045 * c * k * e, 0.36, 0.45 + 0.35 * c * e, 0.05 + 0.15 * c, 0.15 + 0.15 * n, 0.95); o.hz += 1.5 * m; } },
  chop: { beat: 0.075, f(o, m, k) { free(o, lead(m), 0.01, -0.2 + 0.04 * k, 0.33, 0.32, 0.08, -0.05, 0.3, 1); o.hx += 2; } },
  // a thing held between both hands, and moved over a little
  frame: { beat: 0.045, f(o, m, k, u, v) { const d = 0.045 * m * (v > 0.5 ? 1 : -1) * sm((u - 0.7) / 0.5); hand(o, 'L_', 1, -0.01 + 0.03 * k + d, -0.24 + 0.02 * k, 0.32, 0.3, -0.95, 0.25, 0, 0.05, 0.2, 1, LOOSE); hand(o, 'R_', 1, -0.01 + 0.03 * k - d, -0.24 + 0.02 * k, 0.32, 0.3, -0.95, 0.25, 0, 0.05, 0.2, 1, LOOSE); o.s2y += 60 * d; } },
  // the one and the other: both palms up, one hand goes up while the other one sinks
  weigh: { beat: 0.02, f(o, m, k, u) { const e = sm(u / 0.4), a = Math.sin(Math.max(0, u - 0.25) * 4.4) * e * m, y = 0.05 * k * a; free(o, 'L_', 0.08, -0.24 + y, 0.31, 0.26, 0.85, 0.25, 0.12, 0.9); free(o, 'R_', 0.08, -0.24 - y, 0.31, 0.26, 0.85, 0.25, 0.12, 0.9); o.hz -= 3.5 * a; o.s2z -= 1.5 * a; } },
  // from him to you
  toward: { beat: 0.035, f(o, m, k, u) { const p = sm((u - 0.18) / 0.5); free(o, lead(m), -0.07 + 0.13 * p, -0.2 - 0.02 * p, 0.25 + (0.1 + 0.03 * k) * p, 0.36, 0.1 + 0.75 * p, -0.45 + 0.5 * p, 0.2 - 0.05 * p, 0.8 + 0.2 * p); o.pz += 0.008 * p; o.s2y -= 4 * m * p; } },
  aside: { beat: 0.03, f(o, m, k, u, v) { const p = sm((u - 0.1) / 0.5); free(o, lead(m), 0.07 + (0.11 + 0.05 * v) * p, -0.26 + 0.03 * k * p, 0.29 - 0.03 * p, 0.32, 0.2 + 0.6 * p, 0.2 + 0.5 * p, 0.1, 0.75); o.s2y += 5 * m * p; o.hy += 6 * m * p; o.hz -= 2 * m * p; } },
  // a quiet word: the hand hardly leaves its place
  small: { beat: 0.03, f(o, m, k, u, v) { free(o, lead(m), 0.03 + 0.03 * v, -0.31 + 0.03 * k, 0.27, 0.24, 0.35 + 0.3 * sm((u - 0.2) / 0.6), 0.05, 0.08, 1); } },
  shrug: { beat: 0.01, f(o, m, k) { free(o, 'L_', 0.17, -0.25, 0.25, 0.15, 1, 0.75, 0.05, 0.55); free(o, 'R_', 0.17, -0.25, 0.25, 0.15, 1, 0.75, 0.05, 0.55); o.shl += 9 * k; o.shr += 9 * k; o.hz += 6 * m; } },
  question: { beat: 0.03, f(o, m, k, u) { const p = sm((u - 0.05) / 0.45); free(o, lead(m), 0.05 + 0.08 * p, -0.27 + 0.03 * p, 0.3 + 0.02 * p, 0.25, 0.2 + 0.8 * p, 0.45 * p, 0.1, 0.85); o.hz += 6.5 * m; o.pz += 0.01; o.s2x += 2; o.nx -= 2 * k; } },
  you: { beat: 0.03, f(o, m, k) { free(o, lead(m), 0.05, -0.17, 0.38 + 0.03 * k, 0.25, 0.9, 0, 0.12, 1); o.s2y -= 5 * m; o.pz += 0.008; } },
  me: { beat: 0.012, f(o, m) { hand(o, lead(m), 1, -0.15, -0.165, 0.215, 0.32, 0, 0, -1, -0.95, 0.3, 0, LOOSE); o.hx += 2; } },
  no: { beat: 0.02, shake: 1, f(o, m, k) { hand(o, lead(m), 1, 0.02, -0.18, 0.34, 0.35, -0.2, -0.3, 0.9, -0.1, 0.9, 0.3, LOOSE); o.s2x -= 2 * k; } },
  yes: { beat: 0.035, nod: 1, f(o, m, k) { free(o, lead(m), 0.04, -0.28 + 0.03 * k, 0.32, 0.25, 0.6, -0.05, 0.15, 1); } },
  // as many fingers as he says (n = 1..4)
  count: { beat: 0.045, f(o, m, k, u, v, n = 1) { hand(o, lead(m), 1, 0.02, -0.12, 0.33, 0.35, 0, 0, 1, 0.05, 1, 0.15, n > 1 ? 0.1 : 0.95, n > 1 ? 0 : 1); o[lead(m) + 'ct'] = n; } },
  chin: { beat: 0, f(o, m) { const a = m > 0 ? 'L_' : 'R_', b = m > 0 ? 'R_' : 'L_'; hand(o, a, 1, -0.115, -0.025, 0.3, 0.12, 0.1, 0.1, -1, -0.35, 0.9, 0, 0.7, 0.5); hand(o, b, 1, -0.13, -0.27, 0.235, 0.2, 0, 0.2, -1, -1, 0.05, 0.1, 0.35); o.hz += 4 * m; o.hy += 5 * m; } },
};
/** the ordinary ones, by what he says: a few words, or quietly; a normal sentence; a long one; loud */
const ORDINARY = {
  small: ['small', 'open', 'small', 'yes'], normal: ['open', 'roll', 'chop', 'toward', 'aside', 'frame', 'small'],
  long: ['roll', 'weigh', 'frame', 'toward', 'open', 'chop', 'aside', 'both'], loud: ['both', 'toward', 'chop', 'open', 'both'],
};
/** how long the sentence (letters) and how loud against his usual voice (1 = as usual) */
export const kindOf = (letters, loud) => (loud > 1.3 ? 'loud' : letters < 24 || loud < 0.65 ? 'small' : letters > 75 ? 'long' : 'normal');

/** words -> gesture and / or a recorded clip. First match wins; a sentence that matches nothing gets ordinary hand movement. */
const CUES = [
  [/\b(ha(ha)+|lol|lmao|rofl|hilarious|cracks? me up|that'?s funny|too funny|just kidding|good one)\b|😂|🤣|😆/i, { clip: 'laugh' }],
  [/^(hey|hi|hello|yo|what'?s up|good (morning|afternoon|evening)|welcome)\b/i, { clip: 'greet' }],
  [/\b(good ?bye|bye|see (you|ya)|talk (to you )?(soon|later)|take care|catch you later)\b/i, { clip: 'wave_bye' }],
  [/\b(nailed it|crushed it|all done|it'?s live|we did it|mission accomplished|boom)\b|🎉|💪/i, { clip: 'proud', g: 'both' }],
  [/\b(you got it|let'?s (do it|go|roll)|no problem|sure thing|my man)\b|\bon it[.!]*$/i, { clip: 'finger_guns', g: 'you' }],
  [/\b(yes sir|aye|roger|at your service)\b/i, { clip: 'salute', g: 'yes' }],
  [/\b(i('m| am) not sure|i don'?t know|no idea|hard to say|who knows|maybe|not certain|could be either)\b/i, { g: 'shrug' }],
  [/\b(no|nope|not|don'?t|can'?t|won'?t|never|unfortunately|sorry)\b/i, { g: 'no', soft: 0.6 }],
  [/^(yes|yeah|yep|absolutely|exactly|right|correct|definitely|of course|sure|perfect|great)\b/i, { g: 'yes' }],
  [/^(one|two|three|four|first|second|third|fourth|step \w+|number \w+|\d+[.)])\b/i, { g: 'count' }],
  [/\b(important|remember|the key|one thing|heads up|careful|note that|idea)\b/i, { g: 'count', clip: 'point_up', rare: 1 }],
  [/\?\s*$/, { g: 'question' }],
  [/\b(i|me|my|i'll|i've|i'm)\b/i, { g: 'me', soft: 0.35 }],
  [/\b(you|your|you're|you'll)\b/i, { g: 'you', soft: 0.45 }],
  [/\b(or|versus|instead|rather than|compared? (to|with)|on the other hand|either)\b/i, { g: 'weigh', soft: 0.6 }],
  [/\b(all|every|whole|everything|both|between|bigger|huge|entire)\b/i, { g: 'both', soft: 0.7 }],
];
/** The cue of one sentence (pure; `r` = a number 0..1 that decides the soft ones). null = ordinary talking. */
export function cueFor(sentence, r) {
  const t = String(sentence || '').trim(); if (!t) return null;
  for (const [re, c] of CUES) if (re.test(t) && (!c.soft || r < c.soft)) return c;
  return null;
}
/** how many fingers go with a sentence that counts: "second", "Step 3", "2." -> 2, 3, 2; one for everything else (and for what one hand cannot show) */
const NUMBERS = { one: 1, first: 1, two: 2, second: 2, three: 3, third: 3, four: 4, fourth: 4 };
export function fingersFor(sentence) {
  const m = /^(?:(?:step|number)\s+)?(\w+)/i.exec(String(sentence || '').trim()), w = m ? m[1].toLowerCase() : '', n = NUMBERS[w] || +w;
  return n >= 1 && n <= 4 && n % 1 === 0 ? n : 1;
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
    this.ges = null; this.lastG = ''; this.beforeG = ''; this.usual = 0.3; this.said = 0; this.idle = 0; this.beatT = 9; this.beatK = 0; this.talkW = 0; this.nextG = 0; this.side = 1; this.env = 0; this.slow = 0; this.accent = 0; this.quiet = 0; this.was = '';
    this.nodT = 9; this.nextNod = 3; this.words = { key: '', list: [], i: 0, t: 0, n: 0 }; this.clipAt = {}; this.lastClip = -99; this.wantClip = ''; this.seed = Math.random() * 10; this.stateT = 0;
  }

  /** the voice, 0..1; `text` = what he is saying */
  _speech(dt, amp, text) {
    this.env += (amp - this.env) * Math.min(1, dt * (amp > this.env ? 22 : 9)); this.slow += (this.env - this.slow) * Math.min(1, dt * 1.6);
    const up = this.env > this.slow * 1.12 + 0.03; if (up && this.accent < 0.25) { this.accent = 1; if (this.beatT > 0.36 && Math.random() < 0.8) { this.beatT = 0; this.beatK = R(0.55, 1.1) * clamp(this.env / Math.max(0.05, this.usual), 0.5, 1.4); } } else this.accent *= Math.exp(-dt * 6.5);
    this.quiet = this.env < 0.05 ? this.quiet + dt : 0; if (this.env > 0.05) this.usual += (this.env - this.usual) * Math.min(1, dt * 0.12);
    const W = this.words, key = String(text || '').slice(0, 24);
    if (key !== W.key) { W.key = key; W.i = 0; W.t = 0; W.n = 0; W.list = []; }
    if (text && text.length !== W.n) { W.n = text.length; W.list = splitSentences(text); }
    if (this.quiet < 0.3) W.t += dt;
    // about 15 characters a second: which sentence are we in
    const pos = W.t * 15, nx = W.list[W.i]; if (nx && pos >= nx.at) { W.i++; this.said = nx.text.length; return nx.text; }
    return '';
  }

  _start(name, dur, n) { if (!GESTURES[name]) return; if (Math.random() < 0.3) this.side = -this.side; this.ges = { name, m: this.side, t: 0, dur: dur || R(0.9, 1.9), k: R(0.6, 1.1) * clamp(0.55 + 0.45 * this.slow / Math.max(0.05, this.usual), 0.7, 1.35), v: Math.random(), n: n || 1 }; this.beforeG = this.lastG; this.lastG = name; }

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
      const list = talk ? (this.quiet > 0.4 ? ['front', 'low', 'sides', 'front'] : ['ready', 'low', 'low', 'sides', 'front']) : listen ? ['front', 'low', 'sides', 'front', 'hip'] : think ? ['sides', 'low'] : ['sides', 'sides', 'front', 'hip', 'low'];
      this.restPrev = this.rest; this.restPM = this.restM; this.rest = pickOf(list, this.rest); this.restM = this.leg; this.restK = 0; this.nextRest = talk ? R(4, 9) : R(9, 24);
    }
    this.restK = Math.min(1, this.restK + dt / 0.7);
    zero(this.t1); zero(this.t2); RESTS[this.restPrev](this.t1, this.restPM); RESTS[this.rest](this.t2, this.restM);
    const rs = mix(this.g, this.t1, this.t2, sm(this.restK)); this.talkW += ((talk ? 1 : 0) - this.talkW) * Math.min(1, dt * 2.5); for (const k of ['L_', 'R_']) { rs[k + 'cu'] += (LOOSE - rs[k + 'cu']) * this.talkW; rs[k + 'lo'] = this.talkW; }      // (talking, the fingers are as loose at rest as in the air)
    // resting hands in front of him go along with the voice a little, one more than the other
    { const b = this.beatT, q = 0.016 * this.beatK * this.talkW * (b < 0.13 ? sm(b / 0.13) : 1 - sm((b - 0.19) / 0.42)); for (const k of ['L_', 'R_']) if (rs[k + 'w'] > 0.5) { const d = q * (k === lead(this.side) ? 1 : 0.5); rs[k + 'y'] -= d; rs[k + 'z'] += d * 0.6; } }
    layer(o, rs, 1);

    // ── nods ──
    this.nodT += dt; const nod = (dur, deg, n) => (this.nodT < dur ? deg * Math.sin(Math.PI * this.nodT / dur) * Math.max(0, Math.sin(Math.PI * 2 * n * this.nodT / dur - 0.5) + 0.4) : 0);

    if (talk) {
      this.beatT += dt; const line = this._speech(dt, s.amp || 0, s.text), A = this.accent, E = this.env;
      let cue = null;
      if (line) { cue = cueFor(line, Math.random()); if (cue && cue.clip && !(cue.rare && Math.random() < 0.6) && !s.busy && this._clip(cue.clip)) this.ges = null; else if (cue && cue.g) { const n = cue.g === 'count' ? fingersFor(line) : 1; if (cue.g !== this.lastG || n > 1) this._start(cue.g, R(1.1, 2), n); } }
      this.nextG -= dt;
      // an ordinary gesture starts on a stressed syllable, and not on every one; what it is comes from the sentence, never one of the last two
      if (!this.ges) this.idle += dt; else this.idle = 0;
      if (!this.ges && this.nextG <= 0 && (A > 0.9 || (this.idle > (this.said > 40 ? 0.7 : 1.6) && E > 0.1))) {
        const kind = kindOf(this.said, this.slow / Math.max(0.05, this.usual)), list = ORDINARY[kind].filter((n) => n !== this.lastG && n !== this.beforeG);
        if (Math.random() < (kind === 'small' ? 0.6 : 0.9)) this._start(pickOf(list), kind === 'long' ? R(1.5, 2.8) : kind === 'small' ? R(0.7, 1.2) : R(1.1, 2)); this.nextG = kind === 'small' ? R(0.8, 2) : kind === 'long' ? R(0.05, 0.5) : R(0.2, 0.9);
      }
      // a pause: the hands come down, and in a longer one they come to rest together or at his sides
      if (this.ges && this.quiet > 0.3 && this.ges.t < this.ges.dur) this.ges.dur = this.ges.t; if (this.quiet > 0.45 && this.quiet - dt <= 0.45) this.nextRest = 0;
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
      const hold = talk ? G.dur : 1e9, e = sm(G.t / 0.3) * (1 - sm((G.t - hold) / 0.55));
      if ((talk || think) && !(think && s.busy) && !(G.t > hold + 0.55)) {
        const g = zero(this.g); D.f(g, G.m, G.k, G.t, G.v === undefined ? 0.5 : G.v, G.n);
        // the beat: the arm drops on the stressed syllable from the shoulder, the hand trails behind it and swings through; back up slowly
        const b = this.beatT, dn = b < 0.13 ? sm(b / 0.13) : 1 - sm((b - 0.19) / 0.42), lag = b < 0.13 ? Math.sin(Math.PI * b / 0.13) : -0.6 * Math.sin(Math.PI * clamp((b - 0.13) / 0.3, 0, 1)), K = talk ? this.beatK : 0;
        for (const k of ['L_', 'R_']) if (g[k + 'w'] > 0) { if (g[k + 'cu'] === LOOSE) g[k + 'lo'] = 1; const own = k === lead(G.m) ? 1 : 0.7, drop = D.beat * K * own * (dn - 0.25); g[k + 'y'] -= drop; g[k + 'z'] += drop * 0.45; g[k + 'dy'] += 0.3 * K * own * lag * (D.beat > 0.015 ? 1 : 0); g[k === 'L_' ? 'shl' : 'shr'] -= 1.6 * K * own * dn; g[k + 'x'] += 0.008 * wander(t * 2.2, k === 'L_' ? 1 : 6); g[k + 'y'] += 0.008 * wander(t * 1.8, k === 'L_' ? 3 : 8); }
        if (D.shake) g.hy += 9 * Math.sin(G.t * 9.5) * Math.max(0, 1 - G.t / 1.1); if (D.nod) g.hx += 6 * Math.max(0, Math.sin(G.t * 9)) * Math.max(0, 1 - G.t / 1);
        layer(o, g, e);
      } else this.ges = null;
    }
    return this.out.step(o, dt, 0.62);
  }
}

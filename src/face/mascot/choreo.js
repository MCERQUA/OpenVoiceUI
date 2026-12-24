/**
 * Choreo: how JamBot moves to music. A library of moves plus a director that picks them the way a person would:
 * nod and tap while the song is building, get into it in the verse, go big on the hook, grab an air guitar when the guitar leads,
 * drum along with a fill, settle down at the end.
 *
 *  - Every move is a function of the BEAT (c.b) and writes a Pose. It never runs as a loop of its own: the same move is danced with
 *    another size, side, detail and timing each time it comes up, and the director avoids what he did in the last phrases.
 *  - Moves change on phrase starts (bar lines), or on the next beat when the song itself changes (section, lead instrument, hit).
 *  - Where somebody sings or raps, the Performer (perform.js) has the body: he does what the words do. The moves here are for the rest.
 *  - The recorded full-body dances (motion capture) are featured moves too: `cap:` names ask the engine for that clip.
 */
import { makePose, zero, mix, PoseSpring } from './pose.js?v=5';
import { HANDS, CLAP, clapOpen, clapLag, snapAt, blast } from './hands.js?v=7';

const PI2 = Math.PI * 2;
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const sm = (u) => { u = clamp(u, 0, 1); return u * u * (3 - 2 * u); };
const mv = (u, a, b) => sm((u - a) / (b - a));
/** 1 on the beat, 0 on the "and": weight drops ON the beat */
const dn = (b) => Math.pow(0.5 + 0.5 * Math.cos(b * PI2), 1.4);
/** +1 on even beats, -1 on odd ones, and it stays there for a moment (a body rests on a side, it is not a pendulum) */
const alt = (b) => Math.tanh(2.1 * Math.cos(b * Math.PI)) / Math.tanh(2.1);
const frac = (x) => x - Math.floor(x);
const mod = (x, n) => ((x % n) + n) % n;
/** cheap repeatable noise per integer step */
const rnd = (i, s) => frac(Math.sin(i * 127.1 + s * 311.7) * 43758.5453);
/** smooth wander in -1..1 */
const wander = (t, s) => Math.sin(t * 0.9 + s) * 0.5 + Math.sin(t * 0.53 + s * 2.3) * 0.32 + Math.sin(t * 1.37 + s * 4.1) * 0.18;

function hand(o, k, w, x, y, z, el, nx, ny, nz, dx, dy, dz, cu) {
  o[k + 'w'] = w; o[k + 'x'] = x; o[k + 'y'] = y; o[k + 'z'] = z; o[k + 'el'] = el; o[k + 'nx'] = nx; o[k + 'ny'] = ny; o[k + 'nz'] = nz;
  o[k + 'dx'] = dx; o[k + 'dy'] = dy; o[k + 'dz'] = dz; o[k + 'cu'] = cu;
}
const side = (m) => (m > 0 ? ['L_', 'R_'] : ['R_', 'L_']);
/** hand h has to lie on a place of the body; x, y, z: how far it is lifted off it now (outward, up, forward; m) */
const on = (c, h, s, x, y, z) => { const r = c.pair.on[h === 'L_' ? 0 : 1]; r.s = s; r.w = 1; r.d[0] = x; r.d[1] = y; r.d[2] = z; };
const CLAPS = new Set(['clap', 'stepTouch']);
/** a value that is another one for every clap, and goes from the last one to this one while the hands are far apart */
const each = (i, x, P, s) => { const a = rnd(i - 1, s), b = rnd(i, s); return a + (b - a) * sm((x + P / 2) / Math.max(0.05, P / 2 - 0.12)); };
/** Claps on every `per`-th beat from beat `off` on: c.m's hand strikes, the other one is held out. No clap is the same height, angle or size as the one
 *  before. The body gives a little on it. w: how much of him claps (0..1) */
function clapping(o, c, off, per, w) {
  const at = (b) => { const q = (b - off) / per; return (q - Math.round(q)) * P; }, P = per * c.spb, i = Math.round((c.bt - off) / per), x = at(c.bt), r = c.pair, h = c.m > 0 ? 0 : 1;
  const k = each(i, x, P, c.seed), A = (0.15 + 0.05 * c.e) * Math.min(1, 0.55 + P * 0.5) * (0.85 + 0.3 * k), open = clapOpen(x, P, k), lag = clapLag(x, P);
  r.w = w; r.s = CLAP; r.m = c.m; r.open[h] = A * open; r.open[1 - h] = A * 0.3 * open; r.lag[h] = lag; r.lag[1 - h] = lag * 0.35;
  r.up = 5 * c.e - 2 + 4 * (each(i, x, P, c.seed + 3) - 0.5); r.cross = 24 + 18 * each(i, x, P, c.seed + 7); r.tilt = 11 + 11 * each(i, x, P, c.seed + 9);
  const y = at(c.b), hit = w * (y < 0 ? Math.exp(-((y / 0.07) ** 2)) : Math.exp(-y / 0.13)), up = w * Math.exp(-(((y + 0.2) / 0.1) ** 2)); o.s2x += 2.4 * hit - 1.2 * up; o.hx += 2.2 * hit; o.py -= 0.006 * hit; o.shl += 2 * up - 2 * hit; o.shr += 2 * up - 2 * hit; o[c.m > 0 ? 'shl' : 'shr'] += 2.5 * up; o.s2y -= 2 * c.m * hit;
}

/** the groove under almost every move: knees give on the beat, weight goes from foot to foot, chest answers the hips, the head follows */
export function groove(o, c, g) {
  const d = dn(c.b), s = alt(c.b * (g.half ? 0.5 : 1)) * c.m, A = c.a;
  o.py -= (0.006 + g.knee * d) * A; o.px += g.sway * s * A; o.pz += g.knee * 0.35 * d * A;
  o.prz += g.roll * s * A; o.s1z -= g.roll * 0.75 * s * A; o.s2z -= g.roll * 0.55 * s * A;
  o.pry += (g.twist || 0) * s * A; o.s2y -= (g.twist || 0) * 1.2 * s * A;
  o.s1x += (g.lean || 0) + d * 1.5 * A; o.s2x += d * (g.chest || 2) * A;
  o.nx += g.nod * 0.4 * d * A; o.hx += g.nod * 0.75 * dn(c.b - 0.04) * A; o.hz += (g.tilt || 0) * s * A; o.hy += (g.look || 0) * c.w1;
  // the leg without weight lifts its heel
  const [a, b] = side(s); o[b + 'heel'] += Math.max(0, (Math.abs(s) - 0.35)) * (g.heel === undefined ? 16 : g.heel) * A; o[a + 'heel'] += 0;
}
/** toes come up between beats and slap down on the beat, heel planted */
function toeTap(o, k, c, deg) { o[k + 'toe'] += deg * Math.pow(1 - dn(c.b), 1.2); }

/**
 * What free hands do while he dances: up where people hold them, never hanging at the hips. Four ways, changed every two bars:
 * both pumping in turn at the chest; one up beside his head while the other keeps time; both sweeping across; both opening from low to high.
 */
function busyHands(o, c, size) {
  const bar = Math.floor(Math.max(0, c.pb) / 8), kind = Math.floor(rnd(bar, c.seed + 11) * 4), s = alt(c.b) * c.m, d = dn(c.b), z = size === undefined ? 1 : size, [a, b] = side(rnd(bar, c.seed + 5) > 0.5 ? 1 : -1), sw = Math.sin(c.b * Math.PI * 0.5) * c.m, w = c.a * z;
  if (kind === 0) for (const [h, g] of [['L_', 1], ['R_', -1]]) hand(o, h, 1, 0.09 + 0.03 * g * s, -0.15 + 0.1 * s * g * w, 0.31 - 0.05 * s * g, 0.2, -0.85, -0.25, 0, -0.2, 0.55, 0.8, 0.7);
  else if (kind === 1) {
    hand(o, a, 1, 0.2 + 0.03 * sw, 0.06 + 0.09 * (1 - d) * w, 0.2, 0.6, -0.2, 0, 1, -0.1, 1, 0.1, -0.1);
    hand(o, b, 1, 0.08, -0.17 + 0.05 * d * w, 0.31, 0.2, -0.85, -0.3, 0, -0.25, 0.4, 0.9, 0.6);
  } else if (kind === 2) for (const [h, g] of [['L_', 1], ['R_', -1]]) hand(o, h, 1, 0.08 + 0.12 * sw * g * w, -0.1 + 0.07 * Math.abs(sw) + 0.03 * (1 - d), 0.32 - 0.03 * Math.abs(sw), 0.28, -0.3, -0.75, 0.3, 0.55 * sw * g, 0.45, 0.8, 0.1);
  else { const k = sm(0.5 - 0.5 * Math.cos(c.b * Math.PI * 0.5)); for (const h of ['L_', 'R_']) hand(o, h, 1, 0.09 + 0.17 * k, -0.24 + 0.27 * k * z + 0.03 * (1 - d), 0.3 - 0.06 * k, 0.2 + 0.25 * k, -0.6 + 0.4 * k, -0.1, 0.3 + 0.6 * k, 0.2 * k, 0.55 + 0.4 * k, 0.8 - 0.5 * k, 0.35 - 0.55 * k); }
  o.shl += (3 * s + 2 * (1 - d)) * w; o.shr += (-3 * s + 2 * (1 - d)) * w;
}

export const MOVES = {
  /** standing on one leg, head going, foot tapping: someone who has just started to like the song */
  nod(o, c) {
    const A = 0.55 + 0.75 * c.build, [st, fr] = side(c.m), d = dn(c.b);
    o.px += 0.034 * c.m + 0.006 * c.w2; o.prz += 2.4 * c.m; o.s1z -= 1.8 * c.m; o.s2z -= 1.2 * c.m; o.py -= (0.004 + 0.010 * d) * A;
    o.nx += 3.4 * d * A; o.hx += 8.5 * dn(c.b - 0.05) * A; o.hz += 3 * c.w1 - 1.5 * c.m; o.hy += 5 * c.w2; o.s2x += 1.8 * d * A; o.shl += 1.5 * d * A; o.shr += 1.5 * d * A;
    toeTap(o, fr, c, 15 + 9 * c.build); o[fr + 'sx'] += 0.02 * (fr === 'L_' ? 1 : -1); o[fr + 'sz'] += 0.05; o[fr + 'fy'] += 10; void st;
  },
  /** the same, with a hand keeping time on his thigh */
  thighTap(o, c) {
    MOVES.nod(o, c); const [, fr] = side(c.m), up = Math.pow(1 - dn(c.b), 1.3);
    hand(o, fr, 1, 0.035 + 0.05 * up, -0.475 + 0.045 * up, 0.105 + 0.03 * up, 0.15, -1, 0.1, -0.15, 0.05, -1, 0.35, 0.1);
    if (c.v2 > 0.55) { const o2 = c.m > 0 ? 'L_' : 'R_', u2 = Math.pow(1 - dn(c.b * 2), 1.2) * (mod(c.b, 4) > 2 ? 1 : 0); hand(o, o2, 0.9, 0.035 + 0.035 * u2, -0.48 + 0.03 * u2, 0.1, 0.12, -1, 0.1, -0.15, 0.05, -1, 0.35, 0.1); }
  },
  /** weight side to side, loose arms */
  groove(o, c) {
    groove(o, c, { knee: 0.026, sway: 0.05, roll: 3.6, twist: 4, nod: 7.5, tilt: 3.5, look: 7, chest: 3 });
    busyHands(o, c);
  },
  /** shoulders lead, body low */
  shoulders(o, c) {
    groove(o, c, { knee: 0.03, sway: 0.03, roll: 2, twist: 6, nod: 5.5, tilt: 4.5, look: 5, chest: 3.5, lean: 3 });
    const s = alt(c.b) * c.m, q = Math.sin(c.b * PI2);
    o.shl += (8 * s + 2 * q) * c.a; o.shr += (-8 * s + 2 * q) * c.a;
    hand(o, 'L_', 1, 0.07, -0.16 + 0.07 * s, 0.31 - 0.05 * s, 0.28, -0.8, -0.4, 0, -0.3, 0.5, 0.85, 0.75);
    hand(o, 'R_', 1, 0.07, -0.16 - 0.07 * s, 0.31 + 0.05 * s, 0.28, -0.8, -0.4, 0, -0.3, 0.5, 0.85, 0.75);
  },
  /** step out, bring the other foot in, back again */
  stepTouch(o, c) {
    const u = mod(c.b, 4), w = 0.062 * (0.8 + 0.4 * c.e), m = c.m, [a, b] = side(m);
    const out = (x0, x1) => mv(u, x0, x1);
    // first foot: out on 1, comes in on 4;  second foot: comes in on 2, out on 3
    const f1 = u < 2.4 ? 1 : u < 3.4 ? 1 - 2 * out(2.55, 3) : -1 + 2 * out(3.55, 4), f2 = u < 0.4 ? -1 : u < 1.4 ? -1 + 2 * out(0.55, 1) : 1 - 2 * out(1.55, 2);
    const lf = (x0, x1) => { const v = clamp((u - x0) / (x1 - x0), 0, 1); return Math.sin(Math.PI * v); };
    o[a + 'fx'] += w * f1 * m; o[a + 'fl'] += 0.085 * (lf(2.55, 3) + lf(3.55, 4));
    o[b + 'fx'] += w * f2 * m; o[b + 'fl'] += 0.085 * (lf(0.55, 1) + lf(1.55, 2));
    o[b + 'heel'] += 20 * mv(u, 0.85, 1) * (1 - mv(u, 1.4, 1.6)); o[a + 'heel'] += 20 * mv(u, 2.85, 3) * (1 - mv(u, 3.4, 3.6));
    const p = u < 1.5 ? 1 : u < 3.5 ? 1 - 2 * out(1.5, 2.1) : -1 + 2 * out(3.5, 4.1), d = dn(c.b);
    o.px += (w + 0.03) * p * m * 1.05; o.py -= 0.012 + 0.024 * d; o.prz += 2.5 * p * m; o.s1z -= 2.4 * p * m; o.s2z -= 2 * p * m; o.pry -= 5 * p * m; o.s2y += 7 * p * m;
    o.hx += 6 * dn(c.b - 0.05); o.nx += 2.5 * d; o.hz -= 3.5 * p * m; o.hy += 6 * c.w1; o.s2x += 2.5 * d;
    if (c.v1 <= 0.4) { busyHands(o, c); return; }
    const s = Math.sin((c.b + 0.15) * Math.PI) * m, cl = Math.pow(dn((c.b - 1) / 2), 3);      // claps on 2 and 4, in between the arms swing
    for (const [h, g] of [['L_', 1], ['R_', -1]]) hand(o, h, 1, 0.12 - 0.27 * cl, -0.14 + 0.05 * s * g * (1 - cl), 0.31 + 0.04 * cl, 0.22 + 0.15 * cl, -1, 0, 0.1, -0.15, 0.6 + 0.15 * cl, 0.8, 0.35 - 0.2 * cl);
    { const x = (c.bt - 1) / 2, y = (x - Math.round(x)) * 2 * c.spb; clapping(o, c, 1, 2, 1); c.pair.open[0] *= 0.8; c.pair.open[1] *= 0.8; c.pair.w = y > -0.46 && y < 0.16 ? 1 : 0; c.pair.in = 0.36; c.pair.out = 0.34; }
  },
  /** snaps on 2 and 4 */
  snap(o, c) {
    groove(o, c, { knee: 0.018, sway: 0.045, roll: 3.2, twist: 3, nod: 6, tilt: 5, look: 8, chest: 2 });
    const k = dn((c.b - 1) / 2), hit = Math.pow(k, 5), s = alt(c.b) * c.m, both = c.v1 > 0.45, x = (c.bt - 1) / 2, P = 2 * c.spb;
    const one = (h, sg) => { hand(o, h, 1, 0.11 + 0.035 * hit, -0.12 + 0.07 * hit + 0.02 * s * sg, 0.28 + 0.03 * hit, 0.2, -0.2, 0, 1, 0.1, 1, -0.3, 0.35); snapAt(o, h, (x - Math.round(x)) * P, P); };
    const [a, b] = side(c.m); one(a, 1); if (both) one(b, -1); else hand(o, b, 1, 0.07, -0.2 + 0.03 * hit, 0.3, 0.2, -0.85, -0.3, 0, -0.25, 0.35, 0.9, 0.55);
  },
  clap(o, c) {
    groove(o, c, { knee: 0.024, sway: 0.045, roll: 3, twist: 3, nod: 7, tilt: 3, look: 7, chest: 2.5 });
    const all = c.e > 0.75 && c.v1 > 0.5 && c.spb > 0.45, k = Math.pow(dn(all ? c.b : (c.b - 1) / 2), 2.6), hi = 0.07 * c.e;      // on 2 and 4; on every beat when the song is loud
    clapping(o, c, all ? 0 : 1, all ? 1 : 2, 1);
    const x = 0.0 - 0.12 * k; hand(o, 'L_', 1, x, -0.14 + hi, 0.36, 0.42, -1, 0, 0.1, -0.1, 0.75, 0.6, 0.15); hand(o, 'R_', 1, x, -0.15 + hi, 0.36, 0.42, -1, 0, 0.1, -0.1, 0.75, 0.6, 0.15);
  },
  /** both hands push the ceiling on the beat */
  raise(o, c) {
    groove(o, c, { knee: 0.036, sway: 0.03, roll: 2.4, twist: 0, nod: -4, tilt: 3, look: 5, chest: -3 });
    const d = Math.pow(dn(c.b + 0.5), 1.1), y = 0.02 + 0.2 * (1 - d);
    hand(o, 'L_', 1, 0.2 + 0.04 * (1 - d), y, 0.21, 0.6, -0.25, 0, 1, 0.2, 1, 0.05, -0.35); hand(o, 'R_', 1, 0.2 + 0.04 * (1 - d), y, 0.21, 0.6, -0.25, 0, 1, 0.2, 1, 0.05, -0.35);
    o.hx -= 5; o.shl += 6 * (1 - d); o.shr += 6 * (1 - d);
  },
  /** one arm in the air, the hall sways */
  wave(o, c) {
    groove(o, c, { knee: 0.012, sway: 0.06, roll: 4, twist: 0, nod: 3, tilt: 6, look: 4, chest: 1.5, half: true });
    const s = Math.sin(c.b * Math.PI * 0.5), [a, b] = side(c.m);
    const up = (h, sg) => hand(o, h, 1, 0.21 + 0.07 * s * sg, 0.25 - 0.03 * Math.abs(s), 0.16, 0.6, 0, 0.1, 1, 0.3 * s * sg, 1, 0.05, -0.35);
    up(a, a === 'L_' ? 1 : -1); if (c.e > 0.6 || c.v1 > 0.6) up(b, b === 'L_' ? 1 : -1); else hand(o, b, 1, 0.07, -0.2 + 0.03 * s, 0.3, 0.2, -0.85, -0.3, 0, -0.2, 0.35, 0.9, 0.45);
  },
  pump(o, c) {
    groove(o, c, { knee: 0.04, sway: 0.03, roll: 2.5, twist: 5, nod: 9, tilt: 2, look: 4, chest: 4 });
    const [a, b] = side(c.m), d = dn(c.b);
    hand(o, a, 1, 0.19, 0.03 + 0.21 * d, 0.24, 0.55, -0.6, 0, 0.8, 0, 1, 0.15, 1);
    hand(o, b, 1, 0.08, -0.19 - 0.05 * d, 0.29, 0.22, -0.9, -0.2, 0, -0.2, 0.45, 0.9, 0.9); o[a === 'L_' ? 'shl' : 'shr'] += 7 * d;
  },
  /** points at whoever is watching on the 1, then takes it back */
  point(o, c) {
    MOVES.groove(o, c); const u = mod(c.b, 4), k = mv(u, 3.4, 4) + (1 - mv(u, 1.1, 2)) * (u < 3 ? 1 : 0), [a] = side(c.m), q = clamp(k, 0, 1);
    hand(o, a, 1, 0.06 + 0.02 * q, -0.3 + 0.25 * q, 0.22 + 0.24 * q, 0.35, -0.75, -0.55, 0, 0, 0.05, 1, 0.75); o[a + 'pt'] = q; o.s2y -= 7 * q * (a === 'L_' ? 1 : -1); o.pz += 0.012 * q;
  },
  /** talking with the hands over a beat; the words land the chops */
  rap(o, c) {
    groove(o, c, { knee: 0.03, sway: 0.04, roll: 2.8, twist: 5, nod: 6.5, tilt: 4, look: 8, chest: 3, lean: 4 });
    const [a, b] = side(mod(Math.floor(c.pb / 4), 2) ? -c.m : c.m), w = c.word, i = Math.floor(c.b * 0.5), v = rnd(i, c.seed) - 0.5, d = dn(c.b);
    hand(o, a, 1, 0.02 + 0.16 * v, -0.13 + 0.05 * v - 0.09 * Math.max(w, d * 0.6), 0.36 + 0.05 * w, 0.42, v > 0.1 ? 0.2 : -0.7, v > 0.1 ? 0.8 : -0.35, -0.2, -0.05, 0.25 - 0.5 * w, 1, v > 0 ? 0.15 : 0.5); if (v < -0.2) o[a + 'pt'] = 0.8;
    hand(o, b, 1, 0.08, -0.22 + 0.06 * d, 0.29 + 0.03 * d, 0.2, -0.9, -0.2, 0, -0.2, 0.3, 1, 0.6);
  },
  /** a hand near an imaginary microphone, the other tells the story */
  sing(o, c) {
    groove(o, c, { knee: 0.012, sway: 0.045, roll: 3, twist: 3, nod: 3.5, tilt: 5, look: 9, chest: 1.5, half: c.slow });
    const [a, b] = side(c.m), A = c.amp, p = 0.5 + 0.5 * Math.sin(c.b * Math.PI * 0.25 + c.seed * 6);
    hand(o, a, 1, -0.125, -0.02, 0.385, 0.32, -0.85, 0, -0.45, -0.25, 0.9, -0.1, 0.95);
    hand(o, b, 1, 0.1 + 0.17 * p, -0.27 + 0.17 * p + 0.05 * A, 0.27 + 0.04 * A, 0.32, 0.05, 0.9, 0.35, 0.45, 0.25, 0.75, -0.05);
    o.hx -= 4.5 * A; o.nx -= 2.5 * A; o.s2x -= 2.5 * A; o.s1x -= 1 * A;
  },
  /** ballad: hand on the heart, the other opens on long lines */
  heart(o, c) {
    groove(o, c, { knee: 0.008, sway: 0.05, roll: 3, twist: 3, nod: 2.5, tilt: 6, look: 7, chest: 1, half: true });
    const [a, b] = side(c.m), A = c.amp, p = sm(0.5 + 0.5 * Math.sin(c.b * Math.PI * 0.25));
    on(c, a, HANDS.heartOne.on.a, 0, 0, 0); hand(o, a, 1, -0.16, -0.13, 0.205, 0.3, 0, 0, -1, -1, 0.3, 0, 0.05); hand(o, b, 0.95, 0.07 + 0.16 * p, -0.25 + 0.15 * p, 0.27 + 0.05 * p, 0.2, 0, 0.75, 0.6, 0.4, 0, 0.8, 0.05);
    o.hx -= 3 * A; o.s2x -= 2 * A;
  },
  /** slow hips, nothing to prove */
  hips(o, c) {
    const u = c.b * Math.PI * (c.slow ? 0.5 : 1), s = Math.sin(u) * c.m, s2 = Math.sin(u * 2);
    o.px += 0.052 * s * c.a; o.pz += 0.014 * s2 * c.a; o.py -= 0.014 + 0.012 * (1 - Math.abs(s)); o.prz += 4.4 * s * c.a; o.pry += 5 * Math.cos(u) * c.a * c.m;
    o.s1z -= 3.6 * s * c.a; o.s2z -= 2.6 * s * c.a; o.s2y -= 5.5 * Math.cos(u) * c.a * c.m; o.hz += 4 * Math.sin(u - 0.5) * c.m; o.hy += 7 * c.w1; o.hx += 2.5 * dn(c.b) + 2 * c.w2; o.nx += 1.5;
    o[s > 0 ? 'R_heel' : 'L_heel'] += 15 * Math.max(0, Math.abs(s) - 0.4);
    // one hand rides along at chest height, the other opens and comes back
    const [a, b] = side(c.m), p = 0.5 + 0.5 * Math.sin(u * 0.5 + 0.6);
    hand(o, a, 0.95, 0.09 + 0.03 * s, -0.2 + 0.05 * Math.sin(u - 0.7), 0.3, 0.18, -0.7, -0.5, 0, -0.2, 0.4, 0.9, 0.3);
    hand(o, b, 0.95, 0.1 + 0.13 * p, -0.26 + 0.2 * p, 0.27, 0.18 + 0.15 * p, -0.3, -0.5 + 0.4 * p, 0.6 * p, 0.2 * p, 0.35 + 0.4 * p, 0.8 - 0.3 * p, 0.2 - 0.3 * p);
  },
  /** the 80s hip pop, turned to the side so that it can be seen: hips back on the "and" and forward on the beat, elbows pulled in
   *  with it, the face stays with whoever is watching; two quick ones follow in every bar */
  pushIt(o, c) {
    const u = mod(c.b, 4), quick = u >= 2 && !c.fast, d = dn(quick ? c.b * 2 : c.b), q = (quick ? 1.3 : 1) * c.a, m = c.m, T = 52, S = Math.sin(T * Math.PI / 180) * m, C = Math.cos(T * Math.PI / 180);
    const go = (0.16 * d - 0.075) * q, tilt = (10 - 27 * d) * q, w = 0.19;      // the hips go, the chest stays
    o.pry += T * m; o.ny -= 14 * m; o.hy -= 24 * m - 5 * c.w1; o.L_fy += T * m; o.R_fy -= T * m;
    o.L_sx += w * C - 0.11; o.R_sx -= w * C - 0.11; o.L_sz -= w * S; o.R_sz += w * S;
    o.px += go * S; o.pz += go * C; o.py -= 0.07 + 0.016 * d * c.a;
    o.prx += tilt * C; o.prz -= tilt * S; const b1 = (15 * d - 4) * q, b2 = (9 * d - 3) * q; o.s1x += b1 * C; o.s1z -= b1 * S; o.s2x += b2 * C; o.s2z -= b2 * S;
    o.nx += 2 + 3 * d; o.hx += 5 * dn(c.b - 0.04); o.shl += 3 * (1 - d); o.shr += 3 * (1 - d);
    for (const h of ['L_', 'R_']) hand(o, h, 1, 0.1 + 0.03 * d, -0.2 - 0.11 * d, 0.39 - 0.24 * d * Math.min(1, q), 0.3, -0.9, 0.1, 0, 0, 0.1, 1, 0.9);
  },
  /** off-beat bounce: knees up on the "and" */
  skank(o, c) {
    const u = dn(c.b + 0.5), s = alt(c.b) * c.m, [a, b] = side(s);
    o.py -= 0.034 * (1 - u) + 0.008; o.px += 0.03 * s; o.prz += 2.5 * s; o.s1x += 5; o.hx += 5 * (1 - u) - 2; o.hz += 5 * s; o.hy += 6 * c.w1; o[b + 'heel'] += 24 * u; o[b + 'fl'] += 0.02 * u; void a;
    hand(o, 'L_', 1, 0.09, -0.18 + 0.13 * u * (s > 0 ? 1 : 0.35), 0.3, 0.26, -0.85, -0.25, 0, -0.15, 0.55, 0.8, 0.75); hand(o, 'R_', 1, 0.09, -0.18 + 0.13 * u * (s > 0 ? 0.35 : 1), 0.3, 0.26, -0.85, -0.25, 0, -0.15, 0.55, 0.8, 0.75);
  },

  /** air guitar. c.solo: leans back and runs up the neck; c.soft: a quiet acoustic strum; otherwise riffs with the head banging */
  airGuitar(o, c) {
    const solo = c.solo, soft = c.soft, d = dn(c.b), hard = soft ? 0 : clamp(c.e * 1.2 - 0.15, 0, 1);
    // wide, one foot forward
    o.L_sx += soft ? 0.02 : 0.075; o.R_sx -= soft ? 0.02 : 0.075; o.L_sz += soft ? 0.03 : 0.07; o.R_sz -= soft ? 0 : 0.03; o.L_fy += 12; o.R_fy += 14;
    o.py -= soft ? 0.01 + 0.008 * d : 0.05 + 0.022 * d * (0.5 + hard); o.pry -= 9; o.s1y -= 4;
    const sw = Math.sin(c.b * Math.PI * (soft ? 0.5 : 0.25)); o.px += 0.03 * sw; o.prz += 2 * sw; o.s1z -= 2 * sw;
    if (solo) { const l = 0.7 + 0.3 * Math.sin(c.b * Math.PI * 0.125 + 1); o.prx -= 5 * l; o.pz += 0.055 * l; o.s1x -= 8 * l; o.s2x -= 9 * l; o.nx -= 5 * l; o.hx -= 7 * l - 4 * d; o.hz += 7 * Math.sin(c.b * Math.PI * 0.25); o.hy += 10 * c.w1; o.R_heel += 10; }
    else { o.s1x += soft ? 2 : 4; o.s2x += (soft ? 1 : 2) + 4 * d * hard; o.nx += 1 + 4 * d * hard; o.hx += -4 + (soft ? 5 : 12) * dn(c.b - 0.06) * (0.3 + hard); o.hy += (c.v1 > 0.5 || soft ? 13 : 5) + 6 * c.w2; o.hz += 4 * sw; }
    toeTap(o, 'L_', c, solo ? 0 : soft ? 14 : 10 * (1 - hard));
    // fretting hand: changes chord every two beats, or runs in a solo
    const seg = solo ? 0.5 : 2, i = Math.floor(c.b / seg), k = sm(frac(c.b / seg) / (solo ? 0.5 : 0.14)), pos = (j) => rnd(j, c.seed + 3), n = pos(i - 1) * (1 - k) + pos(i) * k;
    const up = solo ? 0.13 : soft ? -0.03 : -0.07, along = 0.33 - (solo ? 0.2 : 0.11) * n, vib = solo ? Math.sin(c.b * PI2 * 3) * 0.006 : 0;
    hand(o, 'L_', 1, along + 0.03, -0.25 + up + along * 0.36 + vib, 0.34 - along * 0.2, 0.25, -0.15, 0.55, -0.75, -0.25, 0.7, 0.45, 0.5 + 0.22 * rnd(i, 7));
    // picking hand: eighths; the accents are bigger
    const rate = soft ? 1 : c.fast ? 1 : 2, ph = Math.cos(c.b * PI2 * rate / (soft ? 1 : 1)), acc = 0.6 + 0.4 * d, wm = Math.pow(dn(c.b / 4), 8) * (c.v2 > 0.5 && !soft && !solo ? 1 : 0);   // a windmill hint on the 1
    hand(o, 'R_', 1, -0.135 + 0.02 * ph + 0.12 * wm, -0.345 + (solo ? 0.055 : 0) - 0.05 * ph * acc * (solo ? 0.45 : 1) + 0.24 * wm, 0.235 + 0.02 * wm, 0.42, 0.1, -0.1, -1, -1, -0.28 - 0.25 * ph, 0.15, 0.55);
  },
  /** air drums: right hand keeps time, left hits 2 and 4, both go for a fill */
  airDrums(o, c) {
    const d = dn(c.b), bar = mod(c.b, 4), fill = c.lead === 'drums' || bar > 3 && c.v1 > 0.3, r = c.fast ? 1 : 2;
    o.py -= 0.04 + 0.014 * d; o.L_sx += 0.05; o.R_sx -= 0.05; o.s1x += 5; o.s2x += 4 + 3 * d; o.nx += 3 * d; o.hx += 9 * dn(c.b - 0.05) * (0.6 + 0.6 * c.e); o.hy += fill ? 14 * Math.sin(c.b * Math.PI * 0.5) : 5 * c.w1; o.hz += 3 * c.w2; o.s2y += fill ? 9 * Math.sin(c.b * Math.PI * 0.5) : 0; o.R_toe += 13 * (1 - d);
    const hitR = Math.pow(dn(c.b * r), 0.8), hitL = fill ? Math.pow(dn(c.b * r + 0.5), 0.8) : Math.pow(dn((c.b - 1) / 2), 2.2), wind = fill ? 0.12 : 0.17, tr = fill ? Math.sin(c.b * Math.PI * 0.5) * 0.09 : 0, crash = c.hit;
    hand(o, 'R_', 1, (fill ? 0 : -0.05) - tr + 0.12 * crash, -0.25 + (fill ? 0.12 : 0.075) * (1 - hitR) + 0.2 * crash, 0.34, 0.45, 0, -1, 0.1, -0.2, 0.55 - 0.9 * hitR, 1, 0.95);
    hand(o, 'L_', 1, -0.02 + tr, -0.31 + wind * (1 - hitL), 0.33, 0.45, 0, -1, 0.1, -0.25, 0.6 - 0.95 * hitL, 1, 0.95);
  },
  airKeys(o, c) {
    groove(o, c, { knee: 0.008, sway: 0.03, roll: 2, twist: 2, nod: 4, tilt: 5, look: 4, chest: 1.5, half: c.slow, lean: 5 });
    const step = c.slow ? 1 : 2, i = Math.floor(c.b * step), u = frac(c.b * step), k = sm(u / 0.4);
    const at = (j, s) => rnd(j, c.seed + s) - 0.5, X = (s) => (at(i - 1, s) * (1 - k) + at(i, s) * k) * 0.17, tap = Math.pow(Math.cos(u * Math.PI), 2) * 0.022;
    hand(o, 'L_', 1, -0.02 + X(1), -0.3 + (i % 2 ? tap : 0.006), 0.33, 0.35, 0, -1, 0, -0.05, 0, 1, 0.22 + 0.12 * at(i, 5)); hand(o, 'R_', 1, -0.02 + X(2), -0.3 + (i % 2 ? 0.006 : tap), 0.33, 0.35, 0, -1, 0, -0.05, 0, 1, 0.22 + 0.12 * at(i, 6));
    o.hx += 5; o.hy += 60 * X(2);
  },
  /** the horn of a big truck: one fist hangs on the cord beside his head and pulls it down, two short ones and a long one */
  airHorn(o, c) {
    groove(o, c, { knee: 0.022, sway: 0.03, roll: 2.5, twist: 3, nod: 2, tilt: 2, look: 3, chest: 1 });
    const k = blast(c.bt, c.spb), m = c.m, [a, b] = side(m), q = 0.003 * k * Math.sin(c.bt * c.spb * Math.PI * 26);
    hand(o, a, 1, 0.16, 0.35 - 0.165 * k + q, 0.24, 0.55 - 0.2 * k, -0.35, 0, 1, 0, 1, 0, 1); hand(o, b, 1, 0.02, -0.3 + 0.02 * k, 0.24, 0.4, -1, 0, 0.1, -0.1, 0.1, 1, 0.9);
    o[m > 0 ? 'shl' : 'shr'] += 12 - 9 * k; o.s2z += (3 - 7 * k) * m; o.hz += (3 - 6 * k) * m; o.hx -= 5 * k; o.py -= 0.022 * k;
  },
  airBass(o, c) { const s = c.soft; c.soft = true; MOVES.airGuitar(o, c); c.soft = s; o.R_y -= 0.04; o.L_x += 0.03; o.py -= 0.014 * dn(c.b); o.hx += 4 * dn(c.b); },

  /** the song ends: arms drop, a small bow to the room */
  bow(o, c) {
    const k = clamp(1 - c.left / 3.2, 0, 1), b = sm((k - 0.15) / 0.35) * (1 - sm((k - 0.72) / 0.28)), [a] = side(c.m);
    MOVES.nod(o, c); for (const q in o) if (q[1] !== '_') o[q] *= 1 - b * 0.8;
    o.prx += 13 * b; o.pz -= 0.055 * b; o.s1x += 14 * b; o.s2x += 10 * b; o.nx += 5 * b; o.hx += 6 * b; hand(o, a, b, -0.16, -0.27, 0.215, 0.25, 0, 0, -1, -1, 0, 0, 0.1);
  },
};

/** what fits where: [move, weight]. A `cap:` entry is a recorded full-body dance. */
export const FEEL = {
  hiphop: { low: ['nod', 'thighTap', 'snap', 'hips'], mid: ['groove', 'shoulders', 'groove', 'snap', 'point'], high: ['shoulders', 'pump', 'pushIt', 'point', 'raise', 'stepTouch'], sing: ['rap', 'rap', 'groove', 'point', 'shoulders'] },
  rock: { low: ['nod', 'thighTap', 'airGuitar'], mid: ['airGuitar', 'groove', 'airDrums', 'airGuitar', 'nod'], high: ['airGuitar', 'airDrums', 'pump', 'airGuitar', 'raise'], sing: ['sing', 'airGuitar', 'groove', 'airDrums'] },
  dance: { low: ['nod', 'snap', 'hips', 'thighTap'], mid: ['stepTouch', 'groove', 'clap', 'snap'], high: ['raise', 'stepTouch', 'pump', 'pushIt', 'clap', 'wave'], sing: ['stepTouch', 'sing', 'groove', 'point', 'clap'] },
  chill: { low: ['hips', 'nod', 'thighTap'], mid: ['hips', 'snap', 'groove', 'airKeys', 'nod'], high: ['groove', 'stepTouch', 'snap', 'wave'], sing: ['sing', 'heart', 'hips', 'snap'] },
  reggae: { low: ['nod', 'hips', 'skank'], mid: ['skank', 'hips', 'groove', 'skank'], high: ['skank', 'stepTouch', 'wave', 'skank'], sing: ['skank', 'sing', 'hips'] },
  ballad: { low: ['hips', 'nod'], mid: ['hips', 'wave', 'heart', 'airKeys'], high: ['wave', 'heart', 'sing'], sing: ['heart', 'sing', 'hips', 'wave'] },
};
const LEAD = { guitar: 'airGuitar', drums: 'airDrums', piano: 'airKeys', synth: 'airKeys', horns: 'airHorn', bass: 'airBass' };
export function feelOf(style, cueStyle, slow) {
  const s = cueStyle || '';
  if (/reggae/.test(s)) return 'reggae'; if (/rock|metal|country/.test(s)) return 'rock'; if (/hiphop/.test(s)) return 'hiphop'; if (/ballad/.test(s)) return 'ballad';
  if (/pop|electronic|funk/.test(s)) return 'dance'; if (/jazz|chill/.test(s)) return 'chill';
  if (style === 'guitar') return 'rock'; if (style === 'chill' && slow) return 'chill';
  return FEEL[style] ? style : 'dance';
}

/** Candidate moves for this moment of the song (pure: the tests read it) */
export function candidates(N, feel, soft) {
  const F = FEEL[feel] || FEEL.dance, k = N.kind;
  if (k === 'outro') return N.left < 3.4 ? ['bow'] : ['nod', 'hips', 'snap'];
  if (N.lead && LEAD[N.lead] && !(N.sing && N.lead !== 'guitar')) return [LEAD[N.lead]];
  if (k === 'solo') return [feel === 'rock' || feel === 'ballad' ? 'airGuitar' : feel === 'hiphop' ? 'shoulders' : 'airKeys'];
  if (k === 'intro' || k === 'build') return N.build > 0.75 && N.energy > 0.45 ? ['thighTap', 'snap', 'clap', 'shoulders'] : ['nod', 'thighTap', 'nod', 'snap'];
  if (k === 'breakdown') return ['nod', 'hips', 'snap'];
  if (k === 'hook') return N.energy > 0.35 ? F.high.concat(N.sing ? ['point'] : []) : F.mid;
  if (k === 'bridge') return N.sing ? F.sing.concat(F.low) : F.low;
  if (N.sing) return N.energy > 0.7 ? F.sing.concat(F.mid) : F.sing;
  if (soft) return N.energy > 0.6 ? F.mid.concat(F.high) : F.low.concat(F.mid);
  return N.energy > 0.68 ? F.high : N.energy > 0.3 ? F.mid : F.low;
}

/** parts of a song that no big dance belongs in */
const QUIET = new Set(['intro', 'build', 'breakdown', 'solo', 'outro']);

export class Choreo {
  constructor() {
    this.a = makePose(); this.b = makePose(); this.t = makePose(); this.p = makePose(); this.t2 = makePose(); this.pw = 0; this.out = new PoseSpring();
    this.cur = null; this.prev = null; this.x = 1; this.recent = []; this.danced = []; this.under = ''; this.underTill = 0; this.until = -1; this.key = ''; this.forced = ''; this.time = 0; this.seed = Math.random() * 10; this.n = 0;
    this.c = { b: 0, m: 1, a: 1, e: 0.5, build: 0, w1: 0, w2: 0, v1: 0, v2: 0, seed: 0, pb: 0, word: 0, amp: 0, slow: false, fast: false, soft: false, solo: false, lead: '', hit: 0, left: 1e9, bt: 0, spb: 0.5, pair: null };
    // what the hands touch (contact.js): the move now, the one before it
    const pr = () => ({ s: null, w: 0, in: 0.24, open: [0, 0], lag: [0, 0], m: 0, up: 0, tilt: 0, cross: 0, out: 0, on: [0, 1].map(() => ({ s: null, w: 0, d: [0, 0, 0], in: 0.24, out: 0.3 })) }); this.pairs = [pr(), pr()]; this.touch = { hands: [null, null], pair: null };
  }
  /** name of the recorded dance the current move wants, or '' */
  get capture() { return this.under && this.pw > 0.02 ? this.under : this.cur && this.cur.name.startsWith('cap:') ? this.cur.name.slice(4) : ''; }
  get move() { return this.pw > 0.5 ? 'perform' : this.cur ? this.cur.name : ''; }
  /** hold one move; 'g:<gesture>' holds one of the performer's gestures (perf: set by music-dance.js) */
  force(name) { if (this.perf && this.perf.hold(String(name).startsWith('g:') ? name.slice(2) : '')) { this.forced = ''; return true; } this.forced = MOVES[name] || String(name).startsWith('cap:') ? name : ''; this.until = -1; this.key = ''; return !!this.forced; }

  /** a recorded dance out of [name, weight], the longer ago he did it the likelier; '' = none fits */
  recorded(list, last) {
    const w = list.map(([n, v]) => { const i = this.danced.lastIndexOf(n), ago = i < 0 ? 5 : this.danced.length - 1 - i; return n === last && list.length > 1 ? 0 : v * (0.06 + ago * ago); });
    let r = Math.random() * w.reduce((a, b) => a + b, 0); for (let i = 0; i < list.length; i++) { r -= w[i]; if (r < 0) return list[i][0]; }
    return list.length ? list[list.length - 1][0] : '';
  }

  pick(N, feel, soft, canCapture, dances) {
    if (this.forced && !(this.forced.startsWith('cap:') && !canCapture(this.forced.slice(4)))) return this.forced;
    // most of the time a real dancer's moves; between them his own: hands up, claps, pointing, the instruments of the song
    if (dances && !N.lead && !QUIET.has(N.kind)) {
      const list = dances(false).filter(([n]) => canCapture(n));
      if (this.under && list.some(([n]) => n === this.under)) return 'cap:' + this.under;      // the words stop, the body goes on dancing
      if (list.length && Math.random() < 0.7) return 'cap:' + this.recorded(list, this.danced[this.danced.length - 1]);
    }
    let list = candidates(N, feel, soft).filter((m) => (m.startsWith('cap:') ? canCapture(m.slice(4)) && !this.recent.slice(-3).some((r) => r.startsWith('cap:')) : MOVES[m]));
    if (!list.length) list = ['groove'];
    // the longer ago he did it, the likelier
    let sum = 0; const w = list.map((m) => { const i = this.recent.lastIndexOf(m), ago = i < 0 ? 6 : this.recent.length - 1 - i, v = list.length > 1 ? Math.pow(ago, 1.6) + 0.02 : 1; sum += v; return v; });
    let r = Math.random() * sum; for (let i = 0; i < list.length; i++) { r -= w[i]; if (r <= 0) return list[i]; }
    return list[list.length - 1];
  }

  _danced(n) { this.danced.push(n); if (this.danced.length > 6) this.danced.shift(); }

  /** N: SongContext.now;  s: { feel, slow, soft, word, amp, canCapture(name), perf: Performer or none,
   *  dances(under) -> [name, weight] of the recorded dances that fit, capBeats(name) = its length in song beats, capW: how much of him is one }.  Returns the eased Pose. */
  step(dt, N, s) {
    this.time += dt;
    // nobody dances double time: fast songs are danced at half, very slow ones at double
    // (the switch has slack on both sides: a tempo that hovers around the limit must not flip him back and forth)
    let f = this.f || 1; f = f === 0.5 ? (N.tempo < 128 ? 1 : 0.5) : f === 2 ? (N.tempo > 70 ? 1 : 2) : N.tempo > 138 ? 0.5 : N.tempo < 62 ? 2 : 1;
    if (this.f && f !== this.f) { const nb = (N.beat - N.down) * f; this.until = this.cur ? nb + Math.max(0, this.until - this.lastB) * f / this.f : -1; this.xb = nb - this.x * 1.5; if (this.cur) this.cur.b0 = nb; this.lastB = nb; }
    this.f = f;
    const b = (N.beat - N.down) * f, key = N.kind + N.section + '|' + N.lead + (N.left < 3.4 ? '|end' : '');
    const newKey = key !== this.key, beatEdge = Math.floor(b) !== Math.floor(this.lastB === undefined ? b - 1 : this.lastB), jump = this.lastB !== undefined && (b < this.lastB - 2 || b > this.lastB + 4);
    this.lastB = b;
    const held = this.time - (this.since || 0) > 2.4 || N.left < 3.4 || !!this.forced;      // a person finishes what he started
    const perf = this.forced ? null : s.perf, room = perf ? perf.room(N.sec) : 99, can = (n) => !!s.canCapture && s.canCapture(n), start = (n) => room > 6 && can(n);      // a recorded dance needs time before the next words
    const lost = !!this.cur && this.cur.name.startsWith('cap:') && (room < 0.8 || !can(this.cur.name.slice(4)));      // the recording cannot play (any more)
    const pw = this.pw = perf ? perf.w : 0; if (pw >= 0.999) { this.cur = this.prev = null; this.x = 1; this.key = ''; }      // the song's words have all of him; when they stop he starts something new
    if (pw < 0.999 && (!this.cur || jump || lost || (held && beatEdge && (newKey || b >= this.until)))) {
      this.since = this.time;
      const name = this.pick(N, s.feel, s.soft, start, s.dances); this.key = key;
      const long = LEAD[N.lead] === name || name.startsWith('cap:'), bar = Math.floor(b / 4) * 4;
      this.until = bar + (long ? 16 : Math.random() < 0.3 ? 4 : 8) + (newKey ? 0 : 0); if (this.until <= b + 1.5) this.until += 4;
      if (name.startsWith('cap:') && s.capBeats) this.until = bar + s.capBeats(name.slice(4)) * f;      // to the end of the dance
      this.prev = this.cur; this.x = this.prev ? 0 : 1; this.xb = b; this.n++;
      const same = this.prev && this.prev.name === name;
      this.cur = { name, m: same ? -this.prev.m : (Math.random() < 0.5 ? 1 : -1), a: 0.85 + Math.random() * 0.3, v1: Math.random(), v2: Math.random(), seed: Math.random() * 10, b0: b };
      if (name === 'airGuitar' && same) this.cur.m = this.prev.m;
      if (CLAPS.has(name) && this.prev && CLAPS.has(this.prev.name)) { this.cur.m = this.prev.m; this.cur.seed = this.prev.seed; }      // who claps on goes on with the same hand
      this.recent.push(name); if (this.recent.length > 8) this.recent.shift(); if (name.startsWith('cap:')) this._danced(name.slice(4));
    }
    // while his hands perform the words, a recorded dance is the body under them
    if (pw <= 0.02 || !s.dances || N.lead) this.under = '';
    else if (!this.under || !can(this.under) || b >= this.underTill || jump) {
      const now = this.cur && this.cur.name.startsWith('cap:') ? this.cur.name.slice(4) : '', list = s.dances(true).filter(([n]) => can(n));
      this.under = !this.under && list.some(([n]) => n === now) ? now : this.recorded(list, this.under);
      if (this.under) { this.underTill = Math.floor(b / 4) * 4 + s.capBeats(this.under) * f * (list.length > 1 ? 1 : 4); this._danced(this.under); }
    }
    // the change-over takes about a beat and a half
    if (this.x < 1) this.x = clamp((b - this.xb) / 1.5, 0, 1); if (this.x >= 1) this.prev = null;
    const c = this.c; c.b = b; c.build = N.build; c.word = s.word || 0; c.amp = s.amp || 0; c.slow = !!s.slow || N.tempo * f < 78; c.fast = N.tempo * f > 118; c.soft = !!s.soft; c.lead = N.lead; c.solo = N.kind === 'solo' || (N.lead === 'guitar' && !N.sing && N.energy > 0.6 && !s.soft); c.hit = N.hit; c.left = N.left;
    c.e += (N.energy - c.e) * Math.min(1, dt * 3);
    c.spb = 60 / (N.tempo * f); c.bt = b - (s.ahead || 0) / c.spb;      // where the song is for the ear: what makes a sound lands on that
    const run = (o, q) => {
      zero(o); const fn = MOVES[q.name]; if (!fn) return o;
      // size follows the song and drifts a little; nobody repeats a movement exactly
      c.m = q.m; c.a = q.a * (0.72 + 0.5 * c.e) * (1 + 0.1 * wander(this.time * 1.3, q.seed)); c.v1 = q.v1; c.v2 = q.v2; c.seed = q.seed; c.pb = b - q.b0; c.w1 = wander(this.time, q.seed); c.w2 = wander(this.time * 0.8, q.seed + 5);
      c.b = b + 0.018 * wander(this.time * 2.1, q.seed + 2);
      c.pair = this.pairs[q === this.cur ? 0 : 1]; c.pair.w = c.pair.out = 0; c.pair.in = 0.24; c.pair.on[0].w = c.pair.on[1].w = 0;
      fn(o, c); return o;
    };
    c.cap = s.capW || 0;
    let t = this.a; if (this.cur) run(t, this.cur); else c.b = b;
    if (this.prev) { run(this.b, this.prev); t = mix(this.t, this.b, this.a, sm(this.x)); }
    if (pw > 0) { c.m = 1; c.a = 0.72 + 0.5 * c.e; c.w1 = wander(this.time, this.seed); c.w2 = wander(this.time * 0.8, this.seed + 5); c.b = b; perf.write(this.p, c, dt); t = this.cur ? mix(this.t2, t, this.p, pw) : this.p; }
    const now = this.x > 0.5 || !this.prev ? this.pairs[0] : this.pairs[1], T = this.touch; if (pw > 0.5) { T.hands[0] = perf.touch.hands[0]; T.hands[1] = perf.touch.hands[1]; T.pair = perf.touch.pair; } else { for (let i = 0; i < 2; i++) T.hands[i] = this.cur && now.on[i].w > 0.5 ? now.on[i] : null; T.pair = this.cur && now.w > 0.5 ? now : null; }
    // the whole body takes the big hits
    if (N.hit > 0.01) { t.py -= 0.022 * N.hit; t.nx += 5 * N.hit; t.s2x += 3 * N.hit; }
    return this.out.step(t, dt, 1, 1 + pw * 1.5);
  }
}

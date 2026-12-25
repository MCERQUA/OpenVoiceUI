/**
 * Pose: the character's procedural body language as plain numbers, so moves, gestures and idle life can be blended, eased and
 * tested without a renderer. Everything is relative to the animation clip that is playing (0 = leave the clip alone).
 *
 * Units: metres in the model's own space (he is 2 m tall, facing +z, his LEFT is +x) and degrees.
 *   px py pz        pelvis shift; the feet stay where they stand (body.js solves the legs)
 *   prx pry prz     pelvis tilt / turn / roll;  s1* lower spine, s2* chest, n* neck, h* head
 *   shl shr         shoulder lift
 *   flat clap       both hands opened flat;  0..1 how far the two palms have come together (contact.js lets them meet)
 *   per foot  L_ / R_:  sx sz  where the foot wants to stand (he takes a step to get there)
 *                       fx fz fl  direct offset + lift (a move that choreographs its own steps)
 *                       toe  toes up on a planted heel;  heel  heel up on planted toes;  fy  turn out
 *   per hand  L_ / R_:  w  0 = arm as in the clip, 1 = hand at (x y z) from the shoulder; x is OUTWARD for either hand
 *                       el  elbow out (0 tucked .. 1 raised);  nx ny nz  where the palm faces;  dx dy dz  where the fingers point
 *                       (0 0 0 = straight on from the forearm);  cu  finger curl (-0.4 open .. 1 fist);  pt  index finger pointing
 *                       ck rl  a finger snap: thumb and middle finger pressed together, and let go (grips.js); these two are not smoothed;  lo  the fingers loose and still (a hand that talks), whatever the recording underneath does with them
 *                       ct  counting while he talks: so many fingers up, 1..4 (grips.js)
 */
const BODY = ['px', 'py', 'pz', 'prx', 'pry', 'prz', 's1x', 's1y', 's1z', 's2x', 's2y', 's2z', 'nx', 'ny', 'nz', 'hx', 'hy', 'hz', 'shl', 'shr', 'flat', 'clap'];
const FOOT = ['sx', 'sz', 'fx', 'fz', 'fl', 'toe', 'heel', 'fy'];
const HAND = ['w', 'x', 'y', 'z', 'el', 'nx', 'ny', 'nz', 'dx', 'dy', 'dz', 'cu', 'pt', 'ck', 'rl', 'lo', 'ct'];

export const CHANNELS = BODY.slice();
for (const s of ['L_', 'R_']) { for (const f of FOOT) CHANNELS.push(s + f); for (const h of HAND) CHANNELS.push(s + h); }

export function makePose() { const o = {}; for (const k of CHANNELS) o[k] = 0; return o; }
export function zero(o) { for (let i = 0; i < CHANNELS.length; i++) o[CHANNELS[i]] = 0; return o; }
export function copy(o, a) { for (let i = 0; i < CHANNELS.length; i++) { const k = CHANNELS[i]; o[k] = a[k]; } return o; }

const HAND_GEO = HAND.filter((h) => h !== 'w');
/** o = a*(1-t) + b*t. A hand that one side does not use takes the other side's target, so it never travels through the shoulder. */
export function mix(o, a, b, t) {
  for (let i = 0; i < CHANNELS.length; i++) { const k = CHANNELS[i]; o[k] = a[k] + (b[k] - a[k]) * t; }
  for (const s of ['L_', 'R_']) {
    const wa = a[s + 'w'], wb = b[s + 'w'];
    if (wa < 0.02 && wb >= 0.02) for (const g of HAND_GEO) o[s + g] = b[s + g];
    else if (wb < 0.02 && wa >= 0.02) for (const g of HAND_GEO) o[s + g] = a[s + g];
  }
  return o;
}
/** o += a * w for the body and feet; hands: a's hand takes over by its own weight */
export function layer(o, a, w) {
  if (w <= 0) return o;
  for (const k of BODY) o[k] += a[k] * w;
  for (const s of ['L_', 'R_']) {
    for (const f of FOOT) o[s + f] += a[s + f] * w;
    const wa = a[s + 'w'] * w; if (wa <= 0.001) continue;
    const wo = o[s + 'w'], t = wo < 0.02 ? 1 : wa / (wa + wo * (1 - wa));
    for (const g of HAND_GEO) o[s + g] += (a[s + g] - o[s + g]) * t;
    o[s + 'w'] = wo + wa * (1 - wo);
  }
  return o;
}

/** shrink body and feet to k (hands keep their targets; their weight shrinks) */
export function fade(o, k) { for (const c of BODY) o[c] *= k; for (const s of ['L_', 'R_']) { for (const f of FOOT) o[s + f] *= k; o[s + 'w'] *= k; } return o; }

/** How quickly each part answers: hips first, then chest, then head and hands. That lag is what makes a movement look like it has weight. */
const OMEGA = {};
for (const k of CHANNELS) {
  let w = 20; if (k === 'clap') w = 46; if (k === 'flat') w = 26;
  if (/^(px|py|pz|pr)/.test(k)) w = 22; else if (/^s1/.test(k)) w = 19; else if (/^s2|^sh/.test(k)) w = 17; else if (/^n[xyz]$/.test(k)) w = 16; else if (/^h[xyz]$/.test(k)) w = 14;
  else if (/_(fx|fz|fl|toe|heel|fy)$/.test(k)) w = 34; else if (/_s[xz]$/.test(k)) w = 60; else if (/_(x|y|z)$/.test(k)) w = 19; else if (/_w$/.test(k)) w = 11; else if (/_(ck|rl)$/.test(k)) w = 400;
  OMEGA[k] = w;
}
const IS_HAND = CHANNELS.map((k) => /^[LR]_(w|x|y|z|el|n[xyz]|d[xyz]|cu|pt|ck|rl|lo|ct)$/.test(k));
/** Critically damped follow of every channel. */
export class PoseSpring {
  constructor() { this.x = makePose(); this.v = makePose(); }
  /** snap: how eagerly everything answers; hands: the same for the hands alone (a performer's hands must land on the word) */
  step(target, dt, snap, hands) {
    const X = this.x, V = this.v;
    // a hand that was at rest starts from its new target place instead of from the last one it held
    for (const s of ['L_', 'R_']) if (X[s + 'w'] < 0.02 && target[s + 'w'] > 0) for (const g of HAND_GEO) { X[s + g] = target[s + g]; V[s + g] = 0; }
      else if (target[s + 'w'] < 0.02) for (const g of HAND_GEO) target[s + g] = X[s + g];
    for (let i = 0; i < CHANNELS.length; i++) {
      const k = CHANNELS[i], w = OMEGA[k] * (IS_HAND[i] ? hands || snap || 1 : snap || 1) * (k === 'L_w' || k === 'R_w' ? 0.62 : 1),   // an arm is raised, it does not jump up
        y = X[k] - target[k], e = Math.exp(-w * dt), c = V[k] + w * y;
      X[k] = target[k] + (y + c * dt) * e; V[k] = (V[k] - w * c * dt) * e;
    }
    return X;
  }
}

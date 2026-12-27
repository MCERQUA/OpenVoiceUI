/**
 * Hands: the gesture vocabulary of a performer (rapper, singer), as poses. perform.js decides which one comes on which word;
 * here is only what each one looks like. Units as in pose.js (metres from the shoulder, x outward for either hand).
 *
 * HANDS[name] = {
 *   two    uses both hands (otherwise the other one stays with the delivery: counterweight, microphone ...)
 *   pre    [out, up, forward] where the hand winds up, seen from where it lands: that difference IS the stroke
 *   preB   the same for the other hand (default: as pre)
 *   drop   seconds the stroke takes (short = a hit, long = a sweep or a rise)
 *   pul    how the hand bounces on the following words while it holds the shape
 *   claps  how far each hand opens between claps: the word is the first one, the others fall on the beats while it is held
 *   hold   shortest time the shape must stay readable, s
 *   f(o, a, b, m, k, u, p)   writes the pose: a = the leading hand's prefix, b = the other, m = +1 when a is the left hand,
 *          k = size about 0.7..1.3, u = seconds since the hit (negative before it), p = 0..1 through the held word
 * }
 *   on     what the hand lands on: { a, b } = for the leading and the other hand
 *          { at      the place (contact.js ANCHORS);  far: the one on the other side
 *            part    what touches it (contact.js PARTS);  gap: cm in front of the surface;  off: cm along it [outward, up, out of the surface]
 *            f, p    where the fingers point and the palm faces, seen from that surface [outward, up, out of it] (p default: onto it)
 *            free    not touching it, only carried along with it
 *            level   1 = held upright, whatever the head does;  grip: the shape of the hand (grips.js);  el: elbow, 0 tucked .. 1 raised;
 *            lift    on his head: the way there and back stands off the surface, as it always does on the chest (contact.js LIFT) }
 *          `pre` and `pul` are then the way there and the bounce, seen from that place: it is reached exactly on the word
 *   way    (u) how far the hand goes back along `pre` while it is held
 *   pair   both hands on each other: { at, off, f, tilt, cross, grip }  cross: degrees between the hands, tilt: how far the lower palm looks up
 * Finger shapes go to fingers() below: the two finger channels of a Pose cannot count to two.
 */
const PI2 = Math.PI * 2;
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const sm = (u) => { u = clamp(u, 0, 1); return u * u * (3 - 2 * u); };
const osc = (u, hz) => Math.sin(u * PI2 * hz);

/** two hands in prayer: flat on each other from the heel of the hand to the fingertips, fingers up, thumbs towards the chest */
export const PRAY = { at: 'chest', off: [0, -5, 12], f: [0, 1, 0.7], tilt: 0, cross: 0, grip: 'press', heel: 18, on: [0, 5, 3.5], el: 0.1 };
/** hands stacked: flat, palms down, lying across each other in front of his stomach; the pile climbs from there */
export const STACK = { stack: true, at: 'belly', off: [0, -4, 15], f: [0.8, 0, 0.6], grip: 'flat', el: 0.4 };
const STEP = 0.46, GO = 0.34, STEPS = 5;      // (seconds from landing to landing when there is no beat, seconds a hand is on its way, landings: an odd number)
/** when landing n is: the first with the word, the second `first` seconds after it, every S seconds from there */
const landing = (n, first, S) => (n < 1 ? n * S : first + (n - 1) * S);
/** How long after the word (x = now, seconds after it) the second hand lands, so that it and all that follow fall on beats: bt = the beat now, spb = seconds per beat as he counts
 *  it (choreo.js: a fast song by every other beat). Never so soon that the first one is not seen lying there */
export const onBeat = (x, bt, spb) => x + (Math.ceil(bt + (GO + 0.1 - x) / spb - 1e-6) - bt) * spb;
/** The stack x seconds after the first hand landed: at every landing the lower hand has slid out and gone round and lies on top, still until the next one.
 *  h = the hand that lands first; first, S: see landing(). Writes r.lev (hands above the bottom) and r.aside (m beside the pile). */
export function stackAt(r, x, h, first = STEP, S = STEP) {
  const at = x <= 0 ? x / S : x < first ? x / first : 1 + (x - first) / S;      // counted in landings
  for (let i = 0; i < 2; i++) {
    const odd = i === h ? 0 : 1, n = Math.min(STEPS - 1 - odd, 2 * Math.ceil((at - odd) / 2 - 1e-6) + odd), last = n - 2, p = n < 0 ? 0 : clamp((x - (landing(n, first, S) - GO)) / GO, 0, 1);
    const from = last < 0 ? (odd ? 0 : 2.6) : last + 1, to = n < 0 ? from : n + 1, up = sm((p - 0.22) / 0.45), dn = sm((p - 0.72) / 0.28), top = to + 0.9;
    r.lev[i] = from < to ? from + (top - from) * up - (top - to) * dn : from + (to - from) * sm(p); r.aside[i] = 0.17 * (last < 0 && !odd ? 1 - sm(p / 0.85) : Math.pow(Math.sin(Math.PI * Math.min(1, p * 1.12)), 0.8) * (p * 1.12 < 1 ? 1 : 0));
  }
}
/** blasts in a bar of four: [beat, how long] */
const BLASTS = [[0, 0.2], [1, 0.2], [2, 1.2]];
/** how far the cord of the horn is pulled at beat b (0..1), spb = seconds per beat: a short jerk that is down on the beat (it starts early: the arm trails 50 ms behind), held as long as it blows */
export function blast(b, spb) { b = ((b + 0.5) % 4 + 4) % 4 - 0.5; let k = 0; for (const [at, len] of BLASTS) { const t = (b - at) * spb; k = Math.max(k, sm((t + 0.22) / 0.17) * (1 - sm((t - Math.max(0.08, len * spb)) / 0.24))); } return k; }

/** a clap: one hand is held out, palm a little up, the other strikes across it */
export const CLAP = { at: 'chest', off: [0, -5, 18], f: [0, 0.62, 0.78], tilt: 16, cross: 32, grip: 'flat', el: 0.25 };
/** How far a clapping hand is from the other one (share of its swing), x seconds after the clap (before it: negative), P seconds between claps, k = 0..1 how
 *  far it winds up this time. It speeds up into the clap, lies still for a blink and springs back at once; then it takes its time. */
export function clapOpen(x, P, k) {
  const c = Math.min(0.17, P * 0.3); if (x < 0) { const top = 1 + 0.35 * k * sm((x + c * 2.2) / (c * 1.2)), u = (x + c) / c; return u <= 0 ? top : top * (1 - Math.pow(u, 2.2)); }
  const r = x - 0.03; return r <= 0 ? 0 : 0.6 * (1 - Math.exp(-r / 0.045)) + 0.4 * sm(r / Math.max(0.1, P / 2 - 0.03));
}
/** the wrist trails behind the palm (deg): back on the way in, forward when it springs away; straight at the clap itself */
export function clapLag(x, P) { const c = Math.min(0.17, P * 0.3); if (x < 0) { const u = clamp((x + c) / c, 0, 1); return -15 * Math.sin(Math.PI * Math.pow(u, 0.7)); } const r = Math.max(0, x - 0.03) / 0.06; return 13 * r * Math.exp(1 - r); }
/** A finger snap, x seconds after the click: thumb and middle finger find each other, press, and on the beat the finger whips down onto the root of the
 *  thumb (50 ms); it stays there for a moment and the hand goes loose before the next one. P = seconds between two. Writes ck and rl of hand h. */
export function snapAt(o, h, x, P) {
  const q = Math.min(1, P / 0.75), rl = x < -0.05 ? 0 : x < 0 ? Math.pow((x + 0.05) / 0.05, 1.5) : 1 - sm((x - 0.13 * q) / (0.24 * q)), ck = x < 0 ? sm((x + 0.36 * q) / (0.2 * q)) : 0;
  o[h + 'ck'] = x < 0 ? ck * (1 - rl) : 0; o[h + 'rl'] = rl;
}

/** talking, shown with one hand: the open hand comes from his mouth outward in small beats, as words do, no two gaps alike. Seconds after the word -> share
 *  of the way back to the mouth */
const WORDS = [[0, 0], [0.31, 0.1], [0.52, 0.28], [0.97, 0], [1.21, 0.2], [1.62, 0.05]];
function outward(u) { if (u <= 0) return 0; let i = 0; while (i < WORDS.length - 1 && WORDS[i + 1][0] <= u) i++; const A = WORDS[i], B = WORDS[Math.min(i + 1, WORDS.length - 1)]; if (A === B) return A[1]; const p = (u - A[0]) / (B[0] - A[0]), go = clamp(1 - 0.13 / (B[0] - A[0]), 0.3, 0.9), top = 0.62; return p < go ? A[1] + (top - A[1]) * sm(p / go) : top + (B[1] - top) * Math.pow((p - go) / (1 - go), 1.6); }

/** shapes with a joint for joint twin in grips.js: five curls cannot say how two fingers stand to each other */
const EXACT = { horns: 'horns' };
/** the counting shapes: beside their open fingers the thumb lies across the palm (limbs.js turns it there). The sign says so itself; read off
 *  the finger joints it came out different after every dance, and flat hands took it for a count */
const THUMB_ACROSS = { two: 1, three: 1, four: 1 };
/** signs that show a number: every finger is really up or really down (grips.js `count`), whatever hand is underneath */
const NUMBER = { one: 1, two: 1, three: 1, four: 1 };
/** the thumb's way across and back, at most this share of it per second: it has further to travel than a finger bending, and in one or two
 *  frames it looked like a snap */
const THUMB_SPEED = 5;
/** curls: index, middle, ring, pinky, thumb (-0.35 stretched .. 1 closed) */
export const SHAPES = {
  flat: [0, 0, 0.02, 0.04, 0], open: [-0.2, -0.16, -0.14, -0.2, -0.3], loose: [0.25, 0.32, 0.38, 0.42, 0.2], fist: [1, 1, 1, 1, 1], one: [-0.3, 1, 1, 1, 0.8], two: [-0.25, -0.25, 1, 1, 0.9],
  three: [-0.25, -0.25, -0.2, 1, 0.9], four: [-0.2, -0.2, -0.2, -0.2, 1], horns: [-0.3, 1, 1, -0.3, 0.8], phone: [1, 1, 1, -0.3, -0.35], thumb: [1, 1, 1, 1, -0.45], gun: [-0.3, 1, 1, 1, -0.45],
  pinch: [0.62, 0.22, 0.12, 0.05, 0.7], vee: [-0.25, -0.25, 1, 1, 0.9],      // vee: the fingers of `two`, to the eyes, not a count
  cup: [0.45, 0.5, 0.55, 0.6, 0.35], claw: [0.3, 0.3, 0.3, 0.3, 0.1], zero: [0.62, 0.62, 0.62, 0.62, 0.75],
};

/** one hand of a pose; `sh` = finger shape. The Pose keeps the nearest thing its own channels can say (cu, pt). */
function H(o, h, x, y, z, el, nx, ny, nz, dx, dy, dz, sh) {
  o[h + 'w'] = 1; o[h + 'x'] = x; o[h + 'y'] = y; o[h + 'z'] = z; o[h + 'el'] = el; o[h + 'nx'] = nx; o[h + 'ny'] = ny; o[h + 'nz'] = nz; o[h + 'dx'] = dx; o[h + 'dy'] = dy; o[h + 'dz'] = dz;
  const c = SHAPES[sh]; o[h + 'pt'] = c[0] < 0 && c[1] > 0.5 ? 1 : 0; o[h + 'cu'] = o[h + 'pt'] ? 0.95 : (c[0] + c[1] + c[2] + c[3]) / 4; o[h + 'sh'] = sh; o[h + 'flut'] = 0;
}
const both = (o, x, y, z, el, nx, ny, nz, dx, dy, dz, sh) => { H(o, 'L_', x, y, z, el, nx, ny, nz, dx, dy, dz, sh); H(o, 'R_', x, y, z, el, nx, ny, nz, dx, dy, dz, sh); };
/** turn the chest and head towards the leading hand (deg) */
const turn = (o, m, s, h) => { o.s2y += s * m; o.hy += h * m; };
/** a point given across the body: x measured from the middle of the chest towards the leading side */
const mid = (x) => x - 0.215;

export const HANDS = {
  // ── who ──
  me: { pre: [0.13, 0.03, 0.12], pul: [0.05, 0.01, 0.06], hold: 0.4, on: { a: { at: 'breast', part: 'palm', gap: 0.2, off: [-3, 0, 0], f: [-0.95, 0.3, 0], grip: 'flat', el: 0.45 } }, f(o, a, b, m) { H(o, a, -0.135, -0.15, 0.25, 0.45, 0, 0, -1, -0.95, 0.3, 0, 'flat'); o.hx += 3; o.s2x -= 2; } },
  meThumb: { pre: [0.1, 0.06, 0.1], pul: [0.04, 0.03, 0.05], hold: 0.4, on: { a: { at: 'chest', part: 'thumbTip', gap: 0.2, off: [2.5, 2, 0], f: [-0.77, 0.1, 0.64], p: [-0.4, -1, 0.1], el: 0.6 } }, f(o, a, b, m) { H(o, a, 0, -0.15, 0.27, 0.65, 0.15, -1, 0.1, -0.6, 0.1, 0.8, 'thumb'); o.hx -= 3; o.hz += 3 * m; } },
  you: { pre: [0.05, 0.06, -0.24], pul: [0, 0.05, -0.05], hold: 0.45, drop: 0.12, f(o, a, b, m, k) { H(o, a, 0.04, -0.03, 0.4 + 0.05 * k, 0.55, -0.55, -0.75, 0, -0.12, 0.05, 1, 'one'); turn(o, -m, 7, 2); o.pz += 0.015; o.hx += 2; } },
  youPalm: { pre: [-0.08, -0.12, -0.16], pul: [0, 0.03, -0.04], hold: 0.45, drop: 0.16, f(o, a, b, m, k) { H(o, a, 0.09, -0.13, 0.42 + 0.03 * k, 0.25, 0, 0.95, 0.15, 0.05, 0.15, 1, 'open'); turn(o, -m, 5, 2); o.pz += 0.012; } },
  us: { pre: [0.3, 0.02, -0.06], pul: [0.05, 0.02, 0.03], hold: 0.5, drop: 0.24, f(o, a, b, m, k) { H(o, a, -0.13, -0.15, 0.25, 0.45, 0, 0.1, -1, -0.95, 0.25, 0.1, 'flat'); turn(o, m, -5, -4); o.hx += 2; } },
  sweep: { pre: [-0.36, 0.03, 0.1], pul: [0.05, 0.04, 0], hold: 0.55, drop: 0.26, f(o, a, b, m, k, u) { const e = sm(u / 0.7); H(o, a, 0.24 + 0.05 * e, -0.1 + 0.03 * k, 0.26 - 0.05 * e, 0.35, 0.15, 0.8, 0.55, 0.75, 0.15, 0.6, 'open'); turn(o, m, 9, 11); o.hz -= 2 * m; } },
  world: { two: true, pre: [-0.32, -0.02, 0.1], pul: [0.04, 0.05, 0], hold: 0.6, drop: 0.26, f(o, a, b, m, k, u) { const e = 0.04 * sm(u / 0.8); both(o, 0.25 * k + e, -0.06, 0.22, 0.35, 0.1, 0.7, 0.65, 0.8, 0.25, 0.45, 'open'); o.s2x -= 5; o.hx -= 5; o.shl += 3; o.shr += 3; } },
  pointOut: { pre: [-0.26, -0.03, 0.02], pul: [-0.05, 0.03, 0], hold: 0.45, drop: 0.16, f(o, a, b, m) { H(o, a, 0.31, 0.0, 0.24, 0.45, -0.2, -0.9, 0.2, 0.85, 0.12, 0.5, 'one'); turn(o, m, 7, 13); } },

  // ── where ──
  up: { pre: [0, -0.3, 0.08], pul: [0, -0.07, 0], hold: 0.5, drop: 0.17, f(o, a, b, m, k) { H(o, a, 0.19, 0.23 + 0.09 * k, 0.17, 0.55, 0, 0, 1, 0.08, 1, 0.05, 'one'); o.hx -= 8; o.hz += 3 * m; o[a === 'L_' ? 'shl' : 'shr'] += 6; o.s1z -= 2 * m; } },
  grow: { pre: [-0.06, -0.12, 0], pul: [0, 0.03, 0], hold: 0.7, drop: 0.3, soft: true, f(o, a, b, m, k, u, p) { H(o, a, 0.13, -0.24 + 0.27 * sm(p) * k, 0.33, 0.35, 0, 1, 0.1, -0.1, 0.15, 1, 'open'); o.hx -= 5 * p; o.s2x -= 3 * p; } },
  lift: { two: true, pre: [0, -0.13, 0.02], pul: [0, 0.03, 0], hold: 0.6, drop: 0.26, soft: true, f(o, a, b, m, k, u, p) { const y = -0.27 + 0.17 * sm(p) + 0.006 * osc(u, 7); both(o, -0.02, y, 0.35, 0.3, 0, 1, 0.1, -0.15, 0.1, 1, 'claw'); o.py -= 0.03 * (1 - p); o.s1x += 5 * (1 - p); o.hx += 3; o.shl += 4; o.shr += 4; } },
  stack: { two: true, pair: STACK, pre: [0, 0.14, 0], pul: [0, 0.09, 0], hold: 0.6, f(o, a, b, m, k, u, p) { const s = 0.07 + 0.12 * sm(p) * k; H(o, a, mid(0.02), -0.25 + s + 0.05, 0.32, 0.55, 0, -1, 0, -1, 0, 0.35, 'flat'); H(o, b, mid(0.02), -0.33 + s - 0.02, 0.34, 0.5, 0, -1, 0, -1, 0, 0.35, 'flat'); o.hx += 3; } },
  down: { pre: [0, 0.22, 0.02], pul: [0, 0.06, 0], hold: 0.45, f(o, a, b, m, k) { H(o, a, 0.11, -0.34, 0.27, 0.35, 0.2, 0, -1, 0, -1, 0.35, 'one'); o.hx += 9; o.py -= 0.02 * k; o.hz += 2 * m; } },
  press: { two: true, pre: [0, 0.15, 0], pul: [0, 0.03, 0], hold: 0.6, drop: 0.32, soft: true, f(o, a, b, m, k, u, p) { both(o, 0.09, -0.24 - 0.07 * sm(p), 0.34, 0.45, 0, -1, 0.1, 0, 0.12, 1, 'flat'); o.py -= 0.012; o.hx += 4; } },
  here: { two: true, pre: [0.02, 0.17, 0], pul: [0, 0.07, 0], hold: 0.45, f(o, a, b, m, k) { both(o, 0.02, -0.33, 0.31, 0.4, 0, 0.3, -1, -0.15, -1, 0.5, 'one'); o.hx += 5; o.py -= 0.022 * k; o.s2x += 3; } },
  back: { pre: [0.04, -0.12, 0.16], pul: [0.02, 0, 0.05], hold: 0.5, drop: 0.16, f(o, a, b, m) { H(o, a, 0.14, 0.04, 0.17, 0.6, -0.8, 0.49, -0.24, 0.1, 0.55, 0.8, 'thumb'); turn(o, m, 9, 15); o.hz -= 3 * m; } },
  away: { pre: [-0.38, -0.06, 0.1], pul: [-0.05, 0, 0.02], hold: 0.4, drop: 0.17, f(o, a, b, m) { H(o, a, 0.31, -0.03, 0.2, 0.5, -0.2, -0.75, 0.5, 0.85, 0.15, 0.35, 'open'); turn(o, m, 8, -7); } },
  come: { pre: [0.03, 0.03, 0.16], pul: [0, 0.03, 0.08], hold: 0.5, drop: 0.2, f(o, a, b, m, k, u) { const c = 0.5 + 0.5 * osc(u, 2.6); H(o, a, 0.05, -0.17, 0.33 + 0.04 * c, 0.3, 0, 1, -0.1, -0.1, 0.25, 1, c > 0.5 ? 'open' : 'cup'); o.hx -= 3; } },
  road: { two: true, pre: [0, -0.04, -0.2], pul: [0, 0.03, -0.05], hold: 0.55, drop: 0.24, f(o, a, b, m, k, u, p) { both(o, -0.09, -0.14 + 0.07 * p, 0.41, 0.3, -1, 0, 0, 0.02, 0.22, 1, 'flat'); o.s1x += 3; o.hx -= 2; } },

  // ── no and yes ──
  wag: { pre: [0.05, 0.06, -0.04], hold: 0.55, drop: 0.13, f(o, a, b, m, k, u) { const w = osc(u, 2.7) * Math.exp(-Math.max(0, u) * 0.8); H(o, a, 0.15 + 0.045 * w, -0.07, 0.36, 0.4, 0, 0, 1, 0.1 + 0.75 * w, 1, -0.75, 'one'); o.hy -= 9 * w * m; o.hz += 3 * m; } },
  cut: { two: true, pre: [-0.3, 0.03, 0.04], pul: [-0.22, 0, 0.02], hold: 0.45, drop: 0.13, f(o, a, b, m) { H(o, a, 0.2, -0.2, 0.31, 0.45, 0, -1, 0, 0.3, 0, 1, 'flat'); H(o, b, 0.2, -0.235, 0.29, 0.45, 0, -1, 0, 0.3, 0, 1, 'flat'); o.hx += 3; o.hy += 5 * m; } },
  stop: { pre: [0, 0.03, -0.2], pul: [0, 0, -0.06], hold: 0.5, drop: 0.11, f(o, a, b, m, k) { H(o, a, 0.14, -0.12, 0.41, 0.4, 0, 0, 1, 0.1, 1, -0.85, 'flat'); o.s2x -= 3; o.hx += 2; turn(o, -m, 4, 0); } },
  yes: { pre: [0.02, -0.13, -0.05], pul: [0, 0.04, 0], hold: 0.45, f(o, a, b, m, k, u) { H(o, a, 0.05, -0.11, 0.39, 0.35, 0, 0, -1, -1, 0.05, 0.25, 'thumb'); o.hx += 7 * Math.max(0, osc(u + 0.12, 2)) * Math.exp(-Math.max(0, u)); } },
  oath: { pre: [0.02, -0.18, 0.05], hold: 0.65, drop: 0.2, two: true, on: { b: { at: 'chest', part: 'palm', gap: 0.50, off: [1, 0, 0], f: [-0.95, 0.3, 0], grip: 'flat', el: 0.45 } }, f(o, a, b, m) { H(o, a, 0.21, 0.07, 0.2, 0.4, 0, 0, 1, 0.1, 1, -0.4, 'flat'); H(o, b, -0.14, -0.15, 0.255, 0.45, 0, 0, -1, -0.95, 0.3, 0, 'flat'); o.hx -= 2; } },
  shrug: { two: true, pre: [-0.04, -0.09, 0], hold: 0.5, drop: 0.18, soft: true, f(o, a, b, m, k) { both(o, 0.17, -0.22, 0.26, 0.2, 0, 1, 0.15, 0.7, 0.1, 0.6, 'open'); o.shl += 9 * k; o.shr += 9 * k; o.hz += 7 * m; } },

  // ── head: eyes, ears, mouth, mind ──
  think: { pre: [0.1, -0.12, 0.08], pul: [0.05, 0, 0.02], hold: 0.55, drop: 0.16, on: { a: { at: 'temple', part: 'indexTip', gap: 0.3, f: [0, 0.6, -0.8], p: [-0.2, -0.55, -0.75], grip: 'shh', el: 0.85 } }, f(o, a, b, m, k, u) { H(o, a, 0.255, 0.14, 0.15, 0.85, -0.75, -0.55, 0.2, -0.62, 0.8, 0.02, 'one'); o.hz += 5 * m; o.hx += 3; } },
  crazy: { pre: [0.08, -0.12, 0.08], hold: 0.6, drop: 0.18, on: { a: { at: 'temple', part: 'indexTip', free: true, gap: 5, off: [3, -0.4, -1.8], ring: 0.034, f: [-0.48, 0.47, -0.74], p: [-0.28, -0.87, -0.38], grip: 'shh', el: 0.75 } }, f(o, a, b, m, k, u) { const c = Math.cos(u * PI2 * 2.2), s = osc(u, 2.2); H(o, a, 0.29 + 0.035 * c, 0.19 + 0.04 * s, 0.17, 0.75, -0.6, -0.55, 0.4, -0.25, 0.95, 0.1, 'one'); o.hz -= m * 5 + 3 * osc(u, 1.1); } },
  listen: { pre: [0.12, -0.1, 0.05], pul: [0.03, 0, 0], hold: 0.6, drop: 0.2, on: { a: { at: 'ear', part: 'indexSide', gap: 0.5, off: [0, 0, 3], f: [0.05, 1, -0.4], p: [-0.8, 0, 0.4], grip: 'ear', el: 0.9 } }, f(o, a, b, m, k, u) { const e = sm((u - 0.5) / 0.45); H(o, a, 0.1, 0.2, 0.08, 0.9, -0.35, -0.1, 0.95, -0.2, 1, 0.05, 'cup'); o.hz += (6 + 4 * e) * m; turn(o, -m, 7, 14 + 3 * e); o.pz += 0.02 + 0.015 * e; o.s1x += 3 + 2.5 * e; o.s1z -= 2 * e * m; } },
  look: { pre: [0.12, -0.12, -0.03], pul: [0, 0.02, -0.05], hold: 0.5, drop: 0.2, on: { a: { at: 'eyes', part: 'middleTip', free: true, off: [10, -8.8, 9], f: [1.0, 1.7, 1.15], p: [-1.5, -0.64, -0.81], el: -0.15 } }, f(o, a, b, m) { H(o, a, 0.17, 0.02, 0.42, 0.7, -0.35, 0.1, -0.9, -0.75, 0.85, -0.55, 'vee'); o.hx += 2; o.pz += 0.015; } },
  hush: { pre: [0.1, -0.12, 0.05], hold: 0.6, drop: 0.24, soft: true, on: { a: { at: 'mouth', part: 'indexSide', gap: 1.6, off: [0, 1.6, 0], f: [0.05, 1, 0.15], p: [-1, 0, 0.8], level: 1, grip: 'shh', el: 0.5 } }, f(o, a, b, m) { H(o, a, mid(0.02), 0.09, 0.36, 0.3, -0.85, 0, -0.45, 0, 1, 0, 'one'); o.hx += 4; o.py -= 0.015; o.shl += 4; o.shr += 4; } },
  talk: { pre: [-0.09, 0.1, -0.08], hold: 0.6, drop: 0.2, on: { a: { at: 'mouth', part: 'palm', free: true, off: [18, -21, 17], f: [0.4, 0.12, 0.9], p: [-0.35, 0.92, 0.1], grip: 'loose', el: 0.45 } }, way: outward, f(o, a, b, m, k, u) { H(o, a, 0.03, -0.1, 0.42, 0.45, -0.35, 0.92, 0.1, 0.35, 0.12, 0.9, 'loose'); o.hy -= 4 * m; o.hx += 2; o.pz += 0.01; } },
  phone: { pre: [0.1, -0.16, 0.08], hold: 0.65, drop: 0.2, on: { a: { at: 'cheek', part: 'thumbTip', gap: 0.85, off: [-4.8, -0.3, 0], f: [-0.86, 0.33, -0.4], p: [0.65, -0.59, -0.48], grip: 'phone', el: 0.26 } }, f(o, a, b, m) { H(o, a, 0.16, 0.11, 0.19, 0.6, -1, 0, 0.1, -0.12, 0.72, 0.6, 'phone'); o.hz += 9 * m; turn(o, -m, 4, 17); } },
  mic: { two: true, pre: [0.06, -0.12, -0.03], pul: [0, -0.02, 0], hold: 0.6, drop: 0.18, on: { a: { at: 'mouth', part: 'fist', free: true, off: [2.7, -8.9, 6.7], f: [-0.82, 0.27, 0.5], p: [-0.67, -0.68, -0.3], grip: 'hold', el: 1.3 } }, f(o, a, b, m) { H(o, a, mid(0.06), -0.02, 0.4, 0.5, -0.85, 0, -0.5, -0.45, 0.6, 0.1, 'fist'); H(o, b, 0.2, -0.2, 0.27, 0.3, 0, 0.85, 0.4, 0.5, 0.2, 0.7, 'loose'); o.hx -= 5; o.hz -= 5 * m; o.s2x -= 3; } },
  sleep: { pre: [0.1, -0.14, 0.08], hold: 0.7, drop: 0.3, soft: true, on: { a: { at: 'cheek', part: 'palm', gap: 1.8, off: [0, 1, 0], f: [0.27, 0.8, 0.17], grip: 'flat', el: 0.15, lift: 1 } }, f(o, a, b, m) { H(o, a, 0.2, 0.15, 0.14, 0.5, -1, 0.1, 0, 0.25, 1, 0.1, 'flat'); o.hz -= 11 * m; o.hx += 5; turn(o, -m, 4, 12); o.s2z -= 2 * m; } },
  tapHead: { pre: [0.13, 0.02, 0.02], pul: [0.07, 0, 0], hold: 0.45, on: { a: { at: 'temple', part: 'middlePad', gap: 0.2, f: [-0.15, 0.95, -0.3], grip: 'ear', el: 0.6 } }, f(o, a, b, m) { H(o, a, 0.205, 0.17, 0.15, 0.6, -1, 0, 0, 0.35, 1, 0.05, 'flat'); o.hz -= 3 * m; } },
  frame: { two: true, pre: [0.12, -0.05, 0.03], pul: [0.05, 0, 0], hold: 0.55, drop: 0.15, f(o) { both(o, 0.19, 0.12, 0.25, 0.4, -1, 0, 0, 0.35, 1, 0, 'flat'); o.hx -= 2; } },

  // ── feelings ──
  heart: { two: true, pre: [0.12, 0.04, 0.1], pul: [0.02, 0.01, 0.04], hold: 0.7, drop: 0.24, soft: true, on: { a: { at: 'chest', part: 'palm', gap: 0.35, off: [1, 1.5, 0], f: [-0.93, 0.35, 0], grip: 'flat', el: 0.45 }, b: { at: 'chest', part: 'palm', gap: 0.35, off: [1, -8, 0], f: [-0.93, 0.35, 0], grip: 'flat', el: 0.4 } }, f(o, a, b, m, k, u, p) { H(o, a, -0.14, -0.14, 0.268, 0.45, 0, 0, -1, -0.95, 0.3, 0, 'flat'); H(o, b, -0.135, -0.185, 0.243, 0.42, 0, 0, -1, -0.95, 0.35, 0, 'flat'); o.hz += 5 * m; o.hx += 4 - 7 * p; o.s2x -= 3 * p; } },
  heartOne: { pre: [0.16, -0.02, 0.12], pul: [0.03, 0, 0.04], hold: 0.6, drop: 0.24, soft: true, on: { a: { at: 'chest', part: 'palm', gap: 0.62, off: [1, 0, 0], f: [-0.93, 0.35, 0], grip: 'flat', el: 0.45 } }, f(o, a, b, m, k, u, p) { H(o, a, -0.14, -0.14, 0.252, 0.45, 0, 0, -1, -0.95, 0.3, 0, 'flat'); o.hz += 5 * m; o.hx -= 4 * p; } },
  pray: { two: true, pre: [0.14, -0.05, 0.02], hold: 0.7, drop: 0.24, soft: true, pair: PRAY, f(o) { both(o, mid(0.02), -0.15, 0.31, 0.45, -1, 0, 0.1, 0.62, 1, -0.2, 'flat'); o.hx += 6; o.flat = 1; o.s2x += 3; } },
  cold: { two: true, pre: [0.24, 0, 0.08], hold: 0.8, drop: 0.26, f(o, a, b, m, k, u) { const s = 0.006 * osc(u, 8); H(o, a, mid(-0.08) + s, -0.1, 0.335, 0.8, -0.35, 0.1, -0.95, -0.75, 0.35, -0.95, 'flat'); H(o, b, mid(-0.07) - s, -0.17, 0.305, 0.8, -0.35, 0.1, -0.95, -0.75, 0.35, -0.95, 'flat'); o.shl += 9; o.shr += 9; o.hx += 5; o.s2x += 5; o.hz += 1.6 * osc(u, 8); } },
  flex: { two: true, pre: [0.06, -0.24, 0.1], pul: [0, -0.05, 0.02], hold: 0.6, drop: 0.15, f(o, a, b, m, k) { both(o, 0.27, 0.13, 0.1, 0.95, -0.9, 0, -0.35, -0.15, 1, 0, 'fist'); o.shl += 5; o.shr += 5; o.s2x -= 4; o.py -= 0.015; } },
  clench: { pre: [0.13, 0.1, 0.1], pul: [0, 0.07, 0.03], hold: 0.45, drop: 0.13, f(o, a, b, m, k, u) { H(o, a, 0.03, -0.14 + 0.004 * osc(u, 9), 0.29, 0.4, 0, 0, -1, -0.2, 1, 0.1, 'fist'); o.hx += 5; o.s2x += 3; o.hz -= 3 * m; } },

  clock: { two: true, pre: [0.05, 0.07, 0.02], pul: [0.02, 0.05, 0.01], hold: 0.6, drop: 0.14, f(o, a, b, m, k, u) { const t = Math.max(0, osc(u, 2.2)) * 0.03; H(o, b, mid(0.13), -0.17, 0.34, 0.6, 0.1, -0.95, -0.2, -1, 0, 0.1, 'loose'); H(o, a, mid(-0.03), -0.1 + t, 0.36, 0.6, -0.1, -0.75, -0.5, -0.75, -0.45, 0.1, 'one'); o.hx += 8; o.hz += 3 * m; } },

  // ── doing things ──
  poke: { pre: [0, 0.02, -0.15], pul: [0, 0.01, -0.09], hold: 0.35, drop: 0.09, f(o, a, b, m) { H(o, a, 0.06, -0.06, 0.45, 0.45, -0.2, -0.95, 0, -0.05, 0.02, 1, 'one'); turn(o, -m, 5, 0); o.hx += 3; } },
  type: { two: true, pre: [0, 0.07, 0], pul: [0, 0.02, 0], hold: 0.7, f(o, a, b, m, k, u) { const t = 0.016 * osc(u, 5.5); H(o, a, -0.07, -0.2 + t, 0.35, 0.45, 0, -1, 0, -0.1, 0.05, 1, 'claw'); H(o, b, -0.07, -0.2 - t, 0.35, 0.45, 0, -1, 0, -0.1, 0.05, 1, 'claw'); o[a + 'flut'] = o[b + 'flut'] = 1; o.hx += 7; o.s2x += 3; } },
  write: { two: true, pre: [0.08, 0.08, 0], hold: 0.65, f(o, a, b, m, k, u) { H(o, b, mid(0.02), -0.25, 0.32, 0.3, 0, 1, -0.1, -0.7, 0, 0.7, 'flat'); H(o, a, mid(-0.03) + 0.045 * osc(u, 2.4), -0.17 + 0.01 * osc(u, 4.8), 0.35, 0.55, -0.3, -0.9, 0, -0.35, -0.45, 0.8, 'pinch'); o.hx += 8; o.hz += 3 * m; } },
  read: { two: true, pre: [0, -0.07, 0], hold: 0.7, drop: 0.22, soft: true, f(o, a, b, m) { both(o, -0.13, -0.17, 0.35, 0.3, -0.25, 0.95, -0.2, 0.12, 0.45, 0.9, 'flat'); o.hx += 9; o.nx += 3; } },
  money: { two: true, pre: [0, 0.03, -0.05], hold: 0.75, f(o, a, b, m, k, u) { const s = osc(u, 2.6), c = 0.5 + 0.5 * s; H(o, b, mid(0.05), -0.2, 0.31, 0.3, 0, 1, 0.05, -0.35, 0.05, 0.95, 'flat'); H(o, a, mid(0.04) + 0.05 * c, -0.13 + 0.02 * c, 0.31 + 0.1 * c, 0.5, 0, -1, 0.1, -0.35, 0.05, 0.95, 'flat'); o.hx += 4; o.hz += 3 * m; } },
  /** "push it": two hip pops with the elbows pulled in, on the word and right after it, a little turned so that they can be seen */
  pushIt: { two: true, pre: [0.02, 0.05, 0.13], pul: [0, 0, 0.03], hold: 0.75, drop: 0.12, f(o, a, b, m, k, u) {
    const pop = (t) => Math.exp(-(((u - t) / 0.1) ** 2)), d = Math.max(pop(0.03), pop(0.4)), back = Math.max(pop(-0.18), pop(0.215)), T = 34 * sm((u + 0.4) / 0.4), S = Math.sin(T * Math.PI / 180) * m, C = Math.cos(T * Math.PI / 180);
    const go = (0.12 * d - 0.06 * back) * k, tilt = (6 * back - 13 * d) * k, bend = (9 * d - 3 * back) * k; both(o, 0.12, -0.29, 0.22, 0.3, -0.9, 0.1, 0, 0, 0.1, 1, 'fist');
    o.pry += T * m; o.hy -= T * 0.7 * m; o.py -= 0.03; o.px += go * S; o.pz += go * C; o.prx += tilt * C; o.prz -= tilt * S; o.s1x += bend * C; o.s1z -= bend * S; o.s2x += 4 * d * k; o.hx += 4 * d; } },
  push: { two: true, pre: [0.02, -0.03, -0.24], pul: [0, 0, -0.08], hold: 0.5, drop: 0.12, f(o, a, b, m, k) { both(o, 0.03, -0.08, 0.43, 0.5, 0, 0, 1, 0.1, 1, -0.85, 'flat'); o.pz += 0.035 * k; o.s1x += 4; o.hx += 1; } },
  launch: { pre: [-0.13, -0.4, 0.0], pul: [0, -0.05, -0.02], hold: 0.55, drop: 0.19, f(o, a, b, m, k) { H(o, a, 0.2, 0.17 + 0.05 * k, 0.33, 0.4, -0.75, -0.3, 0.2, 0.25, 0.75, 0.65, 'flat'); o.hx -= 7; turn(o, m, 4, 6); o.s1z -= 3 * m; o[a === 'L_' ? 'shl' : 'shr'] += 5; } },
  burst: { two: true, pre: [-0.33, -0.3, 0.05], pul: [-0.03, -0.05, 0], hold: 0.65, drop: 0.19, f(o, a, b, m, k, u) { const e = 0.03 * sm(u / 0.6); both(o, 0.24 + e, 0.13 + 0.06 * k, 0.23, 0.45, 0.15, 0.1, 1, 0.55, 0.85, 0.15, 'open'); o.hx -= 7; o.s2x -= 5; o.shl += 6; o.shr += 6; } },
  stamp: { two: true, pre: [0, 0.18, 0], preB: [0, -0.02, 0], pul: [0, 0.1, 0], hold: 0.4, f(o, a, b, m, k) { H(o, b, mid(0.0), -0.26, 0.32, 0.35, 0, 1, 0, -0.75, 0, 0.7, 'flat'); H(o, a, mid(0.02), -0.17, 0.33, 0.55, -0.2, -0.3, -0.9, -0.85, 0, 0.55, 'fist'); o.hx += 6; o.s2x += 4; o.py -= 0.014 * k; } },
  hammerBeat: { pre: [0.03, 0.2, -0.1], pul: [0.01, 0.13, -0.06], hold: 0.4, f(o, a, b, m, k) { H(o, a, 0.05, -0.2, 0.38, 0.4, -0.9, 0, -0.2, 0, 0.3, 1, 'fist'); o.hx += 5; o.s2x += 4; o.py -= 0.014 * k; } },
  punch: { pre: [0.06, 0, -0.28], pul: [0.02, 0, -0.12], hold: 0.4, drop: 0.1, f(o, a, b, m, k) { H(o, a, -0.02, -0.07, 0.47, 0.6, 0, -1, 0, -0.1, 0, 1, 'fist'); turn(o, -m, 10, 0); o.pz += 0.02; o.hx += 3; } },
  break: { two: true, pre: [-0.13, 0.05, 0], hold: 0.5, drop: 0.13, f(o, a, b, m) { both(o, 0.05, -0.2, 0.34, 0.5, -0.3, -0.8, -0.2, -0.2, 0.55, 0.8, 'fist'); o.hx += 5; o.s2x += 4; o.shl += 3; o.shr += 3; } },
  grab: { pre: [0.12, 0.07, 0.16], pul: [0.02, 0.04, 0.05], hold: 0.45, drop: 0.13, f(o, a, b, m) { H(o, a, 0.02, -0.17, 0.27, 0.45, -0.4, 0.1, -0.85, -0.45, 0.5, 0.8, 'fist'); turn(o, m, 5, 0); o.hx += 2; } },
  give: { two: true, pre: [-0.04, -0.06, -0.17], pul: [0, 0.03, -0.03], hold: 0.5, drop: 0.2, f(o, a, b, m) { both(o, 0.0, -0.2, 0.42, 0.25, 0, 1, 0.1, 0.05, 0.1, 1, 'open'); o.s1x += 3; o.pz += 0.015; } },
  palms: { two: true, pre: [0, -0.12, 0.03], pul: [0, 0.03, 0], hold: 0.55, drop: 0.18, f(o) { both(o, 0.08, -0.12, 0.36, 0.3, -0.2, 0.55, -0.8, 0.05, 0.9, 0.4, 'open'); o.hx += 5; } },
  drive: { two: true, pre: [0, 0.05, -0.03], hold: 0.8, f(o, a, b, m, k, u) { const th = 0.55 * osc(u, 0.75), r = 0.15, c = Math.cos(th) * r, s = Math.sin(th) * r; H(o, 'L_', mid(c), -0.17 + s, 0.4, 0.4, -0.5, -0.5, -0.5, -0.3, 0.5, 0.9, 'fist'); H(o, 'R_', mid(c), -0.17 - s, 0.4, 0.4, -0.5, -0.5, -0.5, -0.3, 0.5, 0.9, 'fist'); o.s2z -= 5 * osc(u, 0.75); o.hz -= 4 * osc(u, 0.75); o.s2x -= 2; } },
  run: { two: true, pre: [0, 0.06, -0.05], pul: [0, 0, 0], hold: 0.6, f(o, a, b, m, k, u) { const s = osc(u + 0.09, 2.1); H(o, a, -0.02, -0.2 + 0.09 * s, 0.24 + 0.09 * s, 0.35, -1, 0, -0.1, -0.1, 0.35, 1, 'fist'); H(o, b, -0.02, -0.2 - 0.09 * s, 0.24 - 0.09 * s, 0.35, -1, 0, -0.1, -0.1, 0.35, 1, 'fist'); turn(o, -m, 7 * s, 0); o.s1x += 5; o.py -= 0.012 * Math.abs(s); } },
  roll: { two: true, pre: [0, 0.04, -0.03], hold: 0.7, f(o, a, b, m, k, u) { const t = u * PI2 * 1.7, c = Math.cos(t) * 0.062, s = Math.sin(t) * 0.062; H(o, a, mid(-0.01), -0.17 + c, 0.32 + s, 0.55, -0.1, -0.3, -1, -1, 0, 0.12, 'loose'); H(o, b, mid(-0.01), -0.17 - c, 0.32 - s, 0.55, -0.1, -0.3, -1, -1, 0, 0.12, 'loose'); o.hz += 3 * m; } },
  flip: { pre: [-0.05, 0.03, 0], pul: [0.02, 0.03, 0], hold: 0.45, drop: 0.16, f(o, a, b, m, k, u) { const e = sm((u + 0.16) / 0.2), t = Math.PI * e; H(o, a, 0.12 + 0.05 * e, -0.16, 0.37, 0.4, 0.55 * Math.sin(t), -Math.cos(t), 0.1, 0.1, 0.1, 1, 'open'); turn(o, m, 4, 3); } },
  slice: { pre: [-0.34, 0.02, 0.05], pul: [-0.09, 0, 0.02], hold: 0.4, drop: 0.12, f(o, a, b, m) { H(o, a, 0.24, -0.13, 0.29, 0.55, 0, -1, 0.05, 0.45, 0, 0.9, 'flat'); turn(o, m, 7, -3); } },
  line: { two: true, pre: [-0.26, 0, 0.03], hold: 0.55, drop: 0.24, f(o) { both(o, 0.17, -0.12, 0.33, 0.5, -0.3, -0.35, 0.8, -0.35, 0.65, 0.7, 'pinch'); o.hx += 2; } },
  roof: { two: true, pre: [0.16, -0.08, 0], hold: 0.7, drop: 0.2, f(o) { both(o, mid(0.115), -0.14, 0.36, 0.5, -0.6, -0.8, 0, -0.78, 0.62, 0.05, 'flat'); o.hx -= 2; } },
  open: { two: true, pre: [-0.3, 0, 0.05], hold: 0.55, drop: 0.24, f(o, a, b, m, k, u) { const e = 0.04 * sm(u / 0.6); both(o, 0.2 + e, -0.1, 0.32, 0.45, 0.8, 0, 0.6, 0.1, 0.9, 0.35, 'flat'); o.s2x -= 3; o.hx -= 2; } },
  close: { two: true, pre: [0.24, 0, -0.02], hold: 0.5, drop: 0.18, f(o) { both(o, mid(0.045), -0.15, 0.35, 0.45, -1, 0, 0, 0.6, 0.6, 0.6, 'cup'); o.hx += 4; o.s2x += 2; } },
  small: { pre: [0.04, 0.05, -0.04], pul: [0, 0.03, 0], hold: 0.55, drop: 0.16, soft: true, f(o, a, b, m) { H(o, a, 0.09, -0.06, 0.39, 0.5, -0.55, -0.1, 0.8, -0.2, 1, -0.45, 'pinch'); o.hx += 4; o.pz += 0.015; o.hz += 4 * m; } },
  smooth: { pre: [-0.32, 0.02, 0.06], hold: 0.6, drop: 0.32, soft: true, f(o, a, b, m, k, u) { H(o, a, 0.23 + 0.04 * sm(u / 0.7), -0.16, 0.3, 0.45, 0, -1, 0.05, 0.4, 0, 0.9, 'flat'); turn(o, m, 6, 7); o.hz -= 3 * m; } },
  brush: { pre: [0.12, 0.05, 0.05], pul: [0.1, 0.02, 0.03], hold: 0.5, drop: 0.14, f(o, a, b, m) { H(o, a, mid(-0.11), -0.05, 0.265, 1, 0.1, -0.75, -0.65, -0.95, 0.05, -0.1, 'flat'); turn(o, -m, 5, 9); o.hx += 5; o[a === 'L_' ? 'shr' : 'shl'] += 5; } },
  snap: { pre: [-0.03, -0.07, 0], pul: [-0.02, -0.05, 0], hold: 0.35, drop: 0.1, snaps: true, f(o, a, b, m) { H(o, a, 0.14, -0.03, 0.3, 0.2, -0.2, 0, 1, 0.1, 1, -0.3, 'loose'); o.hz += 4 * m; o.hy += 5 * m; } },
  fire: { two: true, pre: [0, -0.1, 0], hold: 0.7, drop: 0.16, f(o, a, b, m, k, u, p) { const s = 0.03 * osc(u, 3.1); H(o, a, 0.04, -0.15 + 0.12 * p + s, 0.36, 0.35, 0, 0.35, -0.9, 0.05, 1, 0.3, 'open'); H(o, b, 0.04, -0.15 + 0.12 * p - s, 0.36, 0.35, 0, 0.35, -0.9, 0.05, 1, 0.3, 'open'); o[a + 'flut'] = o[b + 'flut'] = 1; o.hx -= 2; } },
  glow: { pre: [-0.05, -0.24, 0.08], pul: [0, -0.04, 0], hold: 0.55, drop: 0.18, f(o, a, b, m, k, u) { H(o, a, 0.21, 0.18 + 0.06 * k, 0.21, 0.45, 0, 0, 1, 0.12, 1, 0.05, u < -0.05 ? 'fist' : 'open'); o[a + 'flut'] = u > 0 ? 0.6 : 0; o.hx -= 6; o.hy += 5 * m; } },
  dark: { two: true, pre: [0.05, 0.24, 0.02], hold: 0.6, drop: 0.28, soft: true, f(o, a, b, m, k, u, p) { both(o, 0.12, -0.13 - 0.06 * p, 0.38, 0.55, 0, -0.55, 0.75, -0.3, 0.55, 0.75, 'flat'); o.hx += 6; o.py -= 0.012; } },
  rain: { two: true, pre: [0.02, 0.2, -0.02], hold: 0.7, drop: 0.3, soft: true, f(o, a, b, m, k, u, p) { both(o, 0.13, -0.05 - 0.2 * p, 0.34, 0.55, 0, -0.8, 0.5, 0, -0.35, 0.9, 'loose'); o['L_flut'] = o['R_flut'] = 1; o.hx += 2; } },
  wave: { pre: [-0.24, 0, 0.05], hold: 0.7, drop: 0.26, soft: true, f(o, a, b, m, k, u) { const s = osc(u, 1.2); H(o, a, 0.15 + 0.09 * sm(u), -0.12 + 0.045 * s, 0.33, 0.5, 0, -1, 0, 0.5, 0.5 * Math.cos(u * PI2 * 1.2), 0.8, 'flat'); o.hy += 7 * m; o.s2z -= 2 * s; } },
  drink: { pre: [0.06, -0.2, 0], hold: 0.8, drop: 0.26, soft: true, on: { a: { at: 'mouth', part: 'fist', free: true, tip: 42, off: [4.4, -4, 3.9], f: [-0.81, 0.33, 0.48], p: [-0.02, -0.41, -0.91], grip: 'glass', el: -0.2 } }, f(o, a, b, m, k, u, p) { const t = sm((u - 0.05) / 0.35); H(o, a, mid(0.13), 0.0 + 0.05 * t, 0.41, 0.6, -0.55, 0.1, -0.6, -0.75, 0.25 + 0.5 * t, 0.3, 'cup'); o.hx -= 9 * t; o.nx -= 4 * t; o.s2x -= 3 * t; } },
  twist: { pre: [0.02, 0.05, -0.08], hold: 0.6, f(o, a, b, m, k, u) { const t = 0.9 * osc(u, 1.8); H(o, a, 0.04, -0.14, 0.4, 0.4, -Math.cos(t), -Math.sin(t), 0, 0, 0.1, 1, 'fist'); o.s2z -= 2 * t * m; o.hx += 4; } },
  clap: { two: true, pre: [0.17, 0, 0], claps: 0.17, pair: CLAP, hold: 0.35, drop: 0.09, f(o, a, b, m) { H(o, a, mid(0.02), -0.08, 0.36, 0.45, -1, 0, 0.1, 0.6, 1, 0.1, 'flat'); H(o, b, mid(0.02), -0.1, 0.36, 0.45, -1, 0, 0.1, 0.6, 1, 0.1, 'flat'); o.hx += 3; o.flat = 1; } },
  strum: { two: true, pre: [0.03, 0.08, 0], pul: [0.02, 0.07, 0], hold: 0.6, f(o, a, b, m, k, u) { H(o, 'L_', 0.27, -0.2, 0.28, 0.25, -0.15, 0.55, -0.75, -0.25, 0.7, 0.45, 'cup'); H(o, 'R_', -0.13, -0.33 - 0.035 * osc(u, 2.4), 0.24, 0.42, 0.1, -0.1, -1, -1, -0.4, 0.15, 'loose'); o.hx += 5; o.hy += 10; o.pry -= 6; } },
  hello: { pre: [0.03, -0.24, 0.05], hold: 0.7, drop: 0.2, f(o, a, b, m, k, u) { const w = osc(u, 2); H(o, a, 0.2 + 0.035 * w, 0.14, 0.24, 0.4, 0, 0, 1, 0.3 * w + 0.1, 1, 0, 'open'); o.hz += 5 * m; o.hx -= 2; } },
  raise: { two: true, pre: [0.02, -0.26, 0.04], pul: [0, -0.1, 0], hold: 0.55, drop: 0.17, f(o, a, b, m, k) { both(o, 0.2, 0.17 + 0.09 * k, 0.2, 0.5, 0, 0.15, 1, 0.1, 1, 0.05, 'open'); o.hx -= 6; o.shl += 7; o.shr += 7; } },

  // ── counting ──
  one: { pre: [0.01, -0.12, 0], pul: [0, 0.05, 0], hold: 0.45, f(o, a, b, m) { H(o, a, 0.155, -0.04, 0.35, 0.4, 0, 0, 1, 0.12, 1, -0.75, 'one'); o.hx += 2; } },
  two: { pre: [0.01, -0.12, 0], pul: [0, 0.05, 0], hold: 0.5, f(o, a, b, m) { H(o, a, 0.155, -0.04, 0.35, 0.4, 0, 0, 1, 0.12, 1, -0.75, 'two'); o.hz += 3 * m; } },
  three: { pre: [0.01, -0.12, 0], pul: [0, 0.05, 0], hold: 0.55, f(o, a, b, m) { H(o, a, 0.155, -0.04, 0.35, 0.4, 0, 0, 1, 0.12, 1, -0.75, 'three'); o.hz += 3 * m; } },
  four: { pre: [0.01, -0.12, 0], pul: [0, 0.05, 0], hold: 0.55, f(o, a, b, m) { H(o, a, 0.155, -0.04, 0.35, 0.4, 0, 0, 1, 0.12, 1, -0.75, 'four'); } },
  five: { pre: [0.01, -0.12, 0], pul: [0, 0.05, 0], hold: 0.55, f(o, a, b, m) { H(o, a, 0.155, -0.04, 0.35, 0.4, 0, 0, 1, 0.12, 1, -0.75, 'open'); } },
  ten: { two: true, pre: [0.02, -0.14, 0], pul: [0, 0.05, 0], hold: 0.6, f(o) { both(o, 0.14, -0.05, 0.36, 0.4, 0, 0, 1, 0.12, 1, -0.75, 'open'); o.hx += 2; } },
  zero: { pre: [0.01, -0.12, 0], pul: [0, 0.05, 0], hold: 0.5, f(o, a, b, m) { H(o, a, 0.155, -0.04, 0.35, 0.4, -0.35, 0, 0.9, 0.05, 1, -0.7, 'zero'); } },
  count: { pre: [0.01, -0.12, 0], pul: [0, 0.05, 0], hold: 0.7, f(o, a, b, m, k, u) { H(o, a, 0.155, -0.04, 0.35, 0.4, 0, 0, 1, 0.12, 1, -0.75, u < 0.22 ? 'one' : u < 0.5 ? 'two' : 'three'); } },

  // ── delivery, rap: the hand talks with the syllables ──
  chop: { pre: [0.02, 0.17, -0.07], pul: [0, 0.09, -0.02], f(o, a, b, m, k) { H(o, a, 0.0, -0.18, 0.38, 0.35, -1, 0.05, 0, -0.08, 0.3, 1, 'flat'); o.hx += 3; turn(o, -m, 3, 0); } },
  pat: { pre: [0.02, 0.15, 0], pul: [0, 0.09, 0], f(o, a, b, m, k) { H(o, a, 0.09, -0.23, 0.37, 0.45, 0, -1, 0.05, -0.05, 0.1, 1, 'flat'); o.hx += 2; o.hz += 2 * m; } },
  jab: { pre: [0.03, 0.17, -0.07], pul: [0, 0.1, -0.03], f(o, a, b, m, k) { H(o, a, 0.06, -0.19, 0.4, 0.4, -0.35, -0.8, 0, -0.1, -0.3, 1, 'one'); o.hx += 4; turn(o, -m, 4, 0); } },
  okay: { pre: [0.02, 0.13, -0.05], pul: [0, 0.07, -0.02], f(o, a, b, m, k) { H(o, a, 0.05, -0.11, 0.38, 0.45, -0.45, -0.1, 0.85, -0.05, 1, -0.3, 'pinch'); o.hx += 3; o.hz += 3 * m; } },
  scoop: { pre: [-0.05, -0.15, 0], pul: [0, 0.06, 0], f(o, a, b, m, k) { H(o, a, 0.12, -0.16, 0.37, 0.35, 0, 1, 0.1, 0.1, 0.2, 1, 'open'); turn(o, m, 4, 4); } },
  across: { pre: [0.26, 0.1, -0.02], pul: [0.08, 0.05, 0], drop: 0.14, f(o, a, b, m, k) { H(o, a, -0.15, -0.2, 0.33, 0.5, -0.2, -0.6, -0.6, -0.8, -0.1, 0.6, 'flat'); turn(o, m, -7, -4); o.hx += 3; } },
  sideOut: { pre: [-0.32, 0.04, 0.05], pul: [-0.1, 0.02, 0.02], drop: 0.14, f(o, a, b, m, k) { H(o, a, 0.23, -0.15, 0.3, 0.5, -0.1, -0.85, 0.3, 0.45, 0.1, 0.9, 'flat'); turn(o, m, 7, 5); } },
  twoChop: { two: true, pre: [0.02, 0.16, -0.05], pul: [0, 0.09, -0.02], f(o, a, b, m, k) { both(o, 0.0, -0.2, 0.38, 0.38, -1, 0.05, 0, -0.05, 0.3, 1, 'flat'); o.hx += 4; o.s2x += 2; } },
  boxed: { two: true, pre: [0.05, 0.1, -0.12], pul: [0.03, 0.05, -0.05], f(o, a, b, m, k) { H(o, a, 0.03, -0.12, 0.38, 0.55, -0.5, -0.75, 0, -0.3, 0.1, 1, 'gun'); H(o, b, -0.02, -0.21, 0.31, 0.5, -0.5, -0.75, 0, -0.3, 0.1, 1, 'gun'); turn(o, -m, 6, 0); o.hx += 3; } },
  // ── crowd and hook ──
  hype: { two: true, pre: [0, -0.24, 0.02], pul: [0, -0.13, 0.02], drop: 0.15, f(o, a, b, m, k) { both(o, 0.19, 0.02 + 0.06 * k, 0.29, 0.45, 0, 0.95, 0.2, 0.45, 0.35, 0.7, 'open'); o.hx -= 5; o.shl += 5; o.shr += 5; } },
  bounceHigh: { pre: [0, 0.11, 0], pul: [0, 0.1, 0], f(o, a, b, m, k) { H(o, a, 0.2, 0.17 + 0.05 * k, 0.29, 0.5, -0.1, -0.85, 0.45, 0, 0.45, 0.9, 'flat'); o.hx += 3; o[a === 'L_' ? 'shl' : 'shr'] += 5; o.s1z -= 3 * m; } },
  fistUp: { pre: [-0.02, -0.26, 0.06], pul: [0, -0.1, 0.01], drop: 0.15, hold: 0.45, f(o, a, b, m, k) { H(o, a, 0.19, 0.22 + 0.09 * k, 0.19, 0.6, -0.5, 0, 0.8, 0.02, 1, 0.05, 'fist'); o.hx -= 4; o[a === 'L_' ? 'shl' : 'shr'] += 7; o.s1z -= 3 * m; } },
  crowdPoint: { two: true, pre: [0.03, 0.08, -0.2], pul: [0.01, 0.06, -0.05], drop: 0.12, f(o, a, b, m, k) { H(o, a, 0.12, -0.04, 0.42, 0.5, -0.4, -0.8, 0, 0.05, 0.12, 1, 'one'); H(o, b, 0.12, -0.12, 0.41, 0.5, -0.4, -0.8, 0, 0.05, 0.1, 1, 'one'); o.hx += 2; o.pz += 0.02; } },
  // ── delivery, singing ──
  offer: { pre: [-0.2, -0.12, 0.05], pul: [0.02, 0.025, 0], drop: 0.34, soft: true, f(o, a, b, m, k, u, p) { H(o, a, 0.2 + 0.05 * p, -0.15 + 0.07 * p * k, 0.31, 0.3, 0.1, 0.9, 0.35, 0.5, 0.2, 0.8, 'open'); turn(o, m, 6, 7); o.hx -= 3 * p; } },
  offerBoth: { two: true, pre: [-0.17, -0.11, 0.05], pul: [0.02, 0.025, 0], drop: 0.34, soft: true, f(o, a, b, m, k, u, p) { both(o, 0.17 + 0.07 * p, -0.17 + 0.09 * p * k, 0.31, 0.3, 0.05, 0.9, 0.35, 0.45, 0.2, 0.8, 'open'); o.hx -= 4 * p; o.s2x -= 3 * p; } },
  reach: { pre: [-0.05, -0.2, -0.16], pul: [0, 0.02, 0], drop: 0.36, soft: true, f(o, a, b, m, k, u, p) { H(o, a, 0.13 + 0.03 * p, -0.1 + 0.14 * p * k, 0.41 - 0.03 * p, 0.35, 0.05, 0.8, 0.5, 0.1, 0.45, 0.85, 'open'); turn(o, -m, 5, 0); o.hx -= 5 * p; o.pz += 0.02; } },
  reachHigh: { pre: [-0.03, -0.3, 0.06], drop: 0.36, soft: true, f(o, a, b, m, k, u, p) { H(o, a, 0.2 + 0.04 * p, 0.12 + 0.17 * p * k, 0.24, 0.45, 0, 0.25, 0.95, 0.2, 1, 0.1, 'open'); o.hx -= 9 * p; o.s2x -= 4 * p; o[a === 'L_' ? 'shl' : 'shr'] += 6 * p; o.hz += 3 * m; } },
  armsWide: { two: true, pre: [-0.3, -0.1, 0.08], drop: 0.34, soft: true, f(o, a, b, m, k, u, p) { both(o, 0.24 + 0.08 * p, -0.06 + 0.1 * p * k, 0.2, 0.35, 0.05, 0.55, 0.85, 0.8, 0.35, 0.35, 'open'); o.hx -= 8 * p; o.s2x -= 6 * p; o.shl += 4; o.shr += 4; } },
  pullDown: { pre: [0.13, 0.3, -0.04], pul: [0, 0.03, 0], drop: 0.22, f(o, a, b, m, k, u, p) { H(o, a, 0.04, -0.15 - 0.05 * p + 0.004 * osc(u, 9), 0.29, 0.45, 0, 0, -1, -0.15, 1, 0.1, 'fist'); o.hx += 4 - 8 * p; o.s2x += 4; o.py -= 0.02 * p; o.hz -= 4 * m; } },
  sideHand: { pre: [0.02, 0.1, 0.02], pul: [0, 0.035, 0], drop: 0.28, soft: true, f(o, a, b, m, k, u) { H(o, a, 0.1, -0.21, 0.35, 0.35, -0.6, 0.65, 0, -0.05, 0.15, 1, 'loose'); o.hz += 3 * m; turn(o, m, 3, 4); } },
  // ── rock and country ──
  horns: { pre: [0, -0.24, 0.05], pul: [0, -0.08, 0], drop: 0.15, hold: 0.55, f(o, a, b, m, k, u) { const s = u < 0 ? 0 : Math.sin(u * PI2 * 3.6) * Math.exp(-u * 1.8); H(o, a, 0.2 + 0.035 * s, 0.17 + 0.08 * k, 0.22, 0.5, 0.35 * s, 0, 1, 0.08 + 0.4 * s, 1, 0.05, 'horns'); o.hx += 4; o.hz += 4 * m; o[a === 'L_' ? 'shl' : 'shr'] += 5; } },
  slam: { pre: [0.05, 0.28, -0.06], pul: [0, 0.12, -0.02], drop: 0.12, f(o, a, b, m, k) { H(o, a, 0.04, -0.21, 0.35, 0.45, -0.85, 0, -0.35, -0.1, 0.35, 0.9, 'fist'); o.hx += 9; o.s2x += 6; o.py -= 0.025 * k; } },

  // ── between the words ──
  settle: { pre: [0, 0.02, 0], drop: 0.4, soft: true, two: true, f(o, a, b, m) { H(o, a, 0.0, -0.31, 0.27, 0.3, -0.8, 0.35, -0.3, -0.35, 0.05, 1, 'loose'); H(o, b, 0.06, -0.38, 0.17, 0.25, -1, -0.1, 0, -0.15, -0.2, 1, 'loose'); o.hx += 3; } },
  settleOpen: { pre: [0, 0.02, 0], drop: 0.45, soft: true, two: true, f(o, a, b, m) { H(o, a, 0.09, -0.35, 0.21, 0.25, -0.7, 0.5, 0, 0.1, -0.1, 1, 'loose'); H(o, b, 0.08, -0.37, 0.17, 0.22, -0.9, 0.2, 0, 0, -0.3, 1, 'loose'); o.hz += 3 * m; } },
};

/** what the other hand does during a one-handed gesture */
export const OFF = {
  counter(o, b, m, d) { H(o, b, 0.1, -0.33 + 0.035 * d, 0.2 + 0.05 * d, 0.3, -0.95, -0.15, 0, 0.1, 0.05, 1, 'loose'); },
  low(o, b, m, d) { H(o, b, 0.11, -0.42 + 0.02 * d, 0.1 + 0.02 * d, 0.25, -1, 0, 0, 0.1, -0.8, 0.6, 'loose'); },
  belt(o, b, m, d) { H(o, b, -0.04, -0.29 + 0.02 * d, 0.24, 0.45, -0.5, -0.1, -0.85, -0.85, 0.25, 0.2, 'loose'); },      // at the jacket button
  mic(o, b, m, d) { H(o, b, mid(0.055), -0.055 + 0.006 * d, 0.385, 0.42, -0.85, 0, -0.5, -0.45, 0.6, 0.1, 'fist'); },
  chest(o, b) { H(o, b, -0.15, -0.15, 0.250, 0.35, 0, 0, -1, -0.95, 0.3, 0, 'flat'); },
};

const X = { x: 1, y: 0, z: 0 };      // (three's setFromAxisAngle reads x y z)
const FINGERS = ['Index', 'Middle', 'Ring', 'Pinky'];
/** eased finger curls of both hands: [index, middle, ring, pinky, thumb] left, then right */
export class FingerLayer {
  constructor() { this.x = new Float32Array(10); this.across = [0, 0]; this.number = [0, 0]; this.exact = ['', '']; this.ew = [0, 0]; this.t = 0; }
  /** a, b: the two poses being blended (their hands carry the shape names), s: 0..1, w: how much of the hands is ours */
  step(dt, a, b, s, fresh) {
    this.t += dt; const e = 1 - Math.exp(-dt * 30), most = THUMB_SPEED * dt;
    for (let h = 0; h < 2; h++) {
      const k = h ? 'R_sh' : 'L_sh', f = h ? 'R_flut' : 'L_flut', A = SHAPES[a[k]] || SHAPES.loose, B = SHAPES[b[k]] || SHAPES.loose, fl = (a[f] || 0) * (1 - s) + (b[f] || 0) * s;
      const th = THUMB_ACROSS[b[k]] ? (THUMB_ACROSS[a[k]] || 0) * (1 - s) + s : 0, at = fresh ? 0 : this.across[h] + clamp((th - this.across[h]) * e, -most, most); this.across[h] = Math.abs(th - at) < 0.004 ? th : at;      // on the way to another sign it leaves at once, before the hands meet; fresh: nothing left over from last time
      const nr = (NUMBER[a[k]] || 0) * (1 - s) + (NUMBER[b[k]] || 0) * s; this.number[h] = fresh ? 0 : this.number[h] + clamp(nr - this.number[h], -most, most);
      const x = EXACT[b[k]] && s > 0 ? EXACT[b[k]] : EXACT[a[k]] || '', xw = !x ? 0 : (EXACT[a[k]] === x ? 1 - s : 0) + (EXACT[b[k]] === x ? s : 0); if (x && x !== this.exact[h] && this.ew[h] < 0.05) this.exact[h] = x;
      this.ew[h] = fresh ? 0 : this.ew[h] + clamp((this.exact[h] === x ? xw : 0) - this.ew[h], -most, most);
      for (let i = 0; i < 5; i++) { const i5 = h * 5 + i, to = A[i] + (B[i] - A[i]) * s + (fl > 0 && i < 4 ? fl * 0.28 * Math.sin(this.t * 31 + i * 1.9 + h) : 0); this.x[i5] += (to - this.x[i5]) * e; }
    }
  }
  /** after BodyLayer.apply(): turn its two-channel hand into the real shape. P = the pose that was applied, w = 0..1 */
  apply(body, P, w) {
    if (w <= 0.01) return; const B = body.rig.bones;
    for (let h = 0; h < 2; h++) {
      const k = h ? 'R_' : 'L_', s = h ? 'Right' : 'Left', W = sm(P[k + 'w']) * w; if (W <= 0.01) continue;
      const cu = P[k + 'cu'], pt = P[k + 'pt'];
      for (let i = 0; i < 4; i++) { const have = i === 0 ? cu * (1 - pt) - 0.35 * pt : Math.max(cu, pt * 0.95), d = (this.x[h * 5 + i] - have) * W; for (let j = 1; j <= 3; j++) body.local(B[s + 'Hand' + FINGERS[i] + j], X, d * (j === 1 ? 52 : 62)); }
      const d = (this.x[h * 5 + 4] - Math.max(cu, pt * 0.8)) * W; body.local(B[s + 'HandThumb2'], X, d * 26); body.local(B[s + 'HandThumb3'], X, d * 34);
      (body.rig.thumbAcross || (body.rig.thumbAcross = [0, 0]))[h] = this.across[h] * W;      // for limbs.js, which takes it this frame
      const o = (body.rig.shaped || (body.rig.shaped = [0, 1].map(() => ({ w: 0, out: 0, m: 0, ix: 0, pk: 0, exact: '', ew: 0, nr: 0, up: [0, 0, 0, 0] }))))[h], x = this.x, z = h * 5;      // for grips.js: how much of the hand is ours, whether its thumb is meant to stand out, and which fingers are closed
      o.nr = this.number[h] * W; for (let i = 0; i < 4; i++) o.up[i] = x[z + i];
      o.exact = this.ew[h] > 0.002 ? this.exact[h] : ''; o.ew = this.ew[h] * W; o.w = W; o.out = clamp((-0.08 - x[z + 4]) / 0.25, 0, 1); o.m = clamp((Math.min(x[z + 1], x[z + 2]) - 0.6) / 0.3, 0, 1); o.ix = clamp((x[z] - 0.6) / 0.3, 0, 1); o.pk = clamp((x[z + 3] - 0.6) / 0.3, 0, 1);
    }
  }
}

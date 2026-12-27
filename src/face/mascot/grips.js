/**
 * Grips: hand shapes that have to be right to the millimetre, because fingers and thumb touch each other or something else.
 *
 * GRIPS is plain data: for every shape the joints (1 2 3) of the fingers it says something about, each as a rotation in the joint's own frame:
 * three numbers = rotation vector in degrees, four = quaternion x y z w. Written for the RIGHT hand, the left one is its mirror image. The
 * values were solved on the skin of the model (nail to skin, no finger in another one), so they do not depend on the clip underneath.
 *
 * GripLayer lays them over whatever clip, dance or pose bent the fingers before:
 *   - a hand whose fingers are closed gets a real fist: rolled in, the thumb across the OUTSIDE of index and middle finger (or, when the index
 *     finger or the horns are out, over what is closed). That is read off the joints, so it goes for recorded dances as well;
 *   - a closed hand whose thumb was stretched on purpose (thumbs up, gun, phone) gets it standing square out of the fist;
 *   - a hand that talks is loose and still (`lo`): the standing recording clenches one hand now and then, which held out in front reads as squeezing;
 *   - a finger snap: `ck` pressed together before it, `rl` let go (two channels of the Pose);
 *   - a number: the fingers that count are straight, the others folded (from a sign, or `ct` while he talks);
 *   - put(): any shape for a hand that touches something (contact.js).
 * Runs before contact.js: that one lands the fingertip where it is now.
 */
import { Vector3, Quaternion } from './three-lite.min.js?v=2';

const DEG = Math.PI / 180, X = new Vector3(1, 0, 0);
const FINGERS = ['Thumb', 'Index', 'Middle', 'Ring', 'Pinky'], SIDES = ['Left', 'Right'];
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const sstep = (v, a, b) => { const u = clamp((v - a) / (b - a), 0, 1); return u * u * (3 - 2 * u); };
const turnX = (q) => { let a = 2 * Math.atan2(q.x, q.w); if (a > Math.PI) a -= 2 * Math.PI; else if (a <= -Math.PI) a += 2 * Math.PI; return a / DEG; };

export const GRIPS = {
  fist: { Thumb: [[33.6, -82, -36.5], [16.8, 0, 2.3], [35.2, 0, 0]], Index: [[78.7, -7.9, 1.6], [92.8, 0, 0], [60.2, 0, 0]], Middle: [[77.7, 0.3, -1.5], [94.5, 0, 0], [60.4, 0, 0]], Ring: [[78.3, 8, -3.7], [95.2, 0, 0], [60.5, 0, 0]], Pinky: [[80.8, 13.7, -3.4], [99.8, 0, 0], [62, 0, 0]] },
  over: { Thumb: [[35.9, -84, -32.5], [20.3, 0, -0.4], [21, 0, 0]] },                 // the thumb on middle and ring finger, the index finger is out
  out: { Thumb: [[3.2, -4.4, -56.4], [-2.3, 0, -11.4], [-7.1, 0, 0]] },               // the thumb straight out of the fist, square to the fingers
  cock: { Thumb: [[46.4, -3.9, 20.7], [0, 0, 3.3], [-15, 0, 0]], Index: [[28, 0, -4], [34, 0, 0], [20, 0, 0]], Middle: [[77.8, 0, -6.2], [38.3, 0, 0], [44.8, 0, 0]], Ring: [[72, 0, -3], [92, 0, 0], [55, 0, 0]], Pinky: [[76, 0, -7], [95, 0, 0], [55, 0, 0]] },
  snap: { Thumb: [[-26, -23.3, -3.6], [2.7, 0, -5.3], [6, 0, 0]], Index: [[30, 0, -4], [36, 0, 0], [22, 0, 0]], Middle: [[90.8, 0, 8.7], [83.4, 0, 0], [33.1, 0, 0]], Ring: [[74, 0, -4], [94, 0, 0], [57, 0, 0]], Pinky: [[78, 0, -7], [97, 0, 0], [57, 0, 0]] },
  // at ease, as the hands hang in the standing recording, a little more open: hands that talk
  loose: { Thumb: [[4, -1, -11], [9, 0, 0], [7, 0, 0]], Index: [[19, 4, 1.5], [15, 0, 0], [10, 0, 0]], Middle: [[22, 3, 1.5], [19, 0, 0], [12, 0, 0]], Ring: [[26, 4, -2], [22, 0, 0], [14, 0, 0]], Pinky: [[30, 1, 1], [24, 0, 0], [15, 0, 0]] },
  // the horns: index and little finger up side by side, the thumb over the two that are folded
  horns: { Thumb: [[30.7, -88.1, -30.2], [26.8, 0, 0], [37.8, 0, 0]], Index: [[4, 1, -1], [3, 0, 0], [2, 0, 0]], Middle: [[77.7, 0.3, -1.5], [94.5, 0, 0], [60.4, 0, 0]], Ring: [[78.3, 8, -3.7], [95.2, 0, 0], [60.5, 0, 0]], Pinky: [[4, 0, 6], [3, 0, 0], [2, 0, 0]] },
  // fingers straight and side by side, their pads in one plane with the palm: two of these lie on each other
  flat: { Thumb: [[4, 0, -14], [4, 0, 0], [3, 0, 0]], Index: [[22, 7, 4], [-3, 0, 0], [-4, 0, 0]], Middle: [[17.9, 4.2, 1.3], [-2.5, 0, 0], [-3.9, 0, 0]], Ring: [[15.5, 10, -3], [2, 0, 0], [-0.3, 0, 0]], Pinky: [[13, 1, -6.5], [0, 0, 0], [-0.2, 0, 0]] },
  // praying: bent back at the knuckles as far as the hands lean together (hands.js PRAY heel), so all fingers lie on the other hand's along their whole length
  press: { Thumb: [[-14, 0, -6], [2, 0, 0], [-2, 0, 0]], Index: [[-14.5, 7, 4], [-3, 0, 0], [-4, 0, 0]], Middle: [[-14, 4.2, 1.3], [-2.5, 0, 0], [-3.9, 0, 0]], Ring: [[-17.5, 10, -3], [2, 0, 0], [-0.3, 0, 0]], Pinky: [[-19, 1, -6.5], [0, 0, 0], [-0.2, 0, 0]] },
  // the index finger dead straight, the rest a fist with the thumb over it
  shh: { Thumb: [[35.9, -84, -32.5], [20.3, 0, -0.4], [21, 0, 0]], Index: [[2, 0, 0], [3, 0, 0], [2, 0, 0]], Middle: [[77.7, 0.3, -1.5], [94.5, 0, 0], [60.4, 0, 0]], Ring: [[78.3, 8, -3.7], [95.2, 0, 0], [60.5, 0, 0]], Pinky: [[80.8, 13.7, -3.4], [99.8, 0, 0], [62, 0, 0]] },
  // thumb and little finger out, the three between them folded: a telephone
  phone: { Thumb: [[3.2, -4.4, -56.4], [-2.3, 0, -11.4], [-7.1, 0, 0]], Index: [[78.7, -7.9, 1.6], [92.8, 0, 0], [60.2, 0, 0]], Middle: [[77.7, 0.3, -1.5], [94.5, 0, 0], [60.4, 0, 0]], Ring: [[78.3, 8, -3.7], [95.2, 0, 0], [60.5, 0, 0]], Pinky: [[8, 0, 24], [6, 0, 0], [4, 0, 0]] },
  // a number: the fingers that are up are straight and a little apart, so that they can be counted (the thumb: limbs.js TUCK)
  count: { Index: [[4, 0, -7], [3, 0, 0], [2, 0, 0]], Middle: [[2, 0, -1], [3, 0, 0], [2, 0, 0]], Ring: [[4, 0, 5], [3, 0, 0], [2, 0, 0]], Pinky: [[6, 0, 12], [4, 0, 0], [3, 0, 0]] },
  // a bit of cloth between thumb and fingertips
  pinch: { Thumb: [[30, -30, -12], [18, 0, 0], [16, 0, 0]], Index: [[44, 2, 0], [40, 0, 0], [22, 0, 0]], Middle: [[47, 1, 0], [43, 0, 0], [24, 0, 0]], Ring: [[52, 4, -2], [50, 0, 0], [30, 0, 0]], Pinky: [[56, 3, -1], [54, 0, 0], [33, 0, 0]] },
  // round a stick, and round a glass: closed as far as the thing that is not there leaves room, the thumb opposite the fingers
  hold: { Thumb: [[38, -52, -14], [24, 0, 0], [22, 0, 0]], Index: [[58, -4, 1], [66, 0, 0], [38, 0, 0]], Middle: [[60, 0, -1], [70, 0, 0], [40, 0, 0]], Ring: [[63, 5, -3], [72, 0, 0], [42, 0, 0]], Pinky: [[67, 9, -3], [74, 0, 0], [44, 0, 0]] },
  glass: { Thumb: [[34, -34, -30], [10, 0, 0], [12, 0, 0]], Index: [[34, 2, 2], [42, 0, 0], [26, 0, 0]], Middle: [[37, 1, 0], [44, 0, 0], [28, 0, 0]], Ring: [[41, 4, -2], [46, 0, 0], [29, 0, 0]], Pinky: [[46, 4, -2], [47, 0, 0], [30, 0, 0]] },
  // cupped to catch a sound: fingers together and a little round, the thumb up beside them
  ear: { Thumb: [[8, 0, 0], [4, 0, 0], [4, 0, 0]], Index: [[24, 6, 3], [18, 0, 0], [12, 0, 0]], Middle: [[25, 3, 1], [19, 0, 0], [13, 0, 0]], Ring: [[27, 7, -3], [21, 0, 0], [14, 0, 0]], Pinky: [[30, 1, -6], [22, 0, 0], [15, 0, 0]] },
};

/** one entry of GRIPS as a quaternion for a hand; the left one mirrored */
export function jointOf(a, left) {
  const m = left ? -1 : 1; if (a.length === 4) return new Quaternion(a[0], a[1] * m, a[2] * m, a[3]).normalize();
  const v = new Vector3(a[0], a[1] * m, a[2] * m), n = v.length(); return n < 1e-9 ? new Quaternion() : new Quaternion().setFromAxisAngle(v.divideScalar(n), n * DEG);
}
/** recorded clips whose hands hold a thing: the fingers stay round it */
const HOLDS = new Set(['texting', 'clipboard']);
/** how fast a hand becomes a fist and its thumb goes over it or out of it: at most this share of the way per second (as hands.js THUMB_SPEED: faster looks like a snap) */
const FIST_SPEED = 4.2;
/** the wrist's share of a snap: bent back while the fingers are pressed, thrown forward with them (deg) */
const FLICK = { back: -14, on: 18 };

export class GripLayer {
  /** rig: the bone helpers; arms: ArmLayer (its thumbs come first) */
  constructor(rig, arms) {
    this.rig = rig; this.arms = arms; this.q = new Quaternion();
    this.hands = SIDES.map((s, i) => {
      const bones = [], grips = {}; for (const f of FINGERS) for (let j = 1; j <= 3; j++) bones.push(rig.bones[s + 'Hand' + f + j] || null);
      for (const n in GRIPS) { const g = grips[n] = new Array(15).fill(null); FINGERS.forEach((f, k) => { if (GRIPS[n][f]) for (let j = 0; j < 3; j++) g[k * 3 + j] = jointOf(GRIPS[n][f][j], !i); }); }
      return { hd: rig.bones[s + 'Hand'], bones, grips, ok: bones.every(Boolean), ck: 0, rl: 0, lo: 0, ct: 0, th: 0, ix: 0, pk: 0, m: 0, w: { fist: 0, over: 0, out: 0 } };
    });
    rig.snapping = this.hands;      // body.js arm() writes ck and rl of this frame here
  }
  /** lay shape `name` over finger k (0 thumb .. 4 pinky; -1 = all it knows) of hand h, w = 0..1 */
  put(h, name, w, k = -1) {
    const H = this.hands[h], g = H.grips[name]; if (!H.ok || !g || w <= 0.002) return;
    for (let i = k < 0 ? 0 : k * 3; i < (k < 0 ? 15 : k * 3 + 3); i++) if (g[i]) H.bones[i].quaternion.slerp(g[i], w > 1 ? 1 : w);
  }
  bend(H, f) { return turnX(H.bones[f * 3].quaternion) + turnX(H.bones[f * 3 + 1].quaternion) + turnX(H.bones[f * 3 + 2].quaternion); }
  /** once per frame, after the pose and before anything touches. clip, weight: the recorded gesture that shows */
  apply(clip, weight, dt) {
    const go = dt > 0 ? FIST_SPEED * dt : 1;
    const keep = clip && HOLDS.has(clip) ? 1 - (weight || 0) : 1;
    for (let h = 0; h < 2; h++) {
      const H = this.hands[h], w = H.w; if (!H.ok) continue;
      // how closed the hand is, and what its thumb was asked to do, before the thumb layer has its say
      const ease = (k, to) => (H.m < 0.02 ? H[k] = to : H[k] += clamp(to - H[k], -go, go));
      if (H.lo > 0.002) this.put(h, 'loose', H.lo * 0.92); H.lo = 0;      // (a trace of the recording stays: a living hand is not a cast)
      const S = this.rig.shaped && this.rig.shaped[h], own = S ? S.w : 0, is = (seen, said) => seen * (1 - own) + (own ? said * own : 0); if (S) S.w = 0;      // a sign says itself how the hand is shaped; a recording or a dance move shows it
      const th = ease('th', is(sstep(turnX(H.bones[1].quaternion), 2, 12), S ? 1 - S.out : 0)), i1 = ease('ix', is(sstep(this.bend(H, 1), 150, 185), S && S.ix)), p1 = ease('pk', is(sstep(this.bend(H, 4), 165, 200), S && S.pk));
      const m = H.m += clamp(is(sstep(Math.min(this.bend(H, 2), this.bend(H, 3)), 165, 200) * keep, S && S.m) - H.m, -go, go), ix = m * i1, pk = m * p1;
      const ct = H.ct, said = clamp(ct, 0, 1); H.ct = 0; if (ct > 1.002) { const T = this.rig.thumbAcross || (this.rig.thumbAcross = [0, 0]); T[h] = Math.max(T[h] || 0, clamp(ct - 1, 0, 1)); }
      if (this.arms.arms[h]) this.arms.thumbs(h);
      w.fist = ix * th; w.over = (m - ix) * th; w.out = m * (1 - th);
      if (m > 0.002) {
        this.put(h, 'fist', m, 2); this.put(h, 'fist', m, 3); this.put(h, 'fist', ix, 1); this.put(h, 'fist', pk, 4);
        if (w.out > 0.002) this.put(h, 'out', w.out, 0); if (m * th > 0.002) { this.put(h, 'over', m * th, 0); this.put(h, 'fist', i1 * m * th, 0); }
      }
      if (S && S.nr > 0.002) { for (let k = 0; k < 4; k++) { this.put(h, 'count', S.nr * clamp((0.3 - S.up[k]) / 0.4, 0, 1), k + 1); this.put(h, 'fist', S.nr * clamp((S.up[k] - 0.4) / 0.4, 0, 1), k + 1); } S.nr = 0; }
      if (said > 0.002) for (let k = 0; k < 4; k++) { const up = clamp(ct - k, 0, 1); this.put(h, 'fist', said * (1 - up), k + 1); this.put(h, 'count', up, k + 1); }
      if (S && S.exact) { this.put(h, S.exact, S.ew); S.exact = ''; }
      if (H.ck + H.rl > 0.002) {      // shares of one hand: ck pressed, rl let go, the rest as the pose has it
        if (H.ck < 0.998) this.put(h, 'snap', H.rl / (1 - H.ck)); this.put(h, 'cock', H.ck);
        H.hd.quaternion.multiply(this.q.setFromAxisAngle(X, (FLICK.back * Math.max(0, H.ck - H.rl) + FLICK.on * H.rl) * DEG));
      }
      H.ck = H.rl = 0; H.hd.updateMatrixWorld(true);
    }
  }
}

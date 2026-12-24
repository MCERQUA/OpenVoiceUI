/**
 * Contact: hands that touch what they are meant to touch.
 *
 * Every layer before this one places a hand in the air. Here it gets something to land on, measured from the model itself once:
 *   - the trunk is a solid: its outline (jacket included) as a radius per height and direction; no palm, finger or wrist goes into it;
 *   - a hand that a recorded gesture puts beside the hip is laid on the waist: palm on the cloth, fingers round the front, thumb behind;
 *   - two palms that come together meet: flat on each other, exactly at the surface, neither through each other nor short of it;
 *   - a hand sign that touches something is PLACED: a part of the hand (PARTS) on a point of the body, the head or the glass (ANCHORS), and
 *     the way there is worked out backwards from that place. It stays there however chest and head move.
 * Runs between the poses and ArmLayer (which makes the arm behind the hand true) and once more after it to take up what is left.
 */
import { Vector3, Quaternion, Matrix4 } from './three-lite.min.js?v=2';
import { outline, dome, TUBE } from './crt.js?v=3';
import { HANDS } from './hands.js?v=8';

const DEG = Math.PI / 180, X = new Vector3(1, 0, 0), ONE = new Vector3(1, 1, 1), SIDES = ['Left', 'Right'], FINGERS = ['Index', 'Middle', 'Ring', 'Pinky'];
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const sstep = (v, a, b) => { const u = clamp((v - a) / (b - a), 0, 1); return u * u * (3 - 2 * u); };
const turnX = (q) => { let a = 2 * Math.atan2(q.x, q.w); if (a > Math.PI) a -= 2 * Math.PI; else if (a <= -Math.PI) a += 2 * Math.PI; return a; };

/** recorded gestures with a hand on the hip: which side ('L', 'R', 'LR') */
export const ON_HIP = { proud: 'LR', pose_logo: 'LR', point_up: 'L', notice: 'L', spin: 'L', wave_bye: 'R', phone_call: 'R' };
/** recorded gestures with a hand at the head or at the tie: [left, right] what it does there (as hands.js `on`). It takes over while the recording has the wrist higher
 *  than `over` (m, from the shoulder); a hand with `slide` goes on moving up and down with the recording */
const AT_CLIP = {
  phone_call: { over: 0.06, on: [HANDS.phone.on.a, null] },
  adjust_tie: { over: -0.24, on: [null, { at: 'tie', part: 'indexPad', free: true, slide: -0.1, gap: 0.3, f: [-0.75, 0.6, -0.15], p: [-0.1, -0.25, -1], grip: 'pinch', el: 0.35 }] },
};
/** the place on the waist: height above the hip joint (m), degrees round from the side to the front; how the palm and fingers lie there */
const HIP = { up: 0.075, round: 14, down: 0.42, tilt: 0.3 };
/** finger bends (deg, three joints): opened flat, and round a waist */
const FLAT = [3, 5, 3], WRAP = [16, 20, 12], IN = [0, 0, -1];
/**
 * Points ON the surface, plain data. bone: what carries the point. at: cm from the bone, in the model's own axes (x to his left, y up, z to the
 * front) in the bind pose; from there the surface is looked for against `dir`, from the outside in. Given as { bone, p, n } (cm and direction
 * in the bone's own frame) it is taken as it is. glass: across and up on the screen, -1..1 of the opening. two: there is one on either side,
 * written down for the left one.
 */
export const ANCHORS = {
  mouth: { glass: [0, -0.5] }, eyes: { glass: [0, 0.22] },      // (the mouth: engine.js puts in where crt.js draws it)
  ear: { bone: 'Head', at: [0, 21, 9], dir: [1, 0, 0], two: true }, temple: { bone: 'Head', at: [0, 32, 17], dir: [1, 0, 0], two: true },
  tie: { bone: 'Spine2', at: [0, 1, 0], dir: [0, 0, 1] }, cheek: { bone: 'Head', at: [0, 11, 16], dir: [1, 0, 0], two: true },
  chin: { bone: 'Head', at: [0, 3.5, 0], dir: [0, 0, 1] }, top: { bone: 'Head', at: [0, 0, 8], dir: [0, 1, 0] },
  chest: { bone: 'Spine2', at: [0, -4, 0], dir: [0, 0, 1] }, heart: { bone: 'Spine2', at: [6, -3, 0], dir: [0, 0, 1] },
  breast: { bone: 'Spine2', at: [8, -2, 0], dir: [0, 0, 1], two: true }, belly: { bone: 'Spine1', at: [0, -5, 0], dir: [0, 0, 1] },
  shoulder: { bone: 'LeftShoulder', at: [12, 0, 0], dir: [0, 1, 0], two: true }, hip: { bone: 'Hips', at: [0, 7, 3], dir: [1, 0, 0], two: true },
  thigh: { bone: 'LeftUpLeg', at: [3, -16, 0], dir: [0, 0, 1], two: true },
};
/** Points on the skin of a hand, plain data: the vertex of that joint that lies furthest in that direction (joint's own frame, right hand; mirrored
 *  for the left). palm is the middle of the palm. */
export const PARTS = {
  palm: null, indexTip: { joint: 'Index3', dir: [0, 1, 0] }, indexPad: { joint: 'Index3', dir: [0, 0.5, 1] }, indexSide: { joint: 'Index3', dir: [1, 0.45, 0] }, thumbTip: { joint: 'Thumb3', dir: [0, 1, 0] },
  middleTip: { joint: 'Middle3', dir: [0, 1, 0] }, middlePad: { joint: 'Middle3', dir: [0, 0.5, 1] }, fist: { joint: 'Index2', dir: [1, 0, 0] },
};
/** the way in and out of a touch (s); and from one touch to the next */
const REACH = 0.24;
/** Whenever a hand gets another holder or another target (nobody, touch, pair, hip, the other palm, the next word), it goes on from where it IS, and what is left of the old place
 *  runs out: s0..s1 seconds (more than 35 cm: up to `far`), by how far (m/s) and how much it has to turn (rad/s) */
const EASE = { s0: 0.14, s1: 0.3, far: 0.42, v: 2.1, w: 16 };
/** The way round the corner of the monitor. A wrist less than `in` out from the middle of the head is in front of it, one more than `out` beside it; side, front: how far
 *  from the middle a wrist gets past (m), the corner between them rounded; time: what that takes, when the word leaves it (s) */
const CORNER = { in: 0.22, out: 0.26, side: 0.31, front: 0.38, time: 0.42 };
/** and never faster than an arm goes: metres per second, on average over the way */
const PACE = 1.9;
// The way to a place on his chest and back from it stands off the surface (m, at its most): the hand is laid on the mesh, and the way out is that played backwards,
// straight off first and only then across to where the pose has it. A straight line between the two drags long fingers through the jacket. Off and a little
// down: the chest leans back, and straight out of it is up into the screen. At his head only a place that asks for it (`lift` in hands.js): on the others
// it throws the elbow round when one sign follows another
const LIFT = 0.08, DOWN = -0.7;
const Y0 = 0.78, DY = 0.03, NY = 25, NA = 24;

/** While an arm is being placed its bones are written several times over; the fingers only have to come along at the end. Without them in the tree that costs a quarter */
const NOBODY = [], NONE = new Vector3();

export class ContactLayer {
  /** rig: the bone helpers; body: BodyLayer (its two-bone reach). Call it with the model in its bind pose. */
  constructor(rig, body) {
    this.rig = rig; this.body = body; const B = rig.bones; this.ok = false;
    this.v = Array.from({ length: 26 }, () => new Vector3()); this.q = Array.from({ length: 9 }, () => new Quaternion()); this.m = new Matrix4(); this.mh = new Matrix4();
    this.stats = { palms: 9, hip: [9, 9], pair: 0, hipW: [0, 0], into: 0 };
    if (!B.Hips || !B.Spine2 || !SIDES.every((s) => B[s + 'Arm'] && B[s + 'ForeArm'] && B[s + 'Hand'])) return;
    this.trunk = ['Hips', 'Spine', 'Spine1', 'Spine2'].filter((n) => B[n]).map((n) => ({ b: B[n], inv: new Matrix4(), cur: new Matrix4() }));
    rig.refreshModelInv(); const all = new Set(this.trunk.map((t) => t.b.name)), r = new Float32Array(NY * NA), p = this.v[0], hand = [[], []]; let zl = 9, zh = -9;
    for (const t of this.trunk) { t.inv.multiplyMatrices(rig.modelInv, t.b.matrixWorld); t.home = p.setFromMatrixPosition(t.inv).y + 0.06; t.inv.invert(); }
    const pts = [];
    rig.model.traverse((o) => {
      if (!o.isSkinnedMesh) return; const I = o.geometry.attributes.skinIndex, W = o.geometry.attributes.skinWeight, M = new Matrix4().multiplyMatrices(rig.modelInv, o.matrixWorld);
      for (let i = 0; i < I.count; i++) {
        let b = 0, w = 0; for (let k = 0; k < 4; k++) if (W.getComponent(i, k) > w) { w = W.getComponent(i, k); b = I.getComponent(i, k); }
        const n = o.skeleton.bones[b].name; if (all.has(n)) { o.getVertexPosition(i, p).applyMatrix4(M); pts.push([p.x, p.y, p.z]); }
        else if (n === 'LeftHand' || n === 'RightHand') { o.getVertexPosition(i, p).applyMatrix4(o.matrixWorld).applyMatrix4(this.m.copy(B[n].matrixWorld).invert()); hand[n === 'LeftHand' ? 0 : 1].push([p.x, p.y, p.z]); }
      }
    });
    if (!pts.length) return;
    for (const a of pts) if (Math.abs(a[0]) < 0.06) { zl = Math.min(zl, a[2]); zh = Math.max(zh, a[2]); } this.cz = (zl + zh) / 2;
    for (const a of pts) { const j = Math.round((a[1] - Y0) / DY); if (j < 0 || j >= NY) continue; const k = Math.round((Math.atan2(a[2] - this.cz, a[0]) / (2 * Math.PI)) * NA + NA) % NA; r[j * NA + k] = Math.max(r[j * NA + k], Math.hypot(a[0], a[2] - this.cz)); }
    // directions and heights without a vertex of their own take their neighbours' (the cloth between two vertices is straight)
    for (let j = 0; j < NY; j++) for (let k = 0; k < NA; k++) if (!r[j * NA + k]) { let s = 0, n = 0; for (let d = 1; d < 5 && n < 2; d++) for (const [a, b] of [[j, k + d], [j, k - d], [j + d, k], [j - d, k]]) if (a >= 0 && a < NY) { const x = r[a * NA + ((b % NA) + NA) % NA]; if (x > 0) { s += x; n++; } } r[j * NA + k] = n ? -s / n : 0; }
    this.r = r.map(Math.abs);
    // the skin of the palm, in the hand's own frame
    this.arms = SIDES.map((s, i) => { let z = 0.02, z2 = 0.02, zb = 0.01; for (const a of hand[i]) { if (Math.abs(a[0]) < 0.035 && a[1] > 0.03 && a[1] < 0.1) zb = Math.max(zb, -a[2]); if (Math.abs(a[0]) < 0.025 && a[1] > 0.06 && a[1] < 0.1) z = Math.max(z, a[2]); if (Math.abs(a[0]) < 0.04 && a[1] > 0.03 && a[1] < 0.1) z2 = Math.max(z2, a[2]); } z2 -= 0.002;      // z2: the ball of the thumb, the highest place of a palm; it gives a little
      return { s, i, k: 0, sg: i ? -1 : 1, up: B[s + 'Arm'], lo: B[s + 'ForeArm'], hd: B[s + 'Hand'], tip: B[s + 'HandMiddle3'] || B[s + 'Hand'], back: zb, palm: new Vector3(0, 0.08, z), ball: new Vector3(0, 0.08, z2), w: 0, goal: new Vector3(), nrm: new Vector3(), lift: new Vector3(), pull: 0,
      hold: new Vector3(), far: 0, from: new Vector3(), kind: '', was: '', parts: {}, r: null, t: 0, gW: new Vector3(), gQ: new Quaternion(), phi: 0, way: 0, ago: 0, oH: new Vector3(), wW: new Vector3(), bow: false,
      // its way from one holder to the next: hk own what id = whose it is; sW sQ sE = wrist, turn and elbow as last shown (chest axes), pW the frame before; dW dQ dE = what is left of that; e of T seconds, go = the speed it leaves with, rest = 1..0 what is left of the old place
      rec: null, own: null, what: null, hk: '', id: 0, pp: 0, rel: new Quaternion(), seen: false, begun: false, fresh: false, sW: new Vector3(), pW: new Vector3(), sQ: new Quaternion(), sE: new Vector3(), dW: new Vector3(), dQ: new Quaternion(), dE: new Vector3(), e: 0, T: 1, go: 0, rest: 0, ef: 0, turn: new Quaternion(), add: new Vector3(),
      joints: FINGERS.concat('Thumb').flatMap((f) => [1, 2, 3].map((j) => B[s + 'Hand' + f + j])).filter(Boolean).map((b) => ({ b, s: b.quaternion.clone(), d: new Quaternion() })) }; });
    this.thick = this.arms[0].ball.z + Math.min(this.arms[0].back, this.arms[1].back) + 0.002;      // one flat hand, from skin to skin (the smaller of the two: on the other wrist sits the watch)
    this.pr = { r: null, t: 0, far: 0, C: new Vector3(), ax: new Vector3(), f: new Vector3() }; this.chestRest = rig.mquat(B.Spine2, new Quaternion()).invert();
    this._places(); this.ok = true;
  }

  // ── places on the surface ────────────────────────────────────────────────────────────────────────────
  /** look every anchor and every part of a hand up on the skin, once */
  _places() {
    const rig = this.rig, B = rig.bones, meshes = [], M = new Matrix4(), v = () => new Vector3(); this.spots = {}; this.screen = null;
    const bind = Object.fromEntries(Object.keys(B).map((n) => [n, rig.mpos(B[n], v())]));
    rig.model.traverse((o) => {
      if (/screen/i.test(o.name) && o.isMesh && B.Head && !this.screen) { const inv = new Matrix4().copy(B.Head.matrixWorld).invert(), P = []; for (let i = 0; i < o.geometry.attributes.position.count; i++) P.push(o.getVertexPosition(i, v()).applyMatrix4(o.matrixWorld).applyMatrix4(inv).toArray()); this.screen = outline(P); }
      if (o.isSkinnedMesh && o.geometry.index) meshes.push({ o, P: null });
    });
    const load = (m) => { if (m.P) return m.P; M.multiplyMatrices(rig.modelInv, m.o.matrixWorld); const n = m.o.geometry.attributes.position.count, P = new Array(n), I = m.o.geometry.attributes.skinIndex, W = m.o.geometry.attributes.skinWeight; m.b = new Array(n); for (let i = 0; i < n; i++) { P[i] = m.o.getVertexPosition(i, v()).applyMatrix4(M); let b = 0, w = 0; for (let k = 0; k < 4; k++) if (W.getComponent(i, k) > w) { w = W.getComponent(i, k); b = I.getComponent(i, k); } m.b[i] = m.o.skeleton.bones[b].name; } return (m.P = P); };
    const arm = /Arm|Hand/, e1 = v(), e2 = v(), h = v(), s = v(), q = v();
    // along the line o + t d: the outermost triangle it goes through
    const find = (o, d) => {
      let best = null, far = -Infinity; for (const m of meshes) { const P = load(m), ix = m.o.geometry.index; for (let k = 0; k < ix.count; k += 3) {
        const a = ix.getX(k), b = ix.getX(k + 1), c = ix.getX(k + 2); if (arm.test(m.b[a])) continue; e1.subVectors(P[b], P[a]); e2.subVectors(P[c], P[a]); h.crossVectors(d, e2); const D = e1.dot(h); if (Math.abs(D) < 1e-12) continue;
        s.subVectors(o, P[a]).divideScalar(D); const u = s.dot(h); if (u < -1e-4 || u > 1.0001) continue; q.crossVectors(s, e1); const w = d.dot(q); if (w < -1e-4 || u + w > 1.0001) continue; const t = e2.dot(q); if (t > far && t > 0) { far = t; best = { o: m.o, a, b, c, u, w, t }; } } }
      return best;
    };
    for (const n in ANCHORS) {
      const A = ANCHORS[n]; this.spots[n] = (A.two ? [1, -1] : [1]).map((m) => {
        if (A.glass) return { glass: A.glass.slice(), b: B.Head };
        const bn = m < 0 ? A.bone.replace('Left', 'Right') : A.bone, b = B[bn]; if (!b) return null; const inv = new Quaternion().copy(rig.mquat(b, new Quaternion())).invert();
        if (A.p) return { b, p: new Vector3(A.p[0] * m, A.p[1], A.p[2]).multiplyScalar(0.01), n: new Vector3(A.n[0] * m, A.n[1], A.n[2]).normalize() };
        const o = new Vector3(A.at[0] * m, A.at[1], A.at[2]).multiplyScalar(0.01).add(bind[bn]), d = new Vector3(A.dir[0] * m, A.dir[1], A.dir[2]).normalize(), hit = find(o, d); if (!hit) return null;
        // its normal: over a hand's breadth, not of one fold of the cloth
        const n0 = v(), side = v().set(d.z, d.x, d.y), up = v().crossVectors(d, side).normalize(); side.crossVectors(up, d); const at = (x, y) => { const g = find(q2.copy(o).addScaledVector(side, x).addScaledVector(up, y), d); return g ? g.t : hit.t; }, q2 = v(), e = 0.025;
        n0.copy(d).addScaledVector(side, -clamp((at(e, 0) - at(-e, 0)) / (2 * e), -0.8, 0.8)).addScaledVector(up, -clamp((at(0, e) - at(0, -e)) / (2 * e), -0.8, 0.8)).normalize().applyQuaternion(inv);
        return { b, n: n0, o: hit.o, a: hit.a, b1: hit.b, c: hit.c, u: hit.u, w: hit.w };
      }); if (this.spots[n].some((x) => !x)) delete this.spots[n]; else if (!A.two) this.spots[n].push(this.spots[n][0]);
    }
    for (const a of this.arms) for (const n in PARTS) {
      const T = PARTS[n]; if (!T) continue; const b = B[a.s + 'Hand' + T.joint]; if (!b) continue; const inv = M.multiplyMatrices(rig.modelInv, b.matrixWorld).clone().invert(), d = new Vector3(T.dir[0] * -a.sg, T.dir[1], T.dir[2]).normalize(), p = v(); let far = -Infinity;
      for (const m of meshes) { const P = load(m); for (let i = 0; i < P.length; i++) if (m.b[i] === b.name) { const t = p.copy(P[i]).applyMatrix4(inv).dot(d); if (t > far) { far = t; a.parts[n] = { o: m.o, i }; } } }
    }
  }
  /** where on the screen his mouth is drawn: up the opening, -1..1 (crt.js) */
  mouthAt(v) { const m = this.spots && this.spots.mouth; if (m && isFinite(v)) m[0].glass[1] = clamp(v, -0.9, 0.9); }
  /** anchor now, in character space: P the point, N straight out of the surface, U up along it */
  _spot(k, i, P, N, U) {
    const s = this.spots[k][i], rig = this.rig, q = rig.mquat(s.b, this.q[6]);
    if (s.glass) { const o = this.screen, e = 1e-3, k = TUBE.inset, x = s.glass[0] / k, y = s.glass[1] / k, h = o.a * TUBE.bulge, z = dome(x, y, o.n) * h; N.set(-(dome(x + e, y, o.n) * h - z) / (e * k * o.a), -(dome(x, y + e, o.n) * h - z) / (e * k * o.b), 1).normalize(); P.set(o.cx + o.a * k * x, o.cy + o.b * k * y, o.z + z).applyMatrix4(s.b.matrixWorld).applyMatrix4(rig.modelInv); }
    else { N.copy(s.n); if (s.p) P.copy(s.p).applyMatrix4(s.b.matrixWorld).applyMatrix4(rig.modelInv); else { const g = this.v[24]; P.set(0, 0, 0); P.addScaledVector(s.o.getVertexPosition(s.a, g), 1 - s.u - s.w).addScaledVector(s.o.getVertexPosition(s.b1, g), s.u).addScaledVector(s.o.getVertexPosition(s.c, g), s.w).applyMatrix4(s.o.matrixWorld).applyMatrix4(rig.modelInv); } }
    N.applyQuaternion(q); U.set(0, 1, 0).applyQuaternion(q);
  }
  /** a part of hand a now, in character space */
  _part(a, name, out) { const p = a.parts[name]; return p ? p.o.getVertexPosition(p.i, out).applyMatrix4(p.o.matrixWorld).applyMatrix4(this.rig.modelInv) : this.palmAt(a, out); }

  /** Where the wrist has to be and how the hand has to be held so that the touch r (perform.js, choreo.js) is made; into a.gW, a.gQ, a.goal.
   *  r.s: { at, part, far, f, p, gap, off, level, grip, el } (hands.js says what they mean);  r.d: how far it is still away, chest axes, m */
  _place(a, r) {
    const v = this.v, s = r.s, P = v[16], N = v[17], U = v[18], i = s.far ? 1 - a.i : a.i; this._spot(s.at, i, P, N, U);
    const O = v[8].copy(N), head = this.spots[s.at][i].b === this.rig.bones.Head; if (head) a.nrm.copy(O).multiplyScalar(s.lift || 0); else a.nrm.copy(O).setY(Math.min(DOWN, O.y)).normalize(); if (s.level) { N.lerp(v[19].set(0, 0, 1).applyQuaternion(this._chest(this.q[6])), s.level / 2); U.lerp(v[19].set(0, 1, 0), s.level); N.y *= 1 - s.level; N.normalize(); U.normalize(); }      // held upright whatever the head does, and turned only half as far as the head
    U.addScaledVector(N, -U.dot(N)).normalize(); const R = v[19].crossVectors(U, N), put = (o, d) => o.set(0, 0, 0).addScaledVector(R, d[0] * a.sg).addScaledVector(U, d[1]).addScaledVector(N, d[2]);
    if (r.tip) { N.applyAxisAngle(R, r.tip * DEG); U.applyAxisAngle(R, r.tip * DEG); }      // a glass tips round its rim
    const F = put(v[20], s.f).normalize(), n = put(v[21], s.p || IN); n.addScaledVector(F, -n.dot(F)).normalize();
    a.gQ.setFromRotationMatrix(this.m.makeBasis(v[22].crossVectors(F, n), F, n));
    a.goal.copy(P).addScaledVector(O, (s.gap || 0) * 0.01); if (s.off) a.goal.add(put(v[22], s.off).multiplyScalar(0.01));
    // what is left of the way: as the sign winds up, but the last bit of it straight onto the surface, and never from behind it
    const d = r.d, l = d ? Math.hypot(d[0], d[1], d[2]) : 0;
    if (s.free) { if (l > 1e-5) a.goal.add(v[22].set(d[0] * a.sg, d[1], d[2]).applyQuaternion(this._chest(this.q[6]))); }      // in the air near that place: it touches nothing, any way there is right
    else if (l > 1e-5) { const D = v[22].set(d[0] * a.sg, d[1], d[2]).applyQuaternion(this._chest(this.q[6])), g = sstep(l, 0, 0.09), into = D.dot(N); if (into < 0) D.addScaledVector(N, -into); if (!head && D.y > 0) D.y = 0;      /* (and a hand on the chest does not wind up towards the screen) */ a.goal.addScaledVector(D, g).addScaledVector(N, l * (1 - g)); }
    // the wrist: back from that point by the hand as it is shaped now
    const hq = this.rig.mquat(a.hd, this.q[7]).invert(); a.gW.copy(this._part(a, s.part, v[22])).sub(this.rig.mpos(a.hd, v[23])).applyQuaternion(hq).applyQuaternion(a.gQ).negate().add(a.goal);
  }
  _chest(q) { return this.rig.mquat(this.rig.bones.Spine2, q).multiply(this.chestRest); }

  /** the arm behind a hand that is placed: of all the ways the elbow can stand, the one that asks least of the wrist, near where he would hold it */
  _solve(a, p, Q, el, dt, w) {
    const rig = this.rig, v = this.v, was = v[6].subVectors(rig.mpos(a.lo, v[12]), rig.mpos(a.up, v[13])), L = this.limits, A = rig.mpos(a.up, v[10]), D = v[11].subVectors(p, A), l1 = rig.mpos(a.lo, v[12]).distanceTo(A), l2 = rig.mpos(a.hd, v[13]).distanceTo(v[12]), l = clamp(D.length(), Math.abs(l1 - l2) + 1e-4, (l1 + l2) * 0.999); D.normalize();
    const c = clamp((l1 * l1 + l * l - l2 * l2) / (2 * l1 * l), -1, 1), h = Math.sqrt(1 - c * c) * l1, e0 = v[12].set(a.sg * (0.35 + el), -0.9 + el * 1.1, -0.5).applyQuaternion(this._chest(this.q[6])); e0.addScaledVector(D, -e0.dot(D)).normalize(); const e1 = v[13].crossVectors(D, e0), u = v[8], f = v[9];
    let best = 9e9, phi = 0; a.ago += dt; const look = !a.was || dt <= 0 || a.fresh || a.ago > 0.045; if (!look) phi = a.way; else if (L && L.arms[a.i]) for (let k = -5; k <= 5; k++) {
      const w = k * 0.3, E = v[7].copy(D).multiplyScalar(c * l1).addScaledVector(e0, Math.cos(w) * h).addScaledVector(e1, Math.sin(w) * h); u.copy(E).divideScalar(l1); f.copy(D).multiplyScalar(l).sub(E).divideScalar(l2);
      const x = L.strain(L.arms[a.i], u, f, Q), into = Math.max(0, this.depth(E.add(A), null) + 0.045), cost = Math.max(0, x - 0.75) * 8 + x * 0.35 + w * w * 0.22 + into * 30; if (cost < best) { best = cost; phi = w; }      // (and no elbow in the ribs)
    }
    if (look) { a.way = phi; a.ago = 0; }      // (looked for twenty times a second: it is eased anyway)
    a.phi = a.was && dt > 0 ? a.phi + (phi - a.phi) * (1 - Math.exp(-dt * 12)) : phi;
    const pole = v[14].copy(e0).multiplyScalar(Math.cos(a.phi)).addScaledVector(e1, Math.sin(a.phi)); was.addScaledVector(D, -was.dot(D)); if (w < 1 && was.lengthSq() > 1e-6) pole.multiplyScalar(w).addScaledVector(was.normalize(), 1 - w);      // on the way the elbow comes along with the hand
    const kids = a.hd.children; a.hd.children = NOBODY; this.body.chain(a.up, a.lo, a.hd, p, pole);
    rig.rotateInChar(a.hd, this.q[5].copy(Q).multiply(rig.mquat(a.hd, this.q[4]).invert())); a.hd.children = kids; if (w < 0.5 || a.fresh || a.e > 0) a.hd.updateMatrixWorld(true);      // (otherwise ArmLayer brings the fingers along, next)
  }
  /** the hand turned by w of the way from the pose to a.gQ. Half a turn apart the short way flips from one side to the other: once on its way it keeps the way round */
  _turn(a, w) {
    const q = this.rig.mquat(a.hd, this.q[3]), R = this.q[4].copy(q).invert().premultiply(a.gQ), o = a.rel; if (a.was === a.hk && !a.fresh && a.pp > 0.002 ? R.x * o.x + R.y * o.y + R.z * o.z + R.w * o.w < 0 : R.w < 0) R.set(-R.x, -R.y, -R.z, -R.w); o.copy(R);
    const n = Math.hypot(R.x, R.y, R.z); return n < 1e-6 ? q : q.premultiply(this.q[5].setFromAxisAngle(this.v[22].set(R.x / n, R.y / n, R.z / n), 2 * Math.atan2(n, R.w) * w));
  }
  /** one hand on its place. r: null, or the touch that is wanted now */
  _touch(a, r, dt) {
    const rig = this.rig, dl = dt > 0 ? dt : 9, on = r && r.w > 0.5 && this.spots[r.s.at];
    if (on) { if (!a.r && a.hk === 'pair') a.t = a.pp; a.r = r.s; a.rec = r; }      // (a hand that was held stays held, and _ease brings it over)
    a.t = clamp(a.t + (on ? dl / Math.max(r.in || REACH, a.far / PACE) : -dl / Math.max((a.rec && a.rec.out) || REACH, a.far / PACE)), 0, 1); if (a.t <= 0 || !a.r) { a.r = null; a.far = 0; return; }
    const w = sstep(a.t, 0, 1), s = a.r; if (s.grip && rig.grips) rig.grips.put(a.i, s.grip, w); this._holder(a, 'touch', a.rec, dt, w); a.hd.updateMatrixWorld(true);
    this._place(a, a.rec);
    this._part(a, s.part, a.from); const to = this.v[15].copy(rig.mpos(a.hd, this.v[23])); a.far = to.distanceTo(a.gW); a.lift.copy(a.nrm).multiplyScalar(s.free ? 0 : LIFT * 6.75 * w * w * (1 - w)); to.lerp(a.gW, w).add(a.lift); const q = this._turn(a, w);
    this._solve(a, to, q, s.el === undefined ? 0.4 : s.el, dt, w); a.pull = w; a.kind = 'touch';
  }
  /** both hands on each other. r.s: { at, off, f, tilt, cross, grip, heel: how far the fingertips lean to the other hand (deg), on: the point of the hand that lies on the other one (cm) };  r.open: how far each hand is still away (m);  r.lag: its wrist (deg);  r.m: the hand that strikes (+1 left, 0 none) */
  _pair(r, dt) {
    const p = this.pr, v = this.v, rig = this.rig, dl = dt > 0 ? dt : 9, on = r && r.w > 0.5 && this.spots[r.s.at]; if (on) { if (!p.r) for (const a of this.arms) if (a.hk === 'touch') p.t = Math.max(p.t, a.pp); p.r = r; }
    p.t = clamp(p.t + (on ? dl / Math.max(r.in || REACH, p.far / PACE) : -dl / Math.max((p.r && p.r.out) || REACH, p.far / PACE)), 0, 1); p.far = 0; if (p.t <= 0 || !p.r) { p.r = null; return false; }
    r = p.r; const s = r.s, w = sstep(p.t, 0, 1), m = r.m || 0; this._spot(s.at, 0, v[16], v[17], v[18]); const Q = this._chest(this.q[8]), U = v[17].set(0, 1, 0).applyQuaternion(Q), Z = v[18].set(0, 0, 1).applyQuaternion(Q);
    p.C.copy(v[16]).addScaledVector(U, (s.off[1] + (r.up || 0)) * 0.01).addScaledVector(Z, s.off[2] * 0.01);
    const T = (r.tilt === undefined ? s.tilt || 0 : r.tilt) * DEG, ax = p.ax.set(-Math.cos(T), 0, 0).applyQuaternion(Q).addScaledVector(U, -Math.sin(T) * m); p.f.set(0, 0, 0).addScaledVector(U, s.f[1]).addScaledVector(Z, s.f[2]); p.f.addScaledVector(ax, -p.f.dot(ax)).normalize();
    const X2 = (r.cross === undefined ? s.cross || 0 : r.cross) * DEG / 2;
    if (s.stack) {      // flat hands, palms down, one above the other: r.lev = how high each one is, counted in hands; r.aside = how far it is out beside the pile (m)
      for (const a of this.arms) {
        const n = v[19].copy(U).negate(), F = v[20].set(0, 0, 0).addScaledVector(ax, s.f[0] * a.sg).addScaledVector(Z, s.f[2]).normalize(), up = r.lev[a.i] * this.thick, o = r.aside[a.i], X1 = v[21].crossVectors(F, n);
        if (rig.grips) rig.grips.put(a.i, s.grip || 'flat', w); this._holder(a, 'pair', r, dt, w); a.hd.updateMatrixWorld(true); a.hold.copy(a.ball); a.gQ.setFromRotationMatrix(this.m.makeBasis(X1, F, n)); if (o) a.gQ.multiply(this.q[7].setFromAxisAngle(X, -60 * o * DEG));
        a.goal.copy(p.C).addScaledVector(U, up).addScaledVector(ax, -a.sg * o).addScaledVector(Z, o * 0.25); this._both(a, w, s, dt);
      }
      this.stats.pair = w; return true;
    }
    for (const a of this.arms) {
      const n = v[19].copy(ax).multiplyScalar(a.sg), F = v[20].copy(p.f).applyAxisAngle(ax, m ? (a.sg === m ? X2 : -X2) : 0), o = r.open[a.i], lag = r.lag ? r.lag[a.i] : 0;
      if (rig.grips) rig.grips.put(a.i, s.grip || 'flat', w * (1 - 0.65 * clamp(o / 0.25, 0, 1))); this._holder(a, 'pair', r, dt, w); a.hd.updateMatrixWorld(true);
      a.gQ.setFromRotationMatrix(this.m.makeBasis(v[21].crossVectors(F, n), F, n)); if (lag || s.heel) a.gQ.multiply(this.q[7].setFromAxisAngle(X, (lag + (s.heel || 0)) * DEG));
      if (s.on) a.hold.set(s.on[0] * -a.sg, s.on[1], s.on[2]).multiplyScalar(0.01); else a.hold.copy(a.ball);
      a.goal.copy(p.C).addScaledVector(n, -o); if (o > 0 && a.sg === m) a.goal.addScaledVector(U, o * 0.06);      // the hand that strikes comes a little from above
      this._both(a, w, s, dt);
    }
    this.stats.pair = w; return true;
  }
  /** the way of one of the two to a.goal, a.gQ */
  _both(a, w, s, dt) {
    const p = this.pr, v = this.v, rig = this.rig;
    a.gW.copy(a.hold).applyQuaternion(a.gQ).negate().add(a.goal); a.from.copy(a.hold).applyQuaternion(rig.mquat(a.hd, this.q[4])).add(rig.mpos(a.hd, v[23])); const to = v[15].copy(rig.mpos(a.hd, v[23])); p.far = Math.max(p.far, to.distanceTo(a.gW)); to.lerp(a.gW, w); const q = this._turn(a, w);
    this._solve(a, to, q, s.el === undefined ? 0.3 : s.el, dt, w); a.pull = w; a.kind = 'pair'; a.t = a.far = 0; a.r = null;
  }

  // ── from one holder to the next ──────────────────────────────────────────────────────────────────────
  /** who has hand a in this frame; rec.id: the word it is for (perform.js). When that is somebody else than before, the hand starts from where it was shown last.
   *  The fingers come first: where a fingertip lands depends on them. w: how much of the hand the new one takes at once */
  _holder(a, kind, rec, dt, w = 0) {
    const id = rec && rec.id || 0, what = rec ? rec.s : null, other = a.hk !== kind || a.own !== rec || a.what !== what || a.id !== id; a.begun = true; a.hk = kind; a.own = rec; a.what = what; a.id = id; if (dt <= 0 || !a.seen) { a.e = a.ef = 0; a.fresh = false; return; }
    if (other && (a.pp > 0.02 || w > 0.08 || kind === a.was || kind === 'palms' || a.was === 'palms')) {      // (out of nowhere a holder starts with no pull at all: nothing to ease)
      a.fresh = true; a.ef = EASE.s0; for (const j of a.joints) j.d.copy(j.s);
    }
    if (a.ef > 0) { a.ef = Math.max(0, a.ef - dt); const s = sstep(a.ef / EASE.s0, 0, 1); for (const j of a.joints) j.b.quaternion.slerp(j.d, s); }
  }
  /** after the hand was put where its holder wants it: the rest of the way from the old place, on top. It leaves with the speed it had */
  _ease(a, dt) {
    const rig = this.rig, v = this.v; if (!a.begun) this._holder(a, a.kind, null, dt, a.pull); a.begun = false; a.add.set(0, 0, 0); a.turn.identity(); a.rest = 0; if (!a.fresh && a.e <= 0) return;
    const C = this._chest(this.q[6]), Ci = this.q[7].copy(C).invert(), O = rig.mpos(rig.bones.Spine2, v[0]), W = rig.mpos(a.hd, v[1]), Q = rig.mquat(a.hd, this.q[2]), E = rig.mpos(a.lo, v[2]).sub(rig.mpos(a.up, v[3])), D = v[4];
    if (a.fresh) {
      D.copy(a.sW).sub(a.pW).divideScalar(dt); a.dW.copy(a.sW).sub(v[5].copy(W).sub(O).applyQuaternion(Ci)); a.dE.copy(a.sE); a.dQ.copy(a.sQ).multiply(this.q[3].copy(Ci).multiply(Q).invert()); if (a.dQ.w < 0) a.dQ.set(-a.dQ.x, -a.dQ.y, -a.dQ.z, -a.dQ.w);
      const l = a.dW.length(), left = a.own && a.own.left > 0 ? a.own.left : 9; a.T = clamp(Math.max(1.5 * l / EASE.v, 3 * Math.acos(Math.min(1, a.dQ.w)) / EASE.w), EASE.s0, l > 0.35 ? EASE.far : EASE.s1); a.T = Math.min(a.T, Math.max(a.T * 0.7, left)); a.go = l > 1e-3 ? clamp(D.dot(a.dW) / l * a.T / l, -3, 0) : 0; a.e = a.T; a.fresh = false;
      // from in front of the screen to the side of the monitor, or back: the straight way goes through its corner, so the hand goes round it (_round)
      a.bow = false; if ((a.kind === 'touch' || a.kind === 'pair') && rig.bones.Head) {
        const G = this._head(), x1 = D.copy(W).applyMatrix4(G).x * a.sg, y1 = D.y; D.copy(a.dW).applyQuaternion(C).add(W).applyMatrix4(G); a.oH.copy(D);
        a.bow = Math.max(y1, D.y) > -0.1 && Math.min(D.x * a.sg, x1) < CORNER.in && Math.max(D.x * a.sg, x1) > CORNER.out; if (a.bow) a.e = a.T = Math.max(a.T, Math.min(CORNER.time, Math.max(0.3, a.own && a.own.left > 0 ? a.own.left : 9)));
      }
    }
    a.e = Math.max(0, a.e - dt); const u = 1 - a.e / a.T, s = 1 + u * (a.go + u * (-3 - 2 * a.go + u * (2 + a.go))), sr = 1 - sstep(u, 0, 1); if (sr < 1e-5) return; a.rest = sr;
    const p = a.kind === 'touch' ? this._part(a, a.r.part, v[6]) : this.palmAt(a, v[6]); if (a.bow) this._round(a, W, 1 - s, u); else W.addScaledVector(D.copy(a.dW).applyQuaternion(C), s); a.wW.copy(W); E.lerp(D.copy(a.dE).applyQuaternion(C), sr);
    a.turn.copy(C).multiply(this.q[3].identity().slerp(a.dQ, sr)).multiply(Ci); Q.premultiply(a.turn);
    a.add.copy(p).negate(); this.body.chain(a.up, a.lo, a.hd, v[15].copy(W), v[14].copy(E)); rig.rotateInChar(a.hd, this.q[5].copy(Q).multiply(rig.mquat(a.hd, this.q[4]).invert())); a.up.updateMatrixWorld(true);
    a.add.add(a.kind === 'touch' ? this._part(a, a.r.part, v[6]) : this.palmAt(a, v[6]));      // settle() has to leave it that far off
  }
  /** character space -> the head's own frame, metres */
  _head() { const h = this.rig.bones.Head; return this.mh.compose(this.rig.mpos(h, this.v[25]), this.rig.mquat(h, this.q[4]), ONE).invert(); }
  /** the wrist W, k of the way (0..1) from where it was (a.oH) to where it goes: turned round the head instead of straight through it, and outside its corner in between */
  _round(a, W, k, u) {
    const G = this._head(), p = this.v[4].copy(W).applyMatrix4(G), o = a.oH, f0 = Math.atan2(o.x * a.sg, o.z), f = f0 + (Math.atan2(p.x * a.sg, p.z) - f0) * k, r0 = Math.hypot(o.x, o.z), y = o.y + (p.y - o.y) * k, S = Math.sin(f) / CORNER.side, F = Math.max(0, Math.cos(f)) / CORNER.front;
    let r = r0 + (Math.hypot(p.x, p.z) - r0) * k; r += Math.max(0, Math.pow(S * S * S * S + F * F * F * F, -0.25) - r) * sstep(Math.min(u, 1 - u), 0, 0.35);
    W.set(Math.sin(f) * r * a.sg, y, Math.cos(f) * r).applyMatrix4(G.invert());
  }
  /** a hand was called away to the hip: what both hands were at is over, and its clock with it */
  _drop() { const p = this.pr; p.t = p.far = 0; p.r = null; for (const a of this.arms) if (a.kind) { a.t = a.far = 0; a.r = null; } }
  /** engine.js, last thing in a frame: where the hands are now that everybody had his say */
  shown(dt) {
    if (!this.ok || !(dt > 0)) return; const rig = this.rig, C = this._chest(this.q[6]).invert(), O = rig.mpos(rig.bones.Spine2, this.v[0]);
    for (const a of this.arms) { a.pW.copy(a.sW); rig.mpos(a.hd, a.sW).sub(O).applyQuaternion(C); if (!a.seen) a.pW.copy(a.sW); rig.mquat(a.hd, a.sQ).premultiply(C); rig.mpos(a.lo, a.sE).sub(rig.mpos(a.up, this.v[1])).applyQuaternion(C); for (const j of a.joints) j.s.copy(j.b.quaternion); a.seen = true; }
  }

  /** radius of the trunk at a height and direction (bind pose), smooth in both */
  radius(y, ang) {
    const u = clamp((y - Y0) / DY, 0, NY - 1.001), j = Math.floor(u), f = u - j, w = (((ang / (2 * Math.PI)) * NA) % NA + NA) % NA, k = Math.floor(w) % NA, g = w - Math.floor(w), k1 = (k + 1) % NA, r = this.r;
    return (r[j * NA + k] * (1 - g) + r[j * NA + k1] * g) * (1 - f) + (r[(j + 1) * NA + k] * (1 - g) + r[(j + 1) * NA + k1] * g) * f;
  }
  /** once per frame: how the trunk has moved since the bind pose */
  _trunk() { for (const t of this.trunk) t.cur.multiplyMatrices(this.rig.modelInv, t.b.matrixWorld).multiply(t.inv); }
  /** how deep a point is inside the trunk (m, negative = outside); out = the way out */
  depth(p, out) {
    const a = this.v[14]; let best = null, at = 9;
    for (const t of this.trunk) { a.copy(p).applyMatrix4(this.m.copy(t.cur).invert()); const d = Math.abs(a.y - t.home); if (d < at) { at = d; best = t; } }
    a.copy(p).applyMatrix4(this.m.copy(best.cur).invert()); if (a.y < Y0 || a.y > Y0 + DY * (NY - 1)) return -9;
    const x = a.x, z = a.z - this.cz, l = Math.hypot(x, z) || 1e-6, d = this.radius(a.y, Math.atan2(z, x)) - l;
    if (out) out.set(x / l, 0, z / l).transformDirection(best.cur); return d;
  }

  /** move the wrist to p and turn the hand to Q (character space), the elbow staying on its side */
  _reach(a, p, Q, lift, bare) {
    const rig = this.rig, v = this.v, A = rig.mpos(a.up, v[10]), E = rig.mpos(a.lo, v[11]), pole = v[12].subVectors(E, A); if (lift) { pole.x += a.sg * lift; pole.z -= lift * 0.35; }
    const kids = a.hd.children; a.hd.children = NOBODY; this.body.chain(a.up, a.lo, a.hd, p, pole); if (Q) { const cur = rig.mquat(a.hd, this.q[4]).invert(); rig.rotateInChar(a.hd, this.q[5].copy(Q).multiply(cur)); }
    a.hd.children = kids; if (!bare) a.hd.updateMatrixWorld(true);
  }
  _fingers(a, w, bend) {
    if (w < 0.01) return; const B = this.rig.bones;
    for (const f of FINGERS) for (let j = 1; j <= 3; j++) { const b = B[a.s + 'Hand' + f + j]; if (b) this.body.local(b, X, (bend[j - 1] - turnX(b.quaternion) / DEG) * w); }
    a.hd.updateMatrixWorld(true);
  }
  /** hand i lies on something (or is about to). A hand that is only NEAR a place (free) holds nothing, nor does one still on its way there from the last place: engine.js keeps it out of the monitor like any other */
  holds(i) { const a = this.arms[i]; return this.ok && (a.kind === 'touch' && !a.r.free || a.kind === 'pair') && a.pull > 0.93 && a.rest < 0.1; }
  palmAt(a, out) { return out.copy(a.kind === 'pair' ? a.hold : a.palm).applyQuaternion(this.rig.mquat(a.hd, this.q[4])).add(this.rig.mpos(a.hd, this.v[10])); }

  /** the touch of a recorded gesture, as perform.js would ask for it */
  _clip(at, w) {
    const T = this.ct || (this.ct = { hands: [null, null], pair: null, recs: [0, 1].map(() => ({ s: null, w: 0, d: [0, 0, 0], in: 0.3, out: 0.36 })) }), v = this.v;
    for (const a of this.arms) {
      const r = T.recs[a.i], s = at.on[a.i], y = s ? this.rig.mpos(a.hd, v[0]).y - this.rig.mpos(a.up, v[1]).y : 0, up = s && w > 0.5 && y > at.over - (r.w ? 0.06 : 0);
      r.w = up ? 1 : 0; if (up) { r.s = s; if (s.slide) r.d[1] = clamp(y - s.slide, -0.05, 0.05); } T.hands[a.i] = up ? r : null;
    }
    return T;
  }
  /** opt: { clip, weight: the recorded gesture that shows and how much of him it is; flat: Pose channel; touch: { hands: [left, right], pair } the touches wanted now, or null } */
  apply(dt, opt) {
    if (!this.ok) return; const rig = this.rig, v = this.v, q = this.q; this._trunk();
    const side = ON_HIP[opt.clip] || '', flat = clamp(opt.flat || 0, 0, 1), at = AT_CLIP[opt.clip], T = at ? this._clip(at, opt.weight) : opt.touch || null, st = this.stats;
    for (const a of this.arms) {
      a.was = a.kind; a.pp = a.pull; a.pull = 0; a.kind = ''; const want = side.includes(a.s[0]) ? opt.weight || 0 : 0; a.w += (want - a.w) * (dt > 0 ? 1 - Math.exp(-dt * 9) : 1); st.hipW[a.i] = 0; if (a.w <= 0.01 && a.k <= 0.004) a.k = 0;      // (its share runs out after the gesture; cut off, the hand would step)
      if (a.w > 0.01 || a.k > 0) {
        // the spot on the waist, in the hips' frame: palm on the cloth, fingers forward and down along it
        const H = this.trunk[0], home = this.v[13].setFromMatrixPosition(this.m.copy(H.inv).invert()).y, y = home + HIP.up, ang = a.sg > 0 ? HIP.round * DEG : Math.PI - HIP.round * DEG, e = 0.12, R = this.radius(y, ang);
        const n = v[1].set(R * Math.cos(ang), 0, R * Math.sin(ang)), t = v[2].set(this.radius(y, ang + e) * Math.cos(ang + e), 0, this.radius(y, ang + e) * Math.sin(ang + e)).sub(v[3].set(this.radius(y, ang - e) * Math.cos(ang - e), 0, this.radius(y, ang - e) * Math.sin(ang - e))).normalize(); if (t.z < 0) t.negate();
        const S = v[3].set(n.x, y, n.z + this.cz).applyMatrix4(H.cur), F = v[4].copy(t); F.y -= HIP.down; F.normalize(); const N = v[5].set(-t.z * a.sg, 0, 0); N.set(-Math.abs(t.z) * a.sg, -HIP.tilt, a.sg * t.x * Math.sign(t.z || 1)); N.addScaledVector(F, -N.dot(F)).normalize();
        F.transformDirection(H.cur); N.transformDirection(H.cur); N.addScaledVector(F, -N.dot(F)).normalize();
        const Q = q[0].setFromRotationMatrix(this.m.makeBasis(v[6].crossVectors(F, N), F, N)), W = v[7].copy(a.palm).applyQuaternion(Q).negate().add(S), now = rig.mpos(a.hd, v[8]);
        const near = a.w * (1 - sstep(now.distanceTo(W), 0.16, 0.34)), w = a.k += (near - a.k) * (dt > 0 ? 1 - Math.exp(-dt * 5.5) : 1); st.hipW[a.i] = w;      // eased: a hand that swings past is not grabbed
        if (w > 0.002 && (w > a.pp || a.was !== 'touch' && a.was !== 'pair')) {      // (what holds it more keeps it)
          const hq = rig.mquat(a.hd, q[1]); hq.slerp(Q, w); this._reach(a, v[9].copy(now).lerp(W, w), hq, 0.12 * w); this._fingers(a, w, WRAP); a.goal.copy(S); a.pull = w; a.kind = 'hip'; }
      }
    }
    // both hands on each other, or each on its own place
    const [L, R] = this.arms, hip = L.kind || R.kind; st.pair = 0; if (hip) this._drop(); if (hip || !this._pair(T && T.pair, dt)) for (const a of this.arms) { if (a.kind) continue; this._touch(a, T && T.hands[a.i], dt); }
    // two palms that come near each other by themselves
    if (flat > 0.01 && L.kind !== 'pair') { this._fingers(L, flat, FLAT); this._fingers(R, flat, FLAT); }
    if (!L.pull && !R.pull) {
      const ql = rig.mquat(L.hd, q[0]), qr = rig.mquat(R.hd, q[1]), nl = v[0].set(0, 0, 1).applyQuaternion(ql), nr = v[1].set(0, 0, 1).applyQuaternion(qr), pl = this.palmAt(L, v[2]), pr = this.palmAt(R, v[3]);
      const ax = v[4].subVectors(nl, nr), face = -nl.dot(nr); if (ax.lengthSq() > 1e-4) {
        ax.normalize(); const d = v[5].subVectors(pr, pl), gap = d.dot(ax), off = Math.sqrt(Math.max(0, d.lengthSq() - gap * gap));
        const near = sstep(face, 0.45, 0.8) * (1 - sstep(Math.abs(gap), 0.05, 0.17)) * (1 - sstep(off, 0.09, 0.18)), w = near; st.pair = Math.max(st.pair, w);
        if (w > 0.002) {
          const C = v[6].addVectors(pl, pr).multiplyScalar(0.5), f = v[7].set(0, 1, 0).applyQuaternion(ql).add(v[8].set(0, 1, 0).applyQuaternion(qr)); f.addScaledVector(ax, -f.dot(ax)).normalize();
          for (const a of this.arms) {
            const n = v[8].copy(ax).multiplyScalar(a.sg), F = v[9].copy(f), Q = q[2].setFromRotationMatrix(this.m.makeBasis(v[13].crossVectors(F, n), F, n));
            const W = v[14].copy(a.palm).applyQuaternion(Q).negate().add(C), hq = rig.mquat(a.hd, q[3]).slerp(Q, w), to = v[15].copy(rig.mpos(a.hd, v[13])).lerp(W, w); this._reach(a, to, hq, 0); a.goal.copy(C); a.pull = w; a.kind = 'palms';
          }
        }
      }
    }
    for (const a of this.arms) this._ease(a, dt);
    // nothing goes into the trunk
    st.into = 0; for (const a of this.arms) { if (a.pull < 0.5) this._out(a); if (this.limits && this.limits.arms[a.i]) this.limits.arms[a.i].firm = a.kind === 'touch' || a.kind === 'pair' ? a.pull : 0; }
  }
  _out(a) {
    const v = this.v; let deep = 0; const way = v[1];
    for (const k of [0, 1, 2]) { const p = k === 0 ? this.palmAt(a, v[2]) : this.rig.mpos(k === 1 ? a.tip : a.hd, v[2]), d = this.depth(p, v[3]) + (k === 0 ? 0 : 0.012); if (d > deep) { deep = d; way.copy(v[3]); } }
    if (deep > 0.0005) { this.stats.into = Math.max(this.stats.into, deep); this._reach(a, v[4].copy(this.rig.mpos(a.hd, v[5])).addScaledVector(way, deep), null, 0); }
  }
  /** after the arms were put right: the wrist gives what the palm still misses. Returns true when an arm moved. n: the how manieth time. The first two times a placed
   *  hand is asked for the way it has to lie once more: the arm has moved, and the wrist can do now what it could not do before.
   *  On the way in or out the hand is only as far as it is (a.from: where the pose alone has it), not pulled all the way
   *  Round the corner of the monitor (a.bow) the wrist is led, not the fingertip: the hand turns slower than it travels, and a wrist that swings about its fingertip ends up in the screen */
  settle(n = 0) {
    if (!this.ok) return false; let moved = false; const v = this.v;
    for (const a of this.arms) { const l = this.limits && this.limits.arms[a.i]; if (l) l.skip = true; if (a.pull <= 0.01 || (l && l.kept && a.pull < 0.99)) continue; const placed = a.kind === 'touch' || a.kind === 'pair'; if (n > 1 && !placed) continue; if (a.kind === 'touch') this._place(a, a.rec); const at = a.kind === 'touch' ? this._part(a, a.r.part, v[2]) : this.palmAt(a, v[2]), miss = v[1]; if (placed) miss.copy(a.from).lerp(a.goal, a.pull).add(a.add).add(a.kind === 'touch' ? a.lift : NONE).sub(at).multiplyScalar(a.pull).lerp(at.copy(a.wW).sub(this.rig.mpos(a.hd, v[5])), a.bow ? sstep(a.rest, 0, 0.3) : 0); else miss.subVectors(a.goal, at).multiplyScalar(a.pull * (1 - a.rest)); if (miss.lengthSq() > (n < 2 ? 1e-8 : 2.5e-7)) { const Q = this.rig.mquat(a.hd, this.q[2]); if (n < 2 && placed) Q.slerp(this.q[8].copy(a.turn).multiply(a.gQ), a.pull); this._reach(a, v[4].copy(this.rig.mpos(a.hd, v[5])).add(miss), Q, 0, true); moved = true; if (l) l.skip = false; } }
    if (!moved && this.limits) for (const l of this.limits.arms) l.skip = false;
    return moved;
  }
  /** what is left, for tests: palm to palm and palm to cloth (m) */
  measure() { this.stats.miss = this.arms.map((a) => (a.kind === 'touch' ? this.v[1].subVectors(a.goal, this._part(a, a.r.part, this.v[2])).length() : a.kind === 'pair' ? this.v[1].subVectors(a.goal, this.palmAt(a, this.v[2])).length() : 0)); const v = this.v, L = this.arms[0], R = this.arms[1]; this._trunk(); this.stats.palms = this.palmAt(L, v[1]).distanceTo(this.palmAt(R, v[2])); this.arms.forEach((a, i) => { this.stats.hip[i] = this.depth(this.palmAt(a, v[1])); }); return this.stats; }
}

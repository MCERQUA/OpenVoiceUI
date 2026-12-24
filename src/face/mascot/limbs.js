/**
 * Arms that turn like arms. The last word on both arms, after clips, dances, gestures and the look-at have had theirs.
 *
 * Every layer before this one says where the elbow and the wrist are and how the hand is held; none of them knows how an arm is built.
 * This one keeps those places and makes the rest true:
 *   - the elbow is a hinge: the upper arm rolls until its hinge lies across the bend, and the forearm only folds around it;
 *   - turning the palm happens along the forearm (elbow end still, cuff all the way), not in the elbow and not in the wrist;
 *   - a hand turns, bends and tilts only as far as a hand can, softly near the end;
 *   - the sleeve head at the shoulder does not wring with the upper arm.
 * In a counting sign the thumb lies across the palm, its end joints only a little bent (hooked forward it looks like a stump).
 * The turning along the limbs needs helper bones: they and their share of the skin weights are added to the loaded model here, once.
 */
import { Vector3, Quaternion, Matrix4, BufferAttribute } from './three-lite.min.js?v=2';

const DEG = Math.PI / 180, PI2 = Math.PI * 2;
const X = new Vector3(1, 0, 0), Y = new Vector3(0, 1, 0), Z = new Vector3(0, 0, 1);
const SIDES = ['Left', 'Right'];
/** how fast an elbow swings round the line from shoulder to hand, at most (rad/s) */
const HINGE_SPEED = 14;
/** a wrist comes no nearer to its shoulder than this (m). A hand on its way from one place to another goes round in front of it: straight through, the line from
 *  shoulder to wrist turns right round in a frame or two and the elbow is thrown with it. (No hand that lies on its place is this near; the nearest is 16 cm) */
const NEAR = 0.12;
/** degrees from the neutral hand (thumb up, elbow bent, palm facing the body) */
export const LIMITS = { twist: 88, flex: 58, tilt: 24 };
/** the thumb stands this far out of the palm; less when it closes */
const THUMB_OUT = 32;
/** how far a thumb is folded (degrees at its middle joint) when `c` is asked for: in a loose hand it stays nearly straight, a fist (or a
 *  sign that lays it across the palm) gets all of it. The recorded hands fold it a little with the fingers, which looks squeezed */
export const thumbFold = (c) => (c <= 8 ? c : 8 + (c - 8) * sstep(c, 15, 34));
/** the thumb of a counting sign (two, three, four; hands.js says which hand and how far), across the palm: how its root is turned (rotation
 *  vector in degrees, right hand; the left one mirrored) and how far its two end joints still bend */
const TUCK = { root: [12, 8, 15], mid: 16, tip: 12 };
/** how much of the upper arm's roll the helpers in the shoulder's sleeve share out: all of it up to `from` degrees. Straight behind (180)
 *  the two ways round meet, so between the two it runs back to nothing in a straight line. The dances reach 164 */
export const sharedRoll = (roll, from = 165) => { const m = Math.abs(roll), l = from * DEG; return m <= l ? roll : Math.sign(roll) * l * Math.max(0, Math.PI - m) / (Math.PI - l); };
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const sstep = (v, a, b) => { const u = clamp((v - a) / (b - a), 0, 1); return u * u * (3 - 2 * u); };
/** 0..1 stays as it is up to 0.7, then runs into 1 without a corner */
const soft = (r) => (r <= 0.7 ? r : 0.7 + 0.3 * Math.tanh((r - 0.7) / 0.3));
/** the turn of q about its own Y, in (-pi, pi] */
const turnY = (q) => { let a = 2 * Math.atan2(q.y, q.w); if (a > Math.PI) a -= PI2; else if (a <= -Math.PI) a += PI2; return a; };
/** the same about X */
const turnX = (q) => { let a = 2 * Math.atan2(q.x, q.w); if (a > Math.PI) a -= PI2; else if (a <= -Math.PI) a += PI2; return a; };
/** The turn a forearm makes when `a` is asked for: as asked, softly held at the limit, and when more is asked than any wrist can do
 *  the turn is left out bit by bit, down to none straight behind (180). So the way round is one smooth line without a side to get stuck on. */
export const palmTurn = (a) => { const m = Math.abs(a), l = LIMITS.twist * DEG; return Math.sign(a) * soft(m / l) * l * (1 - sstep(m, 125 * DEG, Math.PI)); };

/** share the weights of `bone` over the bones of `turns` (none of the turn .. all of it, in even steps) along its length; s0..s1 = where the turning happens */
function shareWeights(mesh, bone, turns, s0, s1, len) {
  const sk = mesh.skeleton, bi = sk.bones.indexOf(bone); if (bi < 0) return;
  const ids = turns.map((b) => sk.bones.indexOf(b)), g = mesh.geometry, P = g.attributes.position, I = g.attributes.skinIndex, W = g.attributes.skinWeight, v = new Vector3(), M = new Matrix4().multiplyMatrices(sk.boneInverses[bi], mesh.bindMatrix);
  for (let i = 0; i < P.count; i++) {
    let w = 0; for (let k = 0; k < 4; k++) if (I.getComponent(i, k) === bi) w += W.getComponent(i, k);
    if (w < 1e-4) continue;
    const t = sstep(v.fromBufferAttribute(P, i).applyMatrix4(M).y / len, s0, s1), l = [];
    for (let k = 0; k < 4; k++) if (I.getComponent(i, k) !== bi && W.getComponent(i, k) > 0) l.push([I.getComponent(i, k), W.getComponent(i, k)]);
    const n = ids.length - 1, j = Math.min(n - 1, Math.floor(t * n)), x = t * n - j; l.push([ids[j], w * (1 - x)], [ids[j + 1], w * x]);
    l.sort((a, b) => b[1] - a[1]); let sum = 0; for (let k = 0; k < 4 && k < l.length; k++) sum += l[k][1];
    for (let k = 0; k < 4; k++) { I.setComponent(i, k, l[k] ? l[k][0] : 0); W.setComponent(i, k, l[k] ? l[k][1] / sum : 0); }
  }
}

export class ArmLayer {
  /** rig: the bone helpers BodyLayer uses, with the model in its bind pose or any other */
  constructor(rig) {
    this.rig = rig; const B = rig.bones, meshes = []; this.v = Array.from({ length: 10 }, () => new Vector3()); this.q = Array.from({ length: 8 }, () => new Quaternion()); this.m = new Matrix4(); this.m2 = new Matrix4();
    rig.model.traverse((o) => { if (o.isSkinnedMesh && B.LeftArm && o.skeleton.bones.includes(B.LeftArm)) meshes.push(o); });
    this.arms = []; if (!meshes.length) return;
    const sk = meshes[0].skeleton, rest = (b) => { const a = new Matrix4().copy(sk.boneInverses[sk.bones.indexOf(b.parent)]), c = new Matrix4().copy(sk.boneInverses[sk.bones.indexOf(b)]).invert(), q = new Quaternion(); a.multiply(c).decompose(new Vector3(), q, new Vector3()); return q; };
    SIDES.forEach((s, i) => {
      const up = B[s + 'Arm'], lo = B[s + 'ForeArm'], hd = B[s + 'Hand']; if (!up || !lo || !hd) return;
      const help = (p, n) => { const b = new p.constructor(); b.name = p.name + 'Turn' + n; p.add(b); return b; };
      const a = { s, sg: i ? -1 : 1, up, lo, hd, th: B[s + 'HandThumb1'], th2: B[s + 'HandThumb2'], th3: B[s + 'HandThumb3'], u0: help(up, 0), u1: help(up, 1), u2: help(up, 2), f1: help(lo, 1), f2: help(lo, 2),
        restUp: rest(up), restLo: rest(lo), restHd: rest(hd), lenU: lo.position.length(), lenF: hd.position.length(), hinge: new Vector3(), bend: 0, inUp: new Quaternion(), roll: 0, at: 0, tw0: 0, live: false, tuck: 0, h: new Vector3(), D: new Vector3(0, 1, 0), h0: new Vector3(), D0: new Vector3(0, 1, 0), room: 9, kept: false, thumbed: false, firm: 0, stats: { twist: 0, flex: 0, tilt: 0 } };
      // the hinge as the sleeve was cut: across the slight bend of the bind pose
      const f = new Vector3(0, 1, 0).applyQuaternion(a.restLo); a.bend = Math.acos(clamp(f.y, -1, 1)); a.hinge.crossVectors(Y, f).normalize();
      a.inUp.setFromRotationMatrix(this.m.makeBasis(a.hinge, Y, new Vector3().crossVectors(a.hinge, Y))).invert();
      // the bind pose's own turn of the hand, so the cuff is straight there
      const n = this.neutral(a, a.hinge, f, new Quaternion()); a.tw0 = turnY(n.invert().multiply(new Quaternion().copy(a.restLo).multiply(a.restHd)));
      this.arms.push(a);
    });
    const seen = new Set();
    for (const m of meshes) {
      if (!seen.has(m.skeleton)) { seen.add(m.skeleton); const k = m.skeleton; for (const a of this.arms) for (const [h, p] of [[a.u0, a.up], [a.u1, a.up], [a.u2, a.up], [a.f1, a.lo], [a.f2, a.lo]]) { k.bones.push(h); k.boneInverses.push(k.boneInverses[k.bones.indexOf(p)].clone()); } k.init(); }
      const g = m.geometry, n = g.attributes.position.count, I = new Uint16Array(n * 4), W = new Float32Array(n * 4);
      for (let i = 0; i < n; i++) for (let c = 0; c < 4; c++) { I[i * 4 + c] = g.attributes.skinIndex.getComponent(i, c); W[i * 4 + c] = g.attributes.skinWeight.getComponent(i, c); }
      g.setAttribute('skinIndex', new BufferAttribute(I, 4)); g.setAttribute('skinWeight', new BufferAttribute(W, 4));
      for (const a of this.arms) { shareWeights(m, a.up, [a.u0, a.u1, a.u2, a.up], 0.08, 0.8, a.lenU); shareWeights(m, a.lo, [a.lo, a.f1, a.f2], 0.15, 0.85, a.lenF); }
    }
    rig.model.updateMatrixWorld(true);
  }

  /** the neutral hand for a forearm along f, folded around hinge h: fingers on, palm to the body's middle */
  neutral(a, h, f, out) { const n = this.v[6].copy(h).multiplyScalar(a.sg).addScaledVector(f, -f.dot(h) * a.sg).normalize(); return out.setFromRotationMatrix(this.m.makeBasis(this.v[7].crossVectors(f, n), f, n)); }

  /** the thumb out of the palm; folded away, or in a counting sign across it (TUCK) */
  thumb(a) {
    const q = this.q; let cl = 10;
    if (a.th2) {
      const was = turnX(a.th2.quaternion) / DEG; cl = thumbFold(was);
      const to = cl - Math.max(0, cl - TUCK.mid) * a.tuck;
      if (Math.abs(to - was) > 0.01) a.th2.quaternion.multiply(q[6].setFromAxisAngle(X, (to - was) * DEG));
      const w3 = a.th3 ? turnX(a.th3.quaternion) : 0;
      if (w3 > 0 && (cl < was - 0.01 || a.tuck > 0)) { const c3 = cl < was ? w3 * cl / was : w3, t3 = c3 - Math.max(0, c3 - TUCK.tip * DEG) * a.tuck; a.th3.quaternion.multiply(q[6].setFromAxisAngle(X, t3 - w3)); }
    }
    q[7].setFromAxisAngle(Z, a.sg * THUMB_OUT * (1 - 0.6 * sstep(cl, 16, 40)) * DEG);
    if (a.tuck > 0) { const [x, y, z] = TUCK.root, v = this.v[6].set(x, -a.sg * y, -a.sg * z), n = v.length(); q[7].slerp(q[6].setFromAxisAngle(v.divideScalar(n), n * DEG), a.tuck); }
    a.th.quaternion.multiply(q[7]);
  }

  /** the thumb of hand h (0 left), once per frame: grips.js asks for it before it lays its shapes over the fingers; otherwise update() does it */
  thumbs(h) {
    const a = this.arms[h], across = this.rig.thumbAcross;      // hands.js FingerLayer: how far this frame's hand shape lays each thumb across the palm
    a.tuck = across ? across[h] : 0; if (across) across[h] = 0; if (a.th) this.thumb(a); a.thumbed = true;
  }
  /** again: the elbows and wrists were moved after this layer had its turn; put the arms right once more, palms and thumbs as they are */
  update(dt, again) {
    for (let h = 0; h < this.arms.length; h++) { const a = this.arms[h]; if (again && a.skip) { a.skip = false; continue; } a.skip = false; if (!again) { if (!a.thumbed) this.thumbs(h); a.thumbed = false; } this.arm(a, dt || 0, again); }
  }
  /** how hard the wrist of arm a would be asked: 1 = at its limit, for a hand held as Q on a forearm along f, the upper arm along u */
  strain(a, u, f, Q) {
    const h = this.v[5].crossVectors(u, f); if (h.lengthSq() < 1e-6) return 0; h.normalize();
    const rel = this.neutral(a, h, f, this.q[4]).invert().multiply(Q); if (rel.w < 0) rel.set(-rel.x, -rel.y, -rel.z, -rel.w);
    const tw = turnY(rel), S = rel.premultiply(this.q[6].setFromAxisAngle(Y, -tw)); if (S.w < 0) S.set(-S.x, -S.y, -S.z, -S.w);
    const sn = Math.hypot(S.x, S.z), ang = sn > 1e-6 ? 2 * Math.atan2(sn, S.w) / DEG / sn : 0;
    return Math.max(Math.abs(tw) / (LIMITS.twist * DEG), Math.hypot(ang * S.x / LIMITS.flex, ang * S.z / LIMITS.tilt));
  }

  arm(a, dt, again) {
    const rig = this.rig, v = this.v, q = this.q, L = LIMITS;
    const A = rig.mpos(a.up, v[0]), E = rig.mpos(a.lo, v[1]), W = rig.mpos(a.hd, v[2]), hq = rig.mquat(a.hd, q[0]), uq = rig.mquat(a.up, q[1]), pq = rig.mquat(a.up.parent, q[2]).invert();
    const l1 = E.distanceTo(A), l2 = W.distanceTo(E), far = W.distanceTo(A), u = v[3].subVectors(E, A).normalize(), f = v[4].subVectors(W, E).normalize(); let th = Math.acos(clamp(u.dot(f), -1, 1));
    if (!again) a.kept = far < NEAR;      // (contact.js then leaves a hand that is not on its place yet as it is: asking for it again only pushes against this)
    if (far < NEAR) {      // out of the shoulder: towards the front, a little outward and down
      const side = v[6].subVectors(rig.mpos(this.arms[0].up, v[6]), rig.mpos(this.arms[1].up, v[7])).normalize(), way = v[9].crossVectors(side, Y).normalize().addScaledVector(side, 0.25 * a.sg).addScaledVector(Y, -0.2).normalize();
      W.sub(A).addScaledVector(way, NEAR - far).setLength(NEAR).add(A); th = Math.acos(clamp((NEAR * NEAR - l1 * l1 - l2 * l2) / (2 * l1 * l2), -1, 1));
    }
    // the hinge lies across the bend; a straight arm has no bend to go by and keeps the roll it was given. An arm that goes through straight and bends to the
    // other side would throw its elbow round in one frame: the hinge turns with HINGE_SPEED at most. Hand and shoulder stay where they are, whatever
    // the hinge does: the arm is built on the line between them
    const D = v[8].subVectors(W, A).normalize(), h = v[5].copy(a.hinge).applyQuaternion(uq), k = sstep(th, 6 * DEG, 24 * DEG); h.addScaledVector(D, -h.dot(D)).normalize();
    if (k > 0) { const c = v[6].crossVectors(u, f).normalize(), t = Math.atan2(v[7].crossVectors(h, c).dot(D), h.dot(c)); h.applyQuaternion(q[6].setFromAxisAngle(D, t * k)); }
    // (every pass of a frame is measured against the frame before: a later pass may not take the elbow further than the first)
    if (!again) { a.h0.copy(a.h); a.D0.copy(a.D); a.room = a.live && dt > 0 ? HINGE_SPEED * dt : 9; }
    if (a.room < 9) {
      const was = v[6].copy(a.h0).applyQuaternion(q[6].setFromUnitVectors(a.D0, D)); was.addScaledVector(D, -was.dot(D)).normalize();
      const t = Math.atan2(v[7].crossVectors(h, was).dot(D), h.dot(was)); if (Math.abs(t) > a.room) h.applyQuaternion(q[6].setFromAxisAngle(D, t - Math.sign(t) * a.room));
    }
    a.h.copy(h); a.D.copy(D);
    u.copy(D).applyQuaternion(q[6].setFromAxisAngle(h, -Math.atan2(l2 * Math.sin(th), l1 + l2 * Math.cos(th)))); f.copy(u).applyQuaternion(q[6].setFromAxisAngle(h, th));
    const Q = q[3].setFromRotationMatrix(this.m.makeBasis(h, u, v[6].crossVectors(h, u))).multiply(a.inUp);
    a.up.quaternion.copy(pq).multiply(Q);
    a.lo.quaternion.setFromAxisAngle(a.hinge, th - a.bend).multiply(a.restLo);
    // the hand, seen from the neutral one: first the turn of the forearm, then the bend of the wrist
    const N = this.neutral(a, h, f, q[4]), rel = q[5].copy(N).invert().multiply(hq); if (rel.w < 0) rel.set(-rel.x, -rel.y, -rel.z, -rel.w);
    let tw = turnY(rel);
    const S = rel.premultiply(q[6].setFromAxisAngle(Y, -tw)); if (S.w < 0) S.set(-S.x, -S.y, -S.z, -S.w);
    const sn = Math.hypot(S.x, S.z), ang = 2 * Math.atan2(sn, S.w) / DEG, fx = sn > 1e-6 ? ang * S.x / sn : 0, tz = sn > 1e-6 ? ang * S.z / sn : 0;
    let r = Math.hypot(fx / L.flex, tz / L.tilt); const hard = r > 1 ? 1 / r : 1, c = again ? hard : r > 1e-6 ? soft(r) / r * (1 - a.firm) + hard * a.firm : 1;      // softened once, not twice
    tw = again ? a.at : palmTurn(tw) * (1 - a.firm) + clamp(tw, -L.twist * DEG, L.twist * DEG) * a.firm;      // firm: a hand that lies on something (contact.js) is held as it has to lie, up to the limit itself
    // a hand asked to be on the other side in one frame takes a moment to get there
    if (!again && a.live && dt > 0) { const m = 14 * dt; tw = a.at + clamp(tw - a.at, -m, m); } a.at = tw; a.live = true;
    const fl = fx * c, ti = tz * c, an = Math.hypot(fl, ti) * DEG; if (an > 1e-6) q[7].setFromAxisAngle(v[6].set(fl * DEG / an, 0, ti * DEG / an), an); else q[7].identity();
    const H = N.multiply(q[6].setFromAxisAngle(Y, tw)).multiply(q[7]);
    a.hd.quaternion.copy(Q.multiply(a.lo.quaternion).invert().multiply(H));
    a.stats.twist = tw / DEG; a.stats.flex = fl; a.stats.tilt = ti;
    // the skin along the way
    const d = tw - a.tw0; a.f1.quaternion.setFromAxisAngle(Y, d * 0.5); a.f2.quaternion.setFromAxisAngle(Y, d);
    a.roll = turnY(q[6].copy(a.restUp).invert().multiply(a.up.quaternion));
    // the roll is let in by thirds: between neighbours the skin turns a third of it, and keeps its thickness
    const sh = sharedRoll(a.roll);
    a.u0.quaternion.setFromAxisAngle(Y, -a.roll); a.u1.quaternion.setFromAxisAngle(Y, -sh * 2 / 3); a.u2.quaternion.setFromAxisAngle(Y, -sh / 3);
    a.up.updateMatrixWorld(true);
  }
}

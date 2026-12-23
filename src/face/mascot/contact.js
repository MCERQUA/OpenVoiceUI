/**
 * Contact: hands that touch what they are meant to touch.
 *
 * Every layer before this one places a hand in the air. Here it gets something to land on, measured from the model itself once:
 *   - the trunk is a solid: its outline (jacket included) as a radius per height and direction; no palm, finger or wrist goes into it;
 *   - a hand that a recorded gesture puts beside the hip is laid on the waist: palm on the cloth, fingers round the front, thumb behind;
 *   - two palms that come together meet: flat on each other, exactly at the surface, neither through each other nor short of it.
 * Runs between the poses and ArmLayer (which makes the arm behind the hand true) and once more after it to take up what is left.
 */
import { Vector3, Quaternion, Matrix4 } from './three-lite.min.js?v=2';

const DEG = Math.PI / 180, X = new Vector3(1, 0, 0), SIDES = ['Left', 'Right'], FINGERS = ['Index', 'Middle', 'Ring', 'Pinky'];
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const sstep = (v, a, b) => { const u = clamp((v - a) / (b - a), 0, 1); return u * u * (3 - 2 * u); };
const turnX = (q) => { let a = 2 * Math.atan2(q.x, q.w); if (a > Math.PI) a -= 2 * Math.PI; else if (a <= -Math.PI) a += 2 * Math.PI; return a; };

/** recorded gestures with a hand on the hip: which side ('L', 'R', 'LR') */
export const ON_HIP = { proud: 'LR', pose_logo: 'LR', point_up: 'L', notice: 'L', spin: 'L', wave_bye: 'R', phone_call: 'R' };
/** the place on the waist: height above the hip joint (m), degrees round from the side to the front; how the palm and fingers lie there */
const HIP = { up: 0.075, round: 14, down: 0.42, tilt: 0.3 };
/** finger bends (deg, three joints): opened flat, and round a waist */
const FLAT = [3, 5, 3], WRAP = [16, 20, 12];
const Y0 = 0.78, DY = 0.03, NY = 25, NA = 24;

export class ContactLayer {
  /** rig: the bone helpers; body: BodyLayer (its two-bone reach). Call it with the model in its bind pose. */
  constructor(rig, body) {
    this.rig = rig; this.body = body; const B = rig.bones; this.ok = false;
    this.v = Array.from({ length: 16 }, () => new Vector3()); this.q = Array.from({ length: 6 }, () => new Quaternion()); this.m = new Matrix4();
    this.stats = { palms: 9, hip: [9, 9], pair: 0, hipW: [0, 0], into: 0 };
    if (!B.Hips || !B.Spine2 || !SIDES.every((s) => B[s + 'Arm'] && B[s + 'ForeArm'] && B[s + 'Hand'])) return;
    this.trunk = ['Hips', 'Spine', 'Spine1', 'Spine2'].filter((n) => B[n]).map((n) => ({ b: B[n], inv: new Matrix4(), cur: new Matrix4() }));
    rig.refreshModelInv(); const all = new Set(this.trunk.map((t) => t.b.name)), r = new Float32Array(NY * NA), p = this.v[0], hand = [[], []]; let zl = 9, zh = -9;
    for (const t of this.trunk) t.inv.multiplyMatrices(rig.modelInv, t.b.matrixWorld).invert();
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
    this.arms = SIDES.map((s, i) => { let z = 0.02; for (const a of hand[i]) if (Math.abs(a[0]) < 0.025 && a[1] > 0.06 && a[1] < 0.1) z = Math.max(z, a[2]); return { s, i, k: 0, sg: i ? -1 : 1, up: B[s + 'Arm'], lo: B[s + 'ForeArm'], hd: B[s + 'Hand'], tip: B[s + 'HandMiddle3'] || B[s + 'Hand'], palm: new Vector3(0, 0.08, z), w: 0, goal: new Vector3(), pull: 0 }; });
    this.ok = true;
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
    for (const t of this.trunk) { a.copy(p).applyMatrix4(this.m.copy(t.cur).invert()); const h = t.home === undefined ? (t.home = this.v[13].setFromMatrixPosition(this.m.copy(t.inv).invert()).y + 0.06) : t.home, d = Math.abs(a.y - h); if (d < at) { at = d; best = t; } }
    a.copy(p).applyMatrix4(this.m.copy(best.cur).invert()); if (a.y < Y0 || a.y > Y0 + DY * (NY - 1)) return -9;
    const x = a.x, z = a.z - this.cz, l = Math.hypot(x, z) || 1e-6, d = this.radius(a.y, Math.atan2(z, x)) - l;
    if (out) out.set(x / l, 0, z / l).transformDirection(best.cur); return d;
  }

  /** move the wrist to p and turn the hand to Q (character space), the elbow staying on its side */
  _reach(a, p, Q, lift) {
    const rig = this.rig, v = this.v, A = rig.mpos(a.up, v[10]), E = rig.mpos(a.lo, v[11]), pole = v[12].subVectors(E, A); if (lift) { pole.x += a.sg * lift; pole.z -= lift * 0.35; }
    this.body.chain(a.up, a.lo, a.hd, p, pole); if (Q) { const cur = rig.mquat(a.hd, this.q[4]).invert(); rig.rotateInChar(a.hd, this.q[5].copy(Q).multiply(cur)); }
    a.up.updateMatrixWorld(true);
  }
  _fingers(a, w, bend) {
    if (w < 0.01) return; const B = this.rig.bones;
    for (const f of FINGERS) for (let j = 1; j <= 3; j++) { const b = B[a.s + 'Hand' + f + j]; if (b) this.body.local(b, X, (bend[j - 1] - turnX(b.quaternion) / DEG) * w); }
    a.hd.updateMatrixWorld(true);
  }
  palmAt(a, out) { return out.copy(a.palm).applyQuaternion(this.rig.mquat(a.hd, this.q[4])).add(this.rig.mpos(a.hd, this.v[10])); }

  /** opt: { clip, weight: the recorded gesture that shows and how much of him it is; flat, clap: Pose channels } */
  apply(dt, opt) {
    if (!this.ok) return; const rig = this.rig, v = this.v, q = this.q; this._trunk();
    const side = ON_HIP[opt.clip] || '', flat = clamp(opt.flat || 0, 0, 1), clap = clamp(opt.clap || 0, 0, 1), st = this.stats;
    for (const a of this.arms) {
      a.pull = 0; const want = side.includes(a.s[0]) ? opt.weight || 0 : 0; a.w += (want - a.w) * (dt > 0 ? 1 - Math.exp(-dt * 9) : 1); st.hipW[a.i] = 0; if (a.w <= 0.01) a.k = 0;
      if (a.w > 0.01) {
        // the spot on the waist, in the hips' frame: palm on the cloth, fingers forward and down along it
        const H = this.trunk[0], home = this.v[13].setFromMatrixPosition(this.m.copy(H.inv).invert()).y, y = home + HIP.up, ang = a.sg > 0 ? HIP.round * DEG : Math.PI - HIP.round * DEG, e = 0.12, R = this.radius(y, ang);
        const n = v[1].set(R * Math.cos(ang), 0, R * Math.sin(ang)), t = v[2].set(this.radius(y, ang + e) * Math.cos(ang + e), 0, this.radius(y, ang + e) * Math.sin(ang + e)).sub(v[3].set(this.radius(y, ang - e) * Math.cos(ang - e), 0, this.radius(y, ang - e) * Math.sin(ang - e))).normalize(); if (t.z < 0) t.negate();
        const S = v[3].set(n.x, y, n.z + this.cz).applyMatrix4(H.cur), F = v[4].copy(t); F.y -= HIP.down; F.normalize(); const N = v[5].set(-t.z * a.sg, 0, 0); N.set(-Math.abs(t.z) * a.sg, -HIP.tilt, a.sg * t.x * Math.sign(t.z || 1)); N.addScaledVector(F, -N.dot(F)).normalize();
        F.transformDirection(H.cur); N.transformDirection(H.cur); N.addScaledVector(F, -N.dot(F)).normalize();
        const Q = q[0].setFromRotationMatrix(this.m.makeBasis(v[6].crossVectors(F, N), F, N)), W = v[7].copy(a.palm).applyQuaternion(Q).negate().add(S), now = rig.mpos(a.hd, v[8]);
        const near = a.w * (1 - sstep(now.distanceTo(W), 0.16, 0.34)), w = a.k += (near - a.k) * (dt > 0 ? 1 - Math.exp(-dt * 8) : 1); st.hipW[a.i] = w;      // eased: a hand that swings past is not grabbed
        if (w > 0.002) { const hq = rig.mquat(a.hd, q[1]); hq.slerp(Q, w); this._reach(a, v[9].copy(now).lerp(W, w), hq, 0.12 * w); this._fingers(a, w, WRAP); a.goal.copy(S); a.pull = w; }
      }
    }
    // the two palms
    const [L, R] = this.arms; st.pair = 0;
    if (flat > 0.01) { this._fingers(L, flat, FLAT); this._fingers(R, flat, FLAT); }
    if (!L.pull && !R.pull) {
      const ql = rig.mquat(L.hd, q[0]), qr = rig.mquat(R.hd, q[1]), nl = v[0].set(0, 0, 1).applyQuaternion(ql), nr = v[1].set(0, 0, 1).applyQuaternion(qr), pl = this.palmAt(L, v[2]), pr = this.palmAt(R, v[3]);
      const ax = v[4].subVectors(nl, nr), face = -nl.dot(nr); if (ax.lengthSq() > 1e-4) {
        ax.normalize(); const d = v[5].subVectors(pr, pl), gap = d.dot(ax), off = Math.sqrt(Math.max(0, d.lengthSq() - gap * gap));
        const near = sstep(face, 0.45, 0.8) * (1 - sstep(Math.abs(gap), 0.05, 0.17)) * (1 - sstep(off, 0.09, 0.18)), w = Math.max(near, clap); st.pair = w;
        if (w > 0.002) {
          if (near < 0.99 && clap > 0) { const c = v[6].set(-1, 0, 0).transformDirection(this.trunk[this.trunk.length - 1].cur); ax.lerp(c, clap).normalize(); }      // a clap meets in front of the chest, square to it
          const C = v[6].addVectors(pl, pr).multiplyScalar(0.5), f = v[7].set(0, 1, 0).applyQuaternion(ql).add(v[8].set(0, 1, 0).applyQuaternion(qr)); f.addScaledVector(ax, -f.dot(ax)).normalize();
          for (const a of this.arms) {
            const n = v[8].copy(ax).multiplyScalar(a.sg), F = v[9].copy(f).applyAxisAngle(ax, a.sg * 7 * DEG), Q = q[2].setFromRotationMatrix(this.m.makeBasis(v[13].crossVectors(F, n), F, n));
            const W = v[14].copy(a.palm).applyQuaternion(Q).negate().add(C), hq = rig.mquat(a.hd, q[3]).slerp(Q, w), to = v[15].copy(rig.mpos(a.hd, v[13])).lerp(W, w); this._reach(a, to, hq, 0); a.goal.copy(C); a.pull = w;
          }
        }
      }
    }
    // nothing goes into the trunk
    st.into = 0; for (const a of this.arms) if (a.pull < 0.5) this._out(a);
  }
  _out(a) {
    const v = this.v; let deep = 0; const way = v[1];
    for (const k of [0, 1, 2]) { const p = k === 0 ? this.palmAt(a, v[2]) : this.rig.mpos(k === 1 ? a.tip : a.hd, v[2]), d = this.depth(p, v[3]) + (k === 0 ? 0 : 0.012); if (d > deep) { deep = d; way.copy(v[3]); } }
    if (deep > 0.0005) { this.stats.into = Math.max(this.stats.into, deep); this._reach(a, v[4].copy(this.rig.mpos(a.hd, v[5])).addScaledVector(way, deep), null, 0); }
  }
  /** after the arms were put right: the wrist gives what the palm still misses. Returns true when an arm moved. */
  settle() {
    if (!this.ok) return false; let moved = false; const v = this.v;
    for (const a of this.arms) if (a.pull > 0.01) { const miss = v[1].subVectors(a.goal, this.palmAt(a, v[2])).multiplyScalar(a.pull); if (miss.lengthSq() > 1e-8) { this._reach(a, v[4].copy(this.rig.mpos(a.hd, v[5])).add(miss), this.rig.mquat(a.hd, this.q[2]), 0); moved = true; } }
    return moved;
  }
  /** what is left, for tests: palm to palm and palm to cloth (m) */
  measure() { const v = this.v, L = this.arms[0], R = this.arms[1]; this._trunk(); this.stats.palms = this.palmAt(L, v[1]).distanceTo(this.palmAt(R, v[2])); this.arms.forEach((a, i) => { this.stats.hip[i] = this.depth(this.palmAt(a, v[1])); }); return this.stats; }
}

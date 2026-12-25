/**
 * BodyLayer: turns a Pose (pose.js) into bone rotations on the character, with the feet planted.
 *
 * Every body movement starts from the floor. The feet are held where they stand, the pelvis moves over them, both legs are
 * solved to reach (so knees bend and hips tilt by themselves), and only then do spine, arms and head follow. A foot changes
 * place in one way only: it lifts, travels and lands, and it leaves the floor when the other one stands. That covers the clips too: when a clip cross-fades into another stance he
 * takes a small step instead of sliding, and a motion-captured dance keeps its own steps but cannot skate.
 *
 * Works on any object with the Rig's bone helpers (engine.js; tests/js/mascot-harness.mjs drives it in Node).
 */
import { Vector3, Quaternion, Matrix4 } from './three-lite.min.js?v=2';

const DEG = Math.PI / 180;
const X = new Vector3(1, 0, 0), Y = new Vector3(0, 1, 0), Z = new Vector3(0, 0, 1);
const SIDES = ['Left', 'Right'];
const FINGERS = ['Index', 'Middle', 'Ring', 'Pinky'];
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const smooth = (u) => u * u * (3 - 2 * u);
/** there and back again without a corner at either end: his weight starts from rest */
const arc = (u) => Math.sin(Math.PI * smooth(u));
/** x where it is above 0, 0 where it is far below, and a bend of 2 m around it instead of a corner */
const bend = (x, m) => (x >= m ? x : x <= -m ? 0 : (x + m) * (x + m) / (4 * m));
/** clips whose feet pivot or leave the floor on purpose: the lock lets go */
const FREE_FEET = new Set(['spin', 'hang', 'fall', 'land', 'balance', 'peek_in', 'peek_pose', 'walk']);
/** clips in which he is in the air on purpose; in all others at least one shoe is on the floor */
const AIR = new Set(['hang', 'fall', 'land']);
const PLANT = { up: 0.032, stepAt: 0.05, stepTime: 0.3, stepLift: 0.055, follow: 0.5 };
/** how far his trunk leans over to the side of the pelvis: as it is up to `free` degrees, then softly held under `most`. Some dancers went to 38; with his short neck
 *  and a head that stays level that is a doll folded over at the waist */
const SIDE = { free: 9, most: 17 };

export class BodyLayer {
  constructor(rig) {
    this.rig = rig;
    const B = rig.bones;
    const n = () => new Vector3(), q = () => new Quaternion();
    this.feet = SIDES.map((s, i) => ({
      s, sign: i ? -1 : 1, clip: n(), clipQ: q(), hip: n(), knee: n(), toe: n(), lock: n(), has: false, down: true, off: n(), last: n(), lastDown: true,
      step: 0, from: n(), tgt: n(), q: q(), restAnkle: 0.14, restToe: 0.035,
      up: 0, wait: 0, err: 0, weight: 0, hold: false, flat: 0, restQ: q(), restYaw: 0, yaw: 0, mx: 0, mz: 0, ml: 0, toeQ: q(), heelAt: n(), ballAt: n(), tipAt: n(), thighFront: n(), shinFront: n(),
    }));
    this.v = Array.from({ length: 14 }, n); this.q = Array.from({ length: 8 }, q); this.m = new Matrix4();
    this.chestRest = q(); this.hipsPos = new Vector3(); this.drop = 0; this.fall = 0; this.loose = 0; this.side = 0; this.free = 0; this.air = 0; this.limitX = 0; this.reach = 0.9965;
    this.stats = { steps: 0, maxDropMm: 0, reach: 0 };
    if (B.Hips) this.hipsPos.copy(B.Hips.position);
    rig.refreshModelInv();
    for (const f of this.feet) {
      f.restAnkle = rig.mpos(B[f.s + 'Foot'], this.v[0]).y; f.restToe = rig.mpos(B[f.s + 'ToeBase'], this.v[0]).y;
      this.sole(f);
    }
    if (B.Spine2) rig.mquat(B.Spine2, this.chestRest).invert();
    this.fingerRest = [];
    this.trunk = ['Hips', 'Spine', 'Spine1', 'Spine2', 'Neck'].filter((k) => B[k]).map((k) => [B[k], B[k].quaternion.clone()]);
  }

  /** the shoe's sole (heel, ball, toe cap) and the front of thigh and shin, each in its own bone's frame, from the bind pose */
  sole(f) {
    const rig = this.rig, B = rig.bones, a = rig.mpos(B[f.s + 'Foot'], this.v[1]), t = rig.mpos(B[f.s + 'ToeBase'], this.v[2]), q = this.q[0], d = this.v[3].subVectors(t, a); d.y = 0; d.normalize();
    rig.mquat(B[f.s + 'Foot'], f.restQ); f.restYaw = Math.atan2(d.x, d.z);
    rig.mquat(B[f.s + 'Foot'], q).invert();
    f.heelAt.copy(d).multiplyScalar(-0.055); f.heelAt.y = -a.y; f.heelAt.applyQuaternion(q);
    f.ballAt.subVectors(t, a); f.ballAt.y = -a.y; f.ballAt.applyQuaternion(q);
    f.tipAt.copy(d).multiplyScalar(0.085); f.tipAt.y = -t.y; f.tipAt.applyQuaternion(rig.mquat(B[f.s + 'ToeBase'], q).invert());
    f.thighFront.copy(Z).applyQuaternion(rig.mquat(B[f.s + 'UpLeg'], q).invert()); f.shinFront.copy(Z).applyQuaternion(rig.mquat(B[f.s + 'Leg'], q).invert());
  }

  /** height of the shoe's lowest point over the floor when its foot is where f.tgt and f.q put it */
  clearance(f) {
    const v = this.v[8], ball = this.v[7].copy(f.ballAt).applyQuaternion(f.q).y, heel = v.copy(f.heelAt).applyQuaternion(f.q).y;
    const tq = this.q[5].copy(f.q).multiply(f.toeQ); if (f.heel > 1e-4) tq.premultiply(this.q[6].setFromAxisAngle(X, -f.heel));      // on the ball of the foot the toes stay flat
    const base = this.v[6].copy(f.ballAt).applyQuaternion(f.q); base.y += f.restToe;
    return f.tgt.y + Math.min(ball, heel, base.y + v.copy(f.tipAt).applyQuaternion(tq).y);
  }

  /** read the clip's own feet, before anything procedural touches the skeleton */
  readClip() {
    const rig = this.rig, B = rig.bones;
    for (const f of this.feet) {
      rig.mpos(B[f.s + 'Foot'], f.clip); rig.mquat(B[f.s + 'Foot'], f.clipQ); rig.mpos(B[f.s + 'UpLeg'], f.hip); rig.mpos(B[f.s + 'Leg'], f.knee); rig.mpos(B[f.s + 'ToeBase'], f.toe);
      rig.mquat(B[f.s + 'ToeBase'], f.toeQ).premultiply(this.q[0].copy(f.clipQ).invert());
    }
  }

  local(bone, axis, deg) { if (bone && deg) bone.quaternion.multiply(this.q[7].setFromAxisAngle(axis, deg * DEG)); }

  /** rotate `up`, `lo` so the end bone lands on target; pole = where the middle joint points. Lengths come from the bones. */
  chain(up, lo, end, target, pole) {
    const rig = this.rig, v = this.v, a = v[0], b = v[1], c = v[2], d = v[3], nn = v[4], e = v[5], q = this.q[0];
    rig.mpos(up, a); rig.mpos(lo, b); rig.mpos(end, c);
    const l1 = a.distanceTo(b), l2 = b.distanceTo(c);
    d.subVectors(target, a); let dist = d.length(); if (dist < 1e-6) return;
    d.divideScalar(dist); dist = clamp(dist, Math.abs(l1 - l2) + 1e-4, (l1 + l2) * 0.9992);
    nn.copy(pole).addScaledVector(d, -pole.dot(d)); if (nn.lengthSq() < 1e-9) return; nn.normalize();
    const cosA = clamp((l1 * l1 + dist * dist - l2 * l2) / (2 * l1 * dist), -1, 1), sinA = Math.sqrt(1 - cosA * cosA);
    e.copy(a).addScaledVector(d, l1 * cosA).addScaledVector(nn, l1 * sinA);
    rig.rotateInChar(up, q.setFromUnitVectors(v[6].subVectors(b, a).normalize(), v[7].subVectors(e, a).normalize()));
    rig.mpos(lo, b); rig.mpos(end, c); v[8].copy(a).addScaledVector(d, dist);
    rig.rotateInChar(lo, q.setFromUnitVectors(v[6].subVectors(c, b).normalize(), v[7].subVectors(v[8], b).normalize()));
  }

  /** A leg folds at the knee and nowhere else: thigh and shin roll about their own length until their fronts look the way the knee points.
   *  (chain() only swings them there; with the feet turned a quarter the trousers' knee stayed behind, and the leg looked bent backwards.) */
  hinge(f, up, lo, end, target, pole) {
    const rig = this.rig, v = this.v, q = this.q[0], q1 = this.q[1];
    const roll = (bone, a, b, front) => {
      const ax = v[6].subVectors(b, a).normalize(), have = v[7].copy(front).applyQuaternion(rig.mquat(bone, q1)), want = v[8].copy(pole);
      have.addScaledVector(ax, -have.dot(ax)); want.addScaledVector(ax, -want.dot(ax)); if (have.lengthSq() < 0.02 || want.lengthSq() < 0.02) return;
      rig.rotateInChar(bone, q.setFromAxisAngle(ax, Math.atan2(v[3].crossVectors(have, want).dot(ax), have.dot(want))));
    };
    const a = rig.mpos(up, v[0]), b = rig.mpos(lo, v[1]); roll(up, a, b, f.thighFront);
    const c = rig.mpos(end, v[2]); rig.rotateInChar(lo, q.setFromUnitVectors(v[6].subVectors(c, b).normalize(), v[7].subVectors(target, b).normalize()));
    rig.mpos(end, c); roll(lo, b, c, f.shinFront);
  }

  /** where each foot goes this frame (model space), stepping when its place has moved */
  plantFeet(P, dt, clipName, fading) {
    const M = this.rig.model.matrixWorld, inv = this.rig.modelInv, want = this.v[9], w = this.v[10];
    this.free += ((FREE_FEET.has(clipName) ? 1 : 0) - this.free) * Math.min(1, dt * 7);
    this.air += ((AIR.has(clipName) ? 1 : 0) - this.air) * Math.min(1, dt * 12);
    for (let i = 0; i < 2; i++) {
      const f = this.feet[i], o = this.feet[1 - i], k = i ? 'R_' : 'L_';
      const airborne = f.clip.y > f.restAnkle + PLANT.up && f.toe.y > f.restToe + PLANT.up * 0.45;
      // the place the foot wants: the clip's own spot + the stance the move asks for, kept in scene space so a turning body cannot drag it
      want.copy(f.clip); want.x += P[k + 'sx']; want.z += P[k + 'sz']; want.y = f.restAnkle;
      const moved = f.has ? Math.hypot(f.clip.x - f.last.x, f.clip.z - f.last.z) / Math.max(dt, 1e-3) : 0;
      f.last.copy(f.clip);
      want.applyMatrix4(M);
      if (!f.has) { f.lock.copy(want); f.has = true; }
      f.err = Math.hypot(f.lock.x - want.x, f.lock.z - want.z); f.weight = -Math.abs(f.tgt.x - this.rig.bones.Hips.position.x);      // the shoe with less of him on it goes first
      const goes = airborne || (moved > PLANT.follow && !fading), rec = !fading && clipName.startsWith('dance_'), far = f.err > (f.hold ? 0.03 : rec ? 0.045 : 0.06);
      // one foot at a time: it goes when the other one stands (or when that takes too long)
      const turn = o.step <= 0 && o.up < 0.012 && o.ml < 0.004, may = (turn && !(o.err > PLANT.stepAt && f.err > 0 && o.weight < f.weight - 0.02)) || f.wait > 0.5;
      // the dancer takes his own step while the other shoe is still on its way to its new place: this one stays down until that one has landed
      if ((f.rec || f.goes || f.hold) && o.step > 0 && (f.hold || moved > 0.2 || airborne)) { f.hold = true; f.rec = false; } else if (f.hold && o.step <= 0) f.hold = false;
      const asks = f.step <= 0 && (f.hold || (far && ((rec && !f.rec) || (!rec && goes && !f.goes))));
      if (asks && may && !f.hold) { f.from.copy(f.lock); f.step = 1; f.wait = 0; this.stats.steps++; }      // it stands somewhere else: it steps over, it never snaps
      const stay = asks && (f.hold || !may); f.goes = goes && f.step <= 0 && !stay; f.flat += ((stay || (fading && o.step > 0 && f.step <= 0 && !f.goes) ? 1 : 0) - f.flat) * (1 - Math.exp(-dt * 25));
      if (stay) { f.wait += dt; f.down = true; f.rec = false; }      // stands where it stood until it is its turn
      else if (rec && f.step <= 0) {
        // a recorded dance knows its own footwork (the ankle rolls over planted toes): follow it, shifted by what he stood off by when it
        // took over; the shift wears off in the air only, so a planted foot never creeps
        if (!f.rec) { f.rec = true; f.off.subVectors(f.lock, want); f.off.y = 0; }
        if (airborne) f.off.multiplyScalar(Math.exp(-dt * 9));
        f.lock.copy(want).add(f.off); f.down = !airborne;
      } else if (goes && f.step <= 0) {      // the clip itself is moving this foot: go with it, easing out any offset
        f.rec = false;
        const keep = Math.exp(-dt * 9);
        f.off.subVectors(f.lock, want).multiplyScalar(keep); f.off.y = 0;
        if (f.off.length() > 0.06) f.off.setLength(0.06);
        f.lock.copy(want).add(f.off); f.down = !airborne;
      } else if (f.step > 0) {
        f.rec = false;
        f.step = Math.max(0, f.step - dt / PLANT.stepTime);
        f.lock.lerpVectors(f.from, want, smooth(1 - f.step));
      } else {
        f.down = true; f.rec = false;
        const scale = this.rig.model.scale.x, err = Math.hypot(f.lock.x - want.x, f.lock.z - want.z) / scale;
        if (err <= PLANT.stepAt) f.wait = 0;
        else if (may && !(o.clip.y > o.restAnkle + 0.06)) { f.from.copy(f.lock); f.step = 1; f.wait = 0; this.stats.steps++; }
        else if (err > 0.16) f.wait += dt;
      }
      // the footwork of a move goes by the same rule: a foot travels in the air, and only while the other one stands. When the move changes sides both
      // are asked to cross at once: then one waits and follows with a step of its own
      const ex = P[k + 'fx'] - f.mx, ez = P[k + 'fz'] - f.mz, off = Math.hypot(ex, ez), mine = turn || f.ml >= 0.004 || f.step > 0;
      f.ml += ((mine ? Math.max(0, P[k + 'fl']) : 0) - f.ml) * (1 - Math.exp(-dt * 40));
      if (mine && off > 1e-4) {
        if (f.ml > 0.01 || f.step > 0) { const g = 1 - Math.exp(-dt * 20); f.mx += ex * g; f.mz += ez * g; }
        else if (off > 0.015) { f.from.copy(f.lock); f.step = 1; f.wait = 0; this.stats.steps++; }
      }
      w.copy(f.lock).applyMatrix4(inv);
      const lift = f.step > 0 ? Math.sin(Math.PI * (1 - f.step)) * PLANT.stepLift : 0, a = this.free;
      f.tgt.set(w.x + (f.clip.x - w.x) * a + f.mx, f.clip.y + Math.max(lift, f.ml), w.z + (f.clip.z - w.z) * a + f.mz);
      // rolling over the heel or the ball of the foot
      const toe = Math.max(0, P[k + 'toe']) * DEG, heel = (Math.max(0, P[k + 'heel']) + (f.step > 0 ? 14 * Math.sin(Math.PI * Math.min(1, (1 - f.step) * 1.4)) : 0)) * DEG;
      f.q.copy(f.clipQ);
      if (f.flat > 0.01) {      // the shoe that waits stands flat, whatever the recording does with it
        const t = this.v[11].subVectors(f.toe, f.clip); f.tgt.y += (f.restAnkle - f.clip.y) * f.flat;
        f.q.slerp(this.q[1].setFromAxisAngle(Y, Math.atan2(t.x, t.z) - f.restYaw).multiply(f.restQ), f.flat);
      }
      const yaw = f.yaw = P[k + 'fy'] * f.sign * DEG; if (yaw) f.q.premultiply(this.q[1].setFromAxisAngle(Y, yaw));
      if (toe > 1e-4) { const c = Math.cos(toe), s = Math.sin(toe), hy = f.restAnkle, hz = 0.055; f.tgt.y += hy * c + hz * s - hy; f.tgt.z += -hy * s + hz * c - hz; f.q.premultiply(this.q[1].setFromAxisAngle(X, -toe)); }
      if (heel > 1e-4) { const c = Math.cos(heel), s = Math.sin(heel), hy = f.restAnkle - f.restToe, hz = -0.112; f.tgt.y += hy * c - hz * s - hy; f.tgt.z += hy * s + hz * c - hz; f.q.premultiply(this.q[1].setFromAxisAngle(X, heel)); }
      f.heel = heel; f.toeUp = toe;
    }
    // One shoe is always on the floor: what both are above it comes off both. So a foot leaves when the other one lands, also in a clip that swaps its legs in mid air
    const [l, r] = this.feet; l.up = this.clearance(l); r.up = this.clearance(r);
    // and none is under it: between two dances the averaged foot sinks in, and the engine then lifted all of him by that much, up and down again
    for (const f of this.feet) if (f.up < -0.001) { const d = -f.up * (1 - this.free); f.tgt.y += d; f.up += d; }
    const both = Math.max(0, Math.min(l.up, r.up)) * (1 - this.air); if (both > 0) for (const f of this.feet) { f.tgt.y -= both; f.up -= both; }
  }

  /** A recorded dance that leans him far over to one side is brought back under SIDE.most: pelvis and spine share it, and the head keeps the place it had. */
  upright(dt, clipName) {
    this.side += ((clipName.startsWith('dance_') ? 1 : 0) - this.side) * (1 - Math.exp(-dt * 8)); if (this.side < 0.01) return;
    const rig = this.rig, B = rig.bones, v = this.v, l = rig.mpos(B.LeftUpLeg, v[0]), r = rig.mpos(B.RightUpLeg, v[1]), t = rig.mpos(B.Neck, v[2]), ax = v[3].subVectors(l, r), up = ax.y / Math.max(1e-6, ax.length());
    t.addScaledVector(l, -0.5).addScaledVector(r, -0.5); ax.y = 0; ax.normalize();
    const x = t.dot(ax), lean = Math.asin(clamp(x / Math.max(1e-6, t.length()), -1, 1)) / DEG, a = Math.abs(lean), k = SIDE.most - SIDE.free; if (a <= SIDE.free) return;
    const over = Math.sign(lean) * (a - SIDE.free - k * Math.tanh((a - SIDE.free) / k)) * this.side * 1.3 * DEG, z = v[4].crossVectors(ax, Y), h = 0.45 * clamp(-up * Math.sign(lean) / 0.17, 0, 1);      // the pelvis takes its share where that levels it
    rig.rot(B.Hips, z, over * h); rig.rot(B.Spine, z, over * (1 - h) * 0.5); rig.rot(B.Spine1, z, over * (1 - h) * 0.8); rig.rot(B.Neck, z, -over * 0.45); rig.rot(B.Head, z, -over * 0.4);
  }

  /** P: a Pose. arms 0..1 scales the hands (a clip that uses its own hands keeps them). calm 0..1: how much of the clip's bending and
   *  turning of the trunk is taken back, so that hands that tell something can be read while legs and hips dance on. */
  apply(P, dt, opt) {
    const rig = this.rig, B = rig.bones, v = this.v;
    if (!B.Hips || !B.LeftUpLeg) return;
    this.plantFeet(P, dt, opt.clip || '', !!opt.fading);
    if (opt.calm > 0.004) { for (const [b, r] of this.trunk) b.quaternion.slerp(r, opt.calm); B.Hips.updateMatrixWorld(true); }
    this.upright(dt, opt.clip || '');
    // pelvis: moves over the feet; leans a little onto the standing leg while the other one steps
    let sx = 0; for (const f of this.feet) if (f.step > 0) sx -= f.sign * 0.022 * arc(1 - f.step);
    const hip = B.Hips.position; hip.x += P.px + sx; hip.y += P.py; hip.z += P.pz;
    B.Hips.updateMatrixWorld(true);
    rig.rot(B.Hips, Y, P.pry * DEG); rig.rot(B.Hips, X, P.prx * DEG); rig.rot(B.Hips, Z, P.prz * DEG);
    // both legs must reach: sink just enough (a leg is never pulled off its foot)
    // knees stay a touch soft; a recorded dance keeps its own straight legs
    this.reach += (((opt.clip || '').startsWith('dance_') && !opt.fading ? 0.9996 : 0.9965) - this.reach) * Math.min(1, dt * 6);
    // while he changes places the knees give early; once he dances on, the dance has its own legs
    this.loose += ((opt.fading || this.feet[0].step > 0 || this.feet[1].step > 0 ? 1 : 0) - this.loose) * (1 - Math.exp(-dt * 5)); const m = 0.0005 + 0.03 * this.loose;
    let need = 0;
    for (const f of this.feet) {
      rig.mpos(B[f.s + 'UpLeg'], v[0]); rig.mpos(B[f.s + 'Leg'], v[1]); rig.mpos(B[f.s + 'Foot'], v[2]);
      const L = (v[0].distanceTo(v[1]) + v[1].distanceTo(v[2])) * this.reach, dx = f.tgt.x - v[0].x, dz = f.tgt.z - v[0].z, h2 = L * L - dx * dx - dz * dz;
      const max = h2 > 0 ? Math.sqrt(h2) : 0.05; need = Math.max(need, bend((v[0].y - f.tgt.y) - max, m));
    }
    // it gives with the last centimetres of the leg and comes up again like a weight, not like something pulled by a string
    if (need >= this.drop) { this.fall = Math.min(0.6, (need - this.drop) / Math.max(dt, 1e-3)); this.drop = need; }
    else { const w = 11, y = this.drop - need, e = Math.exp(-w * dt), c = this.fall + w * y; this.drop = need + Math.max(0, (y + c * dt) * e); this.fall = (this.fall - w * c * dt) * e; }
    if (this.drop > 1e-5) { hip.y -= this.drop; B.Hips.updateMatrixWorld(true); this.stats.maxDropMm = Math.max(this.stats.maxDropMm, this.drop * 1000); }
    for (const f of this.feet) {
      const up = B[f.s + 'UpLeg'], lo = B[f.s + 'Leg'], ft = B[f.s + 'Foot'];
      // the knee points where the toes point, mixed with where the clip had it
      const pole = v[11].set(0, 0, 1).applyQuaternion(this.q[2].copy(f.q)); pole.y = 0;
      v[12].subVectors(f.toe, f.clip); v[12].y = 0; if (v[12].lengthSq() > 1e-6) { pole.copy(v[12]).normalize(); if (f.yaw) pole.applyAxisAngle(Y, f.yaw); }      // the clip's toes, turned out as far as the move turns the foot
      pole.addScaledVector(X, f.sign * 0.12);
      if ((opt.clip || '').startsWith('dance_')) {      // a dancer's knee goes where he took it, also with the foot in the air; a straight leg says nothing about it
        const d = v[12].subVectors(f.clip, f.hip), k = v[13].subVectors(f.knee, f.hip); k.addScaledVector(d, -k.dot(d) / Math.max(1e-6, d.lengthSq()));
        const l = k.length(), w = smooth(clamp((l - 0.012) / 0.03, 0, 1)); if (w > 0) pole.normalize().multiplyScalar(1 - w).addScaledVector(k, w / l);
      }
      this.chain(up, lo, ft, f.tgt, pole); this.hinge(f, up, lo, ft, f.tgt, pole);
      const cur = rig.mquat(ft, this.q[3]).invert(); rig.rotateInChar(ft, this.q[4].copy(f.q).multiply(cur));
      const tb = B[f.s + 'ToeBase']; if (tb && f.heel > 1e-4) rig.rot(tb, X, -f.heel);
    }
    // spine, neck, head, shoulders
    rig.rot(B.Spine1, Z, P.s1z * DEG); rig.rot(B.Spine1, Y, P.s1y * DEG); rig.rot(B.Spine1, X, P.s1x * DEG);
    rig.rot(B.Spine2, Z, P.s2z * DEG); rig.rot(B.Spine2, Y, P.s2y * DEG); rig.rot(B.Spine2, X, P.s2x * DEG);
    rig.rot(B.LeftShoulder, Z, P.shl * DEG); rig.rot(B.RightShoulder, Z, -P.shr * DEG);
    rig.rot(B.Neck, Z, P.nz * DEG); rig.rot(B.Neck, Y, P.ny * DEG); rig.rot(B.Neck, X, P.nx * DEG);
    rig.rot(B.Head, Z, P.hz * DEG); rig.rot(B.Head, Y, P.hy * DEG); rig.rot(B.Head, X, P.hx * DEG);
    const arms = opt.arms === undefined ? 1 : opt.arms;
    if (arms > 0.01) for (let i = 0; i < 2; i++) this.arm(P, i, arms);
  }

  arm(P, i, scale) {
    const k = i ? 'R_' : 'L_', w = smooth(clamp(P[k + 'w'], 0, 1)) * scale; if (w <= 0.004) return;
    const rig = this.rig, B = rig.bones, s = SIDES[i], sg = i ? -1 : 1, v = this.v;
    const up = B[s + 'Arm'], lo = B[s + 'ForeArm'], hd = B[s + 'Hand']; if (!up || !lo || !hd) return;
    const s0 = this.q[5].copy(up.quaternion), s1 = this.q[6].copy(lo.quaternion), h0x = hd.quaternion.x, h0y = hd.quaternion.y, h0z = hd.quaternion.z, h0w = hd.quaternion.w;
    // targets live in the chest's frame: the hands travel with the torso
    const chest = rig.mquat(B.Spine2, this.q[1]).multiply(this.chestRest);
    const tgt = v[9].set(P[k + 'x'] * sg, P[k + 'y'], P[k + 'z']).applyQuaternion(chest).add(rig.mpos(up, v[10]));
    if (this.limitX > 0.3) tgt.x = clamp(tgt.x, -this.limitX, this.limitX);
    const el = P[k + 'el'], pole = v[11].set(sg * (0.35 + el), -0.9 + el * 1.1, -0.5).applyQuaternion(chest);
    this.chain(up, lo, hd, tgt, pole);
    // the palm
    const nx = P[k + 'nx'], ny = P[k + 'ny'], nz = P[k + 'nz'];
    if (nx * nx + ny * ny + nz * nz > 0.05) {
      const f = v[12].set(P[k + 'dx'] * sg, P[k + 'dy'], P[k + 'dz']);
      const fore = v[13].subVectors(rig.mpos(hd, v[0]), rig.mpos(lo, v[1])).normalize();
      if (f.lengthSq() < 0.05) f.copy(fore); else f.applyQuaternion(chest).normalize().lerp(fore, 0.35).normalize();
      const n = v[2].set(nx * sg, ny, nz).applyQuaternion(chest); n.addScaledVector(f, -n.dot(f));
      if (n.lengthSq() > 1e-4) {
        n.normalize(); const x = v[3].crossVectors(f, n);
        const Q = this.q[2].setFromRotationMatrix(this.m.makeBasis(x, f, n));
        const cur = rig.mquat(hd, this.q[3]).invert(); rig.rotateInChar(hd, this.q[4].copy(Q).multiply(cur));
      }
    }
    if (w < 0.999) {
      const t = this.q[2];
      t.copy(up.quaternion); up.quaternion.copy(s0).slerp(t, w); t.copy(lo.quaternion); lo.quaternion.copy(s1).slerp(t, w);
      t.copy(hd.quaternion); hd.quaternion.set(h0x, h0y, h0z, h0w).slerp(t, w);
    }
    const cu = P[k + 'cu'] * w, pt = P[k + 'pt'] * w;
    if (Math.abs(cu) > 0.01 || pt > 0.01) {
      for (let a = 0; a < 4; a++) {
        const c = a === 0 ? cu * (1 - pt) - 0.35 * pt : Math.max(cu, pt * 0.95);
        for (let j = 1; j <= 3; j++) this.local(B[s + 'Hand' + FINGERS[a] + j], X, c * (j === 1 ? 52 : 62));
      }
      const c = Math.max(cu, pt * 0.8); this.local(B[s + 'HandThumb2'], X, c * 26); this.local(B[s + 'HandThumb3'], X, c * 34);
    }
    const g = rig.snapping; if (g) { g[i].ck = P[k + 'ck'] * w; g[i].rl = P[k + 'rl'] * w; g[i].lo = P[k + 'lo'] * w; g[i].ct = P[k + 'ct'] * w; }      // a finger snap, a loose hand, a number: grips.js bends the fingers
    up.updateMatrixWorld(true);
  }
}

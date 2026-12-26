/**
 * One hand sign shown on request ([MOVE:thumbsup]; asked.js SIGNS): raised, held, lowered, over whatever the standing or talking body does.
 * No engine and no renderer here, so node can test it.
 */
import { signPose, SIGNS } from './asked.js?v=3';
import { FingerLayer } from './hands.js?v=9';
import { makePose, zero, copy, layer } from './pose.js?v=6';

/** seconds: raising the hand, until it starts down again, lowering it */
export const SIGN_IN = 0.35, SIGN_S = 2.2, SIGN_OUT = 0.45;
const sm = (u) => { u = u < 0 ? 0 : u > 1 ? 1 : u; return u * u * (3 - 2 * u); };

export class SignLayer {
  /** eyes = gives the face's eye elements; a pleased sign puts the app's own `happy` mood on them while it is up */
  constructor(eyes = () => []) { this.eyes = eyes; this.smiled = []; this.fingers = new FingerLayer(); this.sign = makePose(); this.out = makePose(); this.t = Infinity; this.w = 0; this.fresh = false; }
  get on() { return this.t < SIGN_S + SIGN_OUT; }
  start(word) { signPose(zero(this.sign), word); this.t = this.on ? Math.min(this.t, SIGN_IN) : 0; this.fresh = true; this.please(!!SIGNS[word].pleased); }
  /** only the eyes that were not happy already are put back afterwards */
  please(on) {
    if (!on) { this.smiled.forEach((e) => e.classList.remove('happy')); this.smiled = []; return; }
    for (const e of this.eyes()) if (!e.classList.contains('happy')) { e.classList.add('happy'); this.smiled.push(e); }
  }
  /** lower the hand now (something else was asked for) */
  end() { if (this.t < SIGN_S) this.t = SIGN_S; this.please(false); }
  /** P = the pose of this frame (not changed); returns the pose to show */
  step(dt, P) {
    if (!this.on) { this.w = 0; return P; }
    this.t += dt;
    if (this.t >= SIGN_S) this.please(false);
    this.w = sm(this.t / SIGN_IN) * (1 - sm((this.t - SIGN_S) / SIGN_OUT));
    const o = copy(this.out, P);
    o.L_w *= 1 - this.w; o.R_w *= 1 - this.w;      // the sign alone: what either hand was doing lets go
    layer(o, this.sign, this.w);
    this.fingers.step(dt, this.sign, this.sign, 0, this.fresh); this.fresh = false;
    return o;
  }
  /** after BodyLayer.apply(): the finger shape */
  apply(body, P) { if (this.w > 0) this.fingers.apply(body, P, 1); }
}

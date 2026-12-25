/**
 * CaptureLayer: plays one motion-captured dance clip at a time on top of the character's idle loop.
 *
 * It owns only animation actions (no renderer, no camera), so the engine's Rig and the node tests drive the very same code.
 *   - setCapture(name, rate, beat): the wanted clip + playback speed ('' releases the layer). A different clip is cross-faded in as
 *     soon as the last change is through; the speed follows the song smoothly.
 *     beat = { pos, bpm }: where the song is, in beats of the dance (whole bars from its downbeat), and the dance's own tempo. The clip
 *     starts at the song's place in the bar and is kept on its beat with small changes of speed.
 *   - drive(dt, oneShot): once per frame, BEFORE mixer.update(): the layer fades in (0.55 s) / out (0.45 s) on a smoothstep and
 *     takes the weight from the idle loop (idle = 1 - e); a flourish clip (oneShot) takes over from the dance for its length.
 * The clips are looping clips whose last key equals the first, so the loop point is the same pose.
 */
export class CaptureLayer {
  /** deps: { action(name) -> looping AnimationAction, has(name), fits(name), loop: the idle AnimationAction, onAction(a) } */
  constructor(deps) {
    this.d = deps;
    this.cur = null;      // playing dance action
    this.prev = null;     // the one fading out
    this.next = '';       // clip to switch to at the end of the current one
    this.p = 0;           // linear 0..1 progress of the layer's fade
    this.e = 0;           // eased weight of the layer (what the procedural layers read)
    this.mix = 1;         // cross-fade progress between prev and cur
    this.want = 0;
    this.rate = 1;
    this.curRate = 1;
    this.beat = null; this.beatNext = null; this.rateNext = 1; this.off = 0;      // off: beats the dance is behind the song
  }

  /** a dance is changing into another one: the feet step to their new places */
  get changing() { return this.mix < 1; }
  get active() { return this.want === 1 || this.p > 0; }
  get name() { return this.cur ? this.cur.getClip().name : ''; }

  /** Returns true when the layer will play (the clip exists and fits the frame); false = the caller keeps its procedural fallback. */
  setCapture(name, rate, beat) {
    const d = this.d;
    if (!name || !d.has(name) || !d.fits(name)) { this.want = 0; this.next = ''; return false; }
    this.want = 1;
    if (name === this.name) { this.next = ''; this.rate = rate; this.beat = beat || null; }
    else { this.next = name; this.rateNext = rate; this.beatNext = beat || null; if (!this.cur || this.p <= 0.001) this._start(name); }
    return true;
  }

  _start(name) {
    if (this.prev) { this.prev.setEffectiveWeight(0); this.prev.stop(); }
    this.prev = this.cur;
    this.mix = this.prev ? 0 : 1;
    const a = this.d.action(name);
    this.prevRate = this.curRate; this.curRate = this.rate = this.rateNext; this.beat = this.beatNext; this.off = 0;
    a.reset(); a.enabled = true; a.setEffectiveWeight(0); a.timeScale = this.curRate; a.play();
    if (this.beat) a.time = ((((this.beat.pos % 4) + 4) % 4) * 60 / this.beat.bpm) % a.getClip().duration;
    if (this.d.onAction) this.d.onAction(a);
    this.cur = a; this.next = '';
  }

  drive(dt, oneShot) {
    if (!this.cur && !this.want) return;
    this.p = Math.min(1, Math.max(0, this.p + (this.want ? dt / 0.55 : -dt / 0.45)));
    this.e = this.p * this.p * (3 - 2 * this.p);
    if (this.cur) {
      this.curRate += (this.rate - this.curRate) * (1 - Math.exp(-dt * 2.2));
      if (this.next && this.mix >= 1) this._start(this.next);
      if (this.beat && !this.next) { const d = this.beat.pos - this.cur.time * this.beat.bpm / 60; this.off = d - Math.round(d); } else this.off = 0;
      if (this.mix < 1) {
        this.mix = Math.min(1, this.mix + dt / 0.6);
        if (this.mix >= 1 && this.prev) { this.prev.setEffectiveWeight(0); this.prev.stop(); this.prev = null; }
      }
    }
    const o = oneShot && oneShot.enabled ? Math.min(1, oneShot.getEffectiveWeight()) : 0;
    const k = this.e * (1 - o), m = this.mix * this.mix * (3 - 2 * this.mix);
    if (this.cur) { this.cur.weight = k * m; this.cur.timeScale = this.curRate * (1 + Math.max(-0.12, Math.min(0.12, this.off * 0.6))); }
    if (this.prev) { this.prev.weight = k * (1 - m); this.prev.timeScale = this.prevRate; }
    this.d.loop.weight = 1 - this.e;
    if (this.p <= 0 && !this.want) {      // gone: stop the actions, the idle loop owns the pose again
      for (const a of [this.cur, this.prev]) if (a) { a.setEffectiveWeight(0); a.stop(); }
      this.cur = this.prev = null; this.next = ''; this.mix = 1; this.e = 0; this.d.loop.weight = 1;
    }
  }
}

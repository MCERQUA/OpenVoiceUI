/**
 * Frame-time governor: says when this device cannot keep up, from two seconds of drawn frames at a time.
 * Only frames that follow each other count: time under a canvas page or in a hidden tab is a pause, not a slow device.
 * One long stall in a window (shaders compiling, another tab waking up) is left out of it; a second one counts.
 */
const WINDOW_MS = 2000, SLOW_MS = 45, STALL_MS = 400;
export class Governor {
  constructor() { this._open(0); }
  _open(now) { this.start = now; this.n = 0; this.forgiven = false; }
  /** now: ms;  last: when the previous frame was drawn, 0 after a pause.  true = the last two seconds were slow */
  frame(now, last) {
    if (!last) { this._open(now); return false; }
    if (now - last > STALL_MS && !this.forgiven) { this.forgiven = true; this.start += now - last; return false; }
    this.n++;
    if (now - this.start <= WINDOW_MS) return false;
    const slow = (now - this.start) / this.n > SLOW_MS; this._open(now);
    return slow;
  }
}

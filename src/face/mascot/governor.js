/**
 * Frame-time governor: says when this device cannot keep up, from two seconds of drawn frames at a time.
 * Only frames that follow each other count: time under a canvas page or in a hidden tab is a pause, not a slow device, and so is one
 * single long stall (shaders compiling, another tab waking up). Several long ones in a row are a slow device.
 */
const WINDOW_MS = 2000, SLOW_MS = 45, STALL_MS = 400;
export class Governor {
  constructor() { this.start = 0; this.n = 0; this.stalled = false; }
  /** now: ms;  last: when the previous frame was drawn, 0 after a pause.  true = the last two seconds were slow */
  frame(now, last) {
    const stall = !!last && now - last > STALL_MS, first = stall && !this.stalled; this.stalled = stall;
    if (!last || first) { this.start = now; this.n = 0; return false; }
    this.n++;
    if (now - this.start <= WINDOW_MS) return false;
    const slow = (now - this.start) / this.n > SLOW_MS; this.start = now; this.n = 0;
    return slow;
  }
}

/**
 * CRT: his head as a real old computer monitor. A bulging glass tube with the live face shown inside it, and lit, slightly aged plastic.
 *
 * The picture: FacePicture paints the app's own eyes and mouth into one small canvas texture. It keeps no state of its own: every frame it
 * reads the live transforms the browser gives the eyes face's elements (moods, lids, blinks, gaze, the listening pulse, each one in
 * mid-transition too) and copies the mouth canvas, so whatever the eyes face does, now or later, shows on the tube. The elements stay in the
 * page, sized as before but hidden.
 * The tube: a domed mesh made here from the outline of the model's own Screen mesh, fixed to the Head bone. Its shader looks through the
 * glass (refraction) at the picture on the curved phosphor, adds scanlines, bloom and vignette, and reflects a studio window.
 * The plastic: moulded grain, uneven gloss, faint yellowing, a dark seam round the glass and the picture's own light on the bezel.
 *
 * Everything is procedural: one 128 px grain texture and one picture texture, nothing allocated per frame except the style strings read.
 */
import { Mesh, PlaneGeometry, BufferAttribute, MeshStandardMaterial, MeshBasicMaterial, CanvasTexture, Color, Vector3, Matrix4, RepeatWrapping, ShaderChunk } from './three-lite.min.js?v=2';

/** the dome, in units of the glass half-width (a real 14" tube is about 0.10; a touch more reads as "bubble" at his size) */
export const TUBE = { bulge: 0.27, power: 0.8, inset: 0.972, rings: 30, segs: 88, depth: 0.075, barrel: 0.125 };
const PIC_W = 640;

// ── the outline of the opening ──────────────────────────────────────────────────────────────────────────
/** pts: [x, y, z] of the model's Screen mesh in the head's frame -> { cx, cy, a, b, n, z }: the superellipse |x/a|^n + |y/b|^n = 1 it fills, and its rim depth */
export function outline(pts) {
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const p of pts) { x0 = Math.min(x0, p[0]); x1 = Math.max(x1, p[0]); y0 = Math.min(y0, p[1]); y1 = Math.max(y1, p[1]); }
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, a = (x1 - x0) / 2, b = (y1 - y0) / 2;
  let t = 0, z = Infinity;                       // t: how far the corner reaches along the diagonal of the box (1 = square, 0.707 = ellipse)
  for (const p of pts) { t = Math.max(t, Math.min(Math.abs(p[0] - cx) / a, Math.abs(p[1] - cy) / b)); z = Math.min(z, p[2]); }
  return { cx, cy, a, b, z, n: Math.min(12, Math.max(2, Math.LN2 / -Math.log(Math.min(0.995, Math.max(0.71, t))))) };
}
/** height of the glass over its rim, 0..1, at (u, v) in the opening's units: round in the middle, following the opening's shape at the edge */
export function dome(u, v, n) {
  const e = u * u + v * v, r = Math.pow(Math.pow(Math.abs(u), n) + Math.pow(Math.abs(v), n), 2 / n), g = r + (e - r) * (1 - Math.min(1, r));
  return Math.pow(Math.max(0, 1 - g), TUBE.power);
}
/** the domed glass: a polar grid, rings closer together towards the edge; attribute `edge` runs 0 in the middle .. 1 at the rim, then a skirt into the bezel */
export function tubeGeometry(o) {
  const { rings: R, segs: S } = TUBE, n = o.n, a = o.a * TUBE.inset, b = o.b * TUBE.inset, h = o.a * TUBE.bulge;
  const count = 1 + (R + 1) * S, P = new Float32Array(count * 3), N = new Float32Array(count * 3), E = new Float32Array(count), I = [];
  const at = (u, v) => h * dome(u, v, n), e = 1e-3;
  const put = (k, u, v, edge, drop) => {
    P[k * 3] = o.cx + a * u; P[k * 3 + 1] = o.cy + b * v; P[k * 3 + 2] = o.z + at(u, v) - drop; E[k] = edge;
    const s = Math.min(1, 0.995 / Math.max(1e-6, edge)), U = u * s, V = v * s;        // the slope at the very rim is taken just inside it
    const nx = -(at(U + e, V) - at(U - e, V)) / (2 * e * a), ny = -(at(U, V + e) - at(U, V - e)) / (2 * e * b), l = Math.hypot(nx, ny, 1);
    N[k * 3] = nx / l; N[k * 3 + 1] = ny / l; N[k * 3 + 2] = 1 / l;
  };
  put(0, 0, 0, 0, 0);
  for (let r = 1; r <= R + 1; r++) {
    const t = Math.min(1, r / R), q = 1 - Math.pow(1 - t, 1.7);
    for (let s = 0; s < S; s++) {
      const th = (s / S) * Math.PI * 2, c = Math.cos(th), d = Math.sin(th), f = Math.pow(Math.abs(c), n) + Math.pow(Math.abs(d), n), k = q / Math.pow(f, 1 / n);
      const i = 1 + (r - 1) * S + s; put(i, c * k, d * k, r > R ? 1.02 : q, r > R ? o.a * 0.05 : 0);
      const j = 1 + (r - 1) * S + ((s + 1) % S);
      if (r === 1) I.push(0, i, j); else I.push(i - S, i, j, i - S, j, j - S);
    }
  }
  const g = new PlaneGeometry(1, 1); g.deleteAttribute('uv');
  g.setAttribute('position', new BufferAttribute(P, 3)); g.setAttribute('normal', new BufferAttribute(N, 3)); g.setAttribute('edge', new BufferAttribute(E, 1)); g.setIndex(I);
  return g;
}

// ── the picture ─────────────────────────────────────────────────────────────────────────────────────────
/** 'matrix(a, b, c, d, e, f)' -> into out[0..5]; 'none' (or a 3D matrix, which no eye uses) = identity. Returns true when it changed. */
export function readMatrix(s, out) {
  let i = s && s.startsWith('matrix(') ? 7 : -1, ch = false;
  for (let k = 0; k < 6; k++) {
    let v = k === 0 || k === 3 ? 1 : 0;
    if (i > 0) { let j = s.indexOf(',', i); if (j < 0) j = s.length - 1; v = +s.slice(i, j) || 0; i = j + 1; }
    if (out[k] !== v) { out[k] = v; ch = true; }
  }
  return ch;
}
/** a box with CSS-style elliptical corners, radii as shares of its size [tl, tr, br, bl] (the same for both axes) */
function roundBox(w, h, r) {
  const p = new Path2D(), q = Math.PI / 2;
  p.ellipse(w - r[1] * w, r[1] * h, r[1] * w, r[1] * h, 0, -q, 0); p.ellipse(w - r[2] * w, h - r[2] * h, r[2] * w, r[2] * h, 0, 0, q);
  p.ellipse(r[3] * w, h - r[3] * h, r[3] * w, r[3] * h, 0, q, 2 * q); p.ellipse(r[0] * w, r[0] * h, r[0] * w, r[0] * h, 0, 2 * q, 3 * q); p.closePath(); return p;
}
const MOUTH = 1.3;      // his mouth is drawn this much bigger than the page has it: on a phone his screen is only some 100 px wide
export class FacePicture {
  /** box: the .face-box;  aspect: width / height of the opening;  boxShare: the share of the opening's width the box covers */
  constructor(box, aspect, boxShare) {
    this.box = box; this.share = boxShare; this.canvas = document.createElement('canvas'); this.canvas.width = PIC_W; this.canvas.height = Math.round(PIC_W / aspect);
    this.x = this.canvas.getContext('2d', { alpha: false }); this.mouth = box.querySelector('#waveform-canvas');
    this.eyes = [...box.querySelectorAll('.eye')].map((el) => {
      const one = (q) => { const e = el.querySelector(q); return e && { el: e, cs: getComputedStyle(e), m: [1, 0, 0, 1, 0, 0], org: '', ox: 0, oy: 0 }; };
      return { el, x: 0, y: 0, white: one('.eye-white'), hold: one('.pupil-container'), pupil: one('.pupil'), top: one('.eyelid-top'), bottom: one('.eyelid-bottom'), cap: one('.eye-cap-top') };
    }).filter((e) => e.white && e.hold && e.pupil && e.top && e.bottom);
    if (!this.eyes.length) throw new Error('the page has no eyes to show on the tube');      // the caller then keeps the plain eyes face
    this.slow = false; this.glow = ''; this.k = 1; this.ox = 0; this.oy = 0; this.n = 0; this.ready = false;
  }
  /** sizes and colours of the elements as laid out now (called when the layout or the theme changes, never per frame) */
  measure() {
    const W = this.box.offsetWidth, H = this.box.offsetHeight; if (!W || !this.eyes.length) return;
    this.k = (this.canvas.width * this.share) / W; this.ox = (this.canvas.width - W * this.k) / 2; this.oy = (this.canvas.height - H * this.k) / 2;
    const at = (el) => { let x = 0, y = 0, e = el; while (e && e !== this.box) { x += e.offsetLeft; y += e.offsetTop; e = e.offsetParent; } return [x, y]; };
    const cs = getComputedStyle(this.box), css = (n, d) => cs.getPropertyValue(n).trim() || d;
    this.theme = this.themeKey(cs); this.glow = css('--cyan', '#00ffff');
    for (const e of this.eyes) {
      [e.x, e.y] = at(e.el);
      for (const p of [e.white, e.hold, e.pupil, e.top, e.bottom, e.cap]) if (p) { p.w = p.el.offsetWidth; p.h = p.el.offsetHeight; p.x = p.el.offsetLeft; p.y = p.el.offsetTop; p.org = ''; }
      e.white.path = roundBox(e.white.w, e.white.h, [0.5, 0.5, 0.45, 0.45]); e.top.path = roundBox(e.top.w, e.top.h, [0.001, 0.001, 0.5, 0.5]); e.bottom.path = roundBox(e.bottom.w, e.bottom.h, [0.5, 0.5, 0.001, 0.001]);
    }
    const e = this.eyes[0]; this.white = this.bakeWhite(e.white, css); this.ball = this.bakePupil(e.pupil);
    if (this.mouth) { const [mx, my] = at(this.mouth); this.mx = mx; this.my = my; this.mw = this.mouth.offsetWidth; this.mh = this.mouth.offsetHeight; }
    this.ready = true; this.stale = true;
  }
  themeKey(cs) { return cs.getPropertyValue('--neutral-50') + cs.getPropertyValue('--neutral-100') + cs.getPropertyValue('--neutral-200') + cs.getPropertyValue('--cyan') + cs.getPropertyValue('--border-strong'); }
  themeChanged() { return this.ready && this.themeKey(getComputedStyle(this.box)) !== this.theme; }
  /** a layer painted once: the parts that never change shape. pad: css px of room for its glow */
  layer(w, h, pad) { const c = document.createElement('canvas'), k = this.k * 1.5; c.width = Math.ceil((w + pad * 2) * k); c.height = Math.ceil((h + pad * 2) * k); const x = c.getContext('2d'); x.scale(k, k); x.translate(pad, pad); return { c, x, w, h, pad }; }
  bakeWhite(p, css) {
    const glow = this.layer(p.w, p.h, 60), l = this.layer(p.w, p.h, 0), x = l.x, R = Math.SQRT1_2;
    glow.x.shadowColor = css('--border-strong', 'rgba(0,136,255,0.25)'); glow.x.shadowBlur = 30 * this.k * 1.5; glow.x.fillStyle = '#000'; glow.x.fill(p.path);
    x.save(); x.translate(p.w / 2, p.h / 2); x.scale(p.w * R, p.h * R); const g = x.createRadialGradient(0, 0, 0, 0, 0, 1);
    g.addColorStop(0, css('--neutral-50', '#e8e8f0')); g.addColorStop(0.7, css('--neutral-100', '#cdd9e5')); g.addColorStop(1, css('--neutral-200', '#c9d1d9')); x.fillStyle = g; x.fillRect(-1, -1, 2, 2); x.restore();
    const s = x.createLinearGradient(0, p.h * 0.62, 0, p.h); s.addColorStop(0, 'rgba(0,0,0,0)'); s.addColorStop(1, 'rgba(0,0,0,0.09)'); x.fillStyle = s; x.fillRect(0, 0, p.w, p.h);
    l.glow = glow; return l;
  }
  bakePupil(p) {
    const l = this.layer(p.w, p.h, 12), x = l.x, r = p.w / 2, g = x.createRadialGradient(p.w * 0.3, p.h * 0.3, 0, p.w * 0.3, p.h * 0.3, p.w * 0.99);
    g.addColorStop(0, '#333'); g.addColorStop(0.7, '#000'); x.shadowColor = 'rgba(0,0,0,0.5)'; x.shadowBlur = 10 * this.k * 1.5; x.fillStyle = g; x.beginPath(); x.arc(r, r, r, 0, 7); x.fill();
    x.shadowBlur = 0; x.shadowColor = 'transparent';
    for (const [q, X, Y, c] of [[7.5, 15.5, 15.5, 0.8], [4, p.w - 16, 24, 0.4]]) { x.fillStyle = `rgba(255,255,255,${c})`; x.beginPath(); x.arc(X, Y, q, 0, 7); x.fill(); }
    return l;
  }
  /** the live transform of one element; true when it moved since the last look */
  look(p) { const ch = readMatrix(p.cs.transform, p.m); const o = p.cs.transformOrigin; if (o !== p.org) { p.org = o; p.ox = parseFloat(o) || 0; p.oy = parseFloat(o.slice(o.indexOf(' ') + 1)) || 0; return true; } return ch; }
  /** move the pen into element p of the thing drawn now */
  enter(x, p) { const m = p.m; x.translate(p.x + p.ox, p.y + p.oy); x.transform(m[0], m[1], m[2], m[3], m[4], m[5]); x.translate(-p.ox, -p.oy); }
  put(x, l) { x.drawImage(l.c, -l.pad, -l.pad, l.w + l.pad * 2, l.h + l.pad * 2); }
  /** paint what the eyes face looks like now. talking: the mouth is moving. Returns false when nothing changed (the texture can stay). */
  draw(talking) {
    if (!this.ready) return false;
    let ch = this.stale || talking || ++this.n % 5 === 0;       // the quiet mouth is a line that drifts by a pixel or two
    for (const e of this.eyes) { const a = this.look(e.white), b = this.look(e.hold), c = this.look(e.pupil), d = this.look(e.top), f = this.look(e.bottom); ch = a || b || c || d || f || ch; }
    if (!ch) return false; this.stale = false;
    const x = this.x, k = this.k; x.setTransform(1, 0, 0, 1, 0, 0); x.fillStyle = '#000'; x.fillRect(0, 0, this.canvas.width, this.canvas.height);
    for (const e of this.eyes) {
      x.setTransform(k, 0, 0, k, this.ox + e.x * k, this.oy + e.y * k); this.enter(x, e.white); this.put(x, this.white.glow);
      x.save(); x.clip(e.white.path); this.put(x, this.white); this.enter(x, e.hold); this.enter(x, e.pupil); this.put(x, this.ball); x.restore();
    }
    x.fillStyle = '#000';
    for (const e of this.eyes) {
      const X = this.ox + e.x * k, Y = this.oy + e.y * k;
      x.setTransform(k, 0, 0, k, X, Y); this.enter(x, e.top); x.fill(e.top.path);
      x.setTransform(k, 0, 0, k, X, Y); this.enter(x, e.bottom); x.fill(e.bottom.path);
      if (e.cap) { x.setTransform(k, 0, 0, k, X, Y); x.fillRect(e.cap.x, e.cap.y, e.cap.w, e.cap.h); }
    }
    if (this.mouth && this.mouth.width) { 
      x.setTransform(k, 0, 0, k, this.ox, this.oy); if (!this.slow) { x.shadowColor = this.glow; x.shadowBlur = 16 * k; }      // the glow face.css gives the mouth
      x.drawImage(this.mouth, this.mx - this.mw * (MOUTH - 1) / 2, this.my - this.mh * (MOUTH - 1) / 2, this.mw * MOUTH, this.mh * MOUTH); x.shadowColor = 'transparent'; x.shadowBlur = 0;
    }
    return true;
  }
}

// ── the shaders ─────────────────────────────────────────────────────────────────────────────────────────
/** uniforms the glass and the plastic share; made before the model is dressed, filled by CrtHead */
export const crtUniforms = () => ({ uPic: { value: null }, uGrain: { value: null }, uOpen: { value: [0, 0, 1, 1] }, uRim: { value: [4, 0] }, uToHead: { value: new Matrix4() } });

/** 128 px of tileable soft bumps: r = fine grain, g = slow blotches */
function grainTexture() {
  const n = 128, c = document.createElement('canvas'); c.width = c.height = n; const x = c.getContext('2d'), d = x.createImageData(n, n);
  let s = 7; const rnd = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
  const noise = (cells) => { const g = Float32Array.from({ length: cells * cells }, rnd), f = (t) => t * t * (3 - 2 * t); return (i, j) => { const u = (i / n) * cells, v = (j / n) * cells, a = Math.floor(u), b = Math.floor(v), p = f(u - a), q = f(v - b), G = (X, Y) => g[(Y % cells) * cells + (X % cells)]; return (G(a, b) * (1 - p) + G(a + 1, b) * p) * (1 - q) + (G(a, b + 1) * (1 - p) + G(a + 1, b + 1) * p) * q; }; };
  const f1 = noise(44), f2 = noise(64), b1 = noise(4), b2 = noise(9);
  for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) { const k = (j * n + i) * 4; d.data[k] = 255 * (f1(i, j) * 0.6 + f2(i, j) * 0.4); d.data[k + 1] = 255 * (b1(i, j) * 0.65 + b2(i, j) * 0.35); d.data[k + 2] = 0; d.data[k + 3] = 255; }
  x.putImageData(d, 0, 0); const t = new CanvasTexture(c); t.wrapS = t.wrapT = RepeatWrapping; t.anisotropy = 4; return t;
}

const GLASS_PARS = `
varying vec3 vCP; varying vec3 vCN; varying vec3 vCV; varying float vEdge; varying vec3 vSN;
uniform sampler2D uPic; uniform vec4 uOpen;
// one softbox seen in the glass: how much of it lies in the mirrored direction r. d = where it stands, x/y = its axes, h = half size, s = softness
float softbox(vec3 r, vec3 d, vec3 x, vec3 y, vec2 h, float s, float bars) {
  float f = dot(r, d); if (f < 0.05) return 0.0; vec2 p = vec2(dot(r, x), dot(r, y)) / f; vec2 q = smoothstep(h + s, h - s, abs(p));
  float b = 1.0 - bars * max(smoothstep(0.045, 0.02, abs(p.x)), smoothstep(0.045, 0.02, abs(p.y))); return q.x * q.y * b * (0.72 + 0.28 * p.y / h.y);
}
vec3 screenAdd(vec3 a, vec3 b) { return 1.0 - (1.0 - min(a, 1.0)) * (1.0 - min(b, 1.0)); }`;
const f = (x) => Number(x).toFixed(5);
const GLASS = (o) => `
{
  vec3 n0 = normalize(vCN), v0 = normalize(vCV), t0 = refract(-v0, n0, 0.66);
  vec3 hit = vCP + t0 * (${f(o.a * TUBE.depth)} / max(-dot(t0, n0), 0.35));                      // through the glass to the phosphor
  vec2 q = (hit.xy - uOpen.xy) / uOpen.zw; float r2 = dot(q, q); q *= (1.0 + ${f(TUBE.barrel)} * r2) / ${f(1 + TUBE.barrel * 0.22)};   // the picture is spread over a curved face
  vec2 uv = q * 0.5 + 0.5, dq = abs(q) - vec2(0.945, 0.93) + 0.30; float sd = length(max(dq, 0.0)) + min(max(dq.x, dq.y), 0.0) - 0.30, lit = 1.0 - smoothstep(-0.045, 0.02, sd);
  vec3 pic = texture2D(uPic, uv).rgb;
  vec3 halo = (textureLod(uPic, uv + vec2(0.012, 0.007), 2.6).rgb + textureLod(uPic, uv + vec2(-0.009, 0.014), 2.6).rgb + textureLod(uPic, uv + vec2(-0.012, -0.009), 2.6).rgb + textureLod(uPic, uv + vec2(0.009, -0.014), 2.6).rgb) * 0.25;
  vec3 wide = (textureLod(uPic, uv + vec2(0.035, 0.02), 4.6).rgb + textureLod(uPic, uv - vec2(0.035, 0.02), 4.6).rgb) * 0.5;
  // lines and phosphor stripes, only where the pixels are fine enough to show them
  float ly = uv.y * 116.0, lx = uv.x * 190.0, sy = smoothstep(0.52, 0.20, fwidth(ly)), sx = smoothstep(0.50, 0.22, fwidth(lx));
  float line = 0.5 + 0.5 * cos(ly * 6.28318); vec3 grille = 1.0 + 0.16 * sx * cos(lx * 6.28318 + vec3(0.0, 2.1, 4.2));
  float beam = 1.0 - sy * (0.30 - 0.12 * dot(pic, vec3(0.333))) * line;
  vec3 tube = vec3(0.046, 0.060, 0.058) * (1.0 - 0.42 * min(r2, 1.6) * 0.6);                                       // the raster's own black: never quite black
  vec3 show = (tube + pic * (1.0 - 0.10 * smoothstep(0.3, 1.3, r2)) + max(halo - pic, 0.0) * 0.26 + max(wide - pic, 0.0) * vec3(0.065, 0.10, 0.125)) * beam * grille * lit;
  show += wide * vec3(0.05, 0.08, 0.10) * (1.0 - lit);                                                                // light creeping into the edge of the glass
  // reflections, on a plain sphere (what a tube's face is; it keeps the mirrored window clean): a window front left, a slim fill on the right, the room above, the glancing edge
  vec3 nv = normalize(vSN), vv = normalize(vViewPosition), rr = reflect(-vv, nv); float gl = pow(1.0 - clamp(dot(nv, vv), 0.0, 1.0), 3.0);
  float key = softbox(rr, vec3(-0.527, 0.486, 0.699), vec3(0.799, 0.0, 0.602), vec3(0.293, 0.876, -0.388), vec2(0.31, 0.215), 0.045, 0.6);
  float fill = softbox(rr, vec3(0.77, 0.05, 0.636), vec3(0.637, 0.0, -0.771), vec3(-0.0318, 0.9987, -0.0385), vec2(0.07, 0.50), 0.05, 0.0);
  float sky = smoothstep(0.02, 0.80, rr.y), floorL = smoothstep(0.40, 0.74, -rr.y);
  vec3 mirror = vec3(0.86, 0.94, 1.0) * key * 0.50 + vec3(0.62, 0.78, 1.0) * fill * 0.24 + vec3(0.19, 0.235, 0.25) * sky * sky + vec3(0.085, 0.082, 0.080) * floorL + vec3(0.42, 0.52, 0.62) * gl
    + vec3(0.115, 0.10, 0.078) * smoothstep(0.86, 0.95, vEdge);                                                       // the bezel mirrored in the steep edge
  float gum = smoothstep(0.955, 0.985, vEdge), shade = 1.0 - 0.55 * smoothstep(0.80, 0.97, vEdge);                     // the seam where the glass meets the bezel
  vec3 c = screenAdd(gl_FragColor.rgb * shade, show * shade); c = screenAdd(c, mirror * (1.0 - 0.75 * gum));
  gl_FragColor = vec4(c * (1.0 - 0.80 * gum), 1.0);
}`;

/** the tube's material: dark grey-green glass lit by the scene, with the picture inside and the reflections on top (added after tone mapping, so the eyes keep their colours) */
export function glassMaterial(env, u, o) {
  const m = new MeshStandardMaterial({ color: new Color(0x141b19), roughness: 0.1, metalness: 0, envMap: env, envMapIntensity: 0.3 }); m.name = 'ScreenFace(tube)';
  const lights = ShaderChunk.lights_fragment_begin.replace(/NUM_POINT_LIGHTS/g, '0').replace(/NUM_POINT_LIGHT_SHADOWS/g, '0');   // his own screen light must not show as a dot on his own screen; the lamps' glints are left out too, the mirrored window below is their reflection
  m.onBeforeCompile = (sh) => {
    sh.uniforms.uPic = u.uPic; sh.uniforms.uOpen = u.uOpen;
    sh.vertexShader = sh.vertexShader.replace('#include <common>', '#include <common>\nattribute float edge; varying vec3 vCP; varying vec3 vCN; varying vec3 vCV; varying float vEdge; varying vec3 vSN; uniform vec4 uOpen;')
      .replace('#include <project_vertex>', '#include <project_vertex>\n vCP = position; vCN = normal; vEdge = edge; vSN = normalMatrix * vec3((position.xy - uOpen.xy) / uOpen.zw * vec2(0.52, 0.43), 1.0); vCV = transpose(mat3(modelViewMatrix)) * -mvPosition.xyz;');
    sh.fragmentShader = sh.fragmentShader.replace('#include <common>', '#include <common>' + GLASS_PARS).replace('#include <normal_fragment_maps>', '#include <normal_fragment_maps>\n normal = normalize(mix(normalize(vSN), normal, smoothstep(0.88, 1.0, vEdge)));')
      .replace('#include <lights_fragment_begin>', lights + '\n reflectedLight.directSpecular *= 0.0;').replace('#include <dithering_fragment>', '#include <dithering_fragment>' + GLASS(o));
  };
  m.customProgramCacheKey = () => 'jb-tube';
  return m;
}

/** aged ABS: s is the monitor's MeshStandardMaterial (the model's colour and roughness maps stay), u = crtUniforms() */
export function agedPlastic(s, u) {
  s.envMapIntensity = 0.78; s.roughness = 1.0;
  s.onBeforeCompile = (sh) => {
    for (const k of ['uPic', 'uGrain', 'uOpen', 'uRim', 'uToHead']) sh.uniforms[k] = u[k];
    sh.vertexShader = sh.vertexShader.replace('#include <common>', '#include <common>\nuniform mat4 uToHead; varying vec3 vHP; varying vec3 vHN;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\n vHP = (uToHead * vec4(position, 1.0)).xyz; vHN = mat3(uToHead) * normal;');
    sh.fragmentShader = sh.fragmentShader
      .replace('#include <common>', `#include <common>
        varying vec3 vHP; varying vec3 vHN; uniform sampler2D uPic; uniform sampler2D uGrain; uniform vec4 uOpen; uniform vec2 uRim;
        vec2 grainAt(vec3 p, vec3 w) { return texture2D(uGrain, p.yz).rg * w.x + texture2D(uGrain, p.xz).rg * w.y + texture2D(uGrain, p.xy).rg * w.z; }
        vec3 grainN; float seam; float blot; float grainH;`)
      .replace('#include <map_fragment>', `#include <map_fragment>
        vec3 hn = normalize(vHN), tw = pow(abs(hn), vec3(4.0)); tw /= tw.x + tw.y + tw.z;
        grainH = grainAt(vHP * (7.5 / uOpen.z), tw).r; blot = grainAt(vHP * (0.55 / uOpen.z), tw).g;
        vec2 oq = (vHP.xy - uOpen.xy) / uOpen.zw; float rim = pow(pow(abs(oq.x), uRim.x) + pow(abs(oq.y), uRim.x), 1.0 / uRim.x), front = smoothstep(uRim.y - 0.16 * uOpen.z, uRim.y, vHP.z);
        seam = mix(1.0, 0.16 + 0.84 * smoothstep(0.985, 1.15, rim), front);
        float age = vColor.r;
        diffuseColor.rgb = mix(diffuseColor.rgb, dot(diffuseColor.rgb, vec3(0.2126, 0.7152, 0.0722)) * vec3(1.21, 0.975, 0.63), 0.7);   // one beige: the texture's pink and green specks are compression
        diffuseColor.rgb *= mix(0.90, 1.07, blot) * mix(0.965, 1.03, grainH);                                         // uneven, like a case handled for thirty years
        diffuseColor.rgb *= mix(vec3(1.0), vec3(1.03, 0.985, 0.88), smoothstep(0.35, 0.8, blot) * 0.8);                // and yellowed in places
        diffuseColor.rgb *= mix(vec3(0.42, 0.36, 0.30), vec3(1.0), smoothstep(0.15, 0.78, age)) * seam;                // dust and shadow in the seams`)
      .replace('#include <roughnessmap_fragment>', '#include <roughnessmap_fragment>\n roughnessFactor = clamp(roughnessFactor * mix(0.78, 1.18, blot) + (grainH - 0.5) * 0.06, 0.2, 1.0);')
      .replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
        { vec3 px = dFdx(-vViewPosition), py = dFdy(-vViewPosition); float k = 0.0011 * uOpen.z , hx = dFdx(grainH) * k, hy = dFdy(grainH) * k;
          vec3 r1 = cross(py, normal), r2 = cross(normal, px); float det = dot(px, r1); normal = normalize(abs(det) * normal - sign(det) * (hx * r1 + hy * r2)); }`)
      .replace('#include <opaque_fragment>', `
        { // the picture lights the slope around the glass
          vec2 gq = oq / max(rim, 0.001) * 0.62; vec3 g = textureLod(uPic, gq * 0.5 + 0.5, 6.0).rgb + textureLod(uPic, vec2(0.5), 8.0).rgb; vec3 inw = normalize(vec3(-oq * uOpen.wz, 0.35 * uOpen.z));
          float gk = front * pow(smoothstep(1.24, 1.0, rim), 1.5) * smoothstep(0.2, 0.9, dot(normalize(vHN), inw)); outgoingLight += diffuseColor.rgb / max(seam, 0.3) * g * g * vec3(0.9, 1.1, 1.3) * gk * 1.1; }
        #include <opaque_fragment>`).replace('#include <lights_fragment_end>', '#include <lights_fragment_end>\n reflectedLight.indirectSpecular *= seam; reflectedLight.directSpecular *= seam;')
      ;
  };
  s.customProgramCacheKey = () => 'jb-abs';
  return s;
}

/** what dress() gives the model's own Screen mesh: it stays (his head is measured on it) but is not drawn */
export function hiddenScreen(mesh) { mesh.visible = false; return new MeshBasicMaterial({ color: 0x000000 }); }

// ── the head ────────────────────────────────────────────────────────────────────────────────────────────
export class CrtHead {
  /** head: the Head bone;  screen / monitor: the model's meshes (skinned to it);  u: crtUniforms();  env: the studio;  box: the .face-box */
  constructor({ head, screen, monitor, u, env, box }) {
    head.updateWorldMatrix(true, false); const inv = new Matrix4().copy(head.matrixWorld).invert(), v = new Vector3(), pts = [];
    for (let i = 0; i < screen.geometry.attributes.position.count; i++) { screen.getVertexPosition(i, v).applyMatrix4(screen.matrixWorld).applyMatrix4(inv); pts.push([v.x, v.y, v.z]); }
    this.slow = this.skip = false; const o = outline(pts), uv = screen.geometry.attributes.uv; this.o = o;
    let bw = 0; for (let i = 0; i < uv.count; i++) if (uv.getX(i) < 0.01 && (uv.getY(i) < 0.01 || uv.getY(i) > 0.99)) bw = Math.max(bw, Math.abs(pts[i][0] - o.cx) / o.a);   // the face-box spans the corners of the opening
    this.picture = new FacePicture(box, o.a / o.b, bw || 0.87);
    const tex = this.tex = new CanvasTexture(this.picture.canvas); tex.anisotropy = 4; this.grain = grainTexture();
    u.uPic.value = tex; u.uGrain.value = this.grain; u.uOpen.value = [o.cx, o.cy, o.a, o.b]; u.uRim.value = [o.n, o.z];
    if (monitor) { const k = monitor.skeleton.bones.indexOf(head); if (k >= 0) u.uToHead.value.multiplyMatrices(monitor.skeleton.boneInverses[k], monitor.bindMatrix); }
    this.mesh = new Mesh(tubeGeometry(o), glassMaterial(env, u, o)); this.mesh.name = 'Tube'; this.mesh.receiveShadow = true; this.mesh.frustumCulled = false; head.add(this.mesh);
  }
  measure() { this.picture.measure(); }
  /** how high his mouth is drawn on the glass, -1..1 of the opening (the picture is spread over a curved face: undone here, as the shader does it); NaN = not laid out yet */
  mouth() { const p = this.picture, H = p.canvas.height, y = 1 - 2 * ((p.my + p.mh / 2) * p.k + p.oy) / H, c = 1 + TUBE.barrel * 0.22; let v = y; if (!p.ready || !p.mh) return NaN; for (let i = 0; i < 4; i++) v = y * c / (1 + TUBE.barrel * v * v); return v; }
  /** once per drawn frame, before the render; true when the picture changed. slow = a device that cannot keep up: every second frame will do */
  update(talking) { if (this.slow && (this.skip = !this.skip)) return false; const ch = this.picture.draw(talking); if (ch) this.tex.needsUpdate = true; return ch; }
  dispose() { this.tex.dispose(); this.grain.dispose(); }
}

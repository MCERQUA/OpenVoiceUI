/**
 * MonitorHeadFace — the classic "AI Eyes" face on the screen of the JamBot
 * CRT-monitor head, with the head turning in 3D to look around.
 *
 * It does NOT redraw the face. The eyes, eyelids, moods, blink, pupil look and
 * the audio-reactive waveform mouth are the very same DOM elements and code the
 * 'eyes' face uses (AppShell .eyes-container + #waveform-canvas, driven by
 * FaceModule / WaveformModule in app.js). This file only adds the monitor and
 * the head motion:
 *   - the screen IS the existing .face-box; its bezel (with power LED and drive
 *     slot) is drawn in the same layer with box-shadows and two pseudo elements,
 *     and the whole box gets ONE CSS 3D transform;
 *   - the deep CRT housing behind it (bezel lip, case, long taper with vents,
 *     rounded rear, base tray, neck stub; about as deep as the screen is wide,
 *     proportions after the jam-bot.com mascot head) is flat-shaded polygons on
 *     ONE 2D canvas behind the face-box, projected with the same matrix, so the
 *     two line up exactly.
 * The camera sits a little above the head and the head rests in a slight 3/4
 * turn tilted down, so the top and one side of the housing always show.
 *
 * Weight: no WebGL, no library, no permanent render loop. A requestAnimationFrame
 * loop runs only while the head is moving (capped at 30 fps) and stops when the
 * pose is reached; an 8 Hz timer picks the next pose and stops when the tab is
 * hidden or the face is switched off. Canvas DPR is capped at 1.5. Geometry and
 * colours are preallocated; a frame allocates nothing but the transform string.
 * prefers-reduced-motion: a still 3/4 head (eyes and mouth keep working).
 *
 * Reads (never writes) app state: #left-eye mood classes ('thinking',
 * 'listening'), #status-dot class 'speaking', window.ttsAmplitude.
 *
 * Exposes: window.MonitorHeadFace.start(container), .stop(), .setMood(),
 *          .lookAt(yawDeg, pitchDeg, holdMs, instant) (demo / test hook).
 */
window.MonitorHeadFace = (function () {
    'use strict';

    const MODE = 'monitor-head-mode';
    const TICK_MS = 125;          // 8 Hz pose picker (not a render loop)
    const FRAME_MS = 32;          // <= 30 fps while moving
    const SCALE_MAX = 0.82;       // upper bound; _fit() shrinks it so the head stays on screen
    const LEAN = 1.035;           // listening: lean in
    const PERSP = 950;            // px, same value for the CSS transform and the canvas
    const DPR_MAX = 1.5;
    const D2R = Math.PI / 180;
    const NSEG = 16;              // outline points (4 per rounded corner)
    // rest pose: slight 3/4 turn, tilted down (shows the top and one side)
    const REST_YAW = 20, REST_PITCH = -9;

    const clamp = (x, a, b) => (x < a ? a : x > b ? b : x);
    const rnd = (a, b) => a + Math.random() * (b - a);

    let _box = null, _cont = null, _cv = null, _ctx = null, _styleEl = null;
    let _timer = null, _raf = null, _resizeT = null, _lastFrame = 0, _lastT = 0;
    let _reduced = false;
    let _leftEye = null, _statusDot = null, _lp = null, _rp = null;
    let SC = SCALE_MAX;           // fitted head scale
    // pose: current (c*) and target (t*), plus the smoothing time constant
    let cy = 0, cp = 0, cr = 0, cs = 1, ty = 0, tp = 0, tr = 0, ts = 1, tau = 120;   // cs/ts: lean factor
    let _nextAt = 0, _holdUntil = 0, _nodSign = 1, _side = 1;
    let _ptrX = 0, _ptrY = 0, _ptrAt = 0, _ptrDirty = false;

    // geometry (head space: CSS px, origin = face-box centre, y down, z toward viewer)
    let W = 0, H = 0, CW = 0, DPR = 1, ZC = 0, EYE = 0;
    // rings: 0 bezel lip front, 1 lip back, 2 case front, 3 case back, 4 taper end, 5 rear face
    const RING = 6;
    const SECTIONS = [0, 1, 2, 3, 3, 4, 4, 5];        // ring pairs joined by quads
    const NSEC = SECTIONS.length / 2;
    const NV = RING * NSEG + 9;                       // + tray 4, neck 4, head centre 1
    const V = new Float32Array(NV * 3);
    const CI = (RING * NSEG + 8) * 3;                 // head-centre vertex
    const Q = new Float32Array(NV * 3);               // rotated
    const S2 = new Float32Array(NV * 2);              // projected (canvas px)
    const NF = NSEC * NSEG + 3;                       // + rear cap + tray + neck
    const FZ = new Float32Array(NF), FO = new Uint16Array(NF), FL = new Float32Array(NF);
    const VENT_EDGES = new Int8Array(NSEG);           // straight left/right edges
    let SHADES = null;                                // 32 preformatted rgb() strings
    // current projection matrix (R * uniform scale)
    let m11 = 1, m12 = 0, m13 = 0, m21 = 0, m22 = 1, m23 = 0, m31 = 0, m32 = 0, m33 = 1;

    // ── CSS (injected once, only when this face is first started) ────────────
    const STYLE = `
.face-box.${MODE}{border-color:#0b0e14;will-change:transform;
  box-shadow:inset 0 0 30px var(--border-subtle),0 0 0 3px #0b0e14,
    0 0 0 var(--mh-b) #d6cab0,0 var(--mh-cd) 0 var(--mh-b) #cbbfa5}
.face-box.${MODE}.shake{animation:none}
.face-box.${MODE} .side-visualizer,.face-box.${MODE} .visualizer-container{display:none!important}
.face-box.${MODE}::before,.face-box.${MODE}::after{content:'';position:absolute;pointer-events:none}
.face-box.${MODE}::before{width:var(--mh-led);height:var(--mh-led);border-radius:50%;right:24%;
  bottom:calc(-1*var(--mh-chin)/2 - var(--mh-led)/2);background:#5df07a;box-shadow:0 0 6px #5df07a}
.face-box.${MODE}::after{width:15%;height:var(--mh-slot);border-radius:3px;right:3%;
  bottom:calc(-1*var(--mh-chin)/2 - var(--mh-slot)/2);background:#a99f88;box-shadow:inset 0 1px 2px rgba(0,0,0,.45)}
.mh-housing{position:absolute;pointer-events:none;z-index:0}
`;

    function _injectCss() {
        if (_styleEl && _styleEl.isConnected) return;
        _styleEl = document.createElement('style');
        _styleEl.id = 'monitor-head-css';
        _styleEl.textContent = STYLE;
        document.head.appendChild(_styleEl);
    }

    // ── Projection ───────────────────────────────────────────────────────────
    // CSS on the face-box:  transform-origin: 50% 50% -ZC;
    //   transform: translateY(-EYE) perspective(P) translateY(EYE) rotateY rotateX rotateZ scale3d(s,s,s)
    // so a head-space point p maps to  q = R * s * (p - (0,0,-ZC));  k = P / (P - q.z);
    //   screen = (q.x * k, (q.y + EYE) * k - EYE)   (relative to the face-box centre).
    // The pivot ZC sits mid-head so it turns in place; EYE puts the camera above the head.
    function _matrix(yaw, pitch, roll, s) {
        const ay = yaw * D2R, ax = pitch * D2R, az = roll * D2R;
        const sy = Math.sin(ay), cy_ = Math.cos(ay), sx = Math.sin(ax), cx = Math.cos(ax), sz = Math.sin(az), cz = Math.cos(az);
        // CSS matrices (column vectors): Ry * Rx * Rz
        const a11 = cz, a12 = -sz, a21 = cx * sz, a22 = cx * cz, a23 = -sx, a31 = sx * sz, a32 = sx * cz, a33 = cx;
        m11 = (cy_ * a11 + sy * a31) * s; m12 = (cy_ * a12 + sy * a32) * s; m13 = (sy * a33) * s;
        m21 = a21 * s; m22 = a22 * s; m23 = a23 * s;
        m31 = (-sy * a11 + cy_ * a31) * s; m32 = (-sy * a12 + cy_ * a32) * s; m33 = (cy_ * a33) * s;
    }

    /** Project all vertices with the current matrix into Q (view space) and S2 (px from centre, * mul, + off). */
    function _projectAll(mul, off) {
        for (let v = 0, i = 0, j = 0; v < NV; v++, i += 3, j += 2) {
            const x = V[i], y = V[i + 1], z = V[i + 2] + ZC;
            const qx = m11 * x + m12 * y + m13 * z, qy = m21 * x + m22 * y + m23 * z, qz = m31 * x + m32 * y + m33 * z;
            Q[i] = qx; Q[i + 1] = qy; Q[i + 2] = qz;
            const k = PERSP / (PERSP - qz);
            S2[j] = off + qx * k * mul; S2[j + 1] = off + ((qy + EYE) * k - EYE) * mul;
        }
    }

    // ── Geometry (once per start / resize) ───────────────────────────────────
    /** Write a rounded-rect outline ring (NSEG points, clockwise on screen) at depth z. */
    function _ring(k, hw, hh, cyo, rad, z) {
        let i = k * NSEG * 3;
        const cx = [hw - rad, hw - rad, -hw + rad, -hw + rad];
        const cyy = [-hh + rad, hh - rad, hh - rad, -hh + rad];
        const a0 = [-90, 0, 90, 180];
        for (let c = 0; c < 4; c++) {
            for (let s = 0; s < 4; s++) {
                const a = (a0[c] + s * 30) * D2R;
                V[i++] = cx[c] + Math.cos(a) * rad;
                V[i++] = cyo + cyy[c] + Math.sin(a) * rad;
                V[i++] = z;
            }
        }
    }

    function _geometry() {
        const b = Math.round(W * 0.075), chin = Math.round(W * 0.16), boxR = 25;
        const st = _box.style;
        st.setProperty('--mh-b', b + 'px');
        st.setProperty('--mh-cd', (chin - b) + 'px');
        st.setProperty('--mh-chin', (chin + b) + 'px');
        st.setProperty('--mh-led', Math.max(4, Math.round(W * 0.02)) + 'px');
        st.setProperty('--mh-slot', Math.max(4, Math.round(W * 0.022)) + 'px');

        // outer bezel = face-box + shadow spread b (top/sides) and chin (bottom)
        const hw = W / 2 + b, top = -H / 2 - b, bot = H / 2 + chin;
        const hh = (bot - top) / 2, oy = (bot + top) / 2, ro = boxR + b;
        const Wo = hw * 2, D = Wo * 1.0;                     // CRT: as deep as it is wide
        // mascot head (head-shape.ts): straight case to ~29% depth, taper to 0.7 at ~83%,
        // roll over onto a small rounded rear face at ~96%
        _ring(0, hw, hh, oy, ro, -1);
        _ring(1, hw, hh, oy, ro, -D * 0.07);
        _ring(2, hw * 0.955, hh * 0.955, oy, ro * 0.95, -D * 0.07);
        _ring(3, hw * 0.955, hh * 0.955, oy, ro * 0.95, -D * 0.30);
        _ring(4, hw * 0.70, hh * 0.68, oy - hh * 0.03, ro * 0.95, -D * 0.83);
        _ring(5, hw * 0.42, hh * 0.40, oy - hh * 0.04, Math.min(hw * 0.42, hh * 0.40) * 0.55, -D * 0.96);
        // tray (under the case) and neck stub
        let i = RING * NSEG * 3;
        // base plate sits inside the case footprint (never pokes out behind the taper)
        const ty0 = bot + W * 0.012, tx = Wo * 0.34, tz0 = -D * 0.10, tz1 = -D * 0.42;
        const tray = [-tx, ty0, tz0, tx, ty0, tz0, tx, ty0, tz1, -tx, ty0, tz1];
        const nx = Wo * 0.1, nz = -D * 0.30, ny1 = ty0 + W * 0.13;
        const neck = [-nx, ty0, nz, nx, ty0, nz, nx, ny1, nz, -nx, ny1, nz];
        for (let k = 0; k < 12; k++) V[i++] = tray[k];
        for (let k = 0; k < 12; k++) V[i++] = neck[k];
        V[CI] = 0; V[CI + 1] = oy; V[CI + 2] = -D * 0.45;   // orients normals outward
        VENT_EDGES.fill(0); VENT_EDGES[3] = 1; VENT_EDGES[11] = 1;   // right (3->4) and left (11->12) sides
        ZC = D * 0.42;                                      // pivot: mid-head
        return hh;
    }

    /** Pick the head scale so the widest poses stay inside the viewport, then size the canvas. */
    function _fit(hh) {
        const vw = window.innerWidth || 390, vh = window.innerHeight || 844;
        let s = SCALE_MAX, ext = 0;
        for (let pass = 0; pass < 3; pass++) {
            EYE = hh * 1.6 * s;                     // camera a little above the top of the head
            let mx = 0, my = 0;
            for (let yaw = -36; yaw <= 36; yaw += 12) {
                for (const pitch of [-14, -7, 12]) {
                    _matrix(yaw, pitch, 0, s * LEAN);
                    _projectAll(1, 0);
                    for (let j = 0; j < NV * 2; j += 2) {
                        const ax = Math.abs(S2[j]), ay = Math.abs(S2[j + 1]);
                        if (ax > mx) mx = ax; if (ay > my) my = ay;
                    }
                }
            }
            const fx = (vw / 2 - 8) / mx, fy = (vh * 0.46) / my;
            ext = Math.max(mx, my);
            if (fx >= 1 && fy >= 1) break;
            s *= Math.min(fx, fy) * 0.98;
        }
        SC = s;
        CW = Math.ceil(ext * 2 + 16);
    }

    function _layout() {
        if (!_box || !_cv) return;
        W = _box.offsetWidth; H = _box.offsetHeight;
        if (!W || !H) return;
        const hh = _geometry();
        _fit(hh);
        _box.style.transformOrigin = `50% 50% ${(-ZC).toFixed(1)}px`;
        DPR = Math.min(window.devicePixelRatio || 1, DPR_MAX);
        _cv.width = Math.round(CW * DPR); _cv.height = Math.round(CW * DPR);
        _cv.style.width = CW + 'px'; _cv.style.height = CW + 'px';
        _cv.style.left = (_box.offsetLeft + W / 2 - CW / 2) + 'px';
        _cv.style.top = (_box.offsetTop + H / 2 - CW / 2) + 'px';
        _applyBox(); _draw();
    }

    function _shades() {
        SHADES = new Array(32);
        for (let k = 0; k < 32; k++) {
            const f = 0.40 + 0.60 * (k / 31);
            SHADES[k] = `rgb(${Math.round(224 * f)},${Math.round(210 * f)},${Math.round(182 * f)})`;
        }
    }

    // light from upper-front-left, in view space (y down, z toward viewer)
    const LX = -0.38, LY = -0.72, LZ = 0.58;
    let _nf = 0;
    /** Queue quad a,b,c,d (vertex indices) as face f if it faces the eye. */
    function _addQuad(a, b, c, d, f, twoSided) {
        const ia = a * 3, ib = b * 3, ic = c * 3, id = d * 3;
        const mx = (Q[ia] + Q[ib] + Q[ic] + Q[id]) * 0.25, my = (Q[ia + 1] + Q[ib + 1] + Q[ic + 1] + Q[id + 1]) * 0.25,
              mz = (Q[ia + 2] + Q[ib + 2] + Q[ic + 2] + Q[id + 2]) * 0.25;
        const ux = Q[ic] - Q[ia], uy = Q[ic + 1] - Q[ia + 1], uz = Q[ic + 2] - Q[ia + 2];
        const vx = Q[id] - Q[ib], vy = Q[id + 1] - Q[ib + 1], vz = Q[id + 2] - Q[ib + 2];
        let nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
        const len = Math.hypot(nx, ny, nz);
        if (len < 1e-6) return;                                   // degenerate (zero-width lip seam)
        nx /= len; ny /= len; nz /= len;
        // the eye sits at (0, -EYE, PERSP) in view space
        const ex = -mx, ey = -EYE - my, ez = PERSP - mz;
        if (twoSided) {
            if (nx * ex + ny * ey + nz * ez < 0) { nx = -nx; ny = -ny; nz = -nz; }
        } else {
            if (nx * (mx - Q[CI]) + ny * (my - Q[CI + 1]) + nz * (mz - Q[CI + 2]) < 0) { nx = -nx; ny = -ny; nz = -nz; }
            if (nx * ex + ny * ey + nz * ez <= 0) return;           // back face
        }
        FZ[_nf] = mz; FO[_nf] = f; FL[_nf] = clamp(nx * LX + ny * LY + nz * LZ, 0, 1); _nf++;
    }

    // ── Render (only while the pose changes) ─────────────────────────────────
    function _draw() {
        if (!_ctx || !W) return;
        const ctx = _ctx;
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, _cv.width, _cv.height);
        _matrix(cy, cp, cr, SC * cs);
        _projectAll(DPR, CW / 2 * DPR);

        _nf = 0;
        // f: section * NSEG + edge, then rear cap, tray, neck
        for (let sct = 0; sct < NSEC; sct++) {
            const r0 = SECTIONS[sct * 2] * NSEG, r1 = SECTIONS[sct * 2 + 1] * NSEG;
            for (let e = 0; e < NSEG; e++) {
                const e2 = (e + 1) % NSEG;
                _addQuad(r0 + e, r0 + e2, r1 + e2, r1 + e, sct * NSEG + e, false);
            }
        }
        const CAP = NSEC * NSEG, TRAY = CAP + 1, NECK = CAP + 2, t0 = RING * NSEG, rr = 5 * NSEG;
        _addQuad(rr, rr + 4, rr + 8, rr + 12, CAP, false);
        _addQuad(t0, t0 + 1, t0 + 2, t0 + 3, TRAY, false);    // faces down: only seen when looking up at it
        _addQuad(t0 + 4, t0 + 5, t0 + 6, t0 + 7, NECK, true);

        // painter's order: farthest first (insertion sort, no allocation)
        const nf = _nf;
        for (let i = 1; i < nf; i++) {
            const z = FZ[i], o = FO[i], l = FL[i]; let j = i - 1;
            while (j >= 0 && FZ[j] > z) { FZ[j + 1] = FZ[j]; FO[j + 1] = FO[j]; FL[j + 1] = FL[j]; j--; }
            FZ[j + 1] = z; FO[j + 1] = o; FL[j + 1] = l;
        }
        ctx.lineJoin = 'round';
        for (let k = 0; k < nf; k++) {
            const f = FO[k];
            ctx.beginPath();
            if (f < CAP) {
                const sct = (f / NSEG) | 0, e = f % NSEG, e2 = (e + 1) % NSEG;
                const r0 = SECTIONS[sct * 2] * NSEG, r1 = SECTIONS[sct * 2 + 1] * NSEG;
                ctx.moveTo(S2[(r0 + e) * 2], S2[(r0 + e) * 2 + 1]);
                ctx.lineTo(S2[(r0 + e2) * 2], S2[(r0 + e2) * 2 + 1]);
                ctx.lineTo(S2[(r1 + e2) * 2], S2[(r1 + e2) * 2 + 1]);
                ctx.lineTo(S2[(r1 + e) * 2], S2[(r1 + e) * 2 + 1]);
            } else if (f === CAP) {
                ctx.moveTo(S2[rr * 2], S2[rr * 2 + 1]);
                for (let p = 1; p < NSEG; p++) ctx.lineTo(S2[(rr + p) * 2], S2[(rr + p) * 2 + 1]);
            } else {
                const base = t0 + (f === TRAY ? 0 : 4);
                ctx.moveTo(S2[base * 2], S2[base * 2 + 1]);
                for (let p = 1; p < 4; p++) ctx.lineTo(S2[(base + p) * 2], S2[(base + p) * 2 + 1]);
            }
            ctx.closePath();
            const shade = f === NECK ? 3 : f === TRAY ? Math.round(FL[k] * 20) + 4 : Math.round(FL[k] * 31);
            ctx.fillStyle = f === NECK ? '#1b2130' : SHADES[shade];
            ctx.fill();
            ctx.strokeStyle = SHADES[Math.max(0, shade - 4)];
            ctx.lineWidth = DPR * 0.8;
            ctx.stroke();
            // vent slats on the straight sides of the taper (section 2: rings 3 -> 4)
            if (f >= 2 * NSEG && f < 3 * NSEG && VENT_EDGES[f - 2 * NSEG]) {
                const e = f - 2 * NSEG, e2 = e + 1, r0 = 3 * NSEG, r1 = 4 * NSEG;
                const ax0 = S2[(r0 + e) * 2], ay0 = S2[(r0 + e) * 2 + 1], ax1 = S2[(r0 + e2) * 2], ay1 = S2[(r0 + e2) * 2 + 1];
                const bx0 = S2[(r1 + e) * 2], by0 = S2[(r1 + e) * 2 + 1], bx1 = S2[(r1 + e2) * 2], by1 = S2[(r1 + e2) * 2 + 1];
                ctx.beginPath();
                for (let sl = 0; sl < 13; sl++) {
                    const t = 0.2 + 0.6 * (sl / 12);
                    const fx = ax0 + (ax1 - ax0) * t, fy = ay0 + (ay1 - ay0) * t;
                    const gx = bx0 + (bx1 - bx0) * t, gy = by0 + (by1 - by0) * t;
                    ctx.moveTo(fx + (gx - fx) * 0.12, fy + (gy - fy) * 0.12);
                    ctx.lineTo(fx + (gx - fx) * 0.62, fy + (gy - fy) * 0.62);
                }
                ctx.strokeStyle = SHADES[Math.max(0, shade - 13)];
                ctx.lineWidth = DPR * 1.3;
                ctx.stroke();
            }
        }
    }

    function _applyBox() {
        if (!_box) return;
        const s = (SC * cs).toFixed(4), e = EYE.toFixed(1);
        _box.style.transform = `translateY(${-e}px) perspective(${PERSP}px) translateY(${e}px) rotateY(${cy.toFixed(2)}deg) rotateX(${cp.toFixed(2)}deg) rotateZ(${cr.toFixed(2)}deg) scale3d(${s},${s},${s})`;
    }

    // ── Motion: rAF only while moving ────────────────────────────────────────
    function _frame(now) {
        _raf = null;
        if (!_box) return;
        if (now - _lastFrame < FRAME_MS) { _raf = requestAnimationFrame(_frame); return; }
        const dt = Math.min(100, now - (_lastT || now)); _lastT = now; _lastFrame = now;
        const k = 1 - Math.exp(-dt / tau);
        cy += (ty - cy) * k; cp += (tp - cp) * k; cr += (tr - cr) * k; cs += (ts - cs) * k;
        const done = Math.abs(ty - cy) < 0.05 && Math.abs(tp - cp) < 0.05 && Math.abs(tr - cr) < 0.05 && Math.abs(ts - cs) < 0.0005;
        if (done) { cy = ty; cp = tp; cr = tr; cs = ts; }
        _applyBox(); _draw();
        if (!done) _raf = requestAnimationFrame(_frame);
    }

    function _go(yaw, pitch, roll, lean, ms) {
        ty = yaw; tp = pitch; tr = roll; ts = lean; tau = Math.max(30, ms / 3);
        if (!_raf && _box) { _lastT = 0; _lastFrame = 0; _raf = requestAnimationFrame(_frame); }
    }

    function _snap(yaw, pitch, roll, lean) {
        cy = ty = yaw; cp = tp = pitch; cr = tr = roll; cs = ts = lean;
        _applyBox(); _draw();
    }

    function _lookPupils(yaw, pitch) {
        // eyes lead the head (same pupil element + 0.1s transition the eyes face uses)
        if (!_lp || !_rp) return;
        const t = `translate(${(clamp(yaw / 30, -1, 1) * 12).toFixed(1)}px,${(clamp(-pitch / 12, -1, 1) * 10).toFixed(1)}px)`;
        _lp.style.transform = t; _rp.style.transform = t;
    }

    function _tick() {
        _timer = null;
        if (!_box || document.hidden) return;                // visibilitychange restarts it
        _timer = setTimeout(_tick, TICK_MS);
        if (document.body.classList.contains('canvas-active')) return;   // face is hidden

        const now = performance.now();
        if (_ptrDirty && now < _ptrAt + 2500) {               // pointer / touch wins
            _ptrDirty = false;
            const mx = window.innerWidth / 2, my = window.innerHeight * 0.42;
            const yaw = clamp((_ptrX - mx) / mx * 34, -34, 34);
            const pitch = clamp(-(_ptrY - my) / my * 14 - 4, -14, 12);
            _go(yaw, pitch, -yaw * 0.08, 1, 380);
            _nextAt = now + 900;
            return;
        }
        if (now < _holdUntil || now < _nextAt) return;

        const thinking = _leftEye && _leftEye.classList.contains('thinking');
        const listening = _leftEye && _leftEye.classList.contains('listening');
        const speaking = _statusDot && _statusDot.classList.contains('speaking');
        if (speaking) {
            const amp = clamp(+window.ttsAmplitude || 0.5, 0.15, 1);
            _nodSign = -_nodSign;
            const base = Math.abs(ty) < 8 ? _side * REST_YAW : ty;
            _go(clamp(base * 0.85 + rnd(-4, 4), -24, 24), -5 + _nodSign * (2 + amp * 3), rnd(-2, 2), 1, 260);
            _nextAt = now + rnd(300, 480);
        } else if (thinking) {
            _go(_side * rnd(18, 26), rnd(6, 10), -_side * rnd(3, 6), 1, 900);
            _nextAt = now + rnd(1200, 2000);
        } else if (listening) {
            _nodSign = -_nodSign;
            _go(_side * rnd(9, 14), rnd(-8, -4), _nodSign * rnd(2, 4), LEAN, 700);
            _lookPupils(0, 0);
            _nextAt = now + rnd(1400, 2200);
        } else {
            // idle: big glances to both sides (shows the CRT taper), back to a 3/4 rest
            let yaw, pitch;
            if (Math.random() < 0.35) { yaw = _side * REST_YAW + rnd(-3, 3); pitch = REST_PITCH + rnd(-2, 2); }
            else { _side = Math.random() < 0.65 ? -_side : _side; yaw = _side * rnd(24, 34); pitch = rnd(-12, 4); }
            _lookPupils(yaw, pitch);
            _go(yaw, pitch, rnd(-3, 3), 1, 500 + Math.abs(yaw - ty) * 12);
            _nextAt = now + rnd(1600, 4000);
        }
    }

    // ── Listeners (bound once) ───────────────────────────────────────────────
    function _onPointer(e) { _ptrX = e.clientX; _ptrY = e.clientY; _ptrAt = performance.now(); _ptrDirty = true; }
    function _onVis() { if (!document.hidden && _box && !_reduced && !_timer) _timer = setTimeout(_tick, TICK_MS); }
    function _onResize() {
        if (_resizeT) clearTimeout(_resizeT);
        _resizeT = setTimeout(() => { _resizeT = null; _layout(); }, 150);
    }

    // ── Public API ───────────────────────────────────────────────────────────
    function start(container) {
        stop();
        if (!container) return;
        _box = container;
        _injectCss();
        if (!SHADES) _shades();

        // exactly what the 'eyes' face does: make sure the classic eyes are shown
        const eyesEl = container.querySelector('.eyes-container');
        if (eyesEl) eyesEl.style.display = 'flex';
        const oldOrb = container.querySelector('#orb-canvas');
        if (oldOrb) oldOrb.remove();

        _leftEye = document.getElementById('left-eye');
        _statusDot = document.getElementById('status-dot');
        _lp = document.getElementById('left-pupil-container');
        _rp = document.getElementById('right-pupil-container');

        container.classList.add(MODE);
        _cont = container.parentElement;
        _cv = document.createElement('canvas');
        _cv.className = 'mh-housing';
        _cv.setAttribute('aria-hidden', 'true');
        if (_cont) _cont.insertBefore(_cv, container);     // behind the face-box (z-index 0 < 1)
        _ctx = _cv.getContext('2d');

        _reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        _nextAt = 0; _holdUntil = 0; _side = 1;
        if (_reduced) { cy = ty = -20; cp = tp = -8; } else { cy = ty = REST_YAW; cp = tp = REST_PITCH; }
        cr = tr = 0; cs = ts = 1;
        _layout();                                            // also draws the rest pose
        if (!_reduced) {
            window.addEventListener('pointermove', _onPointer, { passive: true });
            window.addEventListener('pointerdown', _onPointer, { passive: true });
            document.addEventListener('visibilitychange', _onVis);
            _timer = setTimeout(_tick, 600);
        }
        window.addEventListener('resize', _onResize, { passive: true });
    }

    function stop() {
        if (_timer) { clearTimeout(_timer); _timer = null; }
        if (_raf) { cancelAnimationFrame(_raf); _raf = null; }
        if (_resizeT) { clearTimeout(_resizeT); _resizeT = null; }
        window.removeEventListener('pointermove', _onPointer);
        window.removeEventListener('pointerdown', _onPointer);
        window.removeEventListener('resize', _onResize);
        document.removeEventListener('visibilitychange', _onVis);
        if (_cv && _cv.parentNode) _cv.parentNode.removeChild(_cv);
        _cv = null; _ctx = null;
        if (_box) {
            _box.classList.remove(MODE);
            const st = _box.style;
            st.transform = ''; st.transformOrigin = '';
            ['--mh-b', '--mh-cd', '--mh-chin', '--mh-led', '--mh-slot'].forEach(p => st.removeProperty(p));
        }
        if (_lp) _lp.style.transform = '';
        if (_rp) _rp.style.transform = '';
        _box = null; _cont = null; _leftEye = null; _statusDot = null; _lp = null; _rp = null;
    }

    // Mood lives on the shared eyes (FaceModule classes); the head reads it on its
    // next tick, so these only make the next pose come sooner.
    function setMood(_mood) { _nextAt = 0; }
    function setThinking(_v) { _nextAt = 0; }

    /** Demo / test hook: hold a pose (deg) for holdMs; instant = jump without animating. */
    function lookAt(yaw, pitch, holdMs, instant) {
        if (!_box) return;
        yaw = +yaw || 0; pitch = +pitch || 0;
        _lookPupils(yaw, pitch);
        if (instant) _snap(yaw, pitch, 0, 1); else _go(yaw, pitch, 0, 1, 400);
        _holdUntil = performance.now() + (holdMs || 4000);
    }

    /** Test hook: where the face code projects a head-space point (px from the face-box centre). */
    function _project(x, y, z) {
        _matrix(cy, cp, cr, SC * cs);
        const zz = z + ZC;
        const qx = m11 * x + m12 * y + m13 * zz, qy = m21 * x + m22 * y + m23 * zz, qz = m31 * x + m32 * y + m33 * zz;
        const k = PERSP / (PERSP - qz);
        return [qx * k, (qy + EYE) * k - EYE];
    }

    return { start, stop, setMood, setThinking, lookAt, _project,
             _state: () => ({ yaw: cy, pitch: cp, roll: cr, scale: SC * cs, moving: !!_raf, timer: !!_timer, zc: ZC, eye: EYE, canvas: CW }) };
})();

// Self-register with the FaceRenderer plugin system (same pattern as HaloSmokeFace)
if (window.FaceRenderer?.registerFace) {
    window.FaceRenderer.registerFace('monitor-head', window.MonitorHeadFace, {
        name: 'AI Eyes Monitor',
        description: 'The classic AI Eyes on the JamBot CRT monitor head, looking around in 3D'
    });
}

/**
 * MonitorHeadFace — the classic "AI Eyes" face on the screen of the JamBot
 * computer-monitor head, with the head turning in 3D to look around.
 *
 * It does NOT redraw the face. The eyes, eyelids, moods, blink, pupil look and
 * the audio-reactive waveform mouth are the very same DOM elements and code the
 * 'eyes' face uses (AppShell .eyes-container + #waveform-canvas, driven by
 * FaceModule / WaveformModule in app.js). This file only adds the monitor and
 * the head motion:
 *   - the screen IS the existing .face-box; its bezel (with power LED and drive
 *     slot) is drawn in the same layer with box-shadows and two pseudo elements,
 *     and the whole box gets ONE CSS 3D transform (perspective + yaw/pitch/roll);
 *   - the CRT housing behind it (case, taper, vents, base tray, neck stub) is
 *     ~35 flat-shaded polygons drawn on ONE small 2D canvas behind the face-box,
 *     with the same projection, so the two line up.
 *
 * Weight: no WebGL, no library, no permanent render loop. A requestAnimationFrame
 * loop runs only while the head is moving (capped at 30 fps) and stops when the
 * pose is reached; an 8 Hz timer picks the next pose and stops when the tab is
 * hidden or the face is switched off. Canvas DPR is capped at 1.5. Geometry and
 * colours are preallocated, so a frame allocates nothing but the transform string.
 * prefers-reduced-motion: a still 3/4 head (eyes and mouth keep working).
 *
 * Reads (never writes) app state: #left-eye mood classes ('thinking',
 * 'listening'), #status-dot class 'speaking', window.ttsAmplitude.
 *
 * Exposes: window.MonitorHeadFace.start(container), .stop(), .setMood(),
 *          .lookAt(yawDeg, pitchDeg, holdMs) (demo / test hook).
 */
window.MonitorHeadFace = (function () {
    'use strict';

    const MODE = 'monitor-head-mode';
    const TICK_MS = 125;          // 8 Hz pose picker (not a render loop)
    const FRAME_MS = 32;          // <= 30 fps while moving
    const SCALE = 0.8;            // the head is ~1.2x the face-box; scale it back in
    const LEAN = 1.035;           // listening: lean in
    const PERSP = 1100;           // px, same value for the CSS transform and the canvas
    const DPR_MAX = 1.5;
    const D2R = Math.PI / 180;
    const NSEG = 16;              // outline points (4 per rounded corner)

    const clamp = (x, a, b) => (x < a ? a : x > b ? b : x);
    const rnd = (a, b) => a + Math.random() * (b - a);

    let _box = null, _cont = null, _cv = null, _ctx = null, _styleEl = null;
    let _timer = null, _raf = null, _resizeT = null, _lastFrame = 0, _lastT = 0;
    let _reduced = false;
    let _leftEye = null, _statusDot = null, _lp = null, _rp = null;
    // pose: current (c*) and target (t*), plus the smoothing time constant
    let cy = 0, cp = 0, cr = 0, cs = SCALE, ty = 0, tp = 0, tr = 0, ts = SCALE, tau = 120;
    let _nextAt = 0, _holdUntil = 0, _nodSign = 1;
    let _ptrX = 0, _ptrY = 0, _ptrAt = 0, _ptrDirty = false;

    // geometry (head space: CSS px, origin = face-box centre, y down, z toward viewer)
    let W = 0, H = 0, CW = 0, DPR = 1;
    const RING = 4;                                   // rings of NSEG points
    const V = new Float32Array(RING * NSEG * 3 + 9 * 3);      // model vertices (+ tray 4, neck 4, head centre 1)
    const CI = (RING * NSEG + 8) * 3;                 // index of the head-centre vertex
    const Q = new Float32Array(V.length);             // rotated
    const S2 = new Float32Array((V.length / 3) * 2);  // projected (canvas px)
    // faces: 2 sections x NSEG quads + back cap + tray + neck
    const NF = 2 * NSEG + 3;
    const FZ = new Float32Array(NF), FO = new Uint16Array(NF), FL = new Float32Array(NF);
    const SIDE_EDGES = new Int8Array(NSEG);           // 1 = straight left/right edge (vents)
    let SHADES = null;                                // 32 preformatted rgb() strings

    // ── CSS (injected once, only when this face is first started) ────────────
    const STYLE = `
.face-box.${MODE}{border-color:#0b0e14;will-change:transform;transform-origin:50% 50%;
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

    // ── Geometry (once per start / resize) ───────────────────────────────────
    /** Write a rounded-rect outline ring (NSEG points) at depth z into V. */
    function _ring(k, hw, hh, cyo, rad, z) {
        let i = k * NSEG * 3;
        // corners: TR, BR, BL, TL (clockwise on screen), 4 points each 0..90 deg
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

    function _layout() {
        if (!_box || !_cv) return;
        W = _box.offsetWidth; H = _box.offsetHeight;
        if (!W || !H) return;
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
        const Wo = hw * 2, d1 = Wo * 0.14, D = d1 + Wo * 0.62;
        _ring(0, hw, hh, oy, ro, -1);
        _ring(1, hw, hh, oy, ro, -d1);
        _ring(2, hw * 0.95, hh * 0.95, oy, ro * 0.95, -d1);
        _ring(3, hw * 0.56, hh * 0.52, oy, Math.min(hw * 0.56, hh * 0.52) * 0.5, -D);
        // tray (under the case) and neck stub
        let i = RING * NSEG * 3;
        const ty0 = bot + W * 0.012, tx = Wo * 0.4, tz0 = -Wo * 0.08, tz1 = -Wo * 0.58;
        const tray = [-tx, ty0, tz0, tx, ty0, tz0, tx, ty0, tz1, -tx, ty0, tz1];
        const nx = Wo * 0.1, nz = -Wo * 0.33, ny1 = ty0 + W * 0.13;
        const neck = [-nx, ty0, nz, nx, ty0, nz, nx, ny1, nz, -nx, ny1, nz];
        for (let k = 0; k < 12; k++) V[i++] = tray[k];
        for (let k = 0; k < 12; k++) V[i++] = neck[k];
        V[CI] = 0; V[CI + 1] = oy; V[CI + 2] = -D / 2;     // used to orient normals outward
        // straight left / right edges of the outline (vent faces): edge from point 3->4 is right side, 11->12 left
        SIDE_EDGES.fill(0); SIDE_EDGES[3] = 1; SIDE_EDGES[11] = 1;

        // canvas: square around the head, DPR capped
        DPR = Math.min(window.devicePixelRatio || 1, DPR_MAX);
        CW = Math.ceil(Math.max(W, H) * 1.45);     // head (scaled 0.8) incl. tray + neck fits with margin
        _cv.width = Math.round(CW * DPR); _cv.height = Math.round(CW * DPR);
        _cv.style.width = CW + 'px'; _cv.style.height = CW + 'px';
        _cv.style.left = (_box.offsetLeft + W / 2 - CW / 2) + 'px';
        _cv.style.top = (_box.offsetTop + H / 2 - CW / 2) + 'px';
        _draw();
    }

    function _shades() {
        SHADES = new Array(32);
        for (let k = 0; k < 32; k++) {
            const f = 0.42 + 0.58 * (k / 31);
            SHADES[k] = `rgb(${Math.round(222 * f)},${Math.round(208 * f)},${Math.round(180 * f)})`;
        }
    }


    // light from upper-front-left, in view space (y down, z toward viewer)
    const LX = -0.35, LY = -0.65, LZ = 0.67;
    let _nf = 0;
    /** Queue quad a,b,c,d (vertex indices) as face f if it faces the eye. */
    function _addQuad(a, b, c, d, f, twoSided) {
        const ia = a * 3, ib = b * 3, ic = c * 3, id = d * 3;
        const mx = (Q[ia] + Q[ib] + Q[ic] + Q[id]) * 0.25, my = (Q[ia + 1] + Q[ib + 1] + Q[ic + 1] + Q[id + 1]) * 0.25,
              mz = (Q[ia + 2] + Q[ib + 2] + Q[ic + 2] + Q[id + 2]) * 0.25;
        const ux = Q[ic] - Q[ia], uy = Q[ic + 1] - Q[ia + 1], uz = Q[ic + 2] - Q[ia + 2];
        const vx = Q[id] - Q[ib], vy = Q[id + 1] - Q[ib + 1], vz = Q[id + 2] - Q[ib + 2];
        let nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
        const len = Math.hypot(nx, ny, nz) || 1; nx /= len; ny /= len; nz /= len;
        const toEye = -nx * mx - ny * my + nz * (PERSP - mz);
        if (twoSided) {
            if (toEye < 0) { nx = -nx; ny = -ny; nz = -nz; }
        } else {
            // outward = away from the head centre
            if (nx * (mx - Q[CI]) + ny * (my - Q[CI + 1]) + nz * (mz - Q[CI + 2]) < 0) { nx = -nx; ny = -ny; nz = -nz; }
            if (-nx * mx - ny * my + nz * (PERSP - mz) <= 0) return;     // back face
        }
        FZ[_nf] = mz; FO[_nf] = f; FL[_nf] = clamp(nx * LX + ny * LY + nz * LZ, 0, 1); _nf++;
    }

    // ── Render (only while the pose changes) ─────────────────────────────────
    function _draw() {
        if (!_ctx || !W) return;
        const ctx = _ctx;
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, _cv.width, _cv.height);

        // R = Ry(yaw) * Rx(pitch) * Rz(roll), CSS matrices (column vectors), then scale
        const ay = cy * D2R, ax = cp * D2R, az = cr * D2R;
        const sy = Math.sin(ay), cy_ = Math.cos(ay), sx = Math.sin(ax), cx = Math.cos(ax), sz = Math.sin(az), cz = Math.cos(az);
        // Rx*Rz
        const a11 = cz, a12 = -sz, a13 = 0;
        const a21 = cx * sz, a22 = cx * cz, a23 = -sx;
        const a31 = sx * sz, a32 = sx * cz, a33 = cx;
        // Ry*(Rx*Rz)
        const m11 = (cy_ * a11 + sy * a31) * cs, m12 = (cy_ * a12 + sy * a32) * cs, m13 = (cy_ * a13 + sy * a33) * cs;
        const m21 = a21 * cs, m22 = a22 * cs, m23 = a23 * cs;
        const m31 = (-sy * a11 + cy_ * a31) * cs, m32 = (-sy * a12 + cy_ * a32) * cs, m33 = (-sy * a13 + cy_ * a33) * cs;

        const n = V.length / 3, half = CW / 2;
        for (let v = 0, i = 0, j = 0; v < n; v++, i += 3, j += 2) {
            const x = V[i], y = V[i + 1], z = V[i + 2];
            const qx = m11 * x + m12 * y + m13 * z, qy = m21 * x + m22 * y + m23 * z, qz = m31 * x + m32 * y + m33 * z;
            Q[i] = qx; Q[i + 1] = qy; Q[i + 2] = qz;
            const k = PERSP / (PERSP - qz);
            S2[j] = (half + qx * k) * DPR; S2[j + 1] = (half + qy * k) * DPR;
        }

        _nf = 0;
        // faces are identified by f: 0..15 case quads, 16..31 taper quads, 32 back cap, 33 tray, 34 neck
        for (let e = 0; e < NSEG; e++) {
            const e2 = (e + 1) % NSEG;
            _addQuad(e, e2, NSEG + e2, NSEG + e, e, false);
            _addQuad(2 * NSEG + e, 2 * NSEG + e2, 3 * NSEG + e2, 3 * NSEG + e, NSEG + e, false);
        }
        _addQuad(3 * NSEG, 3 * NSEG + 4, 3 * NSEG + 8, 3 * NSEG + 12, 32, false);
        const t0 = RING * NSEG;
        _addQuad(t0, t0 + 1, t0 + 2, t0 + 3, 33, true);
        _addQuad(t0 + 4, t0 + 5, t0 + 6, t0 + 7, 34, true);

        // painter's order: farthest first (insertion sort, nf <= 35, no allocation)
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
            if (f < 32) {
                const sec = f < NSEG ? 0 : 1, e = f % NSEG, e2 = (e + 1) % NSEG;
                const r0 = sec === 0 ? 0 : 2 * NSEG, r1 = r0 + NSEG;
                ctx.moveTo(S2[(r0 + e) * 2], S2[(r0 + e) * 2 + 1]);
                ctx.lineTo(S2[(r0 + e2) * 2], S2[(r0 + e2) * 2 + 1]);
                ctx.lineTo(S2[(r1 + e2) * 2], S2[(r1 + e2) * 2 + 1]);
                ctx.lineTo(S2[(r1 + e) * 2], S2[(r1 + e) * 2 + 1]);
            } else if (f === 32) {
                const r = 3 * NSEG;
                ctx.moveTo(S2[r * 2], S2[r * 2 + 1]);
                for (let p = 1; p < NSEG; p++) ctx.lineTo(S2[(r + p) * 2], S2[(r + p) * 2 + 1]);
            } else {
                const base = t0 + (f === 33 ? 0 : 4);
                ctx.moveTo(S2[base * 2], S2[base * 2 + 1]);
                for (let p = 1; p < 4; p++) ctx.lineTo(S2[(base + p) * 2], S2[(base + p) * 2 + 1]);
            }
            ctx.closePath();
            const shade = f === 34 ? 3 : f === 33 ? Math.round(FL[k] * 20) + 4 : Math.round(FL[k] * 31);
            ctx.fillStyle = f === 34 ? '#1b2130' : SHADES[shade];
            ctx.fill();
            ctx.strokeStyle = SHADES[Math.max(0, shade - 3)];
            ctx.lineWidth = DPR * 0.8;
            ctx.stroke();
            // vents on the straight side faces of the taper
            if (f >= NSEG && f < 32 && SIDE_EDGES[f - NSEG]) {
                const e = f - NSEG, e2 = e + 1, r0 = 2 * NSEG, r1 = 3 * NSEG;
                const ax0 = S2[(r0 + e) * 2], ay0 = S2[(r0 + e) * 2 + 1], ax1 = S2[(r0 + e2) * 2], ay1 = S2[(r0 + e2) * 2 + 1];
                const bx0 = S2[(r1 + e) * 2], by0 = S2[(r1 + e) * 2 + 1], bx1 = S2[(r1 + e2) * 2], by1 = S2[(r1 + e2) * 2 + 1];
                ctx.beginPath();
                for (let s = 0; s < 11; s++) {
                    const t = 0.25 + 0.5 * (s / 10);            // across the edge (top..bottom)
                    const fx = ax0 + (ax1 - ax0) * t, fy = ay0 + (ay1 - ay0) * t;
                    const gx = bx0 + (bx1 - bx0) * t, gy = by0 + (by1 - by0) * t;
                    ctx.moveTo(fx + (gx - fx) * 0.18, fy + (gy - fy) * 0.18);
                    ctx.lineTo(fx + (gx - fx) * 0.62, fy + (gy - fy) * 0.62);
                }
                ctx.strokeStyle = SHADES[Math.max(0, shade - 12)];
                ctx.lineWidth = DPR * 1.2;
                ctx.stroke();
            }
        }
    }

    function _applyBox() {
        if (!_box) return;
        _box.style.transform = `perspective(${PERSP}px) rotateY(${cy.toFixed(2)}deg) rotateX(${cp.toFixed(2)}deg) rotateZ(${cr.toFixed(2)}deg) scale(${cs.toFixed(4)})`;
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

    function _go(yaw, pitch, roll, scale, ms) {
        ty = yaw; tp = pitch; tr = roll; ts = scale; tau = Math.max(30, ms / 3);
        if (!_raf && _box) { _lastT = 0; _lastFrame = 0; _raf = requestAnimationFrame(_frame); }
    }

    function _snap(yaw, pitch, roll, scale) {
        cy = ty = yaw; cp = tp = pitch; cr = tr = roll; cs = ts = scale;
        _applyBox(); _draw();
    }

    function _lookPupils(yaw, pitch) {
        // eyes lead the head (same pupil element + 0.1s transition the eyes face uses)
        if (!_lp || !_rp) return;
        const t = `translate(${(clamp(yaw / 25, -1, 1) * 12).toFixed(1)}px,${(clamp(-pitch / 12, -1, 1) * 10).toFixed(1)}px)`;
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
            const yaw = clamp((_ptrX - mx) / mx * 28, -28, 28);
            const pitch = clamp(-(_ptrY - my) / my * 14, -12, 14);
            _go(yaw, pitch, -yaw * 0.08, SCALE, 380);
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
            _go(clamp(ty * 0.6 + rnd(-4, 4), -14, 14), 1 + _nodSign * (2 + amp * 4), rnd(-2, 2), SCALE, 260);
            _nextAt = now + rnd(300, 480);
        } else if (thinking) {
            _go(rnd(10, 18), rnd(8, 12), -rnd(3, 6), SCALE, 900);
            _nextAt = now + rnd(1200, 2000);
        } else if (listening) {
            _nodSign = -_nodSign;
            _go(rnd(-4, 4), rnd(-1, 2), _nodSign * rnd(2, 5), SCALE * LEAN, 700);
            _lookPupils(0, 0);
            _nextAt = now + rnd(1400, 2200);
        } else {
            let yaw, pitch;
            if (Math.random() < 0.3) { yaw = rnd(-4, 4); pitch = rnd(-2, 3); }
            else { yaw = rnd(-24, 24); pitch = rnd(-6, 9); }
            _lookPupils(yaw, pitch);
            _go(yaw, pitch, rnd(-3, 3), SCALE, 450 + Math.abs(yaw - ty) * 14);
            _nextAt = now + rnd(1600, 4200);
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
        _layout();

        _reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        _nextAt = 0; _holdUntil = 0;
        if (_reduced) {
            _snap(-14, 3, 0, SCALE);                         // still 3/4 head
        } else {
            _snap(0, 0, 0, SCALE);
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
            st.transform = '';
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

    /** Demo / test hook: hold a pose (deg) for holdMs (0 = jump, no animation). */
    function lookAt(yaw, pitch, holdMs, instant) {
        if (!_box) return;
        _lookPupils(+yaw || 0, +pitch || 0);
        if (instant) _snap(+yaw || 0, +pitch || 0, 0, SCALE);
        else _go(+yaw || 0, +pitch || 0, 0, SCALE, 400);
        _holdUntil = performance.now() + (holdMs || 4000);
    }

    return { start, stop, setMood, setThinking, lookAt, _state: () => ({ yaw: cy, pitch: cp, roll: cr, scale: cs, moving: !!_raf, timer: !!_timer }) };
})();

// Self-register with the FaceRenderer plugin system (same pattern as HaloSmokeFace)
if (window.FaceRenderer?.registerFace) {
    window.FaceRenderer.registerFace('monitor-head', window.MonitorHeadFace, {
        name: 'AI Eyes Monitor',
        description: 'The classic AI Eyes on the JamBot monitor head, looking around in 3D'
    });
}

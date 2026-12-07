/**
 * MonitorHeadFace — the classic "AI Eyes" face, sitting on the screen of the
 * JamBot computer-monitor head, with the head turning in 3D to look around.
 *
 * It does NOT redraw the face. The eyes, eyelids, moods, blink, pupil look and
 * the audio-reactive waveform mouth are the very same DOM elements and code the
 * 'eyes' face uses (AppShell .eyes-container + #waveform-canvas, driven by
 * FaceModule / WaveformModule in app.js). This file only adds:
 *   (a) a monitor shell (bezel, tapered CRT housing, base tray, neck stub)
 *       built from ~11 plain DOM planes around .face-box, so the face-box
 *       itself becomes the screen, and
 *   (b) a head pose (yaw / pitch / roll) set with the CSS `rotate` property and
 *       animated by CSS transitions.
 *
 * Weight: no WebGL, no canvas, no rAF loop. The compositor animates the pose;
 * JS only picks a new target a few times a second from an 8 Hz timer that
 * stops when the tab is hidden or the face is not active. No per-frame work,
 * no allocations per frame. prefers-reduced-motion: a still 3/4 head, eyes only.
 *
 * State it reads (never writes): #left-eye mood classes ('thinking',
 * 'listening'), #status-dot class 'speaking', window.ttsAmplitude.
 *
 * Exposes: window.MonitorHeadFace.start(container), .stop(), .setMood(),
 *          .lookAt(yawDeg, pitchDeg, holdMs) (test / demo hook).
 */
window.MonitorHeadFace = (function () {
    'use strict';

    const MODE = 'monitor-head-mode';
    const STAGE = 'monitor-head-stage';
    const TICK_MS = 125;               // 8 Hz decision timer (not a render loop)
    const SCALE = 0.8;                 // head is ~1.15x the face-box; scale it back in
    const LEAN = 1.035;                // listening: lean in

    let _box = null, _stage = null, _shell = null, _styleEl = null;
    let _timer = null, _resizeT = null;
    let _reduced = false, _useRotateProp = true;
    let _leftEye = null, _statusDot = null, _lp = null, _rp = null;
    // pose bookkeeping (numbers only — no objects created per tick)
    let _yaw = 0, _pitch = 0, _roll = 0, _scale = SCALE;
    let _nextAt = 0, _holdUntil = 0, _nodSign = 1;
    let _ptrX = 0, _ptrY = 0, _ptrAt = 0, _ptrDirty = false;

    const clamp = (x, a, b) => (x < a ? a : x > b ? b : x);
    const rnd = (a, b) => a + Math.random() * (b - a);
    const D2R = Math.PI / 180;

    // ── CSS (injected once, only when this face is first started) ────────────
    const CSS = `
.face-container.${STAGE}{perspective:1100px;perspective-origin:50% 45%}
.face-box.${MODE}{transform-style:preserve-3d;border-color:#0b0e14;
  box-shadow:inset 0 0 30px var(--border-subtle);transition-property:rotate,scale,transform;
  transition-timing-function:cubic-bezier(.3,.7,.2,1),ease-out,cubic-bezier(.3,.7,.2,1);will-change:rotate}
.face-box.${MODE} .side-visualizer,.face-box.${MODE} .visualizer-container{display:none!important}
.mh-shell{position:absolute;left:50%;top:50%;width:0;height:0;transform-style:preserve-3d;pointer-events:none}
.mh-shell>div{position:absolute;left:0;top:0;transform-origin:0 0;pointer-events:none}
.mh-bezel{box-sizing:border-box;border-style:solid;border-color:#e2d7bf #cfc3a9 #b8ac92 #cfc3a9;
  background:transparent;box-shadow:inset 0 0 0 2px rgba(0,0,0,.4),inset 0 3px 8px rgba(0,0,0,.5)}
.mh-bezel::before{content:'';position:absolute;inset:0;border-radius:var(--mh-ri);pointer-events:none;
  background:linear-gradient(158deg,rgba(255,255,255,.07),rgba(255,255,255,0) 36%)}
.mh-led{position:absolute;border-radius:50%;background:#5df07a;box-shadow:0 0 6px #5df07a}
.mh-slot{position:absolute;border-radius:3px;background:#a99f88;box-shadow:inset 0 1px 2px rgba(0,0,0,.45)}
.mh-side{background:linear-gradient(90deg,#c9bda3,#b3a78d)}
.mh-side.mh-vent{background:
  repeating-linear-gradient(180deg,rgba(60,52,40,.55) 0 2px,rgba(0,0,0,0) 2px 5px) 22% 50%/40% 46% no-repeat,
  linear-gradient(90deg,#c4b89e,#a99d83)}
.mh-top{background:linear-gradient(180deg,#e4d9c1,#cdc1a7)}
.mh-bot{background:linear-gradient(180deg,#a59a81,#8f856e)}
.mh-tray{background:#b9ad93;border-radius:4px}
.mh-neck{background:linear-gradient(90deg,#141923,#262d3b 50%,#141923);border-radius:0 0 6px 6px}
`;

    function _injectCss() {
        if (_styleEl && _styleEl.isConnected) return;
        _styleEl = document.createElement('style');
        _styleEl.id = 'monitor-head-css';
        _styleEl.textContent = CSS;
        document.head.appendChild(_styleEl);
    }

    // ── Shell geometry (computed once per start / resize, never per frame) ───
    function _div(cls, parent) {
        const d = document.createElement('div');
        d.className = cls;
        (parent || _shell).appendChild(d);
        return d;
    }

    /** A tapered side plane between a front edge and a back edge (frustum face). */
    function _sidePlane(el, side, f, bk, z0, z1, oy) {
        // f/bk = {w,h} of the front and back rectangles; z0 front, z1 back (z1 < z0)
        const D = z0 - z1;
        if (side === 'l' || side === 'r') {
            const s = (f.w - bk.w) / 2, L = Math.hypot(D, s);
            const sign = side === 'r' ? 1 : -1;
            const th = Math.atan2(D, -s * sign) / D2R;     // rotateY so local +x runs front -> back
            const dh = (f.h - bk.h) / 2;
            el.style.width = L + 'px';
            el.style.height = f.h + 'px';
            el.style.clipPath = `polygon(0 0,100% ${dh}px,100% ${f.h - dh}px,0 100%)`;
            el.style.transform = `translate3d(${sign * f.w / 2}px,${oy - f.h / 2}px,${z0}px) rotateY(${th}deg)`;
        } else {
            const s = (f.h - bk.h) / 2, L = Math.hypot(D, s);
            const sign = side === 'b' ? 1 : -1;
            const ph = Math.atan2(-D, -s * sign) / D2R;    // rotateX so local +y runs front -> back
            const dw = (f.w - bk.w) / 2;
            el.style.width = f.w + 'px';
            el.style.height = L + 'px';
            el.style.clipPath = `polygon(0 0,100% 0,${f.w - dw}px 100%,${dw}px 100%)`;
            el.style.transform = `translate3d(${-f.w / 2}px,${oy + sign * f.h / 2}px,${z0}px) rotateX(${ph}deg)`;
        }
    }

    function _layout() {
        if (!_box || !_shell) return;
        const W = _box.offsetWidth, H = _box.offsetHeight;
        if (!W || !H) return;
        const b = Math.round(W * 0.075), chin = Math.round(W * 0.16);
        const Wo = W + 2 * b, Ho = H + b + chin;
        const oy = (chin - b) / 2;                 // outer centre sits below the screen centre
        // the bezel overlaps the screen edge by `lap` px and its inner corner is at least
        // as round as the face-box (25px), so no gap shows at the screen corners
        const lap = 4, ri = Math.max(24, Math.round(W * 0.075));
        const r = b + lap + ri;
        _box.style.setProperty('--mh-ri', ri + 'px');

        const P = _shell._parts;
        // Front bezel ring, 1px in front of the screen plane
        const bz = P.bezel.style;
        bz.width = Wo + 'px'; bz.height = Ho + 'px';
        bz.borderWidth = `${b + lap}px ${b + lap}px ${chin + lap}px ${b + lap}px`;
        bz.borderRadius = `${r}px`;
        bz.transform = `translate3d(${-Wo / 2}px,${oy - Ho / 2}px,1px)`;
        const led = Math.max(4, Math.round(W * 0.02));
        Object.assign(P.led.style, { width: led + 'px', height: led + 'px',
            right: Math.round(b + W * 0.22) + 'px', bottom: Math.round(-chin / 2 - led / 2) + 'px' });
        Object.assign(P.slot.style, { width: Math.round(W * 0.15) + 'px', height: Math.max(4, Math.round(W * 0.022)) + 'px',
            right: Math.round(b * 0.2) + 'px', bottom: Math.round(-chin / 2 - W * 0.011) + 'px' });

        // Housing: a short straight bezel case, then one CRT taper to a small rear face
        const front = { w: Wo, h: Ho }, d1 = Wo * 0.14;
        const tf = { w: Wo * 0.95, h: Ho * 0.95 }, tb = { w: Wo * 0.56, h: Ho * 0.52 };
        const d2 = Wo * 0.62;
        _sidePlane(P.cl, 'l', front, front, 1, -d1, oy);
        _sidePlane(P.cr, 'r', front, front, 1, -d1, oy);
        _sidePlane(P.ct, 't', front, front, 1, -d1, oy);
        _sidePlane(P.cb, 'b', front, front, 1, -d1, oy);
        _sidePlane(P.tl, 'l', tf, tb, -d1, -d1 - d2, oy);
        _sidePlane(P.tr, 'r', tf, tb, -d1, -d1 - d2, oy);
        _sidePlane(P.tt, 't', tf, tb, -d1, -d1 - d2, oy);
        _sidePlane(P.tb, 'b', tf, tb, -d1, -d1 - d2, oy);

        // Base tray under the case and a short neck stub (head only, no body)
        const trayW = Wo * 0.8, trayL = Wo * 0.5, yT = oy + Ho / 2 + W * 0.012;
        Object.assign(P.tray.style, { width: trayW + 'px', height: trayL + 'px',
            transform: `translate3d(${-trayW / 2}px,${yT}px,${-Wo * 0.08}px) rotateX(-90deg)` });
        const nW = Wo * 0.2, nH = W * 0.13;
        Object.assign(P.neck.style, { width: nW + 'px', height: nH + 'px',
            transform: `translate3d(${-nW / 2}px,${yT}px,${-Wo * 0.33}px)` });
    }

    function _buildShell() {
        _shell = document.createElement('div');
        _shell.className = 'mh-shell';
        _shell.setAttribute('aria-hidden', 'true');
        const P = {};
        // back-to-front DOM order (depth sorting does the rest)
        P.neck = _div('mh-neck'); P.tray = _div('mh-tray');
        P.tt = _div('mh-top'); P.tb = _div('mh-bot');
        P.tl = _div('mh-side mh-vent'); P.tr = _div('mh-side mh-vent');
        P.ct = _div('mh-top'); P.cb = _div('mh-bot');
        P.cl = _div('mh-side'); P.cr = _div('mh-side');
        P.bezel = _div('mh-bezel');
        P.led = _div('mh-led', P.bezel); P.slot = _div('mh-slot', P.bezel);
        _shell._parts = P;
        _box.appendChild(_shell);
    }

    // ── Pose ─────────────────────────────────────────────────────────────────
    /** Apply yaw/pitch/roll (deg) as ONE axis-angle `rotate` (composes with the
     *  existing bass-shake `transform`, which only translates). */
    function _apply(yaw, pitch, roll, scale, ms) {
        if (!_box) return;
        _yaw = yaw; _pitch = pitch; _roll = roll; _scale = scale;
        const st = _box.style;
        st.transitionDuration = `${ms}ms,600ms,${ms}ms`;
        // q = qY(yaw) * qX(pitch) * qZ(roll); CSS rotateY(+) turns the face to the
        // viewer's right, rotateX(+) tips the top away (looks up).
        const hy = yaw * D2R / 2, hx = pitch * D2R / 2, hz = roll * D2R / 2;
        const cy = Math.cos(hy), sy = Math.sin(hy), cx = Math.cos(hx), sx = Math.sin(hx), cz = Math.cos(hz), sz = Math.sin(hz);
        // qY*qX
        const w1 = cy * cx, x1 = cy * sx, y1 = sy * cx, z1 = -sy * sx;
        // (qY*qX)*qZ
        const w = w1 * cz - z1 * sz, x = x1 * cz + y1 * sz, y = y1 * cz - x1 * sz, z = z1 * cz + w1 * sz;
        const ang = 2 * Math.acos(clamp(w, -1, 1)) / D2R;
        const n = Math.hypot(x, y, z) || 1;
        if (_useRotateProp) {
            st.rotate = ang < 0.01 ? '0deg' : `${(x / n).toFixed(4)} ${(y / n).toFixed(4)} ${(z / n).toFixed(4)} ${ang.toFixed(2)}deg`;
            st.scale = String(scale);
        } else {
            st.transform = `rotateY(${yaw}deg) rotateX(${pitch}deg) rotateZ(${roll}deg) scale(${scale})`;
        }
    }

    function _lookPupils(yaw, pitch) {
        // eyes lead the head: same 0.1s pupil transition the eyes face uses
        if (!_lp || !_rp) return;
        const t = `translate(${clamp(yaw / 25, -1, 1) * 12}px,${clamp(-pitch / 12, -1, 1) * 10}px)`;
        _lp.style.transform = t; _rp.style.transform = t;
    }

    function _tick() {
        _timer = null;
        if (!_box) return;
        if (document.hidden) return;                 // visibilitychange restarts it
        _timer = setTimeout(_tick, TICK_MS);
        if (document.body.classList.contains('canvas-active')) return;   // face hidden

        const now = performance.now();
        const thinking = _leftEye && _leftEye.classList.contains('thinking');
        const listening = _leftEye && _leftEye.classList.contains('listening');
        const speaking = _statusDot && _statusDot.classList.contains('speaking');

        // pointer / touch wins for 2.5 s after it moves
        if (_ptrDirty && now < _ptrAt + 2500) {
            _ptrDirty = false;
            const cx = window.innerWidth / 2, cy = window.innerHeight * 0.42;
            const yaw = clamp((_ptrX - cx) / cx * 28, -28, 28);
            const pitch = clamp(-(_ptrY - cy) / cy * 14, -12, 14);
            _apply(yaw, pitch, -yaw * 0.08, SCALE, 380);
            _nextAt = now + 900;
            return;
        }
        if (now < _holdUntil || now < _nextAt) return;

        if (speaking) {
            // small nods while talking, sized by the TTS amplitude when present
            const amp = clamp(+window.ttsAmplitude || 0.5, 0.15, 1);
            _nodSign = -_nodSign;
            const pitch = 1 + _nodSign * (2 + amp * 4);
            _apply(clamp(_yaw * 0.6 + rnd(-4, 4), -14, 14), pitch, rnd(-2, 2), SCALE, 260);
            _nextAt = now + rnd(300, 480);
        } else if (thinking) {
            const yaw = rnd(10, 18), pitch = rnd(8, 12);
            _apply(yaw, pitch, -rnd(3, 6), SCALE, 900);
            _nextAt = now + rnd(1200, 2000);
        } else if (listening) {
            _nodSign = -_nodSign;
            _apply(rnd(-4, 4), rnd(-1, 2), _nodSign * rnd(2, 5), SCALE * LEAN, 700);
            _lookPupils(0, 0);
            _nextAt = now + rnd(1400, 2200);
        } else {
            // idle: glance around, sometimes come back to centre
            let yaw, pitch;
            if (Math.random() < 0.3) { yaw = rnd(-4, 4); pitch = rnd(-2, 3); }
            else { yaw = rnd(-24, 24); pitch = rnd(-6, 9); }
            const ms = 450 + Math.abs(yaw - _yaw) * 14;
            _lookPupils(yaw, pitch);
            _apply(yaw, pitch, rnd(-3, 3), SCALE, ms);
            _nextAt = now + rnd(1600, 4200);
        }
    }

    // ── Listeners (bound once; no closures created per event) ─────────────────
    function _onPointer(e) {
        _ptrX = e.clientX; _ptrY = e.clientY; _ptrAt = performance.now(); _ptrDirty = true;
    }
    function _onVis() {
        if (!document.hidden && _box && !_reduced && !_timer) _timer = setTimeout(_tick, TICK_MS);
    }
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

        // exactly what the 'eyes' face does: make sure the classic eyes are shown
        const eyesEl = container.querySelector('.eyes-container');
        if (eyesEl) eyesEl.style.display = 'flex';
        const oldOrb = container.querySelector('#orb-canvas');
        if (oldOrb) oldOrb.remove();

        _leftEye = document.getElementById('left-eye');
        _statusDot = document.getElementById('status-dot');
        _lp = document.getElementById('left-pupil-container');
        _rp = document.getElementById('right-pupil-container');

        _stage = container.parentElement;
        if (_stage) _stage.classList.add(STAGE);
        container.classList.add(MODE);
        _useRotateProp = !!(window.CSS && CSS.supports && CSS.supports('rotate', '0 1 0 10deg'));
        _buildShell();
        _layout();

        _reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        _nextAt = 0; _holdUntil = 0;
        if (_reduced) {
            _apply(-14, 3, 0, SCALE, 0);             // still 3/4 head; eyes + mouth keep working
        } else {
            _apply(0, 0, 0, SCALE, 0);
            window.addEventListener('pointermove', _onPointer, { passive: true });
            window.addEventListener('pointerdown', _onPointer, { passive: true });
            document.addEventListener('visibilitychange', _onVis);
            _timer = setTimeout(_tick, 600);
        }
        window.addEventListener('resize', _onResize, { passive: true });
    }

    function stop() {
        if (_timer) { clearTimeout(_timer); _timer = null; }
        if (_resizeT) { clearTimeout(_resizeT); _resizeT = null; }
        window.removeEventListener('pointermove', _onPointer);
        window.removeEventListener('pointerdown', _onPointer);
        window.removeEventListener('resize', _onResize);
        document.removeEventListener('visibilitychange', _onVis);
        if (_shell && _shell.parentNode) _shell.parentNode.removeChild(_shell);
        _shell = null;
        if (_box) {
            _box.classList.remove(MODE);
            const st = _box.style;
            st.rotate = ''; st.scale = ''; st.transform = ''; st.transitionDuration = '';
            st.removeProperty('--mh-ri');
        }
        if (_stage) _stage.classList.remove(STAGE);
        if (_lp) _lp.style.transform = '';
        if (_rp) _rp.style.transform = '';
        _box = null; _stage = null; _leftEye = null; _statusDot = null; _lp = null; _rp = null;
    }

    // Mood is carried by the shared eyes (FaceModule classes); the head reads it
    // from the DOM on its next tick, so these are no-ops kept for the contract.
    function setMood(_mood) { _nextAt = 0; }
    function setThinking(_v) { _nextAt = 0; }

    /** Test / demo hook: hold a pose (deg) for holdMs. */
    function lookAt(yaw, pitch, holdMs) {
        if (!_box) return;
        _lookPupils(yaw, pitch || 0);
        _apply(+yaw || 0, +pitch || 0, 0, SCALE, 400);
        _holdUntil = performance.now() + (holdMs || 4000);
    }

    return { start, stop, setMood, setThinking, lookAt };
})();

// Self-register with the FaceRenderer plugin system (same pattern as HaloSmokeFace)
if (window.FaceRenderer?.registerFace) {
    window.FaceRenderer.registerFace('monitor-head', window.MonitorHeadFace, {
        name: 'AI Eyes Monitor',
        description: 'The classic AI Eyes on the JamBot monitor head, looking around in 3D'
    });
}

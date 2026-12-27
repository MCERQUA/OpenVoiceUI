/**
 * MascotFullFace — "JamBot": the full 3D JamBot mascot (body, suit, tie, monitor head), alive (idle
 * variety, glances, fidgets and gestures, reactions to listening / thinking / speaking, a greeting when the face
 * is picked), with the classic eyes on his monitor screen.
 *
 * The face on the screen is the app's own .face-box (the eyes, eyelids, moods, blink and the original thin
 * sound-reactive waveform mouth, driven by FaceModule / WaveformModule in app.js): its live state is read every
 * frame and shown on the curved tube of the monitor (mascot/crt.js).
 *
 * This file is tiny and always loaded; it only registers the face. The 3D part (src/face/mascot/engine.js +
 * three-lite.min.js + jambot-mascot.glb) is fetched with a dynamic import() the first time the face starts, so
 * every other face pays nothing. Until it is ready, and whenever WebGL or the load fails, the plain eyes face
 * shows (never a blank).
 *
 * Exposes: window.MascotFullFace.start(container), .stop(), .setMood(), .setThinking(),
 *          ._state(), .beat(name) and .demo() (test / demo hooks; the movement list page is mascot/moves/).
 */
window.MascotFullFace = (function make(view) {
    'use strict';

    const ENGINE = '/src/face/mascot/engine.js?v=31';
    const GLB = '/src/face/mascot/jambot-mascot.glb?v=6';
    const DANCES = '/src/face/mascot/jambot-dances.glb?v=2';

    let _run = null, _token = 0, _status = 'idle', _error = '';

    /** opts.motion: move even when the system asks for less motion (the movement list page, where playing them is the point) */
    function start(container, opts) {
        stop();
        if (!container) return;
        // exactly what the 'eyes' face does: the classic eyes are shown (also the loading / fallback state)
        const eyesEl = container.querySelector('.eyes-container');
        if (eyesEl) eyesEl.style.display = 'flex';
        const oldOrb = container.querySelector('#orb-canvas');
        if (oldOrb) oldOrb.remove();

        const tok = ++_token;
        const t0 = performance.now();
        const reduced = !(opts && opts.motion) && !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        _status = 'loading'; _error = '';
        import(ENGINE)
            .then((m) => {
                if (tok !== _token) return null;
                return m.mount({ box: container, container: container.parentElement, glbUrl: GLB, dancesUrl: DANCES, reduced, t0, ...view });
            })
            .then((run) => {
                if (!run) return;
                if (tok !== _token) { run.stop(); return; }    // switched away while loading
                _run = run; _status = 'running';
                window.__mascotMouth = true;                    // WaveformModule (app.js): open the mouth as far as he speaks loud
            })
            .catch((e) => {
                if (tok !== _token) return;
                _status = 'fallback'; _error = String((e && e.message) || e);
                console.warn('[MascotFullFace] 3D character unavailable, showing the plain eyes face:', e);
            });
    }

    function stop() {
        _token++;
        window.__mascotMouth = false;
        if (_run) { try { _run.stop(); } catch (e) { /* ignore */ } _run = null; }
        if (_status !== 'fallback') _status = 'idle';
    }

    // Moods live on the shared eyes (FaceModule classes); the character reads them every frame.
    function setMood(_mood) {}
    function setThinking(_v) {}

    function _state() { return _run ? _run.state() : { status: _status, error: _error }; }
    function beat(name) { return _run ? _run.beat(name) : false; }
    function musicState() { return _run && _run.musicState ? _run.musicState() : { active: false }; }
    // [DANCE] / [DANCE_STOP] / [MOVE] (core/characterMoves.js). null = this face is not the one running
    function dance(want) { return _run ? _run.dance(want) : null; }
    function stopDance() { return _run ? _run.stopDance() : null; }
    function move(want) { return _run ? _run.move(want) : null; }
    function probe(names, frames, dt, hook) { return _run && _run.probe ? _run.probe(names, frames, dt, hook) : null; }   // test hook
    function setDanceStyle(style) { return _run && _run.setDanceStyle ? _run.setDanceStyle(style) : false; }

    function setMove(name) { return _run && _run.setMove ? _run.setMove(name) : false; }   // test hook
    function demo(opts) { return _run && _run.demo ? _run.demo(opts) : null; }   // movement list page (mascot/moves/)
    function actingState() { return _run && _run.actingState ? _run.actingState() : null; }

    /** the same character seen another way, as a face of its own (MonitorHeadFace.js: { closeup: true }) */
    const withView = (v) => make(v);

    return { withView, dance, stopDance, move, demo, setMove, actingState, start, stop, setMood, setThinking, _state, beat, musicState, setDanceStyle, probe };
})();

// Self-register with the FaceRenderer plugin system (same pattern as HaloSmokeFace)
if (window.FaceRenderer?.registerFace) {
    window.FaceRenderer.registerFace('mascot-full', window.MascotFullFace, {
        name: 'JamBot',
        description: 'The full 3D JamBot character, alive, with the classic eyes on his monitor screen'
    });
}

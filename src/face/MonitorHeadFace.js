/**
 * MonitorHeadFace — "AI Eyes Monitor": the JamBot character up close. The very same 3D character as "AI Eyes Character"
 * (MascotFullFace.js: model, eyes, waveform mouth, gestures, dances), seen from the upper chest up: his monitor head, his
 * shoulders, a bit of the suit and the tie. The camera for it is `closeup` in mascot/engine.js.
 *
 * Load it after MascotFullFace.js. The 3D files are fetched the first time the face starts; without WebGL the plain eyes show.
 *
 * Exposes: window.MonitorHeadFace, with everything window.MascotFullFace has.
 */
window.MonitorHeadFace = window.MascotFullFace.withView({ closeup: true });

// Self-register with the FaceRenderer plugin system (same pattern as HaloSmokeFace)
if (window.FaceRenderer?.registerFace) {
    window.FaceRenderer.registerFace('monitor-head', window.MonitorHeadFace, {
        name: 'AI Eyes Monitor',
        description: 'The 3D JamBot character up close: his monitor head with the classic AI Eyes, his shoulders, suit and tie'
    });
}

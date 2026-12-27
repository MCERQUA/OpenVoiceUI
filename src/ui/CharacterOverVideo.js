/**
 * CharacterOverVideo — the 3D character stands in front of a playing video.
 *
 * A canvas page covers the whole app (AppShell #canvas-container), and the face is hidden under it. When that page is a
 * video and the chosen face is the 3D character, this sets the body class `character-over`: the rules below park the
 * character's own see-through canvas at the lower right, in front of the video, and the engine goes on drawing
 * (mascot/engine.js). Clicks go through the character to the video. One small button hides the character and brings it back.
 *
 * Nothing changes on the main screen, on any other page, or with any other face. The choice holds while the app is open.
 *
 * Exposes: window.CharacterOverVideo.set(true | false), .state().
 */
(function () {
    'use strict';

    const EMBED = /^https:\/\/(www\.)?youtube(-nocookie)?\.com\/embed\/./;
    const OWN_PLAYER = /^\/pages\/yt-[^/]+\.html$/i;          // our own page around one YouTube video

    const CSS = `
body.canvas-active.character-over .face-container{position:fixed;left:auto;top:auto;right:72px;bottom:56px;width:min(32vw,460px);height:min(72vh,700px);padding:0;z-index:160;pointer-events:none}
body.canvas-active.character-over .face-container>canvas.mf-stage{visibility:visible}
body.canvas-active.character-over .face-container>canvas.mf-stage:not(.mf-close){-webkit-mask-image:linear-gradient(90deg,transparent,#000 22%,#000 78%,transparent);mask-image:linear-gradient(90deg,transparent,#000 22%,#000 78%,transparent)}
body.canvas-active.character-over .face-container:has(>canvas.mf-close){width:min(42vw,600px)}
#character-over-button{position:fixed;right:12px;bottom:60px;z-index:161;min-width:52px;min-height:44px;padding:0 8px;border:1px solid rgba(255,255,255,.35);border-radius:10px;background:rgba(10,14,24,.72);color:#fff;font:600 13px/1 system-ui,sans-serif;cursor:pointer;touch-action:manipulation}
#character-over-button[hidden]{display:none}
#character-over-button:hover,#character-over-button:focus-visible{background:#3b82f6;border-color:#3b82f6;outline:none}
@media (max-width:600px){body.canvas-active.character-over .face-container{right:64px;bottom:64px;width:46vw;height:40vh}body.canvas-active.character-over .face-container:has(>canvas.mf-close){width:72vw;height:34vh}}
`;

    let wanted = true, button = null, frame = null, face = null;

    /** Is the page on the canvas a video? */
    function isVideo(src) {
        if (!src) return false;
        let u;
        try { u = new URL(src, window.location.href); } catch (e) { return false; }
        return EMBED.test(u.href) || (u.origin === window.location.origin && OWN_PLAYER.test(u.pathname));
    }

    function update() {
        const body = document.body;
        const possible = body.classList.contains('canvas-active') && isVideo(frame.getAttribute('src')) && !!face.querySelector('canvas.mf-stage');
        const on = possible && wanted;
        if (body.classList.contains('character-over') !== on) body.classList.toggle('character-over', on);   // our own change wakes the observer once more: no change, no loop
        button.hidden = !possible;
        button.textContent = wanted ? 'Hide' : 'Show';
        button.setAttribute('aria-label', wanted ? 'Hide the character' : 'Show the character in front of the video');
        button.title = button.getAttribute('aria-label');
    }

    function set(on) { wanted = !!on; if (button) update(); }

    function start() {
        frame = document.getElementById('canvas-iframe');
        face = document.querySelector('.face-container');
        if (!frame || !face) { setTimeout(start, 300); return; }    // the app shell is not there yet
        const style = document.createElement('style');
        style.id = 'character-over-css'; style.textContent = CSS;
        document.head.appendChild(style);
        button = document.createElement('button');
        button.type = 'button'; button.id = 'character-over-button'; button.hidden = true;
        button.addEventListener('click', () => set(!wanted));
        document.body.appendChild(button);
        const watch = new MutationObserver(update);
        watch.observe(document.body, { attributes: true, attributeFilter: ['class'] });
        watch.observe(frame, { attributes: true, attributeFilter: ['src'] });
        watch.observe(face, { childList: true });                    // the character comes and goes with the chosen face
        update();
    }

    window.CharacterOverVideo = {
        set,
        state: () => ({ ready: !!button, wanted, shown: document.body.classList.contains('character-over'), possible: !!button && !button.hidden }),
        _isVideo: isVideo,
    };
    start();
})();

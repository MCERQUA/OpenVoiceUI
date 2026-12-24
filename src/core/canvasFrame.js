/**
 * canvasFrame.js — what may pass between the app and the page in the canvas frame.
 *
 * The canvas frame shows our own pages, but outside websites too: the agent opens one with
 * [CANVAS_URL:https://...], and a link inside one of our pages can lead to one. Our own pages may
 * act for the owner (talk to the agent, open pages) and get the sign-in pass for their own
 * requests. An outside page may do neither.
 *
 * "Our own" is the address the app itself was opened under, whichever that is: pages are loaded
 * from that same address.
 */

/** The document in a frame. The browser shows it only for a page of our own address, else null. */
function pageIn(frame) {
    try { return frame.contentDocument; } catch (e) { return null; }
}

/**
 * Send a message to the page in the canvas frame, if it is one of ours.
 *
 * What protects is the target address: the browser compares it with the page that is in the frame
 * when the message arrives, and drops the message when they differ. The frame's `src` cannot tell,
 * it still names our page after a link in that page has led away.
 *
 * @returns {boolean} false when the frame shows an outside page (or there is no frame): nothing was sent
 */
export function postToCanvasPage(message) {
    const frame = document.getElementById('canvas-iframe');
    // Only a first look, so the browser does not log an error at every renewal of the pass.
    if (!frame || !frame.contentWindow || !pageIn(frame)) return false;
    frame.contentWindow.postMessage(message, window.location.origin);
    return true;
}

/**
 * True for a message sent by one of our own pages in a frame of this window (the canvas, a custom
 * face, or a page that one of them shows inside itself). False for an outside page, a sandboxed
 * page without an address ("null"), another tab and a pop-up.
 */
export function isFromOwnPage(event) {
    const sender = event.source;
    return event.origin === window.location.origin
        && !!sender && sender !== window && sender.top === window.top;
}

/**
 * Count the outside pages a frame shows: calls note(domain) when the app opened one, or a link in
 * one of our pages led to one. Never more of its address than the domain. After a link the browser
 * hides even that, so it is 'unknown' unless the page sends a message while it loads.
 */
export function watchOutsidePages(frame, note) {
    const outsideDomain = (address) => {        // '' for our own address and for no address at all
        try { const url = new URL(address); return url.origin === window.location.origin ? '' : url.hostname; }
        catch (e) { return ''; }
    };
    let next = '';      // what to note if the page that loads next cannot be read ('' = nothing)
    // The app opens a page. One of ours that then cannot be read did not load: nothing to note.
    new MutationObserver(() => { next = outsideDomain(frame.src); })
        .observe(frame, { attributes: true, attributeFilter: ['src'] });
    window.addEventListener('message', (event) => {
        if (next === 'unknown' && event.source === frame.contentWindow) next = outsideDomain(event.origin) || next;
    });
    frame.addEventListener('load', () => {
        if (pageIn(frame)) { next = 'unknown'; return; }    // one of ours: from here only a link leads outside
        if (next) note(next);
        next = '';      // an outside page that leads on or reloads itself is not counted again
    });
}

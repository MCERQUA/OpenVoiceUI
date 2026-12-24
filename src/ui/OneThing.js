/**
 * OneThing.js: one thing at a time on a phone, and Back closes it.
 *
 * A page, the settings, Listen, the console and the menus used to open on a phone behind the transcript and between
 * the side buttons, and the phone's Back left the app. This file only watches: every panel opens and closes with its
 * own code. Here is the list of what is open, in the order it was opened. From it follows
 *   - what steps back: the transcript, the side buttons and whatever was open before (base.css, "One thing at a
 *     time"). It is only out of sight, so it is there again, as it was, when the thing over it is closed
 *   - the bar with Close at the bottom of the screen
 *   - what Back closes, one step per press. With nothing open Back does what it always did
 *
 * A desktop has room for all of it at once. There only Back and a Close for the page are new.
 * Nothing is kept in the browser: after a reload nothing is open.
 */

const find = (sel) => document.querySelector(sel);
const opened = (sel) => (find(sel)?.classList.contains('open') ? 1 : 0);
const shown = (sel) => (['', 'none'].includes(find(sel)?.style.display ?? '') ? 0 : 1);
// The same words stand in base.css. The second half is a phone on its side, not a tablet with its keyboard open.
const narrow = () => window.matchMedia('(max-width: 768px), (max-width: 950px) and (max-height: 500px)').matches;

let order = [];         // the names of what is open, in the order it was opened
let front = '';         // the thing that has the screen
let chatUp = false;     // the transcript was brought over it ...
let chatOnly = false;   // ... and was closed before
let news = false;       // something new stands in the transcript while it is out of sight
let bar = null;
let watcher = null;
let at = null;          // where we are in the browser's history (see onBack)
let inBack = false;     // Back is being answered: no new steps meanwhile

// steps()  0 = closed, else how many presses of Back it takes until it is gone. close() takes one of them.
// alone    it gets the screen, the rest steps back
// over     a window that lies over everything, the transcript too: Back closes it first, the highest one first
const THINGS = [
    // Only out of sight, wherever it was opened from: what he typed stays, an upload goes on. Another page in the
    // frame, the list too, would end both.
    { name: 'page', sel: '#canvas-container', alone: true,
        steps: () => (window.CanvasControl?.isVisible ? 1 : 0), close: () => window.CanvasControl.hide() },
    { name: 'quick', sel: '#settings-drawer', alone: true,
        steps: () => opened('#settings-drawer'), close: () => find('#settings-drawer').classList.remove('open') },
    { name: 'settings', sel: '#settings-panel-container', alone: true,
        steps: () => opened('#settings-panel-container'), close: () => window.SettingsPanel.close() },
    { name: 'menu', sel: '#user-button', alone: true, deep: true,       // drawn anew inside this one
        steps: () => opened('#user-dropdown'), close: () => window.AuthModule.closeDropdown() },
    { name: 'modes', sel: '#mode-picker', alone: true,
        steps: () => opened('#mode-picker'), close: () => window.ModeSelector.close() },
    { name: 'listen', sel: '#listen-panel', alone: true,
        steps: () => opened('#listen-panel'), close: () => window.ModeSelector.select('normal') },
    { name: 'agents', sel: '#a2a-panel', alone: true,
        steps: () => opened('#a2a-panel'), close: () => window.AgentToAgentPanel.hide() },
    { name: 'faces', sel: '#face-panel', alone: true,
        steps: () => opened('#face-panel'), close: () => window.FacePanel.hide() },
    { name: 'console', sel: '#action-console', alone: true,
        steps: () => shown('#action-console'), close: () => window.ActionConsole.hide() },
    { name: 'report', sel: '#issue-report-modal', alone: true,
        steps: () => shown('#issue-report-modal'), close: () => window.IssueReporter.close() },
    // The small player stays, and the music goes on.
    { name: 'player', sel: '#music-panel',
        steps: () => (window.musicPlayer?.panelState === 'full' ? 1 : 0), close: () => window.musicPlayer.collapsePanel() },
    { name: 'plus', sel: '#cm-popover', over: 1,
        steps: () => (window.ConnectorsMenu?.menuOpen ? 1 : 0), close: () => window.ConnectorsMenu.closeMenu() },
    { name: 'connectors', sel: '#cm-explorer-modal', over: 2,
        steps: () => (window.ConnectorsMenu?.modalOpen ? (window.ConnectorsMenu.drawerKey ? 2 : 1) : 0),
        close: () => {
            const c = window.ConnectorsMenu;
            if (!c.drawerKey) { c.closeExplorer(); return; }
            c.drawerKey = null;
            c.renderModal();
        } },
    { name: 'apps', sel: '#cm-finder', over: 3, deep: true,
        steps: () => (window.ConnectorsMenu?.finderOpen ? (window.ConnectorsMenu._cf?.app ? 2 : 1) : 0),
        close: () => window.ConnectorsMenu.finderEscape() },
    { name: 'card', sel: '#owner-card', over: 4,
        steps: () => (find('#owner-card') ? 1 : 0), close: () => window.OwnerNotice.hideMicCard() },
    { name: 'picture', sel: '#tp-viewer', over: 5,
        steps: () => (find('#tp-viewer') ? 1 : 0), close: () => window.richText.closePicture() },
    // Its own Escape: an open menu first, then the window.
    { name: 'songs', sel: '.sm-overlay', over: 6,
        steps: () => (find('.sm-overlay') ? (find('.sm-overlay .sm-layer') ? 2 : 1) : 0),
        close: () => find('.sm-overlay').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })) },
];
const named = (name) => THINGS.find((t) => t.name === name);

const steps = () => THINGS.reduce((n, t) => n + t.steps(), chatUp ? 1 : 0);

function top() {
    const open = order.map(named).filter((t) => t.steps());
    return open.filter((t) => t.over).sort((a, b) => b.over - a.over)[0]
        || (chatUp ? { close: () => window.TranscriptPanel.hide() } : open.pop());
}

/** Close what he sees in front, one step. */
export function close() {
    changed();
    top()?.close();
    changed();
}

// ── The transcript over a page ─────────────────────────────────────────────────────────────────────────────

/** Something half written in the message box, and he is at it. */
function typing() {
    const box = find('#tp-text-input');
    return narrow() && !!box && document.activeElement === box && box.value.trim() !== '';
}

/**
 * TranscriptPanel asks here when it is shown or closed. true = done: something else has the screen, and the
 * transcript only comes in front of it or steps back again.
 */
export function chat(on, wasClosed = false) {
    if (!bar) return false;
    changed();                          // what it has to come over may have been opened this moment
    if (!on && !chatUp) return false;
    if (on && (!front || !narrow())) return false;
    const reallyClose = !on && chatOnly;
    chatOnly = on && (chatUp ? chatOnly : wasClosed);
    chatUp = on;
    if (on) news = false;
    else if (document.activeElement?.closest?.('#transcript-panel')) document.activeElement.blur();   // the keyboard goes too
    draw();
    keepBack();
    return !reallyClose;
}

// ── What is open ───────────────────────────────────────────────────────────────────────────────────────────

function changed() {
    if (!bar) return;
    for (const t of THINGS) {
        const el = find(t.sel);
        if (el) watcher.observe(el, { attributes: true, attributeFilter: ['class', 'style'], childList: true, subtree: !!t.deep });
    }
    const open = THINGS.filter((t) => t.steps()).map((t) => t.name);
    const before = order;
    order = before.filter((n) => open.includes(n)).concat(open.filter((n) => !before.includes(n)));
    const now = order.filter((n) => named(n).alone).pop() || '';
    if (now !== front) {
        front = now;
        if (!front || !narrow()) chatUp = chatOnly = false;             // the transcript is back in its own place
        else if (chatUp) window.TranscriptPanel.hide();
        else if (front === 'page' && !before.includes('page') && typing()) chatUp = true;   // let him finish his sentence
    } else if (chatUp && !narrow()) {
        chatUp = chatOnly = false;
    }
    if (!front || chatUp) news = false;
    draw();
    keepBack();
}

function draw() {
    const body = document.body;
    if (front) body.setAttribute('data-front', front); else body.removeAttribute('data-front');
    body.classList.toggle('ot-page', order.includes('page'));
    body.classList.toggle('ot-chat', chatUp);
    body.classList.toggle('ot-player', !!opened('#music-panel'));
    for (const t of THINGS) if (t.alone) find(t.sel)?.classList.toggle('ot-behind', t.name !== front && order.includes(t.name));

    const call = /\b(active|connecting)\b/.test(find('#call-button')?.className || '');
    const button = bar._buttons;
    button.close.textContent = narrow() ? 'Close' : 'Close page';        // on a desktop it stands for the page only
    button.pages.hidden = front !== 'page' || pageOf(find('#canvas-iframe')?.src) === pageOf(LIST);
    button.chat.hidden = front !== 'page';
    button.chat.setAttribute('aria-pressed', String(chatUp));
    button.chat.classList.toggle('news', news);
    // Listen mode writes on under whatever is in front: he sees that, and gets to it and back with one tap.
    const listens = order.includes('listen') && order.filter((n) => named(n).alone).length > 1;
    button.listens.hidden = !listens;
    button.listens.setAttribute('aria-pressed', String(front === 'listen'));
    bar.classList.toggle('full', listens);
    button.talk.hidden = front !== 'page' && !call;       // a call that runs can be ended from everywhere
    if (button.talk.textContent !== (call ? 'End' : 'Talk')) button.talk.textContent = call ? 'End' : 'Talk';
    button.talk.classList.toggle('ends', call);
}

function build() {
    bar = document.createElement('div');
    bar.id = bar.className = 'ot-bar';
    bar._buttons = {};
    const add = (name, label, run) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = `owner-btn ot-${name}`;
        b.textContent = label;
        b.addEventListener('click', run);
        bar.appendChild(b);
        bar._buttons[name] = b;
    };
    add('close', 'Close', () => (narrow() ? close() : named('page').close()));
    add('pages', 'Pages', () => window.CanvasControl.showMenu());
    add('chat', 'Chat', () => (chatUp ? window.TranscriptPanel.hide() : window.TranscriptPanel.show()));
    add('listens', 'Listening', () => {
        const rest = order.filter((n) => n !== 'listen');
        order = front === 'listen' ? ['listen', ...rest] : [...rest, 'listen'];
        changed();
    });
    add('talk', 'Talk', () => find('#call-button').click());                     // the button's own way in (camera check)
    document.body.appendChild(bar);
}

// ── Back ───────────────────────────────────────────────────────────────────────────────────────────────────
//
// Each open thing needs one step in the browser's history that Back can take. They are numbered: { ovui: 1 }, ...
// Closing with a button leaves its step where it is (going back by code can stop a page change that has just
// begun, "Sign out" for one). The next thing uses it again, and when Back lands on a left-over step with nothing
// open, it goes on by itself.

function keepBack() {
    const need = steps();
    if (!need || inBack) return;
    try {
        const have = history.state?.ovui;
        if (!Number.isInteger(have)) history.replaceState({ ...history.state, ovui: 0 }, '');
        at = have || 0;
        while (at < need) history.pushState({ ovui: ++at }, '');
    } catch (e) { /* the browser allows only so many in a short time: this one Back is as it was */ }
}

function onBack(event) {
    const was = at, now = event.state?.ovui;
    at = Number.isInteger(now) ? now : null;
    if (at === null || was === null || at >= was) return;       // not one of ours, or Forward
    let left = steps();
    if (!left) { history.go(at ? -at : -1); return; }           // nothing to close: he wants out
    inBack = true;
    for (;;) {
        close();
        const still = steps();
        if (still <= at || still >= left) break;                // more only when Back went several steps at once
        left = still;
    }
    inBack = false;
    keepBack();                                                 // it did not close (he wants to save first)
}

// ── The page frame ─────────────────────────────────────────────────────────────────────────────────────────

const LIST = '/pages/desktop.html';

/** Which page an address stands for: without the part after # and without ?t=, which only says "load it anew". */
function pageOf(url) {
    try {
        const u = new URL(url, location.href);
        u.searchParams.delete('t');
        u.hash = '';
        return u.href;
    } catch (e) { return ''; }
}

/** A page may save something when it is left, or ask first. Its frame is taken out here, and then no browser tells it. */
function mayLeave(frame) {
    let ask, touched;
    try {
        ask = frame.contentDocument.createEvent('BeforeUnloadEvent');
        ask.initEvent('beforeunload', false, true);
        frame.contentWindow.dispatchEvent(ask);
        touched = frame.contentWindow.navigator.userActivation?.hasBeenActive !== false;    // else a browser does not ask either
    } catch (e) { return true; }                                // an outside page, or none yet
    const asks = touched && (ask.defaultPrevented || !!ask.returnValue);
    return !asks || window.confirm('Something on this page is not saved yet. Leave it anyway?');
}

// The page in the frame has this moment sent the app something. A window goes through its listeners in the order they
// were added, so this one is added here, before the app's own (they answer by opening another page).
let asking = false;
window.addEventListener('message', (e) => {
    if (e.source !== find('#canvas-iframe')?.contentWindow) return;
    asking = true;
    setTimeout(() => { asking = false; });
});

/**
 * Every new address in a frame is one more step in the browser's history. Back then went through all pages seen so
 * far while the app thought nothing had changed, and it threw the page in the frame away, a running upload with it.
 * A frame that is taken out and put back with the new address leaves no step. All the app's code only sets `src`.
 */
function withoutHistory(frame) {
    const own = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, 'src');
    let coming = '';                                            // the next address, while the old page still waits
    const swap = () => {
        if (!coming) return;
        const place = frame.parentNode, next = frame.nextSibling, url = coming;
        coming = '';
        frame.remove();
        own.set.call(frame, url);
        place.insertBefore(frame, next);
    };
    Object.defineProperty(frame, 'src', {
        configurable: true,
        get() { return coming || own.get.call(this); },
        set(url) {
            if (pageOf(this.src) === pageOf(url) && !coming) {  // the same page, only newer: without a flash
                this.contentWindow.location.replace(url);
                return;
            }
            if (!coming && !mayLeave(this)) return;
            coming = String(url);
            // A page is only believed while its frame is there. One that asks for another page may have said something
            // more right behind it ("open the list", "tell the assistant it is approved"): that is heard first.
            if (asking) setTimeout(swap, 50); else swap();
            if (url === 'about:blank') return;                  // emptied, because a video was closed: nothing comes to the front
            order = order.filter((n) => n !== 'page');          // a page that is opened comes to the front
            if (chatUp && !typing()) window.TranscriptPanel.hide();
            changed();
        },
    });
}

// ───────────────────────────────────────────────────────────────────────────────────────────────────────────

export function init() {
    if (bar) return;
    build();
    watcher = new MutationObserver(changed);
    watcher.observe(document.body, { childList: true });        // windows that are made when they are opened
    watcher.observe(find('#call-button'), { attributes: true, attributeFilter: ['class'] });
    new MutationObserver((list) => {
        const isNew = (n) => /\b(tp-note|assistant)\b/.test(n.className || '') && !/tp-thinking/.test(n.className);
        if (!front || chatUp || !list.some((m) => Array.from(m.addedNodes).some(isNew))) return;
        news = true;
        draw();
    }).observe(find('#transcript-messages'), { childList: true });
    withoutHistory(find('#canvas-iframe'));
    at = Number.isInteger(history.state?.ovui) ? history.state.ovui : null;
    window.addEventListener('popstate', onBack);
    window.addEventListener('resize', changed);                 // turned, or a window made smaller
    changed();
}

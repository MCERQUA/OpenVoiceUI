// owner-one-thing.test.js: on a phone what is opened has the screen, the rest steps back and is there again afterwards, and
// Back closes it, one step per press. src/ui/OneThing.js over the app's real page control, transcript, console, faces,
// mode selector and agent panel; the browser's history and its watching for changes are made up here.
//   node tests/js/owner-one-thing.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/owner-one-thing.test.js   (an older app: it must fail)
'use strict';
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');
const { ROOT, makeApp, moduleCode, check, finish, cut } = require('./app-harness.js');

const read = (rel) => fs.readFileSync(path.join(ROOT, rel), 'utf8');
const HTML = `<button id="canvas-menu-button"></button><button id="canvas-button"></button>
<div id="canvas-container"><span id="before"></span><iframe id="canvas-iframe" src="about:blank"></iframe><span id="after"></span></div>
<button id="console-button"><span id="console-unread"></span></button><div id="action-console"><div id="action-entries"></div></div>
<div id="settings-panel-container"></div><div id="user-button"><div id="user-dropdown" class="user-dropdown"></div></div>
<button id="face-button"></button><div id="face-panel"></div><ul id="fp-face-list"></ul>
<div id="listen-panel"></div><div id="a2a-panel"></div><div id="issue-report-modal"></div><div id="music-panel"></div>
<div id="cm-popover"></div><div id="cm-explorer-modal"></div>`;

// phone: narrow screen. state: what the browser's history says at the start (a reload keeps it). pages: the app's real menu
// with these pages in it.
function open({ phone = true, state = null, pages = null } = {}) {
    const b = { phone, on: {}, left: false, went: [], entries: ['the page before the app', state], at: 1, watchers: [], todo: [], again: [] };
    const copy = (s) => JSON.parse(JSON.stringify(s));
    const travel = (n) => {
        const to = b.at + n;
        if (to < 0 || to >= b.entries.length || b.left) return;
        b.at = to;
        if (to === 0) { b.left = true; return; }
        (b.on.popstate || []).forEach((f) => f({ type: 'popstate', state: copy(b.entries[to]) }));
    };
    const history = {
        get state() { return b.entries[b.at]; }, get length() { return b.entries.length; },
        pushState(s) { b.entries = b.entries.slice(0, b.at + 1).concat([copy(s)]); b.at++; },
        replaceState(s) { b.entries[b.at] = copy(s); },
        go(n) { b.went.push(n); b.todo.push(() => travel(n)); },                 // a browser does it later, not at once
    };
    // Tells of changes like a browser: later, all at once, and only when something is different.
    const look = (el, deep) => JSON.stringify([el.className, el.style.display, el.getAttribute('src'), deep ? el.innerHTML : 0]);
    class MutationObserver {
        constructor(tell) { this.tell = tell; this.seen = new Map(); b.watchers.push(this); }
        observe(el, opt) { if (!this.seen.has(el)) this.seen.set(el, { deep: !!opt.subtree, attr: !!opt.attributes, was: look(el, opt.subtree), kids: el.children }); }
        flush() {
            const list = [];
            for (const [el, s] of this.seen) {
                const now = look(el, s.deep), kids = el.children, addedNodes = kids.filter((k) => !s.kids.includes(k));
                if ((s.attr && now !== s.was) || addedNodes.length || kids.length !== s.kids.length) list.push({ target: el, addedNodes });
                s.was = now; s.kids = kids;
            }
            if (list.length) this.tell(list);
            return list.length > 0;
        }
    }
    const app = makeApp({
        html: HTML,
        browser: {
            history, MutationObserver, HTMLIFrameElement: { prototype: null }, KeyboardEvent: class { constructor(type, o) { Object.assign(this, { type }, o); } },
            matchMedia: () => ({ matches: b.phone }), addEventListener: (t, f) => { (b.on[t] = b.on[t] || []).push(f); },
            location: { origin: 'https://app.test', href: 'https://app.test/', search: '' },
            resolveCanvasUrl: (u) => u, FaceID: { loadKnownFaces() {} }, CanvasMenu: { manifest: { pages: {} } }, CanvasControl: undefined, ActionConsole: undefined,
        },
        pieces(run) {
            run('HTMLIFrameElement.prototype = Object.getPrototypeOf(document.body); var inside = () => window;', 'x');
            run(moduleCode('src/core/canvasFrame.js', '_frame') + '\nvar { postToCanvasPage, isFromOwnPage, watchOutsidePages } = _frame;', 'canvasFrame');
            run(cut('        window.CanvasControl = {', '        // ===== CANVAS MENU SYSTEM ====='), 'pages');
            if (pages) run(cut('        window.CanvasMenu = {', '        // ===== TRANSCRIPT PANEL =====') + `\nCanvasMenu.manifest = { pages: ${JSON.stringify(pages)} };`, 'menu');
            run(cut('        window.ActionConsole = {', '        // ===== FACE RECOGNITION MODULE ====='), 'console');
            run(cut('        // ===== FACE PANEL (Edge Tab) =====', '        // ===== MODE SELECTOR (mode-button) ====='), 'faces');
            run(cut('        // ===== AGENT-TO-AGENT PANEL =====', '        // ===== LISTEN MODE PANEL ====='), 'agents');
            run(cut('        window.ListenPanel = {', '        // ===== PUSH-TO-TALK BUTTON ====='), 'listen');
        },
    });
    const { w, doc } = app, $ = (id) => doc.getElementById(id);
    ['canvas-container', 'action-console', 'issue-report-modal'].forEach((id) => { $(id).style.display = 'none'; });
    const flags = (id, cls) => ({ open() { $(id).classList.add(cls); }, close() { $(id).classList.remove(cls); } });
    w.SettingsPanel = flags('settings-panel-container', 'open');
    Object.assign(w.AuthModule, { closeDropdown() { $('user-dropdown').classList.remove('open'); } });
    w.IssueReporter = { open() { $('issue-report-modal').style.display = 'flex'; }, close() { $('issue-report-modal').style.display = 'none'; } };
    w.musicPlayer = { panelState: 'closed', openPanel() { this.panelState = 'full'; $('music-panel').classList.add('open'); }, collapsePanel() { this.panelState = 'mini'; $('music-panel').classList.add('state-mini'); } };
    w.ConnectorsMenu = {
        menuOpen: false, modalOpen: false, drawerKey: null, finderOpen: false, _cf: null,
        openMenu() { this.menuOpen = true; $('cm-popover').classList.add('open'); }, closeMenu() { this.menuOpen = false; $('cm-popover').classList.remove('open'); },
        openExplorer(_, key) { this.modalOpen = true; this.drawerKey = key || null; this.renderModal(); }, closeExplorer() { this.modalOpen = false; this.renderModal(); },
        renderModal() { $('cm-explorer-modal').className = this.modalOpen ? 'open' : ''; $('cm-explorer-modal').innerHTML = this.drawerKey ? '<aside></aside>' : ''; },
    };
    const quiet = app.settle;
    const settle = async () => {
        for (let i = 0; i < 40; i++) {
            await quiet();
            const more = b.watchers.map((o) => o.flush()).some(Boolean) || b.todo.length;
            b.todo.splice(0).forEach((f) => f());
            if (!more) return;
        }
        throw new Error('it never comes to rest');
    };
    $('canvas-iframe').contentWindow = { location: { replace(u) { b.again.push(u); } } };
    w.CanvasControl.init();
    w.ActionConsole.init();
    w.OneThing?.init();
    const body = doc.body, buttons = () => ($('ot-bar')?.children || []).filter((x) => !x.hidden);
    return Object.assign(app, {
        b, $, settle,
        step: async (f) => { const r = f(w); await settle(); return r; },
        back: async () => { b.todo.push(() => travel(-1)); await settle(); },                       // he presses Back
        front: () => body.getAttribute('data-front'),
        away: () => !!body.getAttribute('data-front') && !body.classList.contains('ot-chat'),        // the transcript is out of sight (base.css)
        bar: () => buttons().map((x) => x.textContent),
        press: async (label) => { const x = buttons().find((y) => y.textContent === label); assert.ok(x, `no "${label}" in the bar`); x.click(); await settle(); },
        page: () => (w.CanvasControl.isVisible ? w.CanvasControl.iframe.src.replace(/\?.*/, '') : 'none'),
    });
}

// everything that takes the screen: how it opens, how to see that it is open
const PANELS = {
    page: [(w) => w.CanvasControl.openPage('offer.html'), (w) => w.CanvasControl.isVisible],
    quick: [(w) => w.document.getElementById('settings-drawer').classList.add('open'), (w) => w.document.getElementById('settings-drawer').classList.contains('open')],
    settings: [(w) => w.SettingsPanel.open(), (w) => w.document.getElementById('settings-panel-container').classList.contains('open')],
    menu: [(w) => w.document.getElementById('user-dropdown').classList.add('open'), (w) => w.document.getElementById('user-dropdown').classList.contains('open')],
    modes: [(w) => w.ModeSelector.open(), (w) => w.ModeSelector.isOpen],
    listen: [(w) => w.ModeSelector.select('listen'), (w) => w.ModeSelector.currentMode === 'listen'],
    agents: [(w) => w.AgentToAgentPanel.show(), (w) => w.AgentToAgentPanel.isOpen],
    faces: [(w) => w.FacePanel.show(), (w) => w.FacePanel.isOpen],
    console: [(w) => w.ActionConsole.show(), (w) => w.ActionConsole.isVisible],
    report: [(w) => w.IssueReporter.open(), (w) => w.document.getElementById('issue-report-modal').style.display !== 'none'],
};

for (const [name, [show, isOpen]] of Object.entries(PANELS)) {
    check(`${name}: it gets the screen, Close is there, and Back closes it and only it`, async () => {
        const a = open();
        a.$('tp-text-input').value = 'half a sentence';
        await a.step(show);
        assert.equal(a.front(), name);
        assert.ok(a.away(), 'the transcript is still in front of it');
        assert.equal(a.w.TranscriptPanel.isVisible, true, 'the transcript was closed for it');
        assert.equal(a.bar()[0], 'Close');
        await a.back();
        assert.ok(!isOpen(a.w), 'Back did not close it');
        assert.equal(a.b.left, false, 'Back left the app');
        assert.equal(a.front(), null);
        assert.equal(a.$('transcript-panel').style.display, 'flex');
        assert.equal(a.$('tp-text-input').value, 'half a sentence');
        await a.step(show);
        await a.press('Close');
        assert.ok(!isOpen(a.w), 'Close did not close it');
        await a.back();
        assert.equal(a.b.left, true, 'with nothing open one press of Back leaves the app');
    });
}

check('Back leaves the app as before when nothing was ever opened', async () => {
    const a = open();
    await a.step(() => {});
    assert.equal(a.b.entries.length, 2);
    await a.back();
    assert.equal(a.b.left, true);
    const c = open();                                       // the same press with a page open must not
    await c.step(PANELS.page[0]);
    await c.back();
    assert.equal(c.b.left, false);
});

check('two things: the later one has the screen, the first is behind it and comes back', async () => {
    const a = open();
    await a.step(PANELS.listen[0]);
    await a.step(PANELS.page[0]);
    assert.equal(a.front(), 'page');
    assert.ok(a.$('listen-panel').classList.contains('ot-behind'));
    assert.ok(a.$('listen-panel').classList.contains('open'), 'it was closed for the page');
    await a.back();
    assert.equal(a.w.CanvasControl.isVisible, false);
    assert.equal(a.front(), 'listen');
    assert.ok(!a.$('listen-panel').classList.contains('ot-behind'));
    await a.back();
    assert.equal(a.w.ModeSelector.currentMode, 'normal');
    assert.equal(a.b.left, false);
});

check('five things open: five presses of Back, one each, and only the sixth leaves', async () => {
    const a = open(), names = ['console', 'faces', 'settings', 'report', 'page'];
    for (const n of names) await a.step(PANELS[n][0]);
    for (let left = 4; left >= 0; left--) {
        await a.back();
        assert.equal(names.filter((n) => PANELS[n][1](a.w)).length, left);
        assert.equal(a.b.left, false);
    }
    await a.back();
    assert.equal(a.b.left, true);
});

check('Back held down and let go far back closes all of it at once', async () => {
    const a = open();
    for (const n of ['console', 'faces', 'page']) await a.step(PANELS[n][0]);
    const far = a.b.entries.findIndex((e) => e && e.ovui === 0) - a.b.at;
    a.w.history.go(far);
    await a.settle();
    assert.equal(['console', 'faces', 'page'].filter((n) => PANELS[n][1](a.w)).length, 0);
    assert.equal(a.b.left, false);
});

check('closing with a button never moves the browser: a "Sign out" that has just begun goes on', async () => {
    const a = open();
    for (const n of ['menu', 'settings', 'page']) { await a.step(PANELS[n][0]); await a.press('Close'); }
    assert.equal(a.front(), null);
    assert.deepEqual(a.b.went, []);
    assert.equal(a.b.entries.length, 3, 'the step that is left over is used again');
});

check('after a reload with a step left over one press of Back still leaves', async () => {
    const a = open({ state: { ovui: 0 } });
    a.b.entries.push({ ovui: 1 }, { ovui: 2 });
    a.b.at = 3;
    const c = open({ state: { ovui: 0 } });                  // the same history, a new start of the app at its last step
    c.b.entries = a.b.entries; c.b.at = 3;
    c.w.OneThing?.init();                                    // a second start changes nothing
    await c.step(PANELS.console[0]);
    await c.step((w) => w.ActionConsole.hide());
    await c.back();
    assert.equal(c.b.left, true);
});

check('a step that is not ours (an address with #) closes nothing', async () => {
    const a = open();
    await a.step(PANELS.page[0]);
    a.b.entries.push(null);
    a.b.at++;
    (a.b.on.popstate || []).forEach((f) => f({ type: 'popstate', state: null }));
    await a.settle();
    assert.equal(a.w.CanvasControl.isVisible, true);
    await a.back();
    await a.back();
    assert.equal(a.w.CanvasControl.isVisible, false);
    assert.equal(a.b.left, false);
});

// ── pages ─────────────────────────────────────────────────────────────────────────────────────────────────
check('Close and Back only put a page out of sight, also one from the list: what he typed stays, an upload goes on', async () => {
    for (const away of [(a) => a.press('Close'), (a) => a.back()]) {
        const a = open(), f = a.w.CanvasControl.iframe;
        await a.step((w) => w.CanvasControl.showMenu());
        assert.deepEqual(a.bar(), ['Close', 'Chat', 'Talk'], 'on the list itself "Pages" leads nowhere');
        await a.step((w) => w.CanvasControl.showPageById('offer'));
        assert.equal(a.page(), '/pages/offer.html');
        assert.deepEqual(a.bar(), ['Close', 'Pages', 'Chat', 'Talk']);
        // From here on nothing may touch the frame: a new address, a reload and taking it out all end the page in it.
        const ended = [], set = f.setAttribute.bind(f), remove = f.remove.bind(f);
        f.setAttribute = (n, v) => { if (n === 'src') ended.push(v); set(n, v); };
        f.remove = () => { ended.push('taken out'); remove(); };
        for (let i = 0; i < 2; i++) {
            await away(a);
            assert.equal(a.page(), 'none');
            assert.equal(a.b.left, false);
            await a.step((w) => w.CanvasControl.toggle());          // "Pages" at the side brings it back
            assert.equal(a.page(), '/pages/offer.html');
        }
        await away(a);
        assert.deepEqual([ended, a.b.again], [[], []], 'the page was ended');
        await a.back();
        assert.equal(a.b.left, true, 'nothing is open, and one press of Back leaves');
    }
});

check('a link to one of his pages opens it where the link says, and it stays there when the page is loaded anew', async () => {
    for (const pages of [null, { offer: { filename: 'offer.html', display_name: 'Offer' } }]) {       // not in the menu yet, or in it
        const a = open({ pages }), f = a.w.CanvasControl.iframe;
        for (const [link, says] of [['/pages/offer.html?id=42&who=a%20b&t=7#roof', /^\/pages\/offer\.html\?id=42&who=a%20b&t=7&t=\d{13}#roof$/], ['/pages/offer.html', /^\/pages\/offer\.html\?t=\d{13}$/]]) {
            await a.step((w) => w.TranscriptPanel.addMessage('assistant', `Here is [your offer](${link}).`));
            await a.step(() => a.doc.querySelectorAll('#transcript-messages a').pop().click());
            assert.match(a.b.again.pop() || f.src, says);
            assert.equal(a.w.CanvasControl.isVisible, true);
            a.w.CanvasControl._lastMtime = 1;                       // the assistant has changed the page
            a.w.fetch = async () => ({ ok: true, json: async () => ({ mtime: 2 }) });
            await a.step((w) => w.CanvasControl._checkForUpdates());
            assert.match(a.b.again.pop() || 'not loaded anew', says);
        }
    }
});

check('a new page leaves no step of its own in the history: the frame is out of the page while its address changes', async () => {
    const a = open(), f = a.w.CanvasControl.iframe, seen = [];
    const set = f.setAttribute.bind(f);
    f.setAttribute = (n, v) => { if (n === 'src') seen.push([f.isConnected, v.replace(/\?.*/, '')]); set(n, v); };
    for (const p of ['one.html', 'two.html', 'three.html']) await a.step((w) => w.CanvasControl.openPage(p));
    assert.deepEqual(seen, [[false, '/pages/one.html'], [false, '/pages/two.html'], [false, '/pages/three.html']]);
    assert.equal(f.isConnected, true);
    assert.equal(f.previousElementSibling.id, 'before');
    assert.equal(f.nextElementSibling.id, 'after');
    assert.ok(a.$('canvas-iframe') === f, 'it must stay the same frame: others listen to it');
    await a.back();
    assert.equal(a.w.CanvasControl.isVisible, false, 'after three pages one press closes');
});

check('the same page, only newer, stays in place and takes the place of the older one', async () => {
    const a = open(), f = a.w.CanvasControl.iframe, out = [];
    await a.step((w) => w.CanvasControl.openPage('offer.html'));
    const remove = f.remove.bind(f);
    f.remove = () => { if (f.isConnected) out.push(1); remove(); };
    await a.step(() => { f.src = '/pages/offer.html?t=2'; });
    assert.deepEqual(a.b.again, ['/pages/offer.html?t=2']);
    assert.deepEqual(out, []);
    await a.step(() => { f.src = 'https://video.example/watch?v=1'; });
    await a.step(() => { f.src = 'https://video.example/watch?v=2'; });
    assert.equal(out.length, 2, 'two different films are not the same page');
    assert.equal(f.src, 'https://video.example/watch?v=2');
});

check('a video ends when it is closed: the chat he reads over it stays, and "Pages" brings back his last page', async () => {
    const a = open(), f = a.w.CanvasControl.iframe;
    const play = (w) => { f.src = 'https://www.youtube.com/embed/aB3_-xYz012?autoplay=1'; w.CanvasControl.show(); };
    a.w.localStorage.getItem = () => 'offer.html';
    await a.step(play);
    await a.press('Chat');
    await a.step((w) => w.CanvasControl.hide());                 // "close the video": the assistant does it
    assert.equal(f.src, 'about:blank', 'it plays on where nobody sees it');
    assert.deepEqual([a.front(), a.w.TranscriptPanel.isVisible, a.$('transcript-panel').style.display], [null, true, 'flex'], 'the chat went with it');
    await a.step((w) => w.CanvasControl.toggle());
    assert.equal(a.page(), '/pages/offer.html');
    await a.step(play);
    await a.press('Close');                                      // he does it himself
    assert.deepEqual([f.src, a.page(), a.w.TranscriptPanel.isVisible], ['about:blank', 'none', true]);
    await a.back();
    assert.equal(a.b.left, true, 'nothing is open, and one press of Back leaves');
});

check('what a page says right behind "open the list" is still heard', async () => {
    const a = open(), f = a.w.CanvasControl.iframe, heard = [];
    await a.step((w) => w.CanvasControl.openPage('approve.html'));
    a.w.top = a.w;
    a.cm.sendMessage = (text) => { heard.push(text); };
    const page = { top: a.w.inside(), location: { replace() {} } }, remove = f.remove.bind(f);
    f.contentWindow = page;
    f.remove = () => { page.top = null; remove(); };         // without its frame a page's messages are no longer believed
    const says = (what) => a.b.on.message.forEach((fn) => fn({ source: page, origin: 'https://app.test', data: { type: 'canvas-action', ...what } }));
    says({ action: 'menu' });
    says({ action: 'speak', userInitiated: true, text: 'The offer is approved.' });
    assert.deepEqual(heard, ['The offer is approved.']);
    assert.equal(a.page(), '/pages/desktop.html');
    await a.advance(100);
    await a.settle();
    assert.equal(f.getAttribute('src').replace(/\?.*/, ''), '/pages/desktop.html');
    assert.equal(f.isConnected, true);
    await a.back();
    assert.equal(a.page(), 'none');
});

check('a page can save when it is left, and one with something not saved is asked about', async () => {
    const a = open(), f = a.w.CanvasControl.iframe;
    await a.step((w) => w.CanvasControl.openPage('form.html'));
    let told = 0, asked = 0, answer = false, wants = false;
    f.contentDocument = { createEvent: () => ({ initEvent() {}, returnValue: '' }) };
    f.contentWindow = { navigator: {}, dispatchEvent: (e) => { told++; if (wants) e.defaultPrevented = true; } };
    a.w.confirm = () => { asked++; return answer; };
    await a.step((w) => w.CanvasControl.openPage('other.html'));
    assert.deepEqual([told, asked, a.page()], [1, 0, '/pages/other.html']);
    wants = true;
    await a.step((w) => w.CanvasControl.openPage('third.html'));
    assert.deepEqual([told, asked, a.page()], [2, 1, '/pages/other.html'], 'he wanted to stay');
    answer = true;
    await a.step((w) => w.CanvasControl.openPage('third.html'));
    assert.deepEqual([asked, a.page()], [2, '/pages/third.html']);
});

// ── the transcript over a page ────────────────────────────────────────────────────────────────────────────
check('"Chat" brings the transcript over the page; its cross, Close and Back only put it behind again', async () => {
    const a = open();
    await a.step(PANELS.page[0]);
    for (const put of [() => a.step((w) => w.TranscriptPanel.hide()), () => a.press('Close'), () => a.back(), () => a.press('Chat')]) {
        await a.press('Chat');
        assert.ok(!a.away(), 'the transcript did not come');
        await put();
        assert.ok(a.away(), 'it did not step back');
        assert.equal(a.w.CanvasControl.isVisible, true, 'the page was closed too');
    }
    await a.back();
    assert.equal(a.w.CanvasControl.isVisible, false);
    assert.equal(a.w.TranscriptPanel.isVisible, true, 'it was open before the page, so it is open after it');
    assert.equal(a.b.left, false);
});

check('a transcript he had closed is closed again after the page', async () => {
    const a = open();
    await a.step((w) => w.TranscriptPanel.hide());
    assert.equal(a.w.TranscriptPanel.isVisible, false);
    await a.step(PANELS.page[0]);
    await a.press('Chat');
    assert.equal(a.w.TranscriptPanel.isVisible, true);
    await a.press('Close');
    await a.press('Close');
    assert.equal(a.w.TranscriptPanel.isVisible, false);
    assert.equal(a.w.CanvasControl.isVisible, false);
});

check('Listen mode writes on under whatever is in front: the bar says so, and one tap shows it or the page again', async () => {
    for (const other of ['page', 'console', 'settings']) {
        const a = open(), says = () => a.bar().includes('Listening');
        await a.step(PANELS[other][0]);
        assert.ok(!says(), 'it does not listen');
        await a.step(PANELS.listen[0]);
        assert.equal(a.front(), 'listen');
        assert.ok(says(), 'the way back to the ' + other);
        await a.press('Listening');
        assert.deepEqual([a.front(), a.w.ModeSelector.currentMode], [other, 'listen']);
        assert.ok(says());
        await a.press('Listening');
        assert.deepEqual([a.front(), PANELS[other][1](a.w)], ['listen', true]);
        await a.press('Listening');
        await a.press('Close');
        assert.deepEqual([a.front(), a.bar()], ['listen', ['Close']], 'alone again: no button for what he sees');
        await a.step(PANELS[other][0]);
        await a.step((w) => w.ModeSelector.select('normal'));
        assert.ok(!says(), 'it is over');
        assert.equal(a.front(), other);
        await a.step(PANELS.agents[0]);
        assert.deepEqual([a.front(), says()], ['agents', false], 'two things, and it does not listen');
    }
});

check('a line that needs him comes in front of the page, an ordinary one only lights the dot', async () => {
    const a = open();
    await a.step(PANELS.page[0]);
    const lit = () => a.$('ot-bar').children.some((x) => x.classList.contains('news'));
    await a.step((w) => w.TranscriptPanel.showThinking());
    assert.equal(lit(), false, 'thinking is no news');
    await a.step((w) => w.TranscriptPanel.addMessage('user', 'show me the offer'));
    assert.equal(lit(), false, 'his own words are no news');
    await a.step((w) => w.TranscriptPanel.addMessage('assistant', 'Here is your offer.'));
    assert.ok(a.away());
    assert.equal(lit(), true);
    await a.step((w) => w.TranscriptPanel.addNote('You were not answered.', { open: true }));
    assert.ok(!a.away(), 'he does not see that he was not answered');
    assert.equal(lit(), false);
});

check('the next page comes in front of the transcript, but not while he is writing', async () => {
    const a = open(), box = a.$('tp-text-input');
    await a.step(PANELS.page[0]);
    await a.press('Chat');
    await a.step((w) => w.CanvasControl.openPage('second.html'));
    assert.ok(a.away(), 'the page he asked for is behind the transcript');
    await a.press('Chat');
    box.focus();
    box.value = 'and the price for';
    await a.step((w) => w.CanvasControl.openPage('third.html'));
    assert.ok(!a.away(), 'his sentence was taken away from him');
    const c = open(), other = c.$('tp-text-input');         // the same on the start screen
    other.focus();
    other.value = 'and the price for';
    await c.step(PANELS.page[0]);
    assert.ok(!c.away());
    assert.equal(c.w.document.activeElement, other);
});

check('the keyboard goes when the transcript steps back', async () => {
    const a = open(), box = a.$('tp-text-input');
    await a.step(PANELS.page[0]);
    await a.press('Chat');
    box.focus();
    await a.press('Close');
    assert.equal(a.w.document.activeElement, null);
});

// ── the call ──────────────────────────────────────────────────────────────────────────────────────────────
check('a call can be started over a page and ended from everywhere; it goes on when the page closes', async () => {
    const a = open();
    await a.step(PANELS.page[0]);
    await a.press('Talk');
    await a.advance(3000);
    await a.settle();
    assert.equal(a.w.ModeManager.inCall(), true);
    const ears = [...a.recognizers];                         // the call's own is made at the first call, and never again
    assert.ok(a.bar().includes('End'));
    await a.back();
    assert.equal(a.w.ModeManager.inCall(), true, 'closing the page ended the call');
    await a.step(PANELS.console[0]);
    assert.deepEqual(a.bar(), ['Close', 'End']);
    await a.press('End');
    await a.advance(3000);
    await a.settle();
    assert.equal(a.w.ModeManager.inCall(), false);
    assert.deepEqual(a.bar(), ['Close']);
    await a.back();
    await a.step(PANELS.page[0]);
    await a.press('Talk');
    await a.advance(3000);
    await a.settle();
    assert.equal(a.w.ModeManager.inCall(), true, 'the second call did not start');
    assert.ok(a.recognizers.length === ears.length && ears.every((r, i) => r === a.recognizers[i]), 'the speech recognition was made anew');
});

// ── windows with steps of their own ───────────────────────────────────────────────────────────────────────
check('connectors: details first, then the window; the start screen stays as it is behind them', async () => {
    const a = open();
    await a.step((w) => w.ConnectorsMenu.openExplorer(null, 'connector:drive'));
    assert.equal(a.front(), null);
    await a.back();
    assert.deepEqual([a.w.ConnectorsMenu.modalOpen, a.w.ConnectorsMenu.drawerKey], [true, null]);
    await a.step((w) => w.ConnectorsMenu.openExplorer(null, 'connector:mail'));
    await a.back();
    await a.back();
    assert.equal(a.w.ConnectorsMenu.modalOpen, false);
    await a.step((w) => w.ConnectorsMenu.openMenu());
    await a.back();
    assert.equal(a.w.ConnectorsMenu.menuOpen, false);
    assert.equal(a.b.left, false);
});

check('songs: an open menu first, then the window, then the large player becomes the small one', async () => {
    const a = open(), keys = [];
    await a.step((w) => w.musicPlayer.openPanel());
    await a.step((w) => {
        const o = w.document.createElement('div');
        o.className = 'sm-overlay';
        o.innerHTML = '<div class="sm-dialog"></div><div class="sm-layer"></div>';
        o.addEventListener('keydown', (e) => { keys.push(e.key); (o.querySelector('.sm-layer') || o).remove(); });
        w.document.body.appendChild(o);
    });
    await a.step(PANELS.page[0]);                            // a page that comes meanwhile lies behind the window
    await a.back();
    assert.equal(a.w.document.querySelector('.sm-layer'), null);
    assert.ok(a.w.document.querySelector('.sm-overlay'));
    await a.back();
    assert.equal(a.w.document.querySelector('.sm-overlay'), null);
    assert.deepEqual(keys, ['Escape', 'Escape']);
    await a.back();
    assert.equal(a.w.CanvasControl.isVisible, false);
    assert.equal(a.w.musicPlayer.panelState, 'full');
    await a.back();
    assert.equal(a.w.musicPlayer.panelState, 'mini', 'the music goes on');
    assert.equal(a.b.left, false);
});

check('the card about the microphone and a large picture close with Back too', async () => {
    const a = open();
    await a.step((w) => w.OwnerNotice.showMicCard('denied'));
    await a.back();
    assert.deepEqual(a.cards(), []);
    await a.step((w) => w.richText.showPicture('https://app.test/uploads/roof.jpg'));
    await a.back();
    assert.equal(a.$('tp-viewer'), null);
    assert.equal(a.b.left, false);
});

// ── a desktop ─────────────────────────────────────────────────────────────────────────────────────────────
check('a desktop keeps all of it in place; Back works, and the Close there stands for the page', async () => {
    const a = open({ phone: false });
    await a.step(PANELS.page[0]);
    await a.step(PANELS.console[0]);
    await a.step((w) => w.TranscriptPanel.addNote('Something for him.', { open: true }));
    await a.step((w) => w.TranscriptPanel.hide());
    assert.equal(a.w.TranscriptPanel.isVisible, false, 'its cross closes it as before');
    await a.press('Close page');
    assert.deepEqual([a.w.CanvasControl.isVisible, a.w.ActionConsole.isVisible], [false, true]);
    await a.back();
    assert.equal(a.w.ActionConsole.isVisible, false);
    assert.equal(a.b.left, false);
});

check('a phone that becomes wide gets its transcript back in its own place', async () => {
    const a = open();
    await a.step(PANELS.page[0]);
    await a.press('Chat');
    a.b.phone = false;
    (a.b.on.resize || []).forEach((f) => f({ type: 'resize' }));
    await a.settle();
    assert.ok(!a.w.document.body.classList.contains('ot-chat'));
    assert.equal(a.w.TranscriptPanel.isVisible, true);
});

// ── what the browser has to do with it ────────────────────────────────────────────────────────────────────
check('the style: transcript, side buttons and what is behind go out of sight, what runs stays, on the same screens as in the script', () => {
    const css = read('src/styles/base.css'), js = read('src/ui/OneThing.js');
    const query = js.match(/matchMedia\('([^']+)'\)/)[1];
    const from = css.indexOf(`@media ${query} {`, css.indexOf('One thing at a time (src/ui/OneThing.js)'));
    assert.ok(from > 0, 'the phone rule in base.css is not the one in OneThing.js');
    const block = css.slice(from);
    const hidden = block.slice(0, block.indexOf('visibility: hidden !important'));
    for (const s of ['.edge-tab', '#transcript-panel', '.console-button', '.talk-bar', '.ot-behind', '#auth-section']) assert.ok(hidden.includes(s), `${s} does not step back`);
    const kept = block.slice(hidden.length, block.indexOf('visibility: visible !important'));
    for (const s of ['#stop-button', '.ptt-mode', '.camera-button.active']) assert.ok(kept.includes(s), `${s} is out of reach while it runs`);
    assert.match(block, /\.ot-bar \.owner-btn \{[^}]*height: 44px/);
});

check('the doors it uses in the other files are still there', () => {
    for (const [file, words] of [
        ['src/ui/connectors/ConnectorsMenu.js', ['closeExplorer()', 'closeMenu()', 'renderModal()', 'this.drawerKey', 'this.menuOpen', 'this.modalOpen', "'cm-explorer-modal'", "'cm-popover'"]],
        ['src/ui/connectors/FindApp.js', ['finderEscape()', 'this.finderOpen', 'this._cf.app', "'cm-finder'"]],
        ['src/ui/SongManager.js', ["'sm-overlay'", "'sm-layer'", "e.key === 'Escape'", "overlay.addEventListener('keydown'"]],
        ['src/ui/settings/SettingsPanel.js', ["'settings-panel-container'", "classList.add('open')", 'close()']],
        ['src/app.js', ['OneThing.init();', "dropdown.classList.toggle('open'", 'id="user-dropdown"', 'collapsePanel()', "this.panelState = 'full'"]],
    ]) for (const s of words) assert.ok(read(file).includes(s), `${file}: ${s}`);
    for (const [file, label] of [['src/ui/connectors/ConnectorsMenu.js', '>Close</button>'], ['src/ui/connectors/FindApp.js', '>Close</button>'],
        ['src/ui/settings/SettingsPanel.js', '>Close</button>'], ['src/ui/SongManager.js', "'Close')"]]) assert.ok(read(file).includes(label), `${file} has a cross instead of a word`);
});

finish();

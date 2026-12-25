// owner-first-minute.test.js: what someone sees and can do who opens the app for the first time. Talk and Type in words,
// names for a screen reader on everything, a player that says why there is no song, a connector list that says it did not
// come. The real page of src/ui/AppShell.js, the real conversation, transcript and player of src/app.js, the real
// connectors menu; the server is made up. What only a browser can measure (size, covered or not) is not in here.
//   node tests/js/owner-first-minute.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/owner-first-minute.test.js   (an older app: it must fail)
'use strict';
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');
const { ROOT, makeApp, moduleCode, check, finish, cut } = require('./app-harness.js');
const { makeDocument } = require('./mini-dom.js');

const read = (rel) => fs.readFileSync(path.join(ROOT, rel), 'utf8');
const css = () => read('src/styles/base.css').replace(/\/\*[\s\S]*?\*\//g, '');

// The page as the app builds it.
function shell() {
    let html = '';
    const box = {};
    const doc = { body: { insertAdjacentHTML: (_, h) => { html = h; } }, head: { appendChild() {} }, createElement: () => ({}) };
    const lists = read('src/core/constants.js').replace(/^export /gm, '');
    new Function('window', 'document', `${lists}\n${moduleCode('src/ui/AppShell.js', 'AppShell')}`)(box, doc);
    box.AppShell.inject();
    return html;
}
const page = () => makeDocument(shell());

// What a screen reader says for a control. Pictures and signs are not words.
function spoken(doc, el) {
    const words = (e) => (e.nodeType === 3 ? e.data : e.getAttribute('aria-hidden') === 'true' ? '' : e.childNodes.map(words).join(' '));
    const label = el.id && doc.querySelector(`label[for="${el.id}"]`);
    const own = el.tagName === 'BUTTON' || el.tagName === 'A' ? words(el) : '';
    return (el.getAttribute('aria-label') || (label && words(label)) || own).replace(/\s+/g, ' ').trim();
}

// ── Talk and Type ─────────────────────────────────────────────────────────────────────────────────────────────
check('Talk and Type stand beside each other, in words, and say what they do', () => {
    const doc = page();
    const row = doc.getElementById('call-button').parentElement;
    assert.deepEqual(row.children.map((b) => b.textContent.replace(/\s+/g, ' ').trim()), ['Talk', 'Type']);
    assert.match(doc.getElementById('call-button').getAttribute('onclick'), /ModeManager\.toggleVoice/);
    assert.match(doc.getElementById('transcript-button').getAttribute('onclick'), /TranscriptPanel\.type/);
});

check('Talk is End while a call starts and while it runs, and Talk again afterwards', async () => {
    const a = makeApp();
    const button = a.doc.getElementById('call-button');
    const state = () => [a.doc.getElementById('call-word').textContent, button.title];
    a.w.UIModule.setCallButtonState('disconnected');
    assert.deepEqual(state(), ['Talk', 'Start a voice call']);
    a.w.UIModule.setCallButtonState('connecting');
    assert.deepEqual(state(), ['End', 'End the call']);
    await a.tapTalk();
    assert.ok(a.lit(), 'no call');
    assert.deepEqual(state(), ['End', 'End the call']);
    await a.advance(3000);
    await a.tapTalk();
    assert.ok(!a.lit(), 'still a call');
    assert.deepEqual(state(), ['Talk', 'Start a voice call']);
});

check('Type opens the transcript with the cursor in the box, and never closes it', () => {
    const a = makeApp();
    a.w.TranscriptPanel.hide();
    for (let i = 0; i < 2; i++) {
        a.w.TranscriptPanel.type();
        assert.equal(a.w.TranscriptPanel.isVisible, true);
        assert.equal(a.doc.activeElement?.id, 'tp-text-input');
        a.doc.activeElement = null;
    }
});

check('before the first word the transcript says what to do', () => {
    assert.match(css(), /\.tp-messages:empty::before \{[^}]*content: 'Tap Talk and speak, or type here\.'/);
    assert.equal(page().getElementById('transcript-messages').innerHTML, '', 'not empty: the line would not show');
});

check('the button that stops the voice is red, whatever colours he has chosen', () => {
    // as strong as a selector: ids first, then classes and attributes, then tags
    const weight = (s) => [(s.match(/#[\w-]+/g) || []).length, (s.match(/\.[\w-]+|\[[^\]]*\]/g) || []).length, (s.match(/(^|\s)[a-z][\w-]*/g) || []).length];
    const rules = [...css().matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, s, body]) => [s.trim(), body]).filter(([, body]) => /background:/.test(body));
    const [mine] = rules.find(([s, body]) => /stop-button/.test(s) && /239, 68, 68/.test(body));
    const theme = rules.map(([s]) => s.split(',')).flat().map((s) => s.trim()).filter((s) => /data-theme-preset.*\.edge-tab$/.test(s));
    assert.ok(theme.length, 'the theme has no such rule any more: this check can go');
    for (const s of theme) assert.ok(weight(mine).join() > weight(s).join(), `${mine} is weaker than ${s}`);
});

// ── words ─────────────────────────────────────────────────────────────────────────────────────────────────────
check('every side button carries a short word', () => {
    const tabs = page().querySelectorAll('.edge-tab');
    assert.ok(tabs.length >= 7);
    for (const tab of tabs) {
        const word = tab.querySelector('.tab-word')?.textContent || '';
        assert.match(word, /^[A-Z][a-z]{2,6}$/, `${tab.id}: "${word}"`);
    }
});

check('a screen reader has a word for every button, box, list and slider of the page', () => {
    const doc = page();
    const bare = [...doc.querySelectorAll('button, a, input, select, textarea')]
        .filter((e) => !e.closest('#clawdbot-container') && !/display:\s*none/.test(e.getAttribute('style') || ''))
        .filter((e) => !/[a-z]{2,}/i.test(spoken(doc, e)));
    assert.deepEqual(bare.map((e) => e.id || e.className || e.outerHTML.slice(0, 60)), []);
});

check('no button is read out as its picture', () => {
    const doc = page();
    const onScreen = ['#stop-button', '#wake-button', '#mode-button', '#ptt-button', '#music-button', '#canvas-button', '#face-button',
        '#camera-button', '#call-button', '#transcript-button', '#console-button', '#play-pause-btn', '#tp-mode-toggle', '.tp-send-btn', '.tp-close'];
    for (const s of onScreen) {
        const said = spoken(doc, doc.querySelector(s));
        assert.match(said, /^[A-Z][A-Za-z ,':]+$/, `${s} is read as "${said}"`);
    }
    const gears = read('src/app.js').match(/<button [^>]*class="user-avatar-btn"[^>]*>/g) || [];       // the sign-in part writes it
    assert.ok(gears.length && gears.every((g) => g.includes('aria-label="Menu"')), 'the gear');
});

check('the ready-made profile brings no engine badge; one somebody wrote himself stays', () => {
    const a = makeApp({ pieces: (run) => run(cut('        window.applyProfile = function(profile) {', '        // Expose STT instance'), 'profile') });
    const badge = () => { const b = a.doc.getElementById('profile-mode-badge'); return b && b.style.display !== 'none' ? b.textContent : ''; };
    const profile = JSON.parse(read('profiles/default.json'));
    a.w.applyProfile(profile);
    assert.equal(badge(), '');
    a.w.applyProfile({ ui: { show_mode_badge: true, mode_badge_text: 'Stream / Interrupt' } });      // an install's own copy
    assert.equal(badge(), '');
    a.w.applyProfile({ ui: { show_mode_badge: true, mode_badge_text: 'Night shift' } });
    assert.equal(badge(), 'Night shift');
});

// ── answers are announced ─────────────────────────────────────────────────────────────────────────────────────
const live = (a) => a.doc.getElementById('tp-live')?.textContent;

check('an answer is announced politely, and only once', async () => {
    const region = page().getElementById('tp-live');
    assert.equal(region?.getAttribute('aria-live'), 'polite');
    const a = makeApp();
    a.w.TranscriptPanel.textMode = true;
    a.answers = [[{ type: 'delta', text: 'Two estimates ' }, { type: 'delta', text: 'go out today.' }, 1000, { type: 'text_done', response: 'Two estimates go out today.' }, { type: 'no_audio' }]];
    a.type('what is on today');
    await a.advance(500);
    assert.equal(live(a), '', 'his own words, or half an answer');
    await a.advance(2000);
    assert.equal(live(a), `${a.w.TranscriptPanel.agentName}: Two estimates go out today.`);
    await a.advance(20000);
    assert.equal(live(a), '', 'the same answer again would not be read');
});

check('an answer that is read aloud is only mentioned, one in a call not at all', async () => {
    const a = makeApp();
    a.w.TranscriptPanel.textMode = false;
    a.w.TranscriptPanel.addMessage('assistant', 'The roof is done.');
    assert.equal(live(a), `New answer from ${a.w.TranscriptPanel.agentName}`);
    await a.advance(20000);
    await a.tapTalk();
    a.w.TranscriptPanel.addMessage('assistant', 'And the gutters too.');
    assert.equal(live(a), '');
});

check('what the app itself says is read as it is', () => {
    const a = makeApp();
    a.w.TranscriptPanel.addMessage('system', '"Roof Song" could not be played.');
    assert.equal(live(a), '"Roof Song" could not be played.');
    a.w.TranscriptPanel.addMessage('user', 'thanks');
    assert.equal(live(a), '"Roof Song" could not be played.');
});

// ── the player ────────────────────────────────────────────────────────────────────────────────────────────────
// list: what the server answers when asked for the songs
async function player(list) {
    const a = makeApp({
        html: shell(),
        browser: { CONFIG: { serverUrl: 'https://app.test' }, createSongManager: () => ({ refreshPlaylists() {}, open() {} }), VisualizerModule: { enabled: false, stopAnimation() {}, startAnimation() {} }, cancelAnimationFrame() {} },
        pieces: (run) => run(cut('        const MusicModule = {', '        // ===== SUNO AI SONG GENERATION MODULE =====').replace('const MusicModule', 'var MusicModule'), 'player'),
    });
    for (const id of ['music-player', 'music-player-2']) {
        const el = a.doc.getElementById(id);
        Object.assign(el, { paused: true, load() {}, pause() { this.paused = true; }, async play() { this.paused = false; } });
        Object.defineProperty(el, 'src', { get() { return this.getAttribute('src') || ''; }, set(v) { this.setAttribute('src', v); this.paused = true; } });
    }
    a.asked = 0;
    a.list = list;
    a.other = (url) => {
        if (!/\/api\/music\?/.test(url)) return undefined;
        if (/action=list/.test(url)) { a.asked++; return a.list(); }
        return a.song ? { ok: true, status: 200, json: async () => ({ action: 'play', track: { filename: 'r.mp3', title: 'Roof Song' }, url: '/m/r.mp3' }) }
            : { ok: true, status: 200, json: async () => ({ action: 'error' }) };
    };
    const m = a.w.MusicModule;
    m.init();
    await a.settle();
    const seen = () => ({
        says: a.doc.getElementById('track-name').textContent, over: a.doc.querySelector('.track-label').textContent,
        button: a.doc.getElementById('play-pause-btn').textContent, reads: a.doc.getElementById('play-pause-btn').getAttribute('aria-label'),
        small: a.doc.getElementById('play-pause-btn-mini').textContent,
    });
    return Object.assign(a, { m, seen });
}
const songs = (...names) => async () => ({ ok: true, status: 200, json: async () => ({ tracks: names.map((title) => ({ title })) }) });
const PLAY = '\u25B6', PAUSE = '\u23F8';

check('the button shows Play while nothing plays, Pause while a song plays', async () => {
    const a = await player(songs('Roof Song'));
    assert.deepEqual(a.seen(), { says: 'Nothing is playing', over: 'MUSIC', button: PLAY, reads: 'Play', small: PLAY });
    a.song = true;
    a.m.togglePlay();
    await a.advance(100);
    assert.deepEqual(a.seen(), { says: 'Roof Song', over: 'NOW PLAYING', button: PAUSE, reads: 'Pause', small: PAUSE });
    a.m.togglePlay();
    assert.deepEqual(a.seen(), { says: 'Roof Song', over: 'MUSIC', button: PLAY, reads: 'Play', small: PLAY });
});

check('no songs yet and a list that did not come are two different sentences', async () => {
    assert.equal((await player(songs())).seen().says, 'No songs yet');
    for (const bad of [async () => ({ ok: false, status: 500, json: async () => ({ tracks: [] }) }), async () => { throw new TypeError('Failed to fetch'); },
        async () => ({ ok: true, status: 200, json: async () => { throw new SyntaxError('<html>'); } })]) {
        const a = await player(bad);
        assert.equal(a.seen().says, 'Could not load your songs. Tap Play.');
        a.m.togglePlay();
        await a.settle();
        assert.equal(a.bubbles().pop(), 'Your songs could not be loaded just now.');
        a.list = songs('Roof Song');
        const before = a.asked;
        a.m.togglePlay();
        await a.settle();
        assert.equal(a.asked, before + 1, 'Play does not ask for the list again');
        assert.equal(a.seen().says, 'Nothing is playing');
    }
});

check('an empty list of his own says so, and so does one that did not come', async () => {
    const a = await player(songs('Roof Song'));
    a.list = songs();
    await a.w.MusicModule.switchPlaylist('pl_night');
    assert.equal(a.seen().says, 'No songs in this list');
    a.list = async () => ({ ok: false, status: 503, json: async () => ({}) });
    await a.w.MusicModule.switchPlaylist('generated');
    assert.equal(a.seen().says, 'Could not load your songs. Tap Play.');
});

check('the name of a song that is in the player is never written over', async () => {
    const a = await player(songs('Roof Song'));
    a.song = true;
    a.m.togglePlay();
    await a.advance(100);
    a.list = async () => ({ ok: false, status: 503, json: async () => ({}) });
    await a.m.switchPlaylist('generated');
    await a.advance(100);
    assert.equal(a.seen().says, 'Roof Song');
    assert.equal(a.m.listFailed, true);
});

check('a finger on the seek bar moves the song, and a broken-off touch lets the bar go', async () => {
    const a = await player(songs('Roof Song'));
    const bar = a.doc.getElementById('mp-timeline');
    a.m.audio.duration = 200;
    bar.dispatchEvent({ type: 'touchstart' });
    bar.value = '50';
    bar.dispatchEvent({ type: 'input' });
    assert.equal(a.m.audio.currentTime, 100);
    bar.dispatchEvent({ type: 'touchcancel' });         // the phone took the touch away: it would never move again
    assert.equal(bar._dragging, false);
    const rules = css();
    const finger = rules.slice(rules.indexOf('@media (pointer: coarse), (max-width: 768px)'));
    assert.match(finger, /\.mp-timeline, \.mp-vol \{ height: 44px; \}/);
});

check('the song window does not show him what broke inside the server', async () => {
    const js = read('src/ui/SongManager.js');
    const from = js.indexOf('async function api(');
    const api = new Function('fetch', 'base', `${js.slice(from, js.indexOf('\n    }\n', from))}\n}\nreturn api;`);
    const words = (status, error) => api(async () => ({ ok: false, status, json: async () => ({ error }) }), '')('POST', '/x').then(() => '', (e) => e.message);
    assert.equal(await words(500, 'Internal server error'), 'Please try again in a moment.');
    assert.equal(await words(409, 'That name is taken.'), 'That name is taken.');
});

// ── the connectors ────────────────────────────────────────────────────────────────────────────────────────────
// answers: what the server says to '/api/vault/connectors', one after the other, the last one repeats
function menu(answers) {
    const lib = require(path.join(ROOT, 'src/ui/connectors/ConnectorsMenu.js'));
    const doc = makeDocument('<button id="tp-plus-btn"></button><div id="transcript-panel"></div>');
    const win = { document: doc, innerWidth: 390, innerHeight: 844, location: { origin: 'https://app.test' }, addEventListener() {}, setTimeout, clearTimeout, TranscriptPanel: {} };
    const m = lib.createConnectorsMenu({
        window: win, document: doc, getToken: async () => 'jwt',
        fetch: async (url) => (url === '/api/vault/connectors' ? (answers.length > 1 ? answers.shift() : answers[0])() : { ok: true, status: 200, json: async () => ({ plugins: [] }) }),
    });
    m._toast = (words) => { m.told = words; };
    const box = doc.body.appendChild(doc.createElement('div'));
    box.id = 'cm-popover';
    m.menuOpen = true;
    const text = () => box.textContent;
    const press = (words) => {
        const target = box.querySelectorAll('button').find((b) => b.textContent === words);
        assert.ok(target, `no "${words}" in: ${text()}`);
        box.onclick({ target, preventDefault() {}, stopPropagation() {} });
    };
    return { m, text, press };
}
const list = (...names) => async () => ({ ok: true, status: 200, json: async () => ({ connectors: names.map((name) => ({ id: name.toLowerCase(), name, provider: name.toLowerCase(), connected: true, enabled: true, tools: 2 })) }) });
const broken = async () => ({ ok: false, status: 500, json: async () => ({ error: 'Internal server error' }) });

check('a list of connectors that does not come is said in the menu, and Try again fetches it', async () => {
    const { m, text, press } = menu([broken, list('Calendar')]);
    await m.refresh({ silent: true });
    assert.match(text(), /could not be loaded just now/);
    press('Try again');
    assert.match(text(), /Loading/);
    assert.doesNotMatch(text(), /Try again/, 'a second press while it is on its way');
    await new Promise((r) => setTimeout(r, 20));
    assert.match(text(), /Calendar/);
    assert.doesNotMatch(text(), /could not be loaded/);
});

check('when only the newest list did not come, the last one is shown and called that', async () => {
    const { m, text } = menu([list('Calendar'), broken]);
    await m.refresh({ silent: true });
    await m.refresh({ silent: true });
    assert.match(text(), /Calendar/);
    assert.match(text(), /could not be loaded just now\. This is the last one\./);
});

check('someone who may not use connectors is promised nothing', async () => {
    const { m, text } = menu([broken, async () => ({ ok: false, status: 403, json: async () => ({}) })]);
    await m.refresh({ silent: true });
    assert.match(text(), /Try again/);
    await m.refresh({ silent: true });
    assert.doesNotMatch(text(), /Try again|could not be loaded/);
});

check('a switch that did not work says so in plain words; what the server has to say to him stays', async () => {
    const { m } = menu([list('Calendar')]);
    await m.refresh({ silent: true });
    const reply = (status, error) => { m._api = async () => ({ ok: false, status, json: async () => ({ error }) }); };
    reply(500, 'Internal server error');
    await m.setConnectorEnabled('calendar', false);
    assert.equal(m.told, 'That could not be changed just now. Please try again.');
    reply(409, 'Calendar has to be connected first.');
    await m.setConnectorEnabled('calendar', false);
    assert.equal(m.told, 'Calendar has to be connected first.');
});

// ── keyboard ──────────────────────────────────────────────────────────────────────────────────────────────────
check('what is closed is out of the tab order, and the keyboard is always to be seen', () => {
    const rules = css();
    for (const s of ['face-panel', 'listen-panel', 'a2a-panel', 'music-panel']) {
        assert.match(rules, new RegExp(`\\n\\s*\\.${s} \\{[^}]*visibility: hidden`), s);
        assert.match(rules, new RegExp(`\\.${s}\\.open \\{[^}]*visibility: visible`), s);
    }
    assert.match(rules, /\n\s*\.settings-panel \{[^}]*visibility: hidden/);
    assert.match(rules, /\.settings-drawer\.open \.settings-panel \{[^}]*visibility: visible/);
    assert.match(rules, /:is\(a, button, select, input, textarea, \[tabindex\]\):focus-visible \{\s*outline: 2px solid/);
    for (const s of ['.tp-text-input', '.settings-group select', '.irm-select']) {
        const at = rules.indexOf(`${s} {`);
        if (at > 0) assert.doesNotMatch(rules.slice(at, rules.indexOf('}', at)), /outline: none/, `${s} hides it`);
    }
});

finish();

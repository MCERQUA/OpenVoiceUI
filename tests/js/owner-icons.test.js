// owner-icons.test.js: the main screen has line icons instead of emoji, in every state it can show, from the same set as
// the admin panel. The real page of src/ui/AppShell.js, the real mode selector, transcript, player, gear menu and state
// display of src/app.js. How it looks only a browser can say.
//   node tests/js/owner-icons.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/owner-icons.test.js   (an older app: it must fail)
'use strict';
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');
const { ROOT, SRC, makeApp, moduleCode, shell, check, finish, cut } = require('./app-harness.js');
const { makeDocument } = require('./mini-dom.js');

const read = (rel) => fs.readFileSync(path.join(ROOT, rel), 'utf8');
const EMOJI = /\p{Extended_Pictographic}/u;
// what stands on the first screen, or on one of its buttons
const PARTS = ['.controls-left', '.controls-right', '#talk-bar', '#transcript-panel', '#agent-activity-chip', '#mode-picker', '#music-panel', '#auth-section'];
const which = (el) => (el.querySelector('svg.ic')?.getAttribute('class') || 'none').replace('ic i-', '');

function app() {
    const page = makeDocument(shell());
    const more = ['#agent-activity-chip', '#auth-section', '#music-panel', '#tp-mode-toggle', '#mode-button-icon'];     // the bench has the rest
    const a = makeApp({
        html: more.map((s) => page.querySelector(s).outerHTML).join(''),
        browser: { AGENT_CONFIG: {} },
        pieces: (run) => {
            run(cut('        // ===== AGENT ACTIVITY CHIP =====', '        // ===== ISSUE REPORTER =====').replace('AgentActivityChip.init();', 'window.AgentActivityChip.init();'), 'chip');
            run(cut('        // ===== AUTH MODULE =====', '        // ===== WEB SPEECH API STT ====='), 'auth');
            run(cut('            _syncPlayButtons(playing) {', '            _syncMiniControls() {').replace('_syncPlayButtons(playing) {', 'window.syncPlay = function (playing) {').replace(/\},\s*$/, '};'), 'player');
        },
    });
    a.sign = (id) => which(a.doc.getElementById(id));
    return a;
}

check('no emoji on the first screen', () => {
    const doc = makeDocument(shell());
    for (const part of PARTS) assert.doesNotMatch(doc.querySelector(part).textContent, EMOJI, part);
});

check('every side button, the clip, Send and the player carry an icon', () => {
    const doc = makeDocument(shell());
    const tabs = Object.fromEntries(doc.querySelectorAll('.edge-tab').map((t) => [t.querySelector('.tab-word').textContent, which(t)]));
    assert.deepEqual(tabs, { Stop: 'square', Wake: 'ear', Mode: 'sliders-horizontal', Hold: 'mic', Music: 'music', Pages: 'app-window', Faces: 'users', Camera: 'camera' });
    assert.equal(which(doc.querySelector('.tp-upload-btn')), 'paperclip');
    assert.equal(which(doc.querySelector('.tp-send-btn')), 'send-horizontal');
    for (const row of ['.mp-controls-row', '.mp-mini']) assert.deepEqual(doc.querySelector(row).querySelectorAll('button').slice(0, 3).map(which), ['skip-back', 'play', 'skip-forward'], row);
});

check('the buttons that change their sign change the icon', () => {
    const a = app();
    for (const [mode, icon] of [['listen', 'ear'], ['a2a', 'handshake'], ['normal', 'sliders-horizontal']]) {
        a.w.ModeSelector.select(mode);
        assert.equal(a.sign('mode-button-icon'), icon, mode);
    }
    for (const [text, icon] of [[true, 'keyboard'], [false, 'volume-2']]) {
        a.w.TranscriptPanel.textMode = text;
        a.w.TranscriptPanel._updateModeUI();
        assert.equal(a.sign('tp-mode-icon'), icon);
    }
    for (const [playing, icon] of [[true, 'pause'], [false, 'play']]) {
        a.w.syncPlay(playing);
        assert.deepEqual([a.sign('play-pause-btn'), a.sign('play-pause-btn-mini')], [icon, icon]);
    }
    a.w.AuthModule._renderLocalMenu();
    assert.equal(which(a.doc.querySelector('.user-avatar-btn')), 'settings');
});

check('the state at the top shows an icon where it was an emoji, and its short letters otherwise', () => {
    const a = app();
    const chip = a.w.AgentActivityChip;
    const sign = a.doc.getElementById('chip-icon');
    const used = [...SRC.matchAll(/AgentActivityChip\??\.show\('([^']+)'/g)].map((m) => m[1].replace(/\\u([0-9A-F]{4})/gi, (_, h) => String.fromCharCode(parseInt(h, 16))));
    assert.ok(used.length >= 5);
    for (const s of [...used, '▶', '▶▶', '■']) {
        chip.show(s, 'words');
        assert.notEqual(which(sign), 'none', s);
        assert.doesNotMatch(sign.textContent, EMOJI);
        assert.equal(a.doc.getElementById('chip-text').textContent, 'words');
    }
    chip.show('RUN', 'words');
    assert.deepEqual([which(sign), sign.textContent], ['none', 'RUN']);
});

check('every icon that is asked for is there, none is there for nothing, and none is read out', () => {
    const code = moduleCode('src/ui/icons.js', 'icons');
    assert.ok(code, 'no src/ui/icons.js');
    const box = {};
    new Function('window', code)(box);
    const drawn = [...read('src/ui/icons.js').matchAll(/^ {4}'([\w-]+)': '</gm)].map((m) => m[1]);
    const text = SRC + read('src/ui/AppShell.js');
    const asked = new Set([...text.matchAll(/lineIcon\('([\w-]+)'\)/g)].map((m) => m[1]));
    for (const m of text.matchAll(/lineIcon\(playing \? '([\w-]+)' : '([\w-]+)'\)/g)) asked.add(m[1]).add(m[2]);
    for (const table of [/const line = \{([^}]*)\}\[tag\]/, /const icons = \{([^}]*)\};/]) for (const m of SRC.match(table)[1].matchAll(/: '([\w-]+)'/g)) asked.add(m[1]);
    assert.deepEqual([...asked].sort(), [...drawn].sort());
    for (const name of drawn) assert.match(box.icons.lineIcon(name), /^<svg class="ic i-[\w-]+" viewBox="0 0 24 24" aria-hidden="true"><.+><\/svg>$/, name);
});

check('they are the icons of the admin panel, with their licence', () => {
    const admin = read('src/admin.html');
    const mine = read('src/ui/icons.js');
    const plain = (s) => s.replace(/\s*\/>/g, '/>').replace(/>\s+</g, '><').trim();
    let both = 0;
    for (const [, name, shapes] of mine.matchAll(/^ {4}'([\w-]+)': '(<.+>)',$/gm)) {
        const there = admin.match(new RegExp(`<symbol id="i-${name}" viewBox="0 0 24 24">(.*?)</symbol>`));
        if (there) { both++; assert.equal(plain(there[1]), shapes, name); }
    }
    assert.ok(both >= 8, `only ${both} in both`);
    assert.match(mine, /ISC License[\s\S]*Lucide Contributors[\s\S]*Cole Bemis/);
});

check('an icon is as large as the emoji was, in the colour of its button', () => {
    const rule = read('src/styles/base.css').match(/\n\.ic \{([^}]*)\}/)[1];
    assert.match(rule, /width: 1\.25em; height: 1\.25em/);
    assert.match(rule, /stroke: currentColor/);
});

finish();

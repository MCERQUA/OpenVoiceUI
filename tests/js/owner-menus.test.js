// owner-menus.test.js: menus that lead where they say. The gear menu shows first what an owner uses and keeps all the rest
// under one closed entry; every entry opens a place that is there; plain words where an owner looks. The real menu, voice
// list, report form and key setting of src/app.js, the real page of src/ui/AppShell.js, held against the real admin page.
//   node tests/js/owner-menus.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/owner-menus.test.js   (an older app: it must fail)
'use strict';
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');
const { ROOT, makeApp, moduleCode, check, finish, cut } = require('./app-harness.js');
const { makeDocument } = require('./mini-dom.js');

const read = (rel) => fs.readFileSync(path.join(ROOT, rel), 'utf8');
const css = () => read('src/styles/base.css').replace(/\/\*[\s\S]*?\*\//g, '');
const words = (el) => el.textContent.replace(/\s+/g, ' ').trim();
const TECHNICAL = /\b(TTS|STT|PTT|hotkey|gateway|provider|framework|canvas|auth\w*|unavailable)\b/i;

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

const OWNER = { firstName: 'Sam', primaryEmailAddress: { emailAddress: 'sam@example.com' }, imageUrl: 'https://img.example/sam.png' };

// The app with its gear menu. Everything an entry can open writes down that it was opened.
function open(user = OWNER, { list = {}, more = '', pieces = () => {} } = {}) {
    const went = [];
    const app = makeApp({
        html: '<div id="user-button"></div>' + more,
        browser: { open: (url) => { went.push('tab ' + url); }, AGENT_CONFIG: {}, Clerk: { signOut: () => went.push('signed out') } },
        pieces: (run) => {
            run(cut('        // ===== AUTH MODULE =====', '        // ===== WEB SPEECH API STT ====='), 'auth');
            run('window.inside = (code) => (0, eval)(code);', 'x');
            pieces(run);
        },
    });
    const w = app.w;
    w.ConnectorsMenu = { loaded: true, hasConnectorPart: () => true, openExplorer: () => went.push('connectors'), ...list };
    w.CanvasControl = { showMenu: () => went.push('pages'), openPage: (p) => went.push('page ' + p) };
    w.musicPlayer = { openPanel: () => went.push('player'), expandPanel: () => went.push('large') };
    w.SettingsPanel = { open: (p) => went.push('settings ' + p) };
    if (!w.IssueReporter) w.IssueReporter = { open: () => went.push('report') };
    if (user) { w.AuthModule.user = user; w.AuthModule.renderUserMenu(); } else w.AuthModule._renderLocalMenu();
    const menu = app.doc.getElementById('user-dropdown');
    const tap = (el) => { assert.ok(el, 'the entry is not there'); w.inside(el.getAttribute('onclick')); };
    const shown = (el) => { for (let e = el; e && e !== menu; e = e.parentElement) if (e.hidden) return false; return true; };
    const all = () => menu.querySelectorAll('.user-dropdown-item');
    return {
        ...app, w, went, menu, tap, all,
        seen: () => all().filter(shown).map(words),
        entry: (label) => all().find((e) => words(e) === label),
        gear: app.doc.querySelector('.user-avatar-btn'),
        isOpen: () => menu.classList.contains('open'),
    };
}
const opens = (el) => el.getAttribute('onclick').replace(/^AuthModule\./, '');

// ── the gear menu ─────────────────────────────────────────────────────────────────────────────────────────────
check('an owner sees first what he uses, then one closed entry with the rest', () => {
    assert.deepEqual(open().seen(), ['Settings', 'Connectors', 'Pages', 'Music', 'Report a problem', 'Sign out', 'Advanced']);
    assert.deepEqual(open(null).seen(), ['Settings', 'Connectors', 'Pages', 'Music', 'Report a problem', 'Advanced'], 'without a sign-in');
});

check('each of them opens its own place, and the menu closes', () => {
    const cases = [['Connectors', ['connectors']], ['Pages', ['pages']], ['Music', ['player', 'large']], ['Report a problem', ['report']], ['Sign out', ['signed out']]];
    for (const [label, want] of cases) {
        const a = open();
        a.tap(a.gear);
        assert.ok(a.isOpen(), 'the menu did not open');
        a.tap(a.entry(label));
        assert.deepEqual(a.went, want, label);
        assert.ok(!a.isOpen(), `${label}: the menu stays over it`);
    }
    const a = open();
    a.tap(a.gear);
    a.tap(a.entry('Settings'));
    assert.ok(a.doc.getElementById('settings-drawer').classList.contains('open'), 'Settings');
    assert.ok(!a.isOpen());
});

check('Advanced opens and closes, and is closed again when the menu is opened anew', () => {
    const a = open();
    const more = a.entry('Advanced');
    const state = () => [a.seen().length > 7, more.getAttribute('aria-expanded')];
    a.tap(a.gear);
    assert.equal(a.gear.getAttribute('aria-expanded'), 'true');
    assert.deepEqual(state(), [false, 'false']);
    a.tap(more);
    assert.deepEqual(state(), [true, 'true']);
    a.tap(more);
    assert.deepEqual(state(), [false, 'false']);
    a.tap(more);
    a.tap(a.gear);
    assert.equal(a.gear.getAttribute('aria-expanded'), 'false');
    a.tap(a.gear);
    assert.deepEqual(state(), [false, 'false']);
});

check('nothing the old menu could open is gone', () => {
    const now = open().all().map(opens);
    for (const was of ['openBusinessHub()', 'openAdmin()', "openAdmin('agents')", "openSettings('themes')", "openCanvas('canvas-styles.html')",
        "openSettings('face')", "openSettings('voice')", "openAdmin('tests')", "openAdmin('system')", 'signOut()']) assert.ok(now.includes(was), was);
    // these three named places the admin page does not have
    assert.ok(now.includes("openAdmin('framework')"), 'Frameworks');
    assert.ok(now.includes("openAdmin('plugins')"), 'Install Framework: they are installed as plugins');
    assert.ok(now.includes("openAdmin('builder')"), 'DJ Prompt Editor: its page only sent on to the agent editor');
});

check('every way into the admin page leads to a place that is there, and has its name', () => {
    const admin = read('src/admin.html');
    const valid = admin.match(/const valid=\[([^\]]*)\]/)[1].split(',').map((s) => s.trim().slice(1, -1));
    const plain = (s) => s.toLowerCase().replace(/&amp;|&/g, 'and');
    let n = 0;
    for (const el of open().all()) {
        const to = opens(el).match(/^openAdmin\('(.+)'\)$/)?.[1];
        if (!to) continue;
        n++;
        assert.ok(valid.includes(to), `"${words(el)}" goes to #${to}: the admin page does not know it and shows another one`);
        assert.ok(admin.includes(`id="panel-${to}"`), `no panel for #${to}`);
        const nav = admin.match(new RegExp(`id="nav-${to}"[^>]*>.*?<span class="nav-text">([^<]*)</span>`))[1];
        assert.ok(plain(words(el)).includes(plain(nav)), `"${words(el)}" opens "${nav}"`);
    }
    assert.ok(n >= 6, `only ${n}`);
});

check('the settings and pages behind the other entries are there, under the same name', () => {
    const panel = read('src/ui/settings/SettingsPanel.js');
    const plain = (s) => s.toLowerCase().replace(/&amp;|&/g, 'and');
    for (const el of open().all()) {
        const [, kind, to] = opens(el).match(/^open(Settings|Canvas)\('(.+)'\)$/) || [];
        if (kind === 'Canvas') assert.ok(plain(read('default-pages/' + to)).includes(`<title>${plain(words(el))}</title>`), to);
        if (kind !== 'Settings') continue;
        const draw = panel.match(new RegExp(`case '${to}':\\s*content\\.innerHTML = this\\.(\\w+)\\(`))[1];
        const title = panel.slice(panel.indexOf(`    ${draw}() {`)).match(/<h3>([^<]*)<\/h3>/)[1];
        assert.equal(plain(title), plain(words(el)), to);
    }
});

check('every entry is a button: the keyboard reaches it, a thumb hits it', () => {
    const a = open();
    assert.ok(a.all().length >= 18);
    for (const el of a.all()) assert.deepEqual([el.tagName, el.type], ['BUTTON', 'button'], words(el));
    const rule = css().match(/\n\s*\.user-dropdown-item \{([^}]*)\}/)[1];
    assert.match(rule, /min-height: 44px/);
    assert.match(css(), /\.user-dropdown-item\[hidden\] \{ display: none; \}/, 'a hidden entry would show');
});

check('nobody is sent to a window with nothing in it; a list that did not come can be asked for again there', () => {
    const connectors = (list) => { const a = open(OWNER, { list }); a.tap(a.gear); return a.seen().includes('Connectors'); };
    assert.equal(connectors({}), true);
    assert.equal(connectors({ hasConnectorPart: () => false }), false, 'he may not use them, or there are none');
    assert.equal(connectors({ loaded: false, hasConnectorPart: () => false }), true, 'not known yet');
});

check('an open menu lies over the transcript', () => {
    const layer = (selector) => Number(css().match(new RegExp(`\\n\\s*${selector} \\{[^}]*z-index: (\\d+)`))[1]);
    const open = layer('#auth-section:has\\(\\.user-dropdown\\.open\\), \\.settings-drawer\\.open');
    assert.ok(open > layer('#transcript-panel'), `${open} under ${layer('#transcript-panel')}`);
});

check('a name, a mail address or a picture address cannot become part of the page', () => {
    const bad = '"><img src=x onerror=alert(1)>';
    const a = open({ firstName: bad, primaryEmailAddress: { emailAddress: bad }, imageUrl: 'https://img.example/"onload="alert(1)' });
    assert.equal(a.doc.querySelector('.user-dropdown-name').textContent, bad);
    assert.equal(a.doc.querySelector('.user-dropdown-email').textContent, bad);
    for (const img of a.doc.getElementById('user-button').querySelectorAll('img')) {
        assert.equal(img.getAttribute('onload'), null);
        assert.match(img.src, /^https:\/\/img\.example\//);
    }
});

check('the button shows his picture, his initials without one, and a sign for the menu when nobody signs in', () => {
    const face = (user) => { const g = open(user).gear; const s = g.querySelector('.avatar-fallback'); return [!!g.querySelector('img'), s.textContent, s.style.display || s.getAttribute('style') || '']; };
    assert.deepEqual(face(OWNER), [true, 'SA', 'display:none']);
    assert.deepEqual(face({ ...OWNER, imageUrl: '' }), [false, 'SA', 'display:flex']);
    const none = face(null);
    assert.equal(none[0], false);
    assert.doesNotMatch(none[1], /[a-z]/i);
});

// ── plain words ───────────────────────────────────────────────────────────────────────────────────────────────
check('no technical words where an owner looks', () => {
    const doc = makeDocument(shell());
    for (const s of ['settings-drawer', 'issue-report-modal']) {
        const el = doc.getElementById(s);
        const names = el.querySelectorAll('[title]').map((e) => e.title + ' ' + (e.getAttribute('aria-label') || ''));
        for (const line of [...el.querySelectorAll('label,button,option,span,a,div').map(words), ...names]) assert.doesNotMatch(line, TECHNICAL, s);
    }
    const a = open();
    for (const line of a.seen()) assert.doesNotMatch(line, TECHNICAL);
    assert.doesNotMatch(words(open(null).menu.querySelector('.user-dropdown-header')), TECHNICAL);
    const titles = read('src/ui/settings/SettingsPanel.js').match(/<h3>[^<]*<\/h3>|<label[^>]*>[^<]*<\/label>/g).map((t) => t.replace(/<[^>]*>/g, ''));
    assert.ok(titles.length >= 10);
    for (const line of titles) assert.doesNotMatch(line, TECHNICAL, 'settings window');
});

check('a voice service says what it costs, or that it is not set up, in both lists', async () => {
    const a = makeApp({
        html: '<select id="voice-provider-select"></select><div id="provider-status"></div>',
        pieces: (run) => run(cut('        // ===== PROVIDER MANAGER =====', '        // ===== QUICK SETTINGS').replace('const ProviderManager', 'var ProviderManager'), 'voices'),
    });
    const pm = a.w.providerManager;
    pm.providers = [
        { provider_id: 'one', name: 'One', status: 'active', cost_per_minute: 0 },
        { provider_id: 'two', name: 'Two TTS', status: 'active', cost_per_minute: 0.2 },
        { provider_id: 'small', name: 'Small', status: 'active', cost_per_minute: 0.003 },
        { provider_id: 'three', name: 'Three', status: 'inactive', cost_per_minute: 0.05 },
        { provider_id: 'four', status: 'active' },
    ];
    pm.selectedProvider = 'one';
    pm.initProviderUI();
    const options = a.doc.getElementById('voice-provider-select').children;
    assert.deepEqual(options.map((o) => o.textContent), ['One (free)', 'Two ($0.20/min)', 'Small ($0.003/min)', 'Three (not set up)', 'four']);
    assert.deepEqual(options.map((o) => !!o.disabled), [false, false, false, true, false]);
    assert.equal(a.doc.getElementById('provider-status').textContent, 'In use');
    assert.match(read('src/ui/settings/SettingsPanel.js'), /o\.textContent = pm\.label\(p\);/);
});

check('the report form asks in plain words and still sends the same kinds', () => {
    const kinds = makeDocument(shell()).getElementById('irm-type').children;
    assert.deepEqual(kinds.map((o) => o.getAttribute('value')), ['stt', 'tts', 'connection', 'canvas', 'slow', 'bug', 'feedback']);
    assert.deepEqual(kinds.map(words), ['It does not hear me', 'I cannot hear the voice', 'It does not connect or answer', 'A page looks wrong', 'It is slow', 'Something else', 'An idea or a wish']);
});

check('a report that did not go says so in plain words, and can be sent again', async () => {
    const page = shell();
    const form = page.slice(page.indexOf('<div id="issue-report-modal"'));
    const a = makeApp({
        html: form,
        pieces: (run) => {
            run(cut('        // ===== ISSUE REPORTER =====', '        // ===== AUTH MODULE ====='), 'report');
            run("window.noLine = () => Promise.reject(new TypeError('Failed to fetch'));", 'x');
        },
    });
    const r = a.w.IssueReporter;
    const said = () => a.doc.getElementById('irm-status').textContent;
    const reply = (status, body) => { a.other = (url) => (String(url).includes('/api/report-issue') ? Promise.resolve({ ok: status < 400, status, json: async () => { if (body === undefined) throw new SyntaxError("Unexpected token '<'"); return body; } }) : undefined); };
    r.open();
    await a.advance(100);
    a.doc.getElementById('irm-description').value = '';
    await r.submit();
    assert.equal(said(), 'Please write a few words about what happened.');
    a.doc.getElementById('irm-description').value = 'The list is empty.';
    const again = 'It could not be sent just now. Please try again.';
    const cases = [[502, undefined, again], [500, { ok: false, error: 'OSError: disk' }, again], [401, undefined, 'You are signed out. Sign in and try again.'], [400, { ok: false, error: 'description required' }, 'description required']];
    for (const [status, body, want] of cases) {
        reply(status, body);
        await r.submit();
        assert.equal(said(), want, String(status));
        assert.equal(a.doc.getElementById('irm-submit-btn').disabled, false, 'cannot be sent again');
    }
    a.other = (url) => (String(url).includes('/api/report-issue') ? a.w.noLine() : undefined);
    await r.submit();
    assert.equal(said(), 'It could not be sent: no connection. Please try again.');
    reply(200, { ok: true });
    await r.submit();
    assert.equal(said(), 'Sent. Thank you!');
    assert.equal(a.posts.pop().body.type, a.doc.getElementById('irm-type').value || 'bug');
});

// ── the key to hold ───────────────────────────────────────────────────────────────────────────────────────────
check('choosing a key can be given up on the same button: the next letter in the chat stays a letter', () => {
    const page = shell();
    const from = page.indexOf('<div class="ptt-hotkey-row">');
    const a = makeApp({
        html: page.slice(from, page.indexOf('<div class="settings-divider">', from)),
        pieces: (run) => run(cut('        window.PTTHotkey = {', '        window.PTTHotkey.init();'), 'key'),
    });
    const key = a.w.PTTHotkey;
    const set = a.doc.getElementById('ptt-hotkey-set');
    const state = () => [set.textContent, a.doc.getElementById('ptt-hotkey-label').textContent];
    key.init();
    assert.deepEqual(state(), ['Set', 'None']);
    key.capture();
    assert.deepEqual(state(), ['Cancel', 'Press a key']);
    key.capture();
    assert.deepEqual(state(), ['Set', 'None']);
    a.doc.fire('keydown', { key: 'h', code: 'KeyH', target: a.doc.getElementById('tp-text-input') });
    assert.deepEqual(state(), ['Set', 'None'], 'the letter became the key');
    key.capture();
    a.doc.fire('keydown', { key: 'F4', code: 'F4', target: a.doc.body });
    assert.deepEqual(state(), ['Change', 'F4']);
    assert.equal(a.doc.getElementById('ptt-hotkey-status').textContent, 'Hold F4 and speak');
});

check('a phone, which has no key to hold, does not offer it', () => {
    const drawer = makeDocument(shell()).getElementById('settings-drawer');
    assert.ok(drawer.querySelector('.settings-key').contains(drawer.querySelector('#ptt-hotkey-set')));
    assert.match(css(), /@media \(pointer: coarse\) and \(max-width: 500px\), \(pointer: coarse\) and \(max-height: 500px\) \{\s*\.settings-key, \.settings-key \+ \.settings-divider \{ display: none; \}/);
});

finish();

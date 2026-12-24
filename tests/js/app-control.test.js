// app-control.test.js: what the browser does with an `app_control` frame, and that it tells the truth about it.
//
//   node tests/js/app-control.test.js
//
// Runs the real src/core/appControl.js and PushChannel, and MusicModule.play() sliced out of src/app.js.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.join(__dirname, '..', '..');
const read = (f) => fs.readFileSync(path.join(ROOT, f), 'utf8');
const APP = read('src/app.js');

function load(file, names) {
    const ctx = { JSON, Math, console, setTimeout, clearTimeout, setInterval, clearInterval, Number, Promise, String };
    vm.createContext(ctx);
    vm.runInContext(read(file).replace(/^export\s+/gm, '') + '\n' + names.map((n) => `this.${n} = ${n};`).join(''), ctx);
    return ctx;
}
const { runAppControl } = load('src/core/appControl.js', ['runAppControl']);
const { PushChannel } = load('src/core/pushChannel.js', ['PushChannel']);

function world({ pages = {}, syncAdds = {}, opens = true, song = { ok: true, title: 'A Song' } } = {}) {
    const w = { log: [], src: '' };
    w.d = {
        canvas: {
            isVisible: false,
            showMenu() { w.src = 'https://x/pages/desktop.html?t=1'; this.isVisible = opens; },
            hide() { this.isVisible = false; },
        },
        canvasSrc: () => w.src,
        menu: {
            loadManifest: async () => { w.log.push('load'); },
            manifest: { pages },
            findPageByName() { throw new Error('the guessing search was used'); },
            showPage: async (f) => { w.log.push(`show ${f}`); w.src = `https://x/pages/${f}?t=1`; w.d.canvas.isVisible = opens; },
        },
        music: {
            isPlaying: false, panelState: 'closed', asked: [],
            async play(t) { this.asked.push(t); this.isPlaying = !!song.ok; return song; },
            stop() { this.isPlaying = false; },
            collapsePanel() { this.panelState = 'mini'; },
            expandPanel() { this.panelState = 'full'; },
        },
        syncPages: async () => { w.log.push('sync'); Object.assign(pages, syncAdds); },
    };
    return w;
}

const plain = (o) => JSON.parse(JSON.stringify(o));
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

test('a page opens, and only then is it said to be open', async () => {
    let w = world({ pages: { plan: { filename: 'plan.html', display_name: 'The Plan' } } });
    assert.deepStrictEqual(plain(await runAppControl('[CANVAS:plan]', w.d)), { ok: true, note: 'page "The Plan" is open', why: '' });
    assert.ok(!w.log.includes('sync'), 'a known page needs no folder scan');
    w = world({ pages: { plan: { filename: 'plan.html' } }, opens: false });
    assert.strictEqual((await runAppControl('[CANVAS:plan]', w.d)).ok, false);
});

test('a page made a moment ago is found, a missing one is not guessed', async () => {
    let w = world({ syncAdds: { fresh: { filename: 'fresh.html' } } });
    assert.strictEqual((await runAppControl('[CANVAS:fresh]', w.d)).ok, true);
    w = world();
    const r = await runAppControl('[CANVAS:nope]', w.d);
    assert.deepStrictEqual([r.ok, r.why], [false, 'there is no page with the id "nope"']);
    assert.ok(!w.log.some((l) => l.startsWith('show')), 'opened something anyway');
});

test('only the exact id: no near miss, no other case, nothing every object has', async () => {
    const w = world({ pages: { 'marketing-plan': { filename: 'marketing-plan.html' } } });
    for (const id of ['marketing', 'Marketing-Plan', 'marketing plan', 'constructor', '__proto__']) {
        assert.strictEqual((await runAppControl(`[CANVAS:${id}]`, w.d)).ok, false, id);
    }
    assert.ok(!w.log.some((l) => l.startsWith('show')));
    assert.strictEqual((await runAppControl('[CANVAS:marketing-plan.html]', w.d)).ok, true);
});

test('desktop and close', async () => {
    const w = world();
    assert.strictEqual((await runAppControl('[CANVAS_MENU]', w.d)).note, 'the desktop is open');
    assert.strictEqual((await runAppControl('[CANVAS_CLOSE]', w.d)).note, 'the page is closed');
    assert.strictEqual((await runAppControl('[CANVAS_MENU]', world({ opens: false }).d)).ok, false);
});

test('music says what plays, or why not', async () => {
    let w = world();
    assert.strictEqual((await runAppControl('[MUSIC_PLAY:A Song]', w.d)).note, 'playing "A Song"');
    await runAppControl('[MUSIC_NEXT]', w.d);
    assert.deepStrictEqual(w.d.music.asked, ['A Song', undefined]);
    assert.strictEqual((await runAppControl('[MUSIC_STOP]', w.d)).note, 'the music is off');
    assert.strictEqual((await runAppControl('[MUSIC_EXPAND]', w.d)).ok, false, 'the player is closed');
    w.d.music.panelState = 'full';
    assert.strictEqual((await runAppControl('[MUSIC_MINIMIZE]', w.d)).ok, true);
    w = world({ song: { ok: false, why: 'tap first' } });
    assert.strictEqual((await runAppControl('[MUSIC_PLAY]', w.d)).why, 'tap first');
    w = world({ song: undefined });
    w.d.music.play = async () => undefined;
    assert.strictEqual((await runAppControl('[MUSIC_PLAY]', w.d)).ok, false, 'no word about it is not success');
});

test('half done is told as half done; a throw is caught', async () => {
    const w = world({ song: { ok: false, why: 'tap first' } });
    assert.deepStrictEqual(plain(await runAppControl('[CANVAS_MENU][MUSIC_PLAY]', w.d)),
        { ok: false, note: 'the desktop is open', why: 'tap first' });
    w.d.music.play = async () => { throw new TypeError('x'); };
    assert.strictEqual((await runAppControl('[MUSIC_PLAY]', w.d)).why, 'MUSIC_PLAY failed (TypeError)');
});

test('nothing outside the list runs', async () => {
    const w = world();
    for (const t of ['[SUNO_GENERATE:x]', '[SESSION_RESET]', '[CANVAS_URL:https://e.com]', '[constructor]', '', 'words']) {
        assert.strictEqual((await runAppControl(t, w.d)).ok, false, t);
    }
    assert.deepStrictEqual(w.log, []);
});

test('the socket carries the frame in and the answer out, and a stale frame is known as stale', () => {
    let now = 1000000;
    const got = [];
    const ch = new PushChannel({ url: 'u', WebSocketImpl: class {}, onPush: (d) => got.push(d.type), now: () => now });
    const sent = [];
    const ws = { send: (s) => sent.push(JSON.parse(s)) };
    assert.strictEqual(ch.ack('p-1', { ok: true }), false, 'not connected');
    ch._stopped = false;
    ch.beforeConnect = null;
    ch.WebSocketImpl = function () { return ws; };
    return ch._connect().then(() => {
        ws.onopen();
        ws.onmessage({ data: JSON.stringify({ type: 'push_ready', ts: 700 }) });        // the server clock is 300 s behind
        ws.onmessage({ data: JSON.stringify({ type: 'app_control', id: 'p-1', ts: 700 }) });
        assert.deepStrictEqual(got, ['app_control']);
        assert.strictEqual(ch.isLate(700), false);
        now += 60000;                                                                 // the laptop slept a minute
        assert.strictEqual(ch.isLate(700), true);
        assert.strictEqual(ch.isLate(759), false);
        assert.strictEqual(ch.ack('p-1', { ok: true, note: 'n', type: 'x', id: 'y' }), true);
        assert.deepStrictEqual(sent.pop(), { ok: true, note: 'n', type: 'push_ack', id: 'p-1' });
        ch._stopReporting();
    });
});

// ---- the real play() ----
function slice(marker) {
    const at = APP.indexOf(marker);
    assert.ok(at >= 0, 'not in app.js: ' + marker);
    let depth = 0;
    for (let i = APP.indexOf(') {', at) + 2; i < APP.length; i++) {
        if (APP[i] === '{') depth++;
        else if (APP[i] === '}' && --depth === 0) return APP.slice(at, i + 1);
    }
    throw new Error('unbalanced');
}

function player(answer, playError) {
    const cls = { add() {}, remove() {} };
    const ctx = {
        console: { log() {}, error() {} }, URL, CONFIG: { serverUrl: 'https://x' },
        VisualizerModule: { enabled: false }, fetch: async () => ({ json: async () => answer }),
    };
    vm.createContext(ctx);
    return vm.runInContext(`({ _playId: 0, volume: 1, trackHistory: [], panelState: 'full', _clearExternalEmbed() {},
        _syncPlayButtons() {}, button: { classList: cls }, panel: { classList: cls }, trackName: {}, audio: a,
        ${['_backToOwnList() {', '_remember() {', '_tell(line, failed = true) {', '_showStopped() {',
            '_notStarted(song, error) {', 'async _askSignedIn(url, wanted = () => true) {',
            '_stillMaking(name) {', 'async play(trackName) {'].map(slice).join(', ')} })`, Object.assign(ctx, {
        cls, a: { pause() {}, play: async () => { if (playError) throw Object.assign(new Error('no'), { name: playError }); } },
    }));
}

test('play() reports the song, a missing song, and a browser that wants a tap first', async () => {
    const song = { track: { filename: 'a.mp3', title: 'A Song' }, url: '/a.mp3' };
    assert.deepStrictEqual(plain(await player(song).play('a')), { ok: true, title: 'A Song' });
    assert.match((await player({ action: 'error', response: 'x' }).play('zzz')).why, /no song "zzz"/);
    assert.match((await player(song, 'NotAllowedError').play()).why, /tapped/);
    assert.strictEqual((await player(song, 'AbortError').play()).ok, false);
});

test('app.js hands the frame to appControl once, never a stale one, and answers', () => {
    const at = APP.indexOf("case 'app_control':");
    const body = APP.slice(at, APP.indexOf('break;', at));
    assert.match(body, /isNewProactivePush\(data\.id\)/);
    assert.match(body, /!window\._pushChannel\?\.isLate\(data\.ts\)/);
    assert.match(slice('async _handleAppControl(data) {'), /_pushChannel\?\.ack\(data\.id, result\)/);
});

(async () => {
    let failed = 0;
    for (const [name, fn] of cases) {
        try { await fn(); console.log('ok   ' + name); } catch (e) { failed++; console.log(`FAIL ${name}\n     ${e.message}`); }
    }
    console.log(failed ? `${failed} FAILED` : `all ${cases.length} passed`);
    process.exit(failed ? 1 : 0);
})();

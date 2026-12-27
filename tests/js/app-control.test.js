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
const { PushChannel, PushWakeGuard } = load('src/core/pushChannel.js', ['PushChannel', 'PushWakeGuard']);

function world({ pages = {}, syncAdds = {}, opens = true, song = { ok: true, title: 'A Song' } } = {}) {
    const w = { log: [], src: '', touched: true };
    w.d = {
        canvas: {
            isVisible: false,
            showMenu() { w.src = 'https://x/pages/desktop.html?t=1'; this.isVisible = opens; },
            hide() { this.isVisible = false; },
        },
        canvasSrc: () => w.src,
        openUrl: (url) => { w.log.push(`url ${url}`); w.src = url; w.d.canvas.isVisible = opens; },
        touched: () => w.touched,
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
        inCall: () => !!w.call,
        reload: () => { w.log.push('reload'); },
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

const V = 'https://www.youtube.com/embed/aB3_-xYz012';

test('a YouTube video opens, and is said to be open only when it is', async () => {
    for (const tail of ['', '?autoplay=1', '?autoplay=1&mute=1']) {
        const w = world();
        assert.deepStrictEqual(plain(await runAppControl(`[CANVAS_URL:${V}${tail}]`, w.d)), { ok: true, note: 'the video is open', why: '' });
        assert.deepStrictEqual(w.log, [`url ${V}${tail}`]);
    }
    assert.strictEqual((await runAppControl(`[CANVAS_URL:${V}]`, world({ opens: false }).d)).why, 'the video did not open');
    const w = world();
    w.d.openUrl = () => { w.d.canvas.isVisible = true; };                             // the app refused the address
    assert.strictEqual((await runAppControl(`[CANVAS_URL:${V}]`, w.d)).ok, false);
});

test('on a screen nobody has touched, a video with sound is told as one that may wait', async () => {
    const w = world();
    w.touched = false;
    assert.match((await runAppControl(`[CANVAS_URL:${V}?autoplay=1]`, w.d)).note, /may wait for a tap/);
    for (const tail of ['', '?autoplay=1&mute=1']) assert.strictEqual((await runAppControl(`[CANVAS_URL:${V}${tail}]`, w.d)).note, 'the video is open');
});

test('no other address, no other form, nothing beside it', async () => {
    const bad = [
        'http://www.youtube.com/embed/aB3_-xYz012', 'https://youtube.com/embed/aB3_-xYz012', 'https://www.youtube.com/watch?v=aB3_-xYz012',
        'https://www.youtube.com.evil.example/embed/aB3_-xYz012', 'https://evil.example/https://www.youtube.com/embed/aB3_-xYz012',
        'https://user@www.youtube.com/embed/aB3_-xYz012', 'https://www.youtube.com:444/embed/aB3_-xYz012', 'https://www.youtube.com/embed/aB3_-xYz01',
        'https://www.youtube.com/embed/aB3_-xYz0123', 'https://www.youtube.com/embed/../redirect', V + '/', V + '#x', V + '?autoplay=0', V + '?mute=1',
        V + '?autoplay=1&mute=1&list=x', V + '?autoplay=1&loop=1', V + ' ', ' ' + V, V + '\n', V.toUpperCase(), 'javascript:alert(1)', '/pages/desktop.html', '',
    ].map((u) => `[CANVAS_URL:${u}]`);
    const tag = `[CANVAS_URL:${V}]`;
    for (const t of [...bad, '[CANVAS_URL]', tag + tag, tag + '[CANVAS_CLOSE]', '[CANVAS_MENU]' + tag, ' ' + tag, tag + '\n', 'look: ' + tag, tag.toLowerCase()]) {
        const w = world();
        assert.strictEqual((await runAppControl(t, w.d)).ok, false, JSON.stringify(t));
        assert.ok(!w.log.some((l) => l.startsWith('url')), 'opened: ' + JSON.stringify(t));
    }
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
        assert.strictEqual(ch.dropped('p-1-words', 'old'), true);
        assert.deepStrictEqual(sent.pop(), { type: 'push_drop', id: 'p-1-words', reason: 'old' });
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

test('closing the canvas ends a video, and leaves every other page where it is', () => {
    for (const [src, after] of [[V, 'about:blank'], [`${V}?autoplay=1`, 'about:blank'], ['https://x/pages/plan.html?t=1', 'https://x/pages/plan.html?t=1'],
        ['https://site.example/', 'https://site.example/']]) {
        const el = { classList: { remove() {} } };
        const ctx = { console: { log() {} }, document: { body: el, getElementById: () => el } };
        vm.createContext(ctx);
        const at = APP.indexOf('hide() {', APP.indexOf('window.CanvasControl = {'));
        const c = vm.runInContext(`({ ${slice(APP.slice(at, at + 160))} })`, ctx);
        Object.assign(c, { container: { style: {} }, iframe: { src }, isVisible: true });
        c.hide();
        assert.deepStrictEqual([c.isVisible, c.iframe.src], [false, after]);
    }
});

test('the window reloads when it is asked alone and nothing is running', async () => {
    const w = world();
    const r = await runAppControl('[RELOAD]', w.d);
    assert.strictEqual(r.ok, true);
    assert.match(r.note, /reloads now/);
    assert.deepStrictEqual(w.log, ['reload']);
});

test('never into a call, a song or a video, and never beside another tag', async () => {
    const no = async (text, change) => {
        const w = world();
        change?.(w);
        const r = await runAppControl(text, w.d);
        assert.strictEqual(r.ok, false, text);
        assert.ok(!w.log.includes('reload'), `reloaded all the same: ${text}`);
        return r.why;
    };
    assert.match(await no('[RELOAD]', (w) => { w.call = true; }), /call/);
    assert.match(await no('[RELOAD]', (w) => { w.d.music.isPlaying = true; }), /music/);
    assert.match(await no('[RELOAD]', (w) => { w.src = 'https://www.youtube.com/embed/aaaaaaaaaaa?autoplay=1'; w.d.canvas.isVisible = true; }), /video/);
    for (const host of ['www.youtube-nocookie.com', 'youtube.com']) {
        assert.match(await no('[RELOAD]', (w) => { w.src = `https://${host}/embed/aaaaaaaaaaa`; w.d.canvas.isVisible = true; }), /video/);
    }
    assert.match(await no('[MUSIC_STOP][RELOAD]'), /alone/);
    assert.match(await no('[RELOAD:now]'), /alone/);
    assert.match(await no('[RELOAD][RELOAD]'), /alone/);
    const w = world();                                    // a video that was closed again does not hold it up
    w.src = 'https://www.youtube.com/embed/aaaaaaaaaaa';
    assert.strictEqual((await runAppControl('[RELOAD]', w.d)).ok, true);
});

test('app.js sends the answer first and reloads after it, only when it was asked', () => {
    const handler = slice('async _handleAppControl(data) {');
    const ack = handler.indexOf('_pushChannel?.ack(data.id, result)');
    const go = handler.indexOf('if (reload) setTimeout(() => window.location.reload()');
    assert.ok(ack > 0 && go > ack);
    assert.strictEqual(handler.split('location.reload').length, 2);
    const line = handler.split('\n').find((l) => l.trim().startsWith('inCall: '));
    const busy = (ModeManager, PTTButton) => new Function('window', `return ({ ${line} }).inCall()`)({ ModeManager, PTTButton });
    const mm = (over, call = false) => ({ inCall: () => call, clawdbotMode: { stt: { isListening: false }, _startingSession: false, ...over } });
    assert.strictEqual(busy(undefined), false);
    assert.strictEqual(busy({ inCall: () => false }, { _holding: false, _standalone: null }), false);
    assert.strictEqual(busy({ inCall: () => false }, { _holding: true, _standalone: null }), true);     // somebody holds the talk button
    assert.strictEqual(busy({ inCall: () => false }, { _holding: false, _standalone: {} }), true);      // and its last words are still on their way
    assert.strictEqual(busy({ inCall: () => false }), false);                     // no voice mode built yet
    assert.strictEqual(busy(mm({})), false);
    assert.strictEqual(busy(mm({}, true)), true);
    assert.strictEqual(busy(mm({ stt: { isListening: true } })), true);           // listen mode is no call, a reload would end it
    assert.strictEqual(busy(mm({ _startingSession: true })), true);
});

test('app.js hands the frame to appControl once, never a stale one, and answers', () => {
    const at = APP.indexOf("case 'app_control':");
    const body = APP.slice(at, APP.indexOf('break;', at));
    assert.match(body, /isNewProactivePush\(data\.id\)/);
    assert.match(body, /!window\._pushChannel\?\.isLate\(data\.ts\)/);
    const handler = slice('async _handleAppControl(data) {');
    assert.match(handler, /_pushChannel\?\.ack\(data\.id, result\)/);
    assert.match(handler, /openUrl: \(url\) => openCanvasUrlTag\(/, 'the one handler for outside addresses');
    assert.match(handler, /touched: \(\) => navigator\.userActivation\?\.hasBeenActive === true/);
});

// ---- sleep and wake, with the real functions of app.js ----
const APP_FNS = ['function conversationOpen() {', 'function wakeModeOn() {', 'async function wakeUp() {', 'function goToSleep() {', 'function outsideVoice() {'];

// A window: the real ModeManager inCall/toggleVoice/endCall over a fake call, a fake detector and camera.
function app({ ear = true, call = false, face, camAuth = false, micFails = false } = {}) {
    const log = [];
    const el = { classList: { add() {}, remove() {} }, style: {} };
    const detector = {
        isListening: ear, isSupported: () => true,
        start() { log.push('wake word on'); this.isListening = true; return Promise.resolve(true); },
        stop() { log.push('wake word off'); this.isListening = false; },
    };
    const cm = {
        stt: { isListening: false }, _voiceActive: call, audioQueue: [], isPlaying: false,
        async startVoiceInput() {                                   // as the real one: active at once, the ear off, then the mic
            this._voiceActive = true;
            if (detector.isListening) detector.stop();
            log.push('microphone open');
            if (micFails) this._voiceActive = false;
        },
        stopVoiceInput() { log.push('call ended'); this._voiceActive = false; this.stt.isListening = false; },
    };
    const window = {
        wakeDetector: detector, PTTButton: { pttMode: false, _holding: false, _standalone: null },
        ModeSelector: { currentMode: 'normal', select() {} },
        _activeProfileData: { stt: { require_camera_auth: camAuth } },
        cameraModule: face === undefined ? null : {
            stream: {}, currentIdentity: face,
            identifyFace: async () => { log.push('face checked'); await window.during?.(); },
        },
    };
    const ctx = {
        window, console: { log() {} }, setTimeout: () => {},
        document: { getElementById: () => el },
        StatusModule: { update() {} }, FaceModule: { setMood() {} }, UIModule: { setCallButtonState() {} },
    };
    vm.createContext(ctx);
    const mm = vm.runInContext(`({ currentMode: 'supertonic', _showIdle() {}, _noSpeechHere: () => false, micProblem() {},
        ${['inCall() {', 'async toggleVoice() {', 'endCall() {'].map(slice).join(', ')} })`, ctx);
    mm.clawdbotMode = cm;
    window.ModeManager = ctx.ModeManager = mm;
    vm.runInContext(APP_FNS.map(slice).join('\n'), ctx);
    const run = (text, over = {}) => runAppControl(text, { voice: { ...ctx.outsideVoice(), ...over }, waitMs: 250 }).then(plain);
    return { log, detector, cm, window, ctx, mm, run, open: () => ctx.conversationOpen() };
}

const opened = (a) => a.log.includes('microphone open') || a.log.includes('wake word on');

test('WAKE out of wake-word mode opens the conversation, the same way a heard wake word does', async () => {
    const a = app();
    assert.deepStrictEqual(await a.run('[WAKE]'), { ok: true, note: 'awake, the conversation is open', why: '' });
    assert.ok(a.open());
    const b = app();
    await b.ctx.wakeUp();                                            // the heard word
    assert.deepStrictEqual(b.log, a.log);
    assert.match(APP, /wakeDetector\.onWakeWordDetected = \(\) => \{ wakeUp\(\); \};/);
    assert.match(APP, /voice: outsideVoice\(\),/);
});

test('WAKE never opens a microphone when wake-word mode is off', async () => {
    const a = app({ ear: false });
    const r = await a.run('[WAKE]');
    assert.deepStrictEqual(r, { ok: false, note: '', why: 'the app is not in listen mode, so the microphone stays off' });
    assert.ok(!opened(a) && !a.open(), a.log.join());
    a.cm._pushWake = { paused: true };                              // paused for a pushed voice: not listening now, so no
    assert.match((await a.run('[WAKE]')).why, /speaking just now/);
    assert.ok(!opened(a));
});

test('WAKE: nothing opens with push-to-talk, and an open conversation is left open', async () => {
    for (const held of [{ pttMode: true }, { _holding: true }, { _standalone: {} }]) {
        const a = app();
        Object.assign(a.window.PTTButton, held);
        assert.match((await a.run('[WAKE]')).why, /push-to-talk/);
        assert.ok(!opened(a));
    }
    const a = app({ ear: false, call: true });
    assert.strictEqual((await a.run('[WAKE]')).note, 'already awake');
    assert.ok(a.open() && !a.log.length, 'it hung up or did something: ' + a.log.join());
});

test('WAKE runs the camera check, and an unknown face keeps it asleep', async () => {
    let a = app({ camAuth: true, face: { name: 'unknown', confidence: 90 } });
    assert.match((await a.run('[WAKE]')).why, /camera/);
    assert.deepStrictEqual(a.log, ['face checked']);
    a = app({ camAuth: true, face: { name: 'somebody', confidence: 80 } });
    assert.strictEqual((await a.run('[WAKE]')).ok, true);
    assert.deepStrictEqual(a.log, ['face checked', 'wake word off', 'microphone open']);
});

test('what changes during the camera check counts: switched off stays off, an open call is not hung up', async () => {
    let a = app({ face: { name: 'somebody', confidence: 80 } });
    a.window.during = () => a.detector.stop();
    assert.match((await a.run('[WAKE]')).why, /switched off meanwhile/);
    assert.ok(!opened(a) && !a.open());
    a = app({ face: { name: 'somebody', confidence: 80 } });
    a.window.during = () => { a.cm._voiceActive = true; };
    assert.strictEqual((await a.run('[WAKE]')).ok, true);
    assert.ok(a.open() && !a.log.includes('call ended'), a.log.join());
    a = app({ face: { name: 'somebody', confidence: 80 } });        // the word heard and [WAKE] at once
    await Promise.all([a.ctx.wakeUp(), a.run('[WAKE]')]);
    assert.ok(a.open() && !a.log.includes('call ended'), a.log.join());
    assert.strictEqual(a.log.filter((l) => l === 'microphone open').length, 1);
});

test('a call that began during the camera check is reported as open, also when the face is unknown', async () => {
    const a = app({ camAuth: true, face: { name: 'unknown', confidence: 90 } });
    a.window.during = () => { a.cm._voiceActive = true; };
    assert.deepStrictEqual(await a.run('[WAKE]'), { ok: true, note: 'awake, the conversation is open', why: '' });
    assert.ok(a.open() && !a.log.includes('call ended'), a.log.join());
});

test('SLEEP does not say asleep while the wake word is still waiting for the microphone', async () => {
    const a = app({ ear: false, call: true });
    a.detector.start = () => { a.detector.isListening = true; return new Promise(() => {}); };
    const r = await a.run('[SLEEP]');
    assert.strictEqual(r.ok, false);
    assert.match(r.why, /conversation ended, but the wake word has not started yet/);
    assert.ok(!a.open());
});

test('push-to-talk switched on during the camera check keeps the microphone off', async () => {
    for (const held of [{ pttMode: true }, { _holding: true }, { _standalone: {} }]) {
        const a = app({ face: { name: 'somebody', confidence: 80 } });
        a.window.during = () => { Object.assign(a.window.PTTButton, held); };
        const r = await a.run('[WAKE]');
        assert.strictEqual(r.ok, false);
        assert.match(r.why, /push-to-talk/);
        assert.ok(!opened(a) && !a.open(), a.log.join());
        const b = app({ face: { name: 'somebody', confidence: 80 } });
        b.window.during = () => { Object.assign(b.window.PTTButton, held); };
        await b.ctx.wakeUp();                                        // the heard word
        assert.ok(!opened(b) && !b.open(), b.log.join());
    }
});

test('SLEEP waits for an answer that is on its way, or a question that still waits', async () => {
    for (const state of [{ _fetchAbortController: {} }, { _sending: true }, { _afterRun: [{}] }, { _heldSpeech: ['x'] }]) {
        const a = app({ ear: false, call: true });
        Object.assign(a.cm, state);
        const r = await a.run('[SLEEP]');
        assert.strictEqual(r.ok, true);
        assert.match(r.note, /answer is on its way/);
        assert.ok(a.open() && !a.log.length, 'the call ended: ' + a.log.join());
        assert.strictEqual(a.window._sleepAfterResponse, true);
    }
});

test('an answer without a voice still ends in sleep, once nothing is waiting', () => {
    const at = APP.indexOf('Safety net: restarting STT (no audio played)');
    const from = APP.lastIndexOf('setTimeout(() => {', at) + 'setTimeout('.length;
    const body = APP.slice(from, APP.indexOf('}, 2000);', at) + 1);
    const end = (sleep, over = {}) => {
        const log = [];
        const cm = { _voiceActive: true, stt: { resume: () => log.push('microphone') }, _soundsFor: () => 0,
            callbacks: { onListening() {} }, ...over };
        vm.runInNewContext(`(function () { return ${body}; })`, { window: { _sleepAfterResponse: sleep },
            console: { log() {} }, clearTimeout() {}, goToSleep: () => log.push('sleep') }).call(cm)();
        return log.join();
    };
    assert.strictEqual(end(true), 'sleep');
    assert.strictEqual(end(false), 'microphone');
    assert.strictEqual(end(true, { _afterRun: [{}] }), 'microphone');
    assert.strictEqual(end(true, { _fetchAbortController: {} }), '');    // a newer turn: its own end decides
});

test('WAKE says what happened, not what was asked', async () => {
    assert.strictEqual((await app({ micFails: true }).run('[WAKE]')).why, 'the conversation did not open');
    const a = app();
    a.cm.startVoiceInput = () => new Promise(() => {});              // never finishes
    assert.match((await a.run('[WAKE]')).why, /not open yet/);
});

test('SLEEP ends the conversation and starts the wake word, once', async () => {
    const a = app({ ear: false, call: true });
    assert.deepStrictEqual(await a.run('[SLEEP]'), { ok: true, note: 'asleep, the conversation ended and the app waits for the wake word', why: '' });
    assert.deepStrictEqual(a.log, ['call ended', 'wake word on']);
    assert.strictEqual((await a.run('[SLEEP]')).note, 'already asleep');
    assert.strictEqual(a.log.length, 2);
});

test('SLEEP never starts the wake word without a conversation, and does nothing under push-to-talk', async () => {
    let a = app({ ear: false });
    const r = await a.run('[SLEEP]');
    assert.ok(!r.ok && /microphone stays off/.test(r.why), r.why);
    assert.deepStrictEqual(a.log, []);
    a = app({ ear: false, call: true });
    a.window.PTTButton.pttMode = true;
    assert.match((await a.run('[SLEEP]')).why, /push-to-talk/);
    assert.deepStrictEqual(a.log, []);
    a = app({ call: true });
    a.mm.currentMode = 'hume';
    a.mm.humeAdapter = { isConnected: true };
    assert.strictEqual((await a.run('[SLEEP]')).ok, false);
    assert.deepStrictEqual(a.log, []);
});

test('SLEEP does not cut a voice: it is left to the path that runs after the audio', async () => {
    const a = app({ ear: false, call: true });
    a.cm.isPlaying = true;
    const r = await a.run('[SLEEP]');
    assert.ok(r.ok && /when the voice has finished/.test(r.note), r.note);
    assert.deepStrictEqual(a.log, []);
    assert.strictEqual(a.window._sleepAfterResponse, true);
    assert.match(APP, /setTimeout\(goToSleep, 600\);/, 'the reply path uses the same function');
    assert.match(slice('stopVoiceInput() {'), /window\._sleepAfterResponse = false;/, 'a hang-up takes the waiting sleep with it');
});

test('words that come after SLEEP are spoken with the wake word paused, and it comes back', async () => {
    const a = app({ call: true, ear: false });
    await a.run('[SLEEP]');
    const guard = new PushWakeGuard({ getDetector: () => a.detector, inCall: a.open, setTimer: () => 1, clearTimer: () => {} });
    assert.strictEqual(guard.pause(), true);
    assert.strictEqual(a.detector.isListening, false, 'the voice would be heard');
    guard.resume();
    assert.ok(a.detector.isListening && !a.open());
});

(async () => {
    let failed = 0;
    for (const [name, fn] of cases) {
        try { await fn(); console.log('ok   ' + name); } catch (e) { failed++; console.log(`FAIL ${name}\n     ${e.message}`); }
    }
    console.log(failed ? `${failed} FAILED` : `all ${cases.length} passed`);
    process.exit(failed ? 1 : 0);
})();

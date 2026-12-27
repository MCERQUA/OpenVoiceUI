// music-player.test.js — what the player plays, and what it says when it cannot.
//
//   node --test tests/js/music-player.test.js
//
// Runs the real MusicModule sliced out of src/app.js, with a fake server, page and audio element.
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const APP = fs.readFileSync(path.join(__dirname, '..', '..', 'src', 'app.js'), 'utf8');
function between(from, to) {
    const a = APP.indexOf(from);
    const b = APP.indexOf(to, a + from.length);
    assert.ok(a >= 0 && b > a, `not in app.js: ${from} .. ${to}`);
    return APP.slice(a, b);
}
const MODULE = between('const MusicModule = {', '// ===== SUNO AI SONG GENERATION MODULE =====');
const tick = () => new Promise((r) => setImmediate(r));
const error = (name) => Object.assign(new Error(name), { name });

function classes() {
    const set = new Set();
    return { set, add: (...c) => c.forEach((x) => set.add(x)), remove: (...c) => c.forEach((x) => set.delete(x)) };
}

function element() {
    return { classList: classes(), style: {}, dataset: {}, textContent: '', offsetHeight: 0, addEventListener() {},
        querySelector: () => null, querySelectorAll: () => [], appendChild() {}, options: [] };
}

// An audio element as far as the player uses it. `fail` makes play() reject.
function audio(world) {
    const listeners = {};
    let src = '';
    return {
        paused: true, volume: 1, currentTime: 0,
        get src() { return src; },
        set src(v) { src = String(v); this.paused = true; },
        getAttribute: () => src || null,
        removeAttribute() { src = ''; },
        error: null, loads: 0,
        load() { this.error = null; this.loads++; },
        pause() { if (!this.paused) { this.paused = true; this.fire('pause'); } },
        play() {
            if (!src) return Promise.reject(error('NotSupportedError'));
            const why = world.fail;
            if (why === 'NotAllowedError') return Promise.reject(error(why));
            if (why) {
                this.paused = false;            // and a failure does not set it back
                return Promise.resolve().then(() => {
                    this.error = { code: 4 };
                    this.fire('error');
                    throw error(why);
                });
            }
            this.paused = false;
            this.fire('play');
            return Promise.resolve();
        },
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
        fire(type) { (listeners[type] || []).forEach((fn) => fn()); },
    };
}

// songs: list name (as the page sends it) -> song titles in it. A named song is found in any list.
function player(songs = { generated: ['alpha', 'beta'] }) {
    const world = { asked: [], shown: [], told: [], fail: '', answer: null, jobs: new Map() };
    const byId = {};
    const answer = (q) => {
        const list = songs[q.playlist === 'music' ? 'library' : q.playlist] || [];
        const all = Object.values(songs).flat();
        if (q.playlist === 'spotify') return { action: 'error', response: 'No music files!' };     // as the server does
        const name = q.track ? all.find((s) => s === q.track) : list[0];
        if (!name) return { action: 'error', response: 'no' };
        return { action: 'play', track: { filename: `${name}.mp3`, title: name }, url: `/m/${name}.mp3`, playlist: q.playlist };
    };
    const ctx = vm.createContext({
        console: { log() {}, warn() {}, error() {} }, URL, setImmediate, encodeURIComponent,
        setTimeout, requestAnimationFrame: () => 1, cancelAnimationFrame() {},
        CONFIG: { serverUrl: 'https://x' }, location: { href: 'https://x/' }, navigator: { userAgent: 'node' },
        document: {
            getElementById: (id) => (byId[id] ||= element()),
            querySelectorAll: () => [], querySelector: () => null, createElement: () => element(),
            body: { appendChild() {} },
        },
        fetch: async (url) => {
            const u = new URL(String(url), 'https://x/');
            const q = Object.fromEntries(u.searchParams);
            if (u.host !== 'x') return { ok: false, json: async () => ({}) };
            if (q.action !== 'play' || q.preview) return { ok: true, json: async () => ({ tracks: [] }) };
            world.asked.push(q);
            const data = (world.answer || answer)(q);
            return { ok: true, json: async () => data };
        },
        VisualizerModule: { enabled: false, stopAnimation() {}, startAnimation() {} },
        UIModule: { showError: (m) => world.shown.push(m) },
        TranscriptPanel: { addMessage: (role, m) => world.told.push(m) },
        ActionConsole: { addEntry() {} },
        runCharacterTags() {},
        SunoModule: { jobs: { jobs: world.jobs } },
    });
    const p = vm.runInContext(`${MODULE}\nMusicModule`, ctx);
    p.audio1 = audio(world);
    p.audio2 = audio(world);
    p.audio = p.audio1;
    p.metadata = [];
    p.loadMetadata = async () => {};
    p._initSongManagerReal = p._initSongManager;
    p._initSongManager = () => {};
    const initSongManager = p._initSongManagerReal;
    p.init();
    Object.assign(world, { initSongManager, p, ctx, last: () => world.asked[world.asked.length - 1], button: () => byId['play-pause-btn'].textContent });
    return world;
}
const PLAY = '\u25B6';
const PAUSE = '\u23F8';

// ---- a session cookie that ran out ----

// The first `times` play requests are answered 401, as the server does once the cookie is old.
function cookieRanOut(w, times) {
    const real = w.ctx.fetch;
    const seen = { asked: 0, renewed: 0 };
    w.ctx.AuthModule = { refreshSessionCookie: async () => { seen.renewed++; return 'token'; } };
    w.ctx.fetch = async (url) => {
        if (!String(url).includes('action=play') || ++seen.asked > times) return real(url);
        return { ok: false, status: 401, json: async () => ({ error: 'Unauthorized' }) };
    };
    return seen;
}

test('a play request answered 401 renews the sign-in once and plays', async () => {
    const w = player();
    const seen = cookieRanOut(w, 1);
    assert.strictEqual((await w.p.play('alpha')).ok, true);
    assert.deepStrictEqual([seen.asked, seen.renewed, w.shown.length, w.p.audio.paused], [2, 1, 0, false]);
});

test('answered 401 twice: said once, and no third request', async () => {
    const w = player();
    const seen = cookieRanOut(w, 9);
    assert.strictEqual((await w.p.play('alpha')).ok, false);
    assert.deepStrictEqual([seen.asked, seen.renewed, w.shown.length, w.p.isPlaying], [2, 1, 1, false]);
    assert.match(w.shown[0], /sign-in has run out/);
});

test('a "stop" while the sign-in is renewed: the song is not asked for again', async () => {
    const w = player();
    const seen = cookieRanOut(w, 1);
    w.ctx.AuthModule.refreshSessionCookie = async () => { w.p.pause(); return 'token'; };
    assert.strictEqual((await w.p.play('alpha')).ok, false);
    assert.deepStrictEqual([seen.asked, w.p.audio.paused], [1, true]);
});

test('the song that follows an ended one gets the same second try, and only one song starts', async () => {
    const w = player();
    const seen = cookieRanOut(w, 1);
    w.ctx.window = { musicPlayer: w.p };
    const ended = between('onTrackEnded() {', '_updateCanvasSize() {').trim().replace(/,$/, '');
    vm.runInContext(`({ autoplayEnabled: true, ${ended} })`, w.ctx).onTrackEnded();
    for (let i = 0; i < 9; i++) await tick();
    assert.deepStrictEqual([seen.asked, w.asked.length, w.p.audio.paused], [2, 1, false]);
});

test('the song tool gets the same second try', async () => {
    const w = player();
    const seen = cookieRanOut(w, 1);
    w.ctx.window = { musicPlayer: w.p };
    w.ctx.setTimeout = () => 0;
    const tool = between('async handleSongTool(toolName, filename) {', 'async handleDJClipTool(').trim();
    const result = await vm.runInContext(`({ ${tool} })`, w.ctx).handleSongTool('song', 'alpha');
    assert.deepStrictEqual([result.success, seen.asked, seen.renewed], [true, 2, 1]);
});

// ---- another service, then an own song ----

for (const [name, leave] of [
    ['Spotify', (p) => p.playSpotify('Elsewhere', 'Someone')],
    ['SoundCloud', (p) => p.playSoundCloud('https://sc.example/t')],
    ['Bandcamp', (p) => p.playBandcamp('https://bc.example/t')],
]) {
    for (const [list, songs] of [['generated', { generated: ['alpha'], library: [] }], ['music', { generated: ['alpha'], library: ['lib'] }]]) {
        test(`after ${name} an own song and "next" play, from the list that was open (${list})`, async () => {
            const w = player(songs);
            w.p.currentPlaylist = list;
            await leave(w.p);
            assert.strictEqual((await w.p.play('alpha')).ok, true);
            assert.strictEqual(w.last().playlist, list);
            assert.strictEqual((await w.p.next()).ok, true);
            assert.strictEqual(w.last().playlist, list);
            assert.strictEqual(w.p.panel.classList.set.has('spotify-mode'), false);
        });
    }
}

test('"previous" after Spotify does not ask for the Spotify title', async () => {
    const w = player();
    await w.p.play('alpha');
    await w.p.playSpotify('Elsewhere');
    await w.p.play('beta');
    assert.deepStrictEqual(Array.from(w.p.trackHistory), []);
});

test('the play button never resumes the old song under a Spotify title', async () => {
    const w = player();
    await w.p.play('alpha');
    await w.p.playSpotify('Elsewhere');
    w.p.togglePlay();                                          // "pause": nothing may start
    assert.strictEqual(w.p.audio.paused, true);
    assert.strictEqual(w.button(), PLAY);
    w.p.togglePlay();                                          // "play": an own song, named as such
    await tick(); await tick();
    assert.strictEqual(w.p.trackName.textContent, 'alpha');
    assert.strictEqual(w.asked.length, 2);
});

test('the popup can play a song after Spotify, and "next" goes on', async () => {
    const w = player({ generated: ['alpha'], library: [] });
    await w.p.playSpotify('Elsewhere');
    await w.p.playSong({ filename: 'alpha.mp3', title: 'alpha', url: '/m/alpha.mp3', source: 'generated' });
    assert.strictEqual(w.p.currentPlaylist, 'generated');
});

// ---- two commands close together ----

// The first answer is held back until `release()`, like a slow line.
function slowFirst(w) {
    const real = w.ctx.fetch;
    let release;
    const held = new Promise((r) => { release = r; });
    let first = true;
    w.ctx.fetch = async (url) => {
        const res = await real(url);
        if (!first) return res;
        first = false;
        return { ok: true, json: async () => { const d = await res.json(); await held; return d; } };
    };
    return () => release();
}

test('the older of two quick commands never takes over', async () => {
    const w = player();
    const release = slowFirst(w);
    const older = w.p.play('alpha');
    await tick();                                              // its answer is being read
    assert.strictEqual((await w.p.play('beta')).ok, true);
    release();
    assert.strictEqual((await older).ok, false);
    assert.match(w.p.audio.src, /beta/);
    assert.strictEqual(w.p.trackName.textContent, 'beta');
    assert.deepStrictEqual(w.shown, []);
});

test('an older song that was only starting stays silent when the newer one is not found', async () => {
    const w = player();
    let started;
    const real = w.p.audio.play.bind(w.p.audio);
    w.p.audio.play = () => real().then(() => new Promise((r) => { started = r; }));
    const older = w.p.play('alpha');
    await tick(); await tick();
    assert.strictEqual((await w.p.play('zzz')).ok, false);
    started();
    assert.strictEqual((await older).ok, false);
    assert.strictEqual(w.p.audio.paused, true);
    assert.strictEqual(w.button(), PLAY);
});

test('a song that is not found after Spotify does not leave "playing" on screen', async () => {
    const w = player();
    await w.p.playSpotify('Elsewhere');
    await w.p.play('zzz');
    assert.strictEqual(w.p.isPlaying, false);
    assert.strictEqual(w.button(), PLAY);
});

for (const [name, command] of [
    ['stop', (p) => p.stop()],
    ['pause', (p) => p.pause()],
    ['the pause button', (p) => { p.audio.paused = false; p.togglePlay(); }],
    ['Spotify', (p) => p.playSpotify('Elsewhere')],
    ['SoundCloud', (p) => p.playSoundCloud('https://sc.example/t')],
]) {
    test(`a song still on its way does not start after ${name}`, async () => {
        const w = player();
        const release = slowFirst(w);
        const older = w.p.play('alpha');
        await tick();
        await command(w.p);
        release();
        assert.strictEqual((await older).ok, false);
        assert.strictEqual(w.p.audio.getAttribute('src'), null);
    });
}

test('a slow SoundCloud lookup does not take over from a song asked for later', async () => {
    const w = player();
    const real = w.ctx.fetch;
    let release;
    const held = new Promise((r) => { release = r; });
    w.ctx.fetch = async (url) => (String(url).includes('soundcloud.com') ? held.then(() => ({ ok: false })) : real(url));
    const sc = w.p.playSoundCloud('https://sc.example/t');
    await w.p.play('alpha');
    release();
    await sc;
    assert.strictEqual(w.p.trackName.textContent, 'alpha');
    assert.strictEqual(w.p.panel.classList.set.has('external-mode'), false);
});

// ---- the tags in what the agent says, run by the one handler against the real player ----

function speaking(songs) {
    const w = player(songs);
    w.ctx.window = { musicPlayer: w.p };
    w.ctx.AgentActivityChip = { handleTag() {} };
    const tags = between('function runMusicTags(', '// [BROWSE:url] and [BROWSE_ACTION:{...}]');
    const run = vm.runInContext(`${tags}\nrunMusicTags`, w.ctx);
    const processed = new Set();
    w.say = async (text) => { run(text, { processed, announce: true }); for (let i = 0; i < 6; i++) await tick(); };
    w.heard = () => (w.p.currentPlaylist === 'spotify' ? 'Spotify' : w.p.audio.paused ? '' : w.p.currentTrack);
    return w;
}

for (const [text, heard] of [
    ['[MUSIC_STOP] new one [MUSIC_PLAY:alpha]', 'alpha.mp3'],
    ['[MUSIC_PLAY:alpha] enough [MUSIC_STOP]', ''],
    ['[SPOTIFY:Elsewhere|Someone] no, mine [MUSIC_PLAY:beta]', 'beta.mp3'],
    ['[MUSIC_PLAY:beta] rather [SPOTIFY:Elsewhere]', 'Spotify'],
    ['[music_play:alpha]', 'alpha.mp3'],
]) {
    test(`the order of the text decides: ${text}`, async () => {
        const w = speaking();
        await w.say(text);
        assert.strictEqual(w.heard(), heard);
    });
}

test('in a reply that grows, the later pair wins and nothing runs twice', async () => {
    const w = speaking();
    const first = 'Here. [MUSIC_PLAY:alpha]';
    await w.say(first);
    await w.say(first);
    assert.strictEqual(w.asked.length, 1);
    await w.say(`${first} Or this one [MUSIC_STOP] [MUSIC_PLAY:beta]`);
    assert.strictEqual(w.heard(), 'beta.mp3');
    assert.strictEqual(w.asked.length, 2);
    await w.say(`${first} Or this one [MUSIC_STOP] [MUSIC_PLAY:beta] back again [MUSIC_PLAY:alpha]`);
    assert.strictEqual(w.heard(), 'alpha.mp3');
});

test('a tag written twice in a row runs once', async () => {
    const w = speaking();
    await w.say('[MUSIC_PLAY:alpha] [MUSIC_PLAY:alpha]');
    assert.strictEqual(w.asked.length, 1);
});

test('both reply paths use that handler', () => {
    assert.match(APP, /runMusicTags\(text, \{ processed: musicDone, guard: _tag, announce: true \}\);/);
    assert.match(between('async _processCommandTags(text) {', '// [SUNO_GENERATE:prompt]'), /\n\s*runMusicTags\(text\);/);
});

// ---- a message sent later ("play it") ----

function socket() {
    const ran = [];
    let late = false;
    const seen = () => { const ids = new Set(); return (id) => !ids.has(id) && !!ids.add(id); };
    const body = between("case 'proactive_message':", "case 'app_control':").replace("case 'proactive_message':", '');
    const handle = new Function('data', 'isNewProactivePush', 'isNewMusicPush', 'window', 'runMusicTags',
        `switch (1) { case 1: ${body} }`);
    const words = seen();
    const music = seen();
    const window = { _pushChannel: { ack() {}, isLate: (ts, maxS) => { assert.strictEqual(maxS, 180); return late; } } };
    const self = { _handleProactiveMessage() {} };
    return {
        ran,
        set late(v) { late = v; },
        take: (data) => handle.call(self, data, words, music, window, (text) => ran.push(text)),
    };
}

test('a pushed [MUSIC_PLAY] runs once, in the marked window only', () => {
    const w = socket();
    w.take({ id: 'a', text: '[MUSIC_PLAY:x]' });                       // another window: not marked
    assert.deepStrictEqual(w.ran, []);
    w.take({ id: 'a', text: '[MUSIC_PLAY:x]', music: true });          // the marked copy came second
    w.take({ id: 'a', text: '[MUSIC_PLAY:x]', music: true });
    assert.deepStrictEqual(w.ran, ['[MUSIC_PLAY:x]']);
    w.late = true;                                                     // the laptop was asleep
    w.take({ id: 'b', text: '[MUSIC_PLAY:x]', music: true });
    assert.strictEqual(w.ran.length, 1);
});

test('a window told to be quiet stops, and runs none of the tags', () => {
    const w = socket();
    w.take({ id: 'q', text: '[MUSIC_PLAY:x]', quiet: true });
    w.take({ id: 'q', text: '[MUSIC_PLAY:x]', quiet: true });
    assert.deepStrictEqual(w.ran, ['[MUSIC_STOP]']);
});

test('the server hears at once when the player starts or stops', async () => {
    const w = player();
    const said = [];
    w.ctx.window = { _pushChannel: { reportVisibility: () => said.push(w.p.isPlaying) } };
    await w.p.play('alpha');
    assert.strictEqual(said[said.length - 1], true);
    w.p.stop();
    assert.strictEqual(said[said.length - 1], false);
});

// ---- what this window tells the server about "playing" ----

function reporting() {
    const w = player();
    const said = [];
    w.ctx.window = { _pushChannel: { reportVisibility: () => said.push(w.p.isAudible()) } };
    w.said = () => said[said.length - 1];
    return w;
}

test('a song paused from the lock screen is not "playing", and that is reported', async () => {
    const w = reporting();
    await w.p.play('alpha');
    assert.strictEqual(w.p.isAudible(), true);
    w.p.audio.pause();                                       // no button was pressed
    assert.strictEqual(w.p.isAudible(), false);
    assert.strictEqual(w.said(), false);
    await w.p.audio.play();
    assert.strictEqual(w.said(), true);
});

test('closing the embed box ends "playing"; it leaves an own song alone', async () => {
    const w = reporting();
    await w.p.playSoundCloud('https://sc.example/t');
    assert.strictEqual(w.p.isAudible(), true);
    w.p._closeEmbed();
    assert.strictEqual(w.p.isAudible(), false);
    assert.strictEqual(w.said(), false);
    assert.strictEqual(w.button(), PLAY);
    await w.p.play('alpha');
    w.p._closeEmbed();
    assert.strictEqual(w.p.isAudible(), true);
    assert.match(APP, /closeBtn\.addEventListener\('click', \(\) => this\._closeEmbed\(\)\);/);
});

// ---- an answer in two parts ----

// The streamed reply's own tag pass and its own "part two begins" lines, around the real player.
function twoParts() {
    const w = speaking();
    let release;
    const held = new Promise((r) => { release = r; });
    const real = w.ctx.fetch;
    w.ctx.fetch = async (url, opts) => (String(url).includes('canvas/manifest') ? held : real(url, opts));
    Object.assign(w.ctx, { CanvasControl: { showPage() {} }, normalizeActionTags: (t) => t });
    const pass = between('const checkCanvasInStream = async (text) => {', '// [MUSIC_MINIMIZE]');
    const reset = between('// Reset streaming state for sub-agent result phase', 'continue;');
    const turn = vm.runInContext(`(() => {
        let canvasCommandsProcessed = new Set();
        let streamingText, streamingMsgEl, firstDeltaReceived;
        ${pass} };
        return { pass: checkCanvasInStream, partTwo() { ${reset} } };
    })()`, w.ctx);
    const settle = async () => { for (let i = 0; i < 6; i++) await tick(); };
    return { w, turn, release, settle };
}

test('part two may stop and start the same song again', async () => {
    const { w, turn, settle } = twoParts();
    await turn.pass('[MUSIC_PLAY:alpha]');
    await settle();
    turn.partTwo();
    await turn.pass('[MUSIC_STOP] [MUSIC_PLAY:alpha]');
    await settle();
    assert.strictEqual(w.heard(), 'alpha.mp3');
    assert.strictEqual(w.asked.length, 2);
});

test('a pass of part one that was still waiting does not start its song again', async () => {
    const { w, turn, release, settle } = twoParts();
    const part = '[CANVAS:report] [MUSIC_PLAY:alpha]';
    const waiting = turn.pass(part);          // held up by the page list
    await turn.pass(part);                    // a later piece of text runs the song
    await settle();
    turn.partTwo();
    await turn.pass('[MUSIC_STOP]');
    release();
    await waiting;
    await settle();
    assert.strictEqual(w.heard(), '');
});

// ---- the Songs popup: tap, another service, tap again ----

const POPUP = fs.readFileSync(path.join(__dirname, '..', '..', 'src', 'ui', 'SongManager.js'), 'utf8');
function cutOut(from, to) {
    const a = POPUP.indexOf(from);
    const b = POPUP.indexOf(to, a);
    assert.ok(a >= 0 && b > a, `not in SongManager.js: ${from}`);
    return POPUP.slice(a, b);
}

// The popup's own tap handling on top of the hooks the player gives it.
function popup(w) {
    let hooks;
    w.ctx.createSongManager = (h) => { hooks = h; return { refreshPlaylists() {} }; };
    w.p._initSongManager = w.initSongManager;
    w.p._initSongManager();
    const ctx = vm.createContext({ hooks, URL, location: { href: 'https://x/' }, say: () => {}, syncPlaying: () => {}, Promise });
    return vm.runInContext(`${cutOut('const pathOf = ', '/**')}
        ${cutOut('const isCurrent = (song) => {', 'function syncPlaying() {')}
        toggleListen`, ctx);
}

const SONG = (name) => ({ filename: `${name}.mp3`, title: name, url: `/m/${name}.mp3`, source: 'generated' });

for (const [name, leave] of [
    ['Spotify', (p) => p.playSpotify('Elsewhere')],
    ['SoundCloud', (p) => p.playSoundCloud('https://sc.example/t')],
]) {
    test(`popup: tap a song, ${name}, tap it again: that song plays`, async () => {
        const w = player();
        const tap = popup(w);
        tap(SONG('beta'));
        await tick();
        await leave(w.p);
        tap(SONG('beta'));
        await tick(); await tick();
        assert.strictEqual(w.p.audio.paused, false);
        assert.strictEqual(w.p.trackName.textContent, 'beta');
        assert.match(w.p.audio.src, /beta/);
        assert.strictEqual(w.asked.length, 0);                         // nothing was picked at random
    });
}

// ---- after a failure ----

test('"previous" does not go back to a file that could not be read', async () => {
    const w = player({ generated: ['alpha', 'beta', 'gone'] });
    await w.p.play('alpha');
    w.fail = 'NotSupportedError';
    await w.p.play('gone');
    w.fail = '';
    await w.p.play('beta');
    w.p.prev();
    await tick(); await tick();
    assert.strictEqual(w.last().track, 'alpha.mp3');
});

test('a song the browser only held back is still "previous"', async () => {
    const w = player({ generated: ['alpha', 'beta'] });
    w.fail = 'NotAllowedError';
    await w.p.play('alpha');
    w.fail = '';
    await w.p.play('beta');
    assert.deepStrictEqual(Array.from(w.p.trackHistory), ['alpha.mp3']);
});

test('a dropped line is not called a missing file, and play starts it again', async () => {
    const w = player();
    await w.p.play('alpha');
    w.p.audio.error = { code: 2 };
    w.p.audio.fire('error');
    assert.match(w.shown[0], /connection dropped/);
    assert.doesNotMatch(w.shown[0], /missing/);
    assert.strictEqual(w.p.audio.paused, true);
    w.p.togglePlay();                                          // one tap
    assert.strictEqual(w.p.audio.loads, 1);
    assert.strictEqual(w.button(), PAUSE);
});

test('a load that fails under a playing song is told once', async () => {
    const w = player();
    await w.p.play('alpha');
    w.fail = 'NotSupportedError';
    await w.p.play('beta');
    assert.strictEqual(w.shown.length, 1);
    await w.p.play('alpha');
    w.fail = '';
    await w.p.play('alpha');
    w.shown.length = 0;
    w.fail = 'NotSupportedError';
    await assert.rejects(w.p.playSong(SONG('beta')));
    assert.strictEqual(w.shown.length, 1);
});

// ---- overtaken while starting ----

test('a popup song that starts after "stop" stays stopped', async () => {
    const w = player();
    let started;
    w.p.audio.play = function () { this.paused = false; return new Promise((r) => { started = r; }); };
    const popupPlay = w.p.playSong(SONG('alpha'));
    await tick();
    w.p.stop();
    started();
    await popupPlay;
    assert.strictEqual(w.p.isPlaying, false);
    assert.strictEqual(w.button(), PLAY);
    assert.strictEqual(w.p.panelState, 'closed');
});

test('a popup song overtaken by a song that is not found falls silent', async () => {
    const w = player();
    let started;
    w.p.audio.play = function () { this.paused = false; return new Promise((r) => { started = r; }); };
    const popupPlay = w.p.playSong(SONG('alpha'));
    await tick();
    await w.p.play('zzz');
    started();
    await popupPlay;
    assert.strictEqual(w.p.audio.paused, true);
    assert.strictEqual(w.button(), PLAY);
});

test('a slow Bandcamp lookup does not take over from a song asked for later', async () => {
    const w = player();
    const real = w.ctx.fetch;
    let release;
    const held = new Promise((r) => { release = r; });
    w.ctx.fetch = async (url) => (String(url).includes('bandcamp/resolve') ? held.then(() => ({ json: async () => ({}) })) : real(url));
    const bc = w.p.playBandcamp('https://bc.example/t');
    await w.p.play('alpha');
    release();
    await bc;
    assert.strictEqual(w.p.trackName.textContent, 'alpha');
    assert.strictEqual(w.p.panel.classList.set.has('external-mode'), false);
});

// ---- nothing is heard, or another song: the person is told ----

test('a browser that wants a tap: the player names the new song, and the tap plays it', async () => {
    const w = player();
    await w.p.play('alpha');
    w.fail = 'NotAllowedError';
    assert.match((await w.p.play('beta')).why, /tapped/);
    assert.strictEqual(w.p.trackName.textContent, 'beta');
    assert.strictEqual(w.p.isPlaying, false);
    assert.strictEqual(w.button(), PLAY);
    assert.match(w.shown.join(), /Tap play to hear "beta"/);
    w.fail = '';
    w.p.togglePlay();
    assert.strictEqual(w.p.audio.paused, false);
    assert.match(w.p.audio.src, /beta/);
    assert.strictEqual(w.button(), PAUSE);
});

test('a missing file is said, and nothing claims to be playing', async () => {
    const w = player();
    await w.p.play('alpha');
    w.fail = 'NotSupportedError';
    assert.strictEqual((await w.p.play('beta')).ok, false);
    assert.strictEqual(w.p.isPlaying, false);
    assert.strictEqual(w.button(), PLAY);
    assert.match(w.told.join(), /"beta" could not be played/);
    w.p.togglePlay();                                          // trying again fails again, and says so again
    await tick();
    assert.strictEqual(w.button(), PLAY);
    assert.strictEqual(w.shown.length, 2);
});

test('a file that fails while it plays is said once', async () => {
    const w = player();
    await w.p.play('alpha');
    w.p.audio.fire('error');
    w.p.audio.fire('error');
    assert.strictEqual(w.shown.length, 1);
    assert.strictEqual(w.button(), PLAY);
});

test('a song from the popup that cannot be played leaves no false "playing"', async () => {
    const w = player();
    await w.p.play('alpha');
    w.fail = 'NotSupportedError';
    await assert.rejects(w.p.playSong({ filename: 'gone.mp3', title: 'gone', url: '/m/gone.mp3', source: 'generated' }));
    assert.strictEqual(w.p.trackName.textContent, 'gone');
    assert.strictEqual(w.p.isPlaying, false);
    assert.strictEqual(w.button(), PLAY);
});

test('a song that is not there, a server reason and no answer are all shown', async () => {
    const w = player();
    await w.p.play('zzz');
    assert.match(w.shown[0], /no song "zzz"/);
    w.answer = () => ({ action: 'error', error: 'That playlist is not here any more.' });
    assert.strictEqual((await w.p.play()).why, 'That playlist is not here any more.');
    w.ctx.fetch = async () => { throw new TypeError('offline'); };
    await w.p.play();
    assert.match(w.shown[2], /did not start/);
});

test('a song still being made says so, also when an older one of that name plays', async () => {
    const w = player({ generated: ['Night Drive'] });
    w.jobs.set('j', { title: 'Rain Song' });
    assert.strictEqual((await w.p.play('rain-song.mp3')).why, '"Rain Song" is still being made');
    w.jobs.set('k', { title: 'Night Drive' });
    assert.strictEqual((await w.p.play('Night Drive')).ok, true);
    assert.match(w.told.join(), /new "Night Drive" is still being made/);
});

test('one title, several songs: the player and the transcript say which', async () => {
    const w = player();
    w.answer = () => ({ track: { filename: 'x-2.mp3', title: 'x' }, url: '/m/x-2.mp3', choices: 2, note: '2 songs are called "x".' });
    assert.strictEqual((await w.p.play('x')).title, 'x');
    assert.strictEqual(w.p.trackName.textContent, 'x (newest of 2)');
    assert.deepStrictEqual(w.told, ['2 songs are called "x".']);
    assert.deepStrictEqual(w.shown, []);                       // not an error
});

test('the voice tool does not answer "now playing" when nothing plays', async () => {
    const w = player();
    const tool = between('async handleMusicTool(params) {', 'handleSoundboardTool(params) {').trim().replace(/,$/, '');
    const run = vm.runInContext(`({ ${tool} })`, w.ctx);
    w.ctx.window = { musicPlayer: w.p };
    const r = await run.handleMusicTool({ action: 'play', track: 'zzz' });
    assert.strictEqual(r.success, false);
    assert.match(r.error, /no song "zzz"/);
});

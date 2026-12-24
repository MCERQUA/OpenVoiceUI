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
        load() {},
        pause() { this.paused = true; },
        play() {
            if (!src) return Promise.reject(error('NotSupportedError'));
            if (world.fail) return Promise.reject(error(world.fail));
            this.paused = false;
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
        SunoModule: { jobs: { jobs: world.jobs } },
    });
    const p = vm.runInContext(`${MODULE}\nMusicModule`, ctx);
    p.audio1 = audio(world);
    p.audio2 = audio(world);
    p.audio = p.audio1;
    p.metadata = [];
    p.loadMetadata = async () => {};
    p._initSongManager = () => {};
    p.init();
    Object.assign(world, { p, ctx, last: () => world.asked[world.asked.length - 1], button: () => byId['play-pause-btn'].textContent });
    return world;
}
const PLAY = '\u25B6';
const PAUSE = '\u23F8';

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

function tags(handler) {
    const calls = [];
    const musicPlayer = { panelState: 'full', openPanel() {}, play: (t) => calls.push(`play ${t}`), stop: () => calls.push('stop') };
    return (text) => { calls.length = 0; handler(text, { musicPlayer }); return calls.join(', '); };
}
const inReply = between('// Check for [MUSIC_PLAY] or [MUSIC_PLAY:track]', '// [MUSIC_MINIMIZE]');
const onPush = between('// [MUSIC_PLAY] or [MUSIC_PLAY:track]\n                const musicPlay', '// [MUSIC_NEXT]');
const none = { addEntry() {}, handleTag() {} };

for (const [name, run] of [
    ['a reply', tags(new Function('text', 'window', 'canvasCommandsProcessed', 'ActionConsole', 'AgentActivityChip', '_tag', inReply)
        .length ? (text, window) => new Function('text', 'window', 'canvasCommandsProcessed', 'ActionConsole', 'AgentActivityChip', '_tag', inReply)(
            text, window, new Set(), none, none, (label, fn) => fn()) : null)],
    ['a pushed message', tags((text, window) => new Function('text', 'window', onPush)(text, window))],
]) {
    test(`in ${name}, a stop written before the song does not kill the song`, () => {
        assert.strictEqual(run('[MUSIC_STOP] new one [MUSIC_PLAY:alpha]'), 'play alpha');
        assert.strictEqual(run('[MUSIC_PLAY:alpha] enough [MUSIC_STOP]'), 'play alpha, stop');
        assert.strictEqual(run('[music_stop]'), 'stop');
    });
}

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

// song-jobs.test.js — every open page shows every song being made (src/core/songJobs.js).
//
//   node tests/js/song-jobs.test.js
//
// The page followed only the one song its own tag started. A song asked for through
// the API or another tab showed nothing and never appeared in the open song list.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..', '..');
const read = (...p) => fs.readFileSync(path.join(ROOT, ...p), 'utf8');

function loadClass(file, name) {
    const src = read(...file).replace(/^export /gm, '');
    const sandbox = { console, setTimeout, clearTimeout, setInterval, clearInterval, JSON, Math, Date };
    vm.createContext(sandbox);
    return vm.runInContext(`${src}\n;${name}`, sandbox);
}

const SongJobs = loadClass(['src', 'core', 'songJobs.js'], 'SongJobs');
const PushChannel = loadClass(['src', 'core', 'pushChannel.js'], 'PushChannel');

function page({ active = [], status = {} } = {}) {
    const p = {
        t: 1000000, visible: true, banner: null, done: [], failed: [], noAudio: [], stale: 0, asked: [],
        active, status, ticking: false,
    };
    p.jobs = new SongJobs({
        getActive: async () => p.active,
        getStatus: async (id) => { p.asked.push(id); return p.status[id] || { status: 'generating' }; },
        show: (text) => { p.banner = text; },
        onDone: (j) => p.done.push(j),
        onFailed: (j) => p.failed.push(j),
        onNoAudio: (j) => p.noAudio.push(j),
        onStale: () => { p.stale++; },
        isVisible: () => p.visible,
        setRepeat: () => { p.ticking = true; return () => { p.ticking = false; }; },
        now: () => p.t,
    });
    return p;
}

const started = (id, title) => ({ type: 'song_job', event: 'started', job_id: id, title, kind: 'song' });
const done = (id, title) => ({ type: 'song_job', event: 'done', job_id: id, title, kind: 'song' });

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test('a song started by someone else shows up and goes away', () => {
    const p = page();
    p.jobs.onFrame(started('a', 'First'));
    assert.strictEqual(p.banner, "Making 'First' (0s)");
    p.t += 12000;
    p.visible = false;
    p.jobs.tick();
    assert.strictEqual(p.banner, "Making 'First' (12s)");
    p.jobs.onFrame(done('a', 'First'));
    assert.strictEqual(p.jobs.jobs.size, 0);
    assert.strictEqual(p.done.length, 1);
    assert.strictEqual(p.done[0].own, false, 'this page did not ask for it: it must not speak');
});

test('two songs at once, each ends on its own; a repeated ending counts once', () => {
    const p = page();
    p.jobs.follow('a', { title: 'First' });
    p.jobs.onFrame(started('b', 'Second'));
    assert.strictEqual(p.banner, 'Making 2 songs');
    p.jobs.onFrame(done('b', 'Second'));
    assert.strictEqual(p.banner, "Making 'First' (0s)");
    p.jobs.onFrame(done('a', 'First'));
    p.jobs.onFrame(done('a', 'First'));
    p.jobs.onFrame(started('a', 'First'));
    assert.deepStrictEqual(p.done.map((j) => [j.id, j.own]), [['b', false], ['a', true]]);
    assert.strictEqual(p.banner, null);
    assert.strictEqual(p.ticking, false, 'the timer must stop when nothing is being made');
});

test('the started frame arriving before the submit answer still leaves the page as owner', () => {
    const p = page();
    p.jobs.onFrame(started('a', 'Mine'));
    p.jobs.follow('a', {});
    p.jobs.onFrame(done('a', 'Mine'));
    assert.strictEqual(p.done[0].own, true);
});

test('load asks what is running', async () => {
    const p = page({ active: [{ job_id: 'a', title: 'Old', kind: 'song', elapsed_seconds: 30 }] });
    await p.jobs.sync();
    assert.strictEqual(p.banner, "Making 'Old' (30s)");
});

test('reconnect catches up: finished while away, started while away, lists refreshed', async () => {
    const p = page();
    await p.jobs.connected(false);
    assert.strictEqual(p.stale, 0);
    p.jobs.onFrame(started('a', 'Gone'));
    p.status.a = { action: 'complete', status: 'complete', title: 'Gone' };
    p.active = [{ job_id: 'b', title: 'New', kind: 'song', elapsed_seconds: 5 }];
    await p.jobs.connected(true);
    assert.strictEqual(p.stale, 1);
    assert.deepStrictEqual(p.done.map((j) => j.id), ['a']);
    assert.deepStrictEqual([...p.jobs.jobs.keys()], ['b']);
});

test('failure is reported once, by frame or by poll', async () => {
    const p = page();
    p.jobs.follow('a', { title: 'Bad' });
    p.status.a = { action: 'failed', status: 'failed', reason: 'no credits' };
    p.t += 10000;
    await p.jobs.poll();
    p.jobs.onFrame({ event: 'failed', job_id: 'a', title: 'Bad' });
    assert.strictEqual(p.failed.length, 1);
    assert.strictEqual(p.failed[0].own, true);
    assert.strictEqual(p.failed[0].reason, 'no credits');
    assert.strictEqual(p.done.length, 0);
});

test('the status poll runs every 10 s and only while the page is visible', () => {
    const p = page();
    p.jobs.onFrame(started('a', 'x'));
    p.t += 9000;
    p.jobs.tick();
    assert.strictEqual(p.asked.length, 0);
    p.visible = false;
    p.t += 5000;
    p.jobs.tick();
    assert.strictEqual(p.asked.length, 0, 'a hidden page must not poll');
    p.visible = true;
    p.jobs.tick();
    assert.strictEqual(p.asked.length, 1);
});

const settle = () => new Promise((r) => setTimeout(r, 0));

test('a job that never ends drops out, after its status was asked once', async () => {
    const p = page();
    p.jobs.onFrame(started('a', 'Stuck'));
    p.visible = false;
    p.t += 15 * 60 * 1000;
    p.jobs.tick();
    p.jobs.tick();
    await settle();
    assert.deepStrictEqual(p.asked, ['a']);
    assert.strictEqual(p.jobs.jobs.size, 0);
    assert.strictEqual(p.banner, null);
    assert.strictEqual(p.stale, 1);
});

test('a job past the limit that is in fact ready is collected, not dropped', async () => {
    const p = page();
    p.jobs.follow('a', { title: 'Late' });
    p.status.a = { action: 'complete', status: 'complete', title: 'Late' };
    p.visible = false;
    p.t += 20 * 60 * 1000;
    p.jobs.tick();
    await settle();
    assert.deepStrictEqual(p.done.map((j) => [j.id, j.own]), [['a', true]]);
});

test('becoming visible asks for every running job once', async () => {
    const p = page({ active: [{ job_id: 'a', title: 'x', kind: 'song', elapsed_seconds: 1 }] });
    await p.jobs.sync();
    await p.jobs.shown();
    assert.deepStrictEqual(p.asked, ['a']);
});

test('made but not downloaded: the banner ends, a later arrival still counts', async () => {
    const p = page();
    p.jobs.follow('a', { title: 'Slow' });
    p.status.a = { action: 'status', status: 'complete_no_audio', final: false };
    await p.jobs.poll();
    p.jobs.onFrame({ event: 'no_audio', job_id: 'a', title: 'Slow' });
    assert.strictEqual(p.jobs.jobs.size, 0);
    assert.strictEqual(p.banner, null);
    assert.strictEqual(p.noAudio.length, 1);
    assert.strictEqual(p.noAudio[0].final, false);
    assert.strictEqual(p.stale, 1);
    p.jobs.onFrame(started('a', 'Slow'));
    assert.strictEqual(p.jobs.jobs.size, 0, 'it must not come back as "Making"');
    p.jobs.onFrame(done('a', 'Slow'));
    assert.deepStrictEqual(p.done.map((j) => [j.id, j.own]), [['a', true]]);
});

test('a song of someone else that fails refreshes the lists', () => {
    const p = page();
    p.jobs.onFrame(started('a', 'x'));
    p.jobs.onFrame({ event: 'failed', job_id: 'a' });
    assert.strictEqual(p.stale, 1);
});

test('a job the server no longer knows is dropped and the lists refreshed', async () => {
    const p = page();
    p.jobs.onFrame(started('a', 'x'));
    p.status.a = { status: 'not_found' };
    await p.jobs.poll();
    assert.strictEqual(p.jobs.jobs.size, 0);
    assert.strictEqual(p.stale, 1);
});

test('the push socket hands on song frames and tells first connect from reconnect', async () => {
    const sockets = [];
    const got = [];
    const ready = [];
    const timers = [];
    class WS { constructor() { sockets.push(this); } send() {} close() {} }
    const ch = new PushChannel({
        url: 'ws://x', WebSocketImpl: WS, onPush: () => got.push('proactive'),
        onSongJob: (d) => got.push(d.job_id), onReady: (again) => ready.push(again),
        setTimer: (fn) => timers.push(fn), setRepeat: () => () => {},
    });
    ch.start();
    await null;
    const frame = (o) => sockets[sockets.length - 1].onmessage({ data: JSON.stringify(o) });
    sockets[0].onopen();
    frame({ type: 'push_ready' });
    frame(started('a', 'x'));
    sockets[0].onclose();
    timers.shift()();
    await null;
    sockets[1].onopen();
    frame({ type: 'push_ready' });
    assert.deepStrictEqual(got, ['a']);
    assert.deepStrictEqual(ready, [false, true]);
});

test('app.js wires the frames, the catch-up and the three list refreshes', () => {
    const app = read('src', 'app.js');
    for (const piece of [
        'onSongJob: (data) => window.sunoModule?.jobs?.onFrame(data)',
        'onReady: (reconnect) => window.sunoModule?.jobs?.connected(reconnect)',
        "case 'song_job':",
        "getJson('action=active')",
        'onNoAudio: (job) => this._onNoAudio(job)',
        "if (document.visibilityState === 'visible') this.jobs.shown();",
        'window.musicPlayer?.loadMetadata();',
        'window.SettingsPanel?._playlistEditor?.refreshIfGenerated?.();',
        'window.musicPlayer?._songs?.refresh?.();',
    ]) assert.ok(app.includes(piece), `app.js lacks: ${piece}`);
    // Titles go on screen as text only.
    const banner = app.slice(app.indexOf('_showStatus(msg) {'), app.indexOf('_hideStatus() {'));
    assert.ok(banner.includes('.textContent = msg') && !banner.includes('innerHTML'));
});

(async () => {
    let failures = 0;
    for (const [name, fn] of tests) {
        try { await fn(); console.log(`ok   ${name}`); } catch (e) { failures++; console.log(`FAIL ${name}\n     ${e.message}`); }
    }
    console.log(`${tests.length - failures}/${tests.length} passed`);
    process.exit(failures ? 1 : 0);
})();

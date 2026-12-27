// ptt-hotkey-server.test.js: the push-to-talk hotkey lives on the server for the signed-in person
//
//   node tests/js/ptt-hotkey-server.test.js
//   APP_SRC=/path/to/another/app.js node tests/js/ptt-hotkey-server.test.js   (an older copy: it must fail there)
//
// It uses /hub/hotkey, which keeps the hotkey in the same per-person server storage as /hub/appearance. A single old
// browser value is taken over when the server has none and then removed from localStorage. Nothing is written to
// browser storage; when the server cannot be reached the hotkey of this page load still works and the button says it
// was not saved.
'use strict';
const assert = require('assert');
const { check, finish, cut, makeApp } = require('./app-harness.js');

const LEGACY_KEY = 'ptt_hotkey';
const OLD = { type: 'key', code: 'KeyK', label: 'K' };
const NEW = { type: 'key', code: 'KeyJ', label: 'J' };
const MOUSE = { type: 'mouse', code: 3, label: 'Mouse Back' };
const PANEL = '<span id="ptt-hotkey-label">None</span>' +
    '<button id="ptt-hotkey-set">Set</button>' +
    '<button id="ptt-hotkey-clear">Clear</button>' +
    '<div id="ptt-hotkey-status"></div>';

function storage(initial = {}) {
    const data = new Map(Object.entries(initial));
    const calls = [];
    return {
        calls,
        data,
        getItem(k) { calls.push(['get', k]); return data.has(k) ? data.get(k) : null; },
        setItem(k, v) { calls.push(['set', k, v]); data.set(k, String(v)); },
        removeItem(k) { calls.push(['remove', k]); data.delete(k); },
    };
}

const plain = (value) => JSON.parse(JSON.stringify(value));

const response = (status, body) => ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
});

function server(initial = null, { offline = false, failPost = false } = {}) {
    let stored = initial;
    const calls = [];
    return {
        calls,
        get stored() { return stored; },
        other(url, init = {}) {
            if (!String(url).startsWith('/hub/hotkey')) return undefined;
            const method = (init.method || 'GET').toUpperCase();
            calls.push({ method, body: init.body ? JSON.parse(init.body) : null });
            if (offline) return Promise.reject(new TypeError('Failed to fetch'));
            if (method === 'GET') return Promise.resolve(response(200, { hotkey: stored, saved: stored !== null }));
            if (method === 'POST') {
                if (failPost) return Promise.resolve(response(503, { error: 'Not saved', code: 'not_saved' }));
                stored = JSON.parse(init.body).hotkey;
                return Promise.resolve(response(200, { hotkey: stored, saved: true }));
            }
            return undefined;
        },
    };
}

async function page({ legacy, srv }) {
    const store = storage(legacy === undefined ? {} : { [LEGACY_KEY]: JSON.stringify(legacy) });
    let pressed = 0;
    let released = 0;
    const r = makeApp({
        html: PANEL,
        browser: { localStorage: store },
        pieces: (run) => run(cut('        // ===== PTT HOTKEY =====', '        window.PTTHotkey.init();')),
    });
    r.other = (url, init) => srv.other(url, init);
    r.w.PTTButton = { _activateMic() { pressed++; }, _releaseMic() { released++; } };
    r.store = store;
    r.pressed = () => pressed;
    r.released = () => released;
    r.hotkey = r.w.PTTHotkey;
    r.label = () => r.doc.getElementById('ptt-hotkey-label').textContent;
    r.setButton = () => r.doc.getElementById('ptt-hotkey-set').textContent;
    r.status = () => r.doc.getElementById('ptt-hotkey-status').textContent;
    r.init = async () => {
        r.hotkey.init();
        await r.settle();
        await r.settle();
    };
    r.pressKey = (code, key) => r.doc.fire('keydown', { code, key, target: {}, preventDefault() {} });
    r.releaseKey = (code, key) => r.doc.fire('keyup', { code, key, target: {}, preventDefault() {} });
    return r;
}

check('a saved server hotkey loads and works when the page opens', async () => {
    const srv = server(OLD);
    const r = await page({ legacy: NEW, srv });
    await r.init();
    assert.deepStrictEqual(plain(r.hotkey._hotkey), OLD);
    assert.strictEqual(r.label(), 'K');
    assert.strictEqual(r.setButton(), 'Change');
    assert.ok(r.status().includes('Hold K = PTT'));
    assert.deepStrictEqual(srv.calls, [{ method: 'GET', body: null }]);
    assert.ok(!r.store.calls.some((c) => c[0] === 'set'), 'nothing is written to browser storage');
    assert.deepStrictEqual(r.store.calls.filter((c) => c[0] === 'remove'), [['remove', LEGACY_KEY]]);
    r.pressKey('KeyK', 'k');
    assert.strictEqual(r.pressed(), 1);
    r.releaseKey('KeyK', 'k');
    assert.strictEqual(r.released(), 1);
});

check('the old browser value is taken over once when the server has none, then removed', async () => {
    const srv = server(null);
    const r = await page({ legacy: OLD, srv });
    await r.init();
    assert.deepStrictEqual(srv.calls, [
        { method: 'GET', body: null },
        { method: 'POST', body: { hotkey: OLD } },
    ]);
    assert.deepStrictEqual(srv.stored, OLD);
    assert.deepStrictEqual(plain(r.hotkey._hotkey), OLD);
    assert.strictEqual(r.label(), 'K');
    assert.strictEqual(r.setButton(), 'Change');
    assert.ok(!r.store.data.has(LEGACY_KEY), 'the old browser value was removed');
    assert.ok(!r.store.calls.some((c) => c[0] === 'set'), 'nothing is written to browser storage');
    r.pressKey('KeyK', 'k');
    assert.strictEqual(r.pressed(), 1);

    // A second page load finds it on the server and does not take the old value over again.
    const again = await page({ legacy: OLD, srv });
    await again.init();
    assert.ok(!srv.calls.slice(2).some((c) => c.method === 'POST'));
    assert.deepStrictEqual(plain(again.hotkey._hotkey), OLD);
    assert.ok(!again.store.data.has(LEGACY_KEY));
});

check('a chosen hotkey is saved to the server and kept there; clear removes it', async () => {
    const srv = server(null);
    const r = await page({ srv });
    await r.init();
    assert.strictEqual(r.setButton(), 'Set');
    assert.deepStrictEqual(plain(r.hotkey._hotkey), null);

    r.hotkey.capture();
    r.pressKey('KeyJ', 'j');
    await r.settle();
    await r.settle();
    assert.deepStrictEqual(plain(r.hotkey._hotkey), NEW);
    assert.deepStrictEqual(srv.stored, NEW);
    assert.strictEqual(r.label(), 'J');
    assert.strictEqual(r.setButton(), 'Change');
    assert.ok(r.status().includes('Hold J = PTT'));
    r.pressKey('KeyJ', 'j');
    assert.strictEqual(r.pressed(), 1);

    // Clicking a side button captures a mouse hotkey too.
    r.hotkey.capture();
    r.hotkey._set(MOUSE);
    await r.settle();
    await r.settle();
    assert.deepStrictEqual(srv.stored, MOUSE);
    assert.strictEqual(r.label(), 'Mouse Back');

    r.hotkey.clear();
    await r.settle();
    await r.settle();
    assert.strictEqual(srv.stored, null);
    assert.strictEqual(r.label(), 'None');
    assert.strictEqual(r.setButton(), 'Set');
    assert.ok(!r.store.calls.some((c) => c[0] === 'set'), 'nothing is written to browser storage');
});

check('when the server cannot be reached the hotkey of this page load works and the button says it was not saved', async () => {
    const srv = server(null, { offline: true });
    const r = await page({ legacy: OLD, srv });
    await r.init();
    assert.deepStrictEqual(plain(r.hotkey._hotkey), OLD);
    assert.strictEqual(r.label(), 'K');
    assert.strictEqual(r.setButton(), 'Not saved');
    assert.ok(r.status().includes('not saved'));
    r.pressKey('KeyK', 'k');
    assert.strictEqual(r.pressed(), 1);
    assert.ok(!r.store.calls.some((c) => c[0] === 'set'), 'nothing is written to browser storage');

    // A new choice still works on this page while the server is away.
    const noLegacy = await page({ srv });
    await noLegacy.init();
    assert.strictEqual(noLegacy.setButton(), 'Set');      // he chose nothing: nothing to report
    assert.strictEqual(noLegacy.label(), 'None');
    noLegacy.hotkey.capture();
    noLegacy.pressKey('KeyJ', 'j');
    await noLegacy.settle();
    await noLegacy.settle();
    assert.deepStrictEqual(plain(noLegacy.hotkey._hotkey), NEW);
    assert.strictEqual(noLegacy.label(), 'J');
    assert.strictEqual(noLegacy.setButton(), 'Not saved');
    noLegacy.pressKey('KeyJ', 'j');
    assert.strictEqual(noLegacy.pressed(), 1);
    assert.ok(!noLegacy.store.calls.some((c) => c[0] === 'set'));
});

check('a save the server refuses keeps the hotkey working on this page and says it was not saved', async () => {
    const srv = server(OLD, { failPost: true });
    const r = await page({ srv });
    await r.init();
    assert.strictEqual(r.setButton(), 'Change');
    r.hotkey.capture();
    r.pressKey('KeyJ', 'j');
    await r.settle();
    await r.settle();
    assert.deepStrictEqual(plain(r.hotkey._hotkey), NEW);
    assert.strictEqual(r.setButton(), 'Not saved');
    assert.ok(r.status().includes('not saved'));
    r.pressKey('KeyJ', 'j');
    assert.strictEqual(r.pressed(), 1);
});

finish();

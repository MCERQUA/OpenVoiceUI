// canvas-hidden.test.js — closing the canvas tells the page in it, and a music page pauses.
//
//   node tests/js/canvas-hidden.test.js
//   APP_SRC=/path/to/app.js KIT_SRC=/path/to/song-kit.js node tests/js/canvas-hidden.test.js
//
// Runs hide() as it stands in src/app.js, and canvas-shared/song-kit.js in a window of its own.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..', '..');
const APP_SRC = fs.readFileSync(process.env.APP_SRC || path.join(ROOT, 'src', 'app.js'), 'utf8');
const KIT_SRC = fs.readFileSync(process.env.KIT_SRC || path.join(ROOT, 'canvas-shared', 'song-kit.js'), 'utf8');
const APP = 'https://app.example';

// hide() of CanvasControl, cut out of the app
const canvas = APP_SRC.slice(APP_SRC.indexOf('window.CanvasControl = {'));
const from = canvas.indexOf('            hide() {');
const hide = canvas.slice(from, canvas.indexOf('\n            },', from) + '\n            },'.length);
const sent = [];
const page = {
    window: { location: { origin: APP } },
    document: { body: { classList: { remove() {} } }, getElementById: () => null },
    console: { log() {} },
};
vm.createContext(page);
const control = vm.runInContext(`({ ${hide} })`, page);
control.container = { style: {} };
control.iframe = { src: `${APP}/pages/sing-along.html`, contentWindow: { postMessage: (data, to) => sent.push([data.type, to]) } };
control.hide();
assert.deepStrictEqual(sent, [['canvas-hidden', APP]], 'hide() tells the page, at our own address only');
control.hide();
assert.strictEqual(sent.length, 2, 'a second hide is harmless');

// the page's side
const listeners = {};
let left = 0;
const parent = { postMessage() {} };
const frame = {
    parent, location: { origin: APP }, console,
    addEventListener: (type, fn) => { listeners[type] = fn; },
    document: {
        documentElement: { classList: { add() {} } }, head: { appendChild() {} }, createElement: () => ({}),
        addEventListener() {}, querySelectorAll: () => [],
    },
    setTimeout, clearTimeout,
};
frame.globalThis = frame;
vm.createContext(frame);
vm.runInContext(KIT_SRC, frame);
frame.SongKit.onAway(() => { left += 1; });
const say = (origin, source, type) => listeners.message({ origin, source, data: { type } });
say('https://outside.example', parent, 'canvas-hidden');
say(APP, {}, 'canvas-hidden');
say(APP, parent, 'auth-token');
assert.strictEqual(left, 0, 'only the app around the page is listened to');
say(APP, parent, 'canvas-hidden');
assert.strictEqual(left, 1);
console.log('canvas-hidden: ok');

// song-banner-head.test.js — the "song in the making" banner stands at the top for minutes; the 3D
// character's head has to stay under it on a phone.
//
//   node --test tests/js/song-banner-head.test.js
//
// Runs the face area calculation sliced out of src/face/mascot/engine.js on a 390x844 screen.
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = (f) => fs.readFileSync(path.join(__dirname, '..', '..', f), 'utf8');
const ENGINE = read('src/face/mascot/engine.js');
const APP = read('src/app.js');

const FIT = vm.runInNewContext(`(${ENGINE.match(/const FIT = (\{[^}]*\})/)[1]})`);
const from = ENGINE.indexOf('const NOTICE = ');
const to = ENGINE.indexOf('const layout = () => {', from);

function faceArea(banner) {
    assert.ok(from > 0 && to > from, 'the face area calculation is not in engine.js');
    const container = { clientWidth: 390, clientHeight: 844, contains: () => false,
        getBoundingClientRect: () => ({ left: 0, top: 0 }) };
    const ctx = vm.createContext({
        FIT, container,
        document: { querySelector: (sel) => (sel === '#suno-status' ? banner : null) },
        getComputedStyle: () => ({ display: banner.shown ? 'block' : 'none', visibility: 'visible', opacity: '1' }),
    });
    return vm.runInContext(`${ENGINE.slice(from, to)}\nfreeRect()`, ctx);
}

const banner = (height, shown = true) => ({
    shown, getBoundingClientRect: () => ({ left: 12, top: 72, right: 378, bottom: 72 + height, width: 366, height }),
});

for (const [lines, height] of [['one line', 34], ['two lines', 52], ['three lines', 70]]) {
    test(`the top of the head stays under a banner of ${lines}`, () => {
        const area = faceArea(banner(height));
        assert.ok(area.y + FIT.padTop >= 72 + height, `head may reach ${area.y + FIT.padTop}, banner ends at ${72 + height}`);
    });
}

test('without the banner the character has the whole height', () => {
    assert.strictEqual(faceArea(banner(34, false)).y, 0);
});

test('the banner keeps the id the character looks for, and wraps instead of cutting the song name', () => {
    const at = APP.indexOf("el.id = 'suno-status'");
    assert.ok(at > 0);
    const style = APP.slice(at, APP.indexOf('document.body.appendChild(el)', at));
    assert.match(style, /'overflow-wrap:anywhere'/);
    assert.doesNotMatch(style, /text-overflow|nowrap/);
});

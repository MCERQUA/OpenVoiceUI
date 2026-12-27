// The 3D character stands in front of a playing video, and only there (src/ui/CharacterOverVideo.js).
//   node tests/js/character-over-video.test.js
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const read = (f) => fs.readFileSync(path.join(__dirname, '../..', f), 'utf8');

function app({ shellLate = false } = {}) {
    const w = { watchers: [], timers: [], src: 'about:blank', stage: true, shell: !shellLate };
    const classes = new Set();
    const tell = () => w.watchers.forEach((f) => f());
    const body = { kids: [], appendChild(e) { this.kids.push(e); }, classList: {
        contains: (c) => classes.has(c),
        toggle(c, on) { w.toggles = (w.toggles || 0) + 1; if (on) classes.add(c); else classes.delete(c); if (w.toggles < 200) tell(); },
    } };
    const make = (tag) => ({ tag, attrs: {}, on: {}, setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k]; }, addEventListener(k, f) { this.on[k] = f; } });
    const frame = { getAttribute: () => w.src }, face = { querySelector: (q) => (q === 'canvas.mf-stage' && w.stage ? {} : null) };
    const document = { body, head: { appendChild() {} }, createElement: make,
        getElementById: (id) => (w.shell && id === 'canvas-iframe' ? frame : null), querySelector: (q) => (w.shell && q === '.face-container' ? face : null) };
    const window = { location: { href: 'https://app.example.com/', origin: 'https://app.example.com' } };
    vm.runInNewContext(read('src/ui/CharacterOverVideo.js'), { window, document, URL, setTimeout: (f) => w.timers.push(f),
        MutationObserver: class { constructor(f) { w.watchers.push(f); } observe() {} } });
    w.api = window.CharacterOverVideo;
    w.button = () => body.kids[0];
    w.open = (src) => { w.src = src; classes.add('canvas-active'); tell(); };
    w.close = () => { classes.delete('canvas-active'); tell(); };
    w.pickFace = (threeD) => { w.stage = threeD; tell(); };
    w.shown = () => classes.has('character-over');
    return w;
}
const YT = 'https://www.youtube.com/embed/EFdA5duvOas?autoplay=1', OWN = '/pages/yt-EFdA5duvOas.html?t=17';

{   // in front of a video, gone when it closes, never on the main screen
    const w = app(); assert.ok(!w.shown() && w.button().hidden, 'main screen: nothing');
    for (const v of [YT, OWN, 'https://www.youtube-nocookie.com/embed/EFdA5duvOas']) {
        w.open(v); assert.ok(w.shown() && !w.button().hidden, v);
        w.close(); assert.ok(!w.shown() && w.button().hidden, 'closed: ' + v);
    }
}
{   // every other page covers him as before
    const w = app();
    for (const v of ['/pages/desktop.html', '/pages/my-yt-list.html', 'about:blank', '', null, 'https://example.com/embed/x', 'https://www.youtube.com/watch?v=EFdA5duvOas',
        'https://evil.example/pages/yt-a.html', 'https://evil.example/?https://www.youtube.com/embed/x', 'http://[bad']) {
        w.open(v); assert.ok(!w.shown() && w.button().hidden, String(v));
    }
}
{   // from a video to a page without closing in between
    const w = app(); w.open(YT); assert.ok(w.shown()); w.open('/pages/desktop.html'); assert.ok(!w.shown() && w.button().hidden);
}
{   // the button: hide, show again; a choice holds for the next video
    const w = app(); w.open(YT); assert.strictEqual(w.button().textContent, 'Hide');
    w.button().on.click(); assert.ok(!w.shown() && !w.button().hidden); assert.strictEqual(w.button().textContent, 'Show');
    w.close(); w.open(OWN); assert.ok(!w.shown(), 'still hidden');
    w.button().on.click(); assert.ok(w.shown()); assert.strictEqual(w.button().textContent, 'Hide');
}
{   // another face has no such character
    const w = app(); w.pickFace(false); w.open(YT); assert.ok(!w.shown() && w.button().hidden, 'plain eyes stay covered');
    w.pickFace(true); assert.ok(w.shown(), 'picked while the video runs');
}
{   // its own change of the body class does not run in a circle
    const w = app(); w.toggles = 0; w.open(YT); w.close(); assert.strictEqual(w.toggles, 2);
}
{   // the page skeleton comes later; asking before that is harmless
    const w = app({ shellLate: true }); assert.strictEqual(w.api.state().ready, false); w.api.set(false);
    w.timers.shift()(); w.shell = true; w.timers.shift()(); w.open(YT); assert.ok(!w.shown(), 'the early wish holds'); w.api.set(true); assert.ok(w.shown());
}
// the engine draws on exactly while he stands there, and the page loads this after the face
const engine = read('src/face/mascot/engine.js'), html = read('index.html');
assert.ok(engine.includes("return c.contains('canvas-active') && !c.contains('character-over');"));
assert.strictEqual((engine.match(/contains\('canvas-active'\)/g) || []).length, 1, 'one place decides whether he is covered');
assert.ok(html.indexOf('MascotFullFace.js') < html.indexOf('CharacterOverVideo.js') && html.includes('src/ui/CharacterOverVideo.js'));
assert.ok(!/localStorage|sessionStorage|indexedDB/.test(read('src/ui/CharacterOverVideo.js').replace(/\/\*[\s\S]*?\*\//g, '')), 'nothing kept in the browser');
console.log('PASS character-over-video');

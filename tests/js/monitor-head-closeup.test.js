// The face "JamBot Head" is the full character seen up close: same class of face, its own view, nothing shared by accident.
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const read = (f) => fs.readFileSync(path.join(__dirname, '../../src/face', f), 'utf8');
const faces = {};
const window = { FaceRenderer: { registerFace: (id, face, info) => { faces[id] = { face, info }; } }, addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) };
const ctx = vm.createContext({ window, document: { addEventListener() {}, querySelector: () => null, getElementById: () => null }, console, setTimeout, clearTimeout, performance });
vm.runInContext(read('MascotFullFace.js'), ctx);
vm.runInContext(read('MonitorHeadFace.js'), ctx);
const full = faces['mascot-full'] || { face: window.MascotFullFace }, close = faces['monitor-head'];
assert.ok(close, 'the close-up registers under its old name, so whoever chose it keeps it');
assert.notStrictEqual(close.face, full.face, 'two faces, each with its own state');
assert.deepStrictEqual(Object.keys(close.face).sort(), Object.keys(full.face).sort(), 'it can do whatever the full figure can');
const engine = read('mascot/engine.js');
assert.ok(/if \(opts\.closeup\)/.test(engine) && /closeup: true/.test(read('MonitorHeadFace.js')), 'the view reaches the engine');
const html = fs.readFileSync(path.join(__dirname, '../../index.html'), 'utf8');
assert.ok(html.indexOf('MascotFullFace.js') < html.indexOf('MonitorHeadFace.js'), 'the full figure is loaded first');
// The three names, the same wherever a face is named; the ids stay, so a saved choice keeps working.
const want = { eyes: 'JamBot Simple', 'monitor-head': 'JamBot Head', 'mascot-full': 'JamBot' };
for (const f of JSON.parse(read('manifest.json')).faces) if (want[f.id]) { assert.strictEqual(f.name, want[f.id]); delete want[f.id]; }
assert.deepStrictEqual(want, {}, 'all three are in the list');
assert.strictEqual(close.info.name, 'JamBot Head'); assert.strictEqual(full.info.name, 'JamBot');
console.log('PASS monitor-head-closeup');

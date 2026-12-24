// Which clips does the engine itself know? Its own Rig.load (engine.js) runs on the shipped model, textures left out, with stand-ins
// for what needs a graphics card, and is stopped right after it has taken the clips. Prints {"inFile": [...], "known": [...]}.
// Used by tests/test_mascot_move_list.py.
//   node mascot-engine-clips.mjs
import fs from 'node:fs';
globalThis.self = globalThis;
globalThis.ProgressEvent ??= class extends Event { constructor(type, init) { super(type); Object.assign(this, init); } };
// the monitor draws its picture on a canvas: one that takes every call and draws nothing
const blank = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => 0 : blank()), apply: () => blank(), set: () => true });
globalThis.document = { createElement: () => ({ width: 0, height: 0, style: {}, getContext: blank }) };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => '' });
const T = await import('../../src/face/mascot/three-lite.min.js?v=2');
const { Rig } = await import('../../src/face/mascot/engine.js');

const raw = fs.readFileSync(new URL('../../src/face/mascot/jambot-mascot.glb', import.meta.url));
const jl = raw.readUInt32LE(12), json = JSON.parse(raw.subarray(20, 20 + jl).toString('utf8')), rest = raw.subarray(20 + jl);
delete json.images; delete json.textures;
for (const m of json.materials || []) {
  for (const k of ['normalTexture', 'occlusionTexture', 'emissiveTexture']) delete m[k];
  if (m.pbrMetallicRoughness) { delete m.pbrMetallicRoughness.baseColorTexture; delete m.pbrMetallicRoughness.metallicRoughnessTexture; }
}
let js = Buffer.from(JSON.stringify(json), 'utf8'); while (js.length % 4) js = Buffer.concat([js, Buffer.from(' ')]);
const glb = Buffer.alloc(20 + js.length + rest.length);
glb.write('glTF', 0); glb.writeUInt32LE(2, 4); glb.writeUInt32LE(glb.length, 8); glb.writeUInt32LE(js.length, 12); glb.write('JSON', 16); js.copy(glb, 20); rest.copy(glb, 20 + js.length);
await T.MeshoptDecoder.ready;

const TAKEN = new Error('the clips are taken');
const rig = Object.create(Rig.prototype);
Object.assign(rig, { bones: {}, clips: new Map(), own: [], env: { texture: null }, renderer: { capabilities: { getMaxAnisotropy: () => 1 } }, char: new T.Group(), base: new T.Vector3(), faceBox: { querySelector: () => null, querySelectorAll: () => [{ querySelector: () => ({}) }] },
  screen: null, findScreenCorners() {}, headHull() {}, refreshModelInv() {}, measureReach() { throw TAKEN; } });
try { await rig.load('data:model/gltf-binary;base64,' + glb.toString('base64')); throw new Error('load ran past the clips'); } catch (e) { if (e !== TAKEN) throw e; }
console.log(JSON.stringify({ inFile: json.animations.map((a) => a.name), known: [...rig.clips.keys()] }));

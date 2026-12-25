// Headless harness for the 3D mascot: three-lite's GLTFLoader + AnimationMixer on the shipped GLB (textures stripped, no renderer),
// the engine's own CaptureLayer, and the MusicDance module under test driving the pose layer through the same rotate-in-character
// math as engine.js. Used by tests/test_mascot_rev11_mocap_dance.py; prints one JSON document.
// rev12: a MusicDance that returns a Pose (dance.pose) is put on the skeleton by the engine's own BodyLayer; `force` holds one move.
// performer: `lyrics` (a word-timing file) and `cues` (a cue sheet) are served as the app would, `start` = where the song starts, `duration`;
//            `hulls` reports how deep a wrist or finger joint is inside the monitor / the chest, and an elbow inside the chest (cm, before the engine's own correction).
// contact: `shot` = a recorded gesture that plays once over the idle loop, from `lead` on, no music; `noContact` leaves the contact layer out (control);
//            `contact` reports per frame how far the palms are apart and how deep each palm is in the trunk (cm, as shown).
// legs: `legs` reports per frame for the left and the right one: how high the lowest point of the shoe is over the floor (cm), how far the front of the thigh and
//            of the shin looks away from where the knee points (degrees; null while the leg is straight), how far the
//            shoe moved over the floor (cm), and how far the knee points away from where the shoe points (degrees, seen from above)
// hands:   `fingers` reports every finger joint of both hands per frame (cm, in character space and in the hand's own frame), the head's matrix and what each
//            placed hand still misses; `fps` = frames per second (30); `look` = [turn, nod] of the head on top; `seed` for the choices left to chance.
// skin:    with `hulls` or `guard`: `skin` reports per frame the deepest finger joint under the jacket and inside the monitor (mascot-skin.mjs, cm, name).
//   node mascot-harness.mjs <music-dance.js> <glb> <scenario-json>
import * as T from '../../src/face/mascot/three-lite.min.js?v=2';
import { CaptureLayer } from '../../src/face/mascot/capture-layer.js';
import { BodyLayer } from '../../src/face/mascot/body.js';
import { ArmLayer } from '../../src/face/mascot/limbs.js';
import { ContactLayer } from '../../src/face/mascot/contact.js';
import { RETIRED } from '../../src/face/mascot/dances.js?v=2';
import fs from 'node:fs';
const gripsJs = new URL('../../src/face/mascot/grips.js', import.meta.url), GripLayer = fs.existsSync(gripsJs) ? (await import(gripsJs)).GripLayer : null;
const ENGINE = fs.readFileSync(new URL('../../src/face/mascot/engine.js', import.meta.url), 'utf8');

const [danceJs, glbPath, scenarioJson] = process.argv.slice(2);
const sc = JSON.parse(scenarioJson);
const { MusicDance } = await import(danceJs);
const useCapture = sc.capture !== false;
const pose = await import('../../src/face/mascot/pose.js'), blended = pose.makePose(), still = pose.makePose();

// strip the images (the loader needs a DOM for them; the pose does not)
function stripImages(buf) {
  const dv = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  const jl = dv.getUint32(12, true);
  const json = JSON.parse(Buffer.from(buf.subarray(20, 20 + jl)).toString('utf8'));
  delete json.images; delete json.textures;
  for (const m of json.materials || []) {
    for (const k of ['normalTexture', 'occlusionTexture', 'emissiveTexture']) delete m[k];
    if (m.pbrMetallicRoughness) { delete m.pbrMetallicRoughness.baseColorTexture; delete m.pbrMetallicRoughness.metallicRoughnessTexture; }
  }
  let js = Buffer.from(JSON.stringify(json), 'utf8');
  while (js.length % 4) js = Buffer.concat([js, Buffer.from(' ')]);
  const rest = buf.subarray(20 + jl);
  const out = Buffer.alloc(20 + js.length + rest.length);
  out.write('glTF', 0); out.writeUInt32LE(2, 4); out.writeUInt32LE(out.length, 8); out.writeUInt32LE(js.length, 12); out.write('JSON', 16);
  js.copy(out, 20); Buffer.from(rest).copy(out, 20 + js.length);
  return out;
}
const raw = fs.readFileSync(glbPath);
const buf = stripImages(raw);
await T.MeshoptDecoder.ready;
const loader = new T.GLTFLoader(); loader.setMeshoptDecoder(T.MeshoptDecoder);
const gltf = await new Promise((res, rej) => loader.parse(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength), '', res, rej));
const model = gltf.scene, bones = {};
model.traverse((o) => { if (o.isBone) bones[o.name] = o; });
const clips = new Map(gltf.animations.filter((c) => !RETIRED.includes(c.name)).map((c) => [c.name, c]));      // as engine.js Rig.load
// the recorded dances: a file of their own beside the model, animation only
{ const f = new URL('../../src/face/mascot/jambot-dances.glb', import.meta.url); if (fs.existsSync(f)) { const b = fs.readFileSync(f), g = await new Promise((res, rej) => loader.parse(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength), '', res, rej)); for (const c of g.animations) clips.set(c.name, c); } }
const mixer = new T.AnimationMixer(model);
const loop = mixer.clipAction(clips.get('idle_breathe')); loop.setLoop(T.LoopRepeat, Infinity); loop.play();
mixer.update(0);

const X = new T.Vector3(1, 0, 0), Y = new T.Vector3(0, 1, 0), Z = new T.Vector3(0, 0, 1);
const tmp = { q: new T.Quaternion(), pq: new T.Quaternion(), d: new T.Quaternion(), m: new T.Matrix4(), s: new T.Vector3(), sc: new T.Vector3() };
const modelInv = new T.Matrix4();
const mquat = (b, out) => { tmp.m.multiplyMatrices(modelInv, b.matrixWorld).decompose(tmp.s, out, tmp.sc); return out; };
// engine.js Rig.rotateInChar / rot, verbatim math
const rig = {
  bones, oneShot: null, cap: null,
  has: (n) => clips.has(n) && !(sc.missing || []).includes(n), fits: () => sc.fits !== false,
  play: () => 0,
  rot(bone, axis, angle) {
    if (!bone || angle === 0) return;
    const q = tmp.q.setFromAxisAngle(axis, angle);
    const pq = mquat(bone.parent, tmp.pq);
    const d = tmp.d.copy(pq).invert().multiply(q).multiply(pq);
    bone.quaternion.premultiply(d); bone.updateMatrixWorld(true);
  },
  // what BodyLayer needs from engine.js Rig
  model, modelInv, lift: 0,
  refreshModelInv() { model.updateMatrixWorld(true); modelInv.copy(model.matrixWorld).invert(); },
  mpos: (b, out) => out.setFromMatrixPosition(b.matrixWorld).applyMatrix4(modelInv),
  mquat,
  rotateInChar(bone, q) { const pq = mquat(bone.parent, tmp.pq), d = tmp.d.copy(pq).invert().multiply(q).multiply(pq); bone.quaternion.premultiply(d); bone.updateMatrixWorld(true); },
  setCapture(n, r, b) { return this.cap ? this.cap.setCapture(n, r, b) : false; },
};
if (useCapture) rig.cap = new CaptureLayer({ action: (n) => { const a = mixer.clipAction(clips.get(n)); a.setLoop(T.LoopRepeat, Infinity); return a; }, has: rig.has, fits: rig.fits, loop });
else rig.setCapture = () => false;

if (sc.lyrics || sc.cues) globalThis.fetch = async (u) => { const j = u.includes('/singalong/') ? sc.lyrics : sc.cues; return { ok: !!j, json: async () => j }; };
// support planes of a set of vertices in a bone's frame (like the engine's headHull)
const HANDPTS = ['Hand', 'HandIndex1', 'HandIndex3', 'HandIndex4', 'HandMiddle1', 'HandMiddle4', 'HandRing4', 'HandPinky4', 'HandThumb3', 'HandThumb4'];
function hullOf(bone, take) {
  const inv = new T.Matrix4().copy(bone.matrixWorld).invert(), pts = [], d = [], h = [];
  model.traverse((m) => { if (!m.isMesh) return; const n = m.geometry.attributes.position.count; for (let i = 0; i < n; i++) if (take(m, i)) pts.push(m.getVertexPosition(i, new T.Vector3()).applyMatrix4(m.matrixWorld).applyMatrix4(inv)); });
  for (let a = -2; a <= 2; a++) for (let b = -2; b <= 2; b++) for (let c = -2; c <= 2; c++) { if (!a && !b && !c) continue; const n = new T.Vector3(a, b, c).normalize(); d.push(n); h.push(pts.reduce((m, p) => Math.max(m, p.dot(n)), -Infinity)); }
  return { bone, mid(o) { o.set(0, 0, 0); for (const p of pts) o.addScaledVector(p, 1 / pts.length); return o.applyMatrix4(bone.matrixWorld); }, depth(p) { const q = p.clone().applyMatrix4(new T.Matrix4().copy(bone.matrixWorld).invert()); let m = Infinity; for (let k = 0; k < d.length; k++) m = Math.min(m, h[k] - q.dot(d[k])); return m * bone.matrixWorld.getMaxScaleOnAxis(); } };
}
let headHull = null, chestHull = null; const out0 = {};
if (sc.hulls) {
  bones.Head.scale.setScalar(+/HEAD_SCALE = ([\d.]+)/.exec(ENGINE)[1]); bones.Head.position.y -= +/HEAD_DROP = ([\d.]+)/.exec(ENGINE)[1]; model.updateMatrixWorld(true);
  headHull = hullOf(bones.Head, (m) => /monitor|screen/i.test(m.name) || /monitor/i.test(m.parent.name));
  const trunk = new Set(['Spine', 'Spine1', 'Spine2']);
  chestHull = hullOf(bones.Spine2, (m, i) => { if (!m.isSkinnedMesh) return false; const si = m.geometry.attributes.skinIndex, sw = m.geometry.attributes.skinWeight; let b = 0, bi = 0; for (let k = 0; k < 4; k++) if (sw.getComponent(i, k) > b) { b = sw.getComponent(i, k); bi = si.getComponent(i, k); } return trunk.has(m.skeleton.bones[bi].name); });
  // control for the two instruments: a point that is certainly inside each
  const q = new T.Vector3(); out0.probeHead = +(headHull.depth(headHull.mid(q)) * 100).toFixed(1); out0.probeChest = +(chestHull.depth(q.setFromMatrixPosition(bones.Spine1.matrixWorld)) * 100).toFixed(1);
}
// guard: the engine's own clearHead, word for word from engine.js, with what it needs of the engine's Rig; `inside` = how deep the deepest hand joint is in the monitor at the end of a frame (cm, negative = outside)
if (sc.guard) {
  if (!sc.hulls) { bones.Head.scale.setScalar(+/HEAD_SCALE = ([\d.]+)/.exec(ENGINE)[1]); bones.Head.position.y -= +/HEAD_DROP = ([\d.]+)/.exec(ENGINE)[1]; model.updateMatrixWorld(true); }
  const cut = (n) => { const i = ENGINE.indexOf(`\n  ${n}(`) + 3; if (i < 3) throw new Error('engine.js has no ' + n); return ENGINE.slice(i, ENGINE.indexOf('\n  }\n', i) + 4); }, line = (n) => new RegExp(`^const ${n} = .*$`, 'm').exec(ENGINE)[0], V = () => new T.Vector3(), Q = () => new T.Quaternion();
  Object.assign(rig, new Function('Vector3', 'Quaternion', 'Matrix4', `${line('CLIP_FIX')}\n${line('HAND_PTS')}\nreturn { HAND_PTS, ${['headHull', 'solveArm', 'clearHead'].map(cut).join(',\n')} };`)(T.Vector3, T.Quaternion, T.Matrix4), {
    ik: { a: V(), b: V(), c: V(), d: V(), n: V(), e: V(), q: Q(), save1: Q(), save2: Q(), bq: Q(), t1: V(), t2: V(), t3: V(), t5: V(), pole: V(), tgt: V() },
    fx: { m: new T.Matrix4(), mi: new T.Matrix4(), v: V(), u: V(), w: V(), e: V(), s: V(), q: Q(), q2: Q(), pts: [] }, fixStats: { frames: 0, headBefore: 0, headAfter: 0 } }); rig.headHull();
}
const inside = () => { const q = new T.Vector3(), m = new T.Matrix4().copy(bones.Head.matrixWorld).invert(), H = rig.hull; let x = -99; for (const s of ['Left', 'Right']) for (const n of rig.HAND_PTS) { q.setFromMatrixPosition(bones[s + n].matrixWorld).applyMatrix4(m); let d = 99; for (let k = 0; k < H.d.length; k++) d = Math.min(d, H.h[k] - q.dot(H.d[k])); x = Math.max(x, d); } return +(x * bones.Head.matrixWorld.getMaxScaleOnAxis() * 100).toFixed(2); };
const dance = new MusicDance();
const skin = sc.skin ? (await import('./mascot-skin.mjs')).skinMeter(T, model, bones) : null;
const body = dance.choreo ? new BodyLayer(rig) : null, touch = body && !sc.bare && !sc.noArms ? new ContactLayer(rig, body) : null, arms = body && !sc.bare && !sc.noArms ? new ArmLayer(rig) : null;
const grips = arms && GripLayer && !sc.noGrips ? new GripLayer(rig, arms) : null; if (touch && arms) { touch.limits = arms; rig.grips = grips; } rig.contact = touch;
// controls: the hand-over rule (contact.js) with one part of it taken away
if (touch && sc.without === 'contact') sc.noContact = true;
if (touch && sc.without === 'holder') { const f = touch._holder.bind(touch); touch._holder = (a, kind, rec, dt, w) => { if (a.hk !== kind) { a.hk = kind; a.own = rec; a.what = rec && rec.s || null; a.id = rec && rec.id || 0; } f(a, kind, rec, dt, w); }; }
if (touch && sc.without === 'word') { const f = touch._holder.bind(touch); touch._holder = (a, kind, rec, dt, w) => { if (rec) a.id = rec.id || 0; f(a, kind, rec, dt, w); }; }
if (touch && sc.without === 'clock') touch._drop = () => {};
if (sc.weights) {      // the helper bones' share of the skin
  const w = out0.weights = { verts: 0, worst_sum: 0, shared: 0, bad_index: 0 };
  model.traverse((m) => { if (!m.isSkinnedMesh) return; const I = m.geometry.attributes.skinIndex, W = m.geometry.attributes.skinWeight, B = m.skeleton.bones; for (let i = 0; i < I.count; i++) { let t = 0, h = false; for (let k = 0; k < 4; k++) { const x = W.getComponent(i, k), b = B[I.getComponent(i, k)]; t += x; if (!b) w.bad_index++; else if (x > 0 && /Turn\d$/.test(b.name)) h = true; } w.verts++; if (h) w.shared++; w.worst_sum = Math.max(w.worst_sum, Math.abs(t - 1)); } });
}
// what a viewer can see of an arm, read from the joints alone (hinge = the way the sleeve's elbow was made, from the bind pose)
const HINGE = Object.fromEntries(['Left', 'Right'].map((s) => { const f = new T.Vector3(0, 1, 0).applyQuaternion(bones[s + 'ForeArm'].quaternion.clone()); const m = []; model.traverse((o) => { if (o.isSkinnedMesh && !m.length && o.skeleton.bones.includes(bones[s + 'Arm'])) m.push(o.skeleton); }); const k = m[0], a = k.boneInverses[k.bones.indexOf(bones[s + 'Arm'])], b = k.boneInverses[k.bones.indexOf(bones[s + 'ForeArm'])], q = new T.Quaternion(); a.clone().multiply(b.clone().invert()).decompose(new T.Vector3(), q, new T.Vector3()); f.set(0, 1, 0).applyQuaternion(q); return [s, new T.Vector3(0, 1, 0).cross(f).normalize()]; }));
const LAST = {};
// the same pose solved by a layer that remembers nothing: degrees between its hand and the one shown
function fresh() { return arms.arms.map((a) => {      // (how firmly contact.js holds the hand is part of the question, not a memory)
  const sv = [a.up, a.lo, a.hd, a.th, a.u0, a.u1, a.u2, a.f1, a.f2].map((b) => [b, b.quaternion.clone()]), st = { room: a.room, roll: a.roll, at: a.at, live: a.live, stats: { ...a.stats } }, hv = [a.h, a.D, a.h0, a.D0].filter(Boolean).map((x) => [x, x.clone()]); for (const [b, q] of before[a.s]) b.quaternion.copy(q); a.up.updateMatrixWorld(true); a.live = false; a.roll = 0; arms.arm(a, 0); const t = a.stats.twist; Object.assign(a, st); for (const [x, y] of hv) x.copy(y); for (const [b, q] of sv) b.quaternion.copy(q); a.up.updateMatrixWorld(true); return Math.abs(a.stats.twist) < Math.abs(t) ? 0 : Math.abs(t - a.stats.twist); }); }      // (0 when the hand shown has it easier than the one without a memory: the elbow did not follow a flip that was over in a moment)
const before = {};
function readArms() {
  const D = 180 / Math.PI, at = (n) => new T.Vector3().setFromMatrixPosition(bones[n].matrixWorld), o = { wrist: [], turn: [], hinge: [], thumb: [], tuck: arms ? arms.arms.map((a) => +(a.tuck || 0).toFixed(4)) : [], tip: [], past: [] };
  for (const [s, g] of [['Left', 1], ['Right', -1]]) {
    const A = at(s + 'Arm'), E = at(s + 'ForeArm'), W = at(s + 'Hand'), u = E.clone().sub(A).normalize(), f = W.clone().sub(E).normalize(), q = new T.Quaternion().setFromRotationMatrix(new T.Matrix4().extractRotation(bones[s + 'Hand'].matrixWorld)), hd = new T.Vector3(0, 1, 0).applyQuaternion(q), palm = new T.Vector3(0, 0, 1).applyQuaternion(q), h = u.clone().cross(f), bent = Math.asin(Math.min(1, h.length())) * D > 25; h.normalize();
    o.wrist.push(f.angleTo(hd) * D);
    const uq = new T.Quaternion().setFromRotationMatrix(new T.Matrix4().extractRotation(bones[s + 'Arm'].matrixWorld)); o.hinge.push(bent ? HINGE[s].clone().applyQuaternion(uq).angleTo(h) * D : null);
    // the palm's turn: bring the hand back in line with the forearm, then read the palm around it
    palm.applyQuaternion(new T.Quaternion().setFromUnitVectors(hd, f)); const n = h.clone().multiplyScalar(g); o.turn.push(bent ? Math.atan2(new T.Vector3().crossVectors(n, palm).dot(f), n.dot(palm)) * D : (LAST[s] || 0)); LAST[s] = o.turn[o.turn.length - 1];
    { const i1 = at(s + 'HandIndex1'), ac = i1.clone().sub(at(s + 'HandPinky1')).normalize(); o.thumb.push(at(s + 'HandThumb4').sub(i1).dot(ac) * 100); }      // cm the thumb's tip stands out beside the index finger
    // the thumb's tip in its own hand's frame (cm), and how far it is past the middle plane of the other hand, where that hand is (cm; 0 = not)
    { const tip = at(s + 'HandThumb4'), other = tip.clone().applyMatrix4(bones[(g > 0 ? 'Right' : 'Left') + 'Hand'].matrixWorld.clone().invert()).multiplyScalar(100); o.tip.push(tip.applyMatrix4(bones[s + 'Hand'].matrixWorld.clone().invert()).multiplyScalar(100).toArray().map((x) => +x.toFixed(2))); o.past.push(Math.abs(other.x) < 6 && other.y > -2 && other.y < 16 && Math.abs(other.z) < 6 ? +Math.max(0, -other.z).toFixed(2) : 0); }
  }
  return o;
}
const FJ = ['Hand', ...['Thumb', 'Index', 'Middle', 'Ring', 'Pinky'].flatMap((f) => [1, 2, 3, 4].map((j) => 'Hand' + f + j))];
function readFingers() {
  const o = { t: +tel.currentTime.toFixed(4), head: new T.Matrix4().multiplyMatrices(modelInv, bones.Head.matrixWorld).elements.map((x) => +x.toFixed(5)), miss: [0, 0] }, r2 = (p) => p.multiplyScalar(100).toArray().map((x) => +x.toFixed(2));
  if (touch && !sc.noContact) { const m = touch.measure(); if (m.miss) o.miss = m.miss.map((x) => +(x * 1000).toFixed(2)); o.held = touch.arms.map((a) => a.kind === 'touch' ? +a.pull.toFixed(3) : 0); }      // held: how much of a hand is on a place of its own (miss is 0 without one)
  for (const s of ['Left', 'Right']) { const inv = bones[s + 'Hand'].matrixWorld.clone().invert(); o[s] = FJ.map((n) => { const p = new T.Vector3().setFromMatrixPosition(bones[s + n].matrixWorld); return [r2(p.clone().applyMatrix4(modelInv)), r2(p.clone().applyMatrix4(inv))]; }); }
  return o;
}
if (sc.force) dance.choreo.force(sc.force);
const voiceAt = sc.voice || [];
const tel = { active: true, track: 'sim.mp3', meta: sc.meta, bass: 0.55, subBass: 0.6, lowMid: 0.3, mid: 0.3, highMid: 0.2, treble: 0.2, fullBass: 0.55, energy: sc.energy, isBeat: false, beatCount: 0, bpm: sc.bpm, currentTime: sc.start ?? 10, duration: sc.duration || 180 };
globalThis.window = { __musicTelemetry: tel };
let seed = sc.seed ?? 1234567; Math.random = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 4294967296; };

const FPS = sc.fps || 30, dt = 1 / FPS, lead = Math.round(sc.lead * FPS), meas = Math.round(sc.seconds * FPS);
const SHOT = { on: '', to: '', w: 0 };
const names = ['Hips', 'Spine', 'Spine1', 'Spine2', 'Neck', 'Head', 'LeftShoulder', 'RightShoulder', 'LeftArm', 'RightArm', 'LeftForeArm', 'RightForeArm', 'LeftHand', 'RightHand',
  'LeftUpLeg', 'RightUpLeg', 'LeftLeg', 'RightLeg', 'LeftFoot', 'RightFoot', 'LeftToeBase', 'RightToeBase', 'LeftToe_End', 'RightToe_End'];
const out = { pos: Object.fromEntries(names.map((n) => [n, []])), capture: [], weight: [], rate: [], loopw: [], active: [], headYaw: [], headPitch: [], style: '' };
const v = new T.Vector3(); let lastBeat = -1;
const clipPose = [];
const hipClip = bones.Hips.position.clone();
for (const n of body ? Object.keys(bones) : names) if (bones[n]) clipPose.push([bones[n], bones[n].quaternion.clone()]);
const scaleToM = 1;   // the GLB is in metres
model.updateMatrixWorld(true); modelInv.copy(model.matrixWorld).invert();
// the soles and the fronts of the legs, taken from the figure at rest
const mp = (b) => new T.Vector3().setFromMatrixPosition(b.matrixWorld).applyMatrix4(modelInv), mq = (b) => new T.Quaternion().setFromRotationMatrix(new T.Matrix4().copy(modelInv).multiply(b.matrixWorld).extractRotation(new T.Matrix4().copy(modelInv).multiply(b.matrixWorld)));
const pin = (b, x, z) => [b, b.worldToLocal(new T.Vector3(x, 0, z).applyMatrix4(model.matrixWorld))], legRest = Object.fromEntries(['Left', 'Right'].map((s) => {
  const a = mp(bones[s + 'Foot']), t = mp(bones[s + 'ToeBase']), e = mp(bones[s + 'Toe_End']), front = (b) => new T.Vector3(0, 0, 1).applyQuaternion(mq(b).invert());
  return [s, { sole: [pin(bones[s + 'Foot'], a.x, a.z - 0.05), pin(bones[s + 'Foot'], (a.x + t.x) / 2, (a.z + t.z) / 2), pin(bones[s + 'ToeBase'], t.x, t.z), pin(bones[s + 'ToeBase'], e.x, e.z)], thigh: front(bones[s + 'UpLeg']), shin: front(bones[s + 'Leg']), last: null }];
}));
const readLegs = () => ['Left', 'Right'].map((s) => {
  const R = legRest[s], h = mp(bones[s + 'UpLeg']), kn = mp(bones[s + 'Leg']), a = mp(bones[s + 'Foot']), sole = R.sole.map(([b, p]) => p.clone().applyMatrix4(b.matrixWorld).applyMatrix4(modelInv));
  const low = Math.min(...sole.map((p) => p.y)) * 100, axis = a.clone().sub(h).normalize(), knee = kn.clone().sub(h); knee.addScaledVector(axis, -knee.dot(axis));
  const off = (b, front, from, to) => { const ax = to.clone().sub(from).normalize(), f = front.clone().applyQuaternion(mq(b)), w = knee.clone(); f.addScaledVector(ax, -f.dot(ax)); w.addScaledVector(ax, -w.dot(ax)); return Math.round(f.angleTo(w) * 180 / Math.PI); };
  const slid = R.last ? Math.min(...sole.map((p, i) => Math.hypot(p.x - R.last[i].x, p.z - R.last[i].z))) * 100 : 0; R.last = sole;
  const toe = mp(bones[s + 'Toe_End']).sub(a), apart = Math.abs(Math.atan2(toe.x * knee.z - toe.z * knee.x, toe.x * knee.x + toe.z * knee.z)) * 180 / Math.PI;
  return [+low.toFixed(2), knee.length() > 0.03 ? off(bones[s + 'UpLeg'], R.thigh, h, kn) : null, knee.length() > 0.03 ? off(bones[s + 'Leg'], R.shin, kn, a) : null, +slid.toFixed(2), knee.length() > 0.03 ? Math.round(apart) : null];
});
for (let k = 0; k < lead + meas; k++) {
  for (const ev of sc.events || []) if (ev.at === k) { Object.assign(tel, ev.set || {}); if (ev.force !== undefined) dance.choreo.force(ev.force); if (ev.shot !== undefined) SHOT.to = ev.shot || ''; }
  const t = k * dt; tel.currentTime = (sc.start ?? 10) + t; const b = Math.floor(t * sc.bpm / 60); tel.isBeat = b !== lastBeat; if (tel.isBeat) { tel.beatCount = b + 1; lastBeat = b; }
  if (k === 1 && (sc.lyrics || sc.cues)) await new Promise((r) => setTimeout(r, 30));      // the two files arrive
  dance.step(dt, voiceAt.some(([a, b]) => k >= a && k < b), rig);
  if (rig.cap) rig.cap.drive(dt, rig.oneShot);
  for (const [bn, q] of clipPose) bn.quaternion.copy(q);   // engine.js: the joints the pose layer writes go back to last frame's clip pose,
  if (body) bones.Hips.position.copy(hipClip);
  if (sc.shot) { tel.active = false; const a = rig.oneShot || (rig.oneShot = mixer.clipAction(clips.get(sc.shot)).setLoop(T.LoopOnce, 1)); a.clampWhenFinished = true; if (k === lead) a.reset().play(); const s = (k - lead) * dt, D = a.getClip().duration, w = k < lead ? 0 : Math.max(0, Math.min(1, s / 0.35, (D - s) / 0.35)); a.setEffectiveWeight(w); loop.setEffectiveWeight(1 - w); }
  // gestures that come and go in between, as engine.js fades them: { at, shot: clip } and { at, shot: null }
  if (SHOT.on || SHOT.to) { if (SHOT.to && SHOT.to !== SHOT.on) { if (rig.oneShot) rig.oneShot.stop(); SHOT.on = SHOT.to; rig.oneShot = mixer.clipAction(clips.get(SHOT.on)).setLoop(T.LoopRepeat); rig.oneShot.reset().play(); } SHOT.w = Math.max(0, Math.min(1, SHOT.w + (SHOT.to ? dt : -dt) / (sc.fade || 0.35))); rig.oneShot.setEffectiveWeight(SHOT.w); loop.setEffectiveWeight((1 - (rig.cap ? rig.cap.e : 0)) * (1 - SHOT.w)); if (!SHOT.w && !SHOT.to) { rig.oneShot.stop(); rig.oneShot = null; SHOT.on = ''; } }
  mixer.update(dt); hipClip.copy(bones.Hips.position);                      // then the clip, then the layer again
  for (const [bn, q] of clipPose) q.copy(bn.quaternion);
  model.updateMatrixWorld(true); modelInv.copy(model.matrixWorld).invert();
  if (body) {
    body.readClip(); const lw = loop.getEffectiveWeight(), P = pose.fade(pose.copy(blended, dance.pose || pose.zero(still)), dance.pose ? dance.danceW : 0);
    if (!sc.bare) body.apply(P, dt, { clip: rig.cap && rig.cap.e > 0.002 && rig.cap.cur ? rig.cap.cur.getClip().name : '', fading: (lw > 0.02 && lw < 0.98) || !!(rig.cap && rig.cap.cur && rig.cap.changing), arms: 1, calm: dance.danceW * (sc.calm ?? dance.calm ?? 0) });
    if (!sc.bare && dance.performer) dance.performer.applyFingers(body, P, dance.danceW);
    if (sc.look) { rig.rot(bones.Head, Y, sc.look[0] * Math.PI / 180); rig.rot(bones.Head, X, sc.look[1] * Math.PI / 180); }      // the head turned and nodded by so much on top (deg)
    if (sc.guard) { model.updateMatrixWorld(true); rig.clearHead(); }
    if (arms) { model.updateMatrixWorld(true); const cw = rig.oneShot ? rig.oneShot.getEffectiveWeight() : 0; if (grips) grips.apply(sc.shot || SHOT.on, cw, dt); if (touch && !sc.noContact) touch.apply(dt, { clip: sc.shot || SHOT.on, weight: cw, flat: P.flat, clap: P.clap, touch: dance.danceW * (1 - cw) > 0.5 ? dance.touch : null }); if (sc.fresh) for (const a of arms.arms) before[a.s] = [a.up, a.lo, a.hd, a.th].map((b) => [b, b.quaternion.clone()]); arms.update(dt); if (sc.fresh) (out.fresh || (out.fresh = [])).push(fresh()); if (touch && !sc.noContact) for (let i = 0; i < 4 && touch.settle(i); i++) arms.update(0, true); if (sc.guard && touch) { rig.clearHead(true); arms.update(0, true); } if (touch && !sc.noContact && touch.shown) touch.shown(dt); if (sc.guard) { model.updateMatrixWorld(true); (out.inside || (out.inside = [])).push(inside()); } if (sc.hands && touch) { model.updateMatrixWorld(true); (out.hands || (out.hands = [])).push([touch.arms.map((a) => { const p = new T.Vector3().setFromMatrixPosition(a.hd.matrixWorld).applyMatrix4(modelInv), q = new T.Vector3().setFromMatrixPosition(a.tip.matrixWorld).applyMatrix4(modelInv); return [p.x, p.y, p.z, q.x, q.y, q.z].map((x) => +(x * 100).toFixed(2)); }), touch.arms.map((a) => a.kind), touch.arms.map((a) => +a.t.toFixed(3)), +touch.pr.t.toFixed(3)]); } if (sc.fingers) { model.updateMatrixWorld(true); (out.fingers || (out.fingers = [])).push(readFingers()); } if (sc.contact) { const m = touch.measure(); (out.touch || (out.touch = [])).push({ palms: +(m.palms * 100).toFixed(2), hip: m.hip.map((x) => +(x * 100).toFixed(2)), pair: +m.pair.toFixed(3), hipW: m.hipW.map((x) => +x.toFixed(3)), clap: +(P.clap || 0).toFixed(3) }); } if (sc.twice) arms.update(0, true); }
    if (sc.arms) { model.updateMatrixWorld(true); (out.joints || (out.joints = [])).push(readArms()); }
    if (sc.arms && dance.performer) { const Q = dance.performer, c = Q.cur; (out.sign || (out.sign = [])).push(c && dance.choreo.pw > 0.5 ? [c.g, c.m, +(Q.t - c.h).toFixed(3)] : null); }      // the sign, the hand that leads it (+1 left), seconds since it landed
    (out.move || (out.move = [])).push(dance.choreo.move);
  } else if (dance.danceW > 0.004) dance.applyPose(rig, X, Y, Z);
  model.updateMatrixWorld(true);
  {
    if (sc.legs) (out.legs || (out.legs = [])).push(readLegs());
    for (const n of names) { v.setFromMatrixPosition(bones[n].matrixWorld).applyMatrix4(modelInv); out.pos[n].push([+v.x.toFixed(5), +v.y.toFixed(5), +v.z.toFixed(5)]); }
    { const f = new T.Vector3(0, 0, 1).transformDirection(bones.Head.matrixWorld).transformDirection(modelInv); out.headYaw.push(Math.atan2(f.x, f.z) * 180 / Math.PI); out.headPitch.push(Math.asin(Math.max(-1, Math.min(1, f.y))) * 180 / Math.PI); }
    if (sc.hulls) { let a = -9, b = -9, an = '', bn = ''; for (const s of ['Left', 'Right']) for (const j of HANDPTS) { v.setFromMatrixPosition(bones[s + j].matrixWorld); const x = headHull.depth(v) * 100, y = chestHull.depth(v) * 100; if (x > a) { a = x; an = s + j; } if (y > b) { b = y; bn = s + j; } } let c = -9; for (const s of ['Left', 'Right']) c = Math.max(c, chestHull.depth(v.setFromMatrixPosition(bones[s + 'ForeArm'].matrixWorld)) * 100); (out.elbowInChest || (out.elbowInChest = [])).push(+c.toFixed(2)); (out.inHead || (out.inHead = [])).push(+a.toFixed(2)); (out.inChest || (out.inChest = [])).push(+b.toFixed(2)); }
    if (skin) (out.skin || (out.skin = [])).push(skin());
    if (dance.performer) (out.gesture || (out.gesture = [])).push(dance.choreo.pw > 0.5 ? dance.performer.gesture : '');
    out.capture.push(dance.capture); out.loopw.push(+loop.getEffectiveWeight().toFixed(3)); out.active.push(dance.active); out.weight.push(rig.cap ? +rig.cap.e.toFixed(3) : 0); (out.offbeat || (out.offbeat = [])).push(rig.cap && rig.cap.cur && rig.cap.beat ? +rig.cap.off.toFixed(3) : null); out.rate.push(rig.cap ? +rig.cap.curRate.toFixed(3) : 1);
  }
}
Object.assign(out, out0); out.style = dance.style; out.state = dance.state();

const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2], len = (a) => Math.hypot(a[0], a[1], a[2]);
// ---- metrics (what a viewer sees: ranges of motion of the body while the song plays) ----
// biggest single-frame jump of any tracked joint over the WHOLE run (fade-in, clip switches, loop points included), cm
let maxStep = 0, maxStepAt = -1;
for (const nm of names) for (let i = 1; i < out.pos[nm].length; i++) { const d = len(sub(out.pos[nm][i], out.pos[nm][i - 1])) * 100; if (d > maxStep) { maxStep = d; maxStepAt = i; out.max_step_joint = nm; } }
out.max_step_cm = maxStep; out.max_step_frame = maxStepAt;
const cut = (a) => a.slice(lead);
for (const nm of names) out.pos[nm] = cut(out.pos[nm]);
out.capture_all = out.capture; out.capture = cut(out.capture); out.weight_all = out.weight; out.weight = cut(out.weight); out.loopw_all = out.loopw; out.rate = cut(out.rate); out.headPitch = cut(out.headPitch); out.headYaw = cut(out.headYaw);
const P = out.pos, n = P.Hips.length, DEGR = 180 / Math.PI;
const range = (arr) => Math.max(...arr) - Math.min(...arr);
function unwrap(a) { const o = [a[0]]; for (let i = 1; i < a.length; i++) { let d = a[i] - a[i - 1]; while (d > Math.PI) d -= 2 * Math.PI; while (d < -Math.PI) d += 2 * Math.PI; o.push(o[i - 1] + d); } return o; }
const col = (nm, f) => P[nm].map((_, i) => f(i));
const knee = (s) => col(s + 'Leg', (i) => 180 - Math.acos(Math.max(-1, Math.min(1, dot(sub(P[s + 'UpLeg'][i], P[s + 'Leg'][i]), sub(P[s + 'Foot'][i], P[s + 'Leg'][i])) / (len(sub(P[s + 'UpLeg'][i], P[s + 'Leg'][i])) * len(sub(P[s + 'Foot'][i], P[s + 'Leg'][i])))))) * DEGR);
const hipLine = col('Hips', (i) => sub(P.LeftUpLeg[i], P.RightUpLeg[i]));
const shLine = col('Hips', (i) => sub(P.LeftShoulder[i], P.RightShoulder[i]));
const yawH = unwrap(hipLine.map((h) => Math.atan2(-h[2], h[0]))), yawS = unwrap(shLine.map((h) => Math.atan2(-h[2], h[0])));
const spine = col('Hips', (i) => sub(P.Spine2[i], P.Spine[i]));
const M = {};
M.hips_range_cm = { x: range(P.Hips.map((p) => p[0])) * 100, y: range(P.Hips.map((p) => p[1])) * 100, z: range(P.Hips.map((p) => p[2])) * 100 };
M.knee_flex_range_deg = Math.min(range(knee('Left')), range(knee('Right')));
M.spine_bend_range_deg = range(spine.map((s) => Math.atan2(s[2], s[1]))) * DEGR;
M.waist_twist_range_deg = range(yawS.map((y, i) => y - yawH[i])) * DEGR;
M.pelvis_yaw_range_deg = range(yawH) * DEGR;
M.pelvis_roll_range_deg = range(hipLine.map((h) => Math.atan2(h[1], h[0]))) * DEGR;
const FL = 0.0315, THR = 0.02; let slide = [], drift = 0, down = 0;
for (const s of ['Left', 'Right']) {
  const g = P[s + 'ToeBase'].map((b, i) => Math.min(b[1], P[s + 'Toe_End'][i][1]) < FL + THR);
  for (let i = 0; i < n - 1; i++) if (g[i] && g[i + 1]) slide.push(Math.hypot(P[s + 'ToeBase'][i + 1][0] - P[s + 'ToeBase'][i][0], P[s + 'ToeBase'][i + 1][2] - P[s + 'ToeBase'][i][2]) * 30);
  for (let i = 0; i < n;) { if (!g[i]) { i++; continue; } let j = i; while (j + 1 < n && g[j + 1]) j++; let m = 0; for (let k = i; k <= j; k++) m = Math.max(m, Math.hypot(P[s + 'ToeBase'][k][0] - P[s + 'ToeBase'][i][0], P[s + 'ToeBase'][k][2] - P[s + 'ToeBase'][i][2])); drift = Math.max(drift, m); i = j + 1; }
  down += g.filter(Boolean).length;
}
slide.sort((a, b) => a - b);
M.foot_slide_p99_mps = slide.length ? slide[Math.floor(slide.length * 0.99)] : 0;
M.planted_drift_max_cm = drift * 100;
M.min_toe_height_cm = Math.min(...['Left', 'Right'].flatMap((s) => P[s + 'ToeBase'].map((b, i) => Math.min(b[1], P[s + 'Toe_End'][i][1])))) * 100;
out.metrics = M;
if (!sc.raw) delete out.pos;
process.stdout.write(JSON.stringify(out));

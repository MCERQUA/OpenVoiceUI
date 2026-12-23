// The suited body: takes the unpacked character (skeleton, clips, monitor, screen stay as they are), drops the old Body / Hands / Accent
// meshes and adds the fitted suit from fit.py, plus the stand under the monitor, a breast pocket with a folded square and a watch.
//   node build-body.mjs <unpacked.glb> <body.json> <color.webp> <normal.webp> <out.glb>     (cwd = scratch dir with the pinned deps of add-pbr-ao.mjs)
// Order: unpack.mjs -> extract.py (Blender) -> texture.py -> fit.py -> build-body.mjs. The scan is Microsoft Rocketbox "Business_Male_03" (MIT, see src/face/mascot/NOTICE-body.md).
import { createRequire as _cr } from 'module'; import path from 'path'; import fs from 'fs';
const _req = _cr(path.resolve('package.json'));   // the pinned deps in the cwd
const { NodeIO } = _req('@gltf-transform/core'), { ALL_EXTENSIONS } = _req('@gltf-transform/extensions'), { dedup, prune, meshopt } = _req('@gltf-transform/functions');
const { MeshoptDecoder, MeshoptEncoder } = _req('meshoptimizer'), THREE = _req('three'), { MeshBVH } = _req('three-mesh-bvh');
await MeshoptDecoder.ready; await MeshoptEncoder.ready;
const [raw, bj, colF, nrmF, out] = process.argv.slice(2), B = JSON.parse(fs.readFileSync(bj));
const io = new NodeIO().registerExtensions(ALL_EXTENSIONS).registerDependencies({ 'meshopt.decoder': MeshoptDecoder, 'meshopt.encoder': MeshoptEncoder });
const doc = await io.read(raw), root = doc.getRoot(), buf = root.listBuffers()[0], node = (n) => root.listNodes().find((x) => x.getName() === n);
for (const x of root.listNodes()) if (x.getMesh() && !['Monitor', 'Screen'].includes(x.getName())) { x.getMesh().dispose(); x.dispose(); }      // the old body, whichever version it was
for (const [k, t] of Object.entries(B.trans)) node(k).setTranslation(t);
const tex = (n, f) => doc.createTexture(n).setMimeType('image/webp').setImage(new Uint8Array(fs.readFileSync(f)));
const T = tex('T_Suit_Color', colF), Nm = tex('T_Suit_Normal', nrmF);
const M = (n, c, r, map, nrm, ds) => { const m = doc.createMaterial(n).setBaseColorFactor([...c, 1]).setRoughnessFactor(r).setMetallicFactor(0).setDoubleSided(!!ds); if (map) m.setBaseColorTexture(T); if (nrm) m.setNormalTexture(Nm); return m; };
const mats = { Body: M('Body', [1, 1, 1], 0.86, 1, 1), Shirt: M('Shirt', [1, 1, 1], 0.72, 1, 1), Accent: M('Accent', [1, 1, 1], 0.42, 1, 1, 1), Skin: M('Skin', [1, 1, 1], 0.5, 1, 1), Shoes: M('Shoes', [1, 1, 1], 0.24, 1, 1),
  Metal: M('Metal', [1, 1, 1], 0.28, 0, 0) }; mats.Metal.setMetallicFactor(1);
// ── added parts: stand (neck), breast pocket with a folded square, watch ──
const TIE = [0.44, 0.879], CLOTH = [0.62, 0.70], STEEL = [0.62, 0.63, 0.66];      // texels: plain tie silk, plain jacket cloth
const names = B.jointNames, J = (n) => names.indexOf(n), add = (part, geo, w, tone, uv) => {
  const g = geo.index ? geo : geo, P = g.attributes.position, N = g.attributes.normal, d = B.parts[part] || (B.parts[part] = { pos: [], nor: [], uv: [], joints: [], weights: [], index: [] }), T0 = tone || [1, 1, 1], base = d.pos.length / 3, v = new THREE.Vector3();
  for (let i = 0; i < P.count; i++) { v.fromBufferAttribute(P, i); d.pos.push(v.x, v.y, v.z); d.nor.push(N.getX(i), N.getY(i), N.getZ(i)); d.uv.push(...(uv || [0.5, 0.5])); (d.tone || (d.tone = {}))[base + i] = T0; const q = w(v); d.joints.push(...q[0]); d.weights.push(...q[1]); }
  for (let i = 0; i < g.index.count; i++) d.index.push(base + g.index.getX(i));
};
const nk = J('Neck'), s2 = J('Spine2'), hd = J('Head') < 0 ? (names.push('Head'), names.length - 1) : J('Head');
const prof = [[0.0, 1.500], [0.056, 1.500], [0.055, 1.512], [0.049, 1.524], [0.044, 1.54], [0.044, 1.575], [0.052, 1.583], [0.052, 1.60], [0.044, 1.608], [0.044, 1.66]].map((p) => new THREE.Vector2(...p));
{ const g = new THREE.LatheGeometry(prof, 32); g.translate(0, 0, -0.004); add('Metal', g, (v) => { const u = Math.min(1, Math.max(0, (v.y - 1.515) / 0.06)), k = u * u * (3 - 2 * u), h = Math.min(1, Math.max(0, (v.y - 1.58) / 0.05)); return [[s2, nk, hd, 0], [1 - k, k * (1 - h), k * h, 0]]; }, [0.16, 0.165, 0.18]); }
const bvhOf = (parts, f) => { const t = []; for (const p of parts) { const d = B.parts[p]; for (let i = 0; i < d.index.length; i += 3) { if (f && !f(d, d.index[i])) continue; for (let k = 0; k < 3; k++) { const j = d.index[i + k] * 3; t.push(d.pos[j], d.pos[j + 1], d.pos[j + 2]); } } } const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(t), 3)); return new MeshBVH(g); };
{ // pocket: x 0.075..0.155 on his left chest, y 1.315; the cloth is laid on the jacket by looking at it from the front
  const jacket = bvhOf(['Body']), ray = new THREE.Ray(), D = B.parts.Body, near = (v) => { let b = 0, m = 1e9; for (let i = 0; i < D.pos.length; i += 3) { const d = (D.pos[i] - v.x) ** 2 + (D.pos[i + 1] - v.y) ** 2 + (D.pos[i + 2] - v.z) ** 2; if (d < m) { m = d; b = i / 3; } } return [D.joints.slice(b * 4, b * 4 + 4), D.weights.slice(b * 4, b * 4 + 4)]; };
  const zr = (x, y) => { ray.origin.set(x, y, 1); ray.direction.set(0, 0, -1); const h = jacket.raycastFirst(ray, THREE.DoubleSide); return h ? h.point.z : 0; };
  // one weight for the whole square and its pocket (chest only), so a raised arm does not pull it out of shape
  const q0 = near(new THREE.Vector3(0.118, 1.315, zr(0.118, 1.315))), aw = new Set(names.map((n, i) => (/Arm|Hand|Shoulder/.test(n) ? i : -1))), w0 = q0[1].map((w, k) => (aw.has(q0[0][k]) ? 0 : w)), sw = w0.reduce((a, b) => a + b, 0), one = () => [q0[0], w0.map((w) => w / sw)];
  let zz = zr; const lay = (x0, x1, y0, y1, nx, ny, top, off) => { const pos = [], idx = []; for (let j = 0; j <= ny; j++) for (let i = 0; i <= nx; i++) { const u = i / nx, w = j / ny, x = x0 + (x1 - x0) * u, y = y0 + (top(u) - y0 + (y1 - y1)) * w + (x - x0) * 0.10; pos.push(x, y, zz(x, y) + off(u, w)); } for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) { const a = j * (nx + 1) + i; idx.push(a, a + 1, a + nx + 2, a, a + nx + 2, a + nx + 1); } const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); g.setIndex(idx); g.computeVertexNormals(); return g; };
  const PL = (() => { let n = 0, sx = 0, sy = 0, sz = 0, q = []; for (let i = 0; i <= 6; i++) for (let j = 0; j <= 6; j++) { const x = 0.084 + 0.07 * i / 6, y = 1.295 + 0.055 * j / 6, v = zr(x, y); q.push([x, y, v]); sx += x; sy += y; sz += v; n++; } sx /= n; sy /= n; sz /= n; let a = 0, b = 0, c = 0, d = 0, e = 0; for (const [x, y, v] of q) { a += (x - sx) ** 2; b += (x - sx) * (y - sy); c += (y - sy) ** 2; d += (x - sx) * (v - sz); e += (y - sy) * (v - sz); } const D = a * c - b * b, kx = (d * c - e * b) / D, ky = (e * a - d * b) / D; let up = 0; for (const [x, y, v] of q) up = Math.max(up, v - (sz + kx * (x - sx) + ky * (y - sy))); return (x, y) => sz + kx * (x - sx) + ky * (y - sy) + up * 0.8; })(); zz = PL;
  const X0 = 0.080, X1 = 0.158, Y = 1.302, tri = (u, c, w) => Math.max(0, 1 - Math.abs(u - c) / w), fold = (c, w, h, z0) => lay(X0 + 0.005, X1 - 0.005, Y + 0.002, 0, 40, 10, (u) => Y + 0.006 + h * Math.min(0.94, tri(u, c, w)), (u, k) => z0 + 0.0035 * k + 0.0022 * Math.cos((u - c) * 9) * k);
  add('Accent', fold(0.66, 0.50, 0.046, 0.0022), one, [0.62, 0.62, 0.62], TIE); add('Accent', fold(0.32, 0.46, 0.040, 0.0040), one, [0.62, 0.62, 0.62], TIE);
  add('Body', lay(X0, X1, Y - 0.008, 0, 14, 4, () => Y + 0.013, (u, w) => 0.0068 * Math.min(1, 6 * Math.min(u, 1 - u)) * Math.min(1, 6 * w) - 0.002 * (u < 0.01 || u > 0.99 || w < 0.01 ? 1 : 0)), one, null, CLOTH); }
{ // watch on the left wrist, just out of the cuff
  const W = new THREE.Vector3(...B.watch.p), ax = new THREE.Vector3(...B.watch.d).normalize(), nrm = new THREE.Vector3(...B.watch.n).normalize(), q = new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().makeBasis(new THREE.Vector3().crossVectors(ax, nrm), ax, nrm)), hand = J('LeftHand'), fa = J('LeftForeArm'), w = () => [[hand, fa, 0, 0], [0.8, 0.2, 0, 0]];
  const place = (g) => { g.applyQuaternion(q); g.translate(W.x, W.y, W.z); return g; }, rx = B.watch.rx, rz = B.watch.rz;
  const band = new THREE.TorusGeometry(1, 0.13, 8, 40); band.rotateX(Math.PI / 2); { const p = band.attributes.position; for (let i = 0; i < p.count; i++) { const x = p.getX(i), y = p.getY(i), z0 = p.getZ(i), r = Math.hypot(x, z0), k = (r - 1) / 0.13; p.setXYZ(i, x / r * (rx + k * 0.0022), y / 0.13 * 0.0085, z0 / r * (rz + k * 0.0022)); } band.computeVertexNormals(); } add('Metal', place(band), w, STEEL);
  const cs = new THREE.CylinderGeometry(0.0165, 0.0175, 0.008, 32); cs.rotateX(Math.PI / 2); cs.translate(0, 0, rz + 0.003); add('Metal', place(cs), w, STEEL); const dl = new THREE.CylinderGeometry(0.0138, 0.0138, 0.0012, 32); dl.rotateX(Math.PI / 2); dl.translate(0, 0, rz + 0.0074); add('Metal', place(dl), w, [0.012, 0.016, 0.03]); }
// ── occlusion: arms and body shade themselves, not each other (the arms move) ──
const armJ = new Set(names.map((n, i) => (/Arm|Hand/.test(n) ? i : -1)).filter((i) => i >= 0)), armW = (d, i) => { let s = 0; for (let k = 0; k < 4; k++) if (armJ.has(d.joints[i * 4 + k])) s += d.weights[i * 4 + k]; return s; };
const all = Object.keys(B.parts), bT = bvhOf(all, (d, i) => armW(d, i) < 0.5), bA = bvhOf(all, (d, i) => armW(d, i) >= 0.5), RAYS = 128, FAR = 0.16, dirs = [];
for (let i = 0; i < RAYS; i++) { let b = i, r = 0, f = 0.5; while (b) { r += f * (b & 1); b >>= 1; f /= 2; } const u = (i + 0.5) / RAYS, s = Math.sqrt(u), a = r * Math.PI * 2; dirs.push([s * Math.cos(a), s * Math.sin(a), Math.sqrt(1 - u)]); }
const ray = new THREE.Ray(), n = new THREE.Vector3(), t = new THREE.Vector3(), bt = new THREE.Vector3();
const occ = (bvh, d, i) => { n.fromArray(d.nor, i * 3).normalize(); t.set(Math.abs(n.x) > 0.8 ? 0 : 1, Math.abs(n.x) > 0.8 ? 1 : 0, 0).cross(n).normalize(); bt.crossVectors(n, t); ray.origin.fromArray(d.pos, i * 3).addScaledVector(n, 0.003); let o = 0; for (const e of dirs) { ray.direction.set(0, 0, 0).addScaledVector(t, e[0]).addScaledVector(bt, e[1]).addScaledVector(n, e[2]); const h = bvh.raycastFirst(ray, THREE.DoubleSide, 0, FAR); if (h) { const k = 1 - h.distance / FAR; o += k * (2 - k); } } return 1 - o / RAYS; };
// ── skin + meshes ──
const joints = root.listSkins()[0].listJoints(), jn = joints.map((j) => j.getName()), inv = new Float32Array(joints.length * 16); joints.forEach((j, i) => { const m = new THREE.Matrix4().fromArray(j.getWorldMatrix()).invert(); m.toArray(inv, i * 16); });
const acc = (ty, a, nz) => doc.createAccessor().setType(ty).setArray(a).setNormalized(!!nz).setBuffer(buf), skin = doc.createSkin('Suit').setInverseBindMatrices(acc('MAT4', inv)); joints.forEach((j) => skin.addJoint(j));
const map = names.map((x) => jn.indexOf(x)); if (map.includes(-1)) throw new Error('joint'); const scene = root.listScenes()[0]; let tris = 0;
for (const [p, d] of Object.entries(B.parts)) {
  const N = d.pos.length / 3, col = new Uint8Array(N * 4); for (let i = 0; i < N; i++) { const w = armW(d, i), a = (w < 0.98 ? occ(bT, d, i) * (1 - w) : 0) + (w > 0.02 ? occ(bA, d, i) * w : 0), c = Math.round(255 * Math.min(1, Math.max(0.14, a / Math.max(1e-6, (w < 0.98 ? 1 - w : 0) + (w > 0.02 ? w : 0))))); const q = (d.tone && d.tone[i]) || [1, 1, 1]; col.set([c * q[0], c * q[1], c * q[2], 255], i * 4); }
  const pr = doc.createPrimitive().setMaterial(mats[p]).setIndices(acc('SCALAR', new Uint16Array(d.index))).setAttribute('POSITION', acc('VEC3', new Float32Array(d.pos))).setAttribute('NORMAL', acc('VEC3', new Float32Array(d.nor))).setAttribute('TEXCOORD_0', acc('VEC2', new Float32Array(d.uv)))
    .setAttribute('COLOR_0', acc('VEC4', col, 1)).setAttribute('JOINTS_0', acc('VEC4', new Uint8Array(d.joints.map((j, k) => (d.weights[k] > 0 ? map[j] : 0))))).setAttribute('WEIGHTS_0', acc('VEC4', new Float32Array(d.weights)));
  const nm = p === 'Skin' ? 'Hands' : p; const nd = doc.createNode(nm).setMesh(doc.createMesh(nm).addPrimitive(pr)).setSkin(skin); scene.addChild(nd); tris += d.index.length / 3;
}
await doc.transform(prune({ keepAttributes: true, keepLeaves: true }), dedup(), meshopt({ encoder: MeshoptEncoder, level: 'medium' }));
if (tris < 10000) throw new Error('the suit was not added: ' + tris + ' triangles');
await io.write(out, doc); console.log('out', fs.statSync(out).size, 'new tris', tris, 'clips', root.listAnimations().length, 'meshes', root.listNodes().filter((x) => x.getMesh()).map((x) => x.getName()).join(' '));

// rev12: put the suit / monitor surface maps back into the shipped mascot GLB and bake soft occlusion into its vertices.
//   node <repo>/tools/face-mascot/add-pbr-ao.mjs <shipped.glb> <rev10-ktx-source.glb> <out.glb>     (cwd = scratch dir with the pinned deps)
//   deps: those of make-glb.mjs + three-mesh-bvh@0.9.1
// - geometry, skin, UVs, base colours and every clip of the shipped file are kept as they are
// - T_Body_Normal (1024) + T_Body_ORM (512) + T_CRT_Roughness (512) come from the KTX2 source, re-encoded as WebP
// - COLOR_0 = ambient occlusion baked per vertex in the bind pose (arms out, so no arm shadow is burnt into the jacket).
//   It costs nothing per frame.
import { createRequire as _cr } from 'module';
import path from 'path';
import fs from 'fs';
const _req = _cr(path.resolve('package.json'));
const { NodeIO } = _req('@gltf-transform/core');
const { ALL_EXTENSIONS } = _req('@gltf-transform/extensions');
const { meshopt, dedup } = _req('@gltf-transform/functions');
const { MeshoptDecoder, MeshoptEncoder } = _req('meshoptimizer');
const sharp = _req('sharp');
const THREE = _req('three');
const { MeshBVH } = _req('three-mesh-bvh');
const decodeKtx2 = _cr(import.meta.url)('./basis.cjs');
const [shipped, source, out] = process.argv.slice(2);
await MeshoptDecoder.ready; await MeshoptEncoder.ready;
const io = new NodeIO().registerExtensions(ALL_EXTENSIONS).registerDependencies({ 'meshopt.decoder': MeshoptDecoder, 'meshopt.encoder': MeshoptEncoder });
const doc = await io.read(shipped), src = await io.read(source);
const root = doc.getRoot(), buf = root.listBuffers()[0];

// ── maps ──
const srcTex = (re) => src.getRoot().listTextures().find((t) => re.test(t.getName()));
const mat = (n) => root.listMaterials().find((m) => m.getName() === n);
async function graft(re, size, quality) {
  const t = srcTex(re);
  if (!t) throw new Error('source texture missing: ' + re);
  const { w, h, data } = await decodeKtx2(t.getImage());
  const webp = await sharp(Buffer.from(data.buffer, data.byteOffset, data.byteLength), { raw: { width: w, height: h, channels: 4 } })
    .removeAlpha().resize({ width: size, height: size, fit: 'inside', withoutEnlargement: true }).webp({ quality, smartSubsample: true }).toBuffer();
  console.log('tex', t.getName(), w + 'x' + h, '-> webp', webp.length);
  return doc.createTexture(t.getName()).setMimeType('image/webp').setImage(new Uint8Array(webp));
}
const [nrm, orm, crt] = await Promise.all([graft(/^T_Body_Normal/, 1024, 88), graft(/^T_Body_ORM/, 512, 82), graft(/^T_CRT_Body_Roughness/, 512, 82)]);
mat('Body').setNormalTexture(nrm).setMetallicRoughnessTexture(orm).setMetallicFactor(0).setRoughnessFactor(1);
mat('M_CRT_Plastic').setMetallicRoughnessTexture(crt).setRoughnessFactor(1);

// ── occlusion ──
const prims = [];
for (const m of root.listMeshes()) for (const p of m.listPrimitives()) prims.push(p);
const tri = [];
const v = [0, 0, 0];
for (const p of prims) {
  const pos = p.getAttribute('POSITION'), idx = p.getIndices();
  for (let i = 0; i < idx.getCount(); i++) { pos.getElement(idx.getScalar(i), v); tri.push(v[0], v[1], v[2]); }
}
const g = new THREE.BufferGeometry();
g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(tri), 3));
g.computeBoundingBox();
const H = g.boundingBox.max.y - g.boundingBox.min.y;
const bvh = new MeshBVH(g);
const RAYS = 96, FAR = 0.13 * H, BIAS = 0.0022 * H;
const dirs = [];
for (let i = 0; i < RAYS; i++) {      // cosine-weighted hemisphere (Hammersley)
  let b = i, r = 0, f = 0.5; while (b) { r += f * (b & 1); b >>= 1; f /= 2; }
  const u = (i + 0.5) / RAYS, s = Math.sqrt(u), a = r * Math.PI * 2;
  dirs.push([s * Math.cos(a), s * Math.sin(a), Math.sqrt(1 - u)]);
}
const ray = new THREE.Ray(), n = new THREE.Vector3(), t = new THREE.Vector3(), bt = new THREE.Vector3(), o = new THREE.Vector3();
let lo = 1, sum = 0, cnt = 0;
console.log('height', H.toFixed(3), 'tris', tri.length / 9);
for (const p of prims) {
  const pos = p.getAttribute('POSITION'), nor = p.getAttribute('NORMAL'), name = p.getMaterial().getName();
  const N = pos.getCount(), col = new Uint8Array(N * 4);
  for (let i = 0; i < N; i++) {
    let ao = 1;
    if (name !== 'ScreenFace' && name !== 'M_CRT_LED') {
      pos.getElement(i, v); o.fromArray(v); nor.getElement(i, v); n.fromArray(v).normalize();
      t.set(Math.abs(n.x) > 0.8 ? 0 : 1, Math.abs(n.x) > 0.8 ? 1 : 0, 0).cross(n).normalize(); bt.crossVectors(n, t);
      ray.origin.copy(o).addScaledVector(n, BIAS);
      let occ = 0;
      for (const d of dirs) {
        ray.direction.set(0, 0, 0).addScaledVector(t, d[0]).addScaledVector(bt, d[1]).addScaledVector(n, d[2]);
        const h = bvh.raycastFirst(ray, THREE.DoubleSide, 0, FAR);
        if (h) { const k = 1 - h.distance / FAR; occ += k * (2 - k); }
      }
      ao = 1 - occ / RAYS;
    }
    lo = Math.min(lo, ao); sum += ao; cnt++;
    const c = Math.round(255 * Math.min(1, Math.max(0.12, ao)));
    col[i * 4] = col[i * 4 + 1] = col[i * 4 + 2] = c; col[i * 4 + 3] = 255;
  }
  p.setAttribute('COLOR_0', doc.createAccessor().setType('VEC4').setArray(col).setNormalized(true).setBuffer(buf));
}
console.log('ao min', lo.toFixed(3), 'mean', (sum / cnt).toFixed(3));
await doc.transform(dedup(), meshopt({ encoder: MeshoptEncoder, level: 'medium' }));
await io.write(out, doc);
console.log('out', fs.statSync(shipped).size, '->', fs.statSync(out).size, 'clips', root.listAnimations().length);

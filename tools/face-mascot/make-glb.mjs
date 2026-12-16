// Derived GLB for the OpenVoiceUI "mascot-full" face (src/face/mascot/jambot-mascot.glb). Never touches the source file.
// Source: rev10 companion GLB (unfused armpits, fixed UVs, T_Accent_Silk, sha256 13c304d5...).
// Run from a scratch dir with the pinned deps:
//   pnpm add @gltf-transform/core@4.2.1 @gltf-transform/extensions@4.2.1 @gltf-transform/functions@4.2.1 meshoptimizer@0.25.0 sharp@0.34.4 three@0.187.0
//   node <repo>/tools/face-mascot/make-glb.mjs <source.glb> <repo>/src/face/mascot/jambot-mascot.glb 1024
// - keeps all animations intact (43 clips)
// - base colour textures: KTX2/basisu -> WebP at native aspect ratio up to SIZE (no basis transcoder needed in the app)
// - normal / ORM / roughness maps dropped (the face renders Lambert + 1 key light; those maps are unused)
// - geometry untouched (same quantized vertices, same skin); meshopt re-encode of geometry + animation
import { createRequire as _cr } from 'module';
import path from 'path';
const _req = _cr(path.resolve('package.json'));   // the pinned deps in the cwd
const { NodeIO } = _req('@gltf-transform/core');
const { ALL_EXTENSIONS } = _req('@gltf-transform/extensions');
const { prune, dedup, meshopt } = _req('@gltf-transform/functions');
const { MeshoptDecoder, MeshoptEncoder } = _req('meshoptimizer');
const sharp = _req('sharp');
const decodeKtx2 = _cr(import.meta.url)('./basis.cjs');
const [src, out, sizeArg] = process.argv.slice(2);
const SIZE = +sizeArg || 1024;
await MeshoptDecoder.ready; await MeshoptEncoder.ready;
const io = new NodeIO().registerExtensions(ALL_EXTENSIONS).registerDependencies({ 'meshopt.decoder': MeshoptDecoder, 'meshopt.encoder': MeshoptEncoder });
const doc = await io.read(src);
const root = doc.getRoot();
for (const m of root.listMaterials()) {
  m.setNormalTexture(null); m.setMetallicRoughnessTexture(null); m.setOcclusionTexture(null);
}
await doc.transform(prune({ keepAttributes: true, keepLeaves: true }));
for (const t of root.listTextures()) {
  const { w, h, data } = await decodeKtx2(t.getImage());
  const webp = await sharp(Buffer.from(data.buffer, data.byteOffset, data.byteLength), { raw: { width: w, height: h, channels: 4 } })
    .removeAlpha()
    .resize({ width: SIZE, height: SIZE, fit: 'inside', withoutEnlargement: true })
    .webp({ quality: 82 })
    .toBuffer();
  const meta = await sharp(webp).metadata();
  console.log('tex', t.getName(), w + 'x' + h, '->', meta.width + 'x' + meta.height, 'webp', webp.length);
  t.setImage(new Uint8Array(webp)).setMimeType('image/webp');
}
for (const e of [...root.listExtensionsUsed(), ...root.listExtensionsRequired()]) {
  if (e.extensionName === 'KHR_texture_basisu') e.dispose();
}
await doc.transform(dedup(), meshopt({ encoder: MeshoptEncoder, level: 'medium' }));
await io.write(out, doc);
const fs = await import('fs');
console.log('out', out, fs.statSync(out).size, 'anims', root.listAnimations().length);

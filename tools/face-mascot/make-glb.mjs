// Derived GLB for the OpenVoiceUI "mascot-full" face (src/face/mascot/jambot-mascot.glb). Never touches the source file.
// Source: the jam-bot.com companion rev6 (public/mascot/jambot-companion-rev6.glb, 2,319,516 bytes, sha256 4d1d3fa8...).
// Run from a scratch dir with the pinned deps:
//   pnpm add @gltf-transform/core@4.2.1 @gltf-transform/extensions@4.2.1 @gltf-transform/functions@4.2.1 meshoptimizer@0.25.0 sharp@0.34.4 three@0.187.0
//   node <repo>/tools/face-mascot/make-glb.mjs <source.glb> <repo>/src/face/mascot/jambot-mascot.glb 512
// - keeps every clip but `walk` (he stands in one place): 37 of 38 (Mike: "will all his animations?")
// - base colour textures: KTX2/basisu -> WebP (no basis transcoder needed in the app: ~-700 KB of wasm+js not shipped)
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
const SIZE = +sizeArg || 512;
await MeshoptDecoder.ready; await MeshoptEncoder.ready;
const io = new NodeIO().registerExtensions(ALL_EXTENSIONS).registerDependencies({ 'meshopt.decoder': MeshoptDecoder, 'meshopt.encoder': MeshoptEncoder });
const doc = await io.read(src);
const root = doc.getRoot();
for (const a of root.listAnimations()) if (a.getName() === 'walk') a.dispose();   // he stands in one place: no walk
for (const m of root.listMaterials()) {
  m.setNormalTexture(null); m.setMetallicRoughnessTexture(null); m.setOcclusionTexture(null);
}
await doc.transform(prune({ keepAttributes: true, keepLeaves: true }));
for (const t of root.listTextures()) {
  const { w, h, data } = await decodeKtx2(t.getImage());
  const webp = await sharp(Buffer.from(data.buffer, data.byteOffset, data.byteLength), { raw: { width: w, height: h, channels: 4 } })
    .removeAlpha().resize(SIZE, SIZE).webp({ quality: 82 }).toBuffer();
  console.log('tex', t.getName(), w + 'x' + h, '->', SIZE, 'webp', webp.length);
  t.setImage(new Uint8Array(webp)).setMimeType('image/webp');
}
root.listExtensionsUsed().forEach(e => { if (e.extensionName === 'KHR_texture_basisu') e.dispose(); });
await doc.transform(dedup(), meshopt({ encoder: MeshoptEncoder, level: 'medium' }));
await io.write(out, doc);
const fs = await import('fs');
console.log('out', out, fs.statSync(out).size, 'anims', root.listAnimations().length);

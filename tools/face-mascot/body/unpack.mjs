// unpack.mjs <packed.glb> <raw.glb>: meshopt + quantisation undone, so fit.py and build-body.mjs can read it
import { createRequire as _cr } from 'module'; import path from 'path'; import fs from 'fs';
const _req = _cr(path.resolve('package.json'));
const { NodeIO } = _req('@gltf-transform/core'), { ALL_EXTENSIONS } = _req('@gltf-transform/extensions'), { dequantize } = _req('@gltf-transform/functions'), { MeshoptDecoder } = _req('meshoptimizer');
await MeshoptDecoder.ready; const [i,o]=process.argv.slice(2);
const io=new NodeIO().registerExtensions(ALL_EXTENSIONS).registerDependencies({'meshopt.decoder':MeshoptDecoder});
const d=await io.read(i); await d.transform(dequantize()); d.getRoot().listExtensionsUsed().forEach(e=>{ if(/meshopt|quantization/.test(e.extensionName)) e.dispose(); }); await io.write(o,d);

// Decode a KTX2 (basisu) image to RGBA8 with three's own basis transcoder (three/examples/jsm/libs/basis).
// Resolved from the cwd's pinned three@0.187.0; used by make-glb.mjs only (offline, never shipped).
const fs = require('fs');
const path = require('path');
const dir = path.join(process.cwd(), 'node_modules/three/examples/jsm/libs/basis');
// the transcoder is a classic (CommonJS-compatible) emscripten script; load it as CJS whatever the cwd's package type
const Module = require('module');
const src = fs.readFileSync(path.join(dir, 'basis_transcoder.js'), 'utf8');
const m = new Module(path.join(dir, 'basis_transcoder.cjs')); m.filename = m.id; m.paths = Module._nodeModulePaths(dir); m._compile(src, m.filename);
const BASIS = m.exports;
let M = null;
module.exports = async function decodeKtx2(buf) {
  if (!M) { M = await BASIS({ wasmBinary: fs.readFileSync(path.join(dir, 'basis_transcoder.wasm')) }); M.initializeBasis(); }
  const f = new M.KTX2File(new Uint8Array(buf));
  if (!f.isValid()) throw new Error('bad ktx2');
  const w = f.getWidth(), h = f.getHeight();
  if (!f.startTranscoding()) throw new Error('startTranscoding failed');
  const RGBA32 = 13;
  const n = f.getImageTranscodedSizeInBytes(0, 0, 0, RGBA32);
  const dst = new Uint8Array(n);
  if (!f.transcodeImage(dst, 0, 0, 0, RGBA32, 0, -1, -1)) throw new Error('transcode failed');
  f.close(); f.delete();
  return { w, h, data: dst };
};

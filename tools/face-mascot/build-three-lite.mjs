// Rebuild src/face/mascot/three-lite.min.js (vendored, pinned). Run from a scratch dir that has the pinned deps:
//   pnpm add three@0.187.0 esbuild@0.25.10
//   node <repo>/tools/face-mascot/build-three-lite.mjs <repo>
// Output: one ES module, tree-shaken to the symbols in three-lite-entry.js, minified, license kept at the end.
import path from 'path';
import { createRequire } from 'module';
const { build } = createRequire(path.resolve('package.json'))('esbuild');   // the pinned esbuild in the cwd
const repo = path.resolve(process.argv[2] || '.');
const r = await build({
  entryPoints: [path.join(repo, 'tools/face-mascot/three-lite-entry.js')],
  nodePaths: [path.resolve('node_modules')],
  bundle: true, format: 'esm', minify: true, target: 'es2020', legalComments: 'eof', metafile: true,
  outfile: path.join(repo, 'src/face/mascot/three-lite.min.js'),
});
for (const [f, o] of Object.entries(r.metafile.outputs)) console.log(f, o.bytes, 'bytes');

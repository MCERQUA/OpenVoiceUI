"""The monitor head as a real CRT (src/face/mascot/crt.js): the tube bulges out of the model's own opening, the picture follows the live eyes,
and every place the shaders hook into three's own shader still exists (a String.replace that finds nothing fails silently)."""

import json
import pathlib
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
MASCOT = REPO / "src" / "face" / "mascot"
JS = """
import fs from 'node:fs';
import * as T from '%(m)s/three-lite.min.js?v=2';
import * as C from '%(m)s/crt.js?v=2';
const b = fs.readFileSync('%(m)s/jambot-mascot.glb'), jl = b.readUInt32LE(12), j = JSON.parse(b.subarray(20, 20 + jl)); delete j.images; delete j.textures;
for (const m of j.materials) { delete m.normalTexture; delete m.emissiveTexture; const p = m.pbrMetallicRoughness || {}; delete p.baseColorTexture; delete p.metallicRoughnessTexture; }
let s = Buffer.from(JSON.stringify(j)); while (s.length %% 4) s = Buffer.concat([s, Buffer.from(' ')]); const rest = b.subarray(20 + jl), o = Buffer.alloc(20 + s.length + rest.length);
b.copy(o, 0, 0, 20); o.writeUInt32LE(o.length, 8); o.writeUInt32LE(s.length, 12); s.copy(o, 20); rest.copy(o, 20 + s.length);
await T.MeshoptDecoder.ready; const l = new T.GLTFLoader(); l.setMeshoptDecoder(T.MeshoptDecoder);
const g = await new Promise((r, e) => l.parse(o.buffer.slice(o.byteOffset, o.byteOffset + o.length), '', r, e)); g.scene.updateMatrixWorld(true);
let head, scr, mon = []; g.scene.traverse((x) => { if (x.isBone && /Head$/.test(x.name)) head = x; if (x.isMesh && x.material.name === 'ScreenFace') scr = x; if (x.isMesh && /plastic/i.test(x.material.name)) mon = x; });
const inv = new T.Matrix4().copy(head.matrixWorld).invert(), at = (m) => Array.from({ length: m.geometry.attributes.position.count }, (_, i) => m.getVertexPosition(i, new T.Vector3()).applyMatrix4(m.matrixWorld).applyMatrix4(inv).toArray());
const out = C.outline(at(scr)), geo = C.tubeGeometry(out), P = geo.attributes.position, N = geo.attributes.normal, E = geo.attributes.edge, I = geo.index;
let up = 0, minNz = 1; for (let i = 0; i < I.count; i += 3) { const [a, c, d] = [0, 1, 2].map((k) => new T.Vector3().fromBufferAttribute(P, I.getX(i + k))); if (c.sub(a).cross(d.sub(a)).z > -1e-12) up++; }
for (let i = 0; i < N.count; i++) minNz = Math.min(minNz, N.getZ(i));
const rim = [], all = []; for (let i = 0; i < P.count; i++) { all.push([P.getX(i), P.getY(i), P.getZ(i)]); if (Math.abs(E.getX(i) - 1) < 1e-5) rim.push(P.getZ(i)); }
const u = C.crtUniforms(), run = (m) => { const f = { uniforms: {}, vertexShader: T.ShaderChunk.meshphysical_vert, fragmentShader: T.ShaderChunk.meshphysical_frag }; m.onBeforeCompile(f); return f; };
const glass = run(C.glassMaterial(null, u, out)), abs = run(C.agedPlastic(new T.MeshStandardMaterial(), u));
const mat = [0, 0, 0, 0, 0, 0], reads = [C.readMatrix('matrix(0.9, 0.1, -0.1, 0.9, 3.5, -12)', mat), [...mat], C.readMatrix('matrix(0.9, 0.1, -0.1, 0.9, 3.5, -12)', mat), C.readMatrix('none', mat), [...mat]];
// a stand-in eyes face: a frame where nothing moved must not repaint (and so not re-upload), any moved part must
const el = () => ({ cs: { transform: 'none', transformOrigin: '5px 6px' }, m: [1, 0, 0, 1, 0, 0], org: '', x: 0, y: 0, w: 10, h: 10 });
const pic = Object.create(C.FacePicture.prototype), eye = { x: 0, y: 0, white: el(), hold: el(), pupil: el(), top: el(), bottom: el(), cap: el() }, pen = new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => {}), set: (t, k, v) => ((t[k] = v), true) });
Object.assign(pic, { ready: true, stale: false, n: 0, k: 1, ox: 0, oy: 0, x: pen, canvas: { width: 8, height: 8 }, eyes: [eye], white: { c: {}, w: 1, h: 1, pad: 0, glow: { c: {}, w: 1, h: 1, pad: 0 } }, ball: { c: {}, w: 1, h: 1, pad: 0 }, mouth: null });
const paints = [pic.draw(false), pic.draw(false)]; for (const k of ['white', 'hold', 'pupil', 'top', 'bottom']) { pic.n = 0; eye[k].cs.transform = 'matrix(1, 0, 0, 1, 0, 4)'; paints.push(pic.draw(false)); pic.n = 0; paints.push(pic.draw(false)); } pic.n = 0; paints.push(pic.draw(true));
console.log(JSON.stringify({ out, up, tris: I.count / 3, minNz, rim: [Math.min(...rim), Math.max(...rim)], apex: Math.max(...all.map((p) => p[2])), front: Math.max(...at(mon).map((p) => p[2])),
  over: Math.max(...all.map((p) => Math.pow(Math.abs((p[0] - out.cx) / out.a), out.n) + Math.pow(Math.abs((p[1] - out.cy) / out.b), out.n))), glass, abs, reads, paints }, (k, v) => (k === 'uniforms' ? Object.keys(v) : v)));
"""


@pytest.fixture(scope="module")
def crt():
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", JS % {"m": MASCOT.as_uri().replace("file://", "")}], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2500:]
    return json.loads(r.stdout)


def test_the_glass_bulges_out_of_the_models_own_opening(crt):
    o = crt["out"]
    assert 3 < o["n"] < 9 and 1.2 < o["a"] / o["b"] < 1.45                 # a rounded 4:3 tube, measured on the model
    assert (crt["apex"] - o["z"]) / o["a"] > 0.2                           # clearly convex
    assert crt["front"] < crt["apex"] < crt["front"] + 0.03                # it stands a little proud of the bezel, no more
    assert crt["rim"][1] - crt["rim"][0] < 1e-6 and abs(crt["rim"][0] - o["z"]) < 1e-6    # and sits level in it all round
    assert crt["over"] < 1.02, "no glass outside the opening"
    assert crt["up"] == crt["tris"] and crt["minNz"] > 0.05, "every face looks out of the screen"


def test_the_picture_reads_the_live_eyes(crt):
    assert crt["reads"] == [True, [0.9, 0.1, -0.1, 0.9, 3.5, -12], False, True, [1, 0, 0, 1, 0, 0]]
    first, second, *moved = crt["paints"]
    assert first and not second, "first look paints, an unchanged frame does not"
    assert moved == [True, False] * 5 + [True], "each part that moves repaints once; a talking mouth always"


def test_the_shader_hooks_all_landed(crt):
    g, a = crt["glass"], crt["abs"]
    for mark in ("vSN = normalMatrix", "vEdge = edge"):
        assert mark in g["vertexShader"]
    for mark in ("float softbox(", "directSpecular *= 0.0", "normalize(mix(normalize(vSN)", "vec3 mirror", "refract("):
        assert mark in g["fragmentShader"], mark
    assert "uToHead * vec4(position" in a["vertexShader"]
    for mark in ("vec2 grainAt(", "seam = mix(", "roughnessFactor = clamp(", "dFdx(grainH)", "indirectSpecular *= seam", "outgoingLight += diffuseColor.rgb"):
        assert mark in a["fragmentShader"], mark
    assert set(g["uniforms"]) == {"uPic", "uOpen"} and set(a["uniforms"]) == {"uPic", "uGrain", "uOpen", "uRim", "uToHead"}


def test_wired_and_versioned():
    eng, look, crt = ((MASCOT / f).read_text() for f in ("engine.js", "look.js", "crt.js"))
    assert "from './crt.js?v=2'" in eng and "from './crt.js?v=2'" in look and "from './look.js?v=4'" in eng
    assert "matrix3d" not in eng.split("const STYLE")[1], "the face is inside the glass, not a sheet behind it"
    assert not any(w in eng + look + crt for w in ("localStorage", "sessionStorage"))

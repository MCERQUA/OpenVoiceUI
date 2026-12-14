"""rev11: the 3D JamBot dances with real full-body movement (motion-captured clips driven by the song).

What is checked, and how:

* the GLB: the three captured dances are in it, the rev10 skeleton / rest pose / meshes are untouched, the images are still WebP
  (no loader three-lite lacks is needed), every dance loop closes on its first pose, the download grew by less than 260 KB;
* the behaviour, in node with the shipped three-lite (GLTFLoader + AnimationMixer, no renderer) and the engine's own CaptureLayer:
  tests/js/mascot-harness.mjs plays a simulated song through MusicDance and measures the body (hips, knees, spine, waist, feet);
* the FAILING CONTROL: the same harness and the same limits run on the rev10 MusicDance (tests/fixtures/mascot/music-dance-rev10.js,
  a verbatim copy of the rev10 file) must FAIL every "not rigid" limit: that is what makes the limits mean something;
* fallbacks (guitar, no clip, clip does not fit the frame, voice turn, music stopped), tempo matching, blends, cache busters, credit.
"""

import functools
import hashlib
import json
import pathlib
import re
import struct
import subprocess

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
MASCOT = REPO_ROOT / "src" / "face" / "mascot"
GLB_PATH = MASCOT / "jambot-mascot.glb"
DANCE_JS = MASCOT / "music-dance.js"
ENGINE_JS = MASCOT / "engine.js"
CAPTURE_JS = MASCOT / "capture-layer.js"
RIG10_JS = REPO_ROOT / "tests" / "fixtures" / "mascot" / "music-dance-rev10.js"
HARNESS = REPO_ROOT / "tests" / "js" / "mascot-harness.mjs"
NOTICE = MASCOT / "NOTICE-mocap.md"

REV10_GLB_SIZE = 1653208
MAX_ADDED_BYTES = 260_000
# sha256 of the 71 nodes (name, translation, rotation, scale, children) of the rev10 GLB: the skeleton and rest pose the dances are baked on
REV10_NODES_SHA256 = "07e18c627ef81ea36cb331bb32815472bfb811f3fdc2b05e22af10b3e6d85c96"
DANCES = ("dance_hiphop", "dance_groove", "dance_goofy")
JOINTS_65 = 65

SCENARIOS = {
    "hiphop": {"meta": {"genre": "Hip-Hop"}, "bpm": 92, "energy": 0.34},
    "groove": {"meta": {"genre": "Pop"}, "bpm": 112, "energy": 0.4},
    "goofy": {"meta": {"genre": "Electronic"}, "bpm": 126, "energy": 0.7},
    "chill": {"meta": {"genre": "Jazz"}, "bpm": 84, "energy": 0.34},
}
# "not rigid": what the body must do while the song plays (rev10 measured: spine 0.7-2 deg, hips 1.9 cm, planted foot drifts 11-17 cm)
LIMITS = {
    "spine_bend_range_deg": (">=", 15.0),      # the waist folds
    "hips_range_y_cm": (">=", 6.0),            # the pelvis really goes down and up (knees bend under it)
    "knee_flex_range_deg": (">=", 40.0),       # both knees
    "planted_drift_max_cm": ("<=", 6.0),       # the pelvis does not swing over feet that slide
    "waist_twist_range_deg": (">=", 20.0),     # shoulders turn against the hips
}


# ── helpers ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _glb(path: pathlib.Path = GLB_PATH):
    raw = path.read_bytes()
    jl = struct.unpack("<I", raw[12:16])[0]
    j = json.loads(raw[20 : 20 + jl])
    off = 20 + jl
    bl = struct.unpack("<I", raw[off : off + 4])[0]
    return j, raw[off + 8 : off + 8 + bl]


def _accessor(j, b, idx):
    a = j["accessors"][idx]
    bv = j["bufferViews"][a["bufferView"]]
    assert "extensions" not in bv, "dance accessors are plain (not meshopt)"
    n = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[a["type"]]
    fmt, size = {5126: ("f", 4), 5122: ("h", 2)}[a["componentType"]]
    off = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
    vals = struct.unpack("<" + fmt * (n * a["count"]), b[off : off + a["count"] * n * size])
    rows = [list(vals[i * n : (i + 1) * n]) for i in range(a["count"])]
    if a.get("normalized"):
        rows = [[max(v / 32767.0, -1.0) for v in r] for r in rows]
    return rows


@functools.lru_cache(maxsize=None)
def _harness(dance_js: str, scenario_key: str, extra: str = "{}") -> dict:
    sc = dict(SCENARIOS[scenario_key]) if scenario_key in SCENARIOS else {}
    sc.update(json.loads(extra))
    sc.setdefault("lead", 3)
    sc.setdefault("seconds", 24)
    res = subprocess.run(
        ["node", "--no-warnings", str(HARNESS), dance_js, str(GLB_PATH), json.dumps(sc)],
        capture_output=True, text=True, timeout=240,
    )
    assert res.returncode == 0, f"harness failed:\n{res.stderr[-2000:]}"
    return json.loads(res.stdout)


def _verdict(metrics: dict) -> list[str]:
    """names of the 'not rigid' limits this measurement breaks"""
    m = dict(metrics)
    m["hips_range_y_cm"] = metrics["hips_range_cm"]["y"]
    bad = []
    for name, (op, lim) in LIMITS.items():
        v = m[name]
        if (op == ">=" and v < lim) or (op == "<=" and v > lim):
            bad.append(f"{name}={v:.1f} (limit {op} {lim})")
    return bad


def _node(script: str) -> str:
    res = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, f"node failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr[-2000:]}"
    return res.stdout


# ── the GLB ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_glb_has_the_captured_dances_on_the_unchanged_rev10_skeleton():
    j, b = _glb()
    # skeleton, rest pose, hierarchy: byte for byte what rev10 shipped
    nodes = [[n.get("name"), n.get("translation"), n.get("rotation"), n.get("scale"), n.get("children")] for n in j["nodes"]]
    assert len(nodes) == 71
    assert hashlib.sha256(json.dumps(nodes, sort_keys=True).encode()).hexdigest() == REV10_NODES_SHA256
    joint_names = [j["nodes"][i]["name"] for i in j["skins"][0]["joints"]]
    assert len(joint_names) == JOINTS_65 and joint_names[0] == "Hips"

    # 3 dances added to the 43 rev10 clips; nothing else removed
    anims = {a["name"]: a for a in j["animations"]}
    assert len(anims) == 46
    for name in DANCES:
        assert name in anims
    for must in ("idle_breathe", "air_guitar", "spin", "juggle", "finger_guns", "proud", "tie_flip", "weight_shift", "walk"):
        assert must in anims

    for name in DANCES:
        a = anims[name]
        moving = 0
        for ch in a["channels"]:
            assert j["nodes"][ch["target"]["node"]]["name"] in joint_names
            s = a["samplers"][ch["sampler"]]
            t = _accessor(j, b, s["input"])
            vals = _accessor(j, b, s["output"])
            if len(vals) <= 2:
                continue
            moving += 1
            # the loop closes on its own first pose, and the time axis starts at 0 and is increasing
            assert t[0][0] == 0.0 and all(t[i][0] < t[i + 1][0] for i in range(len(t) - 1))
            tol = 1e-3 if ch["target"]["path"] == "rotation" else 1e-4
            assert max(abs(x - y) for x, y in zip(vals[0], vals[-1])) <= tol, f"{name}: loop does not close on {ch['target']}"
        assert moving >= 15, f"{name}: only {moving} animated tracks"
        duration = max(_accessor(j, b, a["samplers"][0]["input"]))[0]
        assert 8.0 <= duration <= 15.0


def test_glb_stays_loadable_by_three_lite_and_small():
    j, _ = _glb()
    assert "KHR_texture_basisu" not in (j.get("extensionsUsed") or []) + (j.get("extensionsRequired") or [])
    assert {i["mimeType"] for i in j["images"]} == {"image/webp"}
    assert set(j.get("extensionsUsed") or []) <= {"EXT_meshopt_compression", "KHR_materials_emissive_strength", "KHR_mesh_quantization"}
    added = GLB_PATH.stat().st_size - REV10_GLB_SIZE
    assert 0 < added <= MAX_ADDED_BYTES, f"the dances add {added} bytes"
    # three-lite really parses it (GLTFLoader + meshopt, no KTX2 / basis loader involved) and sees the clips
    out = _node(
        f"""
import * as T from 'file://{MASCOT}/three-lite.min.js';
import fs from 'node:fs';
const raw = fs.readFileSync('{GLB_PATH}');
const dv = new DataView(raw.buffer, raw.byteOffset, raw.byteLength);
const jl = dv.getUint32(12, true);
const json = JSON.parse(Buffer.from(raw.subarray(20, 20 + jl)).toString('utf8'));
delete json.images; delete json.textures;
for (const m of json.materials || []) {{ delete m.normalTexture; delete m.occlusionTexture; delete m.emissiveTexture; if (m.pbrMetallicRoughness) {{ delete m.pbrMetallicRoughness.baseColorTexture; delete m.pbrMetallicRoughness.metallicRoughnessTexture; }} }}
let js = Buffer.from(JSON.stringify(json)); while (js.length % 4) js = Buffer.concat([js, Buffer.from(' ')]);
const rest = raw.subarray(20 + jl); const buf = Buffer.alloc(20 + js.length + rest.length);
buf.write('glTF', 0); buf.writeUInt32LE(2, 4); buf.writeUInt32LE(buf.length, 8); buf.writeUInt32LE(js.length, 12); buf.write('JSON', 16); js.copy(buf, 20); Buffer.from(rest).copy(buf, 20 + js.length);
await T.MeshoptDecoder.ready;
const l = new T.GLTFLoader(); l.setMeshoptDecoder(T.MeshoptDecoder);
const g = await new Promise((res, rej) => l.parse(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength), '', res, rej));
console.log(JSON.stringify(g.animations.filter((a) => a.name.startsWith('dance_')).map((a) => [a.name, +a.duration.toFixed(2)])), g.animations.length);
"""
    )
    clips, count = out.strip().rsplit(" ", 1)
    assert int(count) == 46
    assert {c[0] for c in json.loads(clips)} == set(DANCES)


# ── not rigid, and the control that proves the check can fail ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("scenario", ["hiphop", "groove", "goofy", "chill"])
def test_captured_dance_moves_the_whole_body(scenario):
    r = _harness(str(DANCE_JS), scenario)
    expect = {"hiphop": "dance_hiphop", "groove": "dance_groove", "goofy": "dance_goofy", "chill": "dance_groove"}[scenario]
    assert set(r["capture"]) == {expect}, r["capture"][:3]
    assert _verdict(r["metrics"]) == [], _verdict(r["metrics"])


@pytest.mark.parametrize("scenario", ["hiphop", "groove", "goofy", "chill"])
def test_control_the_rev10_dance_is_rigid_and_fails_the_same_limits(scenario):
    r = _harness(str(RIG10_JS), scenario)
    assert set(map(str, r["capture"])) == {"None"}            # rev10 has no captured clip
    bad = _verdict(r["metrics"])
    # a stick on a pendulum: spine and pelvis barely move, planted feet slide. Several limits must break, not just one.
    assert len(bad) >= 2, f"the control must fail the limits, got {bad}"
    assert any(x.startswith("spine_bend_range_deg") for x in bad) or any(x.startswith("hips_range_y_cm") for x in bad)


def test_no_second_pelvis_sway_on_top_of_a_captured_dance():
    """while a captured dance plays at full weight the procedural body / arm layers write nothing (only the singing head lift may)"""
    out = _node(
        f"""
import assert from 'node:assert/strict';
import {{ MusicDance }} from 'file://{DANCE_JS}';
globalThis.window = {{ __musicTelemetry: {{ active: true, track: 't.mp3', meta: {{ genre: 'Hip-Hop' }}, energy: 0.5, bpm: 96, isBeat: false, beatCount: 0, currentTime: 20, duration: 100 }} }};
const run = (e, capture) => {{
  const d = new MusicDance(); const calls = [];
  const rig = {{ bones: new Proxy({{}}, {{ get: (_, k) => String(k) }}), oneShot: null, cap: {{ e }}, has: () => true, fits: () => true, play: () => 0,
    setCapture: () => capture, rot: (b, ax, ang) => calls.push(b) }};
  for (let i = 0; i < 40; i++) {{ d.step(0.033, false, rig); d.applyPose(rig, 'X', 'Y', 'Z'); }}
  return calls;
}};
const body = new Set(['Hips', 'Spine', 'Spine1', 'Spine2', 'LeftUpLeg', 'RightUpLeg', 'LeftLeg', 'RightLeg', 'LeftFoot', 'RightFoot', 'LeftArm', 'RightArm', 'LeftForeArm', 'RightForeArm', 'LeftShoulder', 'RightShoulder']);
const full = run(1, true).filter((b) => body.has(b));
const fallback = run(0, false).filter((b) => body.has(b));
assert.equal(full.length, 0, 'captured dance at full weight: procedural body writes ' + full.length);
assert.ok(fallback.length > 100, 'fallback keeps the procedural layers: ' + fallback.length);
const half = run(0.5, true).filter((b) => b === 'Hips').length;
const none = run(0, true).filter((b) => b === 'Hips').length;
assert.ok(half > 0 && half <= none, 'the procedural layer fades out with the capture, not before');
console.log('PELVIS OK');
"""
    )
    assert "PELVIS OK" in out


# ── tempo, clip choice, fallbacks ──────────────────────────────────────────────────────────────────────────────────────
def test_tempo_matching_is_inside_a_natural_range_and_folds_octaves():
    out = _node(
        f"""
import assert from 'node:assert/strict';
import {{ captureRate }} from 'file://{DANCE_JS}';
for (const clip of ['dance_hiphop', 'dance_groove', 'dance_goofy']) {{
  for (let bpm = 50; bpm <= 200; bpm += 3) {{
    const r = captureRate(clip, bpm, 'dance');
    assert.ok(r >= 0.8 - 1e-9 && r <= 1.3 + 1e-9, clip + ' ' + bpm + ' -> ' + r);
    const c = captureRate(clip, bpm, 'chill');
    assert.ok(c >= 0.75 - 1e-9 && c <= 1.0 + 1e-9, 'chill ' + bpm + ' -> ' + c);
  }}
}}
assert.ok(Math.abs(captureRate('dance_hiphop', 92, 'hiphop') - 0.92) < 1e-9);       // 92 bpm vs a cadence of 100
assert.ok(Math.abs(captureRate('dance_hiphop', 180, 'hiphop') - 0.9) < 1e-9);       // double-time song: half-time dance, not 1.8x
assert.ok(Math.abs(captureRate('dance_groove', 60, 'dance') - 1.2) < 1e-9);         // 60 bpm ballad-speed dance song: x2 folded
assert.equal(captureRate('dance_groove', undefined, 'dance'), 1.0);                   // no tempo at all -> recorded speed
console.log('RATE OK');
"""
    )
    assert "RATE OK" in out


def test_style_picks_the_clip_and_fallbacks_keep_the_old_layers():
    out = _node(
        f"""
import assert from 'node:assert/strict';
import {{ MusicDance }} from 'file://{DANCE_JS}';
const T = (meta, bpm, energy, extra = {{}}) => ({{ active: true, track: meta.genre + '.mp3', meta, bass: .5, subBass: .5, lowMid: .3, mid: .3, highMid: .2, treble: .2, fullBass: .5, energy, isBeat: false, beatCount: 0, bpm, currentTime: 20, duration: 100, ...extra }});
function drive(tel, {{ voice = false, accept = true, steps = 60, ret = null }} = {{}}) {{
  globalThis.window = {{ __musicTelemetry: tel }};
  const d = new MusicDance(); const asked = []; const rots = [];
  const rig = {{ bones: new Proxy({{}}, {{ get: (_, k) => String(k) }}), oneShot: null, cap: {{ e: ret === null ? (accept ? 1 : 0) : ret }}, has: () => true, fits: () => true,
    play: () => 0, rot: (b) => rots.push(b), setCapture: (n, r) => {{ asked.push([n, r]); return !!n && accept; }} }};
  for (let i = 0; i < steps; i++) {{ d.step(0.033, voice, rig); d.applyPose(rig, 'X', 'Y', 'Z'); }}
  return {{ asked, rots, d }};
}}
const last = (x) => x.asked[x.asked.length - 1];
assert.equal(last(drive(T({{ genre: 'Hip-Hop' }}, 92, .5)))[0], 'dance_hiphop');
assert.equal(last(drive(T({{ genre: 'Pop' }}, 112, .4)))[0], 'dance_groove');
assert.equal(last(drive(T({{ genre: 'Electronic' }}, 126, .7)))[0], 'dance_goofy');
assert.equal(last(drive(T({{ genre: 'Jazz' }}, 84, .3)))[0], 'dance_groove');
// guitar: no captured dance, the air_guitar clip + strumming layers stay
const g = drive(T({{ genre: 'Rock', description: 'acoustic guitar' }}, 100, .45), {{ ret: 0 }});
assert.equal(last(g)[0], ''); assert.ok(g.rots.includes('RightForeArm') || g.rots.includes('LeftArm'));
// music stopped (inactive telemetry) and a voice turn: the layer is released
const off = drive({{ ...T({{ genre: 'Hip-Hop' }}, 92, .5), active: false }}); assert.equal(last(off)[0], '');
const voice = drive(T({{ genre: 'Hip-Hop' }}, 92, .5), {{ voice: true }}); assert.equal(last(voice)[0], '');
// the rig refuses the clip (missing from the GLB, or it does not fit a narrow frame): the procedural dance runs as in rev10
const refused = drive(T({{ genre: 'Hip-Hop' }}, 92, .5), {{ accept: false }});
assert.equal(refused.d.capture, ''); assert.ok(refused.rots.includes('Hips') && refused.rots.includes('LeftLeg'));
// no music data at all (no telemetry, no player): nothing happens, nothing throws
globalThis.window = {{}}; const idle = new MusicDance(); const calls = [];
idle.step(0.033, false, {{ bones: {{}}, setCapture: (n) => {{ calls.push(n); return false; }}, has: () => true, fits: () => true, rot() {{}} }}); assert.equal(idle.active, false); assert.deepEqual(calls, ['']);
// a rig without the capture layer (older engine / test double): procedural only
globalThis.window = {{ __musicTelemetry: T({{ genre: 'Hip-Hop' }}, 92, .5) }}; const old = new MusicDance(); old.step(0.033, false, {{ bones: {{}}, has: () => true, fits: () => true, rot() {{}} }}); assert.equal(old.capture, '');
console.log('CLIPS OK');
"""
    )
    assert "CLIPS OK" in out


def test_blends_in_and_out_switches_at_the_loop_and_never_pops():
    # 40 s: groove -> (quicker, louder) goofy at frame 450 -> (quiet, slow) groove at 900 -> voice turn 1000-1060 -> music off at 1100
    ev = [{"at": 450, "set": {"energy": 0.8, "bpm": 126}}, {"at": 900, "set": {"energy": 0.2, "bpm": 96}}, {"at": 1100, "set": {"active": False}}]
    r = _harness(str(DANCE_JS), "groove", json.dumps({"lead": 0, "seconds": 44, "events": ev, "voice": [[1000, 1060]]}))
    caps = [c for c in r["capture_all"]]
    seq = [caps[0]] + [c for i, c in enumerate(caps[1:], 1) if c != caps[i - 1]]
    assert seq[:3] == ["dance_groove", "dance_goofy", "dance_groove"], seq
    w = r["weight_all"]
    assert w[0] == 0 or w[0] < 0.05
    assert max(w) == 1.0
    # fade in over about half a second, smooth (no jump in the layer weight bigger than 0.12 per frame)
    first_full = next(i for i, x in enumerate(w) if x >= 0.999)
    assert 12 <= first_full <= 24, first_full
    assert max(abs(w[i + 1] - w[i]) for i in range(len(w) - 1)) < 0.12
    # idle weight is the complement of the dance weight: the pose never has two bodies
    lw = r["loopw_all"]
    assert all(abs((lw[i] + w[i]) - 1.0) < 0.04 for i in range(len(w))), "idle + dance weights must sum to 1"
    # the voice turn releases the layer, the end of the music too; and it is back on the idle pose at the end
    assert min(w[1020:1060]) < 0.05 and w[-1] == 0.0
    # no joint jumps further than 14 cm between two frames, anywhere (fade-in, clip switch, loop point, voice, stop)
    assert r["max_step_cm"] < 14.0, (r["max_step_cm"], r["max_step_frame"])


# ── wiring: cache busters, versions, credit ─────────────────────────────────────────────────────────────────────────────
def test_every_changed_file_has_a_fresh_version_in_its_url():
    face = (REPO_ROOT / "src" / "face" / "MascotFullFace.js").read_text()
    assert "/src/face/mascot/engine.js?v=5" in face and "/src/face/mascot/jambot-mascot.glb?v=4" in face
    assert 'src/face/MascotFullFace.js?v=4' in (REPO_ROOT / "index.html").read_text()
    assert "const VERSION = 'v4';" in (REPO_ROOT / "static" / "sw.js").read_text()
    eng = ENGINE_JS.read_text()
    assert "from './music-dance.js?v=2'" in eng and "from './capture-layer.js?v=1'" in eng
    # every local module the engine imports carries a version (a returning browser must never keep an old dance), the vendored three build excepted
    for m in re.finditer(r"from '(\./[^']+)'", eng):
        if "three-lite" in m.group(1):
            continue
        assert "?v=" in m.group(1), f"unversioned import {m.group(1)}"
    assert not any(re.search(r"\?v=\d+", p.name) for p in MASCOT.iterdir())     # versions live in the URL, never in a file name


def test_credit_notice_for_the_motion_capture_data():
    t = NOTICE.read_text()
    assert "mocap.cs.cmu.edu" in t
    assert "The data used in this project was obtained from mocap.cs.cmu.edu. The database was created with funding from NSF EIA-0196217." in t
    assert "may not resell this data directly" in t.replace("you may not resell", "may not resell") or "not resell this data directly" in t
    assert "jambot-mascot.glb" in t
    # the repo is public: nothing private in the notice or the new code
    for p in (NOTICE, CAPTURE_JS, HARNESS):
        body = p.read_text()
        for bad in ("/Users/", "/home/", "@gmail", "jam-bot", "mesh@"):
            assert bad not in body, f"{p.name} contains {bad!r}"


def test_new_js_files_parse():
    for p in (CAPTURE_JS, DANCE_JS, ENGINE_JS, HARNESS, REPO_ROOT / "src" / "face" / "MascotFullFace.js"):
        res = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
        assert res.returncode == 0, f"{p}: {res.stderr}"

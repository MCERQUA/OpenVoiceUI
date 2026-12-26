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
MAX_ADDED_BYTES = 320_000      # three dances (rev11) + normal / roughness maps and baked occlusion (rev12)
# sha256 of the 65 joints (translation, rotation, scale, parent) of the rev10 GLB: the skeleton and rest pose the dances are baked on.
# The finger joints are compared without their lengths: rev13 has hands of a natural size, the clips only turn those joints.
REV10_NODES_SHA256 = "58ed3c3834361bec3921223e0e5b50b6303b2102e541b67419894dd510b20286"
DANCES = ("dance_hiphop", "dance_groove", "dance_goofy")      # the three takes of the first session: still in the file, retired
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


# the shipped GLB through the shipped loader (textures left out: no DOM here) -> `g`
LOAD_GLB = f"""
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
"""


def _skeleton_sha(j):
    parent = {c: i for i, n in enumerate(j["nodes"]) for c in n.get("children", [])}
    r = lambda v: [round(x, 5) + 0.0 for x in v] if v else None
    out = {}
    for i in j["skins"][0]["joints"]:
        n = j["nodes"][i]
        finger = re.search(r"Hand(Thumb|Index|Middle|Ring|Pinky)\d", n["name"])
        out[n["name"]] = [None if finger else r(n.get("translation")), r(n.get("rotation")), r(n.get("scale")), j["nodes"][parent[i]]["name"] if i in parent else None]
    return hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()


# ── the GLB ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_glb_has_the_captured_dances_on_the_unchanged_rev10_skeleton():
    j, _ = _glb()
    # skeleton, rest pose, hierarchy: byte for byte what rev10 shipped
    assert _skeleton_sha(j) == REV10_NODES_SHA256
    moved = json.loads(json.dumps(j))      # control: one bone a millimetre longer is noticed
    next(n for n in moved["nodes"] if n["name"] == "LeftForeArm")["translation"][1] += 0.001
    assert _skeleton_sha(moved) != REV10_NODES_SHA256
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
        assert all(j["nodes"][ch["target"]["node"]]["name"] in joint_names for ch in anims[name]["channels"])
    # read back through the shipped loader (rev12 packs the tracks with meshopt): every loop closes on its own first pose
    rows = json.loads(_node(LOAD_GLB + """
console.log(JSON.stringify(g.animations.filter((a) => a.name.startsWith('dance_')).map((a) => ({ name: a.name, duration: a.duration, tracks: a.tracks.map((t) => {
  const n = t.getValueSize(), v = t.values, e = v.length - n, T = t.times; let gap = 0, up = T[0] === 0; for (let i = 0; i < n; i++) gap = Math.max(gap, Math.abs(v[i] - v[e + i])); for (let i = 1; i < T.length; i++) up = up && T[i] > T[i - 1];
  return { name: t.name, keys: T.length, gap, up }; }) }))));
"""))
    assert {r["name"] for r in rows} == set(DANCES)
    for r in rows:
        moving = [t for t in r["tracks"] if t["keys"] > 2]
        assert len(moving) >= 15, f"{r['name']}: only {len(moving)} animated tracks"
        assert 8.0 <= r["duration"] <= 15.0
        for t in moving:
            assert t["up"], (r["name"], t["name"], "time axis")
            assert t["gap"] <= (1e-3 if t["name"].endswith("quaternion") else 2e-4), f"{r['name']}: loop does not close on {t}"


def test_glb_stays_loadable_by_three_lite_and_small():
    j, _ = _glb()
    assert "KHR_texture_basisu" not in (j.get("extensionsUsed") or []) + (j.get("extensionsRequired") or [])
    assert {i["mimeType"] for i in j["images"]} == {"image/webp"}
    assert set(j.get("extensionsUsed") or []) <= {"EXT_meshopt_compression", "KHR_materials_emissive_strength", "KHR_mesh_quantization"}
    added = GLB_PATH.stat().st_size - REV10_GLB_SIZE
    assert 0 < added <= MAX_ADDED_BYTES, f"the dances add {added} bytes"
    # three-lite really parses it (GLTFLoader + meshopt, no KTX2 / basis loader involved) and sees the clips
    out = _node(LOAD_GLB + "console.log(JSON.stringify(g.animations.filter((a) => a.name.startsWith('dance_')).map((a) => [a.name, +a.duration.toFixed(2)])), g.animations.length);")
    clips, count = out.strip().rsplit(" ", 1)
    assert int(count) == 46
    assert {c[0] for c in json.loads(clips)} == set(DANCES)


# ── not rigid, and the control that proves the check can fail ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("scenario", ["hiphop", "groove", "goofy", "chill"])
def test_captured_dance_moves_the_whole_body(scenario):
    expect = {"hiphop": "dance_hiphop_2", "groove": "dance_funk_1", "goofy": "dance_lock_1", "chill": "dance_slow_2"}[scenario]
    # rev12: a recorded dance is one of many moves the director features; hold it here to measure it
    r = _harness(str(DANCE_JS), scenario, json.dumps({"force": f"cap:{expect}"}))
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


def test_the_harness_refuses_the_retired_takes_as_the_engine_does():
    for name in DANCES:
        r = _harness(str(DANCE_JS), "groove", json.dumps({"force": f"cap:{name}", "lead": 0, "seconds": 6}))
        assert name not in set(map(str, r["capture"])), name
    r = _harness(str(DANCE_JS), "groove", json.dumps({"force": "cap:dance_jazz_1", "lead": 3, "seconds": 6}))
    assert set(r["capture"]) == {"dance_jazz_1"}      # control: a dance he does do is taken the same way


def test_no_second_pelvis_sway_on_top_of_a_captured_dance():
    """while a recorded dance plays the director's own Pose is still: no second body, no arms on top of the recording"""
    out = _node(
        f"""
import assert from 'node:assert/strict';
import {{ Choreo }} from 'file://{MASCOT}/choreo.js';
const N = (beat) => ({{ beat, tempo: 100, exact: false, energy: 0.8, kind: 'hook', next: '', toNext: 9, build: 0, lead: '', hit: 0, sing: false, left: 60, sec: 0, section: '', down: 0 }});
const run = (name) => {{ const c = new Choreo(); c.force(name); let m = 0; for (let i = 0; i < 240; i++) {{ const P = c.step(1 / 30, N(i / 18), {{ feel: 'dance', slow: false, soft: false, word: 0, amp: 0, canCapture: () => true }}); if (i > 60) m = Math.max(m, Math.abs(P.px), Math.abs(P.py), P.L_w, P.R_w); }} return m; }};
assert.ok(run('cap:dance_jazz_1') < 0.02, 'pose on top of a recording: ' + run('cap:dance_jazz_1'));
assert.ok(run('stepTouch') > 0.05, 'control: a move of its own does move');
console.log('PELVIS OK');
"""
    )
    assert "PELVIS OK" in out


def test_the_engine_layer_leaves_a_recorded_dance_as_it_was_recorded():
    """on the real skeleton: with the body layer (feet, hips, arms, spine) the joints stay where the recording puts them"""
    names = ("Head", "Spine2", "LeftHand", "RightHand", "LeftForeArm", "RightForeArm", "Hips", "LeftFoot", "RightFoot")

    def worst(force):
        kw = {"force": force, "raw": True, "lead": 4, "seconds": 8}
        a = _harness(str(DANCE_JS), "groove", json.dumps(kw))["pos"]
        b = _harness(str(DANCE_JS), "groove", json.dumps({**kw, "bare": True}))["pos"]
        return max(max(abs(x - y) for x, y in zip(p, q)) for n in names for p, q in zip(a[n], b[n])) * 100

    assert worst("cap:dance_groove_1") < 6.5      # cm: at most the carried foot offset, nothing on arms or spine
    assert worst("raise") > 20                  # control: a move of his own does change the joints


# ── tempo, clip choice, fallbacks ──────────────────────────────────────────────────────────────────────────────────────
def test_tempo_matching_is_inside_a_natural_range_and_folds_octaves():
    out = _node(
        f"""
import assert from 'node:assert/strict';
import {{ CLIPS, DANCES, dancesFor, tempoOf }} from 'file://{MASCOT}/dances.js';
for (const clip of DANCES) for (let bpm = 50; bpm <= 200; bpm += 3) {{
  const r = tempoOf(clip, bpm, 'dance'); assert.ok(r.rate >= 0.78 && r.rate <= 1.3, clip + ' ' + bpm + ' -> ' + r.rate);
  if (r.fits) assert.ok(Math.abs(CLIPS[clip].bpm * r.rate - bpm * r.fold) < 1e-6, 'on the beat: ' + clip + ' ' + bpm);
  const c = tempoOf(clip, bpm, 'chill').rate; assert.ok(c >= 0.75 && c <= 1.1, 'chill ' + bpm + ' -> ' + c);
}}
const T = (bpm) => tempoOf('dance_jazz_1', bpm, 'dance');      // danced at 108
assert.deepEqual(T(108), {{ rate: 1, fold: 1, fits: true }}); assert.equal(T(200).fold, 0.5); assert.equal(T(55).fold, 2);
assert.equal(tempoOf('dance_jazz_1', undefined, 'dance').rate, 1);      // no tempo at all -> recorded speed
assert.ok(!tempoOf('dance_hiphop_1', 97, 'dance').fits, 'too slow for this one: it is not offered');
// whatever the tempo, there is a dance for a club song, and it is on the beat
for (let bpm = 60; bpm <= 190; bpm++) for (const f of ['hiphop', 'dance']) assert.ok(dancesFor(f, .6, bpm, f).length >= 1, f + ' ' + bpm);
assert.equal(dancesFor('dance', .2, 112, 'dance').length, 0, 'a quiet moment has no big dance'); assert.ok(dancesFor('dance', .2, 112, 'dance', true).every(([n]) => CLIPS[n].energy <= .32), 'nor under the words'); assert.equal(dancesFor('ballad', .7, 80, 'chill').length, 0);
console.log('RATE OK');
"""
    )
    assert "RATE OK" in out


def test_recorded_dances_are_featured_by_feel_and_released_when_they_must_be():
    out = _node(
        f"""
import assert from 'node:assert/strict';
import {{ MusicDance }} from 'file://{DANCE_JS}';
import {{ CLIPS }} from 'file://{MASCOT}/dances.js';
const {{ FEEL }} = await import('file://{DANCE_JS.parent}/' + /choreo\.js\?v=\d+/.exec(await (await import('node:fs/promises')).readFile('{DANCE_JS}', 'utf8'))[0]);      // the very module he uses
const T = (meta, bpm, energy, extra = {{}}) => ({{ active: true, track: meta.genre + '.mp3', meta, bass: .5, subBass: .5, lowMid: .3, mid: .3, highMid: .2, treble: .2, fullBass: .5, energy, isBeat: false, beatCount: 0, bpm, currentTime: 20, duration: 200, ...extra }});
// the director picks by chance: every run of this test draws the same numbers, and the 'never' rules are tried on many draws
let seed = 7; Math.random = () => {{ seed = (seed + 0x6D2B79F5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }};
function drive(tel, {{ voice = false, accept = true, steps = 3600, has = () => true }} = {{}}) {{
  globalThis.window = {{ __musicTelemetry: tel }};
  const d = new MusicDance(), asked = new Set(), moves = new Set(); let last = null, still = 0, run = 0;
  const rig = {{ bones: {{}}, oneShot: null, cap: {{ e: 0 }}, has, fits: () => true, play: () => 0, rot() {{}}, setCapture: (n) => {{ last = n; if (n) asked.add(n); return !!n && accept; }} }};
  for (let i = 0; i < steps; i++) {{ tel.currentTime = 20 + i / 30 % 150; d.step(1 / 30, voice, rig); moves.add(d.choreo.move); run = d.choreo.capture && !d.capture ? run + 1 / 30 : 0; still = Math.max(still, run); }}
  return {{ asked, moves, last, d, still }};
}}
// the three takes of the first session (novelty dances) are in nobody's list
for (const g of ['Hip-Hop', 'Pop', 'Electronic', 'Jazz', 'Rock', 'Reggae']) for (const e of [.3, .6, .9]) {{ const r = drive(T({{ genre: g }}, 110, e)); for (const n of ['dance_hiphop', 'dance_groove', 'dance_goofy']) assert.ok(!r.asked.has(n), g + ' ' + n); assert.ok(!r.moves.has('robot')); }}
const own = (r) => [...r.asked];
const hh = drive(T({{ genre: 'Hip-Hop' }}, 140, .7)); assert.ok(own(hh).length >= 3, own(hh)); 
assert.ok(hh.moves.size >= 6, 'two minutes of one song show many moves: ' + [...hh.moves]);
const pop = drive(T({{ genre: 'Pop' }}, 112, .7)); assert.ok(own(pop).length >= 3, own(pop));
const jazz = drive(T({{ genre: 'Jazz' }}, 84, .8), {{ steps: 7200 }}); assert.ok(own(jazz).length >= 3 && own(jazz).every((n) => CLIPS[n].feel.includes('chill') || CLIPS[n].feel.includes('dance')), own(jazz));
// the same song quiet and loud is danced differently
const quiet = drive(T({{ genre: 'Pop' }}, 112, .2)), loud = drive(T({{ genre: 'Pop' }}, 112, .9)); assert.equal(quiet.asked.size, 0, 'no big recorded dance in a quiet song'); assert.ok(loud.moves.has('raise') || loud.moves.has('pump')); assert.ok(!quiet.moves.has('raise') && !quiet.moves.has('pump'));
for (let s = 1; s <= 25; s++) {{ seed = s * 7919; const q = drive(T({{ genre: 'Pop' }}, 112, .2), {{ steps: 900 }}); assert.equal(q.asked.size, 0, 'draw ' + s + ': a quiet song also opens quietly'); }}
// the engine refuses the clip although it said it fits: he does not stand still, he goes on with his own moves
{{ const r = drive(T({{ genre: 'Hip-Hop' }}, 92, .7), {{ accept: false }}); assert.ok(r.still < 0.2, 'stood still for ' + r.still + ' s'); assert.ok(r.moves.size >= 5); }}
// the frame gets too narrow in the middle of a recorded dance
{{ globalThis.window = {{ __musicTelemetry: T({{ genre: 'Hip-Hop' }}, 92, .7) }}; let fits = true; const d = new MusicDance(), rig = {{ bones: {{}}, oneShot: null, cap: {{ e: 0 }}, has: () => true, fits: () => fits, play: () => 0, rot() {{}}, setCapture: (n) => !!n && fits }};
  let i = 0; while (!d.choreo.capture && i++ < 9000) {{ window.__musicTelemetry.currentTime = 20 + i / 30 % 150; d.step(1 / 30, false, rig); }} assert.ok(d.choreo.capture); fits = false; d.step(1 / 30, false, rig); d.step(1 / 30, false, rig); assert.equal(d.choreo.capture, ''); }}
// guitar song: air guitar, never one of the recorded club dances
const g = drive(T({{ genre: 'Rock', description: 'acoustic guitar' }}, 100, .45)); assert.ok(g.moves.has('airGuitar')); assert.equal(g.asked.size, 0);
// clip missing from the model: never asked, he dances with his own moves
const none = drive(T({{ genre: 'Hip-Hop' }}, 92, .7), {{ has: (n) => !n.startsWith('dance_') }}); assert.equal(none.asked.size, 0); assert.ok(none.moves.size >= 5);
// music stopped, a voice turn: released
assert.equal(drive({{ ...T({{ genre: 'Hip-Hop' }}, 92, .7), active: false }}, {{ steps: 60 }}).last, '');
assert.equal(drive(T({{ genre: 'Hip-Hop' }}, 92, .7), {{ voice: true, steps: 300 }}).last, '');
// no music data at all, and a rig without the capture layer: nothing throws
globalThis.window = {{}}; const idle = new MusicDance(); idle.step(0.033, false, {{ bones: {{}}, setCapture: () => false, has: () => true, fits: () => true, rot() {{}} }}); assert.equal(idle.active, false);
globalThis.window = {{ __musicTelemetry: T({{ genre: 'Hip-Hop' }}, 92, .5) }}; const old = new MusicDance(); old.step(0.033, false, {{ bones: {{}}, has: () => true, fits: () => true, rot() {{}} }}); assert.equal(old.capture, '');
console.log('CLIPS OK');
"""
    )
    assert "CLIPS OK" in out


def test_blends_in_and_out_switches_at_the_loop_and_never_pops():
    # 40 s: funk -> lock at frame 450 -> funk at 900 -> voice turn 1000-1060 -> music off at 1100
    ev = [{"at": 450, "force": "cap:dance_lock_1"}, {"at": 900, "force": "cap:dance_funk_1"}, {"at": 1100, "set": {"active": False}}]
    r = _harness(str(DANCE_JS), "groove", json.dumps({"lead": 0, "seconds": 44, "force": "cap:dance_funk_1", "events": ev, "voice": [[1000, 1060]]}))
    caps = [c for c in r["capture_all"]]
    seq = [caps[0]] + [c for i, c in enumerate(caps[1:], 1) if c != caps[i - 1]]
    assert seq[:3] == ["dance_funk_1", "dance_lock_1", "dance_funk_1"], seq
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
    assert "/src/face/mascot/engine.js?v=30" in face and "/src/face/mascot/jambot-mascot.glb?v=6" in face
    assert 'src/face/MascotFullFace.js?v=25' in (REPO_ROOT / "index.html").read_text()
    assert "const VERSION = 'v4';" in (REPO_ROOT / "static" / "sw.js").read_text()
    eng = "\n".join(p.read_text() for p in sorted(MASCOT.glob("*.js")) if "three-lite" not in p.name)
    assert "from './music-dance.js?v=17'" in eng and "from './capture-layer.js?v=2'" in eng and "from './dances.js?v=2'" in eng and "from './body.js?v=7'" in eng
    # every local module the engine imports carries a version (a returning browser must never keep an old dance); three-lite too: one URL, or there would be two copies of three
    for m in re.finditer(r"from '(\./[^']+)'", eng):
        assert "?v=" in m.group(1), f"unversioned import {m.group(1)}"
    assert len(set(re.findall(r"three-lite\.min\.js\?v=\d+", eng))) == 1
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

"""Tests for 3D JamBot rev10 (fixed-UV unfused-armpit GLB) and MusicDance choreography + sing-along lyric sync.

rev11 added the three motion-captured dance clips to the GLB (43 -> 46 clips); the rev10 meshes, textures and skeleton are
unchanged and the rev11 specifics are in tests/test_mascot_rev11_mocap_dance.py."""

import hashlib
import json
import pathlib
import struct
import subprocess

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
GLB_PATH = REPO_ROOT / "src" / "face" / "mascot" / "jambot-mascot.glb"
ENGINE_JS = REPO_ROOT / "src" / "face" / "mascot" / "engine.js"
DANCE_JS = REPO_ROOT / "src" / "face" / "mascot" / "music-dance.js"
FACE_JS = REPO_ROOT / "src" / "face" / "MascotFullFace.js"
APP_JS = REPO_ROOT / "src" / "app.js"
INDEX_HTML = REPO_ROOT / "index.html"
SW_JS = REPO_ROOT / "static" / "sw.js"

EXPECTED_REV10_SHA256 = "741759e9bd1d5ad04a08352ce87e9ceb127192fc8be265bfd3fc75ccddb300ff"   # rev10 GLB + 3 captured dance clips (rev11)
EXPECTED_REV10_SIZE = 1875480
ALLOWED_IMAGE_MIMES = {"image/webp", "image/png"}


def _parse_glb_json(path: pathlib.Path) -> dict:
    raw = path.read_bytes()
    magic, _ver, _length = struct.unpack("<4sII", raw[:12])
    assert magic == b"glTF", f"Unexpected GLB magic: {magic!r}"
    chunk_len, _chunk_type = struct.unpack("<II", raw[12:20])
    return json.loads(raw[20 : 20 + chunk_len])


def _validate_no_ktx2_runtime_crash(g: dict) -> list[str]:
    """Return list of runtime-compatibility violations for three-lite (no KTX2Loader shipped)."""
    errs: list[str] = []
    if "KHR_texture_basisu" in (g.get("extensionsUsed") or []):
        errs.append("KHR_texture_basisu in extensionsUsed")
    if "KHR_texture_basisu" in (g.get("extensionsRequired") or []):
        errs.append("KHR_texture_basisu in extensionsRequired")
    for idx, tex in enumerate(g.get("textures") or []):
        if "KHR_texture_basisu" in (tex.get("extensions") or {}):
            errs.append(f"KHR_texture_basisu on texture[{idx}]")
    for idx, img in enumerate(g.get("images") or []):
        mime = img.get("mimeType")
        if mime not in ALLOWED_IMAGE_MIMES:
            errs.append(f"image[{idx}] ({img.get('name')}) has unsupported mimeType {mime!r}")
    return errs


def test_rev10_glb_integrity_and_armpit_rig():
    assert GLB_PATH.exists(), "jambot-mascot.glb missing"
    raw = GLB_PATH.read_bytes()
    assert len(raw) == EXPECTED_REV10_SIZE, f"Expected rev11 WebP GLB size {EXPECTED_REV10_SIZE}, got {len(raw)}"
    digest = hashlib.sha256(raw).hexdigest()
    assert digest == EXPECTED_REV10_SHA256, f"Expected rev11 GLB sha256 {EXPECTED_REV10_SHA256}, got {digest}"

    g = _parse_glb_json(GLB_PATH)
    # Positive check: production GLB has zero KTX2 / BasisU references and only WebP/PNG images
    assert _validate_no_ktx2_runtime_crash(g) == []

    # Negative control: synthetic raw KTX2 GLB JSON MUST be flagged so regression guard is proven real
    bad_ktx2 = {
        "extensionsUsed": ["EXT_meshopt_compression", "KHR_texture_basisu"],
        "extensionsRequired": ["EXT_meshopt_compression", "KHR_texture_basisu"],
        "textures": [{"sampler": 0, "extensions": {"KHR_texture_basisu": {"source": 0}}}],
        "images": [{"name": "T_Body_BaseColor_v2", "mimeType": "image/ktx2"}],
    }
    bad_errs = _validate_no_ktx2_runtime_crash(bad_ktx2)
    assert len(bad_errs) == 4, f"Negative control should flag all 4 KTX2 violations, got {bad_errs}"

    mesh_nodes = {n.get("name") for n in g.get("nodes", []) if "mesh" in n}
    assert {"Accent", "Body", "Hands", "Monitor", "Screen"}.issubset(mesh_nodes)

    mat_by_name = {m.get("name"): m for m in g.get("materials", [])}
    assert "Accent" in mat_by_name
    assert "baseColorTexture" in mat_by_name["Accent"].get("pbrMetallicRoughness", {})
    assert "baseColorTexture" in mat_by_name["Body"].get("pbrMetallicRoughness", {})
    assert "baseColorTexture" in mat_by_name["M_CRT_Plastic"].get("pbrMetallicRoughness", {})

    images = g.get("images", [])
    assert len(g.get("textures", [])) == 3
    assert len(images) == 3
    assert {img.get("name") for img in images} == {
        "T_Body_BaseColor_v2",
        "T_CRT_Body_BaseColor_1024",
        "T_Accent_Silk",
    }
    assert all(img.get("mimeType") == "image/webp" for img in images)

    clips = {a.get("name") for a in g.get("animations", [])}
    assert len(clips) == 46, f"Expected the 43 rev10 clips + 3 captured dances, got {len(clips)}"
    for required in ("idle_breathe", "air_guitar", "spin", "finger_guns", "proud", "tie_flip", "weight_shift",
                     "dance_hiphop", "dance_groove", "dance_goofy"):
        assert required in clips, f"Missing required clip {required}"


def test_cache_busters_and_hooks_wired():
    idx = INDEX_HTML.read_text(encoding="utf-8")
    assert "src/face/MascotFullFace.js?v=4" in idx
    assert "src/app.js?v=36" in idx

    sw_src = SW_JS.read_text(encoding="utf-8")
    assert "const VERSION = 'v4';" in sw_src

    face_src = FACE_JS.read_text(encoding="utf-8")
    assert "/src/face/mascot/engine.js?v=5" in face_src
    assert "/src/face/mascot/jambot-mascot.glb?v=4" in face_src
    assert "musicState" in face_src
    assert "setDanceStyle" in face_src

    app_src = APP_JS.read_text(encoding="utf-8")
    assert "window.__musicTelemetry" in app_src
    assert "window.__mascotSingAmp" in app_src

    eng_src = ENGINE_JS.read_text(encoding="utf-8")
    assert "TIE_SATIN_GAIN" in eng_src
    assert "RightToeBase" in eng_src
    assert "MusicDance" in eng_src


def test_js_syntax_and_music_dance_behavior():
    for path in (APP_JS, FACE_JS, ENGINE_JS, DANCE_JS):
        res = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        assert res.returncode == 0, f"node --check failed for {path}: {res.stderr}"

    script = f"""
import assert from 'node:assert/strict';
import {{
  slugifyTrack, classifyStyle, parseEstimatedLyrics, normalizeLyricTrack, sampleLyricState, MusicDance,
}} from 'file://{DANCE_JS}';

// 1. Slug matches sing-along.html convention
assert.equal(slugifyTrack('ai-got-blazed.mp3'), 'ai-got-blazed');
assert.equal(slugifyTrack('Push It To The Repo!.mp3'), 'Push_It_To_The_Repo_');

// 2. Style classification covers hip-hop, slow guitar, upbeat dance, chill, unknown audio, and overrides
assert.equal(classifyStyle({{ genre: 'Hip-Hop', description: '808 bars' }}, {{ bpm: 92 }}).style, 'hiphop');
const slowGtr = classifyStyle({{ genre: 'Rock', description: 'slow acoustic guitar ballad' }}, {{ bpm: 78 }});
assert.equal(slowGtr.style, 'guitar');
assert.equal(slowGtr.slow, true);
assert.equal(classifyStyle({{ genre: 'Electronic', energy: 'high' }}, {{ bpm: 128 }}).style, 'dance');
assert.equal(classifyStyle({{ genre: 'Jazz' }}, {{ bpm: 84 }}).style, 'chill');
assert.equal(
  classifyStyle({{ genre: 'Unknown', description: 'AI-generated track' }}, {{ bpm: 82, mid: 0.45, lowMid: 0.35, fullBass: 0.3, energy: 0.35, samples: 40 }}).style,
  'guitar'
);
assert.equal(
  classifyStyle({{ genre: 'Unknown' }}, {{ bpm: 94, subBass: 0.52, mid: 0.3, fullBass: 0.5, energy: 0.4, samples: 40 }}).style,
  'hiphop'
);
assert.equal(classifyStyle({{ genre: 'Hip-Hop' }}, {{ bpm: 92 }}, 'guitar').style, 'guitar');

// 3. Sing-along word-level JSON parsing & phase sampling
const norm = normalizeLyricTrack({{
  source: 'suno',
  offset: 0,
  lines: [
    {{ words: [{{ w: 'Rolled', t0: 11.4, t1: 11.8 }}, {{ w: 'up', t0: 11.9, t1: 12.2 }}] }},
    {{ words: [{{ w: '[Guitar]', t0: 15.0, t1: 15.2 }}, {{ w: 'Yeah', t0: 18.0, t1: 18.5 }}] }},
  ],
}});
const intro = sampleLyricState(norm, 3.0, 120);
assert.equal(intro.phase, 'intro');
assert.equal(intro.singAmp, 0);

const singing = sampleLyricState(norm, 11.6, 120);
assert.equal(singing.phase, 'singing');
assert.equal(singing.wordActive, true);
assert.equal(singing.word, 'Rolled');
assert.ok(singing.singAmp > 0.25, 'expected singing mouth amp > 0.25, got ' + singing.singAmp);

const instr = sampleLyricState(norm, 15.5, 120);
assert.equal(instr.phase, 'instrumental');
assert.equal(instr.singAmp, 0);

const outro = sampleLyricState(norm, 21.0, 120);
assert.equal(outro.phase, 'outro');
assert.equal(outro.singAmp, 0);

// 4. Plain-lyrics fallback estimation
const est = normalizeLyricTrack(parseEstimatedLyrics('[Intro]\\n[Verse]\\nHello world tonight\\n[Chorus]\\nSing it loud', 60));
assert.ok(est && est.lines.length === 2);
assert.equal(est.lines[0].section, 'verse');
assert.equal(est.lines[1].section, 'chorus');

// 5. MusicDance live step + applyPose: hip-hop intro head-bob + foot-tap, slow guitar + singing, voice preemption
globalThis.window = {{
  __musicTelemetry: {{
    active: true, track: 'bars.mp3', meta: {{ genre: 'Hip-Hop', description: 'boom bap intro' }},
    bass: 0.6, subBass: 0.65, lowMid: 0.3, mid: 0.25, highMid: 0.2, treble: 0.2, fullBass: 0.62, energy: 0.45,
    isBeat: true, beatCount: 1, bpm: 92, currentTime: 2.0, duration: 140,
  }},
}};
const dance = new MusicDance();
dance.lyricTrack = norm;
dance.trackKey = 'bars.mp3';
dance.lyricSource = 'suno';

const rots = [];
const mockRig = {{
  bones: {{
    Hips: 'Hips', Spine1: 'Spine1', Spine2: 'Spine2', Neck: 'Neck', Head: 'Head',
    LeftShoulder: 'LS', RightShoulder: 'RS', LeftArm: 'LA', RightArm: 'RA',
    LeftForeArm: 'LFA', RightForeArm: 'RFA', RightHand: 'RH', LeftHand: 'LH',
    LeftUpLeg: 'LUL', LeftLeg: 'LL', LeftFoot: 'LF', RightUpLeg: 'RUL', RightLeg: 'RL',
    RightFoot: 'RF', RightToeBase: 'RT',
  }},
  oneShot: null,
  has: (n) => n === 'air_guitar' || n === 'proud',
  fits: () => true,
  play: (arr) => {{ mockRig.played = arr[0]; return 3.0; }},
  rot: (b, axis, ang) => rots.push([b, axis, ang]),
}};

for (let i = 0; i < 24; i++) {{
  dance.step(0.033, false, mockRig);
  dance.applyPose(mockRig, 'X', 'Y', 'Z');
}}
assert.equal(dance.style, 'hiphop');
assert.equal(dance.phase, 'intro');
assert.equal(globalThis.window.__mascotSingAmp, 0);
assert.ok(rots.some(([b, ax, ang]) => b === 'Head' && ax === 'X' && ang > 0.05), 'expected hip-hop intro head bob');
assert.ok(rots.some(([b, ax, ang]) => b === 'RF' && ax === 'X' && ang < -0.05), 'expected hip-hop intro foot tap');

// Switch to slow guitar track during sung word -> air_guitar clip + singing mouth amp > 0
globalThis.window.__musicTelemetry.track = 'acoustic-ballad.mp3';
globalThis.window.__musicTelemetry.meta = {{ genre: 'Country', description: 'slow acoustic guitar ballad' }};
globalThis.window.__musicTelemetry.bpm = 78;
globalThis.window.__musicTelemetry.currentTime = 11.6;
dance.trackKey = 'acoustic-ballad.mp3';
dance.lyricTrack = norm;
dance.lyricSource = 'suno';
dance.nextFlairAt = 0;
for (let i = 0; i < 15; i++) dance.step(0.033, false, mockRig);
assert.equal(dance.style, 'guitar');
assert.equal(dance.slow, true);
assert.equal(dance.phase, 'singing');
assert.equal(mockRig.played, 'air_guitar');
assert.ok(globalThis.window.__mascotSingAmp > 0.2, 'expected singing mouth during guitar vocal');

// Voice busy -> immediately yields singing mouth to real AI speech
dance.step(0.033, true, mockRig);
assert.equal(globalThis.window.__mascotSingAmp, 0);
console.log('ALL MUSIC DANCE BEHAVIOR ASSERTIONS PASSED');
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, f"Node behavior test failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
    assert "ALL MUSIC DANCE BEHAVIOR ASSERTIONS PASSED" in res.stdout

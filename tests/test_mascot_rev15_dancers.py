"""He dances what real dancers danced: recorded clips on the song's beat, also as the body under the hands that perform the words.

Measured on the skeleton while songs of several kinds and tempos play (tests/js/mascot-harness.mjs); the controls show that each
measurement can see the fault it looks for.
"""

import json
import pathlib
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
MASCOT = REPO / "src" / "face" / "mascot"
HARNESS = REPO / "tests" / "js" / "mascot-harness.mjs"
DANCES_GLB = MASCOT / "jambot-dances.glb"
SONGS = {"hiphop92": ("Hip-Hop", 92, 0.6), "hiphop140": ("Hip-Hop", 140, 0.75), "pop112": ("Pop", 112, 0.7), "electronic126": ("Electronic", 126, 0.8), "jazz84": ("Jazz", 84, 0.6)}


def _json(path):
    raw = path.read_bytes()
    return json.loads(raw[20 : 20 + struct.unpack("<I", raw[12:16])[0]])


def _clips():
    r = subprocess.run(["node", "--input-type=module", "-e", f"import {{ CLIPS }} from 'file://{MASCOT}/dances.js'; console.log(JSON.stringify(CLIPS));"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


CLIPS = _clips()


def _play(**sc):
    sc = {"meta": {"genre": "Pop"}, "bpm": 112, "energy": 0.7, "lead": 0, "seconds": 60, "start": 0, "raw": True, "duration": 400, **sc}
    r = subprocess.run(["node", "--no-warnings", str(HARNESS), str(MASCOT / "music-dance.js"), str(MASCOT / "jambot-mascot.glb"), json.dumps(sc)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2500:]
    return json.loads(r.stdout)


@pytest.fixture(scope="module")
def songs():
    with ThreadPoolExecutor(5) as ex:
        return dict(zip(SONGS, ex.map(lambda s: _play(meta={"genre": s[0]}, bpm=s[1], energy=s[2]), SONGS.values())))


@pytest.fixture(scope="module")
def alone():
    """every dance held for two rounds: on him as he is shown, and the bare recording"""
    jobs = [(n, bare) for n in CLIPS for bare in (False, True)]
    with ThreadPoolExecutor(5) as ex:
        return dict(zip(jobs, ex.map(lambda j: _play(force="cap:" + j[0], bpm=CLIPS[j[0]]["bpm"], lead=3, seconds=round(2 * CLIPS[j[0]]["beats"] * 60 / CLIPS[j[0]]["bpm"]), bare=j[1]), jobs)))


def test_the_file_holds_only_dances_for_his_skeleton():
    d, m = _json(DANCES_GLB), _json(MASCOT / "jambot-mascot.glb")
    assert not d.get("meshes") and not d.get("images") and not d.get("materials")
    assert {a["name"] for a in d["animations"]} == set(CLIPS)
    joints = {m["nodes"][i]["name"] for i in m["skins"][0]["joints"]}
    for a in d["animations"]:
        assert {d["nodes"][c["target"]["node"]]["name"] for c in a["channels"]} <= joints
        assert {c["target"]["path"] for c in a["channels"]} <= {"rotation", "translation"}
        length = max(d["accessors"][s["input"]]["max"][0] for s in a["samplers"])
        assert abs(length - CLIPS[a["name"]]["beats"] * 60 / CLIPS[a["name"]]["bpm"]) < 0.02, a["name"]      # whole bars at its tempo
    assert DANCES_GLB.stat().st_size < 700_000


def test_most_of_a_song_is_a_real_dancers_movement(songs):
    for k, r in songs.items():
        cap = r["capture"]
        assert sum(bool(c) for c in cap) / len(cap) > 0.5, k
        assert len(set(cap) - {""}) >= 2, (k, set(cap))
    # and not the whole of it: his own moves (hands up, claps, pointing) come between
    assert all(any(not c for c in r["capture"]) for r in songs.values())


def test_the_dance_is_on_the_beat(songs):
    for k, r in songs.items():
        off = sorted(abs(x) for x in r["offbeat"] if x is not None)
        assert len(off) > 500 and off[int(len(off) * 0.95)] < 0.06, (k, off[int(len(off) * 0.95)])      # beats


def test_nothing_snaps_where_two_dances_meet(songs):
    legs = ("LeftLeg", "RightLeg", "LeftFoot", "RightFoot", "Hips", "Head")
    for k, r in songs.items():
        cap = r["capture"]
        for i in (i for i in range(1, len(cap)) if cap[i] != cap[i - 1]):
            for j in range(max(1, i - 2), min(len(cap), i + 25)):
                for n in legs:
                    a, b = r["pos"][n][j - 1], r["pos"][n][j]
                    assert sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5 < 0.13, (k, n, cap[i - 1], cap[i], j - i)


def test_he_does_what_the_dancer_did(alone):
    for n in CLIPS:
        shown, bare = alone[n, False], alone[n, True]
        for j in ("LeftLeg", "RightLeg", "LeftFoot", "RightFoot", "Head"):
            gap = sorted(sum((x - y) ** 2 for x, y in zip(p, q)) ** 0.5 for p, q in zip(shown["pos"][j], bare["pos"][j]))
            # (three dancers lean so far over that he does not follow them all the way, see test_mascot_rev19_weight.py: his head stays more over his feet)
            far = 0.17 if j == "Head" and n in ("dance_jazz_1", "dance_hiphop_2", "dance_slow_1") else 0.05
            assert gap[int(len(gap) * 0.95)] < far, (n, j, gap[int(len(gap) * 0.95)])
        # planted feet drift no more than the dancer's own did (he pivots and rolls over the ball of the foot)
        assert shown["metrics"]["planted_drift_max_cm"] <= bare["metrics"]["planted_drift_max_cm"] + 1.0, n
        assert shown["metrics"]["planted_drift_max_cm"] < 6.0, (n, shown["metrics"]["planted_drift_max_cm"])      # and no foot skates


def test_credit_for_the_recordings():
    t = (MASCOT / "NOTICE-dances.md").read_text(encoding="utf-8")
    assert "10.5281/zenodo.5838178" in t and "CC BY 4.0" in t and "Wallace" in t and "creativecommons.org/licenses/by/4.0" in t
    assert "changes" in t.lower()      # the licence asks to say that the material was changed


def test_an_interrupted_verse_does_not_snap():
    # the agent starts talking, or the song stops, while his trunk is held calm over a recorded dance
    import test_mascot_rev13_performer as words

    def step(at, **ev):
        r = _play(meta={"genre": "Hip-Hop"}, bpm=92, lyrics=words.song(words.RAP), seconds=26, duration=120, **ev)
        assert r["capture"][at - 2] and r["gesture"][at - 2], "he performs over a dance there"
        return max(sum((a - b) ** 2 for a, b in zip(r["pos"][n][k], r["pos"][n][k - 1])) ** 0.5 * 100 for n in ("Head", "Spine2") for k in range(at, at + 20))

    jobs = [(at, ev) for at in (150, 420, 630) for ev in ({"voice": [[at, 9999]]}, {"events": [{"at": at, "set": {"active": False}}]})]
    with ThreadPoolExecutor(3) as ex:
        steps = list(ex.map(lambda j: step(j[0], **j[1]), jobs))
    assert max(steps) < 6.0, steps


def test_a_loose_thumb_is_not_squeezed():
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", f"""
import assert from 'node:assert/strict';
import {{ thumbFold as f }} from 'file://{MASCOT}/limbs.js';
let last = -40; for (let c = -30; c <= 60; c += .5) {{ assert.ok(f(c) >= last - 1e-9, 'one smooth way: ' + c); assert.ok(f(c) <= c + 1e-9); last = f(c); }}
for (const c of [16, 18, 20, 22]) assert.ok(f(c) < 14, 'loose hand ' + c + ' -> ' + f(c));
for (const c of [36, 46]) assert.equal(f(c), c, 'a fist keeps its thumb');
console.log('OK');"""], capture_output=True, text=True, timeout=60)
    assert "OK" in r.stdout, r.stderr[-800:]


def test_push_it():
    # the words: "push it" pops the hips, "push that build" and a "don't" do not
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", f"""
import assert from 'node:assert/strict';
import {{ idiomAt, conceptOf, CONCEPTS }} from 'file://{MASCOT}/lyric-words.js';
for (const l of [['push', 'it'], ['pushing', 'it', 'up'], ['push', 'it', 'to']]) assert.equal(idiomAt(l, 0).c, 'pushit');
assert.equal(idiomAt(['push', 'that', 'build'], 0), null); assert.equal(conceptOf('push'), 'send'); assert.deepEqual(CONCEPTS.pushit.g, ['pushIt']); assert.equal(CONCEPTS.pushit.neg, 'drop');
console.log('OK');"""], capture_output=True, text=True, timeout=60)
    assert "OK" in r.stdout, r.stderr[-800:]
    # the move: the hips travel, the chest hardly does, nothing jumps, no hand in the jacket or the monitor
    def pops(bpm):
        m = _play(force="pushIt", bpm=bpm, seconds=24, lead=3, meta={"genre": "Hip-Hop"}, hulls=True)
        # he stands turned to one side and changes it now and then; the share of the pop towards the viewer is the same on both
        hips, chest = ([p[2] * 100 for p in m["pos"][k][120:]] for k in ("Hips", "Spine2"))
        side = [p[0] * 100 for p in m["pos"]["Hips"][120:]]; beat = round(1800 / bpm)
        shows = sorted(max(side[i:i + beat]) - min(side[i:i + beat]) for i in range(0, len(side) - beat, beat))
        assert shows[len(shows) // 2] > 5.0, (bpm, shows)      # seen from the front: sideways, in every beat
        runs = lambda v: sorted(max(v[i:i + beat]) - min(v[i:i + beat]) for i in range(0, len(v) - beat, beat))[len(v) // beat // 2]
        assert runs(chest) < 0.6 * runs(hips), (bpm, runs(chest), runs(hips))
        assert m["max_step_cm"] < 14.0 and max(m["inHead"]) <= 0.5 and max(m["inChest"]) <= 0.5, (bpm, m["max_step_cm"])
        # turning points at least 2 cm apart = one pop each
        n, up, ext, best, at = 0, True, hips[0], 0, []
        for i, z in enumerate(hips):
            if up:
                if z > ext: ext, best = z, i
                elif ext - z > 2.0: n, up = n + 1, False; at.append(best); ext = z
            else:
                if z < ext: ext = z
                elif z - ext > 2.0: up, ext, best = True, z, i
        return at, len(hips) / (1800 / bpm)
    at, beats = pops(120)      # fast: one on every beat, at the same place in the beat
    assert 0.93 <= len(at) / beats <= 1.05, (len(at), beats)
    phase = [i % 15 for i in at]; mid = sorted(phase)[len(phase) // 2]
    assert sum(min((x - mid) % 15, (mid - x) % 15) <= 1 for x in phase) >= 0.9 * len(phase), phase
    at, beats = pops(100)      # slower: two normal ones and four quick ones in a bar
    assert 1.35 <= len(at) / beats <= 1.6, (len(at), beats)


def test_he_sings_songs_without_word_times():
    # a cue sheet that knows a singer moves the mouth with the voice; no singer, a solo or silence keeps it closed
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", f"""
import assert from 'node:assert/strict';
import {{ MusicDance }} from 'file://{MASCOT}/music-dance.js';
const rig = {{ bones: {{}}, oneShot: null, has: () => true, fits: () => true, play: () => 0, rot() {{}}, setCapture: () => false }};
const beats = Array.from({{ length: 200 }}, (_, i) => i * 0.6);
async function mouth(vocals, mid, leads, sections) {{
  globalThis.fetch = async (u) => (u.includes('song-cues') ? {{ ok: true, json: async () => ({{ v: 1, duration: 120, bpm: 100, beats, instruments: {{ vocals }}, leads: leads || [], sections: sections || [] }}) }} : {{ ok: false }});
  const tel = {{ active: true, track: 'a.mp3', meta: {{ genre: 'Country guitar' }}, bass: 0.4, subBass: 0.4, lowMid: 0.3, mid: 0, highMid: 0.2, treble: 0.2, fullBass: 0.4, energy: 0.4, isBeat: false, beatCount: 1, bpm: 100, currentTime: 20, duration: 120 }};
  globalThis.window = {{ __musicTelemetry: tel }}; const d = new MusicDance(), out = []; d.step(1 / 30, false, rig); await new Promise((r) => setTimeout(r, 20));
  for (let i = 0; i < 300; i++) {{ tel.currentTime += 1 / 30; tel.mid = mid(i / 30); d.step(1 / 30, false, rig); if (i > 60) out.push(window.__mascotSingAmp); }}
  return out;
}}
const voice = (t) => 0.4 + 0.15 * Math.sin(t * Math.PI * 2 * 3);      // three syllables a second
const sung = await mouth(0.9, voice), opens = sung.filter((v, i) => i && v >= 0.45 && sung[i - 1] < 0.45).length;
assert.ok(Math.max(...sung) > 0.6 && Math.min(...sung) < 0.3, [Math.min(...sung), Math.max(...sung)]); assert.ok(opens >= 20 && opens <= 26, 'opens ' + opens);
assert.equal(Math.max(...await mouth(0.05, voice)), 0, 'an instrumental'); assert.equal(Math.max(...await mouth(0.9, voice, [{{ t0: 15, t1: 60, inst: 'guitar' }}])), 0, 'a solo'); assert.equal(Math.max(...await mouth(0.9, voice, [], [{{ t0: 0, t1: 120, kind: 'instrumental' }}])), 0, 'a part without a singer'); assert.ok(Math.max(...await mouth(0.9, voice, [], [{{ t0: 0, t1: 120, kind: 'verse' }}])) > 0.6, 'a verse'); assert.equal(Math.max(...await mouth(0.9, () => 0.02)), 0, 'silence');
console.log('OK');"""], capture_output=True, text=True, timeout=60)
    assert "OK" in r.stdout, r.stderr[-900:]

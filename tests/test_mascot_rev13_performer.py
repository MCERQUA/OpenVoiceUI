"""rev13: while somebody sings or raps, the 3D JamBot performs the words instead of dancing through a list of moves.

* the hand lands on the stressed word (measured on the real skeleton, with a control: the same measurement on shifted words fails);
* a hook line that comes back brings its gestures back, two songs get two different performances, one song always the same one;
* the words pick the gesture (inflections, idioms, negation); a word he does not know gets a delivery stroke, never a made-up meaning;
* recorded dances and dance moves stay out of a verse and come back in the break; no word timings = no claim about words;
* hands stay out of the monitor and the chest, feet stay where they stand.

All lyric lines here are invented for the tests.
"""

import json
import pathlib
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
MASCOT = REPO / "src" / "face" / "mascot"
HARNESS = REPO / "tests" / "js" / "mascot-harness.mjs"
GLB = MASCOT / "jambot-mascot.glb"
REV10 = REPO / "tests" / "fixtures" / "mascot" / "music-dance-rev10.js"

HOOK = ["Turn the lantern up", "Never drop the ladder", "Turn the lantern up", "Everybody push the river"]
RAP = [
    "Woke at seven with a pencil and a plan", "Count the money twice then I put it in the can", "Call the baker on the phone about the bread",
    "Got a hundred little numbers running circles in my head", "Drive the wagon to the market in the rain", "Lift the heavy barrel up and roll it down again",
    *HOOK,
    "You can tell me stop but my feet refuse to wait", "Write a letter to the captain and I shut the garden gate", "Look at how the kettle and the copper fire glow",
    "One for the harbor and two for the snow", "Listen to the whistle as it cuts across the bay", "I hold it in my heart until the morning takes away",
    *HOOK,
]
OTHER = [
    "Seven yellow bicycles are leaning on the wall", "Throw the window open let the summer hear us all", "Climb the mountain sleeping in a paper boat",
    "Zip the zipper higher on a borrowed winter coat", "Pour another coffee for the teacher and the crew", "Break the silver biscuit give the bigger half to you",
    "Think about the garden when the thunder starts to talk", "Clap along together as we're learning how to walk",
]
SUNG = ["Slowly the evening falls", "I hold you in my heart", "All of the world is quiet", "Reach for the morning light", "Never let me go", "Open the door and fly"]


def song(lines, wps=3.6, start=2.0, pause=0.45, gap_after=None, gap=0.0):
    """word timings the way the aligner writes them: {lines: [{t0, t1, words: [{w, t0, t1}]}]}"""
    t, out = start, []
    for i, line in enumerate(lines):
        words = []
        for w in line.split():
            d = (0.55 + 0.18 * len(re.findall(r"[aeiouy]+", w.lower()))) / wps
            words.append({"w": w, "t0": round(t, 3), "t1": round(t + d * 0.94, 3)})
            t += d
        out.append({"t0": words[0]["t0"], "t1": words[-1]["t1"], "words": words})
        t += pause + (gap if i == gap_after else 0)
    return {"source": "aligned", "lines": out}


def _node(script):
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"STDOUT: {r.stdout}\nSTDERR: {r.stderr[-2500:]}"
    return r.stdout


def _plan(*songs, style=""):
    """the plans of some songs, made by the shipped planner from what the app itself reads out of the file"""
    out = _node(
        f"""
import {{ planSong }} from 'file://{MASCOT}/perform.js';
import {{ normalizeLyricTrack }} from 'file://{MASCOT}/music-dance.js';
const S = {json.dumps(songs)};
console.log(JSON.stringify(S.map((s) => {{ const p = planSong(normalizeLyricTrack(s), {{ style: '{style}' }}); return {{ ...p, events: p.events.filter((e) => e.why !== 'pause') }}; }})));
"""
    )
    return json.loads(out)


def _play(js, lyrics, seconds, start=0.0, **sc):
    sc = {"meta": {"genre": "Hip-Hop"}, "bpm": 92, "energy": 0.7, "lead": 0, "seconds": seconds, "start": start, "raw": True, "duration": 120, "lyrics": lyrics, **sc}
    r = subprocess.run(["node", "--no-warnings", str(HARNESS), str(js), str(GLB), json.dumps(sc)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2500:]
    return json.loads(r.stdout)


@pytest.fixture(scope="module")
def shows():
    jobs = {
        "rap": (MASCOT / "music-dance.js", song(RAP), 52, {"hulls": True}),
        "sung": (MASCOT / "music-dance.js", song(SUNG, wps=1.7), 26, {"hulls": True, "meta": {"genre": "Pop"}}),
        "old": (REV10, song(RAP), 52, {}),
    }
    with ThreadPoolExecutor(3) as ex:
        return {k: f.result() for k, f in {k: ex.submit(_play, j, s, n, **kw) for k, (j, s, n, kw) in jobs.items()}.items()}


def _landing(run, side, onset):
    """seconds between a word's onset and the nearest moment the hand comes to rest after a fast movement (30 frames/s, interpolated), or None"""
    H, C = run["pos"][side + "Hand"], run["pos"]["Spine2"]

    def speed(i):
        return sum((H[i + 1][q] - C[i + 1][q] - H[i - 1][q] + C[i - 1][q]) ** 2 for q in range(3)) ** 0.5 * 15

    lo, hi = max(1, int(onset * 30) - 7), min(len(H) - 1, int(onset * 30) + 8)
    v, best = [speed(i) for i in range(lo, hi)], None
    for pk in range(1, len(v) - 1):
        if v[pk] < 0.45 or v[pk] < v[pk - 1] or v[pk] < v[pk + 1]:
            continue
        q = pk
        while q < len(v) - 1 and v[q] > 0.4 * v[pk]:
            q += 1
        if q == len(v) - 1:
            continue
        land = (lo + q - 1 + (v[q - 1] - 0.4 * v[pk]) / max(1e-6, v[q - 1] - v[q])) / 30 - onset
        if best is None or abs(land) < abs(best):
            best = land
    return best


def _on_the_word(run, events, shift=0.0):
    """share of the planned strokes whose hand really lands within 60 ms of the word (moved by `shift`)"""
    ev = [e for e in events if 1 < e["h"] < len(run["move"] if "move" in run else run["pos"]["Hips"]) / 30 - 1]
    d = [_landing(run, "Left" if e["m"] > 0 else "Right", e["h"] + shift) for e in ev]
    return sum(x is not None and abs(x) <= 0.06 for x in d) / len(d), len(d)


# ── timing: the hand is there when the word is ─────────────────────────────────────────────────────────────────────────
def test_the_hand_lands_on_the_stressed_word(shows):
    plan = _plan(song(RAP), style="hiphop")[0]
    share, n = _on_the_word(shows["rap"], plan["events"])
    assert n >= 40
    assert share >= 0.8, (share, n)
    # controls: the same measurement 170 ms beside the words, and on the dance from before the performer
    assert _on_the_word(shows["rap"], plan["events"], 0.17)[0] < 0.5
    assert _on_the_word(shows["old"], plan["events"])[0] < 0.5


def test_strokes_sit_on_word_onsets_and_never_on_filler_words():
    s = song(RAP)
    plan = _plan(s)[0]
    words = [w for line in s["lines"] for w in line["words"]]
    for e in plan["events"]:
        w = min((w for w in words if w["t0"] <= e["h"] + 1e-6), key=lambda w: e["h"] - w["t0"])
        assert e["h"] - w["t0"] < 0.42 and e["h"] <= w["t1"], (e["g"], e["word"], "between the words")
        assert re.sub(r"[^a-z]", "", w["w"].lower()) == re.sub(r"[^a-z]", "", e["word"])
        assert e["word"] not in ("the", "a", "and", "of", "to", "in", "it", "is", "with"), e


# ── what he remembers ──────────────────────────────────────────────────────────────────────────────────────────────────
def _by_line(plan):
    out = {}
    for e in plan["events"]:
        out.setdefault(e["line"], []).append((e["g"], e["word"]))
    return out


def test_a_hook_line_that_comes_back_brings_its_gestures_back():
    plan = _plan(song(RAP))[0]
    L = _by_line(plan)
    first, again = [L[i] for i in range(6, 10)], [L[i] for i in range(16, 20)]
    assert first == again
    assert first[0] == first[2], "the same line twice inside one hook"
    assert [g for g, _ in first[0]] != [g for g, _ in first[1]]
    # the verses around it are not one loop
    verse = [g for i in (*range(0, 6), *range(10, 16)) for g, _ in L[i]]
    assert len(set(verse)) >= len(verse) * 0.5, verse
    assert not any(a == b for a, b in zip(verse, verse[1:])), "the same gesture twice in a row"


def test_one_song_one_performance_two_songs_two_performances():
    a, a2, b = _plan(song(RAP), song(RAP), song(OTHER))
    assert a == a2
    ga, gb = [e["g"] for e in a["events"]], [e["g"] for e in b["events"]]
    same = sum(x == y for x, y in zip(ga, gb)) / min(len(ga), len(gb))
    assert same < 0.25, (same, ga, gb)
    assert len(set(gb) - set(ga)) >= 5


# ── the words choose ───────────────────────────────────────────────────────────────────────────────────────────────────
def test_words_mean_gestures_and_unknown_words_mean_nothing():
    out = _node(
        f"""
import assert from 'node:assert/strict';
import {{ CONCEPTS, IDIOMS, conceptOf, grave, idiomAt, norm }} from 'file://{MASCOT}/lyric-words.js';
import {{ HANDS }} from 'file://{MASCOT}/hands.js';
// every gesture a word can ask for exists
for (const [n, c] of Object.entries(CONCEPTS)) for (const g of c.g) assert.ok(HANDS[g], n + ' asks for ' + g);
for (const c of Object.values(IDIOMS)) assert.ok(c === '' || CONCEPTS[c], 'idiom ' + c);      // '' = a phrase that must not be taken word for word
const same = (...w) => {{ const c = conceptOf(norm(w[0])); assert.ok(c, w[0]); for (const x of w) assert.equal(conceptOf(norm(x)), c, x + ' is not ' + c); }};
same('run', 'running', "runnin'", 'Runs,'); same('push', 'pushed', 'pushing'); same('money', 'cash'); same('type', 'typing', 'typed'); same('stop', 'stopped', 'stopping');
for (const w of ['harbor', 'biscuit', 'saucer', 'zebra', 'marmalade', 'the', 'of', '', '...']) assert.equal(conceptOf(norm(w)), '', w);
// a short stem lost an e or doubled its letter: "staring" is not a star, "taped" is not a tap
same('stare', 'staring', 'stared', 'stares'); same('tap', 'tapping', 'tapped'); same('rap', 'rapping', 'rapped');
for (const w of ['taped', 'cared', 'hoped', 'mugged']) assert.equal(conceptOf(norm(w)), '', w);
// words nobody acts out mean nothing, in every form
for (const w of ['raped', 'Raping,', "rapin'", 'rapes', 'rapist', 'suicide', 'murdered', 'massacre', 'self-suicide']) {{ assert.equal(conceptOf(norm(w)), '', w); assert.ok(grave(norm(w)), w); }}
for (const w of ['rap', 'rapper', 'grape', 'drape', 'raptor']) assert.ok(!grave(norm(w)), w);
assert.equal(norm('Дом,'), 'дом'); assert.equal(norm('“Café”'), 'café');
// words that only look like others
for (const w of ['bring', 'king', 'bed', 'red', 'nothing-ish']) assert.ok(!['ring', 'one'].includes(conceptOf(w)), w);
assert.equal(idiomAt(['plain', 'talk'], 0), null);
console.log('WORDS OK');
"""
    )
    assert "WORDS OK" in out


def test_no_and_not_turn_a_gesture_around():
    yes, no = _plan(song(["Stop the wagon", "Marmalade"]), song(["Don't stop the wagon", "Marmalade"]))
    g_yes = {e["word"]: e["g"] for e in yes["events"]}
    g_no = {e["word"]: e["g"] for e in no["events"]}
    assert g_yes["stop"] == "stop"
    assert "stop" not in g_no.values(), g_no        # nobody holds up a stopping palm on "don't stop"


def test_unknown_words_get_the_delivery_not_a_meaning():
    plan = _plan(song(["Marmalade zebra harbor biscuit", "Copper saucer velvet orchard"]))[0]
    assert plan["events"] and all(e["why"] in ("flow", "held") for e in plan["events"]), [(e["word"], e["why"]) for e in plan["events"]]


def test_a_grave_line_is_sung_standing_quietly():
    lines = ["Push the money up high", "Marmalade was murdered in the city", "Push the money up high again"]
    quiet = _plan(song(lines))[0]["events"]
    plain = _plan(song([lines[0], lines[1].replace("murdered", "carried"), lines[2]]))[0]["events"]
    assert {e["g"] for e in quiet if e["line"] == 1} == {"settle"}, quiet
    assert {e["g"] for e in plain if e["line"] == 1} != {"settle"}      # (control)
    assert any(e["g"] != "settle" for e in quiet if e["line"] != 1)
    # right behind a raised hand: the hand comes down, it does not hang there through the line
    for pause in (0.0, 0.05, 0.1, 0.2):
        close = _plan(song(["Push the money up", "Murdered him", "Marmalade zebra harbor"], pause=pause))[0]["events"]
        assert [e["g"] for e in close if e["line"] == 1] == ["settle"], (pause, close)


def test_lyrics_in_another_alphabet_are_not_one_repeated_line():
    plan = _plan(song(["Дом река гора", "Снег поле ветер", "Море утро птица", "Город улица мост"]))[0]
    assert len({x["key"] for x in plan["lines"]}) == 4 and not any(x["hook"] for x in plan["lines"]), plan["lines"]
    assert plan["events"] and len({e["g"] for e in plan["events"]}) > 2


def test_a_file_in_the_wrong_order_gives_the_same_performance():
    for good in (song(RAP), song(SUNG, wps=1.7)):
        mixed = {**good, "lines": [{**x, "words": x["words"][::-1]} for x in good["lines"][::-1]]}
        a, b = _plan(good, mixed)
        assert a["delivery"] == b["delivery"] and a["spans"] == b["spans"] and [(e["h"], e["g"]) for e in a["events"]] == [(e["h"], e["g"]) for e in b["events"]]


def test_words_that_arrive_in_the_middle_of_a_line_do_not_pull_the_hands_in():
    out = _node(
        f"""
import {{ Performer }} from 'file://{MASCOT}/perform.js';
import {{ makePose }} from 'file://{MASCOT}/pose.js';
import {{ normalizeLyricTrack }} from 'file://{MASCOT}/music-dance.js';
const lyr = normalizeLyricTrack({json.dumps(song(RAP))}), dt = 1 / 60, c = {{ b: 0, m: 1, a: 1, w1: 0, w2: 0, w4: 0, n: 0, e: 0.7, dt }}, run = (late, jump) => {{
  const p = new Performer(), o = makePose(), out = []; if (!late) p.setSong(lyr, null, '');
  for (let i = 0; i < 420; i++) {{
    const s = (jump && i > 200 ? 6 : 0) + i * dt + 1; if (late && i === 170) p.setSong(lyr, null, '');
    const w = p.step(dt, {{ sec: s, energy: 0.7, section: 0, kind: '' }}, {{ mid: 0, bass: 0, energy: 0 }}); c.b = s * 1.5; if (w > 0) {{ p.write(o, c, dt); out.push([i, w, Math.hypot(o.L_x, o.L_y, o.L_z), Math.hypot(o.R_x, o.R_y, o.R_z)]); }}
  }} return out; }};
console.log(JSON.stringify([run(false, false), run(true, false), run(false, true)]));
"""
    )
    for frames in json.loads(out):
        assert len(frames) > 100
        assert min(min(f[2], f[3]) for f in frames) > 0.18, min(frames, key=lambda f: min(f[2], f[3]))      # metres from the shoulder: a hand that starts at 0 goes through the chest
        w = [0.0] + [f[1] for f in frames]
        assert max(b - a for a, b in zip(w, w[1:])) < 0.08      # he comes in over about a third of a second, never from one frame to the next


def test_singing_is_not_rapping():
    rap, sung = _plan(song(RAP), song(SUNG, wps=1.7))
    assert (rap["delivery"], sung["delivery"]) == ("rap", "sing")

    def rate(p):
        return len(p["events"]) / (p["events"][-1]["h"] - p["events"][0]["h"])

    assert rate(rap) > 1.4 * rate(sung)
    assert min(b["h"] - a["h"] for a, b in zip(sung["events"], sung["events"][1:])) > 0.6
    rock = _plan(song(SUNG, wps=1.7), style="rock")[0]
    assert rock["delivery"] == "rock" and [e["g"] for e in rock["events"]] != [e["g"] for e in sung["events"]]


# ── words here, dancing there ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_verse_is_performed_and_the_break_is_danced():
    s = song(RAP[:6] + OTHER[:4], gap_after=5, gap=14.0)
    verse = (s["lines"][0]["t0"], s["lines"][5]["t1"])
    back = s["lines"][6]["t0"]
    r = _play(MASCOT / "music-dance.js", s, back + 8)
    mv, cap = r["move"], r["capture"]

    def part(a, t0, t1):
        return a[int(t0 * 30) : int(t1 * 30)]

    v = part(mv, *verse)
    assert sum(m == "perform" for m in v) / len(v) > 0.95
    # under the hands a recorded dancer's body: calm to middling ones only
    under = set(part(cap, verse[0] + 1, verse[1]))
    assert under and "" not in under and "dance_hiphop_2" not in under and "dance_lock_1" not in under, under
    gap = part(mv, verse[1] + 1.5, back - 1.5)
    assert "perform" not in gap and any(gap), set(gap)
    assert part(mv, back, back + 7).count("perform") > 6.5 * 30
    assert r["max_step_cm"] < 16.5, (r["max_step_cm"], r["max_step_frame"])


def test_without_word_timings_he_claims_no_words():
    s = song(RAP)
    guessed = {**s, "source": "estimated"}
    out = _node(
        f"""
import assert from 'node:assert/strict';
import {{ MusicDance, normalizeLyricTrack }} from 'file://{MASCOT}/music-dance.js';
import {{ readCues }} from 'file://{MASCOT}/song-context.js';
import {{ Performer }} from 'file://{MASCOT}/perform.js';
import {{ makePose }} from 'file://{MASCOT}/pose.js';
const real = normalizeLyricTrack({json.dumps(s)}), guess = {{ ...normalizeLyricTrack({json.dumps(guessed)}), source: 'estimated' }};
{{ const p = new Performer(); p.setSong(real, null, ''); assert.ok(p.plan.events.length > 30); p.setSong(guess, null, ''); assert.equal(p.plan, null); p.setSong(null, null, ''); assert.equal(p.plan, null); }}
// live voice: strokes only when the cue sheet says that somebody sings, on the voice's accents, and never with a word
const beats = Array.from({{ length: 80 }}, (_, i) => 0.3 + i * 0.6), sheet = (vocals) => readCues({{ v: 1, duration: 48, bpm: 100, beats, downbeat: 0, instruments: {{ vocals }}, energy: Array(96).fill(60), sections: [{{ t0: 0, t1: 48, kind: 'verse' }}] }});
function live(vocals) {{
  const p = new Performer(), P = makePose(); p.setSong(null, sheet(vocals), ''); const g = new Set(); let on = 0, said = '';
  for (let i = 0; i < 900; i++) {{ const sec = i / 30, v = (sec % 0.7) < 0.3 ? 0.6 : 0.12; const w = p.step(1 / 30, {{ sec, lead: '', kind: 'verse', section: 0, energy: .6 }}, {{ mid: v }}); if (w > 0.5) {{ on++; p.write(P, {{ b: sec / 0.6, m: 1, a: 1, e: .6, w1: 0, w2: 0 }}, 1 / 30); g.add(p.gesture); said += p.word; for (const k in P) assert.ok(Number.isFinite(P[k]), k); }} }}
  return {{ on: on / 900, g, said }};
}}
const a = live(0.7), b = live(0.0);
assert.ok(a.on > 0.7, 'performs to the voice: ' + a.on); assert.ok(a.g.size >= 4, [...a.g].join()); assert.equal(a.said, '');
assert.equal(b.on, 0, 'nobody sings: he dances');
console.log('LIVE OK');
"""
    )
    assert "LIVE OK" in out


# ── the body stays whole ───────────────────────────────────────────────────────────────────────────────────────────────
def test_hands_keep_out_of_the_monitor_and_the_chest_and_feet_stay(shows):
    for name in ("rap", "sung"):
        r = shows[name]
        # before the engine's own correction (clearHead) of what is left: a fingertip may graze the case, a hand is never in it
        assert max(r["inHead"]) < 6.5, (name, max(r["inHead"]), r["gesture"][r["inHead"].index(max(r["inHead"]))])
        assert sum(x > 1 for x in r["inHead"]) / len(r["inHead"]) < 0.06, name
        # fingertips that touch the chest may press into the cloth; an elbow never goes through the ribs
        assert max(r["inChest"]) < 3.0 and max(r["elbowInChest"]) < 2.0, (name, max(r["inChest"]), max(r["elbowInChest"]))
        assert r["probeHead"] > 10 and r["probeChest"] > 5, "control: the instrument sees a point that is inside"
        assert r["max_step_cm"] < 16.5, (name, r["max_step_cm"], r["max_step_frame"])


def test_every_gesture_can_be_held_without_a_hand_in_the_monitor():
    names = json.loads(_node(f"import {{ HANDS }} from 'file://{MASCOT}/hands.js'; console.log(JSON.stringify(Object.keys(HANDS)));"))
    assert len(names) >= 80
    ev = [{"at": 12 * i, "force": "g:" + n} for i, n in enumerate(names)]
    parts = [ev[i::3] for i in range(3)]

    def run(p):
        p = [{**e, "at": 45 * i} for i, e in enumerate(p)]
        return p, _play(MASCOT / "music-dance.js", None, len(p) * 1.5, events=p, hulls=True, guard=True)

    with ThreadPoolExecutor(3) as ex:
        for p, r in ex.map(run, parts):
            for i, e in enumerate(p):
                a = slice(45 * i + 20, 45 * i + 45)
                assert max(r["inHead"][a]) < 7.0 and max(r["inChest"][a]) < 3.0 and max(r["elbowInChest"][a]) < 2.0, (e["force"], max(r["inHead"][a]), max(r["inChest"][a]), max(r["elbowInChest"][a]))


# ── wiring ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_the_plan_is_cheap_and_nothing_is_stored_in_the_browser():
    out = _node(
        f"""
import {{ planSong }} from 'file://{MASCOT}/perform.js';
import {{ normalizeLyricTrack }} from 'file://{MASCOT}/music-dance.js';
const s = normalizeLyricTrack({json.dumps(song((RAP + OTHER) * 3))}); let best = 1e9; for (let i = 0; i < 15; i++) {{ const t = performance.now(); planSong(s, null); best = Math.min(best, performance.now() - t); }}
console.log(best);
"""
    )
    assert float(out) < 200, out      # (a few ms on a desktop; the bound only catches a planner that got slower by an order of magnitude)
    for f in ("perform.js", "hands.js", "lyric-words.js"):
        t = (MASCOT / f).read_text()
        assert "localStorage" not in t and "sessionStorage" not in t and "fetch(" not in t
    md, eng = (MASCOT / "music-dance.js").read_text(), (MASCOT / "engine.js").read_text()
    assert "from './perform.js?v=11'" in md and "performer.applyFingers(" in eng


def test_his_strokes_read_a_long_songs_loudness_at_the_songs_own_speed():
    """A long song's sheet keeps one loudness value per second instead of two; the strokes must be as big as with the full curve."""
    out = _node(
        f"""
import {{ planSong }} from 'file://{MASCOT}/perform.js';
import {{ readCues }} from 'file://{MASCOT}/song-context.js';
import {{ normalizeLyricTrack }} from 'file://{MASCOT}/music-dance.js';
const lyrics = normalizeLyricTrack({json.dumps(song(RAP))}), len = 60;
const cues = (hz) => readCues({{ v: 1, duration: len, energy: Array.from({{ length: len * hz }}, (_, i) => Math.floor(i / hz)), sources: hz === 1 ? {{ energy_hz: '1' }} : {{}} }});
const loud = (hz) => planSong(lyrics, {{ style: '', cues: cues(hz) }}).events.map((e) => e.e);
console.log(JSON.stringify([loud(2), loud(1)]));
"""
    )
    full, halved = json.loads(out)
    assert len(full) == len(halved) > 10 and max(full) > 0.3
    assert all(abs(a - b) <= 0.011 for a, b in zip(full, halved))      # (at most one step of the coarser curve apart)

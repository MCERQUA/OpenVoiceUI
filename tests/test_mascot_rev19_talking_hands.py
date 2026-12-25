"""Talking hands (src/face/mascot/acting.js), and three signs that are about both hands: the pile of hands, the truck horn, the talking hand.

While he talked he held his hands out and opened and closed the fingers with every gesture, which read as squeezing. The checks: the fingers
of a hand that talks are loose and still, the ARM moves, on the stressed syllables; he rests in the pauses; and he does not repeat himself."""
import json
import math
import subprocess
from pathlib import Path

import pytest

from test_mascot_rev15_dancers import _play
from test_mascot_rev17_hands import BPM, FINGERS, SIDES, _ang, _hands, _held, _j, _len, _sub, _to_bone

ACTING = Path(__file__).resolve().parents[1] / "src/face/mascot/acting.js"

SPEECH = """
const { Acting } = await import(%(js)s);
let seed = 7; Math.random = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 4294967296; };
// [what he says, how loud, the pause after it (s)]
const TALK = [['Sure.', .5, .7], ['I looked at the numbers for this month and they are better than I thought.', .55, .5],
  ['The new page brings in more calls, and people stay on it longer, so we should keep going in that direction.', .7, 1.2], ['It is quiet at night.', .25, .9],
  ['That is a huge step for the whole team!', 1, 1.2], ['Want me to send it over to you?', .6, 1.2]];
const loud = (text, l, u) => { let at = 0; for (const w of text.split(' ')) { const a = at / 15, d = w.length / 15; if (u >= a && u < a + d) return l * (.25 + .75 * (w.length > 4 ? 1 : .55) * Math.sin(Math.PI * Math.min(1, (u - a) / d * 1.4)) ** 2); at += w.length + 1; } return 0; };
const out = { started: [], shapes: [], drops: 0, talk: 0, up: 0, pause: 0, held: 0 };
for (let r = 0; r < 25; r++) {
  const A = new Acting(), all = TALK.map((x) => x[0]).join(' '); let name = null;
  for (const [text, l, gap] of TALK) for (let u = 0, D = text.length / 15; u < D + gap; u += 1 / 60) {
    const p = A.step(1 / 60, { state: 'speaking', amp: u < D ? loud(text, l, u) : 0, text: all, busy: false }), G = A.ges, g = G && G.t < G.dur ? G.name : '';
    if (g && (g !== name || G.t < 1 / 50)) out.started.push([r, g]); name = g;
    if (u < D) { out.talk++; if (g) out.up++; } else if (u > D + 0.9) { out.pause++; if (g) out.held++; }
    if (p) for (const k of ['L_', 'R_']) if (p[k + 'w'] > 0.6 && !['count', 'chin'].includes(A.lastG)) out.shapes.push([+p[k + 'cu'].toFixed(3), +(p[k + 'lo'] || 0).toFixed(3)]);
  }
}
out.shapes = [Math.min(...out.shapes.map((x) => x[0])), Math.max(...out.shapes.map((x) => x[0])), Math.min(...out.shapes.map((x) => x[1]))];
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def speech():
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", SPEECH % {"js": json.dumps(ACTING.as_uri())}], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


def test_the_fingers_of_a_talking_hand_stay_loose(speech):
    lo, hi, still = speech["shapes"]
    assert hi - lo < 0.12, f"the curl goes from {lo} to {hi} while he talks: that is squeezing"
    assert still > 0.5, "and the recording underneath does not close them either"


def test_he_never_makes_the_same_gesture_twice_in_a_row(speech):
    s = speech["started"]
    assert len(s) > 100 and len({g for _, g in s}) >= 9
    assert not [a for a, b in zip(s, s[1:]) if a == b]


def test_his_hands_rest_when_he_pauses(speech):
    assert 0.35 < speech["up"] / speech["talk"] < 0.8, "neither always up nor hardly ever"
    assert speech["held"] / speech["pause"] < 0.02


def _landings(run):
    """per landing of the pile: (which one, how far beside, how far above the lower palm, how high the two are against his head), cm"""
    out = []
    # the first hand lands with the word, the others from then on with the beat
    for k in range(3):
        for f, lead in _held(run, 0, 1.5):      # (after that he makes ready for the next word)
            n, u = divmod(f["t"] - 0.6, 2.2)
            at = n * 2.2 + 0.6
            beat = 60 / BPM
            second = math.ceil((at + 0.44) / beat - 1e-6) * beat - at      # (it needs 0.34 s, and the first one lies there for a moment)
            due = 0 if k == 0 else second + (k - 1) * beat
            if not due + 0.02 <= u <= due + 0.1:
                continue
            a, b = (_j(f, s, "Middle", 1) for s in SIDES)
            wr = [_j(f, s) for s in SIDES]
            # the place of the palm 8 cm from the wrist towards the knuckles
            p = [[w[i] + (m[i] - w[i]) * 8 / _len(_sub(m, w)) for i in range(3)] for w, m in zip(wr, (a, b))]
            top = lead if k % 2 == 0 else SIDES[1 - SIDES.index(lead)]
            d = _sub(p[0], p[1]) if top == "Left" else _sub(p[1], p[0])
            out.append((k, math.hypot(d[0], d[2]), d[1], (p[0][1] + p[1][1]) / 2 - f["head"][13] * 100))
    return out


def test_stacked_hands_lie_on_each_other_and_climb():
    got = _landings(_hands("g:stack", fps=60, seconds=14))
    assert len(got) > 30
    for k, side, up, _ in got:
        assert side < 3 and 3.8 < up < 6.6, f"landing {k}: {side:.1f} cm beside, {up:.1f} cm above"
    high = [sum(y for k, _, _, y in got if k == n) / sum(1 for k, *_ in got if k == n) for n in range(3)]
    assert all(b - a > 2.5 for a, b in zip(high, high[1:])), high


def test_the_talking_hand_moves_and_its_fingers_do_not():
    fr = _held(_hands("g:talk", fps=60), 0.05, 0.9)
    for side in SIDES:
        F = [f for f, lead in fr if lead == side]
        bend = [[_ang(_sub(_j(f, side, g, 2, True), _j(f, side, g, 1, True)), _sub(_j(f, side, g, 4, True), _j(f, side, g, 3, True))) for f in F] for g in FINGERS[1:]]
        assert max(max(b) - min(b) for b in bend) < 8
        w = [_j(f, side) for f in F]
        assert max(_len(_sub(a, b)) for a in w for b in w) > 5, "it comes out from the mouth"


def test_the_horn_is_pulled_down_on_the_beat():
    F = _hands("airHorn", fps=60, seconds=10)["fingers"]
    y = [max(_j(f, s)[1] for s in SIDES) - f["head"][13] * 100 for f in F]      # the fist that hangs on the cord; now and then it is the other one
    at = [(f["t"] * BPM / 60) % 4 for f in F]

    def mid(a, b):
        v = sorted(h for h, t in zip(y, at) if a <= t < b)
        return v[len(v) // 2]

    # high up between the blasts, down with each: beats 0 and 1 short, beat 2 long
    for up, down in (((3.4, 3.7), (0, 0.25)), ((0.6, 0.8), (1, 1.25)), ((1.6, 1.8), (2.05, 3))):
        assert mid(*up) - mid(*down) > 10, (up, mid(*up), down, mid(*down))
    assert max(y) > 15, "it starts beside his head"


def _dirs(f, side):
    """where index and little finger point, in the hand's own frame"""
    return [_sub(_j(f, side, g, 4, True), _j(f, side, g, 1, True)) for g in ("Index", "Pinky")]


def test_the_horns_stand_side_by_side_with_the_thumb_over_the_folded_two():
    for f, lead in _held(_hands("g:horns", fps=60)):
        i, p = _dirs(f, lead)
        assert _ang(i, p) < 14, f"index and little finger {_ang(i, p):.0f} degrees apart"
        assert max(_ang(i, [0, 1, 0]), _ang(p, [0, 1, 0])) < 14, "both straight up out of the hand"
        tip = _j(f, lead, "Thumb", 4)
        over = min(_to_bone(tip, _j(f, lead, g, 2), _j(f, lead, g, 3)) for g in ("Middle", "Ring"))
        assert over < 3, f"the thumb is {over:.1f} cm from the folded fingers"


def test_an_open_talking_hand_is_not_a_claw():
    for f, lead in _held(_hands("g:talk", fps=60), 0.05, 0.9):
        d = [_sub(_j(f, lead, g, 4, True), _j(f, lead, g, 1, True)) for g in FINGERS[1:]]
        lean = [math.degrees(math.atan2(v[0], v[1])) for v in d]      # sideways, seen onto the palm
        assert max(lean) - min(lean) < 14, f"the fingers fan out over {max(lean) - min(lean):.0f} degrees"


def test_an_arm_that_goes_through_straight_does_not_throw_its_elbow_round():
    # "quiet" eight times: between two of them the right arm goes out nearly straight and bends to its other side
    lines = [{"t0": round(1.5 + 0.9 * i, 3), "t1": round(1.8 + 0.9 * i, 3), "w": "quiet", "words": [{"w": "quiet", "t0": round(1.5 + 0.9 * i, 3), "t1": round(1.8 + 0.9 * i, 3)}]} for i in range(8)]
    P = _play(bpm=100, lyrics={"source": "aligned", "lines": lines}, contact=True, lead=0, seconds=10, energy=0.7, start=0, fps=60, raw=True, arms=True)["pos"]
    for j in ("RightHand", "LeftHand", "RightForeArm", "LeftForeArm"):
        worst = max(math.dist(a, b) * 100 for a, b in zip(P[j][60:], P[j][61:]))
        assert worst < 5.5, f"{j} goes {worst:.1f} cm in one frame"


COUNTS = """
const { Acting, fingersFor } = await import(%(js)s);
const words = ['Three things to fix.', 'Second, the menu.', 'Step 4 is the photo.', '2. The phone number.', 'First, the logo.', 'Number nine is new.', '1200 calls came in.', 'Remember the logo.'];
const shown = {};
for (const text of ['One, the logo.', 'Two, the menu.', 'Three, the photos.']) {
  const A = new Acting(); let best = 0;
  for (let u = 0; u < 1.1; u += 1 / 60) { const p = A.step(1 / 60, { state: 'speaking', amp: .6, text, busy: false }); for (const k of ['L_', 'R_']) if (p[k + 'w'] > 0.6) best = Math.max(best, p[k + 'ct']); }
  shown[text] = +best.toFixed(2);
}
process.stdout.write(JSON.stringify({ n: words.map(fingersFor), shown }));
"""


def test_he_holds_up_as_many_fingers_as_he_says():
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", COUNTS % {"js": json.dumps(ACTING.as_uri())}], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    out = json.loads(r.stdout)
    assert out["n"] == [3, 2, 4, 2, 1, 1, 1, 1]
    assert [round(v) for v in out["shown"].values()] == [1, 2, 3], out["shown"]

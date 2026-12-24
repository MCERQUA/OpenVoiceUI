"""A hand on its way from one place to the next, and the pile of hands in time with the song (contact.js, limbs.js, hands.js).

The harness runs the engine's own monitor guard here (`guard`): how deep a hand is in his monitor and how far it goes in one frame both
depend on it, and a test without it cannot see either."""
import math
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_mascot_rev15_dancers import _play
from test_mascot_rev17_hands import CUES, SIDES, _hands, _j

PAIRS = [("say", "listen", "tell", "hear"), ("listen", "heart"), ("talk", "think"), ("speak", "quiet"), ("listen", "quiet"), ("pray", "listen")]
GAPS = (0.5, 0.7, 0.9, 1.3)


def _sung(words, gap):
    W = [{"w": w, "t0": round(1.5 + gap * i, 3), "t1": round(1.8 + gap * i, 3)} for i, w in enumerate((words * 4)[:8])]
    lyrics = {"source": "aligned", "lines": [{"t0": w["t0"], "t1": w["t1"], "w": w["w"], "words": [w]} for w in W]}
    r = _play(bpm=100, lyrics=lyrics, contact=True, arms=True, guard=True, lead=0, seconds=math.ceil(2.5 + gap * 8), start=0, fps=60)
    far = {j: max(math.dist(a, b) * 100 for s in SIDES for a, b in zip(r["pos"][s + j][60:], r["pos"][s + j][61:])) for j in ("ForeArm", "Hand")}
    return far["ForeArm"], far["Hand"], r["inside"][60:]


@pytest.fixture(scope="module")
def sung():
    jobs = [(w, g) for w in PAIRS for g in GAPS]
    with ThreadPoolExecutor(2) as ex:
        return dict(zip(jobs, ex.map(lambda j: _sung(*j), jobs)))


def test_no_hand_goes_through_the_monitor(sung):
    """a hand that is only near a place, or still on its way to one, is kept out of the monitor like any other"""
    deep = {k: round(max(v[2]), 1) for k, v in sung.items() if max(v[2]) > 3}
    assert not deep, f"cm inside: {deep}"
    assert sum(x > 2 for v in sung.values() for x in v[2]) <= 4, "frames with a hand more than 2 cm inside, of all of them"


def test_no_elbow_and_no_hand_jumps_between_two_words(sung):
    """cm in one frame at 60 a second. The elbow is braked against the frame before, not against the last pass of the same frame"""
    assert max(v[0] for v in sung.values()) < 12, {k: round(v[0], 1) for k, v in sung.items() if v[0] >= 12}
    assert max(v[1] for v in sung.values()) < 13, {k: round(v[1], 1) for k, v in sung.items() if v[1] >= 13}


# [beats a minute, seconds from landing to landing]: a song he counts by every other beat, he stacks by every other beat
@pytest.mark.parametrize("bpm,every", [(84, 60 / 84), (100, 0.6), (128, 60 / 128), (170, 120 / 170)])
def test_the_stack_lands_on_the_beat(bpm, every):
    cues = {**CUES, "bpm": bpm, "beats": [i * 60 / bpm for i in range(1500)]}
    F = _hands("g:stack", bpm=bpm, cues=cues, fps=60, seconds=16)["fingers"]
    side = [math.hypot(*(_j(f, SIDES[0], "Middle", 1)[i] - _j(f, SIDES[1], "Middle", 1)[i] for i in (0, 2))) for f in F]      # how far beside each other the two are (cm)
    land = []      # a hand that was out beside the pile is on it again
    out = False
    for f, d in zip(F, side):
        u = (f["t"] - 0.6) % 2.2
        if d > 9:
            out = True
        elif out and d < 3.5:
            out = False
            if every * 0.5 < u < 1.7:      # (the first landing is the word's own)
                land.append(f["t"] / every)
    assert len(land) >= 5, land
    off = [(x - round(x)) * every for x in land]
    assert max(abs(o) for o in off) < 0.09, [round(o, 3) for o in off]

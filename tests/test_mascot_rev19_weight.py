"""He is a person with weight, not a puppet on strings (src/face/mascot/body.js, perform.js).

Three things made him look like one, each measured here on the skeleton; the controls put two of them back:
a trunk folded over to the side, two shoes that are set down somewhere else in the same moment, and a pelvis that is jerked sideways or up and down.
"""

import json
import math
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_mascot_rev17_legs import FACE, REPO

DANCES = re.findall(r"^\s+(dance_\w+): \{", (REPO / FACE / "dances.js").read_text(), re.M)
FPS = 60
LEAN_DEG = 18.5
SONGS = {"a": ("Hip-Hop", 88), "b": ("Hip-Hop", 104), "c": ("Pop", 120)}


def _words(bpm, seconds):
    """made-up words, seven to a line, a line to a bar: he sings along the whole time and changes his standing leg every other line"""
    beat, names = 60 / bpm, "you me stop love night fire money home".split()
    lines, t, i = [], 2 * beat, 0
    while t < seconds:
        ws = [{"w": names[(i * 3 + k * 5) % len(names)], "t0": round(t + k * beat / 2, 3), "t1": round(t + (k + 0.8) * beat / 2, 3)} for k in range(7)]
        lines.append({"t0": ws[0]["t0"], "t1": ws[-1]["t1"], "w": " ".join(w["w"] for w in ws), "words": ws})
        t, i = t + 4 * beat, i + 1
    return {"source": "aligned", "lines": lines}


def _play(root=REPO, **sc):
    sc = {"meta": {"genre": "Pop"}, "bpm": 104, "energy": 0.6, "lead": 0, "seconds": 20, "duration": 400, "fps": FPS, "raw": True, **sc}
    r = subprocess.run(["node", "--no-warnings", str(root / "tests/js/mascot-harness.mjs"), str(root / FACE / "music-dance.js"), str(root / FACE / "jambot-mascot.glb"), json.dumps(sc)], capture_output=True, text=True, timeout=200)
    assert r.returncode == 0, r.stderr[-2500:]
    return json.loads(r.stdout)


def _sing(root, name, seconds=70):
    genre, bpm = SONGS[name]
    return _play(root, meta={"genre": genre}, bpm=bpm, seconds=seconds, start=0, lyrics=_words(bpm, seconds + 5))


def _leans(run):
    """degrees between the trunk (hip joints to neck) and the upright, to the side of the pelvis, once he is in the dance"""
    p, out = run["pos"], []
    for le, ri, n in zip(p["LeftUpLeg"], p["RightUpLeg"], p["Neck"]):
        t, w = [n[k] - (le[k] + ri[k]) / 2 for k in range(3)], math.hypot(le[0] - ri[0], le[2] - ri[2])
        out.append(abs(math.degrees(math.asin((t[0] * (le[0] - ri[0]) + t[2] * (le[2] - ri[2])) / w / math.hypot(*t)))))
    return out[3 * FPS :]


def _hops(run):
    """how often both shoes travel over the floor in the same moment: heel and ball of either faster than 30 cm/s, for 50 ms or more"""
    p, n, hops = run["pos"], 0, 0

    def speed(j, i):
        return math.hypot(p[j][i][0] - p[j][i - 1][0], p[j][i][2] - p[j][i - 1][2]) * 100 * FPS

    for i in range(1, len(p["Hips"])):
        n = n + 1 if min(speed(s + j, i) for s in ("Left", "Right") for j in ("Foot", "ToeBase")) > 30 else 0
        hops += n == 3
    return hops


def _jerks(run, axis, limit):
    """how often the pelvis is accelerated by more than `limit` m/s2 (once per quarter of a second)"""
    h, hits, last = [p[axis] for p in run["pos"]["Hips"]], 0, -99
    for i in range(2, len(h)):
        if abs(h[i] - 2 * h[i - 1] + h[i - 2]) * FPS * FPS > limit:
            hits += i - last > FPS // 4
            last = i
    return hits


@pytest.fixture(scope="module")
def dances():
    with ThreadPoolExecutor(2) as ex:
        return dict(zip(DANCES, ex.map(lambda d: _leans(_play(force=f"cap:{d}")), DANCES)))


@pytest.fixture(scope="module")
def songs():
    with ThreadPoolExecutor(2) as ex:
        return dict(zip(SONGS, ex.map(lambda s: _sing(REPO, s), SONGS)))


@pytest.fixture()
def without(tmp_path):
    """his code with one piece taken out"""

    def make(file, old, new):
        root = tmp_path / "app"
        shutil.copytree(REPO / FACE, root / FACE)
        (root / "tests/js").mkdir(parents=True)
        shutil.copy(REPO / "tests/js/mascot-harness.mjs", root / "tests/js")
        src = (root / FACE / file).read_text()
        assert src.count(old) == 1, old
        (root / FACE / file).write_text(src.replace(old, new))
        return root

    return make


def test_no_dance_folds_him_over_to_the_side(dances):
    assert len(dances) >= 12
    assert {n: round(max(x)) for n, x in dances.items() if max(x) > LEAN_DEG} == {}


def test_the_dances_still_lean(dances):
    """held back, not stiff: the far ones use what is allowed, the others keep what they had"""
    assert min(max(dances[n]) for n in ("dance_jazz_1", "dance_hiphop_2", "dance_slow_1")) > 14
    assert max(dances["dance_hiphop_1"]) > 11 and max(dances["dance_lock_1"]) > 12


def test_two_shoes_are_not_set_down_elsewhere_at_once(songs):
    assert all(len(set(filter(None, s["capture"]))) >= 3 for s in songs.values()), "recorded dances are under his signs"
    assert sum(_hops(s) for s in songs.values()) <= 3, {n: _hops(s) for n, s in songs.items()}


def test_the_pelvis_is_not_jerked(songs):
    side, up = ({n: _jerks(s, axis, g) for n, s in songs.items()} for axis, g in ((0, 12), (1, 20)))
    assert sum(side.values()) <= 3, side
    assert sum(up.values()) <= 4, up


def test_control_without_the_limit_he_folds_over(without):
    assert max(_leans(_play(without("body.js", "this.upright(dt, opt.clip || '');", ""), force="cap:dance_jazz_1"))) > 28


def test_control_a_stance_of_his_own_over_a_dance_shoves_both_shoes(without):
    assert _hops(_sing(without("perform.js", "this.own = 1 - (c.cap || 0);", "this.own = 1;"), "a")) >= 5

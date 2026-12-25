"""His legs: one shoe is always on the floor, a knee never looks backwards, and a standing shoe stays where it stands.

Measured on the skeleton (tests/js/mascot-harness.mjs, `legs`) in every dance move he has and through whole songs; the controls take
each protection out of body.js and must see the fault come back.
"""

import json
import pathlib
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
FACE = pathlib.PurePath("src/face/mascot")
SONGS = {"hiphop92": ("Hip-Hop", 92, 0.6), "pop122": ("Pop", 122, 0.75), "reggae76": ("Reggae", 76, 0.55)}
BOTH_UP_CM = 1.5
TURNED_DEG = 12
KNEE_TO_SHOE_DEG = 40


def _moves(root):
    src = (root / FACE / "choreo.js").read_text()
    body = src[src.index("const MOVES") : src.index("\n};", src.index("const MOVES"))]
    return re.findall(r"^  (\w+)\(o", body, re.M)


MOVES = _moves(REPO)


def _play(root=REPO, **sc):
    sc = {"meta": {"genre": "Pop"}, "bpm": 104, "energy": 0.7, "lead": 1, "seconds": 9, "duration": 400, "legs": True, **sc}
    r = subprocess.run(["node", "--no-warnings", str(root / "tests/js/mascot-harness.mjs"), str(root / FACE / "music-dance.js"), str(root / FACE / "jambot-mascot.glb"), json.dumps(sc)], capture_output=True, text=True, timeout=150)
    assert r.returncode == 0, r.stderr[-2500:]
    return json.loads(r.stdout)["legs"][30:]


def _both_up(run):
    return max(min(left[0], right[0]) for left, right in run)


def _turned(run):
    return max((a for f in run for leg in f for a in leg[1:3] if a is not None), default=0)


def _apart(run):
    return max((leg[4] for f in run for leg in f if leg[4] is not None), default=0)


def _slides(run):
    """frames in which a shoe on the floor moves on by more than 1.2 cm (36 cm a second)"""
    return sum(leg[3] > 1.2 and leg[0] < 0.6 and was[0] < 0.6 for a, b in zip(run, run[1:]) for was, leg in zip(a, b))


def _farthest(run):
    """the farthest a shoe on the floor moves on in one frame (cm)"""
    return max(leg[3] for a, b in zip(run, run[1:]) for was, leg in zip(a, b) if leg[0] < 0.6 and was[0] < 0.6)


@pytest.fixture(scope="module")
def runs():
    with ThreadPoolExecutor(3) as ex:
        out = dict(zip(MOVES, ex.map(lambda m: _play(force=m), MOVES)))
        out.update(zip(SONGS, ex.map(lambda s: _play(meta={"genre": s[0]}, bpm=s[1], energy=s[2], seconds=60), SONGS.values())))
    return out


@pytest.fixture()
def without(tmp_path):
    """his code with one piece of body.js taken out"""

    def make(old, new):
        root = tmp_path / "app"
        shutil.copytree(REPO / FACE, root / FACE)
        (root / "tests/js").mkdir(parents=True)
        shutil.copy(REPO / "tests/js/mascot-harness.mjs", root / "tests/js")
        src = (root / FACE / "body.js").read_text()
        assert src.count(old) == 1, old
        (root / FACE / "body.js").write_text(src.replace(old, new))
        return root

    return make


def test_every_move_is_measured(runs):
    assert len(MOVES) >= 15 and {"pushIt", "stepTouch", "groove"} <= set(MOVES)
    assert all(len(r) > 200 for r in runs.values())


def test_one_shoe_is_always_on_the_floor(runs):
    assert {n: up for n, r in runs.items() if (up := _both_up(r)) > BOTH_UP_CM} == {}


def test_a_knee_never_looks_backwards(runs):
    assert {n: a for n, r in runs.items() if (a := _turned(r)) > TURNED_DEG} == {}


def test_a_knee_points_where_the_shoe_points(runs):
    assert {n: a for n in MOVES if (a := _apart(runs[n])) > KNEE_TO_SHOE_DEG} == {}


def test_a_standing_shoe_stays(runs):
    assert {n: s for n in MOVES if (s := _slides(runs[n])) > 0} == {}
    assert {n: s for n in SONGS if (s := _slides(runs[n])) > 12} == {}, "recorded dances slide a shoe on purpose now and then"


def test_control_without_the_common_floor_both_leave_it(without):
    root = without("if (both > 0) for (const f of this.feet)", "if (both > 9) for (const f of this.feet)")
    assert _both_up(_play(root, meta={"genre": "Hip-Hop"}, bpm=100, energy=0.8, seconds=90)) > BOTH_UP_CM


def test_control_without_the_hinge_the_trousers_stay_behind(without):
    root = without("this.chain(up, lo, ft, f.tgt, pole); this.hinge(f, up, lo, ft, f.tgt, pole);", "this.chain(up, lo, ft, f.tgt, pole);")
    assert _turned(_play(root, force="pushIt")) > TURNED_DEG


def test_control_a_knee_that_ignores_the_turned_shoe_looks_backwards(without):
    root = without("if (f.yaw) pole.applyAxisAngle(Y, f.yaw);", "")
    assert _apart(_play(root, force="pushIt")) > KNEE_TO_SHOE_DEG


def test_without_taking_turns_a_shoe_slides_more(without):
    """the clapping side step is the move in which both shoes are down while the weight goes over"""
    play = dict(force="stepTouch", lead=2, energy=0.6, seconds=20)
    root = without("mine = turn || f.ml >= 0.004 || f.step > 0;", "mine = true;")
    assert _farthest(_play(**play)) < 0.35 < 0.45 < _farthest(_play(root, **play))

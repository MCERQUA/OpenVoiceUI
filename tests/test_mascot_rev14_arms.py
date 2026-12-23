"""The arms are built like arms: elbows fold like hinges, wrists stay inside what a wrist can do, thumbs are there, hands are used.

What is measured is the skeleton itself while he dances and gestures, and every check is also run on the arms as they were before
(no ArmLayer), where it has to fail: that is the proof that it can see the fault.
"""

import json
import pathlib
import random
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
MASCOT = REPO / "src" / "face" / "mascot"
HARNESS = REPO / "tests" / "js" / "mascot-harness.mjs"
GLB = MASCOT / "jambot-mascot.glb"
DANCES = ("groove", "shoulders", "stepTouch", "snap", "clap", "raise", "wave", "pump", "point", "rap", "sing", "heart", "hips", "skank", "airGuitar", "airDrums", "airKeys", "airHorn")
GESTURES = ("stop", "three", "phone", "sleep", "back", "me", "open", "money")


def _node(script):
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"STDOUT: {r.stdout}\nSTDERR: {r.stderr[-2500:]}"
    return r.stdout


def _play(names, each=90, **sc):
    sc = {"meta": {"genre": "Pop"}, "bpm": 104, "energy": 0.8, "lead": 0, "seconds": len(names) * each / 30, "start": 0, "raw": True, "duration": 400, "arms": True, "events": [{"at": each * i, "force": n} for i, n in enumerate(names)], **sc}
    r = subprocess.run(["node", "--no-warnings", str(HARNESS), str(MASCOT / "music-dance.js"), str(GLB), json.dumps(sc)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2500:]
    return json.loads(r.stdout)


@pytest.fixture(scope="module")
def runs():
    jobs = {(k, w): (n, {"noArms": not w}) for k, n in (("dances", DANCES), ("gestures", tuple("g:" + g for g in GESTURES))) for w in (True, False)}
    jobs["dances", "arms only"] = (DANCES, {"noContact": True})
    with ThreadPoolExecutor(4) as ex:
        return {k: f.result() for k, f in {k: ex.submit(_play, n, **kw) for k, (n, kw) in jobs.items()}.items()}


def test_wrists_bend_and_turn_only_as_far_as_wrists_do(runs):
    for kind in ("dances", "gestures"):
        new, old = runs[kind, True]["joints"], runs[kind, False]["joints"]
        # the angle between forearm and hand, read from where the joints are
        assert max(max(f["wrist"]) for f in new) < 62, max(max(f["wrist"]) for f in new)
        # how far the palm is turned from the neutral hand, read from the elbow's fold and the knuckles
        assert max(max(abs(x) for x in f["turn"]) for f in new) < 100, max(max(abs(x) for x in f["turn"]) for f in new)
        # and it never flips over from one frame to the next
        assert max(abs(a - b) for f, g in zip(new, new[1:]) for a, b in zip(f["turn"], g["turn"])) < 40
    old = runs["dances", False]["joints"]
    assert max(max(f["wrist"]) for f in old) > 75 or max(max(abs(x) for x in f["turn"]) for f in old) > 120, "control: the arms before this did what no wrist can"


SEEDS = (1, 3, 5, 7, 11, 23, 42, 99, 1234)


@pytest.fixture(scope="module")
def shuffled():
    # every move and gesture, three seconds each, in nine shuffled orders
    names = json.loads(_node(f"import {{ HANDS }} from 'file://{MASCOT}/hands.js'; console.log(JSON.stringify(Object.keys(HANDS)));"))
    allm = list(DANCES) + ["nod", "thighTap"] + ["g:" + n for n in names]

    def run(seed):
        order = allm[:]
        random.Random(seed).shuffle(order)
        return _play(tuple(order), each=90, fresh=True)

    with ThreadPoolExecutor(5) as ex:
        return dict(zip(SEEDS, ex.map(run, SEEDS)))


def _longest(flags):
    best = now = 0
    for f in flags:
        now = now + 1 if f else 0
        best = max(best, now)
    return best


def test_a_big_turn_leaves_no_trace_in_the_next_move(shuffled):
    # the hand shown is the one a layer without a memory would show, but for the moment it takes to get there
    for seed, r in shuffled.items():
        for side in (0, 1):
            assert _longest([x[side] > 40 for x in r["fresh"]]) <= 6, (seed, side)


def test_a_second_pass_changes_nothing_when_nothing_was_moved(runs):
    # the engine puts the arms right once more after it cleared the monitor; palms, wrists and thumbs may not move on by that
    a, b = runs["dances", True]["joints"], _play(DANCES, twice=True)["joints"]
    for k, tol in (("wrist", 0.5), ("turn", 0.5), ("thumb", 0.1)):
        assert max(abs(x - y) for f, g in zip(a, b) for x, y in zip(f[k], g[k])) < tol, k


def test_a_turn_no_wrist_can_do_is_left_out():
    out = _node(
        f"""
import {{ palmTurn, LIMITS }} from 'file://{MASCOT}/limbs.js';
import assert from 'node:assert/strict';
const D = Math.PI / 180, at = (d) => palmTurn(d * D) / D;
for (const d of [0, 20, -45, 60]) assert.ok(Math.abs(at(d) - d) < 1.5, 'what a wrist can do is done: ' + d);
assert.ok(at(100) > 75 && at(-125) < -80, 'held at the limit, an open palm stays open');
for (const [d, most] of [[165, 20], [-165, 20], [174, 5], [180, 0.01], [-179, 1]]) assert.ok(Math.abs(at(d)) < most, 'left out: ' + d + ' gives ' + at(d));
let worst = 0; for (let d = -180; d < 180; d++) {{ assert.ok(Math.abs(at(d)) <= LIMITS.twist); worst = Math.max(worst, Math.abs(at(d + 1) - at(d))); }}
assert.ok(worst < 2.5 && Math.abs(at(180) - at(-180)) < 0.01, 'one smooth line all the way round: ' + worst);
console.log('ROUND OK');
"""
    )
    assert "ROUND OK" in out


def test_elbows_fold_like_hinges(runs):
    # degrees between the fold of the arm and the hinge the sleeve was made for, wherever the arm is clearly bent
    new = [x for k in ("dances", "gestures") for f in runs[k, True]["joints"] for x in f["hinge"] if x is not None]
    old = [x for k in ("dances", "gestures") for f in runs[k, False]["joints"] for x in f["hinge"] if x is not None]
    assert len(new) > 2000 and max(new) < 2, max(new)
    assert sorted(old)[len(old) // 2] > 10, "control: before, the sleeve was wrung in the elbow"


def test_the_arm_layer_leaves_elbows_and_hands_where_the_dance_put_them(runs):
    a, b = runs["dances", "arms only"]["pos"], runs["dances", False]["pos"]      # hands that touch (contact.js) are moved on purpose: rev16
    for j in ("LeftForeArm", "RightForeArm", "LeftHand", "RightHand"):
        assert max(sum((x - y) ** 2 for x, y in zip(p, q)) ** 0.5 for p, q in zip(a[j], b[j])) < 0.002, j


def test_he_has_thumbs(runs):
    # cm that the tip of the thumb stands out beside the index finger; folded into the palm it is negative
    def spread(r):
        return sorted(x for f in r["joints"] for x in f["thumb"])

    new, old = spread(runs["dances", True]), spread(runs["dances", False])
    assert new[len(new) // 10] > 0.2 and new[len(new) // 2] > 2.0, (new[len(new) // 10], new[len(new) // 2])
    assert old[len(old) // 2] < 0.5, ("control: before, it lay in his palm", old[len(old) // 2])


def test_his_hands_are_up_when_he_dances(runs):
    pos, each = runs["dances", True]["pos"], 90
    for i, name in enumerate(DANCES):
        if name in ("airGuitar", "airKeys", "airDrums"):
            continue
        a = slice(each * i + 40, each * (i + 1))
        hips = [p[1] for p in pos["Hips"][a]]
        for s in ("Left", "Right"):
            up = [p[1] - h for p, h in zip(pos[s + "Hand"][a], hips)]
            assert sum(up) / len(up) > 0.12, (name, s, sum(up) / len(up))      # metres above the hips: at the ribs or higher, not hanging
        both = [max(pos["LeftHand"][k][1], pos["RightHand"][k][1]) for k in range(a.start, a.stop)]
        assert max(both) - min(both) > 0.03, (name, "the hands move")


def test_the_skin_is_shared_out_without_losing_any():
    r = _play(("groove",), each=30, weights=True)["weights"]
    assert r["verts"] > 5000 and r["worst_sum"] < 0.01 and r["shared"] > 1000 and r["bad_index"] == 0


def test_the_engine_runs_it_last_and_the_head_fits_the_shoulders():
    e = (MASCOT / "engine.js").read_text()
    first, arms = e.index("this.clearHead();"), e.index("this.arms.update(still ? 0 : dt);")
    again = e.index("this.clearHead(); this.arms.update(0, true);")
    assert first < arms < again < e.index("this.floorStep();")      # turning the palm moves the fingers: the monitor is checked after it too
    scale = float(e.split("HEAD_SCALE = ")[1].split(",")[0])
    assert 1.0 <= scale <= 1.12      # the site's portrait is 1.0

"""A hand of the 3D JamBot changes its holder (src/face/mascot/contact.js _holder, _ease): nobody, a place it touches, the other hand, the hip,
the next word with the same sign. Whatever the two are and whenever it happens, it goes on from where it is.

All ordered pairs, at three moments, at 60 and 30 frames a second. Measured is how far a wrist or a fingertip gets in ONE frame (cm);
the measure for "normal" is the same run without the contact layer. The controls take each part of the rule away again."""
import math
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_mascot_rev17_hands import BPM, CUES
from test_mascot_rev15_dancers import _play

HOLDERS = {"touch": "g:hush", "touch2": "g:listen", "pair": "g:pray", "clap": "g:clap", "snap": "g:snap", "hip": "@proud", "free": "g:stop", "dance": "groove", "clapdance": "clap", "stack": "g:stack", "talk": "g:talk"}
MOMENTS = {"early": 0.42, "on it": 0.75, "on the way back": 2.05}      # s after a sign was asked for (held signs: a word at 0.6, the next one at 2.8)
STAY = 0.95
MARGIN = 1.3      # m/s on top of the fastest free movement (2.2 cm in a frame at 60, 4.3 cm at 30)


def _tour():
    """a walk over every ordered pair of holders, itself after itself as well"""
    names, left, at, out = list(HOLDERS), {(a, b) for a in HOLDERS for b in HOLDERS if a != b}, "touch", ["touch"]
    while left:
        nxt = next((b for b in names[names.index(at) + 1:] + names if (at, b) in left), None) or next(a for a, _ in sorted(left))
        left.discard((at, nxt))
        out.append(nxt)
        at = nxt
    return out


def _run(fps, moment, **kw):
    t, ev, marks = 1.0, [], []
    for name in _tour():
        # held signs live on a clock of 2.2 s: start each at its beginning, so that the change falls on the moment that is meant
        h = HOLDERS[name]
        k = round(t * fps)
        ev.append({"at": k, "shot": h[1:] if h[0] == "@" else None, **({} if h[0] == "@" else {"force": h})})
        marks.append((k, name))
        t += STAY if moment != "on the way back" else 1.4
    sc = {"force": "groove", "bpm": BPM, "cues": CUES, "contact": True, "lead": 0, "seconds": math.ceil(t + 1), "fps": fps, "start": 2.2 * 5 - 1.0 + (0.6 - {"early": 0.25, "on it": -0.1, "on the way back": -1.6}[moment]), "hands": True, "guard": True, "events": ev, **kw}
    return _play(**sc)["hands"], marks


def _steps(hands):
    """cm per frame, the faster of wrist and fingertip of either hand"""
    return [max(math.dist(a[0][h][j:j + 3], b[0][h][j:j + 3]) for h in (0, 1) for j in (0, 3)) for a, b in zip(hands, hands[1:])]


def _worst(run):
    hands, marks = run
    s = _steps(hands)
    i = max(range(30, len(s)), key=lambda k: s[k])
    m = max((x for x in marks if x[0] <= i + 1), default=(0, "?"))
    j = marks.index(m) if m in marks else 0
    return round(s[i], 1), f"{marks[j - 1][1]} -> {m[1]}, {i + 1 - m[0]} frames later, {hands[i][1]} -> {hands[i + 1][1]}"


CASES = [(f, m) for f in (60, 30) for m in MOMENTS]


@pytest.fixture(scope="module")
def runs():
    jobs = {(f, m, k): (f, m, kw) for f, m in CASES for k, kw in (("new", {}), ("free", {"without": "contact"}))}
    jobs.update({(60, "on it", k): (60, "on it", {"without": k}) for k in ("holder",)})
    jobs[60, "on the way back", "clock"] = (60, "on the way back", {"without": "clock"})
    with ThreadPoolExecutor(2) as ex:
        return dict(zip(jobs, ex.map(lambda j: _run(j[0], j[1], **j[2]), jobs.values())))


@pytest.mark.parametrize("fps,moment", CASES)
def test_no_hand_jumps_when_its_holder_changes(runs, fps, moment):
    free, new = _worst(runs[fps, moment, "free"]), _worst(runs[fps, moment, "new"])
    assert new[0] <= free[0] + MARGIN * 100 / fps, (new, "free:", free)


def test_control_without_the_rule_hands_jump(runs):
    free, bad = _worst(runs[60, "on it", "free"]), _worst(runs[60, "on it", "holder"])
    assert bad[0] > 2.5 * free[0], (bad, "free:", free)


@pytest.mark.parametrize("word", ["pray", "quiet", "listen"])
def test_the_same_sign_on_the_next_word_winds_up_without_a_jump(word):
    """he is still at it when the next word with this sign comes: the hand goes back for it, it is not suddenly there"""
    at = [1.5 + 1.3 * i for i in range(7)]
    words = [{"w": word, "t0": round(t, 3), "t1": round(t + 0.3, 3)} for t in at]
    song = {"source": "aligned", "lines": [{"t0": w["t0"], "t1": w["t1"], "w": word, "words": [w]} for w in words]}

    def worst(**kw):
        r = _play(bpm=BPM, lyrics=song, contact=True, arms=True, lead=0, seconds=11, start=0, fps=60, hands=True, **kw)
        s = [x for x, sign in zip(_steps(r["hands"]), r["sign"][1:]) if sign]
        assert len(s) > 300
        return max(s)

    new, old = worst(), worst(without="word")
    assert new < 10 and old > 16, (new, "control:", old)


def _stuck(run):
    """frames in which the clock of the two hands stands still between its ends, or goes on for a pair that is not there"""
    return sum(1 for a, b in zip(run[0], run[0][1:]) if "hip" in b[1] and b[3] > 0)


def test_no_clock_stands_still_while_a_hand_is_on_the_hip(runs):
    for fps, moment in CASES:
        hands, marks = runs[fps, moment, "new"]
        assert sum("hip" in h[1] for h in hands) > fps, "the hip is in it"
        assert _stuck((hands, marks)) == 0
        assert all(0 <= t <= 1 for h in hands for t in (*h[2], h[3]))
        # after the last sign, nothing is left running
        assert hands[-1][3] == 0 or "pair" in hands[-1][1]
    assert _stuck(runs[60, "on the way back", "clock"]) > 20, "control"

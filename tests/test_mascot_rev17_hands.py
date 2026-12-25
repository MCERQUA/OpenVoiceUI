"""Hands of the 3D JamBot: fists, thumbs, snaps, claps, prayer, and hands that lie ON a place of the head or the body
(src/face/mascot/grips.js, contact.js).

Everything is read off the finger joints as they are shown, in cm. The controls take the layer away that does it (noGrips, noContact): each
check must fail there."""
import math

import pytest

from test_mascot_rev15_dancers import _play

BPM = 100
CUES = {"v": 1, "bpm": BPM, "downbeat": 0, "duration": 4000, "style": "pop", "beats": [i * 60 / BPM for i in range(700)], "energy": None, "instruments": {}, "sections": [], "leads": [], "hits": []}
FINGERS = ["Thumb", "Index", "Middle", "Ring", "Pinky"]
SIDES = ["Left", "Right"]


def _hands(move, **kw):
    sc = {"force": move, "bpm": BPM, "cues": CUES, "fingers": True, "contact": True, "lead": 0, "seconds": 9, **kw}
    return _play(**sc)


def _j(frame, side, finger=None, n=0, own=False):
    """a joint: in character space, or in the hand's own frame"""
    return frame[side][0 if finger is None else 1 + FINGERS.index(finger) * 4 + n - 1][1 if own else 0]


def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _len(a):
    return math.sqrt(sum(x * x for x in a))


def _ang(a, b):
    return math.degrees(math.acos(max(-1, min(1, sum(x * y for x, y in zip(a, b)) / _len(a) / _len(b)))))


def _to_bone(p, a, b):
    ab, ap = _sub(b, a), _sub(p, a)
    t = max(0, min(1, sum(x * y for x, y in zip(ap, ab)) / sum(x * x for x in ab)))
    return _len([ap[i] - ab[i] * t for i in range(3)])


def _in_head(frame, p):
    m = frame["head"]
    d = [p[i] / 100 - m[12 + i] for i in range(3)]
    k = sum(m[i] ** 2 for i in range(3))
    return [sum(m[c * 4 + i] * d[i] for i in range(3)) / k * 100 for c in range(3)]


def _held(run, a=0.05, b=0.35):
    """the frames of a held sign a..b seconds after its word, and the hand that leads it"""
    out = []
    for f in run["fingers"]:
        n, u = divmod(f["t"] - 0.6, 2.2)
        if n >= 1 and a <= u <= b:
            out.append((f, SIDES[0] if n % 2 else SIDES[1]))
    assert len(out) > 15
    return out


def test_praying_hands_lie_on_each_other():
    def worst(**kw):
        ang = tip = 0
        for f, _ in _held(_hands("g:pray", **kw)):
            for g in FINGERS[1:]:
                d = [_sub(_j(f, s, g, 4), _j(f, s, g, 1)) for s in SIDES]
                ang, tip = max(ang, _ang(*d)), max(tip, _len(_sub(_j(f, "Left", g, 4), _j(f, "Right", g, 4))))
        return ang, tip

    ang, tip = worst()
    assert ang < 4 and tip < 4, (ang, tip)
    assert worst(noContact=True)[0] > 10, "control"


def _fist(f, s):
    tip = _j(f, s, "Thumb", 4, True)
    near = min(_to_bone(tip, _j(f, s, g, 2, True), _j(f, s, g, 3, True)) for g in ("Index", "Middle"))
    return near, tip[2] - max(_j(f, s, "Middle", n, True)[2] for n in (2, 3)), _to_bone(tip, _j(f, s, "Middle", 2, True), _j(f, s, "Middle", 3, True))


@pytest.mark.parametrize("move", ["g:fistUp", "g:punch", "g:clench"])
def test_a_fist_has_its_thumb_outside_across_the_fingers(move):
    new = [_fist(f, s) for f, s in _held(_hands(move))]
    # skin on skin: two fingers are about 1.9 cm from bone to bone
    assert all(1.6 < n < 3.4 and out > 1.8 and mid < 3.2 for n, out, mid in new), (move, max(new), min(new))
    old = [_fist(f, s) for f, s in _held(_hands(move, noGrips=True))]
    assert not any(out > 1.8 and mid < 3.2 for _, out, mid in old), "control: before, the thumb pointed forward beside the fist"


@pytest.mark.parametrize("move", ["g:yes", "g:meThumb", "g:back", "g:phone"])
def test_a_thumb_that_is_meant_to_be_seen_stands_out(move):
    def stand(**kw):
        r = []
        for f, s in _held(_hands(move, **kw)):
            thumb, row = _sub(_j(f, s, "Thumb", 4, True), _j(f, s, "Thumb", 1, True)), _sub(_j(f, s, "Pinky", 1, True), _j(f, s, "Index", 1, True))
            r.append((_ang(thumb, row), _to_bone(_j(f, s, "Thumb", 4, True), _j(f, s, "Index", 2, True), _j(f, s, "Index", 3, True)), _sub(_j(f, s, "Thumb", 4), _j(f, s, "Thumb", 1)), s))
        return r

    new = stand()
    assert min(a for a, *_ in new) > 145 and min(d for _, d, *_ in new) > 9, (min(new)[:2])
    if move == "g:yes":
        assert all(d[1] / _len(d) > 0.9 for *_, d, _ in new), "thumbs UP"
    if move == "g:meThumb":
        assert all(d[2] < -0.15 * _len(d) and d[0] * (1 if s == "Left" else -1) < -0.4 * _len(d) for *_, d, s in new), "at himself, and to be seen from the front"
    if move == "g:back":
        assert all(d[2] < 0 and d[1] > 0.4 * _len(d) for *_, d, s in new), "over the shoulder"
    assert max(d for _, d, *_ in stand(noGrips=True)) < 9, "control: before, it lay along the hand"


def _pads(f, s):
    return _len(_sub(_j(f, s, "Middle", 4, True), _j(f, s, "Thumb", 4, True)))


@pytest.mark.parametrize("move", ["snap", "g:snap"])
def test_a_snap_snaps_on_the_beat(move):
    run = _hands(move, fps=120, seconds=8)["fingers"]
    clicks, word = 0, False
    for s in SIDES:
        pads = [_pads(f, s) for f in run]
        on = [p[2] < 3.7 and p[1] < 6.5 for p in (_j(f, s, "Middle", 4, True) for f in run)]
        for k in range(240, len(run)):
            if not on[k] or on[k - 1] or min(pads[k - 14:k]) > 3:
                continue
            clicks, t = clicks + 1, run[k]["t"]
            go = next(i for i in range(k, 0, -1) if pads[i] < 3)
            assert 0.025 <= t - run[go]["t"] <= 0.075, ("the finger whips", t - run[go]["t"])
            assert all(p < 3 for p in pads[go - 6:go]), "pressed together before it"
            if move == "snap":
                assert abs((t - 0.6 + 0.6) % 1.2 - 0.6) < 0.0175, ("on 2 and 4", t)
            word = word or min((t - 0.6) % 2.2, 2.2 - (t - 0.6) % 2.2) < 0.0175
    assert clicks >= 3 and (word or move == "snap"), (clicks, word)


def test_a_snap_needs_its_grip():
    run = _hands("snap", fps=60, seconds=6, noGrips=True)["fingers"]
    assert min(_pads(f, s) for f in run for s in SIDES) > 4, "control"


def test_claps_are_a_mans_claps():
    r = _hands("clap", fps=60, seconds=13, seed=1)
    gap, fr = [f["palms"] for f in r["touch"]], r["fingers"]
    hits = [k for k in range(121, len(gap)) if gap[k] < 0.6 <= gap[k - 1]]
    assert len(hits) >= 7, len(hits)
    opens, angles, share, height = [], [], [], []
    for a, b in zip(hits, hits[1:]):
        off = fr[a]["t"] * BPM / 60
        assert abs(off - round(off)) * 60 / BPM < 0.0175, ("on the beat", off)
        opens.append(max(gap[a:b]))
        assert gap[a + 6] > 8, "springs away again"
        angles.append(_ang(*[_sub(_j(fr[a], s, "Middle", 1), _j(fr[a], s)) for s in SIDES]))
        way = sorted(_len(_sub(_j(fr[a], s), _j(fr[a - 5], s))) for s in SIDES)
        share.append(way[1] / way[0])
        height.append(_j(fr[a], "Left", "Middle", 1)[1])
        assert max(fr[a]["miss"]) < 8
    assert min(opens) > 20, opens
    assert min(share) > 1.7, ("one hand strikes, the other holds still", share)
    assert min(angles) > 15 and max(angles) < 50 and max(angles) - min(angles) > 4, angles
    assert max(opens) - min(opens) > 2 and max(height) - min(height) > 1, "no clap like the one before"


# turned and nodded on top of his own movement; both to the front left corner at once (34 and 28 degrees in all) is more than his wrist can do
@pytest.mark.parametrize("look", [[0, 0], [25, 0], [-25, 0], [0, 15], [0, -15], [-25, -15], [25, -15], [-25, 15]])
def test_hush_is_a_straight_finger_on_his_lips(look):
    def worst(**kw):
        tilt = side = miss = 0
        z = []
        for f, s in _held(_hands("g:hush", look=look, **kw)):
            tip, d = _in_head(f, _j(f, s, "Index", 4)), _sub(_j(f, s, "Index", 4), _j(f, s, "Index", 1))
            tilt, side, miss = max(tilt, abs(math.degrees(math.atan2(d[0], d[1])))), max(side, abs(tip[0])), max(miss, *f["miss"])
            z.append(tip[2])
            assert abs(tip[1] - 16.5) < 3 or kw, ("the tip just above the mouth", tip)
        return tilt, side, miss, min(z), max(z)

    tilt, side, miss, lo, hi = worst()
    assert miss <= 10 and side < 2.5 and lo > 27.4 + 0.9, (look, tilt, side, miss, lo, hi)
    if look == [0, 0]:
        assert tilt < 6 and side < 1.3 and hi < 33, (tilt, side, hi)
        old = worst(noContact=True)
        assert old[0] > 15 or old[1] > 4, "control"


@pytest.mark.parametrize("look", [[0, 0], [25, 0], [-25, 0], [0, 15], [0, -15], [-25, -15], [25, -15], [-25, 15]])
def test_listen_has_the_hand_at_the_edge_of_his_head(look):
    for f, s in _held(_hands("g:listen", look=look)):
        g = 1 if s == "Left" else -1
        tips = [_in_head(f, _j(f, s, x, 4)) for x in FINGERS[1:]]
        assert max(f["miss"]) <= 10 and all(19 < p[0] * g < 34 for p in tips) and all(12 < p[1] < 32 for p in tips), (look, s, f["miss"], tips)


@pytest.mark.parametrize("move", ["clap", "pump", "g:yes", "g:pray", "g:hush", "g:stop", "point"])
def test_fingers_do_not_jump(move):
    run = _hands(move, fps=60, seconds=9)["fingers"][60:]
    worst = max((_len(_sub(_j(a, s, g, 4, True), _j(b, s, g, 4, True))), b["t"], s, g) for a, b in zip(run, run[1:]) for s in SIDES for g in FINGERS)
    assert worst[0] < 3.6, (worst, "cm in a sixtieth of a second: as fast as his signs always changed shape, no faster")


def _up(f, s):
    """the fingers (without the thumb) that are up: straight from root to tip. A folded one ends close to its root; anything between is neither"""
    up, half = [], []
    for g in FINGERS[1:]:
        p = [_j(f, s, g, n, True) for n in (1, 2, 3, 4)]
        k = _len(_sub(p[3], p[0])) / sum(_len(_sub(b, a)) for a, b in zip(p, p[1:]))
        (up if k > 0.97 else half if k > 0.75 else []).append(g)
    return up, half


@pytest.mark.parametrize("sign,n", [("one", 1), ("two", 2), ("three", 3), ("four", 4)])
def test_a_number_shows_that_many_fingers(sign, n):
    want = FINGERS[1:1 + n]
    for f, s in _held(_hands(f"g:{sign}"), 0.1, 0.35):
        assert _up(f, s) == (want, []), (sign, f["t"], s)
    if n > 1:      # control: without the layer that lays the fingers, nobody can count them
        assert any(_up(f, s) != (want, []) for f, s in _held(_hands(f"g:{sign}", noGrips=True), 0.1, 0.35))


def test_the_fingers_that_count_stand_apart():
    for f, s in _held(_hands("g:three"), 0.1, 0.35):
        tips = [_j(f, s, g, 4, True) for g in FINGERS[1:4]]
        assert min(_len(_sub(a, b)) for a, b in zip(tips, tips[1:])) > 2.2, "side by side they read as one"

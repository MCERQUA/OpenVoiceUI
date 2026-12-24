"""Hand signs that touch his head or his chest lie ON it (src/face/mascot/hands.js `on`, contact.js), and go with the head when it turns.

Read off the finger joints as they are shown, in cm. Control: without the contact layer every one of them is off its place."""
import math
from concurrent.futures import ThreadPoolExecutor
import pytest

from test_mascot_rev15_dancers import _play
from test_mascot_rev17_hands import FINGERS, _ang, _hands, _held, _in_head, _j, _len, _sub

LOOKS = [[0, 0], [25, 0], [-25, 0], [0, 15], [0, -15]]


def _miss(frames, hands):
    """mm between a hand and its place, the worst of them; the hands that are meant have to have one"""
    for f, lead in frames:
        assert sum(x > 0.95 for x in f["held"]) >= hands, ("no hand on its place", f["held"])
        assert hands == 2 or f["held"][0 if lead == "Left" else 1] > 0.95, ("the other hand", lead, f["held"])
    return max(max(f["miss"]) for f, _ in frames)


@pytest.mark.parametrize("sign, mm", [("think", 8), ("phone", 8), ("sleep", 8), ("tapHead", 8), ("heart", 8), ("heartOne", 8), ("me", 8), ("oath", 8)])
def test_the_hand_is_where_it_belongs(sign, mm):
    for look in LOOKS if sign in ("think", "phone", "sleep", "tapHead") else LOOKS[:1]:
        frames = _held(_hands("g:" + sign, look=look))
        if sign == "oath":      # (it is the other hand that lies on the chest)
            frames = [(f, "Right" if lead == "Left" else "Left") for f, lead in frames]
        worst = _miss(frames, 2 if sign == "heart" else 1)
        assert worst < mm, f"{sign}, head {look}: {worst:.1f} mm from its place"


def _tips(sign, finger, **kw):
    """a fingertip in the frame of the head, out to the side of the hand that leads"""
    out = []
    for f, lead in _held(_hands("g:" + sign, **kw)):
        p = _in_head(f, _j(f, lead, finger, 4))
        out.append((p[0] * (1 if lead == "Left" else -1), p[1], p[2]))
    return out


@pytest.mark.parametrize("sign, finger", [("think", "Index"), ("phone", "Thumb"), ("tapHead", "Middle")])
def test_a_fingertip_stays_on_its_spot_when_the_head_turns(sign, finger):
    ref = _tips(sign, finger)[-1]
    for look in LOOKS[1:]:
        for p in _tips(sign, finger, look=look):
            assert _len(_sub(p, ref)) < 2, (sign, look, p, ref)
    assert max(_len(_sub(p, ref)) for p in _tips(sign, finger, noContact=True)) > 4, "control"


def test_a_telephone_goes_from_the_ear_towards_the_mouth():
    thumb, small = _tips("phone", "Thumb"), _tips("phone", "Pinky")
    assert all(abs(t[0] - 21) < 2.5 for t in thumb), "the thumb is on the side of the case"
    assert min(p[2] - t[2] for t, p in zip(thumb, small)) > 8 and min(t[1] - p[1] for t, p in zip(thumb, small)) > 2, "the little finger is further forward and lower"
    # (the case ends 21 cm to the side, 28.5 in front, 0.5 below)
    for f in FINGERS:
        for x, y, z in _tips("phone", f):
            assert x > 20 or z > 28 or y < 1, (f, x, y, z, "in the monitor")
    assert max(abs(t[0] - 21) for t in _tips("phone", "Thumb", noContact=True)) > 2.5, "control"


def test_two_fingers_point_up_at_his_own_eyes():
    """seen from the front, on ten words with either hand: the two fingers rise in front of the screen, towards the eyes, never sideways or down. (Straight at
    the eyes no arm of his can hold them: his head is as wide as his chest)"""
    def off(**kw):
        worst = 0
        for f, s in _held(_hands("g:look", seconds=24, **kw)):
            a, b = ([(x + y) / 2 for x, y in zip(_in_head(f, _j(f, s, "Index", n)), _in_head(f, _j(f, s, "Middle", n)))] for n in (1, 4))
            d, e = _sub(b, a), _sub([0, 24, 27], a)
            worst = max(worst, abs((math.degrees(math.atan2(d[0], d[1]) - math.atan2(e[0], e[1])) + 180) % 360 - 180))
            if not kw:
                assert abs(b[0]) < 12 and 10 < b[1] < 24 and 27 < b[2] < 40, ("the tips, in front of the glass and below the eyes", b)
        return worst

    assert off() < 42, off()
    assert off(noContact=True) > 60, ("control", off(noContact=True))


@pytest.mark.parametrize("sign", ["look", "phone", "mic", "drink", "crazy"])
def test_the_hand_does_not_slip_on_any_word(sign):
    """the arm can do what is asked of it, whatever the rest of him is doing: ten words, either hand. Asked for too much turn, the forearm flips over in the middle of the hold"""
    worst = _miss(_held(_hands("g:" + sign, seconds=24), 0.05, 0.42), 1)
    assert worst < (20 if sign == "crazy" else 8), f"{worst:.0f} mm"      # (the finger that circles touches nothing)


# A whole sung song, not only the held sign: the way to a place and back from it is where a finger or an elbow cuts through.
WORDS = "rain road gold sky hand heart phone drink think look hush sleep pray listen mic".split()
# (genre, beats a minute, seed, the words it sings, the signs that have to turn up)
SUNG = {"rock96": ("Rock", 96, 2024, WORDS, {"heart", "look"}), "hiphop172": ("Hip-Hop", 172, 55, WORDS, {"heart"}),
        "hiphop88": ("Hip-Hop", 88, 47, "heart look sleep pray me oath".split(), {"heart", "pray", "sleep"})}


def _lyrics(bpm, sec, words):
    """a line of six words on the half beats, every fourth beat"""
    beat, lines = 60 / bpm, []
    for i in range(int((sec / beat - 2) / 4) + 1):
        ws = [{"w": words[(i * 4 + k * 7) % len(words)], "t0": round((2 + 4 * i + k / 2) * beat, 3), "t1": round((2 + 4 * i + (k + 0.8) / 2) * beat, 3)} for k in range(6)]
        lines.append({"t0": ws[0]["t0"], "t1": ws[-1]["t1"], "w": " ".join(w["w"] for w in ws), "words": ws})
    return {"source": "aligned", "lines": lines}


@pytest.fixture(scope="module")
def sung():
    def play(s):
        genre, bpm, seed, words, _ = s
        return _play(meta={"genre": genre}, bpm=bpm, energy=0.65, fps=60, seed=seed, hulls=True, guard=True, skin=True, lyrics=_lyrics(bpm, 65, words))
    with ThreadPoolExecutor(3) as ex:
        return dict(zip(SUNG, ex.map(play, SUNG.values())))


@pytest.mark.parametrize("song", SUNG)
def test_no_finger_and_no_elbow_goes_into_him_in_a_whole_song(sung, song):
    """`skin`: per frame [cm the deepest finger joint is under the jacket, which, cm inside the monitor, which], on the drawn triangles"""
    r = sung[song]
    assert set(r["gesture"]) >= SUNG[song][4], "the song has to have the signs"
    cloth = max((s[0], k / 60, s[1], r["gesture"][k]) for k, s in enumerate(r["skin"]) if k >= 90)
    glass = max((s[2], k / 60, s[3], r["gesture"][k]) for k, s in enumerate(r["skin"]) if k >= 90)
    elbow = max((d, k / 60, r["gesture"][k]) for k, d in enumerate(r["elbowInChest"]) if k >= 90)
    assert cloth[0] < 0.3, ("a finger under the jacket (cm, s, joint, sign)", cloth)
    assert elbow[0] < 0.5, ("an elbow in the ribs (cm, s, sign)", elbow)
    assert glass[0] < 1.2, ("a finger in the monitor (cm, s, joint, sign)", glass)      # (a fingertip of "sleep" still touches its side, under 1 cm)

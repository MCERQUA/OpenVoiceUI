"""Hands that touch: the 3D JamBot lays his palm on his waist and claps with flat palms that meet (src/face/mascot/contact.js).

The control for every check is the same movement without the contact layer: it must miss what the layer hits."""
import pytest

from test_mascot_rev15_dancers import _play

ON_HIP = {"proud": "LR", "pose_logo": "LR", "point_up": "L", "notice": "L", "spin": "L", "wave_bye": "R", "phone_call": "R"}


def _touch(**kw):
    return _play(bpm=100, meta={"genre": "Pop"}, contact=True, **kw)


def _step_cm(run):
    return max(sum((a - b) ** 2 for a, b in zip(p, q)) ** 0.5 * 100 for h in ("LeftHand", "RightHand")
               for p, q in zip(run["pos"][h][31:], run["pos"][h][30:]))


@pytest.mark.parametrize("clip", ON_HIP)
def test_a_hand_on_the_hip_lies_on_the_jacket(clip):
    new, old = (_touch(shot=clip, seconds=5, lead=1, noContact=k) for k in (False, True))
    for i, side in enumerate("LR"):
        on = [f["hip"][i] for f in new["touch"] if f["hipW"][i] > 0.8]
        if side not in ON_HIP[clip]:
            assert not on, (clip, side)
            continue
        assert len(on) > 20 and all(abs(x) < 0.3 for x in on), (clip, side, len(on), min(on or [9]), max(on or [9]))
        assert max(f["hip"][i] for f in old["touch"]) < -5, "control: before, the hand hung in the air beside him"
    assert max(max(f["hip"]) for f in new["touch"]) < 0.3, "no palm inside the trunk"
    assert _step_cm(new) < _step_cm(old) + 1.5, "the hand is not snatched to the hip"


@pytest.mark.parametrize("move", ["clap", "g:clap"])
def test_a_clap_is_palms_that_meet_and_part_again(move):
    new, old = ([f["palms"] for f in _touch(force=move, seconds=10, lead=3, noContact=k)["touch"][90:]] for k in (False, True))
    claps = sum(a >= 1 > b for a, b in zip(new, new[1:]))
    assert claps >= 5 and min(new) < 0.2, (claps, min(new))
    assert max(new) > 25 and sum(x < 1 for x in new) < len(new) * 0.55, "he claps, he does not hold his hands together"
    assert min(old) > 1.5, ("control: before, the palms stopped short of each other", min(old))


def test_hands_that_are_meant_to_stay_together_do():
    palms = [f["palms"] for f in _touch(force="g:pray", seconds=6, lead=3)["touch"][90:]]
    assert sum(x < 1 for x in palms) > len(palms) * 0.6

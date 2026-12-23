"""rev13: the fitted suit body. What must hold for him to move like a person in a suit, read back through the shipped loader."""
import json
import math
import re
from statistics import median

from tests.test_mascot_rev11_mocap_dance import GLB_PATH, LOAD_GLB, _glb, _node

LOOK_JS = GLB_PATH.parent / "look.js"
PARTS = ("Body", "Shirt", "Accent", "Hands", "Shoes", "Metal")


def _mesh():
    """name -> list of (x, y, z, {bone: weight})"""
    raw = json.loads(_node(LOAD_GLB + """
g.scene.updateMatrixWorld(true); const o = {}, v = new T.Vector3();
g.scene.traverse((m) => { if (!m.isSkinnedMesh) return; const G = m.geometry, n = G.attributes.position.count, V = [];
  for (let i = 0; i < n; i++) { m.getVertexPosition(i, v); v.applyMatrix4(m.matrixWorld); const w = {}; for (let k = 0; k < 4; k++) { const b = m.skeleton.bones[G.attributes.skinIndex.getComponent(i, k)].name; w[b] = (w[b] || 0) + G.attributes.skinWeight.getComponent(i, k); }
    V.push([+v.x.toFixed(4), +v.y.toFixed(4), +v.z.toFixed(4), w]); }
  o[m.name] = { V, tris: G.index.count / 3 }; });
console.log(JSON.stringify(o));
"""))
    return raw


def test_the_suit_is_whole_light_and_on_the_floor():
    m = _mesh()
    assert set(PARTS) <= set(m)
    assert len(m) <= 10, sorted(m)                             # every mesh is a draw call, and most are one more for the shadow
    assert sum(x["tris"] for x in m.values()) < 30_000
    assert GLB_PATH.stat().st_size < 1_800_000
    for name in PARTS:
        assert all(abs(sum(v[3].values()) - 1) < 0.02 for v in m[name]["V"]), name
    assert -0.006 < min(v[1] for v in m["Shoes"]["V"]) < 0.006
    for name in ("Body", "Hands", "Shoes"):                    # left and right are the same man
        xs = [v[0] for v in m[name]["V"]]
        assert abs(max(xs) + min(xs)) < 0.012, name
    # the added parts are there: the stand under the monitor, the watch on his left wrist, the square in his breast pocket
    metal = m["Metal"]["V"]
    assert [v for v in metal if v[1] > 1.55 and abs(v[0]) < 0.06]
    assert [v for v in metal if 0.88 < v[1] < 1.0 and v[0] > 0.24]
    assert [v for v in m["Accent"]["V"] if v[0] > 0.08 and v[1] > 1.31]


def _share(part, pick, bones):
    return [sum(v[3].get(b, 0) for b in bones) for v in part["V"] if pick(*v[:3])]


def test_every_part_follows_its_own_bone():
    m = _mesh()
    for side, other, s in (("Left", "Right", 1), ("Right", "Left", -1)):
        fingers = [f"{side}Hand{f}{i}" for f in ("Thumb", "Index", "Middle", "Ring", "Pinky") for i in (1, 2, 3)]
        tips = _share(m["Hands"], lambda x, y, z: x * s > 0 and y < 0.82, fingers)
        assert len(tips) > 20 and min(tips) > 0.9
        # no sleeve hangs on the chest, no trouser leg on the other leg
        sleeve = _share(m["Body"], lambda x, y, z: x * s > 0.25 and 1.0 < y < 1.2, [side + "Arm", side + "ForeArm", side + "Hand"])
        assert len(sleeve) > 50 and min(sleeve) > 0.95
        assert max(_share(m["Body"], lambda x, y, z: x * s > 0.03 and y < 0.6, [other + "UpLeg", other + "Leg", other + "Foot"])) < 0.05
        # the skirt of the jacket goes with the thighs under it, or they come through on a big step
        skirt = _share(m["Body"], lambda x, y, z: 0.09 < x * s < 0.19 and 0.80 < y < 0.86 and z > 0.02, [side + "UpLeg"])
        assert len(skirt) > 10 and median(skirt) > 0.35


def test_fingers_have_the_length_of_a_hand():
    j, _ = _glb()
    length = {}
    for n in j["nodes"]:
        f = re.fullmatch(r"(Left|Right)Hand(Thumb|Index|Middle|Ring|Pinky)([1-4])", n.get("name") or "")
        if f:
            length[f.groups()] = math.dist(n["translation"], (0, 0, 0))
    assert len(length) == 40
    for (side, finger, k), d in length.items():
        assert (0.02 < d < 0.14) if k == "1" else (0.012 < d < 0.06), (side, finger, k, d)
        assert abs(d - length[("Right" if side == "Left" else "Left", finger, k)]) < 0.004
    for side in ("Left", "Right"):
        middle = sum(length[(side, "Middle", k)] for k in "1234")
        assert 0.17 < middle < 0.26, middle                    # wrist to fingertip, he is two metres tall with his monitor


def test_folds_are_lit_from_the_right_side():
    """GLTFLoader turns the green channel round for meshes without tangents. dress() makes a new material and has to carry that over."""
    src = LOOK_JS.read_text(encoding="utf-8")
    assert "s.normalScale.copy(m.normalScale)" in src and "normalScale.set(" not in src


def test_the_model_credits_its_source():
    notice = (GLB_PATH.parent / "NOTICE-body.md").read_text(encoding="utf-8")
    assert "Microsoft Rocketbox" in notice and "Permission is hereby granted" in notice

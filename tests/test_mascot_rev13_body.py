"""rev13: the fitted suit body. What must hold for him to move like a person in a suit, read back through the shipped loader."""
import json

import numpy as np

from tests.test_mascot_rev11_mocap_dance import GLB_PATH, LOAD_GLB, _node

PARTS = ("Body", "Shirt", "Accent", "Hands", "Shoes", "Stand")


def _mesh():
    out = json.loads(_node(LOAD_GLB + """
g.scene.updateMatrixWorld(true); const o = {}, v = new T.Vector3();
g.scene.traverse((m) => { if (!m.isSkinnedMesh) return; const G = m.geometry, n = G.attributes.position.count, p = [], w = [], j = [];
  for (let i = 0; i < n; i++) { m.getVertexPosition(i, v); v.applyMatrix4(m.matrixWorld); p.push(+v.x.toFixed(4), +v.y.toFixed(4), +v.z.toFixed(4)); for (let k = 0; k < 4; k++) { w.push(+G.attributes.skinWeight.getComponent(i, k).toFixed(4)); j.push(m.skeleton.bones[G.attributes.skinIndex.getComponent(i, k)].name); } }
  o[m.name] = { p, w, j, tris: G.index.count / 3 }; });
console.log(JSON.stringify(o));
"""))
    for m in out.values():
        m["p"] = np.array(m["p"]).reshape(-1, 3)
        m["w"] = np.array(m["w"]).reshape(-1, 4)
        m["j"] = np.array(m["j"]).reshape(-1, 4)
    return out


def test_the_suit_is_whole_light_and_on_the_floor():
    m = _mesh()
    assert set(PARTS) <= set(m)
    assert sum(x["tris"] for x in m.values()) < 36829        # lighter than the jacket alone was before
    assert GLB_PATH.stat().st_size < 1_959_820
    for name in PARTS:
        assert np.allclose(m[name]["w"].sum(1), 1, atol=0.02), name
    soles = m["Shoes"]["p"][:, 1]
    assert -0.006 < soles.min() < 0.006
    # left and right are the same man
    for name in ("Body", "Hands", "Shoes"):
        p = m[name]["p"]
        assert abs(p[:, 0].max() + p[:, 0].min()) < 0.012, name


def _share(part, pick, bones):
    hit = np.isin(part["j"], bones) * part["w"]
    return hit.sum(1)[pick(part["p"])]


def test_every_part_follows_its_own_bone():
    m = _mesh()
    fingers = [f"LeftHand{f}{i}" for f in ("Thumb", "Index", "Middle", "Ring", "Pinky") for i in (1, 2, 3)]
    tips = _share(m["Hands"], lambda p: (p[:, 0] > 0) & (p[:, 1] < 0.82), fingers)
    assert len(tips) > 20 and tips.min() > 0.9
    # no sleeve hangs on the chest, no trouser leg on the other leg
    assert _share(m["Body"], lambda p: (p[:, 0] > 0.25) & (p[:, 1] < 1.2) & (p[:, 1] > 1.0), ["LeftArm", "LeftForeArm", "LeftHand"]).min() > 0.95
    assert _share(m["Body"], lambda p: (p[:, 0] > 0.03) & (p[:, 1] < 0.6), ["RightUpLeg", "RightLeg", "RightFoot"]).max() < 0.05
    # the skirt of the jacket goes with the thighs under it, or they come through on a big step
    skirt = _share(m["Body"], lambda p: (p[:, 0] > 0.09) & (p[:, 0] < 0.19) & (p[:, 1] > 0.80) & (p[:, 1] < 0.86) & (p[:, 2] > 0.02), ["LeftUpLeg"])
    assert len(skirt) > 10 and np.median(skirt) > 0.35


def test_the_model_credits_its_source():
    notice = (GLB_PATH.parent / "NOTICE-body.md").read_text(encoding="utf-8")
    assert "Microsoft Rocketbox" in notice and "Permission is hereby granted" in notice

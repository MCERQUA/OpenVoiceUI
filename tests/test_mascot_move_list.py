"""The movement list page (src/face/mascot/moves/): every movement in the code has a description, every description has a
movement, and what the page borrows from the app (face markup, module versions) still matches."""
import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MASCOT = ROOT / "src" / "face" / "mascot"
MOVES_DIR = MASCOT / "moves"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def clip_names(path):
    data = path.read_bytes()
    length = struct.unpack("<I", data[12:16])[0]
    return [a["name"] for a in json.loads(data[20:20 + length]).get("animations", [])]


def beats():
    """engine.js BEATS as {name: [{'clip': str|None}, ...]} (the engine needs a browser, so it is read as text)."""
    src = (MASCOT / "engine.js").read_text(encoding="utf-8")
    block = re.search(r"const BEATS = \{\n(.*?)\n\};", src, re.S).group(1)
    out = {}
    for name, body in re.findall(r"^  (\w+): \[(.*?)\],?$", block, re.M):
        out[name] = [{"clip": (m.group(1) if (m := re.search(r"clip: '(\w+)'", step)) else None)}
                     for step in re.findall(r"\{[^{}]*\}", body)]
    assert len(out) >= 30, "BEATS was not read correctly"
    return out


def states():
    src = (MASCOT / "engine.js").read_text(encoding="utf-8")
    block = re.search(r"const readState = \(\) => \{(.*?)\n  \};", src, re.S).group(1)
    return sorted(set(re.findall(r"return '(\w+)'", block)))


def run_node(body):
    script = f"""
import {{ MOVES }} from 'file://{MASCOT}/choreo.js';
import {{ HANDS }} from 'file://{MASCOT}/hands.js';
import {{ GESTURES, RESTS }} from 'file://{MASCOT}/acting.js';
import {{ CLIPS, RETIRED }} from 'file://{MASCOT}/dances.js';
import {{ NOTES }} from 'file://{MOVES_DIR}/notes.js';
import {{ listIds, groupOf, GROUPS, STATES }} from 'file://{MOVES_DIR}/catalog.js';
{body}
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.fixture(scope="module")
def data():
    clips = clip_names(MASCOT / "jambot-mascot.glb") + clip_names(MASCOT / "jambot-dances.glb")
    return run_node(f"""
const from = {{ moves: MOVES, hands: HANDS, gestures: GESTURES, rests: RESTS, dances: CLIPS,
  clips: {json.dumps(clips)}, beats: {json.dumps(beats())}, states: STATES }};
const ids = listIds(from);
console.log(JSON.stringify({{ ids, notes: NOTES, states: STATES, groups: GROUPS.map((g) => g.key),
  used: ids.map((i) => groupOf(i.split(':')[0])), retired: RETIRED, clips: from.clips, dances: Object.keys(CLIPS) }}));
""")


def differences(ids, notes):
    return sorted(set(ids) - set(notes)), sorted(set(notes) - set(ids))


def test_every_movement_has_a_description_and_the_reverse(data):
    missing, orphaned = differences(data["ids"], data["notes"])
    assert not missing, f"movements with no description in moves/notes.js: {missing}"
    assert not orphaned, f"descriptions in moves/notes.js with no movement: {orphaned}"
    assert len(data["ids"]) == len(set(data["ids"]))


def test_the_check_above_can_fail(data):
    notes = dict(data["notes"])
    dropped = data["ids"][0]
    del notes[dropped]
    notes["move:not_a_move"] = ["x", "y"]
    assert differences(data["ids"], notes) == ([dropped], ["move:not_a_move"])


def test_every_clip_in_the_model_files_is_listed(data):
    listed = {i.split(":", 1)[1] for i in data["ids"] if i.split(":")[0] in ("clip", "dance")}
    assert set(data["clips"]) - set(data["retired"]) == listed
    assert set(data["dances"]) <= set(data["clips"])
    assert set(data["used"]) <= set(data["groups"])


def test_the_dances_he_was_asked_to_drop_are_not_offered(data):
    assert set(data["retired"]) == {"dance_hiphop", "dance_groove", "dance_goofy"}
    assert not [i for i in data["ids"] if i.split(":", 1)[1] in data["retired"] or i == "hand:robot"]
    assert not [k for k in data["notes"] if k.split(":", 1)[1] in data["retired"] or k == "hand:robot"]


def test_the_engine_itself_does_not_know_the_retired_dances(data):
    """engine.js Rig.load runs on the shipped model: nothing it does not hold can be started, by any list, command or lyric."""
    res = subprocess.run(["node", "--no-warnings", str(ROOT / "tests" / "js" / "mascot-engine-clips.mjs")], capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr[-2000:]
    got = json.loads(res.stdout.strip().splitlines()[-1])
    retired = set(data["retired"])
    assert retired <= set(got["inFile"])      # control: the recordings are still in the file, so it is the engine that leaves them out
    assert set(got["known"]) == set(got["inFile"]) - retired and len(got["known"]) > 30


def test_descriptions_are_plain_and_complete(data):
    for key, note in data["notes"].items():
        assert len(note) in (2, 3) and all(isinstance(x, str) and x.strip() for x in note), key


def test_app_states_match_the_engine(data):
    assert sorted(data["states"]) == states()


def test_face_markup_matches_the_app():
    """The page builds the eyes and mouth itself: every class and id it builds must be one the app really uses."""
    app = (ROOT / "src" / "ui" / "AppShell.js").read_text(encoding="utf-8")
    html = run_node(f"const p = await import('file://{MOVES_DIR}/page.js'); console.log(JSON.stringify(p.FACE_HTML));")
    block = app[app.index('<div class="face-container">'):app.index("<!-- Side visualizers")]

    def names(text):
        return ({c for v in re.findall(r'class="([^"]+)"', text) for c in v.split()}
                - {"thought-bubbles", "thought-bubble", "tb-1", "tb-2", "tb-3"},
                set(re.findall(r'id="([^"]+)"', text)) - {"thought-bubbles"})

    assert names(html) == names(block)


def test_page_imports_the_same_module_versions_as_the_engine():
    """A different ?v= would load a second copy of a module, and the page would describe other code than he runs."""
    used = {}
    for f in MASCOT.glob("*.js"):
        for name, v in re.findall(r"from '\./([\w-]+\.js)\?v=(\d+)'", f.read_text(encoding="utf-8")):
            used.setdefault(name, set()).add(v)
    page = (MOVES_DIR / "page.js").read_text(encoding="utf-8")
    pairs = re.findall(r"from '\.\./([\w-]+\.js)\?v=(\d+)'", page)
    assert pairs
    for name, v in pairs:
        assert used.get(name) == {v}, f"{name}: page asks v={v}, engine asks {used.get(name)}"


def test_page_keeps_nothing_in_the_browser_and_saves_through_the_canvas_data_route():
    page = (MOVES_DIR / "page.js").read_text(encoding="utf-8")
    assert not re.search(r"localStorage|sessionStorage|indexedDB", page)
    assert "'/api/canvas/data/' + MARKS_FILE" in page and "'?merge=1'" in page
    html = (ROOT / "tools" / "face-mascot" / "canvas" / "jambot-moves.html").read_text(encoding="utf-8")
    assert "/src/face/mascot/moves/page.js" in html and "/src/face/MascotFullFace.js" in html
